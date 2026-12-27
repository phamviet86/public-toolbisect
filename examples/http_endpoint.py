#!/usr/bin/env python3
"""Test command: does an HTTP model endpoint accept the catalog?

    export ENDPOINT_URL=https://.../v1/chat/completions
    export ENDPOINT_KEY=...            # read from the environment, never from the command line
    toolbisect run tools.json --max-calls 100 -- \\
        python3 examples/http_endpoint.py --api openai-chat --model MODEL {file}

WARNING: every call sends your tool names, descriptions and schemas to that endpoint, and every
accepted call may be billed as a model request. Set --max-calls, and use a cheap model that shows
the same failure.

Exit codes: 0 for 2xx, 1 for 400, 413 and 422, 125 (undecided) for everything else, such as a bad
key, a rate limit, a server error or no connection.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

UNDECIDED = 125


def convert(tool: dict, api: str) -> dict:
    """An MCP, OpenAI or Anthropic tool in the form the endpoint expects."""
    body = tool.get("function") if isinstance(tool.get("function"), dict) else tool
    schema = next((body[k] for k in ("inputSchema", "input_schema", "parameters") if k in body), None)
    if schema is None:
        return tool  # a provider's built-in tool
    fields = {"name": body.get("name")}
    if "description" in body:
        fields["description"] = body["description"]
    if "strict" in body:
        fields["strict"] = body["strict"]
    if api == "anthropic":
        return {**fields, "input_schema": schema}
    fields["parameters"] = schema
    if api == "openai-chat":
        return {"type": "function", "function": fields}
    return {"type": "function", **fields}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", choices=("openai-chat", "openai-responses", "anthropic"), required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--timeout", type=float, default=50)
    parser.add_argument("file")
    options = parser.parse_args()
    url, key = os.environ.get("ENDPOINT_URL", ""), os.environ.get("ENDPOINT_KEY", "")
    if not url.startswith(("https://", "http://localhost", "http://127.0.0.1")):
        print("set ENDPOINT_URL to an https:// URL")
        return UNDECIDED

    with open(options.file, encoding="utf-8") as handle:
        document = json.load(handle)
    if isinstance(document, dict):
        document = document.get("result", document)["tools"]
    tools = [convert(tool, options.api) for tool in document]

    headers = {"Content-Type": "application/json", "User-Agent": "toolbisect-example"}
    if options.api == "anthropic":
        headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
        body = {"model": options.model, "max_tokens": 1, "messages": [{"role": "user", "content": "hi"}]}
    elif options.api == "openai-chat":
        headers["Authorization"] = f"Bearer {key}"
        body = {"model": options.model, "messages": [{"role": "user", "content": "hi"}]}
    else:
        headers["Authorization"] = f"Bearer {key}"
        body = {"model": options.model, "input": "hi"}
    if tools:
        body["tools"] = tools

    request = urllib.request.Request(url, json.dumps(body).encode(), headers)
    try:
        with urllib.request.urlopen(request, timeout=options.timeout) as response:
            print(response.status)
            return 0
    except urllib.error.HTTPError as error:
        print(error.code, error.read(4000).decode("utf-8", "replace"))
        return 1 if error.code in (400, 413, 422) else UNDECIDED
    except OSError as error:
        print(f"no answer: {error}")
        return UNDECIDED


if __name__ == "__main__":
    sys.exit(main())
