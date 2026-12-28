# toolbisect

Find which tools make an LLM tool catalog fail, and shrink each one to a minimal schema that still fails.

AI agents receive their tools as a list of JSON Schemas: an MCP `tools/list` result, or the `tools` array of a provider's API. One schema that a provider, gateway or client does not like can make the whole request fail with an error that names no tool, or make every tool disappear without an error. People then remove tools by hand until it works:

- In a session with 208 tools, any one of four tools made a gateway reject every request. The reporter [bisected the tools and minimized a schema](https://github.com/morluto/rea/issues/3800).
- One schema without a root `type` made a client [drop every tool of a server](https://github.com/anthropics/claude-code/issues/88049), with no message on either side.
- One tool among about 190 was found by [testing tools and fields one at a time](https://github.com/NousResearch/hermes-agent/issues/104796).
- One tool of 27 with a top-level `anyOf` [broke whole sessions](https://github.com/makenotion/notion-mcp-server/issues/340) with two providers.

toolbisect does that search for you. You give it the catalog and any command that tells good from bad. It is for people who write MCP servers, gateways, clients and agents.

## Example

This runs offline from a clone of this repository. The catalog has 200 invented tools. `demo_gateway.py` is a fake gateway that rejects three schema patterns from the reports above, always with the same unhelpful error.

```console
$ toolbisect run examples/demo_catalog.json -q -- python3 examples/demo_gateway.py {file}
200 tools (mcp), 79 test calls (0 more from the cache)

Culprit 1: list_commit_037  (/tools/37)
  error: 400 A parameter specified in the request is not valid
  reduced from 424 to 78 bytes (1-minimal: no single step makes it smaller and still failing):
    {
      "name": "a",
      "inputSchema": {
        "type": "object",
        "properties": {
          "a": {
            "enum": [
              "w"
            ]
          }
        }
      }
    }
  what remains, and where it is in your catalog:
    /name = "a"   <- /tools/37/name (was "list_commit_037")
    /inputSchema/type = "object"   <- /tools/37/inputSchema/type
    /inputSchema/properties/a/enum = ["w"]   <- /tools/37/inputSchema/properties/format/enum

[... culprits 2 and 3: delete_user_118 and list_milestone_163 ...]

Accepted without the findings above: 197 of 200 tools.
```

The first culprit is an `enum` with no `type` next to it, at `/tools/37/inputSchema/properties/format`.

## Install

Python 3.10 or newer. No other dependencies.

```sh
pip install git+https://github.com/phamviet86/public-toolbisect
```

Or run it without installing, with [uv](https://docs.astral.sh/uv/):

```sh
uvx --from git+https://github.com/phamviet86/public-toolbisect toolbisect --help
```

## Set up for AI agents

toolbisect is a debugging tool for occasional use, so a project needs no dependency on it. One line in the project's instruction file is enough, and it works on every machine that has `uv`.

Give your agent the link to this repository and ask it to set up toolbisect in your project.

If you are the agent and the user asked for this:

1. Check that `uvx --version` works. If it does not, ask the user before you install `uv`.
2. Run the command from the line below with `--version` in place of the subcommand. Expect `toolbisect 0.1.2`.
3. Add this line to the instruction file that the project already uses, such as `CLAUDE.md` or `AGENTS.md`, unless it already mentions toolbisect:

   ```markdown
   - When a request with many tools is rejected and the error does not name the tool, or all tools of an MCP server disappear without an error, find the cause with toolbisect: `uvx --from git+https://github.com/phamviet86/public-toolbisect@eb8116e toolbisect`. First read <https://raw.githubusercontent.com/phamviet86/public-toolbisect/eb8116e/skills/toolbisect/SKILL.md>. Ask the user before a test command calls a paid API.
   ```

4. Show the user the line you added.

The line names a fixed commit, so every machine runs the same version. To update, replace the commit in both places.

## Quick start

1. Get the catalog. For a stdio MCP server:

   ```sh
   toolbisect fetch -o tools.json -- npx -y @modelcontextprotocol/server-everything stdio
   ```

   This starts the server on your machine and asks for its tool list. It calls no tool. You can also save the `tools` array of a failing request.

2. Choose a test command (next section) and run it:

   ```sh
   toolbisect run tools.json --out result -- python3 my_test.py {file}
   ```

`--out` writes:

| File | Content |
| --- | --- |
| `result.json` | everything below as data (also printed with `--json`) |
| `culprit-N.json`, `combination-N.json` | minimal catalogs, in the shape of your input, with real values, byte for byte as tested |
| `clean.json` | your catalog without the findings, byte for byte as tested, when that was accepted |
| `report.md` | a redacted bug report |

Accepted inputs: an MCP `tools/list` result (with or without the JSON-RPC envelope), a list of MCP tools, OpenAI tools for Chat Completions or Responses, Anthropic tools, a list of `{name, parameters}`, a list of bare schemas, or a request body with a `tools` array. Candidates keep the same shape and any other fields.

Useful options of `run` (all: `toolbisect run --help`):

| Option | Use |
| --- | --- |
| `--expect REGEX` | count a rejection only when the output matches, so the search stays on one error |
| `--max-calls N` | stop after N runs of the command (default 300) and print the best result so far |
| `--timeout SECONDS` | limit for one run (default 60); a timeout is undecided |
| `--skip-code N` | exit code for "undecided" (default 125, as in `git bisect run`) |
| `--repeat N`, `--repeat-rule` | repeat a flaky command; reject on the `majority`, `any` or `all` of the runs |
| `--invert` | exit 0 means rejected |
| `--no-reduce` | only find the culprits |
| `--anonymize-names` | replace names in `report.md` where the failure survives it |

Results are cached in `.toolbisect/`. To resume a run that hit its budget, run the same command again: cached runs are free. The cache key covers the candidate, the command, `--expect` and the content of files the command names, but not files those import, environment variables or the remote service. Use `--no-cache` when one of these has changed. Only accepted and rejected runs are kept; undecided runs and other errors are run again.

Exit codes: 0 finished, 2 bad input, 3 failure not reproduced, 4 incomplete, 130 interrupted.

## Write a test command

The command gets the path of a candidate catalog in place of `{file}`. No shell is involved.

- Exit 0: the catalog is accepted.
- Exit 125: undecided, for example a rate limit or a network error. Never report these as a rejection.
- Any other code: rejected. Print the error, so that `--expect` can match it.

The verdict must depend on the catalog alone. A command that runs into the timeout, or prints more than 100 MB, is stopped and undecided.

Ready scripts in [`examples/`](examples):

- `check_json_schema.py` checks every schema against the JSON Schema standard. It needs the `jsonschema` package.
- `http_endpoint.py` sends the catalog to a model endpoint. It converts MCP tools to the OpenAI or Anthropic form and reads the key from `ENDPOINT_KEY`.

  ```sh
  export ENDPOINT_URL=https://.../v1/chat/completions ENDPOINT_KEY=...
  toolbisect run tools.json --max-calls 100 -- \
    python3 examples/http_endpoint.py --api openai-chat --model MODEL {file}
  ```

  **Every call sends your tool names, descriptions and schemas to that endpoint, and every accepted call can cost money.** Set `--max-calls`. This script was tested only against a local fake server, not against a paid API.
- `silent_drop.py` is for clients that drop tools without an error, described next.

### Tools that disappear without an error

There is no error to detect, so compare counts: the client must report how many tools it loaded. `silent_drop.py` runs a client command, reads that number, and fails when it is smaller than the number of tools in the candidate. `serve_catalog.py` is a stdio MCP server that offers whatever is in a catalog file, so the client has something to connect to.

```sh
toolbisect run tools.json -- python3 examples/silent_drop.py {file} \
  --count '(\d+) tools loaded' -- \
  my-client --list-tools --server "python3 examples/serve_catalog.py {file}"
```

`my-client` and its options stand for your client. If it only reads a config file, write a small script that creates the config for `{file}`, starts the client and prints the count.

## How it works

**Stage 1 finds every culprit.** It checks that the full catalog fails and that an empty catalog, a plain probe tool or a single tool passes. Then it halves the failing set until one tool is left, runs that tool alone to confirm it, sets it aside and repeats until the rest is accepted. When each failure is caused by one tool and no run is undecided, this takes at most `k * (ceil(log2 n) + 3) + 3` calls for `k` culprits among `n` tools.

When the last tool passes on its own, no single tool is to blame. toolbisect then tests for duplicate names, a limit on the number of tools, a limit on the total size, and a conflict between a few tools. It names a cause only after a run that rules out the others: renamed tools for a duplicate name, fewer but larger probe tools for a count limit, probe tools of two sizes for a size limit. When the runs cannot tell a conflict from a limit, the report says so (`ambiguous-limit`).

For conflicts, one tool of each is set aside, and the search then puts it back to look for further conflicts with it. All but one of the tools that share a name are set aside too, and come back under a distinct name. The report then says `tested under the name ...`.

An undecided run never clears or blames a tool and never supports a statement. A result that depends on one is reported as incomplete or not proven minimal.

**Stage 2 shrinks each culprit.** It removes properties, `required` entries, keywords, and `enum` and combiner members, replaces a schema with one of its subschemas, inlines or removes `$defs`, and shortens strings and names. `required` and local `$ref` are kept valid at each step, and each step must make the tool smaller or remove a `$ref`, so the reduction always ends. The result is 1-minimal: none of these single steps, applied to the final schema, still fails. It is not always the smallest possible schema.

By default the reducer avoids steps that can cause a *different* failure in a strict validator: it does not remove `type`, the `items` of an array or the `properties` of an object, and it does not empty an `enum` or `anyOf`. So a `type` in the result is not proof that the `type` matters. `--aggressive` lifts the first three rules; use it with `--expect`.

Calls measured on seeded random catalogs of 200 tools, 60 catalogs per row (`python3 tests/call_counts.py`):

| Culprits | Calls to find them: fewest / median / most | Bound | Calls to shrink them: fewest / median / most |
| --- | --- | --- | --- |
| 1 | 10 / 11 / 12 | 14 | 4 / 20 / 68 |
| 2 | 17 / 20 / 23 | 25 | 6 / 39 / 106 |
| 3 | 24 / 29 / 33 | 36 | 8 / 65 / 127 |
| 6 | 48 / 57 / 62 | 69 | 52 / 134 / 206 |

The same script measures drift. With an unhelpful error and a strict fake validator, 0 of 600 default reductions ended on another failure than the planted one; with `--aggressive`, 497 of 600 did. Real schemas and validators differ, so expect other numbers.

## Limits

- The search assumes that adding tools never repairs a failure. If it does, culprits can be missed.
- If several errors exist and `--expect` selects one, tools with another error are listed separately and the exit code is 4.
- Conflicts between tools: the search looks for more than one, but does not prove that there are no others. After a count or size limit it also leaves out tools that no longer fit, and then only the subset that it kept was accepted; the report gives its size.
- When a count or size limit is found, the other tools are checked in groups that fit the limit. A conflict between two tools in different groups is then missed.
- A size limit is given as a range, measured on the `tools` array as compact JSON. With few or very small tools it often cannot be told apart from a count limit or a conflict, and is reported as `ambiguous-limit`.
- A provider can count tools or bytes in a way that probe tools do not trigger. Such limits are also reported as ambiguous.
- Without `--expect` the reducer can still move to a different failure. The report warns when the error text changed; compare the two.
- Numbers, `pattern`, `format` and boolean values are kept or removed, never simplified. `$dynamicRef`, `$anchor` and `$id` are treated as ordinary keywords, so references that depend on them can break.
- One command runs at a time; there is no parallel mode.
- `fetch` supports stdio servers only, and stops at 32 MiB per message or 128 MiB in total. Gemini `functionDeclarations` are not recognized.
- Tested on Linux with Python 3.10 and 3.13. macOS and Windows are untested.

## Privacy

toolbisect itself sends nothing anywhere. Your test command may.

`report.md` copies only known schema keywords. It replaces descriptions, titles, defaults, examples, `enum` and `const` values, and the names and values of unknown keywords and fields with placeholders, at any depth. It also gives the verdict on the redacted form: rejected, accepted, another error, undecided or not tested, and warns when its error text differs from the one before redaction. A local `$ref` that leads through a replaced name is rewritten to the new one. **Tool and property names (also in `required`), `$defs` names, `pattern` and `patternProperties`, `format`, anchors, local `$ref` and numeric limits stay visible.** With `--anonymize-names`, a name is shown only when a run proved that the failure needs the names of that finding; `pattern`, `patternProperties` and `format` stay visible. If a schema cannot be redacted, it is left out of the report. Read it before you share it. The error text is left out unless you pass `--include-output`.

The terminal output, `result.json`, the minimal catalogs, `clean.json` and the cache in `.toolbisect/` are **not** redacted. The cache holds the output of your command.

## Prior art

- [toolcall-doctor](https://github.com/aldi949/toolcall-doctor) is the nearest. It shrinks one failing Chat Completions request over HTTP and verifies a cause and a remedy against the same runtime, which toolbisect does not do. It takes a request and a contract, not an MCP catalog and an arbitrary command.
- [Splinter](https://github.com/TheWeirdDee/splinter) compares the MCP SDK client with one client, Kiro, and reduces the tool list with delta debugging. Use it when a tool is listed but never called in Kiro.
- [Shrink Ray](https://github.com/DRMacIver/shrinkray) and [ReproSlice](https://github.com/Bad33/reproslice) reduce any file or any JSON with a test command. They are more general. They do not know about tools, `required` or `$ref`, and return one reduced failure, not a list of culprits.
- [toolglot](https://github.com/Agentdrops/toolglot) and [mcp-strict-check](https://pypi.org/project/mcp-strict-check/) know published provider rules and need no test calls. Try them first when your provider is one they cover; toolglot also rewrites schemas.
- [mcp-tester](https://github.com/ar70n/mcp-tester) tests whether an MCP server follows the protocol.

These comparisons come from the projects' own pages, read in December 2026; the tools were not run. The method is delta debugging, with group testing in stage 1.

## License

[MIT](LICENSE)
