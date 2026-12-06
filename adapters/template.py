"""The smallest Toolapalooza adapter: copy it to wrap your harness.

Run it with: python3 -m tpz run --harness "cmd:python3 adapters/template.py"

It reads one JSON object per line on stdin and writes one per line on stdout.
This one declines every task, so it scores exactly the impossible tasks."""
import json
import sys
import urllib.request


def catalog(url):
    with urllib.request.urlopen(url) as r:
        return json.load(r)


for line in sys.stdin:
    msg = json.loads(line)
    if msg["op"] == "start":
        reply = {}
    elif msg["op"] == "task":
        packages = catalog(msg["catalog"])["packages"]
        # A real adapter hands msg["prompt"] and each package's "mcp" URL (or
        # its "openapi" document) to the harness, and returns what it answers.
        reply = {"unable": f"this template can't use the {len(packages)} packages it was given"}
    else:
        reply = {"usage": {}}
    print(json.dumps(reply), flush=True)
