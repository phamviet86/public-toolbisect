#!/usr/bin/env python3
"""Write demo_catalog.json: 200 invented tools, three of which demo_gateway.py rejects."""

import json
import os
import random

rng = random.Random(208)
NOUNS = "issue commit branch release label comment review milestone project page user team".split()
VERBS = "get list create update delete search".split()
FIELDS = "owner repo title body state since sort query cursor limit path".split()


def field(name):
    if name == "limit":
        return {"type": "integer", "minimum": 1, "maximum": 100, "description": "How many results to return."}
    if name in ("state", "sort"):
        return {"type": "string", "enum": ["open", "closed", "all"], "description": f"The {name} to use."}
    return {"type": "string", "description": f"The {name} to use."}


tools = []
for number in range(200):
    names = rng.sample(FIELDS, rng.randint(2, 6))
    tools.append({
        "name": f"{VERBS[number % len(VERBS)]}_{NOUNS[number % len(NOUNS)]}_{number:03d}",
        "description": "An invented tool for the toolbisect demo.",
        "inputSchema": {"type": "object", "properties": {n: field(n) for n in names},
                        "required": names[:1], "additionalProperties": False}})

tools[37]["inputSchema"]["properties"]["format"] = {"enum": ["png", "webp"], "description": "Image format."}
tools[118]["inputSchema"]["properties"]["options"] = {
    "type": "object", "description": "Conversion options.",
    "properties": {"do_ocr": {"type": "boolean", "default": False, "required": False},
                   "language": {"type": "string"}}}
tools[163]["inputSchema"]["properties"]["step"] = {"$ref": "#/$defs/Step"}
tools[163]["inputSchema"]["$defs"] = {
    "Step": {"type": "object", "required": ["target"], "properties": {
        "note": {"type": "string"}, "target": {"description": "Where to act.", "anyOf": []}}}}

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "demo_catalog.json"), "w") as handle:
    json.dump({"tools": tools}, handle, separators=(",", ":"))
    handle.write("\n")
