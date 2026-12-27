"""A mutable view of tools for the reducer: schema positions, `$ref` upkeep, origins."""

from __future__ import annotations

from urllib.parse import quote, unquote

from .catalog import schema_path

SINGLE = ("items", "additionalItems", "contains", "additionalProperties", "unevaluatedItems",
          "unevaluatedProperties", "propertyNames", "not", "if", "then", "else", "contentSchema")
LISTS = ("allOf", "anyOf", "oneOf", "prefixItems", "items")
MAPS = ("properties", "patternProperties", "dependentSchemas", "$defs", "definitions")
DEFS = ("$defs", "definitions")
# Values of these keywords are plain data, never schemas.


class Invalid(Exception):
    """An edit that would leave a dangling `$ref` or cannot be applied."""


def escape(token) -> str:
    return str(token).replace("~", "~0").replace("/", "~1")


def pointer(path) -> str:
    return "".join("/" + escape(p) for p in path)


def at(root, path):
    for key in path:
        root = root[key]
    return root


def children(node: dict):
    """Yield (path from node, child) for every subschema position, `$defs` last."""
    for key, value in node.items():
        if key in SINGLE and isinstance(value, (dict, bool)):
            yield (key,), value
        elif key in LISTS and isinstance(value, list):
            for index, child in enumerate(value):
                yield (key, index), child
        elif key in MAPS and key not in DEFS and isinstance(value, dict):
            for name, child in value.items():
                yield (key, name), child
    for key in DEFS:
        if isinstance(node.get(key), dict):
            for name, child in node[key].items():
                yield (key, name), child


def walk(schema, path=()):
    """Yield (path, node) for every object schema, parents first."""
    if isinstance(schema, dict):
        yield path, schema
        for step, child in children(schema):
            yield from walk(child, path + step)


def resolve(root, ref: str):
    """The path a local JSON Pointer `$ref` names, or None when it is not local or is dangling."""
    if ref == "#":
        return ()
    if not ref.startswith("#/"):
        return None
    path, here = [], root
    for token in unquote(ref[1:]).split("/")[1:]:
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(here, dict) and token in here:
            path.append(token)
        elif isinstance(here, list) and token.isdigit() and int(token) < len(here):
            path.append(int(token))
        else:
            return None
        here = here[path[-1]]
    return tuple(path)


def make_ref(path) -> str:
    return "#" + quote(pointer(path), safe="/~!$&'()*+,;=:@-._")


def refs(schema):
    """Yield (path, node) for every schema object with a string `$ref`."""
    for path, node in walk(schema):
        if isinstance(node.get("$ref"), str):
            yield path, node


def container_paths(root) -> dict[int, tuple]:
    found, stack = {}, [((), root)]
    while stack:
        path, value = stack.pop()
        if isinstance(value, (dict, list)):
            found[id(value)] = path
            items = value.items() if isinstance(value, dict) else enumerate(value)
            stack.extend((path + (key,), child) for key, child in items)
    return found


def dangling(schema) -> list[str]:
    return [node["$ref"] for _, node in refs(schema)
            if node["$ref"].startswith("#/") and resolve(schema, node["$ref"]) is None]


class Doc:
    """A list of tools, with the original location of every container inside them."""

    def __init__(self, tools: list, origins: list[str]):
        self.origin: dict[int, str] = {}
        self.tools = [self._copy(tool, where) for tool, where in zip(tools, origins)]

    def _copy(self, value, where: str | None, old: dict[int, str] | None = None):
        if isinstance(value, dict):
            place = where if old is None else old.get(id(value))
            new = {key: self._copy(child, None if place is None else f"{place}/{escape(key)}", old)
                   for key, child in value.items()}
        elif isinstance(value, list):
            place = where if old is None else old.get(id(value))
            new = [self._copy(child, None if place is None else f"{place}/{i}", old)
                   for i, child in enumerate(value)]
        else:
            return value
        if place is not None:
            self.origin[id(new)] = place
        return new

    def clone(self) -> "Doc":
        new = Doc([], [])
        new.tools = [new._copy(tool, None, self.origin) for tool in self.tools]
        return new

    def schema_roots(self) -> list[tuple]:
        """(tool index, path to schema) for the input schema and `outputSchema` of every tool."""
        found = []
        for index, tool in enumerate(self.tools):
            path = schema_path(tool)
            if path is not None and isinstance(at(tool, path), dict):
                found.append((index, *path))
            if path and isinstance(tool.get("outputSchema"), dict):
                found.append((index, "outputSchema"))
        return found

    def edit(self, change) -> "Doc":
        """A copy with `change(copy)` applied and local references kept pointing at their target."""
        new = self.clone()
        before = []
        for root_path in new.schema_roots():
            root = at(new.tools, root_path)
            links = []
            for _, holder in refs(root):
                path = resolve(root, holder["$ref"])
                if path is not None:
                    links.append((holder, holder["$ref"], at(root, path), path))
            if links:
                before.append((root_path, links))
        change(new)
        for root_path, links in before:
            try:
                root = at(new.tools, root_path)
            except (KeyError, IndexError):
                continue
            if not isinstance(root, dict):
                continue
            places = container_paths(root)
            for holder, ref, target, path in links:
                if id(holder) not in places or holder.get("$ref") != ref:
                    continue
                if isinstance(target, (dict, list)):
                    if id(target) not in places:
                        raise Invalid("the target of a $ref is gone")
                    if places[id(target)] != path:
                        holder["$ref"] = make_ref(places[id(target)])
                elif resolve(root, ref) is None:
                    raise Invalid("the target of a $ref is gone")
        return new
