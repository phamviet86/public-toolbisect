# Changelog

## 0.1.1

Fixes from an independent review of 0.1.0.

Privacy:

- The bug report is redacted from a list of known keywords. Before, schemas inside `dependencies`, and keys inside `default`, `const` and other data, were copied.

Wrong statements:

- A size limit is no longer reported as a count limit. Number and size are varied separately, and `ambiguous-limit` is reported when they cannot be told apart. This replaces `size-like`.
- Undecided runs no longer support a statement: not in limits, not in "1-minimal", and not in the verdict on the redacted schema.
- Further conflicts of a tool that was set aside are searched for, and the report says that others may exist.
- The report shows the error of the reduced form as well, and warns when it differs from the original.
- "Something is missing" is only stated after a run confirms it.

Other fixes:

- The reduction could run forever by swapping names of equal length. Every step must now make the tool smaller or remove a `$ref`.
- `$ref` inside schema-valued `dependencies` was not followed, so its definition could be removed.
- `--expect` is matched on the whole output, not on a shortened copy.
- The cache key covers files of any size and `--expect`; runs with another error are no longer cached.
- Saved catalogs have the exact bytes that were tested.
- `fetch` limits message sizes, no longer hangs when a server stops reading, and reports a `nextCursor` that is not a string.
- A bare schema with a list of types no longer crashes.

Changes in `result.json`: `shareable.verdict` replaces `shareable.reproduces`, `missing` replaces `empty_schema`, `set_aside` replaces `removed`; new are `notes`, `other_errors`, `undecided_steps`, `reduced_output` and `exact`.

## 0.1.0

First version.

- `toolbisect run`: finds every culprit in a tool catalog with any test command, reports duplicate names, count limits, size limits and conflicts between tools, and shrinks each culprit to a 1-minimal schema.
- `toolbisect fetch`: saves the tool list of a stdio MCP server (MCP 2026-07-28, with fallback to the `initialize` handshake).
- Redacted Markdown bug report, JSON output, minimal catalogs, cache, call budget, repeats for flaky commands.
- Example test commands for JSON Schema validity, HTTP endpoints and silent drops.
