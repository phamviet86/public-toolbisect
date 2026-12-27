import copy
import json
import unittest

import catalogs
import helpers
from helpers import Catalog, dangling
from toolbisect.catalog import CatalogError, make_tool, schema_path, tool_kind
from toolbisect.reduce import Reducer, rename_key, rename_property
from toolbisect.report import redact_tool, remaining
from toolbisect.schema import Doc, Invalid, at, resolve

SHAPES = ["mcp-result", "mcp-list", "rpc", "openai-chat", "openai-responses", "anthropic", "function", "schemas"]


def doc(schema):
    return Doc([{"name": "t", "inputSchema": schema}], ["/tools/0"])


class Shapes(unittest.TestCase):
    def test_same_shape_is_written_back(self):
        tools = catalogs.mcp(catalogs.rng(3), 12)
        for shape in SHAPES:
            document = catalogs.convert(tools, shape)
            catalog = Catalog(copy.deepcopy(document))
            self.assertEqual(json.loads(catalog.encode(catalog.tools)), document)
            self.assertEqual(at(document, tuple(int(p) if p.isdigit() else p for p in catalog.pointer(4).split("/")[1:])),
                             catalog.tools[4])
            self.assertEqual(tool_kind(make_tool(catalog.tools[0], "x")), tool_kind(catalog.tools[0]))

    def test_every_shape_is_reduced(self):
        for shape in SHAPES:
            rng = catalogs.rng(11)
            tools = catalogs.mcp(rng, 40)
            catalogs.plant(rng, tools[23], "enum-type")
            catalog, oracle, _, found = helpers.bisect(catalogs.convert(tools, shape), "enum-type")
            self.assertEqual(found.culprits, [23], shape)
            tool = helpers.reduce_all(catalog, oracle, found)[0].doc.tools[0]
            self.assertEqual(at(tool, schema_path(tool)),
                             {"type": "object", "properties": {"a": {"enum": ["a"]}}}, shape)
            self.assertEqual(tool_kind(tool), tool_kind(catalog.tools[23]))

    def test_builtin_tools_and_bad_input(self):
        self.assertEqual(tool_kind({"type": "web_search"}), "opaque")
        self.assertEqual(tool_kind({"name": "no_schema"}), "opaque")
        for bad in ({}, [], {"tools": []}, 3, {"tools": {}}):
            with self.assertRaises(CatalogError):
                Catalog(bad)


class References(unittest.TestCase):
    def test_pointers_follow_their_target(self):
        base = doc({"type": "object", "properties": {"x": {"anyOf": [{"type": "null"}, {"type": "string"}]},
                                                     "y": {"$ref": "#/properties/x/anyOf/1"},
                                                     "z": {"$ref": "#/$defs/a~1b%20c"}},
                    "required": ["x", "z"], "$defs": {"a/b c": {"type": "integer"}}})
        path = (0, "inputSchema")
        new = base.edit(lambda d: at(d.tools, path)["properties"]["x"]["anyOf"].pop(0))
        self.assertEqual(at(new.tools, path)["properties"]["y"]["$ref"], "#/properties/x/anyOf/0")
        new = new.edit(lambda d: rename_property(at(d.tools, path), "x", "q~/é"))
        schema = at(new.tools, path)
        self.assertEqual(schema["required"], ["q~/é", "z"])
        self.assertEqual(resolve(schema, schema["properties"]["y"]["$ref"]), ("properties", "q~/é", "anyOf", 0))
        new = new.edit(lambda d: rename_key(at(d.tools, path)["$defs"], "a/b c", "n"))
        self.assertEqual(at(new.tools, path)["properties"]["z"]["$ref"], "#/$defs/n")
        with self.assertRaises(Invalid):
            new.edit(lambda d: at(d.tools, path).pop("$defs"))
        self.assertIn("a/b c", at(base.tools, path)["$defs"], "the original must not change")

    def test_every_operation_keeps_references_valid(self):
        for seed in range(6):
            rng = catalogs.rng(seed)
            tools = catalogs.mcp(rng, 1)
            catalogs.plant(rng, tools[0], "oneof-behind-ref")
            for aggressive in (False, True):
                reducer = Reducer(None, tools, ["/0"], aggressive=aggressive)
                applied = 0
                for operation in reducer.single_operations():
                    try:
                        new = reducer.doc.edit(operation.change)
                    except (Invalid, KeyError, IndexError, TypeError):
                        continue
                    applied += 1
                    schema = new.tools[0].get("inputSchema")
                    self.assertEqual(dangling(schema), [], operation.label)
                    self._required_in_step(schema, operation.label)
                self.assertGreater(applied, 20)

    def _required_in_step(self, node, label):
        if isinstance(node, dict):
            if isinstance(node.get("required"), list):
                self.assertLessEqual(set(node["required"]), set(node.get("properties", {})), label)
                self.assertTrue(node["required"], label)
            for child in node.values():
                self._required_in_step(child, label)
        elif isinstance(node, list):
            for child in node:
                self._required_in_step(child, label)

    def test_recursive_references_end(self):
        schema = {"type": "object", "properties": {"n": {"$ref": "#/$defs/A"}},
                  "$defs": {"A": {"type": "object", "properties": {"b": {"$ref": "#/$defs/B"}}},
                            "B": {"type": "object", "properties": {"a": {"$ref": "#/$defs/A"}, "e": {"enum": [1]}}}}}
        catalog, oracle, _, found = helpers.bisect([{"name": "t", "inputSchema": schema}], "enum-type")
        reducer = helpers.reduce_all(catalog, oracle, found)[0]
        self.assertTrue(reducer.minimal)
        self.assertEqual(helpers.survivors(reducer, "enum-type"), [])
        self.assertEqual(dangling(reducer.doc.tools[0]["inputSchema"]), [])
        schema = {"type": "object", "properties": {"self": {"$ref": "#"}, "e": {"enum": [1]}}}
        catalog, oracle, _, found = helpers.bisect([{"name": "t", "inputSchema": schema}], "enum-type")
        self.assertEqual(helpers.reduce_all(catalog, oracle, found)[0].doc.tools[0]["inputSchema"],
                         {"type": "object", "properties": {"e": {"enum": [1]}}})

    def test_malformed_schemas_do_not_crash(self):
        for schema in (None, True, [], "x", {"properties": []}, {"required": "a", "properties": {"a": None}},
                       {"type": 3, "enum": "x"}, {"$ref": 5}, {"$ref": "#/nope"}, {"anyOf": {}, "items": [1, None]},
                       {"$defs": {"a": True}, "properties": {"p": {"$ref": "#/$defs/a"}}}):
            for aggressive in (False, True):
                tools = [{"name": "bad_one", "inputSchema": schema}, *catalogs.mcp(catalogs.rng(0), 3)]
                catalog, oracle, _, found = helpers.bisect(tools, "tool=bad_one")
                reducer = helpers.reduce_all(catalog, oracle, found, aggressive=aggressive)[0]
                self.assertTrue(reducer.minimal)
                redact_tool(reducer.doc.tools[0])


class Reporting(unittest.TestCase):
    def test_original_locations_exist(self):
        rng = catalogs.rng(5)
        tools = catalogs.mcp(rng, 20)
        catalogs.plant(rng, tools[8], "oneof-behind-ref")
        catalog, oracle, _, found = helpers.bisect({"tools": tools}, "oneof-behind-ref")
        reducer = helpers.reduce_all(catalog, oracle, found)[0]
        leaves = remaining(reducer.doc, 0, catalog.document)
        found_one = [leaf["original"] for leaf in leaves if leaf["original"] and "oneOf" in leaf["original"]]
        self.assertTrue(found_one)
        self.assertTrue(found_one[0].startswith("/tools/8/inputSchema/$defs/Step~1Kind/properties/seed/oneOf/"))

    def test_redaction(self):
        secret = "SECRET"
        tool = {"name": "n", "description": secret, "title": secret, "_meta": {"k": secret}, "inputSchema": {
            "type": "object", "$id": secret, "x-note": [secret], "$comment": secret, "properties": {"p": {
                "type": "string", "description": secret, "default": secret, "examples": [secret], "const": secret,
                "enum": [secret, 77, True, {"a": secret}], "pattern": "^a$", "maxLength": 9}}},
            "outputSchema": {"type": "object", "title": secret}}
        clean = redact_tool(tool)
        self.assertNotIn(secret, json.dumps(clean))
        self.assertNotIn("77", json.dumps(clean))
        self.assertEqual(clean["inputSchema"]["properties"]["p"]["pattern"], "^a$")
        self.assertEqual(len(clean["description"]), len(secret))
        chat = {"type": "function", "function": {"name": "n", "description": secret, "strict": True,
                                                 "parameters": {"type": "object", "description": secret}}}
        self.assertNotIn(secret, json.dumps(redact_tool(chat)))
        self.assertIs(redact_tool(chat)["function"]["strict"], True)


if __name__ == "__main__":
    unittest.main()
