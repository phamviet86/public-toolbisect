"""Command line."""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sys

from . import __version__
from .catalog import Catalog, CatalogError
from .fetch import FetchError, fetch
from .oracle import BudgetExhausted, CommandError, Oracle, stderr_progress
from .reduce import Reducer
from .report import markdown, member, reduction, shareable, text
from .search import NotReproduced, Search

EXIT_FOUND, EXIT_USAGE, EXIT_NOT_REPRODUCED, EXIT_INCOMPLETE, EXIT_INTERRUPTED = 0, 2, 3, 4, 130

EPILOG = """exit codes: 0 search finished, 2 bad input or usage, 3 the failure was not reproduced,
4 incomplete (budget ended, or some tools stayed undecided), 130 interrupted"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="toolbisect", epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Find which tool schemas make a tool catalog fail, and shrink each to a minimal "
                    "schema that still fails.")
    parser.add_argument("--version", action="version", version=f"toolbisect {__version__}")
    commands = parser.add_subparsers(dest="action", required=True)

    run = commands.add_parser("run", help="find and shrink the culprits", epilog=EPILOG,
                              formatter_class=argparse.RawDescriptionHelpFormatter,
                              usage="toolbisect run CATALOG [options] -- COMMAND ... {file} ...",
                              description="COMMAND is run without a shell. {file} becomes the path of a candidate "
                                          "catalog. Exit 0 means accepted, any other code means rejected.")
    run.add_argument("catalog", help="JSON file: an MCP tools/list result, or OpenAI, Anthropic or plain tools")
    run.add_argument("--expect", metavar="REGEX", help="a rejection counts only when stdout or stderr matches")
    run.add_argument("--invert", action="store_true", help="exit 0 means rejected, any other code accepted")
    run.add_argument("--skip-code", type=int, action="append", metavar="N",
                     help="exit code that means undecided; repeatable (default: 125)")
    run.add_argument("--timeout", type=float, default=60, metavar="SECONDS",
                     help="limit per call; a timeout is undecided (default: 60)")
    run.add_argument("--max-calls", type=int, default=300, metavar="N",
                     help="run the command at most N times, not counting cached runs (default: 300)")
    run.add_argument("--repeat", type=int, default=1, metavar="N", help="run each candidate up to N times")
    run.add_argument("--repeat-rule", choices=("majority", "any", "all"), default="majority",
                     help="rejected when most, any or all of the repeats are (default: majority)")
    run.add_argument("--no-reduce", action="store_true", help="only find the culprits")
    run.add_argument("--aggressive", action="store_true",
                     help="also remove `type`, `items` and `properties`; use with --expect")
    run.add_argument("--anonymize-names", action="store_true",
                     help="replace names in the bug report when the failure survives it")
    run.add_argument("--include-output", action="store_true", help="put the command's output in the bug report")
    run.add_argument("--json", action="store_true", help="print the result as JSON")
    run.add_argument("--out", metavar="DIR", help="write result.json, report.md and minimal catalogs to DIR")
    run.add_argument("--cache-dir", default=".toolbisect", metavar="DIR", help="default: .toolbisect")
    run.add_argument("--no-cache", action="store_true", help="neither read nor write the cache")
    run.add_argument("-q", "--quiet", action="store_true", help="no progress on stderr")

    get = commands.add_parser("fetch", help="save the tools/list of a stdio MCP server",
                              usage="toolbisect fetch [options] -- SERVER_COMMAND ...",
                              description="This starts the server command on your machine. No tool is called.")
    get.add_argument("-o", "--output", metavar="FILE", help="default: stdout")
    get.add_argument("--timeout", type=float, default=30, metavar="SECONDS", help="per answer (default: 30)")
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    command: list[str] = []
    if "--" in argv:
        cut = argv.index("--")
        argv, command = argv[:cut], argv[cut + 1:]
    parser = build_parser()
    options = parser.parse_args(argv)
    if not command:
        parser.error("put the command after `--`")
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="json-escape")
    try:
        return _fetch(options, command) if options.action == "fetch" else _run(options, command)
    except (CatalogError, CommandError, FetchError, OSError, re.error) as error:
        print(f"toolbisect: {error}", file=sys.stderr)
        return EXIT_USAGE
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED


def _fetch(options, command: list[str]) -> int:
    tools, version = fetch(command, options.timeout)
    data = json.dumps({"tools": tools}, ensure_ascii=False, indent=2) + "\n"
    if options.output:
        with open(options.output, "w", encoding="utf-8", errors="json-escape") as handle:
            handle.write(data)
    else:
        sys.stdout.write(data)
    print(f"{len(tools)} tool(s), MCP {version}", file=sys.stderr)
    return 0


def _interrupt(signum, frame):
    raise KeyboardInterrupt


def _run(options, command: list[str]) -> int:
    if options.max_calls < 1 or options.repeat < 1 or options.timeout <= 0:
        raise CommandError("--max-calls, --repeat and --timeout must be positive")
    catalog = Catalog.load(options.catalog)
    if options.out:
        os.makedirs(options.out, exist_ok=True)  # better now than after a long search
    if catalog.next_cursor:
        print("toolbisect: warning: the catalog has a nextCursor, so it is only one page of the list",
              file=sys.stderr)
    oracle = Oracle(catalog, command, expect=options.expect, invert=options.invert,
                    skip_codes=options.skip_code or (125,), timeout=options.timeout, repeat=options.repeat,
                    repeat_rule=options.repeat_rule, max_calls=options.max_calls,
                    cache_dir=None if options.no_cache else options.cache_dir,
                    progress=None if options.quiet else stderr_progress)
    previous = signal.signal(signal.SIGTERM, _interrupt)
    try:
        return _bisect(options, catalog, oracle)
    except NotReproduced as error:
        print(f"toolbisect: {error}", file=sys.stderr)
        if oracle.last_output.strip():
            print(oracle.last_output.strip()[:2000], file=sys.stderr)
        return EXIT_NOT_REPRODUCED
    finally:
        signal.signal(signal.SIGTERM, previous)
        oracle.close()


def _bisect(options, catalog: Catalog, oracle: Oracle) -> int:
    search = Search(catalog, oracle)
    found, stopped, reducers = search.found, None, {}
    try:
        search.run()
        if not options.no_reduce:
            jobs = [((0, n), [i]) for n, i in enumerate(found.culprits)]
            jobs += [((1, n), c["tools"]) for n, c in enumerate(found.combinations) if 1 < len(c["tools"]) <= 3]
            for number, (key, indexes) in enumerate(jobs, 1):
                renamed = found.combinations[key[1]].get("renamed", {}) if key[0] else {}
                reducers[key] = Reducer(oracle, [search.distinct[i] if i in renamed else catalog.tools[i]
                                                 for i in indexes],
                                        [catalog.pointer(i) for i in indexes],
                                        aggressive=options.aggressive, label=f"finding {number}")
                reducers[key].run()
    except BudgetExhausted:
        stopped = f"the budget of {options.max_calls} calls ended"
    except KeyboardInterrupt:
        stopped = "interrupted"

    result = _result(options, catalog, oracle, found, reducers, stopped)
    # The result is printed first, so that a problem with the files cannot lose it.
    print(json.dumps(result, ensure_ascii=False, indent=2) if options.json else text(result), flush=True)
    if options.out:
        try:
            _write(options, catalog, result, found)
        except Exception as error:
            print(f"toolbisect: the files in {options.out} are not complete: {type(error).__name__}: {error}",
                  file=sys.stderr)
            return EXIT_USAGE
    if stopped == "interrupted":
        return EXIT_INTERRUPTED
    return EXIT_FOUND if result["complete"] else EXIT_INCOMPLETE


def _result(options, catalog, oracle, found, reducers, stopped) -> dict:
    culprits, combinations = [], []
    for n, index in enumerate(found.culprits):
        culprits.append({**member(catalog, index), "output": found.outputs[index],
                         **_details(options, catalog, oracle, reducers.get((0, n)), [index], stopped)})
    for n, item in enumerate(found.combinations):
        combinations.append({**item, "set_aside": [member(catalog, i) for i in item["set_aside"]],
                             "members": [{**member(catalog, i), **({"tested_as": item["renamed"][i]}
                                                                   if i in item.get("renamed", {}) else {})}
                                         for i in item["tools"]],
                             **_details(options, catalog, oracle, reducers.get((1, n)), item["tools"], stopped)})
    notes = []
    kinds = {c["kind"] for c in found.combinations}
    if kinds & {"interaction", "unexplained", "ambiguous-limit"}:
        gone = {i for c in found.combinations for i in c["set_aside"]}.union(found.culprits, found.unresolved)
        accepted = ""
        if found.clean and len(found.clean) == len(catalog.tools) - len(gone):
            accepted = "The tools that are left after setting the named ones aside were accepted together. "
        elif found.clean:
            accepted = f"Of the tools that are left, a subset of {len(found.clean)} that fits the limit was accepted. "
        notes.append(accepted +
                     "Other combinations of tools may fail too; the search does not rule that out.")
    if kinds & {"count-limit", "size-limit", "ambiguous-limit"}:
        notes.append("Tools were checked in groups that stay inside the limit, so a conflict between tools of "
                     "different groups would be missed.")
    if not oracle.cacheable:
        notes.append("A file named in the command could not be read, so nothing was cached.")
    return {"toolbisect": __version__, "notes": notes, "complete": found.complete and stopped is None,
            "stopped": stopped,
            "tools": len(catalog.tools), "shapes": catalog.kinds, "calls": oracle.calls, "cached": oracle.cached,
            "undecided": oracle.undecided, "other_errors": oracle.other_errors,
            "timeouts": oracle.timeouts, "unstable": oracle.unstable,
            "accepted_baseline": found.baseline, "anonymize_names": options.anonymize_names,
            "culprits": culprits, "combinations": combinations,
            "unresolved": [{**member(catalog, i), "verdict": v} for i, v in found.unresolved.items()],
            "clean_tools": None if found.clean is None else len(found.clean)}


def _details(options, catalog, oracle, reducer, indexes, stopped) -> dict:
    if reducer is None:
        return {"reduced": None, "minimal": False, "undecided_steps": 0, "reduced_output": "", "missing": False}
    details = reduction(catalog, reducer, indexes)
    if options.out:
        if stopped == "interrupted":
            oracle.max_calls = oracle.calls  # no new runs after Ctrl-C
        try:
            details["shareable"] = shareable(reducer, oracle, options.anonymize_names)
        except (Exception, KeyboardInterrupt) as error:  # the finding itself must survive this
            if isinstance(error, KeyboardInterrupt):
                oracle.max_calls = oracle.calls
            details["shareable"] = {"names": None, "verdict": None, "same_error": None, "tools": None,
                                    "error": type(error).__name__}
    return details


def _write(options, catalog, result, found) -> None:
    def save(name: str, value) -> None:
        with open(os.path.join(options.out, name), "w", encoding="utf-8", errors="json-escape") as handle:
            handle.write(value if isinstance(value, str)
                         else json.dumps(value, ensure_ascii=False, indent=2) + "\n")

    def save_catalog(name: str, tools: list) -> None:
        # The exact bytes that were tested: other white space could cross a size limit.
        with open(os.path.join(options.out, name), "wb") as handle:
            handle.write(catalog.encode(tools))

    save("result.json", result)
    save("report.md", markdown(result, options.include_output))
    for kind in ("culprits", "combinations"):
        for number, item in enumerate(result[kind], 1):
            if item["reduced"]:
                save_catalog(f"{kind[:-1]}-{number}.json", item["reduced"])
    if found.clean is not None:
        save_catalog("clean.json", [catalog.tools[i] for i in found.clean])
    print(f"toolbisect: wrote {options.out}", file=sys.stderr)
