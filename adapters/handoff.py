"""Hands each task to whoever watches a directory, so anything with a shell
can be a harness: a coding agent, a person, a script in another language.

Run it with: python3 -m tpz run --harness "cmd:python3 adapters/handoff.py BOX"

Each task lands in BOX/task.json and waits for BOX/reply-<id>.json.
adapters/handoff_client.py is the other end."""
import json, os, sys, time
box = sys.argv[1]
os.makedirs(box, exist_ok=True)
for line in sys.stdin:
    msg = json.loads(line)
    reply = {}
    if msg["op"] == "task":
        tmp = os.path.join(box, "task.tmp")
        open(tmp, "w").write(json.dumps(msg))
        os.replace(tmp, os.path.join(box, "task.json"))
        r = os.path.join(box, f"reply-{msg['id']}.json")
        while not os.path.exists(r):
            time.sleep(0.5)
        reply = json.load(open(r))
        os.replace(os.path.join(box, "task.json"), os.path.join(box, "last.json"))
    elif msg["op"] == "end":
        reply = {"usage": {}}
    print(json.dumps(reply), flush=True)
