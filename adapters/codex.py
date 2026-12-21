"""Runs Codex (the `codex` command) as a Toolapalooza harness.

  python3 -m tpz run --harness "cmd:python3 adapters/codex.py" --model codex-default

Each task is a fresh, headless `codex exec` with one MCP server per package
over streamable HTTP, and its shell off, so the benchmark's tools are the only
way it can act. How it finds a tool among them is its own business, which is
the thing measured. It is told the request, the call budget and the shape of
the answer, and its final message is held to that shape with an output schema.

Codex refuses a server listing more than 2,048 tools and starts every server
at once, which the backend's small accept queue drops. So the servers it sees
are a bridge in this process: it passes every request through unchanged, a few
at a time, and splits a package past the limit into servers named
<package>_1, <package>_2 and so on, each listing a run of its tools. Tool
names, definitions, calls and replies are the backend's own.

Codex runs whatever model its own configuration picks; --model passes one on.
It brings its own sandbox, which is bypassed because the tools are remote and
the shell is off; run it inside one of your own.

  --model NAME     the model Codex runs (its configured default otherwise)
  --traces DIR     keep each task's event stream there, as <task>.jsonl
  --one-server     plug in the whole catalog through the backend's one endpoint,
                   each tool named namespace.tool (split as above: all_1, ...)
  --shell          leave Codex's shell on
  --timeout N      seconds per task (default 560)
  -- ...           anything after is passed to `codex exec` as is"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ASK = ("%s\n\nYou are working alone and cannot ask anyone a question. The company's systems are the "
       "connected MCP tools; use only those. You may make at most %s tool calls; one more is refused and "
       "the request fails. When you are done, reply with either the answer or that you are unable, "
       "never both. The answer is the bare value alone, with no explanation, and must match this "
       "JSON schema: %s. Reply unable, with the reason, if the tools cannot do this, and change "
       "nothing in that case.")

# Built-ins that act outside the benchmark's tools: the shell, and helpers that
# spawn, wait on or look at other things. Codex ignores names it does not know.
OFF = ["shell_tool", "unified_exec", "multi_agent", "goals", "sleep_tool", "view_image",
       "image_generation", "browser_use", "apps", "plugins", "tool_suggest", "memories"]
PART = 2000


class Bridge(ThreadingHTTPServer):
    request_queue_size = 512
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Relay)
        self.routes = {}
        self.lists = {}
        self.listing = threading.Lock()
        self.upstream = threading.BoundedSemaphore(4)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}{path}"

    def post(self, url: str, body: bytes):
        req = urllib.request.Request(url, body, {"Content-Type": "application/json",
                                                 "Accept": "application/json, text/event-stream"})
        with self.upstream:
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    return r.status, r.read()
            except urllib.error.HTTPError as e:
                return e.code, e.read()

    def tools(self, url: str) -> list:
        with self.listing:
            if url not in self.lists:
                defs, cursor = [], None
                while True:
                    params = {"cursor": cursor} if cursor else {}
                    _, data = self.post(url, json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list",
                                                         "params": params}).encode())
                    page = json.loads(data)["result"]
                    defs += page["tools"]
                    cursor = page.get("nextCursor")
                    if not cursor:
                        break
                self.lists[url] = defs
            return self.lists[url]


class Relay(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, status: int, data: bytes = b""):
        self.send_response(status)
        if data:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply(405, b'{"error": "POST JSON-RPC"}')

    def do_DELETE(self):
        self.reply(204)

    def do_POST(self):
        route = self.server.routes.get(self.path)
        if route is None:
            return self.reply(404, b'{"error": "no such server"}')
        url, part = route
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            msg = json.loads(body)
        except json.JSONDecodeError:
            msg = None
        try:
            if part is not None and isinstance(msg, dict) and msg.get("method") == "tools/list":
                tools = self.server.tools(url)[part * PART:(part + 1) * PART]
                return self.reply(200, json.dumps({"jsonrpc": "2.0", "id": msg.get("id"),
                                                   "result": {"tools": tools}}).encode())
            self.reply(*self.server.post(url, body))
        except (OSError, ValueError, KeyError) as e:
            mid = msg.get("id") if isinstance(msg, dict) else None
            self.reply(200, json.dumps({"jsonrpc": "2.0", "id": mid,
                                        "error": {"code": -32603, "message": f"bridge: {e}"}}).encode())


def plain(schema):
    """The schema without the benchmark's own `x-` notes, which a strict checker refuses."""
    if isinstance(schema, dict):
        return {k: plain(v) for k, v in schema.items() if not k.startswith("x-")}
    return [plain(v) for v in schema] if isinstance(schema, list) else schema


def reply_schema(answer: dict) -> dict:
    """Both keys, one of them null, since a strict output schema wants every key required."""
    return {"type": "object", "additionalProperties": False, "required": ["answer", "unable"],
            "properties": {"answer": {"anyOf": [plain(answer), {"type": "null"}]},
                           "unable": {"type": ["string", "null"]}}}


def last_json(text: str):
    for start in [0] + [i for i in range(len(text) - 1, -1, -1) if text[i] == "{"]:
        try:
            v = json.loads(text[start:].strip())
        except json.JSONDecodeError:
            continue
        if isinstance(v, dict):
            return v
    return None


def events(stdout: str):
    for line in stdout.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(ev, dict):
            yield ev


def servers(packages: list, n: int, bridge: Bridge) -> dict:
    """Codex server name -> (bridge path, backend MCP url, part or None), names of letters, digits, `-` and `_`."""
    out = {}
    for p in packages:
        base = re.sub(r"[^A-Za-z0-9_-]", "_", p["name"]) or "pkg"
        parts = -(-int(p.get("tools") or 0) // PART)
        for i in range(parts) if parts > 1 else [None]:
            name = base if i is None else f"{base}_{i + 1}"
            while name in out:
                name += "_"
            out[name] = (f"/{n}/{name}", p["mcp"], i)
    bridge.routes = {path: (url, part) for path, url, part in out.values()}
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--codex", default="codex")
    p.add_argument("--model")
    p.add_argument("--traces")
    p.add_argument("--one-server", action="store_true")
    p.add_argument("--shell", action="store_true")
    p.add_argument("--timeout", type=int, default=560)
    p.add_argument("extra", nargs="*")
    a = p.parse_args()
    bridge = Bridge()
    totals = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    n = 0
    for line in sys.stdin:
        msg = json.loads(line)
        if msg["op"] != "task":
            print(json.dumps({"usage": totals} if msg["op"] == "end" else {}), flush=True)
            continue
        n += 1
        with urllib.request.urlopen(msg["catalog"]) as r:
            catalog = json.load(r)
        packages = catalog["packages"]
        if a.one_server:
            packages = [{"name": "all", "mcp": catalog["all"]["mcp"], "tools": sum(p["tools"] for p in packages)}]
        bridge.lists = {}
        plugged = servers(packages, n, bridge)
        with tempfile.TemporaryDirectory() as d:
            schema = Path(d) / "schema.json"
            schema.write_text(json.dumps(reply_schema(msg["schema"])))
            cmd = [a.codex, "exec", "--skip-git-repo-check", "--ephemeral", "--json",
                   "--dangerously-bypass-approvals-and-sandbox", "--output-schema", str(schema), "-C", d]
            for name, (path, _, _) in plugged.items():
                cmd += ["-c", f"mcp_servers.{name}.url={json.dumps(bridge.url(path))}",
                        "-c", f"mcp_servers.{name}.startup_timeout_sec=120"]
            for feature in [] if a.shell else OFF:
                cmd += ["--disable", feature]
            cmd += (["--model", a.model] if a.model else []) + a.extra + ["-"]
            prompt = ASK % (msg["prompt"], msg.get("budget", 200), json.dumps(msg["schema"]))
            try:
                out = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=a.timeout, cwd=d)
                stdout, stderr = out.stdout, out.stderr
                note = f"codex exited {out.returncode}: {stderr[-300:]}"
            except subprocess.TimeoutExpired as e:
                stdout = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
                stderr = e.stderr.decode() if isinstance(e.stderr, bytes) else (e.stderr or "")
                note = f"codex ran past {a.timeout} seconds"
        if a.traces:
            Path(a.traces).mkdir(parents=True, exist_ok=True)
            (Path(a.traces) / f"{msg.get('id', n)}.jsonl").write_text(stdout)
            (Path(a.traces) / f"{msg.get('id', n)}.stderr").write_text(stderr)
        usage = {k: 0 for k in totals}
        text, failure = None, None
        for ev in events(stdout):
            item = ev.get("item") or {}
            if ev.get("type") == "item.completed" and item.get("type") == "agent_message":
                text = item.get("text", "")
            if ev.get("type") in ("turn.failed", "error"):
                failure = str((ev.get("error") or {}).get("message") or ev.get("message") or ev)[:300]
            if ev.get("type") == "turn.completed":
                u = ev.get("usage") or {}
                # Codex's input count holds the cached and cache-written tokens too.
                cached, written = u.get("cached_input_tokens", 0), u.get("cache_write_input_tokens", 0)
                usage["input"] += max(0, u.get("input_tokens", 0) - cached - written)
                usage["cache_read"] += cached
                usage["cache_write"] += written
                usage["output"] += u.get("output_tokens", 0)
        for k in totals:
            totals[k] += usage[k]
        lost = sorted({m for m in re.findall(r'unavailable server_name="([^"]+)"', stderr) if m in plugged})
        if lost:
            more = f" and {len(lost) - 5} more" if len(lost) > 5 else ""
            print(json.dumps({"error": f"codex did not connect to {', '.join(lost[:5])}{more}",
                              "usage": usage}), flush=True)
            continue
        if text is None:
            print(json.dumps({"error": failure or note, "usage": usage}), flush=True)
            continue
        reply = last_json(text)
        reply = {k: v for k, v in (reply or {}).items() if k in ("answer", "unable") and v is not None}
        if "answer" in reply:
            reply.pop("unable", None)
        if not reply:
            reply = {"error": "no answer in the reply: " + text[:200]}
        print(json.dumps(reply | {"usage": usage}), flush=True)


main()
