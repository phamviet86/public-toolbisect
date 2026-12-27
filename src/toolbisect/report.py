"""Results as data, text and a redacted Markdown bug report."""

from __future__ import annotations

import json

from . import __version__
from .catalog import body_path, dumps, schema_path, tool_kind, tool_name
from .oracle import REJECT, BudgetExhausted
from .reduce import rename_key, rename_property
from .schema import DEFS, LISTS, MAPS, SINGLE, Doc, at, escape, pointer, walk

VISIBLE = {"type", "format", "pattern", "required", "$ref", "$anchor", "$dynamicRef", "$dynamicAnchor", "minimum",
           "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "minLength", "maxLength", "minItems",
           "maxItems", "uniqueItems", "minContains", "maxContains", "minProperties", "maxProperties",
           "dependentRequired", "dependencies", "readOnly", "writeOnly", "deprecated", "nullable"}
VISIBLE_NOTE = ("Descriptions, titles, defaults, examples, `enum` and `const` values and unknown keywords are "
                "replaced by placeholders. Tool and property names, `$defs` names, `pattern`, `format`, `$ref` and "
                "numeric limits are still visible: check them before you share this report.")
LONG = 80


# -- what remains ---------------------------------------------------------

def _lookup(root, path: str):
    here = root
    for token in path.split("/")[1:]:
        token = token.replace("~1", "/").replace("~0", "~")
        try:
            here = here[int(token)] if isinstance(here, list) else here[token]
        except (KeyError, IndexError, ValueError, TypeError):
            return None, False
    return here, True


def remaining(doc: Doc, index: int, document) -> list[dict]:
    """The leaves of a reduced tool, each with its place in the user's own catalog when known."""
    found = []

    def visit(value, path, parent, key):
        leaf = not isinstance(value, (dict, list)) or not value or (
            isinstance(value, list) and not any(isinstance(v, (dict, list)) for v in value))
        if not leaf:
            for k, child in value.items() if isinstance(value, dict) else enumerate(value):
                visit(child, path + (k,), value, k)
            return
        origin = doc.origin.get(id(value)) if isinstance(value, (dict, list)) else None
        if origin is None and id(parent) in doc.origin:
            origin = f"{doc.origin[id(parent)]}/{escape(key)}"
        if origin is not None:
            original, exists = _lookup(document, origin)
            if not exists or type(original) is not type(value) or (
                    not isinstance(value, (str, dict, list)) and original != value):
                origin = None
        found.append({"pointer": pointer(path) or "/", "value": value, "original": origin})

    visit(doc.tools[index], (), None, None)
    return found


# -- redaction ------------------------------------------------------------

def _data(value):
    if isinstance(value, dict):
        return {key: _data(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_data(child) for child in value]
    if isinstance(value, str):
        return "x" * len(value)
    if isinstance(value, bool) or value is None:
        return value
    return 0


def _choice(value, index: int):
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return index
    return f"v{index}" if isinstance(value, str) else _data(value)


def redact_schema(schema):
    if not isinstance(schema, dict):
        return schema if isinstance(schema, (bool, int, float)) or schema is None else _data(schema)
    new = {}
    for key, value in schema.items():
        if key in SINGLE and isinstance(value, (dict, bool)):
            new[key] = redact_schema(value)
        elif key in LISTS and isinstance(value, list):
            new[key] = [redact_schema(child) for child in value]
        elif key in MAPS and isinstance(value, dict):
            new[key] = {name: redact_schema(child) for name, child in value.items()}
        elif key == "enum" and isinstance(value, list):
            new[key] = [_choice(v, i) for i, v in enumerate(value, 1)]
        elif key == "const":
            new[key] = _choice(value, 1)
        elif key in VISIBLE or (key == "$schema" and isinstance(value, str) and "//json-schema.org/" in value):
            new[key] = value
        else:
            new[key] = _data(value)
    return new


def redact_tool(tool):
    if not isinstance(tool, dict):
        return _data(tool)
    path, base = schema_path(tool), body_path(tool)
    if path == ():
        return redact_schema(tool)

    def fields(holder, schema_key):
        new = {}
        for key, value in holder.items():
            if key == schema_key or key == "outputSchema":
                new[key] = redact_schema(value)
            elif key == "name" or key == "type":
                new[key] = value
            else:
                new[key] = _data(value)
        return new

    schema_key = path[-1] if path else None
    if base:
        return {**fields({k: v for k, v in tool.items() if k != "function"}, None),
                "function": fields(tool["function"], schema_key)}
    return fields(tool, schema_key)


def anonymize(doc: Doc) -> Doc:
    """Neutral names for tools, properties and definitions; equal tool names stay equal."""
    def change(new: Doc):
        names: dict[str, str] = {}
        for tool in new.tools:
            if isinstance(tool, dict) and tool_kind(tool) != "schema":
                holder = at(tool, body_path(tool))
                if isinstance(holder.get("name"), str):
                    holder["name"] = names.setdefault(holder["name"], f"tool_{len(names) + 1}")
        for root in new.schema_roots():
            count = 0
            for _, node in list(walk(at(new.tools, root))):
                if isinstance(node.get("properties"), dict):
                    for name in list(node["properties"]):
                        count += 1
                        rename_property(node, name, f"prop_{count}_")
                for key in DEFS:
                    if isinstance(node.get(key), dict):
                        for number, name in enumerate(list(node[key]), 1):
                            rename_key(node[key], name, f"def_{number}_")
    return doc.edit(change)


def shareable(reducer, oracle, anonymous: bool) -> dict:
    """The redacted form of a finding, and whether it was seen to fail."""
    oracle.stage = "report"
    result = {"names": "kept", "reproduces": None}
    tools = [redact_tool(t) for t in reducer.doc.tools]
    try:
        if anonymous:
            hidden = [redact_tool(t) for t in anonymize(reducer.doc).tools]
            if oracle.test(hidden, f"{reducer.label}: redacted, names replaced") == REJECT:
                return {"names": "replaced", "reproduces": True, "tools": hidden}
            result["names"] = "needed"
        result["reproduces"] = oracle.test(tools, f"{reducer.label}: redacted") == REJECT
    except BudgetExhausted:
        if anonymous and result["names"] == "kept":  # never show names that were asked to be hidden
            return {"names": "replaced", "reproduces": None, "tools": hidden}
    return {**result, "tools": tools}


# -- text -----------------------------------------------------------------

def _pretty(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def _excerpt(output: str, limit: int = 300) -> str:
    text = " ".join(output.split())
    return text if len(text) <= limit else text[:limit] + " [...]"


def describe(finding: dict) -> str:
    kind = finding["kind"]
    if kind == "count-limit":
        return (f"Too many tools: {finding['accepted']} plain probe tools are accepted, "
                f"{finding['rejected']} are rejected.")
    if kind == "size-limit":
        return (f"Total size limit: a tools array of {finding['accepted_bytes']} bytes (compact JSON) is accepted, "
                f"{finding['rejected_bytes']} bytes is rejected, confirmed with padded probe tools.")
    if kind == "size-like":
        return (f"Probably a total size limit between {finding['accepted_bytes']} and {finding['rejected_bytes']} "
                "bytes (compact JSON). Padded probe tools did not confirm it: the limit may count only part of a tool.")
    if kind == "duplicate-name":
        return f"Duplicate name: {len(finding['tools'])} tools share one name, and pass once the names differ."
    if kind == "interaction":
        return (f"Conflict: {len(finding['tools'])} tools fail together although each was accepted "
                "without the others.")
    return "A combination of these tools fails, and no simpler cause was found."


def text(result: dict) -> str:
    lines = []
    add = lines.append
    add(f"{result['tools']} tools ({', '.join(result['shapes'])}), "
        f"{result['calls']} test calls ({result['cached']} more from the cache)")
    if not result["complete"]:
        add(f"INCOMPLETE: {result['stopped'] or 'some tools could not be decided'}. "
            "This is the best result so far; it may miss culprits.")
    if not result["culprits"] and not result["combinations"]:
        add("No culprit found yet." if not result["complete"] else "No culprit found.")
    for number, item in enumerate(result["culprits"], 1):
        add("")
        add(f"Culprit {number}: {item['name']}  ({item['pointer']})")
        if item["output"]:
            add(f"  error: {_excerpt(item['output'])}")
        _reduced(add, item)
    for number, item in enumerate(result["combinations"], 1):
        add("")
        add(f"Combination {number}: {describe(item)}")
        for tool in item["members"]:
            add(f"  - {tool['name']}  ({tool['pointer']})")
        if item["output"]:
            add(f"  error: {_excerpt(item['output'])}")
        _reduced(add, item)
    if result["unresolved"]:
        add("")
        add("Undecided on their own (timeout, skip code, or another error): "
            + ", ".join(t["name"] for t in result["unresolved"]))
    if result["undecided"]:
        add("")
        add(f"Note: {result['undecided']} candidate(s) were undecided. The reduction treats those as not failing.")
    if result["unstable"]:
        add("")
        add(f"Warning: {result['unstable']} candidate(s) gave different verdicts when repeated.")
    if result["clean_tools"] is not None:
        add("")
        add(f"Accepted without the findings above: {result['clean_tools']} of {result['tools']} tools.")
    return "\n".join(lines)


def _reduced(add, item: dict) -> None:
    if not item.get("reduced"):
        return
    state = "1-minimal" if item["minimal"] else "NOT minimal, the reduction was cut short"
    add(f"  reduced from {item['bytes_before']} to {item['bytes_after']} bytes ({state}):")
    for tool in item["reduced"]:
        for line in _pretty(tool).splitlines():
            add("    " + line)
    add("  what remains, and where it is in your catalog:")
    for leaf in item["remaining"]:
        value = json.dumps(leaf["value"], ensure_ascii=False)
        value = value if len(value) <= LONG else value[:LONG] + "[...]"
        add(f"    {leaf['pointer']} = {value}" + (f"   <- {leaf['original']}" if leaf["original"] else ""))
    if item["empty_schema"]:
        add("  The schema is empty, so the failure comes from something that is missing, not from a keyword.")


def markdown(result: dict, include_output: bool = False) -> str:
    lines = []
    add = lines.append
    hidden = result["anonymize_names"]
    add("# Tool catalog rejected because of some of its tools")
    add("")
    add(f"A catalog of {result['tools']} tools ({', '.join(result['shapes'])}) is rejected. "
        f"{result['calls'] + result['cached']} test runs found {len(result['culprits'])} tool(s) that fail on "
        f"their own and {len(result['combinations'])} failure(s) that need several tools or a limit.")
    if not result["complete"]:
        add("")
        add(f"**The search is incomplete** ({result['stopped'] or 'some tools could not be decided'}); "
            "there may be more culprits.")
    names: list[str] = []
    for number, item in enumerate(result["culprits"] + result["combinations"], 1):
        share = item.get("shareable")
        add("")
        if item in result["culprits"]:
            title = f"Tool {number}" if hidden else f"Tool `{item['name']}`"
            add(f"## Finding {number}: {title} fails on its own")
        else:
            add(f"## Finding {number}: {item['kind']}")
            add("")
            add(describe(item))
            if not hidden:
                for tool in item["members"]:
                    add(f"- `{tool['name']}`")
        if include_output and item["output"]:
            add("")
            add("Error:")
            add("")
            _fence(add, item["output"].strip()[:2000], "text")
        if not share:
            continue
        add("")
        add("Smallest form that still fails:" if item["minimal"]
            else "Best form so far that still fails (not minimal, the reduction was cut short):")
        add("")
        shown, shortened = _abbreviate(share["tools"])
        _fence(add, _pretty(shown[0] if len(shown) == 1 else shown), "json")
        if shortened:
            add("")
            add("Strings shown as `<N characters>` are that long in the tested schema.")
        if share["reproduces"] is None:
            add("")
            add("This redacted form was not tested.")
        elif not share["reproduces"]:
            add("")
            add("**This redacted form does not fail.** The failure depends on a redacted value.")
        if share["names"] == "needed":
            names.append(str(number))
        if item["empty_schema"]:
            add("")
            add("The schema is empty: the failure comes from something that is missing.")
    add("")
    add("## Redaction")
    add("")
    add(VISIBLE_NOTE)
    if hidden:
        add("")
        add("Names were replaced" + (f", except in finding {', '.join(names)}, where the failure needs them."
                                     if names else "."))
    if not include_output:
        add("")
        add("The error text is left out; add it by hand after checking it for private data.")
    add("")
    add(f"Made with toolbisect {__version__}.")
    return "\n".join(lines) + "\n"


def _fence(add, content: str, language: str) -> None:
    ticks = "```"
    while ticks in content:
        ticks += "`"
    add(ticks + language)
    add(content)
    add(ticks)


def _abbreviate(value):
    if isinstance(value, dict):
        pairs = {k: _abbreviate(v) for k, v in value.items()}
        return {k: v for k, (v, _) in pairs.items()}, any(s for _, s in pairs.values())
    if isinstance(value, list):
        items = [_abbreviate(v) for v in value]
        return [v for v, _ in items], any(s for _, s in items)
    if isinstance(value, str) and len(value) > LONG:
        return f"<{len(value)} characters>", True
    return value, False


def is_empty_schema(tool) -> bool:
    path = schema_path(tool)
    return path is not None and at(tool, path) == {}


def member(catalog, index: int) -> dict:
    return {"index": index, "name": tool_name(catalog.tools[index], index), "pointer": catalog.pointer(index)}


def reduction(catalog, reducer, indexes: list[int]) -> dict:
    tools = reducer.doc.tools
    leaves = []
    for position in range(len(tools)):
        for leaf in remaining(reducer.doc, position, catalog.document):
            if len(tools) > 1:
                leaf["pointer"] = f"/{position}{leaf['pointer']}"
            leaves.append(leaf)
    return {"reduced": tools, "minimal": reducer.minimal, "remaining": leaves,
            "bytes_before": sum(len(dumps(catalog.tools[i])) for i in indexes),
            "bytes_after": sum(len(dumps(t)) for t in tools),
            "empty_schema": any(is_empty_schema(t) for t in tools)}
