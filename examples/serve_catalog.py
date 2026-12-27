#!/usr/bin/env python3
"""A stdio MCP server that offers the tools of a catalog file: python3 serve_catalog.py FILE [--page N]

Use it to test an MCP client: let the test command start the client with this server configured,
then check how many tools the client loaded. No tool does anything. It speaks MCP 2026-07-28
and, for clients that start with `initialize`, the older handshake.
"""

import argparse
import json
import sys

MODERN, LEGACY = "2026-07-28", ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
INFO = {"name": "catalog", "version": "1.0.0"}

parser = argparse.ArgumentParser()
parser.add_argument("file")
parser.add_argument("--page", type=int, default=0, help="tools per page (default: all)")
options = parser.parse_args()
with open(options.file, encoding="utf-8") as handle:
    document = json.load(handle)
tools = document.get("result", document)["tools"] if isinstance(document, dict) else document


def answer(method, params):
    version = params.get("_meta", {}).get("io.modelcontextprotocol/protocolVersion")
    if version not in (None, MODERN):
        return {"error": {"code": -32022, "message": "Unsupported protocol version",
                          "data": {"supported": [MODERN, *LEGACY], "requested": version}}}
    cached = {"ttlMs": 0, "cacheScope": "private"}
    if method == "server/discover":
        return {"result": {"resultType": "complete", "supportedVersions": [MODERN, *LEGACY],
                           "capabilities": {"tools": {}}, **cached,
                           "_meta": {"io.modelcontextprotocol/serverInfo": INFO}}}
    if method == "initialize":
        wanted = params.get("protocolVersion")
        return {"result": {"protocolVersion": wanted if wanted in LEGACY else LEGACY[0],
                           "capabilities": {"tools": {}}, "serverInfo": INFO}}
    if method == "ping":
        return {"result": {}}
    if method == "tools/list":
        cursor = params.get("cursor", "0")
        if not str(cursor).isdigit():
            return {"error": {"code": -32602, "message": "Invalid cursor"}}
        start = int(cursor)
        end = start + options.page if options.page > 0 else len(tools)
        result = {"resultType": "complete", "tools": tools[start:end], **cached}
        if end < len(tools):
            result["nextCursor"] = str(end)
        return {"result": result}
    if method == "tools/call":
        return {"result": {"resultType": "complete", "content": [{"type": "text", "text": "ok"}]}}
    return {"error": {"code": -32601, "message": "Method not found"}}


for line in sys.stdin:
    try:
        message = json.loads(line)
    except ValueError:
        continue
    if "id" in message and "method" in message:
        reply = answer(message["method"], message.get("params") or {})
        print(json.dumps({"jsonrpc": "2.0", "id": message["id"], **reply}), flush=True)
