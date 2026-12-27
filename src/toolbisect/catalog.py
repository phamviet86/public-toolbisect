"""Reading and writing tool catalogs without changing their shape."""

from __future__ import annotations

import codecs
import copy
import json

JSON_TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}
SCHEMA_HINTS = {"properties", "anyOf", "oneOf", "allOf", "$ref", "enum", "const", "items",
                "$schema", "$defs", "definitions", "not", "required", "additionalProperties"}


class CatalogError(ValueError):
    pass


def tool_kind(item) -> str:
    """Name the shape of one entry of a tools array."""
    if not isinstance(item, dict):
        return "opaque"
    if isinstance(item.get("function"), dict):
        return "openai-chat"
    if "inputSchema" in item:
        return "mcp"
    if "input_schema" in item:
        return "anthropic"
    if "parameters" in item:
        return "openai-responses" if item.get("type") == "function" else "function"
    if isinstance(item.get("name"), str):
        return "opaque"  # a provider's built-in tool, or a tool without any schema
    kind = item.get("type")
    if isinstance(kind, list) or (isinstance(kind, str) and kind in JSON_TYPES) or SCHEMA_HINTS & set(item):
        return "schema"
    return "opaque"


SCHEMA_KEY = {"openai-chat": "parameters", "mcp": "inputSchema", "anthropic": "input_schema",
              "openai-responses": "parameters", "function": "parameters"}


def body_path(item) -> tuple:
    """Path from a tool to the object that holds its name and schema."""
    return ("function",) if tool_kind(item) == "openai-chat" else ()


def body(item) -> dict:
    return item["function"] if tool_kind(item) == "openai-chat" else item


def schema_path(item) -> tuple | None:
    """Path from a tool to its input schema, or None when it has none."""
    kind = tool_kind(item)
    if kind == "schema":
        return ()
    key = SCHEMA_KEY.get(kind)
    if key is None or key not in body(item):
        return None
    return body_path(item) + (key,)


def tool_name(item, index: int | None = None) -> str:
    if isinstance(item, dict) and tool_kind(item) != "schema":
        name = body(item).get("name")
        if isinstance(name, str):
            return name
    return f"(unnamed #{index})" if index is not None else "(unnamed)"


def make_tool(like, name: str, padding: int = 0, comment: bool = False) -> dict:
    """A small plain tool, in the same shape as `like`, that any validator should accept.

    `padding` characters go into the description or, with `comment`, into a `$comment`.
    """
    description = "Probe." + ("" if comment else "x" * padding)
    schema = {"type": "object", "properties": {}}
    if comment:
        schema["$comment"] = "x" * padding
    kind = tool_kind(like)
    if kind == "schema":
        return {**schema, "description": description}
    if kind == "openai-chat":
        return {"type": "function",
                "function": {"name": name, "description": description, "parameters": schema}}
    if kind == "openai-responses":
        return {"type": "function", "name": name, "description": description, "parameters": schema}
    if kind == "function":
        return {"name": name, "description": description, "parameters": schema}
    if kind == "anthropic":
        return {"name": name, "description": description, "input_schema": schema}
    return {"name": name, "description": description, "inputSchema": schema}


def _escape(error):
    """Write what an encoding cannot hold, such as half of an emoji, as JSON `\\uXXXX` escapes."""
    if not isinstance(error, UnicodeEncodeError):
        raise error
    units = error.object[error.start:error.end].encode("utf-16-be", "surrogatepass").hex()
    return "".join("\\u" + units[i:i + 4] for i in range(0, len(units), 4)), error.end


codecs.register_error("json-escape", _escape)


def dumps(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "json-escape")


class Catalog:
    """A parsed catalog: the tools, and the document they came in."""

    def __init__(self, document):
        self.document = document
        self.path: tuple = ()
        if isinstance(document, list):
            tools = document
        elif isinstance(document, dict) and isinstance(document.get("tools"), list):
            tools, self.path = document["tools"], ("tools",)
        elif (isinstance(document, dict) and isinstance(document.get("result"), dict)
              and isinstance(document["result"].get("tools"), list)):
            tools, self.path = document["result"]["tools"], ("result", "tools")
        else:
            raise CatalogError("expected a JSON array of tools, or an object with a `tools` array")
        if not tools:
            raise CatalogError("the catalog has no tools")
        self.tools = tools

    @classmethod
    def load(cls, path: str) -> "Catalog":
        try:
            with open(path, encoding="utf-8-sig") as handle:
                return cls(json.load(handle))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
            raise CatalogError(f"cannot read {path}: {error}") from error

    @property
    def kinds(self) -> list[str]:
        return sorted({tool_kind(t) for t in self.tools})

    @property
    def next_cursor(self) -> bool:
        holder = self.document
        if self.path[:1] == ("result",):
            holder = self.document["result"]
        return isinstance(holder, dict) and holder.get("nextCursor") is not None

    def with_tools(self, tools: list):
        """The same document with another tools array."""
        if not self.path:
            return tools
        new = copy.copy(self.document)
        if self.path == ("tools",):
            new["tools"] = tools
        else:
            new["result"] = {**new["result"], "tools": tools}
        return new

    def encode(self, tools: list) -> bytes:
        return dumps(self.with_tools(tools))

    def pointer(self, index: int) -> str:
        return "".join("/" + p for p in self.path) + f"/{index}"
