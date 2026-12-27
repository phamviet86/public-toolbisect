"""Seeded random catalogs of valid, strict-friendly tools, and planted culprits."""

import random

WORDS = "path query limit cursor owner repo title body state labels since filter sort order page user team".split()


def schema(rng, depth=0):
    kind = rng.choice(["string", "integer", "boolean", "enum", "array", "object"] if depth < 3
                      else ["string", "integer", "boolean"])
    text = {"description": "The " + " ".join(rng.choices(WORDS, k=rng.randint(1, 8)))} if rng.random() < .7 else {}
    if kind == "enum":
        return {"type": "string", "enum": rng.sample(WORDS, rng.randint(2, 5)), **text}
    if kind == "array":
        return {"type": "array", "items": schema(rng, depth + 1), **text}
    if kind == "object":
        return {**obj(rng, depth + 1), **text}
    if kind == "string" and rng.random() < .3:
        return {"type": "string", "minLength": 1, "default": "abc", **text}
    return {"type": kind, **text}


def obj(rng, depth=0):
    names = rng.sample(WORDS, rng.randint(1, 5))
    return {"type": "object", "properties": {n: schema(rng, depth) for n in names},
            "required": sorted(rng.sample(names, rng.randint(1, len(names)))), "additionalProperties": False}


def mcp(rng, count):
    return [{"name": f"{rng.choice(WORDS)}_{rng.choice(WORDS)}_{i}", "description": "Does a thing.",
             "inputSchema": {"$schema": "https://json-schema.org/draft/2020-12/schema", **obj(rng)},
             "annotations": {"readOnlyHint": True}} for i in range(count)]


def plant(rng, tool, rule):
    """Break one rule somewhere in a tool, next to everything the tool already has."""
    root = tool["inputSchema"]
    holder = root
    for _ in range(rng.randint(0, 2)):
        inner = obj(rng, 2)
        holder["properties"]["nested"] = inner
        holder = inner
    if rule == "root-type":
        del root["type"]
    elif rule == "enum-type":
        holder["properties"]["mode"] = {"enum": ["fast", "slow", "auto"], "description": "How to run."}
    elif rule == "empty-anyof":
        holder["properties"]["choice"] = {"type": "string", "anyOf": [], "description": "Nothing to choose."}
    elif rule == "bool-required":
        holder["properties"]["flag"] = {"type": "boolean", "required": rng.random() < .5, "default": False}
    elif rule == "oneof-behind-ref":
        root["$defs"] = {
            "Step/Kind": {"type": "object", "properties": {
                "seed": {"type": "object", "properties": {}, "oneOf": [obj(rng, 2), obj(rng, 2)]}, "next": {"$ref": "#/$defs/Other"}},
                "required": ["seed"]},
            "Other": {"type": "object", "properties": {"self": {"$ref": "#/$defs/Other"}, "n": {"type": "integer"}}}}
        holder["properties"]["step"] = {"$ref": "#/$defs/Step~1Kind"}
    elif rule == "long-description":
        holder["properties"]["text"] = {"type": "string", "description": "word " * 500}
    else:
        raise ValueError(rule)


def convert(tools, shape):
    if shape == "mcp-result":
        return {"tools": tools}
    if shape == "mcp-list":
        return tools
    if shape == "rpc":
        return {"jsonrpc": "2.0", "id": 1, "result": {"tools": tools}}
    if shape == "schemas":
        return [t["inputSchema"] for t in tools]
    parts = [(t["name"], t["description"], t["inputSchema"]) for t in tools]
    if shape == "openai-chat":
        return [{"type": "function", "function": {"name": n, "description": d, "parameters": s}} for n, d, s in parts]
    if shape == "openai-responses":
        return {"model": "m", "tools": [{"type": "function", "name": n, "description": d, "parameters": s,
                                         "strict": False} for n, d, s in parts]}
    if shape == "anthropic":
        return [{"name": n, "description": d, "input_schema": s} for n, d, s in parts]
    return [{"name": n, "description": d, "parameters": s} for n, d, s in parts]


def rng(seed):
    return random.Random(seed)
