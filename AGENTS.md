# AGENTS.md

Python 3.10+, standard library only. No build step.

## Commands

- Test: `python3 -m unittest discover -s tests` (about 35 s, offline; one test is skipped without the `jsonschema` package)
- One test: `python3 -m unittest discover -s tests -k test_pair_and_triple`
- Run from source: `PYTHONPATH=src python3 -m toolbisect --help`
- Call counts quoted in the README: `python3 tests/call_counts.py`

## Layout

- `src/toolbisect/catalog.py`: input shapes, writing the same shape back, plain probe tools
- `src/toolbisect/oracle.py`: runs the test command; verdicts, timeout, repeats, budget, cache
- `src/toolbisect/search.py`: stage 1, group testing and failures that need several tools
- `src/toolbisect/schema.py`: schema positions, `$ref` upkeep, original location of each part (`Doc`)
- `src/toolbisect/reduce.py`: stage 2; `single_operations` defines what 1-minimal means
- `src/toolbisect/report.py`: text, redaction, Markdown report
- `src/toolbisect/fetch.py`: MCP stdio client
- `tests/fake.py`: fake validator with planted rules, used in process and as a command
- `examples/`: test commands; `demo_catalog.json` is written by `make_demo_catalog.py`

## Rules

- Every change to a schema goes through `Doc.edit`, which re-points local references and refuses an edit that would leave one dangling.
- Every reducer operation must make the tool smaller, or remove a `$ref`; otherwise the reduction may not end.
- By default no operation may create a construct that strict validators reject. `test_opaque_error_does_not_drift` checks this.
- An undecided run is never evidence: do not clear or blame a tool because of it, and do not cache it.
- When output shown in `README.md` changes, run the example again and update it.
