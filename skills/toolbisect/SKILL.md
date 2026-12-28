---
name: toolbisect
description: Finds which tool schemas make an LLM tool catalog fail and shrinks each to a minimal failing schema. Use when a request with many tools or MCP servers is rejected with an unclear error (400, "invalid parameter", "invalid schema"), when all tools of an MCP server disappear silently, or when someone needs a small reproduction of a tool schema bug.
---

# toolbisect

Use it when the failure goes away without tools and the error does not say which tool is wrong. If the error already names the tool and the keyword, fix that instead.

## Steps

1. Choose how to call it, and use that form wherever a step says `toolbisect`:
   - the command in the project's instruction file (`CLAUDE.md`, `AGENTS.md`), when there is one
   - `toolbisect`, when `toolbisect --version` works
   - `uvx --from git+https://github.com/phamviet86/public-toolbisect toolbisect`, which needs [uv](https://docs.astral.sh/uv/) and installs nothing permanently. Ask the user before the first run, because it downloads and runs code.
2. Get the catalog as a JSON file:
   - from a stdio MCP server: `toolbisect fetch -o tools.json -- <server command>` (this starts the server; it calls no tool)
   - or save the `tools` array of the failing request.
3. Write a test command that takes the path of a catalog: exit 0 accepted, 1 rejected, 125 undecided. Print the error. Return 125 for rate limits, authentication errors, server errors and network errors. Start from the scripts in the repository's `examples/` folder: `http_endpoint.py`, `check_json_schema.py`, `silent_drop.py`. They are not part of the installed package: clone <https://github.com/phamviet86/public-toolbisect> into a temporary folder to get them.
4. Run the test command once on the full catalog and once on a catalog with one simple tool. It must reject the first and accept the second.
5. Run `toolbisect run tools.json --json --out result --max-calls 100 -- <command> {file}`. Add `--expect '<regex>'` with a stable part of the error when the error text is specific.
6. Read the exit code: 0 finished, 3 not reproduced, 4 incomplete. After 4, run the same command again with the same `--max-calls` to continue; finished calls come from the cache.

## Before you spend or send anything

- A test command that calls a model API sends the tool names, descriptions and schemas there, and accepted calls can cost money. Tell the user the endpoint and the `--max-calls` value, and get their agreement first.
- Read keys from environment variables. Never put them in the command line.
- `result/report.md` is redacted but still shows names. Let the user read it before it is posted anywhere. The other files are not redacted.

## Reading the result

- `culprits`: tools that fail alone. `reduced` is a minimal form, not always the smallest possible; `remaining[].original` is the JSON Pointer in the input catalog.
- `combinations`: failures no single tool causes: `duplicate-name`, `count-limit`, `size-limit`, `ambiguous-limit` (a conflict or a limit, not separated), `interaction` (a conflict; limits ruled out), `unexplained`. Do not blame one tool for these.
- `missing: true`: something is missing, often the root `"type": "object"`.
- `reduced_output` differs from `output`: the error changed while shrinking. Check that it is the same failure.
- `notes`: limits of this result. Pass them on.
- `minimal: false` or `complete: false`: say so when you report the result.
- A `type`, `items` or `properties` left in the reduced schema may be there only because the reducer does not remove it by default.
- Run the test command on `result/culprit-1.json` and compare the error with the original one before you state a cause.
