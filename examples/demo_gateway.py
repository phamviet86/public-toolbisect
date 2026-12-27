#!/usr/bin/env python3
"""A fake strict gateway for trying toolbisect offline: python3 demo_gateway.py FILE

It rejects the whole catalog, with one error that names neither the tool nor the reason, when any
schema has one of three constructs taken from public bug reports:
  - `enum` without a `type` next to it
  - `anyOf: []`
  - a boolean `required`
"""

import json
import sys


def bad(node) -> bool:
    if isinstance(node, list):
        return any(map(bad, node))
    if not isinstance(node, dict):
        return False
    if isinstance(node.get("enum"), list) and "type" not in node:
        return True
    if node.get("anyOf") == [] or isinstance(node.get("required"), bool):
        return True
    return any(map(bad, node.values()))


with open(sys.argv[1], encoding="utf-8") as handle:
    tools = json.load(handle)["tools"]
if any(bad(tool["inputSchema"]) for tool in tools):
    print("400 A parameter specified in the request is not valid")
    sys.exit(1)
