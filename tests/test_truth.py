"""Random validators with planted rules: whatever the search states must be true.

`TRUTH_SEEDS=20000 python3 -m unittest tests/test_truth.py` runs more seeds than the default.
"""

import argparse
import hashlib
import json
import os
import random
import re
import unittest

from helpers import Catalog, Reducer, Search
from toolbisect.catalog import dumps
from toolbisect.cli import _result
from toolbisect.oracle import ACCEPT, OTHER, REJECT, UNDECIDED, BudgetExhausted, Oracle
from toolbisect.report import markdown, text
from toolbisect.search import NotReproduced

SEEDS = int(os.environ.get("TRUTH_SEEDS", "3000"))


class Validator:
    """Rules drawn at random. `fault` is the truth; `code` is what the test command shows of it."""

    def __init__(self, rng):
        count = rng.choice([1, 2, 3, 5, 8, 13, 30, 60])
        ids = range(count)
        shapes = [lambda i: {"type": "object", "properties": {"p": {"type": "string"}}, "$comment": f"id{i};"},
                  lambda i: {"$comment": f"id{i};"},
                  lambda i: {"type": "object", "$comment": f"id{i};", "properties": {
                      "text": {"type": "string", "description": "d" * rng.randint(0, 300)}}}]
        shape = rng.choice(shapes)
        self.tools = [{"name": f"tool{i}", "inputSchema": shape(i)} for i in ids]
        size = len(dumps(self.tools))
        self.faulty = set(rng.sample(ids, min(count, rng.choice([0, 0, 0, 1, 1, 2, 4]))))
        self.conflicts = [set(rng.sample(ids, k)) for k in rng.choice([[], [], [2], [2, 2], [2, 2], [3], [2, 2, 3]])
                          if k <= count]
        if len(self.conflicts) > 1 and rng.random() < .5:  # overlapping conflicts
            shared = min(self.conflicts[0])
            self.conflicts[1] = {shared, rng.choice(ids)}
            self.conflicts = [c for c in self.conflicts if len(c) > 1]
        self.max_count = rng.randint(1, max(1, count - 1)) if rng.random() < .35 else None
        self.max_bytes = rng.randint(size // 3, size - 1) if rng.random() < .35 else None
        self.unique = rng.random() < .3
        if rng.random() < .3 and count > 2:
            for _ in range(rng.choice([1, 2])):
                a, b = rng.sample(ids, 2)
                self.tools[b]["name"] = self.tools[a]["name"]
        # Limits on one tool: they catch padded probe tools and can look like a limit on the catalog.
        self.max_description = rng.choice([40, 200, 1024]) if rng.random() < .2 else None
        self.max_tool = max(len(dumps(t)) for t in self.tools) + rng.choice([0, 30, 200]) if rng.random() < .2 else None
        self.noise = rng.choice(["none", "none", "none", "hash", "hash", "tool", "count", "probe", "small"])
        self.level = rng.choice([3, 5, 12])
        self.odd = rng.randrange(count)
        self.other = rng.choice([None, None, "faulty", "conflict", "count"])  # reported as another error

    def fault(self, tools):
        text = dumps(tools).decode()
        ids = set(map(int, re.findall(r"id(\d+);", text)))
        names = [t.get("name") for t in tools]
        if ids & self.faulty:
            return "faulty"
        if any(c <= ids for c in self.conflicts):
            return "conflict"
        if self.unique and len(set(names)) < len(names):
            return "duplicate"
        if self.max_count is not None and len(tools) > self.max_count:
            return "count"
        if self.max_bytes is not None and len(dumps(tools)) > self.max_bytes:
            return "bytes"
        if self.max_description and any(len(t.get("description", "")) > self.max_description for t in tools):
            return "description"
        if self.max_tool and any(len(dumps(t)) > self.max_tool for t in tools):
            return "tool-bytes"
        return None

    def skipped(self, tools):
        payload = dumps(tools)
        if self.noise == "hash":
            return hashlib.sha256(payload).digest()[0] % self.level == 0
        if self.noise == "tool":
            return f"id{self.odd};".encode() in payload and len(tools) < 4
        if self.noise == "count":
            return len(tools) % self.level == 2
        if self.noise == "probe":
            return b"probe_" in payload and hashlib.sha256(payload).digest()[0] % 2 == 0
        if self.noise == "small":
            return len(tools) in (1, 2) and self.level == 3
        return False

    def verdict(self, tools):
        if self.skipped(tools):
            return UNDECIDED
        fault = self.fault(tools)
        return ACCEPT if fault is None else OTHER if fault == self.other else REJECT


class RandomOracle(Oracle):
    def __init__(self, catalog, validator, **options):
        super().__init__(catalog, ["{file}"], expect="wanted" if validator.other else None, **options)
        self.validator = validator

    def _run_once(self, payload, attempt):
        if self.calls >= self.max_calls:
            raise BudgetExhausted
        self.calls += 1
        tools = json.loads(payload)
        verdict = self.validator.verdict(tools)
        code = {UNDECIDED: 125, ACCEPT: 0}.get(verdict, 1)
        return {"code": code, "timeout": False, "matched": verdict == REJECT, "output": str(self.validator.fault(tools))}


class Truth(unittest.TestCase):
    def check(self, seed):
        rng = random.Random(seed)
        validator = Validator(rng)
        tools, fault = validator.tools, validator.fault
        catalog = Catalog(tools)
        oracle = RandomOracle(catalog, validator, max_calls=rng.choice([5, 25, 80, 3000, 3000, 3000, 3000]))
        search = Search(catalog, oracle)
        found, stopped, reducers = search.found, None, {}

        def tested(item):  # a tool set aside for its name comes back under another one
            return [search.distinct[i] if i in item.get("renamed", {}) else tools[i] for i in item["tools"]]

        try:
            search.run()
            for n, i in enumerate(found.culprits[:2]):
                reducers[0, n] = Reducer(oracle, [tools[i]], [f"/{i}"])
                reducers[0, n].run()
            for n, item in enumerate(found.combinations[:2]):
                if 1 < len(item["tools"]) <= 3:
                    reducers[1, n] = Reducer(oracle, tested(item), [f"/{i}" for i in item["tools"]])
                    reducers[1, n].run()
        except NotReproduced:
            self.assertTrue(validator.verdict(tools) != REJECT or validator.verdict([]) != ACCEPT)
            return ("not reproduced",)
        except BudgetExhausted:
            stopped = "budget"
            self.assertLessEqual(oracle.calls, oracle.max_calls)
        self.assertLess(oracle.calls, 3000, "the search should not need this many calls")

        def verdict(ids):
            return validator.verdict([tools[i] for i in ids])

        def true_fault(ids):
            return fault([tools[i] for i in ids])

        def without(group, i):
            return group[:i] + group[i + 1:]

        kinds = []
        for i in found.culprits:
            self.assertEqual(verdict([i]), REJECT)
        for i, stated in found.unresolved.items():
            self.assertEqual(verdict([i]), stated)
        for item in found.combinations:
            kind, group = item["kind"], tested(item)
            kinds.append(kind)
            if item.get("exact"):
                for i in range(len(group)):
                    self.assertEqual(validator.verdict(without(group, i)), ACCEPT)
            if group:
                self.assertEqual(validator.verdict(group), REJECT)
            if kind == "duplicate-name":
                self.assertEqual(fault(group), "duplicate")
            elif kind == "count-limit":
                self.assertIsNotNone(validator.max_count)
                self.assertLessEqual(item["accepted"], validator.max_count)
                self.assertGreater(item["rejected"], validator.max_count)
            elif kind == "size-limit":
                self.assertIsNotNone(validator.max_bytes)
                self.assertLessEqual(item["accepted_bytes"], validator.max_bytes)
                self.assertGreater(item["rejected_bytes"], validator.max_bytes)
            elif kind == "ambiguous-limit":
                self.assertTrue(item["by_count"] or item["by_size"])
                if item["by_count"]:
                    self.assertLess(item["accepted"], item["rejected"])
                if item["by_size"]:
                    self.assertLess(item["accepted_bytes"], item["rejected_bytes"])
            elif kind == "interaction":
                if item["exact"]:
                    self.assertIn(fault(group), ("conflict", "duplicate"))
            else:
                self.assertEqual(kind, "unexplained")
        if found.clean is not None:
            self.assertEqual(verdict(found.clean), ACCEPT)
        if found.complete:
            alone = [i for i in range(len(tools)) if true_fault([i]) is not None]
            self.assertEqual(sorted(found.culprits), alone, "complete, but a culprit is missing")
            self.assertEqual(found.unresolved, {})
        for reducer in reducers.values():
            self.assertEqual(validator.verdict(reducer.doc.tools), REJECT)
            if reducer.minimal:
                for operation in reducer.single_operations():
                    candidate = reducer.candidate(operation)
                    if candidate is not None:
                        self.assertIn(validator.verdict(candidate.tools), (ACCEPT, OTHER), operation.label)
            if not reducer.minimal and not stopped:
                self.assertGreater(reducer.undecided_steps, 0)
            if reducer.missing:
                self.assertIn({}, [t["inputSchema"] for t in reducer.doc.tools])
        self.check_report(rng, catalog, oracle, found, reducers, stopped, validator)
        return "stopped" if stopped else "complete" if found.complete else "incomplete", *sorted(set(kinds))

    def check_report(self, rng, catalog, oracle, found, reducers, stopped, validator):
        options = argparse.Namespace(out="x", anonymize_names=rng.random() < .5)
        result = _result(options, catalog, oracle, found, reducers, stopped)
        for item in result["culprits"] + result["combinations"]:
            share = item.get("shareable")
            if not share:
                continue
            if share["verdict"] is not None:
                self.assertEqual(validator.verdict(share["tools"]), share["verdict"])
            if options.anonymize_names and share["names"] == "kept":
                self.fail("names were shown although they should be replaced")
        plain, report = text(result), markdown(result)
        if "after setting the named ones aside were accepted together" in plain:
            gone = {t["index"] for item in result["combinations"] for t in item["set_aside"]}
            gone.update(t["index"] for t in result["culprits"] + result["unresolved"])
            self.assertEqual(validator.verdict([t for i, t in enumerate(catalog.tools) if i not in gone]), ACCEPT)
        if not result["complete"]:
            self.assertIn("INCOMPLETE", plain)
            self.assertIn("incomplete", report)

    def test_nothing_false_is_stated(self):
        seen = {}
        for seed in range(SEEDS):
            with self.subTest(seed=seed):
                outcome = self.check(seed)
                for part in outcome:
                    seen[part] = seen.get(part, 0) + 1
        if os.environ.get("TRUTH_SEEDS"):
            print(seen)
        for kind in ("complete", "incomplete", "stopped", "duplicate-name", "count-limit", "size-limit",
                     "ambiguous-limit", "interaction"):
            self.assertGreater(seen.get(kind, 0), SEEDS // 300, f"too few cases of {kind}: {seen}")


