"""Stage 2: shrink tools to a 1-minimal form that is still rejected.

A coarse phase removes many members at a time. A fine phase then tries every single operation of
`single_operations` until a full pass changes nothing, which is what "1-minimal" means here.

Every accepted step lowers `measure`: fewer `$ref`, or as many and fewer bytes, or the same size
and an earlier text. No step grows a tool beyond its starting size. So the reduction always ends,
also when every verdict comes from the cache.

Guards: a strict validator can also reject what a careless reducer creates, and then the reducer
would drift to another failure. Unless `aggressive` is set, no operation removes a `type`, removes
`items` from an array, removes `properties` from an object (it is emptied instead) or puts an
untyped schema where a typed one was. No operation empties an `enum`, a combiner or a string.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .catalog import body_path, dumps, make_tool, schema_path, tool_kind, tool_name
from .oracle import ACCEPT, REJECT, UNDECIDED
from .schema import DEFS, LISTS, MAPS, SINGLE, Doc, Invalid, at, children, pointer, refs, resolve, walk

TEXT_KEYS = ("description", "title", "$comment")
SCHEMA_WORDS = set(SINGLE) | set(LISTS) | set(MAPS) | {"required", "enum", "type", "$ref", "dependentRequired"}


@dataclass
class Operation:
    label: str
    change: Callable[[Doc], None]


def stub(kind) -> dict:
    """The plainest schema of a type that strict validators are known to accept."""
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), "string")
    if kind == "object":
        return {"type": "object", "properties": {}}
    if kind == "array":
        return {"type": "array", "items": {"type": "string"}}
    return {"type": kind if isinstance(kind, str) else "string"}


def measure(tools: list) -> tuple[int, int, bytes]:
    """What every step of the reduction must lower."""
    def count(value) -> int:
        if isinstance(value, dict):
            return isinstance(value.get("$ref"), str) + sum(map(count, value.values()))
        return sum(map(count, value)) if isinstance(value, list) else 0
    text = dumps(tools)
    return count(tools), len(text), text


def cuts(text: str):
    """Shorter forms of a string: long cuts first, one character last."""
    seen, drop = {text, ""}, len(text) - 1
    while drop > 0:
        for candidate in (text[:len(text) - drop], text[drop:]):
            if candidate not in seen:
                seen.add(candidate)
                yield candidate
        drop //= 2


def short_names(name: str, taken):
    if len(name) > 1:
        yield next(c for c in map(_letters, range(len(taken) + 1)) if c not in taken)
    yield from (c for c in cuts(name) if c not in taken)


def _letters(index: int) -> str:
    text = ""
    index += 1
    while index:
        index, digit = divmod(index - 1, 26)
        text = chr(97 + digit) + text
    return text


def drop_members(holder, keys, node=None, keyword=None) -> None:
    """Remove dict keys or list indexes; for properties, keep the lists of names in step."""
    if isinstance(holder, list):
        gone = set(keys)
        holder[:] = [v for i, v in enumerate(holder) if i not in gone]
        return
    for key in keys:
        del holder[key]
    if keyword == "properties" and node is not None:
        _forget_names(node, set(keys))


def _forget_names(node: dict, names: set) -> None:
    listed = node.get("required")
    if isinstance(listed, list) and any(isinstance(n, str) and n in names for n in listed):
        listed[:] = [n for n in listed if not (isinstance(n, str) and n in names)]
        if not listed:
            del node["required"]
    for keyword in ("dependentRequired", "dependentSchemas", "dependencies"):
        rules = node.get(keyword)
        if isinstance(rules, dict):
            for name in [n for n in rules if n in names]:
                del rules[name]
            for value in rules.values():
                if isinstance(value, list):
                    value[:] = [n for n in value if n not in names]
            if not rules:
                del node[keyword]


def drop_keywords(node: dict, keys) -> None:
    names = set(node["properties"]) if "properties" in keys and isinstance(node["properties"], dict) else set()
    for key in keys:
        node.pop(key, None)
    if names:
        _forget_names(node, names)


def rename_key(holder: dict, old: str, new: str) -> None:
    items = [(new if k == old else k, v) for k, v in holder.items()]
    holder.clear()
    holder.update(items)


def rename_property(node: dict, old: str, new: str) -> None:
    if isinstance(node.get("properties"), dict):
        rename_key(node["properties"], old, new)
    lists = [node.get("required")]
    for keyword in ("dependentRequired", "dependentSchemas", "dependencies"):
        rules = node.get(keyword)
        if isinstance(rules, dict):
            if old in rules:
                rename_key(rules, old, new)
            lists.extend(rules.values())
    for names in lists:
        if isinstance(names, list):
            names[:] = [new if n == old else n for n in names]


class Reducer:
    def __init__(self, oracle, tools: list, origins: list[str], *, aggressive=False, label="culprit"):
        self.oracle = oracle
        self.aggressive = aggressive
        self.doc = Doc(tools, origins)
        self.label = label
        self.minimal = False
        self.undecided_steps = 0  # single steps on the final tools whose run was undecided
        self.missing = False      # a plain schema in place of the empty one is accepted
        self.output = ""
        self.limit = len(dumps(self.doc.tools))

    # -- acceptance -------------------------------------------------------

    def candidate(self, operation: Operation) -> Doc | None:
        """The tools after an operation, or None when it does not apply or makes nothing smaller."""
        try:
            candidate = self.doc.edit(operation.change)
        except (Invalid, KeyError, IndexError, TypeError):
            return None
        after = measure(candidate.tools)
        return candidate if after < measure(self.doc.tools) and after[1] <= self.limit else None

    def attempt(self, operation: Operation) -> bool:
        candidate = self.candidate(operation)
        if candidate is None:
            return False
        verdict = self.oracle.test(candidate.tools, f"{self.label}: {operation.label}")
        if verdict != REJECT:
            self.undecided_steps += verdict == UNDECIDED
            return False
        self.doc = candidate
        self.output = self.oracle.last_output
        return True

    def run(self) -> None:
        self.oracle.stage = "stage 2"
        self.oracle.test(self.doc.tools, f"{self.label}: start")
        self.output = self.oracle.last_output
        for index in range(len(self.doc.tools)):
            self._coarse_tool(index)
        while True:
            changed, position, self.undecided_steps = False, 0, 0
            while True:
                operations = list(self.single_operations())
                if position >= len(operations):
                    break
                if self.attempt(operations[position]):
                    changed = True  # the next operation has moved to this position
                else:
                    position += 1
            if not changed:
                break
        self.minimal = self.undecided_steps == 0
        self._check_missing()

    def _check_missing(self) -> None:
        """Does an empty schema fail because something is missing? Only a run can tell."""
        tools = []
        for tool in self.doc.tools:
            path = schema_path(tool)
            if path and at(tool, path) == {}:
                plain = make_tool(tool, "")
                new = Doc([tool], ["/"]).clone().tools[0]
                at(new, path).update(at(plain, schema_path(plain)))
                tool = new
            tools.append(tool)
        if dumps(tools) != dumps(self.doc.tools):
            self.missing = self.oracle.test(tools, f"{self.label}: a plain schema for the empty one") == ACCEPT

    # -- coarse phase -----------------------------------------------------

    def _shrink(self, locate, removable, drop, label: str, may_empty: bool) -> None:
        """Delta debugging over the members of one container."""
        keys = removable(locate(self.doc))
        size = len(keys)
        while size >= 1 and keys:
            start = 0
            while start < len(keys):
                chunk = keys[start:start + size]
                total = len(removable(locate(self.doc)))
                if (may_empty or len(chunk) < total) and self.attempt(Operation(
                        f"remove {len(chunk)} of {total} {label}",
                        lambda doc, chunk=chunk: drop(locate(doc), chunk))):
                    keys = removable(locate(self.doc))
                else:
                    start += size
            if size == 1:
                break
            size = min((size + 1) // 2, max(1, (len(keys) + 1) // 2))

    def _coarse_tool(self, index: int) -> None:
        tool = self.doc.tools[index]
        if not isinstance(tool, dict):
            return
        base = body_path(tool)
        self._shrink(lambda doc: doc.tools[index],
                     lambda t: [k for k in t if k in self._removable_fields(t, ())],
                     lambda t, keys: drop_members(t, keys), "tool fields", True)
        if base:
            self._shrink(lambda doc: at(doc.tools[index], base),
                         lambda t: [k for k in t if k in self._removable_fields(self.doc.tools[index], base)],
                         lambda t, keys: drop_members(t, keys), "tool fields", True)
        for root in self.doc.schema_roots():
            if root[0] == index:
                self._coarse_node(root)
        self.attempt(Operation("shorten every name", lambda doc: self._shorten_all(doc, index)))

    def _coarse_node(self, path: tuple) -> None:
        def locate(doc):
            return at(doc.tools, path)

        self._shrink(locate, self._removable_keywords, drop_keywords, f"keywords at {pointer(path)}", True)
        for keyword in list(locate(self.doc)):
            value = locate(self.doc).get(keyword)
            if keyword in MAPS and isinstance(value, dict):
                self._shrink(locate, lambda n, k=keyword: list(n[k]),
                             lambda n, keys, k=keyword: drop_members(n[k], keys, n, k),
                             f"{keyword} at {pointer(path)}", keyword == "properties")
            elif (keyword in LISTS or keyword in ("enum", "required")) and isinstance(value, list):
                self._shrink(locate, lambda n, k=keyword: list(range(len(n[k]))),
                             lambda n, keys, k=keyword: drop_members(n[k], keys),
                             f"{keyword} at {pointer(path)}", False)
        position = 0
        while True:
            steps = [step for step, child in children(locate(self.doc)) if isinstance(child, dict)]
            if position >= len(steps):
                break
            self._coarse_node(path + steps[position])
            position += 1

    def _shorten_all(self, doc: Doc, index: int) -> None:
        for root in doc.schema_roots():
            if root[0] != index:
                continue
            for _, node in list(walk(at(doc.tools, root))):
                properties = node.get("properties")
                if isinstance(properties, dict):
                    for name in list(properties):
                        if len(name) > 1:
                            rename_property(node, name, next(short_names(name, properties)))

    # -- what may go ------------------------------------------------------

    @staticmethod
    def _removable_fields(tool: dict, base: tuple) -> list:
        path = schema_path(tool)
        if path == ():  # a bare schema: its keywords are handled as a schema
            return []
        keep = {"name"}
        if tool_kind(tool) != "mcp" and tool_kind(tool) != "anthropic":
            keep.add("type")  # `function`, or the type of a provider's built-in tool
        if len(base) < len(body_path(tool)):
            keep.add("function")
        elif path:
            keep.add(path[-1])
        return [key for key in at(tool, base) if key not in keep]

    def _removable_keywords(self, node: dict) -> list:
        if self.aggressive:
            return list(node)
        keep = {"type", "$ref"}
        kinds = node.get("type") if isinstance(node.get("type"), list) else [node.get("type")]
        if "array" in kinds:
            keep.add("items")
        if "object" in kinds and isinstance(node.get("properties"), dict):
            keep.add("properties")
        return [key for key in node if key not in keep]

    # -- fine phase -------------------------------------------------------

    def single_operations(self):
        """Every single operation on the current tools. A 1-minimal result survives none of them."""
        roots = self.doc.schema_roots()
        for index, tool in enumerate(self.doc.tools):
            if not isinstance(tool, dict):
                continue
            for base in dict.fromkeys(((), body_path(tool))):
                for key in self._removable_fields(tool, base):
                    yield self._op(f"remove field {key}", (index, *base), lambda t, key=key: drop_members(t, [key]))
        for root in roots:
            schema = at(self.doc.tools, root)
            for path, node in walk(schema):
                yield from self._node_operations(root, path, node)
        for root in roots:
            schema = at(self.doc.tools, root)
            yield from self._ref_operations(root, schema)
        for root in roots:
            for path, node in walk(at(self.doc.tools, root)):
                yield from self._text_operations(root + path, node)
        yield from self._tool_text_operations()

    @staticmethod
    def _op(label: str, path: tuple, change) -> Operation:
        return Operation(f"{label} at {pointer(path) or '/'}", lambda doc: change(at(doc.tools, path)))

    def _node_operations(self, root: tuple, path: tuple, node: dict):
        here = root + path
        for key in self._removable_keywords(node):
            yield self._op(f"remove {key}", here, lambda n, key=key: drop_keywords(n, [key]))
        for step, child in children(node):
            if isinstance(child, dict) and step[0] not in DEFS and self._may_hoist(path, node, child):
                yield Operation(f"replace {pointer(here) or '/'} with its {pointer(step)}",
                                lambda doc, step=step: self._hoist(doc, root, path, step))
        if path and "type" in node and len(node) > 1 and node != stub(node["type"]):
            yield self._replace(here, stub(node["type"]))
        if path and node.get("type") in ("array", "object"):
            yield self._replace(here, {"type": "string"})
        kinds = node.get("type")
        if isinstance(kinds, list):
            for kind in kinds:
                yield self._op(f"set type to {kind}", here, lambda n, kind=kind: n.update(type=kind))
        for key, value in node.items():
            if key in MAPS and isinstance(value, dict):
                if key == "properties" or len(value) > 1:
                    for name in value:
                        yield self._op(f"remove {key}/{name}", here,
                                       lambda n, key=key, name=name: drop_members(n[key], [name], n, key))
            elif isinstance(value, list) and (key in LISTS or key in ("enum", "required", "type")):
                if len(value) > 1:
                    for i in range(len(value)):
                        yield self._op(f"remove {key}/{i}", here,
                                       lambda n, key=key, i=i: drop_members(n[key], [i]))
            elif key not in SCHEMA_WORDS and isinstance(value, (dict, list)):
                yield from self._data_operations(here + (key,), value)

    def _data_operations(self, here: tuple, value):
        """Members of values that are plain data, such as `default` or `annotations`."""
        keys = list(value) if isinstance(value, dict) else range(len(value))
        for key in keys:
            if len(value) > 1:
                yield self._op(f"remove {key}", here, lambda v, key=key: drop_members(v, [key]))
            if isinstance(value[key], (dict, list)):
                yield from self._data_operations(here + (key,), value[key])

    def _replace(self, here: tuple, new: dict) -> Operation:
        def change(doc):
            node = at(doc.tools, here)
            node.clear()
            node.update(stub(new["type"]) if new.get("type") in ("array", "object") else dict(new))
        return Operation(f"replace {pointer(here)} with a plain {new.get('type')}", change)

    def _may_hoist(self, path: tuple, node: dict, child: dict) -> bool:
        if self.aggressive:
            return True
        if not path and node.get("type") == "object" and child.get("type") != "object":
            return False
        return "type" in child or "$ref" in child or not ("type" in node or "$ref" in node)

    @staticmethod
    def _hoist(doc: Doc, root: tuple, path: tuple, step: tuple) -> None:
        node = at(doc.tools, root + path)
        child = at(node, step)
        if path:
            at(doc.tools, root + path[:-1])[path[-1]] = child
            return
        for key in DEFS:  # definitions live at the root, so they move along
            if key in node:
                if key in child:
                    raise Invalid("both schemas have definitions")
                child[key] = node[key]
        at(doc.tools, root[:-1])[root[-1]] = child

    def _ref_operations(self, root: tuple, schema: dict):
        links = [(path, resolve(schema, node["$ref"])) for path, node in refs(schema)]
        for path, target_path in links:
            target = at(schema, target_path) if target_path is not None else None
            kind = target.get("type", "string") if isinstance(target, dict) else "string"
            if path:
                yield Operation(f"replace the $ref at {pointer(root + path)} with a plain schema",
                                lambda doc, path=path, kind=kind: self._cut(at(doc.tools, root + path), kind))
            if isinstance(target, dict) and not self._recursive(schema, path, target_path):
                yield Operation(f"inline the $ref at {pointer(root + path)}",
                                lambda doc, path=path, target_path=target_path:
                                self._inline(doc, root, path, target_path))
        if any(key in schema for key in DEFS):
            yield Operation("remove definitions that nothing uses", lambda doc: self._collect(at(doc.tools, root)))

    @staticmethod
    def _cut(node: dict, kind) -> None:
        del node["$ref"]
        for key, value in stub(kind).items():
            node.setdefault(key, value)

    @staticmethod
    def _recursive(schema: dict, path: tuple, target_path: tuple) -> bool:
        seen, todo = set(), [target_path]
        while todo:
            place = todo.pop()
            if path[:len(place)] == place:
                return True
            if place in seen:
                continue
            seen.add(place)
            for _, node in refs(at(schema, place)):
                following = resolve(schema, node["$ref"])
                if following is not None:
                    todo.append(following)
        # A cycle among the targets would also never end.
        return any(target_path == resolve(schema, node["$ref"])
                   for place in seen for _, node in refs(at(schema, place)))

    @staticmethod
    def _inline(doc: Doc, root: tuple, path: tuple, target_path: tuple) -> None:
        schema = at(doc.tools, root)
        node = at(schema, path)
        target = at(schema, target_path)
        copy = doc._copy(target, None, dict(doc.origin))
        siblings = {k: v for k, v in node.items() if k != "$ref"}
        node.clear()
        node.update(copy)
        node.update(siblings)
        if id(target) in doc.origin:
            doc.origin[id(node)] = doc.origin[id(target)]

    @staticmethod
    def _collect(schema: dict) -> None:
        used, todo = set(), []
        for path, node in refs(schema):
            if path[:1] not in [(key,) for key in DEFS]:
                todo.append(resolve(schema, node["$ref"]))
        while todo:
            place = todo.pop()
            if not place or place[:2] in used:
                continue
            if place[0] in DEFS:
                used.add(place[:2])
                todo.extend(resolve(schema, node["$ref"]) for _, node in refs(at(schema, place[:2])))
        for key in DEFS:
            if isinstance(schema.get(key), dict):
                for name in [n for n in schema[key] if (key, n) not in used]:
                    del schema[key][name]
                if not schema[key]:
                    del schema[key]

    def _text_operations(self, here: tuple, node: dict):
        for key in TEXT_KEYS + ("const",):
            if isinstance(node.get(key), str):
                for text in cuts(node[key]):
                    yield self._op(f"shorten {key}", here, lambda n, key=key, text=text: n.update({key: text}))
        values = node.get("enum")
        if isinstance(values, list):
            for i, value in enumerate(values):
                if isinstance(value, str):
                    for text in cuts(value):
                        if text not in values:
                            yield self._op(f"shorten enum/{i}", here,
                                           lambda n, i=i, text=text: n["enum"].__setitem__(i, text))
        for key in MAPS:
            names = node.get(key)
            if key in ("patternProperties", "dependentSchemas", "dependencies") or not isinstance(names, dict):
                continue
            for name in names:
                for text in short_names(name, names):
                    if key == "properties":
                        yield self._op(f"rename property {name}", here,
                                       lambda n, name=name, text=text: rename_property(n, name, text))
                    else:
                        yield self._op(f"rename definition {name}", here,
                                       lambda n, key=key, name=name, text=text: rename_key(n[key], name, text))

    def _tool_text_operations(self):
        taken = {tool_name(tool) for tool in self.doc.tools}
        for index, tool in enumerate(self.doc.tools):
            if not isinstance(tool, dict) or tool_kind(tool) == "schema":
                continue
            here = (index, *body_path(tool))
            holder = at(tool, body_path(tool))
            for key in TEXT_KEYS:
                if isinstance(holder.get(key), str):
                    for text in cuts(holder[key]):
                        yield self._op(f"shorten {key}", here, lambda t, key=key, text=text: t.update({key: text}))
            for key in self._removable_fields(tool, body_path(tool)):
                if isinstance(holder.get(key), (dict, list)) and key != "outputSchema":
                    yield from self._data_operations(here + (key,), holder[key])
            if isinstance(holder.get("name"), str):
                for text in short_names(holder["name"], taken):
                    yield self._op("shorten the tool name", here, lambda t, text=text: t.update(name=text))

