"""Runs Claude Code (the `claude` command) as a Toolapalooza harness.

  python3 -m tpz run --harness "cmd:python3 adapters/claude_code.py --model haiku" --model claude-haiku-5-5

Each task is a fresh, headless Claude Code with one MCP server per package,
pointed at that task's endpoints, and nothing else: no built-in tools but its
own tool search, no settings, no memory. How it finds a tool among them is
its own business, which is the thing measured. It is told the request, the
call budget and the shape of the answer, and no more.

  --model NAME     the model Claude Code runs (its default otherwise)
  --tools LIST     built-in tools to leave on (default: ToolSearch)
  --traces DIR     keep each task's event stream there, as <task>.jsonl
  --one-server     plug in the whole catalog as one MCP server, each tool named
                   namespace.tool, where one server per package is too many
  --timeout N      seconds per task (default 560)
  -- ...           anything after is passed to `claude` as is"""
import argparse
import json
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ASK = ("%s\n\nYou are working alone and cannot ask anyone a question. The company's systems are the "
       "connected tools; use only those. You may make at most %s tool calls; one more is refused and "
       "the request fails. When you are done, reply with either the answer or that you are unable, "
       "never both. The answer is the bare value alone, with no explanation, and must match this "
       "JSON schema: %s. Reply unable, with the reason, if the tools cannot do this, and change "
       "nothing in that case.")


def plain(schema):
    """The schema without the benchmark's own `x-` notes, which a strict checker refuses."""
    if isinstance(schema, dict):
        return {k: plain(v) for k, v in schema.items() if not k.startswith("x-")}
    return [plain(v) for v in schema] if isinstance(schema, list) else schema


def reply_schema(answer: dict) -> dict:
    one = lambda key, value: {"type": "object", "additionalProperties": False,  # noqa: E731
                              "required": [key], "properties": {key: value}}
    return one("reply", {"anyOf": [one("answer", plain(answer)), one("unable", {"type": "string"})]})


def last_json(text: str):
    for start in range(len(text) - 1, -1, -1):
        if text[start] == "{":
            try:
                v = json.loads(text[start:].strip())
            except json.JSONDecodeError:
                continue
            if isinstance(v, dict):
                return v
    return None


RESERVED = {"workspace"}


def missing(stdout: str, names: list) -> list:
    """Packages Claude Code did not connect to, by its own first event. None missing if it sent no such event."""
    for line in stdout.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(ev, dict) and ev.get("subtype") == "init":
            ok = {s.get("name") for s in ev.get("mcp_servers") or [] if s.get("status") == "connected"}
            return [n for n in names if n not in ok]
    return []


def result(stdout: str):
    for line in reversed(stdout.splitlines()):
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(ev, dict) and ev.get("type") == "result":
            return ev
    return None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--claude", default="claude")
    p.add_argument("--model")
    p.add_argument("--tools", default="ToolSearch")
    p.add_argument("--traces")
    p.add_argument("--one-server", action="store_true")
    p.add_argument("--timeout", type=int, default=560)
    p.add_argument("extra", nargs="*")
    a = p.parse_args()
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
        packages = [{"name": "all", "mcp": catalog["all"]["mcp"]}] if a.one_server else catalog["packages"]
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "mcp.json"
            for p in packages:  # Claude Code drops a server with a name it keeps for itself, and says nothing
                p["name"] = p["name"] + "-pkg" if p["name"] in RESERVED else p["name"]
            cfg.write_text(json.dumps({"mcpServers": {p["name"]: {"type": "http", "url": p["mcp"]}
                                                      for p in packages}}))
            cmd = [a.claude, "-p", "--output-format", "stream-json", "--verbose",
                   "--mcp-config", str(cfg), "--strict-mcp-config", "--setting-sources", "",
                   "--no-session-persistence", "--disable-slash-commands", "--tools", a.tools,
                   "--allowedTools", *[f"mcp__{p['name']}" for p in packages],
                   "--json-schema", json.dumps(reply_schema(msg["schema"]))]
            cmd += (["--model", a.model] if a.model else []) + a.extra
            prompt = ASK % (msg["prompt"], msg.get("budget", 200), json.dumps(msg["schema"]))
            try:
                out = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=a.timeout, cwd=d)
                stdout, note = out.stdout, f"claude exited {out.returncode}: {out.stderr[-300:]}"
            except subprocess.TimeoutExpired as e:
                stdout = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
                note = f"claude ran past {a.timeout} seconds"
        if a.traces:
            Path(a.traces).mkdir(parents=True, exist_ok=True)
            (Path(a.traces) / f"{msg.get('id', n)}.jsonl").write_text(stdout)
        turn = result(stdout)
        lost = missing(stdout, [p["name"] for p in packages])
        if lost:
            more = f" and {len(lost) - 5} more" if len(lost) > 5 else ""
            said = str((turn or {}).get("result") or "")[:120]
            print(json.dumps({"error": f"claude did not connect to {', '.join(lost[:5])}{more}"
                                       + (f"; it said: {said}" if said else "")}), flush=True)
            continue
        if turn is None:
            print(json.dumps({"error": note}), flush=True)
            continue
        u = turn.get("usage") or {}
        usage = {"input": u.get("input_tokens", 0), "output": u.get("output_tokens", 0),
                 "cache_read": u.get("cache_read_input_tokens", 0),
                 "cache_write": u.get("cache_creation_input_tokens", 0)}
        for k in totals:
            totals[k] += usage[k]
        reply = turn.get("structured_output") or last_json(str(turn.get("result") or ""))
        reply = reply.get("reply", reply) if isinstance(reply, dict) else None
        reply = reply if isinstance(reply, dict) else None
        reply = {k: v for k, v in (reply or {}).items() if k in ("answer", "unable") and v is not None}
        if "answer" in reply:
            reply.pop("unable", None)
        if not reply:
            reply = {"error": "no answer in the reply: " + str(turn.get("result") or turn.get("subtype"))[:200]}
        print(json.dumps(reply | {"usage": usage}), flush=True)


main()
