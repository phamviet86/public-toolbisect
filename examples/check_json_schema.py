#!/usr/bin/env python3
"""Test command: is every tool schema a valid JSON Schema? python3 check_json_schema.py FILE

Needs the third-party package `jsonschema` (pip install jsonschema). Exits 125 (undecided) without
it. A schema that passes can still be refused by a provider that supports only part of the standard.
"""

import json
import sys

try:
    from jsonschema.exceptions import SchemaError
    from jsonschema.validators import Draft202012Validator, validator_for
except ImportError:
    print("install the `jsonschema` package first")
    sys.exit(125)

with open(sys.argv[1], encoding="utf-8") as handle:
    document = json.load(handle)
if isinstance(document, dict):
    document = document.get("result", document)
    document = document["tools"]

for tool in document:
    body = tool.get("function", tool)
    schema = next((body[k] for k in ("inputSchema", "input_schema", "parameters") if k in body), None)
    if schema is None:
        continue
    try:
        # MCP: a schema without $schema is read as JSON Schema 2020-12.
        validator_for(schema, default=Draft202012Validator).check_schema(schema)
    except SchemaError as error:
        print(f"invalid schema at {error.json_path}: {error.message}")
        sys.exit(1)
