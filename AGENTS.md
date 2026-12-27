# AGENTS.md

Python 3.10+, standard library only. No build step.

## Commands

- Test: `python3 -m unittest discover -s tests` (about 80 s, offline; one test is skipped without the `jsonschema` package)
- One test: `python3 -m unittest discover -s tests -k test_pair_and_triple`
- Run from source: `PYTHONPATH=src python3 -m toolbisect --help`
- More random validators: `TRUTH_SEEDS=20000 PYTHONPATH=tests python3 -m unittest test_truth` (default 3000)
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
- `tests/test_truth.py`: random validators with planted rules; checks that no statement of the search is false
- `examples/`: test commands; `demo_catalog.json` is written by `make_demo_catalog.py`

## Rules

- Every change to a schema goes through `Doc.edit`, which re-points local references and refuses an edit that would leave one dangling.
- `reduce.measure` must fall with every accepted step; `Reducer.candidate` enforces it. Do not bypass it, or the reduction may not end.
- By default no operation may create a construct that strict validators reject. `test_opaque_error_does_not_drift` checks this.
- An undecided run is never evidence: do not clear or blame a tool because of it, do not state anything from it, and do not cache it. Compare with `ACCEPT` and `REJECT` explicitly; there are four verdicts.
- A new kind of finding needs a check in `test_truth.py` against the planted rules.
- Every local reference must name the same place before and after redaction; `test_references_survive_redaction_and_new_names` checks this.
- A failure while a report is made must not lose the result of the search.
- Redaction keeps only what `report.py` lists as visible. Never copy a value because it looks harmless.
- When output shown in `README.md` changes, run the example again and update it.
