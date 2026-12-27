import json
import unittest

import catalogs
import helpers
from helpers import Catalog, InProcess, Search, bisect, bound, dangling, fake, reduce_all, survivors
from toolbisect.oracle import BudgetExhausted
from toolbisect.search import NotReproduced

SINGLE_RULES = ["root-type", "enum-type", "empty-anyof", "bool-required", "oneof-behind-ref", "long-description"]


def planted(seed, count, rules):
    rng = catalogs.rng(seed)
    tools = catalogs.mcp(rng, count)
    places = rng.sample(range(count), len(rules))
    for place, rule in zip(places, rules):
        catalogs.plant(rng, tools[place], rule)
    return tools, places


class Culprits(unittest.TestCase):
    def check(self, tools, places, rules, strict=""):
        joined = ",".join(rules)
        catalog, oracle, _, found = bisect({"tools": tools}, joined + strict)
        self.assertEqual(sorted(found.culprits), sorted(places))
        self.assertEqual(found.combinations, [])
        self.assertTrue(found.complete)
        self.assertEqual(len(found.clean or ()), len(tools) - len(places))
        self.assertLessEqual(oracle.calls, bound(len(tools), len(places)))
        calls = oracle.calls
        for index, reducer in zip(found.culprits, reduce_all(catalog, oracle, found)):
            rule = rules[places.index(index)]
            self.assertTrue(reducer.minimal)
            self.assertEqual(survivors(reducer, joined + strict), [])
            self.assertEqual(fake.broken(joined + strict, reducer.doc.tools), rule, "drifted to another failure")
            self.assertEqual(dangling(reducer.doc.tools[0]["inputSchema"]), [])
            self.assertLess(len(json.dumps(reducer.doc.tools[0])), len(json.dumps(tools[index])))
        return calls, oracle.calls - calls

    def test_one_culprit_of_each_kind(self):
        for rule in SINGLE_RULES:
            for seed in range(8):
                with self.subTest(rule=rule, seed=seed):
                    self.check(*planted(seed, 200, [rule]), [rule])

    def test_three_and_six_culprits(self):
        for seed in range(12):
            rules = catalogs.rng(seed).sample(SINGLE_RULES, 3)
            with self.subTest(seed=seed):
                self.check(*planted(seed, 200, rules), rules)
        self.check(*planted(99, 200, SINGLE_RULES), SINGLE_RULES)

    def test_opaque_error_does_not_drift(self):
        """The provider has more rules than the catalog breaks; the reducer must not create new breaks."""
        for seed in range(12):
            rules = catalogs.rng(seed + 50).sample(SINGLE_RULES, 2)
            with self.subTest(seed=seed):
                self.check(*planted(seed, 60, rules), rules, ",items,properties,dangling,root-type,enum-type")

    def test_small_catalogs(self):
        for count in (1, 2, 3, 5):
            for seed in range(4):
                with self.subTest(count=count, seed=seed):
                    self.check(*planted(seed, count, ["enum-type"]), ["enum-type"])

    def test_every_tool_is_guilty(self):
        tools = catalogs.mcp(catalogs.rng(1), 9)
        for tool in tools:
            del tool["inputSchema"]["type"]
        _, _, _, found = bisect({"tools": tools}, "root-type")
        self.assertEqual(sorted(found.culprits), list(range(9)))
        self.assertIsNone(found.clean)
        self.assertTrue(found.complete)

    def test_word_sets_are_one_minimal(self):
        """Failures that need several places of one schema at once."""
        for seed in range(15):
            rng = catalogs.rng(seed)
            tools = catalogs.mcp(rng, 6)
            text = json.dumps(tools[3]["inputSchema"])
            words = [w for w in ("integer", "enum", "minLength", "description", "items", "boolean") if w in text][:3]
            rule = "has-all=" + "+".join(f'"{w}"' for w in words)
            catalog, oracle, _, found = bisect({"tools": tools}, rule)
            self.assertIn(3, found.culprits)
            for reducer in reduce_all(catalog, oracle, found):
                self.assertEqual(survivors(reducer, rule), [])


class Combinations(unittest.TestCase):
    def setUp(self):
        self.tools = catalogs.mcp(catalogs.rng(7), 200)

    def run_rules(self, rules):
        _, oracle, search, found = bisect({"tools": self.tools}, rules)
        self.assertTrue(found.complete)
        return oracle, found

    def test_count_limit(self):
        oracle, found = self.run_rules("count=128")
        self.assertEqual(found.culprits, [])
        self.assertEqual([(c["kind"], c["accepted"], c["rejected"]) for c in found.combinations],
                         [("count-limit", 128, 129)])
        self.assertEqual(len(found.clean), 128)
        self.assertLessEqual(oracle.calls, 25)

    def test_size_limit(self):
        for limit in (5000, 20000, 60000):
            _, found = self.run_rules(f"bytes={limit}")
            self.assertEqual(found.culprits, [])
            self.assertEqual([c["kind"] for c in found.combinations], ["size-limit"])
            self.assertLessEqual(found.combinations[0]["accepted_bytes"], limit)
            self.assertGreater(found.combinations[0]["rejected_bytes"], limit)

    def test_duplicate_names(self):
        self.tools[150]["name"] = self.tools[33]["name"]
        self.tools[151]["name"] = self.tools[34]["name"]
        _, found = self.run_rules("dup-names")
        self.assertEqual(found.culprits, [])
        self.assertEqual([(c["kind"], c["tools"]) for c in found.combinations],
                         [("duplicate-name", [33, 150]), ("duplicate-name", [34, 151])])
        self.assertEqual(len(found.clean), 198)

    def test_harmless_duplicates_are_not_blamed(self):
        self.tools[150]["name"] = self.tools[33]["name"]
        catalogs.plant(catalogs.rng(1), self.tools[90], "enum-type")
        _, found = self.run_rules("enum-type")
        self.assertEqual((found.culprits, found.combinations), ([90], []))

    def test_pair_and_triple(self):
        for places in ((20, 170), (0, 1), (3, 199), (10, 90, 170), (97, 98, 99)):
            tools = catalogs.mcp(catalogs.rng(7), 200)
            for place in places:
                tools[place]["name"] = f"part{place}"
            self.tools = tools
            _, found = self.run_rules("together=" + "+".join(f"part{p}" for p in places))
            self.assertEqual(found.culprits, [])
            self.assertEqual([(c["kind"], c["tools"]) for c in found.combinations],
                             [("interaction", list(places))])
            self.assertEqual(len(found.clean), 199)

    def test_pair_is_reduced_together(self):
        self.tools[20]["name"], self.tools[170]["name"] = "AA", "BB"
        catalog, oracle, _, found = bisect({"tools": self.tools}, "together=AA+BB")
        pair = found.combinations[0]["tools"]
        reducer = helpers.Reducer(oracle, [catalog.tools[i] for i in pair], ["/tools/20", "/tools/170"])
        reducer.run()
        self.assertEqual([t["name"] for t in reducer.doc.tools], ["AA", "BB"])
        self.assertEqual(survivors(reducer, "together=AA+BB"), [])

    def test_culprits_behind_limits_and_pairs(self):
        for place in (3, 120, 190):
            catalogs.plant(catalogs.rng(place), self.tools[place], "enum-type")
        for rules, kind in (("count=60,enum-type", "count-limit"), ("bytes=30000,enum-type", "size-limit")):
            _, found = self.run_rules(rules)
            self.assertEqual(sorted(found.culprits), [3, 120, 190])
            self.assertEqual([c["kind"] for c in found.combinations], [kind])
        self.tools[20]["name"], self.tools[170]["name"] = "AA", "BB"
        _, found = self.run_rules("together=AA+BB,enum-type")
        self.assertEqual(sorted(found.culprits), [3, 120, 190])
        self.assertEqual([c["tools"] for c in found.combinations], [[20, 170]])


class Refusals(unittest.TestCase):
    def test_full_catalog_passes(self):
        with self.assertRaisesRegex(NotReproduced, "accepts the full catalog"):
            bisect({"tools": catalogs.mcp(catalogs.rng(0), 5)}, "empty-anyof")

    def test_everything_fails(self):
        with self.assertRaisesRegex(NotReproduced, "also fails on an empty catalog"):
            bisect({"tools": catalogs.mcp(catalogs.rng(0), 5)}, "count=-1")

    def test_budget_ends_in_both_stages(self):
        tools, _ = planted(4, 200, ["enum-type", "root-type"])
        for budget in range(1, 60, 3):
            catalog = Catalog({"tools": tools})
            oracle = InProcess(catalog, "enum-type,root-type", max_calls=budget)
            search = Search(catalog, oracle)
            try:
                reducers = []
                search.run()
                for i in search.found.culprits:
                    reducers.append(helpers.Reducer(oracle, [tools[i]], [f"/tools/{i}"]))
                    reducers[-1].run()
            except BudgetExhausted:
                for reducer in reducers:  # the best so far must itself be a failing tool
                    self.assertIsNotNone(fake.broken("enum-type,root-type", reducer.doc.tools))
                self.assertFalse(reducers and reducers[-1].minimal)
            self.assertLessEqual(oracle.calls, budget)


if __name__ == "__main__":
    unittest.main()
