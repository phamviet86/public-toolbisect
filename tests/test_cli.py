import http.server
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import catalogs
from helpers import FAKE, HERE

ROOT = os.path.dirname(HERE)
EXAMPLES = os.path.join(ROOT, "examples")
DEMO = os.path.join(EXAMPLES, "demo_catalog.json")
GATEWAY = [sys.executable, os.path.join(EXAMPLES, "demo_gateway.py"), "{file}"]


def alive(pid):
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as handle:
            return handle.read().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        if os.path.isdir("/proc/self"):
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = folder.name

    def path(self, name, content=None):
        path = os.path.join(self.dir, name)
        if content is not None:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(content if isinstance(content, str) else json.dumps(content))
        return path

    def cli(self, *args, code=0, **env):
        done = subprocess.run([sys.executable, "-m", "toolbisect", *args], capture_output=True, text=True,
                              cwd=self.dir, env={**os.environ, "PYTHONPATH": os.path.join(ROOT, "src"), **env})
        self.assertEqual(done.returncode, code, done.stderr[-2000:] + done.stdout[-2000:])
        return done

    def catalog(self, count=12, seed=2, **rules):
        rng = catalogs.rng(seed)
        tools = catalogs.mcp(rng, count)
        for rule, place in rules.items():
            catalogs.plant(rng, tools[place], rule.replace("_", "-"))
        return tools


class Run(Case):
    def test_demo_cache_and_files(self):
        first = json.loads(self.cli("run", DEMO, "--json", "--out", "out", "--", *GATEWAY).stdout)
        self.assertEqual(sorted(c["index"] for c in first["culprits"]), [37, 118, 163])
        self.assertTrue(first["complete"] and all(c["minimal"] for c in first["culprits"]))
        self.assertTrue(all(c["shareable"]["verdict"] == "rejected" for c in first["culprits"]))
        for name in ("culprit-1.json", "culprit-2.json", "culprit-3.json"):
            command = [sys.executable, os.path.join(EXAMPLES, "demo_gateway.py"), os.path.join(self.dir, "out", name)]
            self.assertEqual(subprocess.run(command, capture_output=True).returncode, 1)
        clean = [sys.executable, os.path.join(EXAMPLES, "demo_gateway.py"), os.path.join(self.dir, "out", "clean.json")]
        self.assertEqual(subprocess.run(clean).returncode, 0)
        second = json.loads(self.cli("run", DEMO, "--json", "--out", "out", "--", *GATEWAY).stdout)
        self.assertEqual((second["calls"], second["cached"]), (0, first["calls"]))
        self.assertEqual(second["culprits"], first["culprits"])

    def test_resume_after_budget(self):
        whole = json.loads(self.cli("run", DEMO, "--json", "--no-cache", "--", *GATEWAY).stdout)
        cut = self.cli("run", DEMO, "--max-calls", "45", "--", *GATEWAY, code=4)
        self.assertIn("INCOMPLETE: the budget of 45 calls ended", cut.stdout)
        self.assertIn("NOT minimal", cut.stdout)
        rest = json.loads(self.cli("run", DEMO, "--json", "--", *GATEWAY).stdout)
        self.assertEqual(rest["cached"], 45)
        self.assertEqual(rest["calls"] + 45, whole["calls"])
        self.assertEqual(rest["culprits"], whole["culprits"])

    def test_edited_script_is_not_answered_from_the_cache(self):
        catalog = self.path("c.json", self.catalog())
        script = self.path("t.py", "import sys; print('old'); sys.exit('minLength' in open(sys.argv[1]).read())")
        command = ("run", catalog, "--json", "--no-reduce", "--", sys.executable, script, "{file}")
        self.cli(*command)
        self.path("t.py", "import sys; print('new'); sys.exit('minLength' in open(sys.argv[1]).read())")
        self.assertEqual(json.loads(self.cli(*command).stdout)["cached"], 0)

    def test_expect_keeps_the_same_error(self):
        catalog = self.path("c.json", self.catalog(enum_type=4, root_type=9))
        command = (sys.executable, FAKE, "root-type,enum-type", "{file}")
        # Exit 1 for both; the fake names the first broken rule only, so root-type hides enum-type.
        done = json.loads(self.cli("run", catalog, "--json", "--expect", "rule root-type", "--", *command, code=4).stdout)
        self.assertEqual([c["index"] for c in done["culprits"]], [9])
        self.assertEqual([c["index"] for c in done["unresolved"]], [4])
        self.assertIn("root-type", done["culprits"][0]["output"])

    def test_invert_and_shell_free_substitution(self):
        catalog = self.path("a b;$(x).json", self.catalog(enum_type=4))
        script = self.path("t.py", "import subprocess, sys\n"
                                   "sys.exit(not subprocess.run(sys.argv[1:-1] + [sys.argv[-1][5:]]).returncode)")
        done = json.loads(self.cli("run", catalog, "--invert", "--json", "--", sys.executable, script, sys.executable,
                                   FAKE, "enum-type", "path={file}").stdout)
        self.assertEqual([c["index"] for c in done["culprits"]], [4])

    def test_undecided_tool(self):
        catalog = self.path("c.json", self.catalog(enum_type=4))
        script = self.path("t.py", "import json, subprocess, sys\n"
                                   "names = [t['name'] for t in json.load(open(sys.argv[-1]))]\n"
                                   "if any(n.endswith('_9') for n in names): sys.exit(77)\n"
                                   "sys.exit(subprocess.run(sys.argv[1:]).returncode)")
        command = ("--", sys.executable, script, sys.executable, FAKE, "enum-type", "{file}")
        failed = self.cli("run", catalog, "--skip-code", "77", *command, code=3)
        self.assertIn("undecided on the full catalog", failed.stderr)

    def test_undecided_groups(self):
        # Groups of 2 to 5 tools are undecided, so the search has to work around them.
        catalog = self.path("c.json", self.catalog(enum_type=4))
        script = self.path("t.py", "import json, subprocess, sys\n"
                                   "if 2 <= len(json.load(open(sys.argv[-1]))) <= 5: sys.exit(125)\n"
                                   "sys.exit(subprocess.run(sys.argv[1:]).returncode)")
        done = json.loads(self.cli("run", catalog, "--json", "--", sys.executable, script, sys.executable, FAKE,
                                   "enum-type", "{file}").stdout)
        self.assertEqual([c["index"] for c in done["culprits"]], [4])
        self.assertGreater(done["undecided"], 0)

    def test_flaky_command(self):
        catalog = self.path("c.json", self.catalog(enum_type=4))
        # The bad catalog slips through on every third run; a good one never fails.
        script = self.path("t.py", "import os, subprocess, sys\n"
                                   "n = os.path.getsize('count') if os.path.exists('count') else 0\n"
                                   "open('count', 'a').write('x')\n"
                                   "bad = subprocess.run(sys.argv[1:]).returncode\n"
                                   "sys.exit(0 if bad and n % 3 == 2 else bad)")
        done = json.loads(self.cli("run", catalog, "--json", "--repeat", "3", "--repeat-rule", "any", "--",
                                   sys.executable, script, sys.executable, FAKE, "enum-type", "{file}").stdout)
        self.assertEqual([c["index"] for c in done["culprits"]], [4])
        self.assertTrue(done["culprits"][0]["minimal"])
        self.assertGreater(done["unstable"], 0)

    @unittest.skipUnless(os.name == "posix", "process groups")
    def test_timeout_leaves_no_process(self):
        tools = self.catalog(enum_type=4)
        catalog, pids = self.path("c.json", tools), self.path("pids", "")
        done = json.loads(self.cli("run", catalog, "--json", "--timeout", "1", "--no-reduce", "--", sys.executable,
                                   FAKE, "hang,enum-type", "{file}", code=4, HANG_ON=tools[4]["name"],
                                   PID_FILE=pids).stdout)
        self.assertGreater(done["timeouts"], 0)
        self.assertEqual([c["index"] for c in done["unresolved"]], [4])
        with open(pids, encoding="utf-8") as handle:
            started = [int(line) for line in handle.read().split()]
        self.assertGreaterEqual(len(started), 2)
        time.sleep(0.2)
        self.assertEqual([p for p in started if alive(p)], [])

    @unittest.skipUnless(os.name == "posix", "process groups")
    def test_background_child_is_cleaned_up_after_a_normal_exit(self):
        catalog = self.path("c.json", self.catalog(count=2))
        script = self.path("t.py", "import subprocess, sys\n"
                                   "p = subprocess.Popen(['sleep', '60'])\n"
                                   "open('pids', 'a').write(f'{p.pid}\\n')\n"
                                   "sys.exit(len(open(sys.argv[1]).read()) > 9)")
        start = time.monotonic()
        self.cli("run", catalog, "--no-reduce", "--", sys.executable, script, "{file}")
        self.assertLess(time.monotonic() - start, 20)
        with open(self.path("pids"), encoding="utf-8") as handle:
            self.assertEqual([p for p in map(int, handle.read().split()) if alive(p)], [])

    @unittest.skipUnless(os.name == "posix", "signals")
    def test_interrupt_prints_the_best_result(self):
        catalog = self.path("c.json", self.catalog(enum_type=4))
        script = self.path("t.py", "import subprocess, sys, time; time.sleep(.1)\n"
                                   "sys.exit(subprocess.run(sys.argv[1:]).returncode)")
        process = subprocess.Popen([sys.executable, "-m", "toolbisect", "run", catalog, "--no-cache", "--", sys.executable,
                                    script, sys.executable, FAKE, "enum-type", "{file}"], cwd=self.dir, text=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env={**os.environ, "PYTHONPATH": os.path.join(ROOT, "src")})
        for line in process.stderr:
            if "stage 2" in line:
                break
        process.send_signal(signal.SIGTERM)
        out, _ = process.communicate(timeout=20)
        self.assertEqual(process.returncode, 130)
        self.assertIn("INCOMPLETE: interrupted", out)
        self.assertIn("Culprit 1", out)

    def test_anonymize_names(self):
        tools = self.catalog(enum_type=4)
        tools[7]["name"] = "acme_internal"
        catalog = self.path("c.json", tools)
        self.cli("run", catalog, "--out", "o", "--anonymize-names", "--", sys.executable, FAKE,
                 "enum-type,tool=acme_internal", "{file}")
        with open(os.path.join(self.dir, "o", "report.md"), encoding="utf-8") as handle:
            report = handle.read()
        self.assertIn('"name": "tool_1"', report)
        self.assertNotIn(tools[4]["name"], report)
        self.assertIn("acme_internal", report)  # this failure needs the name, and the report says so
        self.assertRegex(report, r"except in finding \d, where the failure needs them")

    def test_usage_errors(self):
        good = self.path("c.json", self.catalog(count=2))
        self.cli("run", good, "--", "true", code=2)
        self.cli("run", good, code=2)
        self.cli("run", self.path("bad.json", "{"), "--", "true", "{file}", code=2)
        self.cli("run", good, "--", "no-such-command-here", "{file}", code=2)
        self.cli("run", good, "--expect", "(", "--", "true", "{file}", code=2)


SERVER = """import json, sys, time
mode = sys.argv[1]
tools = [{"name": f"t{i}", "inputSchema": {"type": "object"}} for i in range(7)]
ready = False
for line in sys.stdin:
    m = json.loads(line)
    method, params = m.get("method"), m.get("params", {})
    def reply(**body): print(json.dumps({"jsonrpc": "2.0", "id": m["id"], **body}), flush=True)
    if method == "notifications/initialized":
        ready = True
    elif method == "server/discover" and mode == "crash":
        sys.exit("unknown method")
    elif method == "server/discover" and mode == "silent":
        pass
    elif method == "initialize":
        print("starting up", flush=True)
        print(json.dumps({"jsonrpc": "2.0", "id": 900, "method": "ping"}), flush=True)
        reply(result={"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}},
                      "serverInfo": {"name": "old", "version": "1"}})
    elif method is None:
        assert m == {"jsonrpc": "2.0", "id": 900, "result": {}}, m
    elif method == "tools/list" and ready:
        cursor = params.get("cursor")
        if mode == "loop":
            reply(result={"tools": tools[:1], "nextCursor": "same"})
        elif cursor is None:
            reply(result={"tools": tools[:3], "nextCursor": ""})
        elif cursor == "":
            reply(result={"tools": tools[3:6], "nextCursor": "x"})
        else:
            reply(result={"tools": tools[6:], "nextCursor": None})
    else:
        reply(error={"code": -32601, "message": "Method not found"})
"""


class Fetch(Case):
    def fetch(self, *command, code=0):
        return self.cli("fetch", "--timeout", "3", "--", sys.executable, *command, code=code)

    def test_modern_server_with_pages(self):
        done = self.fetch(os.path.join(EXAMPLES, "serve_catalog.py"), DEMO, "--page", "30")
        with open(DEMO, encoding="utf-8") as handle:
            self.assertEqual(json.loads(done.stdout), json.load(handle))
        self.assertIn("200 tool(s), MCP 2026-07-28", done.stderr)

    def test_legacy_servers(self):
        script = self.path("server.py", SERVER)
        for mode in ("error", "crash", "silent"):  # three ways an old server meets the probe
            with self.subTest(mode=mode):
                done = self.fetch(script, mode)
                self.assertEqual([t["name"] for t in json.loads(done.stdout)["tools"]], [f"t{i}" for i in range(7)])
                self.assertIn("MCP 2025-11-25", done.stderr)

    def test_failures(self):
        self.assertIn("cursor 'same' twice", self.fetch(self.path("server.py", SERVER), "loop", code=2).stderr)
        dead = self.fetch("-c", "import sys; sys.exit('no config')", code=2)
        self.assertIn("no config", dead.stderr)


class Examples(Case):
    def test_http_endpoint(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.headers.get("Authorization"), body))
                bad = any("enum" in p and "type" not in p for t in body.get("tools", ())
                          for p in t["function"]["parameters"].get("properties", {}).values())
                self.send_response(400 if bad else 200)
                self.end_headers()
                self.wfile.write(b'{"error": "invalid parameter"}' if bad else b"{}")

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        tools = self.catalog(count=6)
        tools[2]["inputSchema"]["properties"]["m"] = {"enum": ["a", "b"]}
        command = ("--", sys.executable, os.path.join(EXAMPLES, "http_endpoint.py"), "--api", "openai-chat", "--model",
                   "m", "{file}")
        env = {"ENDPOINT_URL": f"http://127.0.0.1:{server.server_port}/v1/chat/completions", "ENDPOINT_KEY": "k",
               "no_proxy": "127.0.0.1", "NO_PROXY": "127.0.0.1"}
        done = json.loads(self.cli("run", self.path("c.json", tools), "--json", *command, **env).stdout)
        self.assertEqual([c["index"] for c in done["culprits"]], [2])
        self.assertEqual(seen[0][0], "Bearer k")
        self.assertEqual(seen[0][1]["tools"][0]["type"], "function")

    def test_silent_drop(self):
        tools = self.catalog(count=10, root_type=6)
        client = self.path("client.py", "import json, sys\n"
                                        "tools = json.load(open(sys.argv[1]))\n"
                                        "ok = all(t['inputSchema'].get('type') == 'object' for t in tools)\n"
                                        "print(len(tools) if ok else 0, 'tools loaded')")
        done = json.loads(self.cli("run", self.path("c.json", tools), "--json", "--", sys.executable,
                                   os.path.join(EXAMPLES, "silent_drop.py"), "{file}", "--count", r"(\d+) tools loaded",
                                   "--", sys.executable, client, "{file}").stdout)
        self.assertEqual([c["index"] for c in done["culprits"]], [6])
        self.assertTrue(done["culprits"][0]["missing"])

    def test_json_schema_check(self):
        try:
            import jsonschema  # noqa: F401
        except ImportError:
            self.skipTest("jsonschema is not installed")
        tools = self.catalog(count=8, bool_required=5)
        done = json.loads(self.cli("run", self.path("c.json", tools), "--json", "--", sys.executable,
                                   os.path.join(EXAMPLES, "check_json_schema.py"), "{file}").stdout)
        self.assertEqual([c["index"] for c in done["culprits"]], [5])


if __name__ == "__main__":
    unittest.main()
