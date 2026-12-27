"""Results as data, text and a redacted Markdown bug report."""

from __future__ import annotations

import json
import re

from . import __version__
from .catalog import JSON_TYPES, body_path, dumps, schema_path, tool_kind, tool_name
from .oracle import ACCEPT, OTHER, REJECT, UNDECIDED, BudgetExhausted
from .reduce import rename_key, rename_property
from .schema import DEFS, LISTS, MAPS, SINGLE, Doc, at, escape, pointer, walk

NUMBERS = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "minLength", "maxLength",
           "minItems", "maxItems", "minContains", "maxContains", "minProperties", "maxProperties"}
FLAGS = {"uniqueItems", "readOnly", "writeOnly", "deprecated", "nullable", "exclusiveMinimum", "exclusiveMaximum"}
WORDS = {"format", "pattern", "$anchor", "$dynamicRef", "$dynamicAnchor", "$recursiveRef"}
# Names that say nothing private; the value is still replaced unless a rule above keeps it.
KEYWORDS = (NUMBERS | FLAGS | WORDS | set(SINGLE) | set(LISTS) | set(MAPS) | {
    "type", "enum", "const", "required", "dependentRequired", "$ref", "$schema", "$id", "id", "$comment",
    "$vocabulary", "$recursiveAnchor", "title", "description", "default", "example", "examples",
    "contentEncoding", "contentMediaType", "discriminator", "xml", "externalDocs", "x-mcp-header"})
FIELDS = {"name", "type", "function", "strict", "title", "description", "annotations", "icons", "_meta", "execution",
          "cache_control", "defer_loading", "input_examples"}
VISIBLE_NOTE = ("Only known schema keywords are copied. Descriptions, titles, defaults, examples, `enum` and `const` "
                "values, and names and values of unknown keywords are replaced by placeholders. Tool and property "
                "names (also in `required`), `$defs` names, `pattern` and `patternProperties`, `format`, anchors, "
                "local `$ref` and numeric limits are still visible: check them before you share this report.")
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
    """A placeholder of the same form: no text, number or key of the original is kept."""
    if isinstance(value, dict):
        return {f"k{i}": _data(child) for i, child in enumerate(value.values(), 1)}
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


def _names(value):
    """A list of property names, as in `required`."""
    if isinstance(value, list):
        return [v if isinstance(v, str) else _data(v) for v in value]
    return _data(value)


def _keyword(key: str, value):
    if key in SINGLE and isinstance(value, dict):
        return redact_schema(value)
    if key in LISTS and isinstance(value, list):
        return [redact_schema(child) for child in value]
    if key in MAPS and isinstance(value, dict):
        return {name: _names(child) if key == "dependencies" and isinstance(child, list) else redact_schema(child)
                for name, child in value.items()}
    if key == "required":
        return _names(value)
    if key == "dependentRequired" and isinstance(value, dict):
        return {name: _names(child) for name, child in value.items()}
    if key == "enum" and isinstance(value, list):
        return [_choice(v, i) for i, v in enumerate(value, 1)]
    if key == "const":
        return _choice(value, 1)
    if key == "type":
        if isinstance(value, list):
            return [_keyword(key, v) for v in value]
        return value if isinstance(value, str) and value in JSON_TYPES else _data(value)
    keep = ((key in NUMBERS and isinstance(value, (int, float))) or (key in WORDS and isinstance(value, str))
            or (key == "$ref" and isinstance(value, str) and value.startswith("#"))
            or (key == "$schema" and isinstance(value, str)
                and re.fullmatch(r"https?://json-schema\.org/[a-z0-9/-]*#?", value)))
    return value if keep else _data(value)


def _redact_object(value: dict, known: set, rule) -> dict:
    new, unknown = {}, 0
    for key, child in value.items():
        name = key
        if key not in known:
            unknown += 1
            name = f"x-redacted-{unknown}"
        new[name] = rule(key, child) if key in known else _data(child)
    return new


def redact_schema(schema):
    return _redact_object(schema, KEYWORDS, _keyword) if isinstance(schema, dict) else _data(schema)


def redact_tool(tool):
    if not isinstance(tool, dict):
        return _data(tool)
    path, base = schema_path(tool), body_path(tool)
    if path == ():
        return redact_schema(tool)
    schemas = {"outputSchema", path[-1]} if path else {"outputSchema"}

    def rule(key, value):
        if key in schemas:
            return redact_schema(value)
        if key == "function" and base:
            return _redact_object(value, FIELDS | schemas, rule)
        return value if key in ("name", "type") and isinstance(value, str) else _data(value)

    return _redact_object(tool, FIELDS | schemas, rule)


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
                listed = [node.get("required")]
                rules = [node[k] for k in ("dependentRequired", "dependentSchemas", "dependencies")
                         if isinstance(node.get(k), dict)]
                listed += [value for rule in rules for value in rule.values()]
                properties = node.get("properties") if isinstance(node.get("properties"), dict) else {}
                named = dict.fromkeys([*properties, *(n for rule in rules for n in rule),
                                       *(n for names in listed if isinstance(names, list)
                                         for n in names if isinstance(n, str))])
                for name in named:
                    count += 1
                    rename_property(node, name, f"prop_{count}_")
                for key in DEFS:
                    if isinstance(node.get(key), dict):
                        for number, name in enumerate(list(node[key]), 1):
                            rename_key(node[key], name, f"def_{number}_")
    return doc.edit(change)


def shareable(reducer, oracle, anonymous: bool) -> dict:
    """The redacted form of a finding, and the verdict on it (None when it was not run)."""
    oracle.stage = "report"

    def run(tools, label):
        try:
            return oracle.test(tools, f"{reducer.label}: {label}")
        except BudgetExhausted:
            return None

    tools = [redact_tool(t) for t in reducer.doc.tools]
    if not anonymous:
        return {"names": "kept", "verdict": run(tools, "redacted"), "tools": tools}
    hidden = [redact_tool(t) for t in anonymize(reducer.doc).tools]
    verdict = run(hidden, "redacted, names replaced")
    # Names are shown only when a run proves that the failure needs them.
    if verdict in (ACCEPT, OTHER) and run(tools, "redacted, names kept") == REJECT:
        return {"names": "needed", "verdict": REJECT, "tools": tools}
    return {"names": "replaced", "verdict": verdict, "tools": hidden}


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
                f"{finding['rejected']} are rejected. {finding['accepted']} larger ones of the same total size "
                "are accepted, so the size is not the reason.")
    if kind == "size-limit":
        return (f"Total size limit: a tools array of {finding['accepted_bytes']} bytes (compact JSON) is accepted, "
                f"{finding['rejected_bytes']} bytes is rejected. Probe tools padded to these two sizes confirm it "
                "for two different numbers of tools or kinds of padding.")
    if kind == "ambiguous-limit":
        causes = " or ".join([f"number of tools (up to {finding['accepted']} were accepted)"] * finding["by_count"]
                             + [f"total size (up to {finding['accepted_bytes']} bytes were accepted)"]
                             * finding["by_size"])
        return (f"Unclear: {finding['rejected']} tools with {finding['rejected_bytes']} bytes are rejected together"
                + (", and accepted when any one of them is left out" if finding["exact"] else "")
                + f". This can be a conflict between them or a limit on the {causes}; the runs could not tell which.")
    count = len(finding["tools"])
    if kind == "duplicate-name":
        return (f"Duplicate name: {count} tools share one name. Each is accepted alone, together they are "
                "rejected, and with distinct names they are accepted.")
    if kind == "interaction":
        text = f"Conflict: these {count} tools are rejected together"
        text += (", and accepted when any one of them is left out." if finding["exact"]
                 else ". Whether fewer of them are enough could not be decided.")
        return text + " A limit on their number or total size was ruled out."
    return f"These {count} tools are rejected together. No simpler cause was found."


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
        if item["set_aside"]:
            add(f"  set aside to go on: {', '.join(t['name'] for t in item['set_aside'])}")
        if item["output"]:
            add(f"  error: {_excerpt(item['output'])}")
        _reduced(add, item)
    if result["unresolved"]:
        add("")
        add("Neither accepted nor blamed on their own:")
        for tool in result["unresolved"]:
            add(f"  - {tool['name']}  ({tool['pointer']}): {tool['verdict']}")
    for note in result["notes"]:
        add("")
        add(f"Note: {note}")
    if result["unstable"]:
        add("")
        add(f"Warning: {result['unstable']} candidate(s) gave different verdicts when repeated.")
    if result["clean_tools"] is not None:
        add("")
        add(f"Accepted without the findings above: {result['clean_tools']} of {result['tools']} tools.")
    return "\n".join(lines)


def _state(item: dict) -> str:
    if item["minimal"]:
        return "1-minimal: no single step makes it smaller and still failing"
    if item["undecided_steps"]:
        return f"NOT proven minimal: {item['undecided_steps']} step(s) were undecided"
    return "NOT minimal: the reduction was cut short"


def _changed_error(item: dict) -> bool:
    return bool(item.get("reduced")) and item["output"].split() != item["reduced_output"].split()


def _reduced(add, item: dict) -> None:
    if not item.get("reduced"):
        return
    state = _state(item)
    add(f"  reduced from {item['bytes_before']} to {item['bytes_after']} bytes ({state}):")
    for tool in item["reduced"]:
        for line in _pretty(tool).splitlines():
            add("    " + line)
    if _changed_error(item):
        add(f"  error for this reduced form: {_excerpt(item['reduced_output'])}")
        add("  Warning: the error text changed during the reduction. Check that it is the same failure, "
            "or run again with --expect.")
    add("  what remains, and where it is in your catalog:")
    for leaf in item["remaining"]:
        value = json.dumps(leaf["value"], ensure_ascii=False)
        value = value if len(value) <= LONG else value[:LONG] + "[...]"
        add(f"    {leaf['pointer']} = {value}" + (f"   <- {leaf['original']}" if leaf["original"] else ""))
    if item["missing"]:
        add("  Something is missing: with a plain object schema instead of the empty one, it is accepted.")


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
            add("Error for the original:")
            add("")
            _fence(add, item["output"].strip()[:2000], "text")
            if _changed_error(item):
                add("")
                add("Error for the reduced form below:")
                add("")
                _fence(add, item["reduced_output"].strip()[:2000], "text")
        if not share:
            continue
        add("")
        add(f"Reduced form ({_state(item)}):")
        add("")
        shown, shortened = _abbreviate(share["tools"])
        _fence(add, _pretty(shown[0] if len(shown) == 1 else shown), "json")
        if shortened:
            add("")
            add("Strings shown as `<N characters>` are that long in the tested schema.")
        add("")
        add({REJECT: "This redacted form was tested and is rejected.",
             ACCEPT: "**This redacted form is accepted.** The failure depends on something that was redacted.",
             OTHER: "**This redacted form is rejected with another error** than the one searched for.",
             UNDECIDED: "The test of this redacted form was undecided.",
             None: "This redacted form was not tested."}[share["verdict"]])
        if _changed_error(item):
            add("")
            add("The error text changed during the reduction, so check that this is the same failure.")
        if share["names"] == "needed":
            names.append(str(number))
        if item["missing"]:
            add("")
            add("Something is missing: with a plain object schema instead of the empty one, it is accepted.")
    for note in result["notes"]:
        add("")
        add(f"Note: {note}")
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
            "undecided_steps": reducer.undecided_steps, "reduced_output": reducer.output,
            "missing": reducer.missing}
