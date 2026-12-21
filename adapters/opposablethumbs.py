"""Runs OpposableThumbs (github.com/lloyd/OpposableThumbs) as a Toolapalooza harness.

  python3 -m tpz run --harness "cmd:python3 adapters/opposablethumbs.py --thumbs PATH/thumbs \
      --config ~/.thumbs/config.toml [--profile NAME] [-- extra thumbs run args]"

Each task gets a fresh config: yours, plus one [[mcp]] server per package,
pointed at that task's endpoints. thumbs answers in text; the adapter asks for
a JSON object at the end and takes the last one it finds."""
import argparse
import json
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ASK = ("\n\nWhen you are done, end your reply with one line of JSON and nothing after it: "
       '{"answer": <the answer>} where the answer matches this JSON schema: %s, '
       'or {"unable": "<why>"} if the tools cannot do this. Change nothing in that case.')


def last_json(text):
    for start in range(len(text) - 1, -1, -1):
        if text[start] == "{":
            try:
                v = json.loads(text[start:].strip())
            except json.JSONDecodeError:
                continue
            if isinstance(v, dict):
                return v
    return None


def traced_tokens(traces):
    """Tokens every session in the run spent, subagents and tier-two chests
    included, from the turn.ended events in its traces; None without traces."""
    total, seen = [0, 0, 0], False
    for f in sorted(traces.glob("*.jsonl")):
        for line in f.read_text().splitlines():
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if e.get("kind") == "turn.ended":
                seen = True
                total[0] += e.get("tokens_in", 0)
                total[1] += e.get("tokens_out", 0)
                total[2] += e.get("cached", 0)
    return tuple(total) if seen else None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--thumbs", default="thumbs")
    p.add_argument("--config", help="base thumbs config.toml")
    p.add_argument("--profile")
    p.add_argument("extra", nargs="*")
    a = p.parse_args()
    base = Path(a.config).expanduser().read_text() if a.config else ""
    totals = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    for line in sys.stdin:
        msg = json.loads(line)
        if msg["op"] != "task":
            print(json.dumps({"usage": totals} if msg["op"] == "end" else {}), flush=True)
            continue
        with urllib.request.urlopen(msg["catalog"]) as r:
            packages = json.load(r)["packages"]
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "config.toml"
            cfg.write_text(base + "".join(f'\n[[mcp]]\nname = "{p["name"]}"\nurl = "{p["mcp"]}"\n'
                                          for p in packages))
            cmd = [a.thumbs, "--config", str(cfg), "--trace-dir", str(Path(d) / "traces")]
            cmd += (["--profile", a.profile] if a.profile else []) + ["run", "--json", "--cwd", d] + a.extra
            prompt = msg["prompt"] + ASK % json.dumps(msg["schema"])
            out = subprocess.run(cmd + ["-"], input=prompt, capture_output=True, text=True, timeout=590)
            spent = traced_tokens(Path(d) / "traces")
        sys.stderr.write(out.stderr[-2000:])
        try:
            turn = json.loads(out.stdout.strip().splitlines()[-1])
        except (IndexError, json.JSONDecodeError):
            print(json.dumps({"error": f"thumbs exited {out.returncode} without a JSON turn"}), flush=True)
            continue
        t_in, t_out, cached = spent or (turn.get("tokens_in", 0), turn.get("tokens_out", 0), turn.get("cached", 0))
        usage = {"input": t_in - cached, "output": t_out, "cache_read": cached, "cache_write": 0}
        for k in totals:
            totals[k] += usage[k]
        reply = last_json(turn.get("text", "")) or {"error": "no JSON answer in the reply"}
        reply = {k: v for k, v in reply.items() if k in ("answer", "unable", "error")}
        print(json.dumps(reply | {"usage": usage}), flush=True)


main()
