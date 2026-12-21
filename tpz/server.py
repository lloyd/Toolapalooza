import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__
from .engine import Package, ToolError, result_text
from .rng import Rng
from .world import World

CALL_CAP = 200
# A task may spend this many times its minimum calls, and never fewer than the
# floor, which leaves room to look before declining a task that needs none.
BUDGET_FACTOR, BUDGET_FLOOR = 3.0, 10


def budget_for(min_calls: int, factor: float) -> int:
    if not factor:
        return CALL_CAP
    return min(CALL_CAP, max(BUDGET_FLOOR, int(factor * min_calls)))
TOOLS_PAGE = 500
PROTOCOL = "2025-06-18"


class Session:
    """One task's view of the backend: its own copy of the world and a log
    of every call made with its token."""

    def __init__(self, world: World, packages: dict[str, Package]):
        self.world, self.packages = world, packages
        self.calls = []
        self.budget = CALL_CAP
        self.lock = threading.Lock()


class Backend:
    def __init__(self, world: World, packages: dict[str, Package], open_tokens: bool = False):
        self.base, self.packages, self.open_tokens = world, packages, open_tokens
        self.sessions: dict[str, Session] = {}
        self.lock = threading.Lock()

    def open(self, token: str, packages: dict[str, Package] | None = None) -> Session:
        """A session for one task, on a fresh world and, after a drift event,
        that task's catalog."""
        with self.lock:
            s = self.sessions[token] = Session(self.base.copy(), packages or self.packages)
            return s

    def close(self, token: str) -> Session:
        with self.lock:
            return self.sessions.pop(token)

    def session(self, token: str) -> Session | None:
        with self.lock:
            s = self.sessions.get(token)
            if s is None and self.open_tokens:
                s = self.sessions[token] = Session(self.base.copy(), self.packages)
            return s

    def call(self, s: Session, pkg: Package, tool: str, args, via: str) -> tuple[bool, object]:
        with s.lock:
            t0 = time.perf_counter()
            if len(s.calls) >= s.budget:
                ok, out = False, pkg.error(ToolError("budget", f"this task has used all {s.budget} of its calls"))
            else:
                try:
                    ok, out = True, pkg.call(s.world, tool, args)
                except ToolError as e:
                    ok, out = False, pkg.error(e)
            s.calls.append({"package": pkg.name, "tool": tool, "args": args, "ok": ok, "via": via,
                            "bytes": len(result_text(out).encode()), "ms": round((time.perf_counter() - t0) * 1000, 3)})
            return ok, out

    def catalog(self, base_url: str, token: str, s: Session) -> dict:
        root = f"{base_url}/t/{token}"
        return {"packages": [{"name": p.name, "title": p.title, "description": p.description, "tools": len(p.tools),
                              "mcp": f"{root}/mcp/{p.name}", "openapi": f"{root}/openapi/{p.name}.json",
                              "http": f"{root}/http/{p.name}"} for p in s.packages.values()],
                "all": {"mcp": f"{root}/mcp/{ALL}", "tools": sum(len(p.tools) for p in s.packages.values())},
                "budget": s.budget, "calls": len(s.calls)}

    def openapi(self, base_url: str, token: str, pkg: Package) -> dict:
        paths = {}
        for t in pkg.tools.values():
            paths[f"/{t.name}"] = {"post": {
                "operationId": t.name, "summary": t.description,
                "requestBody": {"required": True, "content": {"application/json": {"schema": t.input_schema}}},
                "responses": {"200": {"description": "The result."}, "400": {"description": "The call failed."}}}}
        return {"openapi": "3.1.0", "info": {"title": pkg.title, "description": pkg.description, "version": "1"},
                "servers": [{"url": f"{base_url}/t/{token}/http/{pkg.name}"}], "paths": paths}

    def mcp(self, s: Session, pkg: Package, msg) -> dict | None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
            return _rpc_error(None, -32600, "not a JSON-RPC 2.0 request")
        method, mid, params = msg["method"], msg.get("id"), msg.get("params") or {}
        if mid is None:
            return None
        if pkg is None:
            pkg = Everything(s.packages)
        if method == "initialize":
            return _rpc(mid, {"protocolVersion": params.get("protocolVersion", PROTOCOL),
                              "capabilities": {"tools": {"listChanged": False}},
                              "serverInfo": {"name": f"tpz-{pkg.name}", "version": __version__},
                              "instructions": pkg.description})
        if method == "ping":
            return _rpc(mid, {})
        if method == "tools/list":
            # Paged as MCP allows, so a 4,000-tool package is not one 5 MB reply.
            defs = _definitions(pkg)
            try:
                start = int(params.get("cursor") or 0)
            except ValueError:
                return _rpc_error(mid, -32602, "cursor is not one this server gave out")
            page = {"tools": defs[start:start + TOOLS_PAGE]}
            if start + TOOLS_PAGE < len(defs):
                page["nextCursor"] = str(start + TOOLS_PAGE)
            return _rpc(mid, page)
        if method == "tools/call":
            name = params.get("name", "")
            if isinstance(pkg, Everything):
                space, _, name = name.partition(".")
                if space not in s.packages:
                    return _rpc(mid, {"content": [{"type": "text", "text": f"no namespace {space!r}"}],
                                      "isError": True})
                pkg = s.packages[space]
            ok, out = self.call(s, pkg, name, params.get("arguments") or {}, "mcp")
            return _rpc(mid, {"content": [{"type": "text", "text": result_text(out)}], "isError": not ok})
        return _rpc_error(mid, -32601, f"no method {method}")


_DEFS = {}
ALL = "_all"


class Everything:
    """Every package behind one MCP endpoint, each tool named `namespace.tool`,
    for a harness that wants one server and not thousands."""
    name, description = "all", "Every namespace's tools, each named namespace.tool."

    def __init__(self, packages: dict):
        self.packages = packages


def _place(p: Package) -> int:
    """Where a namespace falls in the one endpoint's listing: drawn from the seed, so
    no namespace leads by its name and a harness that reads only so far gains nothing."""
    return Rng("listing", p.seed, p.name).next()


def _definitions(pkg) -> list:
    """Tool definitions, built once per package object: a drifted package is
    a new object, so it gets its own."""
    if isinstance(pkg, Everything):
        key = ("all", id(pkg.packages))
        if key not in _DEFS or _DEFS[key][0] is not pkg.packages:
            _DEFS[key] = (pkg.packages, [d | {"name": f"{p.name}.{d['name']}"}
                                         for p in sorted(pkg.packages.values(), key=_place) for d in _definitions(p)])
        return _DEFS[key][1]
    key = id(pkg)
    if key not in _DEFS or _DEFS[key][0] is not pkg:
        _DEFS[key] = (pkg, [t.definition() for t in pkg.tools.values()])
    return _DEFS[key][1]


def _rpc(mid, result):
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _rpc_error(mid, code, message):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


ROUTE = re.compile(r"^/t/([A-Za-z0-9_.-]+)/(catalog|mcp|openapi|http)(?:/([A-Za-z0-9_-]+)(?:\.json)?)?(?:/([^/]+))?$")


def make_handler(backend: Backend, base_url: str):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, status: int, body=None, kind="application/json"):
            data = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
            self.send_response(status)
            if data:
                self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _route(self):
            m = ROUTE.match(self.path.split("?")[0])
            if not m:
                return None
            token, area, pkg_name, tool = m.groups()
            s = backend.session(token)
            if s is None:
                self._send(404, {"error": f"unknown task token {token!r}"})
                return False
            pkg = s.packages.get(pkg_name) if pkg_name else None
            if area == "mcp" and pkg_name == ALL:
                return token, area, s, None, tool
            if area != "catalog" and pkg is None:
                self._send(404, {"error": f"no package {pkg_name!r}"})
                return False
            return token, area, s, pkg, tool

        def do_GET(self):
            if self.path in ("/", ""):
                return self._send(200, {"toolapalooza": __version__,
                                        "catalog": f"{base_url}/t/<token>/catalog"})
            r = self._route()
            if r is False:
                return
            if r is None:
                return self._send(404, {"error": "not found"})
            token, area, s, pkg, _ = r
            if area == "catalog":
                return self._send(200, backend.catalog(base_url, token, s))
            if area == "openapi":
                return self._send(200, backend.openapi(base_url, token, pkg))
            if area == "mcp":
                return self._send(405, {"error": "this server does not stream; POST JSON-RPC instead"})
            self._send(405, {"error": "POST a JSON object of arguments"})

        def do_DELETE(self):
            self._send(204)

        def do_POST(self):
            r = self._route()
            if r is False:
                return
            if r is None or r[1] not in ("mcp", "http"):
                return self._send(404, {"error": "not found"})
            _, area, s, pkg, tool = r
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"null")
            except json.JSONDecodeError:
                return self._send(400, _rpc_error(None, -32700, "body is not JSON"))
            if area == "http":
                if not tool:
                    return self._send(404, {"error": "POST to /http/<package>/<tool>"})
                ok, out = backend.call(s, pkg, tool, body if body is not None else {}, "http")
                if isinstance(out, str):
                    return self._send(200 if ok else 400, out.encode(), "text/plain; charset=utf-8")
                return self._send(200 if ok else 400, out)
            if isinstance(body, list):
                replies = [x for x in (backend.mcp(s, pkg, m) for m in body) if x is not None]
                return self._send(200, replies) if replies else self._send(202)
            reply = backend.mcp(s, pkg, body)
            return self._send(200, reply) if reply is not None else self._send(202)

    return Handler


class _Listener(ThreadingHTTPServer):
    request_queue_size = 256  # harnesses open one MCP connection per package at once, 60 at tier L


class Server:
    """The backend on a local port, in a background thread."""

    def __init__(self, backend: Backend, host: str = "127.0.0.1", port: int = 0):
        self.httpd = _Listener((host, port), None)
        self.httpd.daemon_threads = True
        self.url = f"http://{host}:{self.httpd.server_address[1]}"
        self.httpd.RequestHandlerClass = make_handler(backend, self.url)
        self.backend = backend
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()

    def catalog_url(self, token: str) -> str:
        return f"{self.url}/t/{token}/catalog"
