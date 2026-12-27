"""Print how many test calls the search needs on seeded random catalogs: python3 tests/call_counts.py"""

import statistics

import catalogs
from helpers import bisect, bound, fake, reduce_all
from test_search import SINGLE_RULES, planted

print("200 tools, 60 random catalogs per row: fewest / median / most calls")
for count in (1, 2, 3, 6):
    search, reduction = [], []
    for seed in range(60):
        rules = [catalogs.rng(seed * 31 + j).choice(SINGLE_RULES) for j in range(count)]
        tools, places = planted(seed, 200, rules)
        catalog, oracle, _, found = bisect({"tools": tools}, ",".join(set(rules)))
        assert sorted(found.culprits) == sorted(places)
        search.append(oracle.calls)
        reduce_all(catalog, oracle, found)
        reduction.append(oracle.calls - search[-1])
    print(f"{count} culprit(s): find {min(search)} / {statistics.median(search):g} / {max(search)} "
          f"(bound {bound(200, count)}), shrink {min(reduction)} / {statistics.median(reduction):g} / {max(reduction)}")

STRICT = ",items,properties,dangling,root-type,enum-type"
for aggressive in (False, True):
    drifted = 0
    for seed in range(300):
        rules = catalogs.rng(seed + 1000).sample(SINGLE_RULES, 2)
        tools, places = planted(seed, 20, rules)
        joined = ",".join(rules) + STRICT
        catalog, oracle, _, found = bisect({"tools": tools}, joined)
        for index, reducer in zip(found.culprits, reduce_all(catalog, oracle, found, aggressive=aggressive)):
            drifted += fake.broken(joined, reducer.doc.tools) != rules[places.index(index)]
    print(f"strict validator without --expect, aggressive={aggressive}: {drifted} of 600 reductions ended on "
          "another failure than the planted one")
