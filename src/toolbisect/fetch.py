"""Save the tools/list of a stdio MCP server.

Follows the MCP revision 2026-07-28 (no handshake; `server/discover` as a probe) and falls back
to the `initialize` handshake of 2025-11-25 and earlier, as the stdio page of the spec describes.
"""

from __future__ import annotations

import io
import json
import os
import queue
import signal
import subprocess
import tempfile
import threading
import time

from . import __version__
from .oracle import kill_group

MODERN = "2026-07-28"
LEGACY = "2025-11-25"
UNSUPPORTED_VERSION = -32022
MODERN_ERRORS = {-32020, -32021, UNSUPPORTED_VERSION}
CLIENT = {"name": "toolbisect", "version": __version__}
MAX_PAGES = 1000
MAX_LINE = 32 * 1024 * 1024    # bytes in one message
MAX_TOTAL = 128 * 1024 * 1024  # bytes in all messages
MAX_WAITING = 64               # messages read ahead
MAX_ID = 1000                  # characters in the id of a request from the server


class FetchError(Exception):
    pass


class RpcError(FetchError):
    def __init__(self, error):
        error = error if isinstance(error, dict) else {}
        super().__init__(f"server error {error.get('code')}: {error.get('message')}")
        self.code, self.data = error.get("code"), error.get("data")


class Server:
    def __init__(self, argv: list[str]):
        self.log = tempfile.TemporaryFile()
        try:
            # Unbuffered, so that no lock is held while a write waits for the server.
            self.process = subprocess.Popen(argv, bufsize=0, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log,
                                            start_new_session=os.name == "posix")
        except OSError as error:
            self.log.close()
            raise FetchError(f"cannot start the server: {error}") from error
        self.lines: queue.Queue = queue.Queue(MAX_WAITING)
        self.closing = threading.Event()
        self.last_id = 0
        self.writer: threading.Thread | None = None
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _put(self, item) -> None:
        while not self.closing.is_set():
            try:
                return self.lines.put(item, timeout=0.2)
            except queue.Full:
                continue

    def _read(self) -> None:
        total = 0
        try:
            with io.BufferedReader(self.process.stdout) as stream:
                while line := stream.readline(MAX_LINE + 1):
                    total += len(line)
                    if len(line) > MAX_LINE or total > MAX_TOTAL:
                        return self._put(FetchError(f"the server sent more than {MAX_LINE} bytes in one message, "
                                                    f"or {MAX_TOTAL} in all"))
                    self._put(line)
        except (OSError, ValueError):
            pass
        self._put(None)

    def send(self, message: dict, deadline: float) -> None:
        """Write one message. A server that stops reading must not block past the deadline."""
        data = memoryview(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
        failure: list[Exception] = []

        def write() -> None:
            rest = data
            try:
                while rest:
                    rest = rest[self.process.stdin.write(rest):]
            except (OSError, ValueError) as error:
                failure.append(error)

        self.writer = threading.Thread(target=write, daemon=True)
        self.writer.start()
        self.writer.join(max(0.0, deadline - time.monotonic()))
        if self.writer.is_alive():
            raise TimeoutError(f"the server stopped reading its input{self.tail()}")
        if failure:
            raise FetchError(f"the server closed its input{self.tail()}") from failure[0]

    def request(self, method: str, params: dict, timeout: float) -> dict:
        self.last_id += 1
        deadline = time.monotonic() + timeout
        self.send({"id": self.last_id, "method": method, "params": params}, deadline)
        while True:
            left = deadline - time.monotonic()
            try:
                if left <= 0:  # also when the server never stops sending other messages
                    raise queue.Empty
                line = self.lines.get(timeout=left)
            except queue.Empty:
                raise TimeoutError(f"no answer to {method} within {timeout:g} s{self.tail()}") from None
            if line is None:
                raise FetchError(f"the server exited before it answered {method}{self.tail()}")
            if isinstance(line, FetchError):
                raise line
            try:
                message = json.loads(line)
            except (ValueError, RecursionError):
                continue  # not a protocol message; some servers log to stdout
            if not isinstance(message, dict):
                continue
            if "method" in message:
                # A legacy server may ask something; only ping needs a real answer.
                if isinstance(message.get("id"), (str, int)) and len(str(message["id"])) <= MAX_ID:
                    answer = ({"result": {}} if message["method"] == "ping"
                              else {"error": {"code": -32601, "message": "Method not found"}})
                    self.send({"id": message["id"], **answer}, deadline)
                continue
            if message.get("id") != self.last_id:
                continue
            if "error" in message:
                raise RpcError(message["error"])
            if not isinstance(message.get("result"), dict):
                raise FetchError(f"the answer to {method} has no result object")
            return message["result"]

    def tail(self) -> str:
        try:
            size = self.log.seek(0, os.SEEK_END)
            self.log.seek(max(0, size - 2000))
            text = self.log.read().decode("utf-8", "replace").strip()
        except (OSError, ValueError):
            return ""
        return f"\nserver stderr:\n{text}" if text else ""

    def close(self) -> None:
        """Close stdin, wait, then terminate, then kill."""
        self.closing.set()
        if self.writer is not None and self.writer.is_alive():
            kill_group(self.process)  # it does not read, so closing stdin tells it nothing
            self.writer.join(2)
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(2)
        except subprocess.TimeoutExpired:
            try:
                if os.name == "posix":
                    os.killpg(self.process.pid, signal.SIGTERM)
                else:
                    self.process.terminate()
                self.process.wait(2)
            except (subprocess.TimeoutExpired, ProcessLookupError):
                pass
        kill_group(self.process)
        self.process.wait()
        self.reader.join(2)
        self.log.close()


def _meta(version: str) -> dict:
    return {"_meta": {"io.modelcontextprotocol/protocolVersion": version,
                      "io.modelcontextprotocol/clientInfo": CLIENT,
                      "io.modelcontextprotocol/clientCapabilities": {}}}


def _initialize(server: Server, timeout: float) -> str:
    result = server.request("initialize", {"protocolVersion": LEGACY, "capabilities": {}, "clientInfo": CLIENT},
                            timeout)
    server.send({"method": "notifications/initialized"}, time.monotonic() + timeout)
    return str(result.get("protocolVersion"))


def fetch(argv: list[str], timeout: float = 30.0, probe_timeout: float = 5.0) -> tuple[list, str]:
    """Return (all tools, protocol version) of a stdio server."""
    server = Server(argv)
    try:
        base: dict = {}
        try:
            found = server.request("server/discover", _meta(MODERN), min(probe_timeout, timeout))
            versions = found.get("supportedVersions")
        except RpcError as error:
            if error.code in MODERN_ERRORS:
                data = error.data if isinstance(error.data, dict) else {}
                versions = data.get("supported")
                if not isinstance(versions, list):
                    raise
            else:
                versions = None
        except (TimeoutError, FetchError):
            # Silent, or gone: a legacy server. Start afresh, since a late answer could confuse it.
            server.close()
            server = Server(argv)
            versions = None
        if isinstance(versions, list) and MODERN in versions:
            version, base = MODERN, _meta(MODERN)
        elif isinstance(versions, list) and versions and all(str(v) > LEGACY for v in versions):
            raise FetchError(f"the server only supports MCP versions {versions}, which this client does not know")
        else:
            version = _initialize(server, timeout)
        tools, seen, params = [], set(), dict(base)
        for _ in range(MAX_PAGES):
            page = server.request("tools/list", params, timeout)
            if not isinstance(page.get("tools"), list):
                raise FetchError("the tools/list result has no `tools` array")
            tools.extend(page["tools"])
            cursor = page.get("nextCursor")
            if cursor is None:  # an empty string is a valid cursor
                return tools, version
            if not isinstance(cursor, str):
                raise FetchError(f"the server returned a nextCursor that is not a string: {json.dumps(cursor)[:200]}")
            if cursor in seen:
                raise FetchError(f"the server returned the cursor {cursor[:200]!r} twice; stopping after {len(tools)} tools")
            seen.add(cursor)
            params = {**base, "cursor": cursor}
        raise FetchError(f"more than {MAX_PAGES} pages")
    except TimeoutError as error:
        raise FetchError(str(error)) from error
    finally:
        server.close()
