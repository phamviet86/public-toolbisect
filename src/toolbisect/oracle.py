"""Running the user's test command: verdicts, timeouts, repeats, budget, cache."""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time

ACCEPT, REJECT, UNDECIDED = "accepted", "rejected", "undecided"
OTHER = "rejected with another error"  # only with --expect: neither accepted nor the failure looked for
OUTPUT_LIMIT = 64 * 1024          # kept for the report, at each end
OUTPUT_CAP = 100 * 1024 * 1024    # a command that prints more is stopped


class BudgetExhausted(Exception):
    pass


class CommandError(Exception):
    pass


def kill_group(process: subprocess.Popen) -> None:
    """Kill a process and everything left in its process group."""
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    elif process.poll() is None:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        process.kill()


def _exited(process: subprocess.Popen) -> bool:
    # WNOWAIT leaves the leader unreaped, so its process group id cannot be reused before the kill.
    if hasattr(os, "waitid"):
        try:
            return os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
        except ChildProcessError:
            return True
    return process.poll() is not None


def execute(argv: list[str], timeout: float | None, expect: re.Pattern | None = None) -> dict:
    """Run argv; output goes to a file, so a leftover child cannot hold a pipe open.

    `expect` is matched here, on the whole output: the output that is returned may be shortened.
    """
    with tempfile.TemporaryFile() as sink:
        try:
            process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=sink, stderr=sink,
                                       start_new_session=os.name == "posix")
        except OSError as error:
            raise CommandError(f"cannot start the test command: {error}") from error
        deadline = None if timeout is None else time.monotonic() + timeout
        timed_out, flooded, pause = False, False, 0.001
        try:
            while not _exited(process):
                if deadline is not None and time.monotonic() > deadline:
                    timed_out = True
                    break
                if os.fstat(sink.fileno()).st_size > OUTPUT_CAP:
                    flooded = True
                    break
                time.sleep(pause)
                pause = min(pause * 1.5, 0.05)
        finally:
            kill_group(process)
            process.wait()
        size = sink.seek(0, os.SEEK_END)
        flooded = flooded or size > OUTPUT_CAP
        matched = None
        if expect is not None and not timed_out and not flooded:
            sink.seek(0)
            matched = bool(expect.search(sink.read().decode("utf-8", "replace")))
        sink.seek(0)
        if size <= 2 * OUTPUT_LIMIT:
            data = sink.read()
        else:
            data = sink.read(OUTPUT_LIMIT) + b"\n[...]\n"
            sink.seek(size - OUTPUT_LIMIT)
            data += sink.read()
    return {"code": None if timed_out or flooded else process.returncode, "timeout": timed_out,
            "matched": matched, "output": data.decode("utf-8", "replace")}


class Oracle:
    """Turns a candidate catalog into a verdict."""

    def __init__(self, catalog, command, *, expect=None, invert=False, skip_codes=(125,),
                 timeout=60.0, repeat=1, repeat_rule="majority", max_calls=300,
                 cache_dir=None, progress=None):
        if not any("{file}" in part for part in command):
            raise CommandError("the test command must contain {file}")
        self.catalog = catalog
        self.command = list(command)
        self.expect = re.compile(expect) if expect else None
        self.invert = invert
        self.skip_codes = set(skip_codes)
        self.timeout = timeout
        self.repeat = max(1, repeat)
        self.repeat_rule = repeat_rule
        self.max_calls = max_calls
        self.progress = progress or (lambda message: None)
        self.stage = "check"
        self.calls = 0          # commands really run
        self.cached = 0         # commands answered from the cache
        self.undecided = 0
        self.other_errors = 0
        self.timeouts = 0
        self.unstable = 0       # candidates whose repeats disagreed
        self.last_output = ""
        self.memory: dict[bytes, tuple[str, str]] = {}
        self.runs: dict[str, dict] = {}
        self.cache_file = None
        self.cacheable = True
        self.salt = self._salt(expect)
        if cache_dir and self.cacheable:
            self._open_cache(cache_dir)

    def _salt(self, expect: str | None) -> bytes:
        """The command, plus the content of any file it names, so an edited script is a new test."""
        digest = hashlib.sha256(json.dumps(["2", expect]).encode())
        for part in self.command:
            digest.update(part.encode("utf-8", "surrogateescape") + b"\0")
            try:
                if not os.path.isfile(part):
                    continue
                content = hashlib.sha256()
                with open(part, "rb") as handle:
                    while block := handle.read(1 << 20):
                        content.update(block)
                digest.update(content.digest())
            except ValueError:
                continue
            except OSError:
                self.cacheable = False  # it cannot be read, so a change would go unnoticed
        return digest.digest()

    def _open_cache(self, directory: str) -> None:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        ignore = os.path.join(directory, ".gitignore")
        if not os.path.exists(ignore):
            with open(ignore, "w", encoding="utf-8") as handle:
                handle.write("*\n")
        path = os.path.join(directory, "cache.jsonl")
        torn = False
        if os.path.exists(path):
            with open(path, "rb") as handle:
                for line in handle:
                    torn = not line.endswith(b"\n")
                    try:
                        entry = json.loads(line)
                        self.runs[entry["key"]] = entry["run"]
                    except (ValueError, KeyError, TypeError):
                        continue  # a line cut short by a crash
        self.cache_file = open(path, "a", encoding="utf-8")
        if torn:
            self.cache_file.write("\n")

    def close(self) -> None:
        if self.cache_file:
            self.cache_file.close()
            self.cache_file = None

    def _classify(self, run: dict) -> str:
        if run["code"] is None or run["code"] in self.skip_codes:
            return UNDECIDED
        rejected = (run["code"] == 0) if self.invert else (run["code"] != 0)
        if not rejected:
            return ACCEPT
        if self.expect and not run["matched"]:
            return OTHER
        return REJECT

    def _run_once(self, payload: bytes, attempt: int) -> dict:
        key = hashlib.sha256(self.salt + attempt.to_bytes(4, "big") + payload).hexdigest()
        if key in self.runs:
            self.cached += 1
            return self.runs[key]
        if self.max_calls is not None and self.calls >= self.max_calls:
            raise BudgetExhausted
        with tempfile.TemporaryDirectory(prefix="toolbisect-") as folder:
            path = os.path.join(folder, "catalog.json")
            with open(path, "wb") as handle:
                handle.write(payload)
            self.calls += 1
            run = execute([part.replace("{file}", path) for part in self.command], self.timeout,
                          self.expect)
        if run["timeout"]:
            self.timeouts += 1
        if self._classify(run) in (ACCEPT, REJECT):  # anything else may be temporary: do not keep it
            self.runs[key] = run
            if self.cache_file:
                self.cache_file.write(json.dumps({"key": key, "run": run}) + "\n")
                self.cache_file.flush()
        return run

    def test(self, tools: list, label: str = "") -> str:
        payload = self.catalog.encode(tools)
        digest = hashlib.sha256(payload).digest()
        if digest in self.memory:
            verdict, self.last_output = self.memory[digest]
            return verdict
        verdict, output = self._vote(payload)
        if verdict == UNDECIDED:
            self.undecided += 1
        elif verdict == OTHER:
            self.other_errors += 1
        self.memory[digest] = (verdict, output)
        self.last_output = output
        budget = "" if self.max_calls is None else f"/{self.max_calls}"
        self.progress(f"[{self.calls}{budget}] {self.stage}: {label or f'{len(tools)} tool(s)'} -> {verdict}")
        return verdict

    def _vote(self, payload: bytes) -> tuple[str, str]:
        counts = {ACCEPT: 0, REJECT: 0, OTHER: 0, UNDECIDED: 0}
        outputs: dict[str, str] = {}
        for attempt in range(self.repeat):
            run = self._run_once(payload, attempt)
            verdict = self._classify(run)
            counts[verdict] += 1
            outputs.setdefault(verdict, run["output"])
            if self.repeat_rule == "majority" and counts[verdict] * 2 > self.repeat:
                break
            if self.repeat_rule == "any" and verdict == REJECT:
                break
            if self.repeat_rule == "all" and verdict == ACCEPT:
                break
        if sum(1 for n in counts.values() if n) > 1:
            self.unstable += 1
        seen = [v for v, n in counts.items() if n]
        if self.repeat_rule != "majority":
            deciding = REJECT if self.repeat_rule == "any" else ACCEPT
            winner = deciding if counts[deciding] else seen[0] if len(seen) == 1 else UNDECIDED
        else:
            winner = next((v for v, n in counts.items() if n * 2 > self.repeat), UNDECIDED)
        return winner, outputs.get(winner, next(iter(outputs.values()), ""))


def stderr_progress(message: str) -> None:
    print(message, file=sys.stderr, flush=True)
