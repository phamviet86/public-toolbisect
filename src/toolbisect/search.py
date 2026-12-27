"""Stage 1: find every culprit in a catalog by adaptive group testing.

The search assumes that a set containing a rejected set is rejected too. A single culprit then
costs about log2(n) calls. Halves are inferred, not run, when the other half was accepted, and
every inference ends in a real run of the single tool; when that tool is accepted on its own, the
failure needs a combination, and `_combination` works out which kind.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from .catalog import dumps, make_tool, tool_kind, tool_name
from .oracle import ACCEPT, REJECT, UNDECIDED

MAX_INTERACTION = 8


class NotReproduced(Exception):
    pass


@dataclass
class Findings:
    culprits: list[int] = field(default_factory=list)
    outputs: dict[int, str] = field(default_factory=dict)
    combinations: list[dict] = field(default_factory=list)
    unresolved: list[int] = field(default_factory=list)
    uncleared: set[int] = field(default_factory=set)
    baseline: str = ""
    full_output: str = ""
    clean: list[int] | None = None  # a set that was accepted without the culprits
    complete: bool = False


class Search:
    def __init__(self, catalog, oracle):
        self.tools = catalog.tools
        self.oracle = oracle
        self.sizes = [len(dumps(t)) + 1 for t in self.tools]
        self.like = next((t for t in self.tools if tool_kind(t) != "opaque"), self.tools[0])
        self.found = Findings(uncleared=set(range(len(self.tools))))
        self.max_count: int | None = None
        self.max_bytes: int | None = None

    # -- running sets -----------------------------------------------------

    def test(self, ids: list[int], label: str = "") -> str:
        verdict = self.oracle.test([self.tools[i] for i in ids], label or f"{len(ids)} tool(s)")
        if verdict == ACCEPT:
            self.found.uncleared.difference_update(ids)
        return verdict

    def probes(self, count: int, total_bytes: int | None = None) -> list[dict]:
        """`count` plain tools, padded with description text to a total size when one is given."""
        tools = [make_tool(self.like, f"probe_{i:04d}") for i in range(count)]
        if total_bytes is not None:
            missing = total_bytes - 1 - sum(len(dumps(t)) + 1 for t in tools)
            if missing > 0:
                share, extra = divmod(missing, count)
                tools = [make_tool(self.like, f"probe_{i:04d}",
                                   "Probe tool." + "x" * (share + (i < extra))) for i in range(count)]
        return tools

    # -- the search -------------------------------------------------------

    def run(self) -> Findings:
        self.oracle.stage = "stage 1"
        everything = list(range(len(self.tools)))
        verdict = self.test(everything, "full catalog")
        self.found.full_output = self.oracle.last_output
        if verdict == ACCEPT:
            raise NotReproduced("the test command accepts the full catalog, so there is no failure to reduce")
        if verdict == UNDECIDED:
            raise NotReproduced("the test command was undecided on the full catalog (timeout, skip code, "
                                "or a failure that --expect does not match)")
        self._baseline()
        working = everything
        while working:
            verdict = self.test(working, f"{len(working)} tool(s) without the culprits found")
            if verdict == ACCEPT:
                self.found.clean = working
                break
            if verdict == UNDECIDED:
                before = len(self.found.culprits) + len(self.found.combinations)
                self._scan([i for i in working if i in self.found.uncleared])
                working = self._without(working)
                if len(self.found.culprits) + len(self.found.combinations) == before:
                    if self.test(working, f"{len(working)} tool(s) that could be decided") == ACCEPT:
                        self.found.clean = working
                    break
                continue
            pool = [i for i in working if i in self.found.uncleared]
            if pool and (len(pool) == len(working) or self.test(pool, f"{len(pool)} uncleared tool(s)") == REJECT):
                self._split(pool)
            else:
                self._combination(working)
            working = self._without(working)
        # A tool that only ran next to a culprit, or beyond a limit, has not been cleared yet.
        left = self._open()
        while left:
            self._scan(left)
            before, left = left, self._open()
            if left == before:
                break
        if self.found.clean is not None:
            self.found.clean = self._without(self.found.clean)
        self.found.complete = not self.found.unresolved and not left
        return self.found

    def _open(self) -> list[int]:
        return sorted(self.found.uncleared - set(self.found.culprits) - set(self.found.unresolved))

    def _baseline(self) -> None:
        middle = len(self.tools) // 2
        options = [("an empty catalog", []), ("one plain probe tool", self.probes(1))]
        options += [(f"only {tool_name(self.tools[i], i)}", [self.tools[i]])
                    for i in dict.fromkeys((0, middle, len(self.tools) - 1))]
        for label, tools in options:
            if self.oracle.test(tools, label) == ACCEPT:
                self.found.baseline = label
                return
        raise NotReproduced("the test command also fails on an empty catalog and on single tools, so the "
                            "failure is probably not caused by the tools (credentials, network, model name?)")

    def _without(self, ids: list[int]) -> list[int]:
        """Drop what is already explained, and stay inside limits already found."""
        dropped = set(self.found.culprits) | set(self.found.unresolved)
        for combination in self.found.combinations:
            dropped.update(combination.get("removed", ()))
        kept, total = [], 1
        for i in ids:
            if i in dropped:
                continue
            if self.max_count is not None and len(kept) >= self.max_count:
                break
            if self.max_bytes is not None and total + self.sizes[i] > self.max_bytes:
                continue
            kept.append(i)
            total += self.sizes[i]
        return kept

    def _chunks(self, ids: list[int]) -> list[list[int]]:
        chunks: list[list[int]] = []
        current: list[int] = []
        total = 1
        for i in ids:
            if current and ((self.max_count is not None and len(current) >= self.max_count)
                            or (self.max_bytes is not None and total + self.sizes[i] > self.max_bytes)):
                chunks.append(current)
                current, total = [], 1
            current.append(i)
            total += self.sizes[i]
        return chunks + [current] if current else chunks

    def _scan(self, ids: list[int]) -> None:
        """Clear or blame every tool in `ids`, whatever the verdict of the groups."""
        for chunk in self._chunks(ids):
            verdict = self.test(chunk)
            while verdict == REJECT:
                self._split(chunk)
                chunk = [i for i in self._without(chunk) if i in self.found.uncleared]
                verdict = self.test(chunk) if chunk else ACCEPT
            if verdict == UNDECIDED:
                if len(chunk) == 1:
                    self.found.unresolved.append(chunk[0])
                else:
                    half = len(chunk) // 2
                    self._scan(chunk[:half])
                    self._scan(chunk[half:])

    def _split(self, group: list[int]) -> None:
        """`group` is rejected: find one culprit, or a combination, inside it."""
        smallest = group
        while len(group) > 1:
            half = len(group) // 2
            first, second = group[:half], group[half:]
            verdict = self.test(first)
            if verdict == REJECT:
                group = smallest = first
            elif verdict == ACCEPT:
                group = second
            else:
                other = self.test(second)
                if other == REJECT:
                    group = smallest = second
                elif other == ACCEPT:
                    group = first
                else:
                    known = len(self.found.culprits) + len(self.found.combinations)
                    self._scan(first)
                    self._scan(second)
                    if len(self.found.culprits) + len(self.found.combinations) == known and \
                            not set(group) & set(self.found.unresolved):
                        self._combination(smallest)
                    return
        verdict = self.test(group, f"only {tool_name(self.tools[group[0]], group[0])}")
        if verdict == REJECT:
            self.found.culprits.append(group[0])
            self.found.outputs[group[0]] = self.oracle.last_output
        elif verdict == ACCEPT:
            self._combination(smallest)
        else:
            self.found.unresolved.append(group[0])

    # -- failures that need several tools ---------------------------------

    def _combination(self, group: list[int]) -> None:
        for check in (self._duplicates, self._count_limit, self._size_or_interaction):
            if check(group):
                return

    def _add(self, kind: str, group: list[int], removed: list[int], **details) -> bool:
        self.found.combinations.append({"kind": kind, "tools": group, "removed": removed,
                                        "output": self.oracle.last_output, **details})
        return True

    def _duplicates(self, group: list[int]) -> bool:
        names = {i: tool_name(self.tools[i], i) for i in group}
        hit = False
        for name in [n for n, count in Counter(names.values()).items() if count > 1]:
            same = [i for i in group if names[i] == name]
            if self.test(same, f"{len(same)} tools named {name}") != REJECT:
                continue
            output = self.oracle.last_output
            renamed = [self._renamed(self.tools[i], f"{name}_{n}") for n, i in enumerate(same)]
            if self.oracle.test(renamed, "the same tools with distinct names") != ACCEPT:
                continue
            self.oracle.last_output = output
            hit = self._add("duplicate-name", same, same[1:], name=name)
        return hit

    @staticmethod
    def _renamed(tool: dict, name: str) -> dict:
        if tool_kind(tool) == "openai-chat":
            return {**tool, "function": {**tool["function"], "name": name}}
        return {**tool, "name": name}

    def _count_limit(self, group: list[int]) -> bool:
        high = len(group)
        if high < 2 or self.oracle.test(self.probes(high), f"{high} plain probe tools") != REJECT:
            return False
        output = self.oracle.last_output
        low = 0
        while high - low > 1:
            middle = (low + high) // 2
            if self.oracle.test(self.probes(middle), f"{middle} plain probe tools") == REJECT:
                high, output = middle, self.oracle.last_output
            else:
                low = middle
        if low == 0:
            return False
        self.max_count = low
        self.oracle.last_output = output
        return self._add("count-limit", [], [], accepted=low, rejected=high)

    def _first_rejected_prefix(self, known: list[int], order: list[int]) -> int:
        """Smallest k for which known + order[:k] is rejected; the whole order is known to be."""
        low, high = 0, len(order)
        while high - low > 1:
            middle = (low + high) // 2
            if self.test(sorted(known + order[:middle])) == REJECT:
                high = middle
            else:
                low = middle
        return high

    def _bytes(self, ids: list[int]) -> int:
        return sum(self.sizes[i] for i in ids) + 1

    def _size_or_interaction(self, group: list[int]) -> bool:
        backwards = group[::-1]
        ahead = self._first_rejected_prefix([], group)
        behind = self._first_rejected_prefix([], backwards)
        pair = sorted({group[ahead - 1], backwards[behind - 1]})
        # For a conflict of two tools, the two scans end on exactly those two tools.
        if len(pair) == 2 and self.test(pair) == REJECT:
            return self._add("interaction", pair, pair[1:])
        low = max(self._bytes(group[:ahead - 1]), self._bytes(backwards[:behind - 1]))
        high = min(self._bytes(group[:ahead]), self._bytes(backwards[:behind]))
        if low < high:  # both scans fit one threshold on the total size
            count = ahead
            rejected = self.oracle.test(self.probes(count, high), f"{count} probe tools padded to {high} bytes")
            output = self.oracle.last_output
            if rejected == REJECT and self.oracle.test(
                    self.probes(count, low), f"{count} probe tools padded to {low} bytes") == ACCEPT:
                self.max_bytes = low
                self.oracle.last_output = output
                return self._add("size-limit", [], [], accepted_bytes=low, rejected_bytes=high)
        known: list[int] = []
        rest = group[:ahead]
        while len(known) < MAX_INTERACTION:
            cut = self._first_rejected_prefix(known, rest)
            known.append(rest[cut - 1])
            rest = rest[:cut - 1]
            if self.test(sorted(known)) == REJECT:
                return self._add("interaction", sorted(known), [max(known)])
            if not rest:
                break
        if low < high:
            self.max_bytes = low
            return self._add("size-like", [], [], accepted_bytes=low, rejected_bytes=high)
        return self._add("unexplained", group[:ahead], [group[ahead - 1]])
