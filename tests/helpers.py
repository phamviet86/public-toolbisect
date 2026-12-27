import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "src"))

import fake  # noqa: E402
from toolbisect.catalog import Catalog  # noqa: E402
from toolbisect.oracle import ACCEPT, REJECT, Oracle  # noqa: E402
from toolbisect.reduce import Reducer  # noqa: E402
from toolbisect.schema import dangling  # noqa: E402
from toolbisect.search import Search  # noqa: E402

FAKE = os.path.join(HERE, "fake.py")


class InProcess(Oracle):
    """The real oracle, with the command replaced by a function, so large searches stay fast."""

    def __init__(self, catalog, rules, **options):
        options.setdefault("max_calls", None)
        super().__init__(catalog, ["{file}"], **options)
        self.rules = rules

    def _run_once(self, payload, attempt):
        import json
        from toolbisect.oracle import BudgetExhausted
        if self.max_calls is not None and self.calls >= self.max_calls:
            raise BudgetExhausted
        self.calls += 1
        document = json.loads(payload)
        tools = document if isinstance(document, list) else (document.get("result") or document)["tools"]
        rule = fake.broken(self.rules, tools)
        return {"code": 1 if rule else 0, "timeout": False, "output": rule or ""}


def bound(tools, culprits):
    """Upper bound on stage 1 calls when every failure is a single tool."""
    return culprits * (math.ceil(math.log2(tools)) + 3) + 3


def bisect(document, rules, **options):
    catalog = Catalog(document)
    oracle = InProcess(catalog, rules, **options)
    search = Search(catalog, oracle)
    return catalog, oracle, search, search.run()


def reduce_all(catalog, oracle, found, **options):
    reducers = []
    for i in found.culprits:
        reducers.append(Reducer(oracle, [catalog.tools[i]], [catalog.pointer(i)], **options))
        reducers[-1].run()
    return reducers


def survivors(reducer, rules):
    """Single operations that still give a rejected result; empty for a 1-minimal tool."""
    from toolbisect.reduce import _same
    from toolbisect.schema import Invalid
    left = []
    for operation in reducer.single_operations():
        try:
            candidate = reducer.doc.edit(operation.change)
        except (Invalid, KeyError, IndexError, TypeError):
            continue
        if not _same(candidate.tools, reducer.doc.tools) and fake.broken(rules, candidate.tools):
            left.append(operation.label)
    return left


__all__ = ["ACCEPT", "REJECT", "Catalog", "FAKE", "HERE", "InProcess", "Oracle", "Reducer", "Search", "bisect",
           "bound", "dangling", "fake", "reduce_all", "survivors"]
