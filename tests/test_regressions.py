"""One test for each problem found in the review of 0.1.0."""

import json
import os
import sys
import time
import unittest

from helpers import Catalog, InProcess, Reducer, Search, dangling
from test_cli import Case
from toolbisect.catalog import tool_kind
from toolbisect.oracle import OTHER, UNDECIDED, Oracle, execute
from toolbisect.reduce import measure
from toolbisect.report import KEYWORDS, anonymize, describe, markdown, redact_schema, redact_tool, shareable
from toolbisect.schema import LISTS, MAPS, SINGLE, Doc


def tool(name, schema=None):
    return {"name": name, "inputSchema": {} if schema is None else schema}


class Function(InProcess):
    """An oracle around fn(tools, payload) -> exit code or (exit code, output)."""

    def __init__(self, catalog, fn, **options):
        super().__init__(catalog, "", **options)
        self.fn = fn

    def _run_once(self, payload, attempt):
        self.calls += 1
        answer = self.fn(json.loads(payload), payload)
        code, output = answer if isinstance(answer, tuple) else (answer, "")
        return {"code": int(code), "timeout": False, "output": output,
                "matched": bool(self.expect and self.expect.search(output))}


def search(tools, fn, **options):
    catalog = Catalog(tools)
    oracle = Function(catalog, fn, **options)
    return oracle, Search(catalog, oracle).run()


def reducer_for(tools, fn, **options):
    reducer = Reducer(Function(Catalog(tools), fn, **options), tools, [f"/{i}" for i in range(len(tools))])
    reducer.run()
    return reducer


class Redaction(unittest.TestCase):
    SECRET = {"description": "SECRET", "default": {"SECRET": ["SECRET", 98765]}, "const": {"SECRET": "SECRET"},
              "enum": ["SECRET", {"SECRET": "SECRET"}], "examples": [{"SECRET": 98765}], "SECRET": "SECRET",
              "x-internal": {"SECRET": "SECRET"}, "type": "SECRET", "$ref": "https://SECRET/x", "$schema": "SECRET",
              "minimum": "SECRET", "required": {"SECRET": "SECRET"}, "format": {"SECRET": "SECRET"},
              "nullable": "SECRET", "title": "SECRET", "$comment": "SECRET", "$id": "SECRET"}

    def assertClean(self, value, where):
        for word in ("SECRET", "98765"):
            self.assertNotIn(word, json.dumps(value), where)

    def test_every_schema_position(self):
        self.assertClean(redact_schema(self.SECRET), "root")
        for keyword in sorted(KEYWORDS):
            for value in (self.SECRET, [self.SECRET], {"n": self.SECRET}, [[self.SECRET]], "SECRET"):
                if isinstance(value, str) and keyword in ("format", "pattern", "$anchor", "$dynamicRef",
                                                          "$dynamicAnchor", "$recursiveRef"):
                    continue  # documented as visible
                if keyword in MAPS or keyword == "dependentRequired" or keyword == "required":
                    if value == self.SECRET:
                        continue  # its keys are names, which are documented as visible
                self.assertClean(redact_schema({keyword: value}), (keyword, value))
        for keyword in (*SINGLE, *LISTS, *MAPS):  # two levels down
            nested = {"n": self.SECRET} if keyword in MAPS else [self.SECRET] if keyword in LISTS else self.SECRET
            for outer in (*SINGLE, *MAPS):
                inner = {keyword: nested}
                self.assertClean(redact_schema({outer: {"n": inner} if outer in MAPS else inner}), (outer, keyword))

    def test_schema_valued_dependencies(self):
        clean = redact_schema({"dependencies": {"a": {"description": "SECRET", "enum": ["SECRET"]}, "b": ["a"]}})
        self.assertEqual(clean["dependencies"]["b"], ["a"])
        self.assertEqual(clean["dependencies"]["a"]["enum"], ["v1"])
        self.assertClean(clean, "dependencies")

    def test_tool_fields(self):
        self.assertClean(redact_tool({"name": "n", "SECRET": "SECRET", "_meta": {"SECRET": 98765}, "icons": ["SECRET"],
                                      "annotations": {"title": "SECRET"}, "inputSchema": self.SECRET,
                                      "outputSchema": self.SECRET}), "mcp")
        self.assertClean(redact_tool({"type": "function", "SECRET": 1, "function": {
            "name": "n", "SECRET": "SECRET", "parameters": self.SECRET}}), "openai")
        self.assertClean(redact_tool(["SECRET"]), "not a tool")
        self.assertClean(redact_tool(self.SECRET), "bare schema")

    def test_anonymize_covers_every_list_of_names(self):
        doc = Doc([tool("SECRET", {"type": "object", "properties": {"SECRETa": {"$ref": "#/$defs/SECRETd"}},
                                   "required": ["SECRETa", "SECRETb"], "dependentRequired": {"SECRETa": ["SECRETc"]},
                                   "dependencies": {"SECRETa": {"required": ["SECRETe"]}, "SECRETf": ["SECRETa"]},
                                   "$defs": {"SECRETd": {"type": "string"}}})], ["/0"])
        hidden = anonymize(doc).tools
        self.assertClean(hidden, "names")
        self.assertEqual(dangling(hidden[0]["inputSchema"]), [])


class Reduction(unittest.TestCase):
    def test_equal_length_names_do_not_alternate(self):
        names = [*"abcdefghijklmnopqrstuvwxyz", "aa"]
        tools = [tool("t", {"type": "object", "properties": {n: {"type": "string"} for n in names}})]
        reducer = reducer_for(tools, lambda t, _: len(t[0]["inputSchema"].get("properties", {})) >= 27, max_calls=None)
        self.assertTrue(reducer.minimal)
        self.assertEqual(len(reducer.doc.tools[0]["inputSchema"]["properties"]), 27)
        self.assertLess(reducer.oracle.calls, 500)

    def test_every_accepted_step_lowers_the_measure(self):
        import catalogs
        for seed in range(10):
            rng = catalogs.rng(seed)
            tools = catalogs.mcp(rng, 1)
            catalogs.plant(rng, tools[0], "oneof-behind-ref")
            sizes = []
            reducer = Reducer(InProcess(Catalog(tools), "oneof-behind-ref"), tools, ["/0"])
            attempt = reducer.attempt

            def watched(operation):
                done = attempt(operation)
                sizes.append(measure(reducer.doc.tools))
                self.assertLessEqual(sizes[-1][1], len(json.dumps(tools, separators=(",", ":"), ensure_ascii=False)))
                self.assertTrue(not done or len(sizes) < 2 or sizes[-1] < sizes[-2])
                return done
            reducer.attempt = watched
            reducer.run()

    def test_nested_references_do_not_explode(self):
        defs = {f"d{i}": {"type": "object", "properties": {"a": {"$ref": f"#/$defs/d{i + 1}"},
                                                           "b": {"$ref": f"#/$defs/d{i + 1}"}}} for i in range(12)}
        defs["d12"] = {"type": "string"}
        tools = [tool("t", {"type": "object", "properties": {"p": {"$ref": "#/$defs/d0"}}, "$defs": defs})]
        reducer = reducer_for(tools, lambda t, p: p.count(b"$ref") + p.count(b'"string"') >= 12, max_calls=20000)
        self.assertTrue(reducer.minimal)

    def test_undecided_step_is_not_minimal(self):
        tools = [tool("t", {"type": "object", "title": "x", "properties": {}})]
        for expect, code, minimal in ((None, 125, False), ("wanted", 1, True)):
            def fn(t, payload):
                return (1, "wanted") if b"title" in payload else (code, "something else")
            reducer = reducer_for(tools, fn, expect=expect)
            self.assertEqual(reducer.minimal, minimal)
            self.assertEqual(reducer.undecided_steps > 0, not minimal)

    def test_references_in_schema_valued_dependencies(self):
        schema = {"type": "object", "properties": {"p": {"type": "string"}, "q": {"type": "string"}},
                  "dependencies": {"p": {"properties": {"q": {"$ref": "#/$defs/Long"}}}, "q": ["p"]},
                  "$defs": {"Long": {"type": "string", "minLength": 2}, "Unused": {"type": "null"}}}
        reducer = Reducer(None, [tool("t", schema)], ["/0"], aggressive=True)
        for operation in reducer.single_operations():
            candidate = reducer.candidate(operation)
            if candidate is not None:
                left = candidate.tools[0]["inputSchema"]
                self.assertEqual(dangling(left), [], operation.label)
        reducer = reducer_for([tool("t", schema)], lambda t, p: b"minLength" in p and b"dependencies" in p)
        self.assertTrue(reducer.minimal)
        self.assertEqual(dangling(reducer.doc.tools[0]["inputSchema"]), [])

    def test_references_below_unknown_keywords(self):
        schema = {"type": "object", "x-form": {"f": {"$ref": "#/$defs/A"}}, "$defs": {"A": {"type": "string"}}}
        reducer = reducer_for([tool("t", schema)], lambda t, p: b"x-form" in p)
        self.assertIn("$defs", reducer.doc.tools[0]["inputSchema"])

    def test_missing_is_checked(self):
        reducer = reducer_for([tool("t", {"title": "x"})], lambda t, p: any("type" not in x["inputSchema"] for x in t))
        self.assertTrue(reducer.missing)
        reducer = reducer_for([tool("bad", {"title": "x"})], lambda t, p: any(x["name"] == "bad" for x in t))
        self.assertEqual(reducer.doc.tools[0]["inputSchema"], {})
        self.assertFalse(reducer.missing)


class Diagnosis(unittest.TestCase):
    def test_byte_limit_is_not_called_a_count_limit(self):
        _, found = search([tool(n) for n in "abcde"], lambda t, p: len(p) > 130)
        self.assertEqual([c["kind"] for c in found.combinations], ["ambiguous-limit"])
        self.assertTrue(found.combinations[0]["by_size"])
        self.assertIn("could not tell which", describe(found.combinations[0]))
        tools = [tool(f"t{i}", {"type": "object", "description": "d" * 200}) for i in range(40)]
        for limit in (700, 3000, 9000):
            _, found = search(tools, lambda t, p: len(p) > limit)
            self.assertEqual([c["kind"] for c in found.combinations], ["size-limit"], limit)
        for limit in (1, 2, 39):
            _, found = search(tools, lambda t, p: len(t) > limit)
            self.assertEqual([(c["kind"], c["accepted"]) for c in found.combinations], [("count-limit", limit)])

    def test_limit_on_one_tool_is_not_called_a_size_limit(self):
        def fn(t, _):
            if 2 <= len(t) <= 4:
                return 125
            names = {x["name"] for x in t}
            return {"t0", "t1"} <= names or any(len(json.dumps(x, separators=(",", ":"))) > 180 for x in t)
        tools = [tool(f"t{i}", {"type": "object", "description": "d" * 90}) for i in range(5)]
        _, found = search(tools, fn)  # one probe padded to the size of five tools breaks the limit on one tool
        self.assertEqual([c["kind"] for c in found.combinations], ["ambiguous-limit"])

    def test_undecided_probes_are_not_called_accepted(self):
        def fn(t, _):
            if any(x["name"].startswith("probe_") for x in t) and len(t) in (2, 3):
                return 125
            return len(t) > 3
        _, found = search([tool(f"tool{i}") for i in range(8)], fn)
        for item in found.combinations:
            if item["kind"] == "count-limit":
                self.assertEqual((item["accepted"], item["rejected"]), (1, 4))

    def test_three_verdicts_for_the_redacted_form(self):
        tools = [tool("t", {"type": "object", "title": "private"})]
        for code, output, verdict, words in ((125, "", UNDECIDED, "was undecided"), (0, "", "accepted", "is accepted"),
                                             (1, "else", OTHER, "with another error")):
            def fn(t, payload):
                return (1, "wanted") if b"private" in payload else (code, output)
            reducer = Reducer(Function(Catalog(tools), fn, expect="wanted"), tools, ["/0"])
            for anonymous in (False, True):
                share = shareable(reducer, reducer.oracle, anonymous)
                self.assertEqual(share["verdict"], verdict)
                self.assertEqual(share["names"], "replaced" if anonymous else "kept")
            item = {"name": "t", "output": "", "reduced_output": "", "reduced": tools, "minimal": True, "missing": False,
                    "shareable": share}
            report = markdown({"anonymize_names": True, "tools": 1, "shapes": ["mcp"], "calls": 1, "cached": 0,
                               "culprits": [item], "combinations": [], "complete": True, "notes": []})
            self.assertIn(words, report)

    def test_overlapping_conflicts(self):
        for conflicts in ([{0, 1}, {1, 2}], [{0, 5}, {1, 5}, {2, 5}, {3, 5}], [{0, 1}, {1, 2}, {0, 2}]):
            def fn(t, _):
                present = {int(x["name"][1:]) for x in t if x["name"].startswith("t")}
                return any(c <= present for c in conflicts)
            _, found = search([tool(f"t{i}", {"type": "object"}) for i in range(8)], fn)
            self.assertEqual(sorted(sorted(c["tools"]) for c in found.combinations), sorted(map(sorted, conflicts)))
            self.assertTrue(all(c["exact"] and c["kind"] == "interaction" for c in found.combinations))
            self.assertFalse(fn([tool(f"t{i}") for i in found.clean], b""))

    def test_type_lists_are_bare_schemas(self):
        self.assertEqual(tool_kind({"type": ["string", "null"]}), "schema")
        for odd in ({"type": {}}, {"type": 3}, {"name": [], "type": []}):
            tool_kind(odd)


class Commands(Case):
    def test_expect_sees_the_whole_output(self):
        import re
        code = "print('a' * 70000 + 'TARGET' + 'b' * 70000)"
        for pattern, matched in (("TARGET", True), (r"\[\.\.\.\]", False)):
            run = execute([sys.executable, "-c", code], 20, re.compile(pattern))
            self.assertIs(run["matched"], matched)
            self.assertLess(len(run["output"]), 140000)

    def test_large_files_are_part_of_the_cache_key(self):
        catalog, script = Catalog([tool("a")]), self.path("big.py", "x" * (3 << 20) + "1")
        first = Oracle(catalog, [script, "{file}"]).salt
        self.path("big.py", "x" * (3 << 20) + "2")
        self.assertNotEqual(first, Oracle(catalog, [script, "{file}"]).salt)

    def test_only_decided_runs_are_cached(self):
        catalog = Catalog([tool("a")])
        for expect, code, kept in ((None, 1, 1), ("wanted", 1, 0), (None, 125, 0), (None, 0, 1)):
            folder = self.path(f"cache-{expect}-{code}")
            oracle = Oracle(catalog, [sys.executable, "-c", f"import sys; print('limit'); sys.exit({code})", "{file}"],
                            expect=expect, cache_dir=folder)
            oracle.test([tool("a")])
            oracle.close()
            with open(os.path.join(folder, "cache.jsonl"), encoding="utf-8") as handle:
                self.assertEqual(len(handle.readlines()), kept, (expect, code))

    def test_changed_error_is_shown(self):
        catalog = self.path("c.json", [tool("t", {"type": "object", "title": "x"})])
        script = self.path("t.py", "import sys; text = open(sys.argv[1]).read()\n"
                                   "print('bad title' if 'title' in text else 'bad tool'); sys.exit('object' in text)")
        done = self.cli("run", catalog, "--include-output", "--out", "o", "--", sys.executable, script, "{file}")
        with open(self.path("o/report.md"), encoding="utf-8") as handle:
            report = handle.read()
        for shown in (done.stdout, report):
            self.assertIn("bad title", shown)
            self.assertIn("bad tool", shown)
            self.assertIn("changed during the reduction", shown)

    def test_saved_catalogs_have_the_tested_bytes(self):
        tools = [tool(f"t{i}", {"type": "object", "description": "d" * 100}) for i in range(30)]
        script = self.path("t.py", "import os, sys; sys.exit(os.path.getsize(sys.argv[1]) > 2000)")
        self.cli("run", self.path("c.json", {"tools": tools}), "--out", "o", "--", sys.executable, script, "{file}")
        size = os.path.getsize(self.path("o/clean.json"))
        self.assertTrue(1000 < size <= 2000, size)

    def test_runaway_output_is_undecided(self):
        from toolbisect import oracle
        cap, oracle.OUTPUT_CAP = oracle.OUTPUT_CAP, 1 << 20
        try:
            run = execute([sys.executable, "-c", "while True: print('x' * 10000)"], 20)
        finally:
            oracle.OUTPUT_CAP = cap
        self.assertIsNone(run["code"])


SERVER = """import json, sys, time
mode = sys.argv[1]
for line in sys.stdin:
    m = json.loads(line)
    def reply(**body): print(json.dumps({"jsonrpc": "2.0", "id": m["id"], **body}), flush=True)
    if m["method"] == "server/discover":
        reply(error={"code": -32601, "message": "no"})
    elif m["method"] == "initialize":
        if mode == "ping":
            print(json.dumps({"jsonrpc": "2.0", "id": "x" * 200000, "method": "ping"}), flush=True)
            time.sleep(60)
        while mode == "flood":
            print(json.dumps({"jsonrpc": "2.0", "method": "notifications/message"}), flush=True)
        while mode == "line":
            sys.stdout.write("x" * 100000)
        reply(result={"protocolVersion": "2025-11-25"})
    elif m["method"] == "tools/list" and mode == "deep":
        print('{"id": %d, "result": %s1%s}' % (m["id"], "[" * 200000, "]" * 200000), flush=True)
    elif m["method"] == "tools/list":
        reply(result={"tools": [], "nextCursor": {"a": 1} if mode == "cursor" else "y" * 2000000})
        time.sleep(60)
"""


class Fetch(Case):
    def test_hostile_servers_end_cleanly_and_in_time(self):
        script = self.path("server.py", SERVER)
        for mode, message in (("ping", "within 1 s"), ("write", "stopped reading"), ("flood", "within 1 s"),
                              ("line", "bytes in one message|within 1 s"), ("deep", "within 1 s"),
                              ("cursor", "nextCursor that is not a string")):
            with self.subTest(mode=mode):
                start = time.monotonic()
                done = self.cli("fetch", "--timeout", "1", "--", sys.executable, script, mode, code=2)
                self.assertRegex(done.stderr, message)
                self.assertNotIn("Traceback", done.stderr)
                self.assertLess(time.monotonic() - start, 12)


del Case  # otherwise its tests would be collected here too


if __name__ == "__main__":
    unittest.main()
