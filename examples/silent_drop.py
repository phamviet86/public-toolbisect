#!/usr/bin/env python3
"""Test command for silent drops: fail when a client loads fewer tools than the catalog has.

    toolbisect run tools.json -- python3 examples/silent_drop.py {file} \\
        --count '(\\d+) tools loaded' -- my-client --server "python3 serve_catalog.py {file}"

The client command runs without a shell and must print how many tools it loaded. The first group of
--count is that number. Exit codes: 0 all tools loaded, 1 some missing, 125 no number found.
"""

import argparse
import json
import re
import subprocess
import sys

cut = sys.argv.index("--")
parser = argparse.ArgumentParser()
parser.add_argument("file")
parser.add_argument("--count", required=True, metavar="REGEX")
options = parser.parse_args(sys.argv[1:cut])

with open(options.file, encoding="utf-8") as handle:
    document = json.load(handle)
tools = document.get("result", document)["tools"] if isinstance(document, dict) else document

client = subprocess.run(sys.argv[cut + 1:], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, text=True, errors="replace")
match = re.search(options.count, client.stdout)
if not match:
    print("no tool count in the client's output:", client.stdout[-500:])
    sys.exit(125)
loaded = int(match.group(1))
print(f"{loaded} of {len(tools)} tools loaded")
sys.exit(0 if loaded >= len(tools) else 1)
