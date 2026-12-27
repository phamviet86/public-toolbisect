"""A fake strict provider: `python fake.py RULE[,RULE...] FILE`. Exit 1 and one error when a rule is broken."""

import collections
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from toolbisect.catalog import Catalog, dumps, schema_path, tool_name  # noqa: E402
from toolbisect.schema import at, resolve, walk  # noqa: E402


def schemas(tools):
    for tool in tools:
        path = schema_path(tool)
        if path is not None:
            yield at(tool, path)


def nodes(tools):
    for schema in schemas(tools):
        for path, node in walk(schema):
            yield schema, path, node


def behind_ref(schema):
    """Nodes inside the target of a $ref that is used outside $defs."""
    for path, node in walk(schema):
        if "$ref" in node and path[:1] != ("$defs",):
            target = resolve(schema, node["$ref"])
            if target is not None:
                yield from (n for _, n in walk(at(schema, target)))


RULES = {
    "root-type": lambda tools, _: any(s.get("type") != "object" for s in schemas(tools) if isinstance(s, dict)),
    "enum-type": lambda tools, _: any("enum" in n and "type" not in n for _, _, n in nodes(tools)),
    "empty-anyof": lambda tools, _: any(n.get("anyOf") == [] for _, _, n in nodes(tools)),
    "bool-required": lambda tools, _: any(isinstance(n.get("required"), bool) for _, _, n in nodes(tools)),
    "oneof-behind-ref": lambda tools, _: any("oneOf" in n for s in schemas(tools) for n in behind_ref(s)),
    "items": lambda tools, _: any(n.get("type") == "array" and "items" not in n for _, _, n in nodes(tools)),
    "properties": lambda tools, _: any(n.get("type") == "object" and "properties" not in n for _, _, n in nodes(tools)),
    "dangling": lambda tools, _: any("$ref" in n and resolve(s, n["$ref"]) is None for s, _, n in nodes(tools)),
    "dup-names": lambda tools, _: max(collections.Counter(map(tool_name, tools)).values(), default=0) > 1,
    "long-description": lambda tools, _: any(len(n.get("description", "")) > 1024 for _, _, n in nodes(tools)),
    "count": lambda tools, n: len(tools) > int(n),
    "bytes": lambda tools, n: len(dumps(tools)) > int(n),
    "together": lambda tools, names: set(names.split("+")) <= {tool_name(t) for t in tools},
    "tool": lambda tools, names: bool(set(names.split("+")) & {tool_name(t) for t in tools}),
    "has-all": lambda tools, words: any(all(w in json.dumps(s) for w in words.split("+")) for s in schemas(tools)),
}


def broken(rules, tools):
    for rule in rules.split(","):
        name, _, value = rule.partition("=")
        if RULES[name](tools, value):
            return name
    return None


def main():
    rules, file = sys.argv[1:3]
    tools = Catalog.load(file).tools if json.load(open(file, encoding="utf-8")) not in ([], {"tools": []}) else []
    if rules.startswith("hang,"):
        rules = rules[5:]
        if len(tools) == 1 and tool_name(tools[0]) == os.environ.get("HANG_ON"):
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            with open(os.environ["PID_FILE"], "a") as handle:
                handle.write(f"{child.pid}\n{os.getpid()}\n")
            time.sleep(60)
    rule = broken(rules, tools)
    if rule:
        print(f"400 error in rule {rule}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
