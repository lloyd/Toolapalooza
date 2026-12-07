"""Runs pi (github.com/badlogic/pi-mono, the `pi` command) as a Toolapalooza harness.

  python3 -m tpz run --harness "cmd:python3 adapters/pi.py --pi PATH/pi --model anthropic/claude-haiku-4-5"

pi has no MCP client, so adapters/pi_mcp.ts is loaded as its one extension and
turns every tool of every package into a pi tool, all of them in the prompt.
pi's own tools (read, bash, edit, write) are off, as are its skills, context
files and sessions. Each task is a fresh pi. It answers in text; the adapter
asks for a JSON object at the end and takes the last one it finds.

  --model NAME     the model pi runs, as provider/id (its default otherwise)
  --traces DIR     keep each task's event stream there, as <task>.jsonl
  --timeout N      seconds per task (default 560)
  -- ...           anything after is passed to `pi` as is"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ASK = ("%s\n\nYou are working alone and cannot ask anyone a question. The company's systems are the "
       "tools you have; use only those. You may make at most %s tool calls; one more is refused and "
       "the request fails. When you are done, end your reply with one line of JSON and nothing after it: "
       '{"answer": <the answer>} where the answer is the bare value and matches this JSON schema: %s, '
       'or {"unable": "<why>"} if the tools cannot do this. Change nothing in that case.')
BRIDGE = Path(__file__).with_name("pi_mcp.ts")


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


def read(stdout: str):
    """The last assistant text, the tokens of every model call, and any error pi reported."""
    text, err = "", ""
    usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    for line in stdout.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        m = ev.get("message") if isinstance(ev, dict) and ev.get("type") == "message_end" else None
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        u = m.get("usage") or {}
        for ours, theirs in (("input", "input"), ("output", "output"),
                             ("cache_read", "cacheRead"), ("cache_write", "cacheWrite")):
            usage[ours] += u.get(theirs, 0)
        said = "".join(c.get("text", "") for c in m.get("content") or [] if c.get("type") == "text")
        text = said or text
        err = m.get("errorMessage") or err
    return text, usage, err


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--pi", default="pi")
    p.add_argument("--model")
    p.add_argument("--traces")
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
            packages = json.load(r)["packages"]
        servers = json.dumps([{"name": p["name"], "mcp": p["mcp"]} for p in packages])
        cmd = [a.pi, "-p", "--mode", "json", "--no-session", "--no-builtin-tools", "--no-extensions",
               "-e", str(BRIDGE), "--no-skills", "--no-prompt-templates", "--no-context-files", "--offline"]
        cmd += (["--model", a.model] if a.model else []) + a.extra
        prompt = ASK % (msg["prompt"], msg.get("budget", 200), json.dumps(msg["schema"]))
        with tempfile.TemporaryDirectory() as d:
            try:
                out = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=a.timeout,
                                     cwd=d, env=os.environ | {"TPZ_MCP": servers})
                stdout, note = out.stdout, f"pi exited {out.returncode}: {out.stderr[-300:]}"
            except subprocess.TimeoutExpired as e:
                stdout = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
                note = f"pi ran past {a.timeout} seconds"
        if a.traces:
            Path(a.traces).mkdir(parents=True, exist_ok=True)
            (Path(a.traces) / f"{msg.get('id', n)}.jsonl").write_text(stdout)
        text, usage, err = read(stdout)
        for k in totals:
            totals[k] += usage[k]
        reply = last_json(text)
        if reply is None:
            reply = {"error": err or ("no JSON answer in the reply: " + text[-200:] if text else note)}
        reply = {k: v for k, v in reply.items() if k in ("answer", "unable", "error")}
        print(json.dumps((reply or {"error": "no answer in the reply"}) | {"usage": usage}), flush=True)


main()
