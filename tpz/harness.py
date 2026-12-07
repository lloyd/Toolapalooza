import json
import math
import re
import shlex
import subprocess
import threading
import urllib.error
import urllib.request
from collections import Counter

from .providers import empty_usage
from .providers import load_class

TASK_SECONDS = 600
MAX_TURNS = 60


def http_json(url: str, body=None, method: str | None = None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data, {"Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        raw = e.read()
    try:
        return json.loads(raw) if raw else None
    except json.JSONDecodeError:
        return raw.decode()


class Mcp:
    """The smallest MCP client that works against any streamable HTTP server
    that answers in JSON."""

    def __init__(self, url: str):
        self.url, self.next_id = url, 0
        self.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "tpz-agent", "version": "1"}})
        http_json(self.url, {"jsonrpc": "2.0", "method": "notifications/initialized"})

    def request(self, method: str, params: dict):
        self.next_id += 1
        r = http_json(self.url, {"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        if not isinstance(r, dict) or "error" in r:
            raise RuntimeError(f"MCP {method} failed: {r}")
        return r["result"]

    def tools(self) -> list[dict]:
        out, params = [], {}
        while True:
            page = self.request("tools/list", params)
            out += page["tools"]
            if not page.get("nextCursor"):
                return out
            params = {"cursor": page["nextCursor"]}

    def call(self, name: str, args: dict) -> tuple[str, bool]:
        r = self.request("tools/call", {"name": name, "arguments": args})
        return "".join(c.get("text", "") for c in r["content"]), bool(r.get("isError"))


class Harness:
    """What Toolapalooza measures. A harness gets a catalog URL and prompts,
    and answers each with {"answer": value} or {"unable": reason}. It reaches
    the world only through the catalog's endpoints, which count every call.

    A plug-in subclasses this and is named as module:Class or path/file.py:Class.
    Set sees_reference only for a baseline that is allowed the task's
    reference: the runner then passes the full task as `task["reference"]`."""

    name = "abstract"
    model = "none"
    sees_reference = False

    def start(self, track: str, catalog_url: str):
        pass

    def task(self, task: dict, catalog_url: str) -> dict:
        """Returns the reply, plus "usage" (input, output, cache_read and
        cache_write tokens) when the harness spent any."""
        raise NotImplementedError

    def end(self) -> dict:
        return {}


class ReferenceHarness(Harness):
    """Replays each task's reference calls over HTTP and returns the
    reference answer. It checks the plumbing end to end without a model,
    and scores perfectly by construction."""

    name = "reference"
    sees_reference = True

    def task(self, task, catalog_url):
        cat = http_json(catalog_url)
        base = {p["name"]: p["http"] for p in cat["packages"]}
        for c in task["reference"]["calls"]:
            http_json(f"{base[c['package']]}/{c['tool']}", c["args"])
        ref = task["reference"]
        return {"unable": "no tool can do this"} if ref["unable"] else {"answer": ref["answer"]}


class LearnerHarness(Harness):
    """A scripted stand-in for a harness that learns, to prove the learning
    metrics move; never a result. It is given each task's reference. The
    first time it meets a kind of task (the set of tools its reference uses,
    which a real learner would have to work out) it reads every package's tool list
    to find its tools; after that it calls the tools it remembers, and when
    one fails, as a retired tool does after drift, it reads the lists again.
    Its tokens are the bytes it reads over four. Memory lasts until end(),
    so on the stateless track it never learns anything."""

    name = "learner"
    sees_reference = True

    def __init__(self):
        self.memory = {}

    def task(self, task, catalog_url):
        cat = http_json(catalog_url)
        base = {p["name"]: p for p in cat["packages"]}
        ref = task["reference"]
        read = len(task["prompt"].encode())

        def discover():
            nonlocal read
            for p in base.values():
                read += len(json.dumps(Mcp(p["mcp"]).tools()).encode())

        def call(pkg, tool, args):
            nonlocal read
            out = http_json(f"{base[pkg]['http']}/{tool}", args)
            read += len(json.dumps(out).encode())
            return _failed(out)

        key = tuple(sorted({(c["package"], _logical(c["tool"])) for c in ref["calls"]}))
        known = self.memory.get(key)
        if known is None and ref["calls"]:
            discover()
        steps = []
        for i, c in enumerate(ref["calls"]):
            remembered = known[i] if known and i < len(known) else None
            if remembered and remembered != c["tool"] and _logical(remembered) == _logical(c["tool"]):
                if call(c["package"], remembered, c["args"]):
                    discover()
            call(c["package"], c["tool"], c["args"])
            steps.append(c["tool"])
        self.memory[key] = steps
        usage = {"input": read // 4, "output": 0, "cache_read": 0, "cache_write": 0}
        if ref["unable"]:
            return {"unable": "no tool can do this", "usage": usage}
        return {"answer": ref["answer"], "usage": usage}

    def end(self):
        self.memory = {}
        return {}


def _logical(tool: str) -> str:
    return re.sub(r"(_v2|-v2|V2)$", "", tool)


def _failed(out) -> bool:
    if isinstance(out, str):
        return out.startswith("ERROR")
    return isinstance(out, dict) and ("error" in out and (out.get("ok") is False or isinstance(out["error"], dict)))


SYSTEM = """You work for a mid-size company and act on a coworker's requests using the company's software, \
through the tools you have. Find out what you need with the tools rather than guessing names, ids or values. \
Make only the changes the request asks for. When you are done, call `answer` with the result. If the tools \
cannot do what was asked, call `unable` with the reason instead, and change nothing."""

SEARCH_HINT = """ You start with `search_tools`, which finds tools by what they do, and `call_tool`, which calls \
one by name. Say what you are looking for in plain words."""


def _model_schema(schema):
    """The answer schema without our scoring hints (x- keys), which some APIs reject."""
    if isinstance(schema, dict):
        return {k: _model_schema(v) for k, v in schema.items() if not k.startswith("x-")}
    if isinstance(schema, list):
        return [_model_schema(v) for v in schema]
    return schema


def _words(text: str) -> list[str]:
    parts = re.findall(r"[a-z0-9]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", text).lower())
    return [p[:-1] if p.endswith("s") and len(p) > 3 else p for p in parts]


class Searcher:
    """BM25 over tool names and descriptions: the lexical baseline."""

    def __init__(self, tools: list[dict]):
        self.tools = tools
        self.docs = [Counter(_words(t["name"] + " " + t["name"] + " " + t["description"])) for t in tools]
        n = len(self.docs)
        df = Counter(w for d in self.docs for w in d)
        self.idf = {w: math.log(1 + (n - c + 0.5) / (c + 0.5)) for w, c in df.items()}
        self.avg = sum(sum(d.values()) for d in self.docs) / max(n, 1)

    def search(self, query: str, k: int = 8) -> list[dict]:
        q = _words(query)
        scored = []
        for i, d in enumerate(self.docs):
            size = sum(d.values())
            s = sum(self.idf.get(w, 0) * d[w] * 2.2 / (d[w] + 1.2 * (0.25 + 0.75 * size / self.avg)) for w in q)
            if s > 0:
                scored.append((-s, i))
        return [self.tools[i] for _, i in sorted(scored)[:k]]


class AgentHarness(Harness):
    """A plain tool loop around a provider: the baselines. `tools` picks what
    the model starts with:

    all     every tool in the catalog (naive: shows where that stops fitting)
    oracle  only the tools the task's reference used (the cost floor)
    search  search_tools and call_tool, over every tool (lexical retrieval)
    """

    def __init__(self, provider, tools: str = "all"):
        if tools not in ("all", "oracle", "search"):
            raise SystemExit("--tools is all, oracle or search")
        self.provider, self.mode = provider, tools
        self.name, self.model = f"agent:{tools}", provider.model
        self.sees_reference = tools == "oracle"

    def task(self, task, catalog_url):
        servers, defs, route = {}, [], {}
        for p in http_json(catalog_url)["packages"]:
            servers[p["name"]] = Mcp(p["mcp"])
            for t in servers[p["name"]].tools():
                name = f"{p['name']}__{t['name']}"
                route[name] = (p["name"], t["name"])
                defs.append({"name": name, "description": f"[{p['title']}] {t['description']}",
                             "input_schema": t["inputSchema"]})
        if self.mode == "oracle":
            keep = {t.replace("/", "__") for t in task["reference"]["tools"]}
            defs = [d for d in defs if d["name"] in keep]
        if self.mode == "all":
            # Roughly four bytes a token: enough to know when the whole
            # catalog cannot fit, without paying a model to say so.
            size = len(json.dumps(defs)) // 4
            limit = getattr(self.provider, "context", 200_000)
            if size > limit:
                return {"error": f"the tool definitions (about {size} tokens) do not fit in {limit}"}
        final = [{"name": "answer", "description": "Give the final answer to the request.",
                  "input_schema": {"type": "object", "properties": {"answer": _model_schema(task["schema"])},
                                   "required": ["answer"]}},
                 {"name": "unable", "description": "Say that the tools cannot do what was asked, and why.",
                  "input_schema": {"type": "object", "properties": {"reason": {"type": "string"}},
                                   "required": ["reason"]}}]
        system = SYSTEM
        if task.get("budget"):
            system += (f" You may make at most {task['budget']} calls to the company's tools on this request; "
                       f"a call past that is refused and the request counts as failed.")
        if self.mode == "search":
            searcher = Searcher(defs)
            system += SEARCH_HINT
            tools = [{"name": "search_tools", "description": "Find tools by what they do. Returns their definitions.",
                      "input_schema": {"type": "object", "properties": {"query": {"type": "string"}},
                                       "required": ["query"]}},
                     {"name": "call_tool", "description": "Call a tool that search_tools found, by its name.",
                      "input_schema": {"type": "object", "properties": {"name": {"type": "string"},
                                                                        "arguments": {"type": "object"}},
                                       "required": ["name", "arguments"]}}] + final
        else:
            tools = defs + final
        convo = self.provider.conversation(system, task["prompt"], tools)
        usage = empty_usage()
        for _ in range(MAX_TURNS):
            turn = convo.next()
            for k in usage:
                usage[k] += turn.usage[k]
            if turn.stop == "refusal":
                return {"error": "refusal", "usage": usage}
            if not turn.calls:
                return {"error": "stopped without calling answer or unable", "usage": usage}
            results = []
            for c in turn.calls:
                if c.name == "answer":
                    return {"answer": c.input.get("answer"), "usage": usage}
                if c.name == "unable":
                    return {"unable": c.input.get("reason", ""), "usage": usage}
                name, args = c.name, c.input
                if self.mode == "search" and c.name == "search_tools":
                    found = searcher.search(str(c.input.get("query", "")))
                    results.append((c.id, json.dumps(found), False))
                    continue
                if self.mode == "search" and c.name == "call_tool":
                    name, args = str(c.input.get("name", "")), c.input.get("arguments") or {}
                if name not in route:
                    results.append((c.id, f"no tool named {name!r}", True))
                    continue
                pkg, tool = route[name]
                text, err = servers[pkg].call(tool, args)
                results.append((c.id, text, err))
            convo.reply(results)
        return {"error": f"no answer after {MAX_TURNS} turns", "usage": usage}


class CommandHarness(Harness):
    """Any program, in any language, that reads one JSON object per line on
    stdin and writes one per line on stdout:

      {"op": "start", "track": "stateless", "catalog": URL}       -> {}
      {"op": "task", "id": ..., "prompt": ..., "schema": ..., "budget": N, "catalog": URL}
                                -> {"answer": ...} or {"unable": "..."}, plus "usage" if it has one
      {"op": "end"}                                               -> {"usage": {...}} or {}

    Anything it writes to stderr passes through."""

    def __init__(self, command: str, model: str = "unknown"):
        self.command, self.name, self.model = command, f"cmd:{command}", model
        self.proc = None

    def _ask(self, msg: dict, timeout: float) -> dict:
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        out = {}

        def read():
            out["line"] = self.proc.stdout.readline()
        t = threading.Thread(target=read, daemon=True)
        t.start()
        t.join(timeout)
        if t.is_alive():
            self.proc.kill()
            raise TimeoutError(f"no reply within {timeout:.0f}s")
        line = out.get("line") or ""
        if not line:
            raise RuntimeError(f"adapter exited (code {self.proc.poll()})")
        return json.loads(line)

    def start(self, track, catalog_url):
        self.proc = subprocess.Popen(shlex.split(self.command), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     text=True, bufsize=1)
        self._ask({"op": "start", "track": track, "catalog": catalog_url}, 120)

    def task(self, task, catalog_url):
        return self._ask({"op": "task", "id": task["id"], "prompt": task["prompt"], "schema": task["schema"],
                          "budget": task.get("budget"), "catalog": catalog_url}, TASK_SECONDS)

    def end(self):
        try:
            return self._ask({"op": "end"}, 60).get("usage", {})
        finally:
            self.proc.stdin.close()
            self.proc.wait(10)
            self.proc.stdout.close()


def make(spec: str, provider=None, tools: str = "all", model: str | None = None) -> Harness:
    if spec == "reference":
        return ReferenceHarness()
    if spec == "learner":
        return LearnerHarness()
    if spec == "agent":
        if provider is None:
            raise SystemExit("--harness agent needs --provider (anthropic, openai or module:Class)")
        return AgentHarness(provider, tools)
    if spec.startswith("cmd:"):
        return CommandHarness(spec[4:], model or "unknown")
    if ":" in spec:
        h = load_class(spec)()
        h.name = spec
        return h
    raise SystemExit(f"unknown harness {spec!r}: reference, agent, cmd:<command> or module:Class")
