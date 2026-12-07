"""The other end of adapters/handoff.py: work one task at a time from a shell.
It counts nothing and scores nothing; the run that handed the task out does.

Usage:
  handoff_client.py BOX next                         wait for the next task and print it
  handoff_client.py BOX tools PACKAGE [WORD ...]     list a package's tools (filtered by words)
  handoff_client.py BOX schema PACKAGE TOOL          a tool's parameters
  handoff_client.py BOX call PACKAGE TOOL 'JSON'     call a tool
  handoff_client.py BOX answer 'JSON'                give the final answer (a JSON value matching the schema)
  handoff_client.py BOX unable 'REASON'              say the task cannot be done with these tools"""
import json, os, sys, time, urllib.error, urllib.request
box, cmd, args = sys.argv[1], sys.argv[2], sys.argv[3:]

def http(url, body=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        return json.loads(e.read() or b"{}")

def task():
    return json.load(open(os.path.join(box, "task.json")))

def rpc(pkg, method, params):
    cat = {p["name"]: p for p in http(task()["catalog"])["packages"]}
    if pkg not in cat:
        sys.exit(f"no package {pkg!r}; packages: {', '.join(cat)}")
    r = http(cat[pkg]["mcp"], {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if "error" in r:
        sys.exit(f"error: {json.dumps(r['error'])}")
    return r["result"]

def tools(pkg):
    out, params = [], {}
    while True:
        page = rpc(pkg, "tools/list", params)
        out += page["tools"]
        if not page.get("nextCursor"):
            return out
        params = {"cursor": page["nextCursor"]}

if cmd == "next":
    waited = 0
    while True:
        try:
            t = task()
            if not os.path.exists(os.path.join(box, f"reply-{t['id']}.json")):
                break
        except (OSError, ValueError):
            pass
        if os.path.exists(os.path.join(box, "finished")) or waited > 120:
            print("ALL DONE: no more tasks."); sys.exit()
        time.sleep(1); waited += 1
    print("TASK", t["id"]); print("Request:", t["prompt"]); print("Answer schema:", json.dumps(t["schema"]))
    if t.get("budget"):
        print(f"Call budget: {t['budget']} `call`s for this request. One more is refused and the request fails.")
    print("Packages:")
    for p in sorted(http(t["catalog"])["packages"], key=lambda p: p["name"]):
        print(f"  {p['name']}: {p['description']} ({p['tools']} tools)")
elif cmd == "tools":
    for t in tools(args[0]):
        text = (t["name"] + " " + t.get("description", "")).lower()
        if all(w.lower() in text for w in args[1:]):
            print(f"{t['name']}: {t.get('description', '')}")
elif cmd == "schema":
    for t in tools(args[0]):
        if t["name"] == args[1]:
            print(t.get("description", "")); print(json.dumps(t["inputSchema"], indent=1)); break
    else:
        sys.exit("no such tool")
elif cmd == "call":
    r = rpc(args[0], "tools/call", {"name": args[1], "arguments": json.loads(args[2]) if len(args) > 2 else {}})
    print(("ERROR: " if r.get("isError") else "") + "".join(c.get("text", "") for c in r["content"]))
elif cmd in ("answer", "unable"):
    t = task()
    reply = {"answer": json.loads(args[0])} if cmd == "answer" else {"unable": args[0]}
    tmp = os.path.join(box, "reply.tmp"); open(tmp, "w").write(json.dumps(reply))
    os.replace(tmp, os.path.join(box, f"reply-{t['id']}.json")); print("recorded")
