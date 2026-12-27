"""Stage 1: find every culprit in a catalog by adaptive group testing.

The search assumes that a set containing a rejected set is rejected too. A single culprit then
costs about log2(n) calls. Halves are inferred, not run, when the other half was accepted, and
every inference ends in a real run of the single tool; when that tool is accepted on its own, the
failure needs a combination, and `_combination` works out which kind.

Every statement in `Findings` rests on runs that were decided. A run that is undecided, or that
fails with another error, neither clears nor blames anything.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from .catalog import dumps, make_tool, tool_kind, tool_name
from .oracle import ACCEPT, OTHER, REJECT

MAX_INTERACTION = 8
MAX_PAIRWISE = 10


class NotReproduced(Exception):
    pass


@dataclass
class Findings:
    culprits: list[int] = field(default_factory=list)
    outputs: dict[int, str] = field(default_factory=dict)
    combinations: list[dict] = field(default_factory=list)
    unresolved: dict[int, str] = field(default_factory=dict)  # tool -> its verdict on its own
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
        # Sizes that were accepted once a limit is suspected; groups are kept inside them.
        self.max_count: int | None = None
        self.max_bytes: int | None = None
        # Tools that were set aside for their name, with a name that no other tool has.
        self.distinct: dict[int, dict] = {}
        # The most tools and the most bytes seen in accepted catalogs, not always in the same one.
        self.top_count = 0
        self.top_bytes = 0

    # -- running sets -----------------------------------------------------

    def test(self, ids: list[int], label: str = "") -> str:
        verdict = self.oracle.test([self.tools[i] for i in ids], label or f"{len(ids)} tool(s)")
        if verdict == ACCEPT:
            self.found.uncleared.difference_update(ids)
            self._saw_accepted(len(ids), self._bytes(ids))
        return verdict

    def _saw_accepted(self, count: int, size: int) -> None:
        self.top_count = max(self.top_count, count)
        self.top_bytes = max(self.top_bytes, size)

    def probes(self, count: int, total_bytes: int = 0, comment: bool = False) -> list[dict]:
        """`count` plain tools, padded to `total_bytes` for the whole array when they are smaller."""
        tools = [make_tool(self.like, f"probe_{i:04d}", 0, comment) for i in range(count)]
        missing = total_bytes - len(dumps(tools))
        if missing > 0:
            share, extra = divmod(missing, count)
            tools = [make_tool(self.like, f"probe_{i:04d}", share + (i < extra), comment) for i in range(count)]
        return tools

    def test_probes(self, tools: list[dict]) -> str:
        size = len(dumps(tools))
        verdict = self.oracle.test(tools, f"{len(tools)} plain probe tools, {size} bytes")
        if verdict == ACCEPT:
            self._saw_accepted(len(tools), size)
        return verdict

    @staticmethod
    def _boundary(test, low: int, high: int) -> tuple[int, int]:
        """Narrow (low, high) between an accepted and a rejected size; undecided runs leave a gap."""
        while high - low > 1:
            middle = (low + high) // 2
            quarter = max(1, (high - low) // 4)
            for point in dict.fromkeys((middle, low + quarter, high - quarter, low + 1, high - 1)):
                verdict = test(point) if low < point < high else None
                if verdict == REJECT:
                    high = point
                    break
                if verdict == ACCEPT:
                    low = point
                    break
            else:
                break
        return low, high

    # -- the search -------------------------------------------------------

    def run(self) -> Findings:
        self.oracle.stage = "stage 1"
        everything = list(range(len(self.tools)))
        verdict = self.test(everything, "full catalog")
        self.found.full_output = self.oracle.last_output
        if verdict == ACCEPT:
            raise NotReproduced("the test command accepts the full catalog, so there is no failure to reduce")
        if verdict == OTHER:
            raise NotReproduced("the full catalog is rejected, but the output does not match --expect")
        if verdict != REJECT:
            raise NotReproduced("the test command was undecided on the full catalog (timeout, skip code, "
                                "too much output, or repeats that disagree)")
        self._baseline()
        working = everything
        while working:
            verdict = self.test(working, f"{len(working)} tool(s) not blamed so far")
            if verdict == ACCEPT:
                self.found.clean = working
                break
            before = self._progress()
            if verdict == REJECT:
                pool = [i for i in working if i in self.found.uncleared]
                if pool and (len(pool) == len(working)
                             or self.test(pool, f"{len(pool)} uncleared tool(s)") == REJECT):
                    self._split(pool)
                else:
                    self._combination(working)
            else:
                self._scan([i for i in working if i in self.found.uncleared])
            left = self._without(working)
            if left == working:
                if self._progress() == before:
                    break  # nothing more can be decided; `clean` stays unknown
            working = left
        else:
            self.found.complete = True  # every tool was blamed or set aside
        # A tool that only ran next to a culprit, or beyond a limit, has not been cleared yet.
        left = self._open()
        while left:
            self._scan(left)
            before, left = left, self._open()
            if left == before:
                break
        tools, sizes = self.tools, self.sizes
        try:
            self.tools = [self.distinct.get(i, tool) for i, tool in enumerate(tools)]
            self.sizes = [len(dumps(tool)) + 1 for tool in self.tools]
            self._more_conflicts()
        finally:
            self.tools, self.sizes = tools, sizes
        if self.found.clean is not None:
            clean = self._without(self.found.clean)
            if clean != self.found.clean and self.test(clean) != ACCEPT:
                clean = None
            self.found.clean = clean
        self.found.complete = ((self.found.complete or self.found.clean is not None)
                               and not self.found.unresolved and not self._open())
        return self.found

    def _progress(self) -> tuple:
        return (len(self.found.culprits), len(self.found.combinations), len(self.found.unresolved),
                len(self.found.uncleared), self.max_count, self.max_bytes)

    def _open(self) -> list[int]:
        return sorted(self.found.uncleared - set(self.found.culprits) - set(self.found.unresolved))

    def _baseline(self) -> None:
        middle = len(self.tools) // 2
        options = [("an empty catalog", []), ("one plain probe tool", self.probes(1))]
        options += [(f"only {tool_name(self.tools[i], i)}", [self.tools[i]])
                    for i in dict.fromkeys((0, middle, len(self.tools) - 1))]
        verdicts = []
        for label, tools in options:
            verdicts.append(self.oracle.test(tools, label))
            if verdicts[-1] == ACCEPT:
                self.found.baseline = label
                return
        raise NotReproduced("no small catalog was accepted, not even an empty one (verdicts: "
                            + ", ".join(dict.fromkeys(verdicts)) + "). The failure may not be caused by the "
                            "tools (credentials, network, model name?)")

    def _set_aside(self) -> set[int]:
        gone = set(self.found.culprits) | set(self.found.unresolved)
        for combination in self.found.combinations:
            gone.update(combination["set_aside"])
        return gone

    def _fit(self, ids: list[int]) -> list[int]:
        """The leading tools that stay inside the limits found so far."""
        kept, total = [], 1
        for i in ids:
            if self.max_count is not None and len(kept) >= self.max_count:
                break
            if self.max_bytes is not None and total + self.sizes[i] > self.max_bytes:
                continue
            kept.append(i)
            total += self.sizes[i]
        return kept

    def _without(self, ids: list[int]) -> list[int]:
        gone = self._set_aside()
        return self._fit([i for i in ids if i not in gone])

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
                before = self._progress()
                self._split(chunk)
                chunk = [i for i in self._without(chunk) if i in self.found.uncleared]
                if self._progress() == before:
                    break
                verdict = self.test(chunk) if chunk else ACCEPT
            if verdict != ACCEPT and chunk:
                if len(chunk) == 1:
                    self._single(chunk[0])
                else:
                    half = len(chunk) // 2
                    self._scan(chunk[:half])
                    self._scan(chunk[half:])

    def _single(self, index: int) -> str:
        """Test one tool alone and record what that shows."""
        verdict = self.test([index], f"only {tool_name(self.tools[index], index)}")
        if verdict == REJECT:
            if index not in self.found.culprits:
                self.found.culprits.append(index)
                self.found.outputs[index] = self.oracle.last_output
        elif verdict != ACCEPT:
            self.found.unresolved[index] = verdict
        return verdict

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
                    before = self._progress()[:3]
                    self._scan(first)
                    self._scan(second)
                    if self._progress()[:3] == before:
                        self._combination(smallest)
                    return
        if self._single(group[0]) == ACCEPT:
            self._combination(smallest)

    # -- failures that need several tools ---------------------------------

    def _combination(self, group: list[int]) -> None:
        """`group` is rejected, and no single tool in it is known to be."""
        for check in (self._duplicates, self._count_limit, self._size_or_interaction):
            if check(group):
                return

    def _add(self, kind: str, tools: list[int], set_aside: list[int], output: str, **details) -> bool:
        if tools and any(c["kind"] == kind and c["tools"] == tools for c in self.found.combinations):
            return False
        if set(tools) & self._set_aside():
            set_aside = []  # already dealt with
        renamed = {i: tool_name(self.tools[i], i) for i in tools if self.tools[i] is self.distinct.get(i)}
        if renamed:
            details["renamed"] = renamed
        self.found.combinations.append({"kind": kind, "tools": tools, "set_aside": set_aside, "output": output,
                                        **details})
        return True

    def _duplicates(self, group: list[int]) -> bool:
        names = {i: tool_name(self.tools[i], i) for i in group}
        hit = False
        for name in [n for n, count in Counter(names.values()).items() if count > 1]:
            same = [i for i in group if names[i] == name]
            if self.test(same, f"{len(same)} tools named {name}") != REJECT:
                continue
            output = self.oracle.last_output
            verdicts = [self._single(i) for i in same]  # a fault of the name itself is no duplicate
            if REJECT in verdicts:
                hit = True
                continue
            taken = {tool_name(tool) for tool in [*self.tools, *self.distinct.values()]}
            free = (f"{name}_{n}" for n in range(len(taken) + len(same)) if f"{name}_{n}" not in taken)
            renamed = [self._renamed(self.tools[i], other) for i, other in zip(same, free)]
            if set(verdicts) == {ACCEPT} and self.oracle.test(renamed, "the same tools, distinct names") == ACCEPT:
                hit = self._add("duplicate-name", same, same[1:], output, name=name) or hit
                self.distinct.update(zip(same[1:], renamed[1:]))
        return hit

    @staticmethod
    def _renamed(tool: dict, name: str) -> dict:
        if tool_kind(tool) == "openai-chat":
            return {**tool, "function": {**tool["function"], "name": name}}
        return {**tool, "name": name}

    def _count_limit(self, group: list[int]) -> bool:
        def run(count):
            return self.test_probes(self.probes(count))

        if len(group) < 2 or run(len(group)) != REJECT or run(1) != ACCEPT:
            return False
        low, high = self._boundary(run, 1, len(group))
        rejected = self.probes(high)
        run(high)
        output = self.oracle.last_output
        # Fewer tools of the same total size must pass, or the size could be the reason.
        if self.test_probes(self.probes(low, len(dumps(rejected)))) != ACCEPT:
            return False
        self.max_count = low if self.max_count is None else min(low, self.max_count)
        return self._add("count-limit", [], [], output, accepted=low, rejected=high)

    def _bytes(self, ids: list[int]) -> int:
        return sum(self.sizes[i] for i in ids) + 1

    def _size_or_interaction(self, group: list[int]) -> bool:
        accepted: list[list[int]] = []
        rejected: list[tuple[list[int], str]] = [(group, self.oracle.last_output)]
        self.test(group)
        rejected[0] = (group, self.oracle.last_output)

        def run(ids):
            verdict = self.test(sorted(ids))
            if verdict == ACCEPT:
                accepted.append(ids)
            elif verdict == REJECT:
                rejected.append((ids, self.oracle.last_output))
            return verdict

        def scan(known, order):
            return self._boundary(lambda k: run(known + order[:k]), 0, len(order))

        backwards = group[::-1]
        low_a, high_a = scan([], group)
        low_b, high_b = scan([], backwards)
        for end, index in ((high_a, group[0]), (high_b, backwards[0])):
            if end == 1 and self._single(index) == REJECT:
                return True
        low = max((self._bytes(ids) for ids in accepted if ids), default=0)
        smallest, small_output = min(rejected, key=lambda r: self._bytes(r[0]))
        high = self._bytes(smallest)
        size_fits = 0 < low < high

        # For a conflict of two tools, the two scans end on exactly those two tools.
        pair = sorted({group[high_a - 1], backwards[high_b - 1]})
        members = pair if len(pair) == 2 and run(pair) == REJECT else None
        if members is None or self._same_size(members) == REJECT:
            if size_fits and self._confirm_size(low, high, min(high_a, len(group))):
                self.max_bytes = low if self.max_bytes is None else min(low, self.max_bytes)
                return self._add("size-limit", [], [], small_output, accepted_bytes=low, rejected_bytes=high)
        if members is None:
            members = self._members(scan, run, group[:high_a], low_a)
        if members is not None:
            members, exact = self._narrow(members, run)
            if len(members) == 1:
                return self._single(members[0]) == REJECT
            limits = self._same_size(members)
            self.test(members)
            if limits == ACCEPT:
                return self._add("interaction", members, [max(members)], self.oracle.last_output, exact=exact)
            smallest, small_output = members, self.oracle.last_output
        else:
            exact = False
            smallest, small_output = min(rejected, key=lambda r: (len(r[0]), self._bytes(r[0])))
        count, size = len(smallest), self._bytes(smallest)
        by_count, by_size = 0 < self.top_count < count, 0 < self.top_bytes < size
        if by_count or by_size:
            if by_count:
                self.max_count = min(self.top_count, self.max_count or self.top_count)
            if by_size:
                self.max_bytes = min(self.top_bytes, self.max_bytes or self.top_bytes)
            return self._add("ambiguous-limit", members or [], [max(smallest)], small_output, exact=exact,
                             by_count=by_count, by_size=by_size, accepted=self.top_count,
                             accepted_bytes=self.top_bytes, rejected=count, rejected_bytes=size)
        smallest = sorted(smallest)
        if len(smallest) < len(group):  # fewer tools fail as well: look for the reason there
            return self._size_or_interaction(smallest)
        return self._add("unexplained", smallest, [smallest[-1]], small_output)

    def _same_size(self, members: list[int]) -> str | None:
        """ACCEPT when no limit on the number or total size of tools can explain why `members` fail:
        catalogs with as many tools and as many bytes were accepted. REJECT when probes fail too."""
        size = self._bytes(members)
        if self.top_count >= len(members) and self.top_bytes >= size:
            return ACCEPT
        tools = self.probes(len(members), size)
        verdict = self.test_probes(tools)
        if verdict == REJECT and len(dumps(tools)) > size:
            return None  # the probes are larger, so this shows nothing
        return verdict

    def _confirm_size(self, low: int, high: int, count: int) -> bool:
        """Same number of tools, two sizes; then again with another number and another padding.

        No probe may be larger than a real tool that is known to be accepted, or a limit on the size
        of one tool could be the reason.
        """
        cleared = [self.sizes[i] for i in range(len(self.tools)) if i not in self.found.uncleared]
        if not cleared:
            return False
        fewest = -(-high // max(cleared))
        count = max(count, fewest)
        while count >= fewest and len(dumps(self.probes(count, 0, True))) > low:
            count -= 1
        if count < fewest:
            return False
        other = max(fewest, count // 2)
        for number, comment in ((count, False), (other, True)):
            tools = self.probes(number, low, comment)
            if len(dumps(tools)) != low:
                return False
            if self.test_probes(self.probes(number, high, comment)) != REJECT or self.test_probes(tools) != ACCEPT:
                return False
        return True

    def _members(self, scan, run, group: list[int], low: int) -> list[int] | None:
        """Tools of `group` that are rejected together; exact when no run was undecided."""
        known, rest = group[low:], group[:low]
        while len(known) <= MAX_INTERACTION:
            if run(known) == REJECT:
                return sorted(known)
            if not rest:
                return None
            low, high = scan(known, rest)
            known, rest = known + rest[low:high], rest[:low]
        return None

    @staticmethod
    def _narrow(members: list[int], run) -> tuple[list[int], bool]:
        """Drop members that are not needed; also say whether every smaller selection was accepted."""
        while len(members) > 1:
            verdicts = {}
            for i in members:
                rest = [j for j in members if j != i]
                verdicts[i] = run(rest)
                if verdicts[i] == REJECT:
                    members = rest
                    break
            else:
                return members, set(verdicts.values()) == {ACCEPT}
        return members, True

    def _more_conflicts(self) -> None:
        """A tool that was set aside may take part in other conflicts: put it back and look."""
        if self.found.clean is None:
            return

        def conflicts():
            return [set(c["tools"]) for c in self.found.combinations if c["kind"] == "interaction"]

        aside = {i for c in self.found.combinations if c["kind"] == "interaction" for i in c["set_aside"]}
        # Duplicates come back under a distinct name; one run clears them all when nothing else is wrong.
        renamed = self._set_aside().intersection(self.distinct)
        together = sorted(renamed.union(self.found.clean))
        if renamed and (self._fit(together) != together
                        or self.test(together, f"{len(together)} tools, duplicates under distinct names") != ACCEPT):
            aside |= renamed
        aside = sorted(aside)
        for index in aside:
            while True:
                partners = {min(c - {index}) for c in conflicts() if index in c}
                others = self._without([i for i in self.found.clean if i not in partners])
                group = [index, *others]
                if self.max_count is not None or self.max_bytes is not None:
                    group = self._fit(group)
                group.sort()
                known = len(self.found.combinations)
                if len(group) < 2 or self.test(group, f"{len(group)} tools, with one put back") != REJECT:
                    break
                self._combination(group)
                if len(self.found.combinations) == known:
                    break
        if len(aside) <= MAX_PAIRWISE:
            for n, first in enumerate(aside):
                for second in aside[n + 1:]:
                    pair = [first, second]
                    if set(pair) not in conflicts() and self.test(pair) == REJECT:
                        self._combination(pair)
