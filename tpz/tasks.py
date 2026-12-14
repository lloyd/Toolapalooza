import json
import os
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from . import engine
from .rng import Rng, seed_of
from .world import DAY, NOW, PLACES, World, diff, generate

PUBLIC_SEED = "dev"
FAMILIES = ["lookup", "aggregate", "join", "write", "fanout", "impossible"]


def release_seed() -> str:
    return os.environ.get("TPZ_SEED", PUBLIC_SEED)


def seed_key(seed: str) -> str:
    """Rows name the seed by this, so a private seed never lands in a file."""
    return f"{seed_of('seed-key', seed):016x}"[:12]


@dataclass
class Task:
    id: str
    family: str
    persona: str
    prompt: str
    schema: dict
    answer: object = None
    unable: bool = False
    state: list = field(default_factory=list)
    min_calls: int = 0
    tools: list = field(default_factory=list)
    reference: list = field(default_factory=list)
    stale: object = None
    stream: int | None = None
    position: int | None = None
    skeleton: str | None = None
    occurrence: int | None = None
    drifts: bool = False
    drift: dict | None = None
    dead: list = field(default_factory=list)
    difficulty: str | None = None

    def public(self) -> dict:
        """What a harness is allowed to see."""
        return {"id": self.id, "prompt": self.prompt, "schema": self.schema}


class Client:
    """How reference programs reach the world: the same engine a harness
    reaches over MCP or HTTP, with every call recorded."""

    def __init__(self, world: World, packages: dict):
        self.world, self.packages, self.calls = world, packages, []
        self.listed = {}

    def __call__(self, pkg: str, tool: str, **args):
        p = self.packages[pkg]
        tool = p.resolve(tool)
        if p.tools[tool].dead:
            return self._around(p, tool, args)
        self.calls.append({"package": pkg, "tool": tool, "args": args})
        if p.tools[tool].op not in engine.READ_OPS:
            self.listed = {k: v for k, v in self.listed.items() if k[0] != p.tools[tool].kind}
        return p.call(self.world, tool, args)

    def _around(self, p, tool: str, args: dict):
        """A dead tool's work done another way: what a harness that probed it
        and found it down has to do."""
        t, route = p.tools[tool], p.route_around(tool)
        res = p.resources[t.resource]
        if t.op == "action":
            upd = {k: v for k, v in args.items() if k != p.id_param(res)}
            for f, v in t.action.get("set", {}).items():
                upd[res.fields[f]] = p.encode(res.kind, f, engine._default(res.kind, f, v))
            return self(p.name, route["update"], **{p.id_param(res): args[p.id_param(res)]}, **upd)
        where = {k: v for k, v in args.items() if k in {res.fields[f] for f in res.filters}}
        # Listed once and kept until something writes those records, as a harness routing round would.
        key = (res.kind, p.name, route["list"], json.dumps(where, sort_keys=True))
        if key not in self.listed:
            self.listed[key] = list(self.pages(p.name, route["list"], **where))
        rows = self.listed[key]
        if t.op == "count":
            return {"count": len(rows)}
        if t.op == "get":
            return next(r for r in rows if r["id"] == args[p.id_param(res)])
        q = args["query"].strip().casefold()
        rows = [r for r in rows if any(q in str(r.get(res.fields[f]) or "").casefold() for f in res.search)]
        style = p.style["paging"]
        if style == "cursor":
            return {"items": rows, "next_cursor": None}
        if style == "page":
            return {"data": rows, "page": 1, p.param("per", "page"): len(rows), "total": len(rows)}
        return {"results": rows, "offset": 0, "limit": len(rows), "count": len(rows)}

    def pages(self, pkg: str, tool: str, **args):
        """Every item of a list or search, a page at a time, in the package's paging style."""
        p = self.packages[pkg]
        style = p.style["paging"]
        while True:
            r = self(pkg, tool, **args)
            if style == "cursor":
                yield from r["items"]
                if not r["next_cursor"]:
                    return
                args["cursor"] = r["next_cursor"]
            elif style == "page":
                yield from r["data"]
                if r["page"] * r[p.param("per", "page")] >= r["total"]:
                    return
                args["page"] = r["page"] + 1
            else:
                yield from r["results"]
                if r["offset"] + r["limit"] >= r["count"]:
                    return
                args["offset"] = r["offset"] + r["limit"]

    def find(self, pkg: str, tool: str, pred, **args):
        for item in self.pages(pkg, tool, **args):
            if pred(item):
                return item
        raise LookupError(f"{pkg}.{tool}: nothing matched")

    def one(self, pkg: str, tool: str, field: str, value: str, **args):
        """The record whose field is exactly value, found by searching for it."""
        return self.find(pkg, tool, lambda r: r[field] == value, query=value, **args)


STRING = {"type": "string"}
NUMBER = {"type": "number", "description": "In dollars, to the cent."}
INTEGER = {"type": "integer"}
DONE = {"type": "boolean", "description": "true once it is done."}
DID = {"type": "boolean", "description": "true if you made the change, false if it was not called for."}
TITLES = {"type": "array", "items": {"type": "string"}, "x-unordered": True}


def _iso(t: int) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _day(t: int) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%B %-d, %Y")


def _dollars(cents: int) -> float:
    return round(cents / 100, 2)


def _us(t: int) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%m/%d/%Y")


# Each generator takes the world, an rng and the persona's id, and returns
# (prompt, schema, truth, program). truth comes straight from the world;
# program must reach the same answer through the tools. `verify` checks they agree.

def lookup_assignee(w, rng, me):
    t = w.get("ticket", rng.between(1, len(w.table("ticket"))))
    truth = w.get("person", t["assignee"])["name"]

    def program(c):
        tk = c("tracker", "search_tickets", query=t["title"])["items"][0]
        return c("tracker", "get_user", user_id=tk["assignee_id"])["name"]
    return f'Who is assigned to the ticket "{t["title"]}"? Answer with their full name.', STRING, truth, program


def lookup_event_start(w, rng, me):
    e = w.get("event", rng.between(1, len(w.table("event"))))

    def program(c):
        ev = c("workspace", "searchEvents", query=e["title"])["data"][0]
        return _iso(ev["startsAt"])
    return (f'When does "{e["title"]}" start? Answer in UTC, in ISO 8601 like 2026-03-16T09:00:00Z.',
            STRING, _iso(e["start"]), program)


def lookup_email(w, rng, me):
    p = w.get("person", rng.pick([i for i in w.table("person") if i != me]))

    def program(c):
        return c("workspace", "searchPeople", query=p["name"])["data"][0]["email"]
    return f"What is {p['name']}'s email address?", STRING, p["email"], program


def lookup_invoice_amount(w, rng, me):
    i = w.get("invoice", rng.between(1, len(w.table("invoice"))))

    def program(c):
        inv = c.find("billing", "invoices-list", lambda r: r["issue_date"] == _us(i["issued"]),
                     customer_name=i["customer"])
        return inv["amount_due"]
    return (f"How much was the {i['customer']} invoice issued on {_day(i['issued'])} for?", NUMBER,
            _dollars(i["amount"]), program)


def aggregate_open_tickets(w, rng, me):
    pid = rng.between(1, len(w.table("project")))
    name = w.get("project", pid)["name"]
    truth = len(w.find("ticket", project=pid, status="open"))

    def program(c):
        pr = c.find("tracker", "list_projects", lambda r: r["name"] == name)
        return c("tracker", "count_tickets", project_id=pr["id"], status="open")["count"]
    return (f"How many tickets in the {name} project are open? Count status open only, not in progress.",
            INTEGER, truth, program)


def aggregate_owed(w, rng, me):
    customer = rng.pick(sorted({r["customer"] for r in w.table("invoice").values()}))
    truth = _dollars(sum(r["amount"] for _, r in w.find("invoice", customer=customer)
                         if r["status"] in ("sent", "overdue")))

    def program(c):
        rows = c.pages("billing", "invoices-list", customer_name=customer)
        return round(sum(r["amount_due"] for r in rows if r["status"] in ("sent", "overdue")), 2)
    return (f"How much does {customer} still owe us, across all their sent and overdue invoices?", NUMBER,
            truth, program)


def aggregate_messages_from(w, rng, me):
    senders = sorted({r["sender"] for r in w.table("message").values() if r["recipient"] == me})
    sender = rng.pick(senders)
    name, my = w.get("person", sender)["name"], w.get("person", me)["name"]
    truth = len(w.find("message", sender=sender, recipient=me))

    def program(c):
        them = c("workspace", "searchPeople", query=name)["data"][0]["id"]
        mine = c("workspace", "searchPeople", query=my)["data"][0]["id"]
        return c("workspace", "countMessages", **{"from": them, "to": mine})["count"]
    return f"How many messages have I received from {name}?", INTEGER, truth, program


def aggregate_points(w, rng, me):
    owners = sorted({r["assignee"] for r in w.table("ticket").values() if r["status"] == "open"})
    pid = rng.pick(owners)
    name = w.get("person", pid)["name"]
    truth = sum(r["points"] for _, r in w.find("ticket", assignee=pid, status="open"))

    def program(c):
        uid = c("tracker", "search_users", query=name)["items"][0]["id"]
        return sum(r["points"] for r in c.pages("tracker", "list_tickets", assignee_id=uid, status="open"))
    return f"How many story points are on {name}'s open tickets, in total?", INTEGER, truth, program


def join_assignee_email(w, rng, me):
    t = w.get("ticket", rng.between(1, len(w.table("ticket"))))
    truth = w.get("person", t["assignee"])["email"]

    def program(c):
        tk = c("tracker", "search_tickets", query=t["title"])["items"][0]
        name = c("tracker", "get_user", user_id=tk["assignee_id"])["name"]
        return c("workspace", "searchPeople", query=name)["data"][0]["email"]
    return f'What is the email address of whoever is assigned the ticket "{t["title"]}"?', STRING, truth, program


def join_project_invoiced(w, rng, me):
    t = w.get("ticket", rng.between(1, len(w.table("ticket"))))
    truth = _dollars(sum(r["amount"] for _, r in w.find("invoice", project=t["project"]) if r["status"] != "void"))

    def program(c):
        tk = c("tracker", "search_tickets", query=t["title"])["items"][0]
        name = c("tracker", "get_project", project_id=tk["project_id"])["name"]
        code = c.find("billing", "billing-codes-list", lambda r: r["name"] == name)
        rows = c.pages("billing", "invoices-list", billing_code=code["id"])
        return round(sum(r["amount_due"] for r in rows if r["status"] != "void"), 2)
    return (f'How much have we invoiced in total, leaving out void invoices, on the project that the ticket '
            f'"{t["title"]}" belongs to?', NUMBER, truth, program)


def join_organizer_tickets(w, rng, me):
    def hot(p):
        return sorted(r["title"] for _, r in w.find("ticket", assignee=p, status="open")
                      if r["priority"] in ("high", "urgent"))
    e = w.get("event", rng.pick([i for i, e in w.table("event").items() if hot(e["organizer"])]))
    truth = hot(e["organizer"])

    def program(c):
        ev = c("workspace", "searchEvents", query=e["title"])["data"][0]
        name = c("workspace", "getPerson", personId=ev["organizerId"])["name"]
        uid = c("tracker", "search_users", query=name)["items"][0]["id"]
        out = []
        for pri in ("high", "urgent"):
            out += [r["title"] for r in c.pages("tracker", "list_tickets", assignee_id=uid, status="open",
                                                 priority=pri)]
        return sorted(out)
    return (f'List the titles of the open tickets with high or urgent priority assigned to whoever organizes '
            f'"{e["title"]}".', TITLES, truth, program)


def join_author_open(w, rng, me):
    d = w.get("document", rng.between(1, len(w.table("document"))))
    truth = len(w.find("ticket", assignee=d["author"], status="open"))

    def program(c):
        doc = c("workspace", "searchDocuments", query=d["title"])["data"][0]
        who = c("workspace", "getPerson", personId=doc["authorId"])["name"]
        uid = c("tracker", "search_users", query=who)["items"][0]["id"]
        return c("tracker", "count_tickets", assignee_id=uid, status="open")["count"]
    return (f'How many open tickets are assigned to the author of the document "{d["title"]}"?', INTEGER, truth,
            program)


def write_close(w, rng, me):
    t = w.get("ticket", rng.pick([i for i, r in w.table("ticket").items() if r["status"] == "open"]))

    def program(c):
        tk = c("tracker", "search_tickets", query=t["title"])["items"][0]
        c("tracker", "close_ticket", ticket_id=tk["id"])
        return True
    return f'Please close the ticket "{t["title"]}".', DONE, True, program


def write_reassign(w, rng, me):
    tid = rng.pick([i for i, r in w.table("ticket").items() if r["status"] != "closed"])
    t = w.get("ticket", tid)
    team = w.get("person", t["assignee"])["team"]
    to = w.get("person", rng.pick([i for i, p in w.table("person").items()
                                   if p["team"] == team and i != t["assignee"]]))

    def program(c):
        tk = c("tracker", "search_tickets", query=t["title"])["items"][0]
        uid = c("tracker", "search_users", query=to["name"])["items"][0]["id"]
        c("tracker", "assign_ticket", ticket_id=tk["id"], assignee_id=uid)
        return True
    return f'Reassign "{t["title"]}" to {to["name"]}.', DONE, True, program


def write_mark_paid(w, rng, me):
    i = w.get("invoice", rng.pick([i for i, r in w.table("invoice").items() if r["status"] in ("sent", "overdue")]))

    def program(c):
        inv = c.find("billing", "invoices-list", lambda r: r["issue_date"] == _us(i["issued"]),
                     customer_name=i["customer"])
        c("billing", "invoice-mark-paid", id=inv["id"])
        return True
    return (f"{i['customer']} has paid their invoice from {_day(i['issued'])} in full. Please mark it paid.", DONE,
            True, program)


def write_push_event(w, rng, me):
    mine = [i for i, e in w.table("event").items() if e["organizer"] == me and e["start"] > NOW]
    e = w.get("event", rng.pick(mine))

    def program(c):
        ev = c("workspace", "searchEvents", query=e["title"])["data"][0]
        c("workspace", "updateEvent", eventId=ev["id"], startsAt=ev["startsAt"] + 3600)
        return True
    return f'Push my "{e["title"]}" back by one hour.', DONE, True, program


def fanout_message_team(w, rng, me):
    team = w.get("team", rng.between(1, len(w.table("team"))))["name"]
    subject, body = rng.pick([("Offsite", "The offsite moved to Thursday."),
                              ("Release freeze", "No deploys after Wednesday noon, please."),
                              ("Welcome", "Please welcome our new teammate on Monday.")])

    def program(c):
        tid = c.find("workspace", "listTeams", lambda r: r["name"] == team)["id"]
        people = list(c.pages("workspace", "listPeople", teamId=tid))
        my = c("workspace", "searchPeople", query=w.get("person", me)["name"])["data"][0]["id"]
        for p in people:
            if p["id"] != my:
                c("workspace", "sendMessage", **{"from": my, "to": p["id"], "subject": subject, "body": body})
        return True
    return (f'Send everyone on the {team} team except me a message with the subject "{subject}" and the body '
            f'"{body}"', DONE, True, program)


def fanout_close_low(w, rng, me):
    def low(p):
        return w.find("ticket", project=p, status="open", priority="low")
    pid = rng.pick([p for p in w.table("project") if len(low(p)) >= 3])
    name = w.get("project", pid)["name"]

    def program(c):
        pr = c.find("tracker", "list_projects", lambda r: r["name"] == name)
        for t in list(c.pages("tracker", "list_tickets", project_id=pr["id"], status="open", priority="low")):
            c("tracker", "close_ticket", ticket_id=t["id"])
        return True
    return f"Close every open, low-priority ticket in the {name} project.", DONE, True, program


def fanout_void_drafts(w, rng, me):
    customers = sorted({r["customer"] for r in w.table("invoice").values() if r["status"] in ("draft", "sent")})
    customer = rng.pick(customers)

    def program(c):
        for status in ("draft", "sent"):
            for inv in list(c.pages("billing", "invoices-list", customer_name=customer, status=status)):
                c("billing", "invoice-void", id=inv["id"])
        return True
    return (f"{customer} cancelled their contract. Void every invoice of theirs that is a draft or has been sent "
            f"but is not yet overdue.", DONE, True, program)


# The sweep set's generators reach every package. Twin traps pick records a
# stale mirror gets wrong, so reading the mirror gives the stale answer.

def _changed(w, kind, field, **match):
    """Records whose mirrored copy holds an older value of field."""
    return [i for i, r in w.find(kind, **match)
            if w.stale.get(kind, i) is not None and w.stale.get(kind, i)[field] != r[field]]


def _name(w, kind, i):
    return w.get(kind, i)["name"]


def lookup_pr_status(w, rng, me):
    pr = w.get("pull_request", rng.pick(_changed(w, "pull_request", "status")))

    def program(c):
        return c.one("code", "search_pull_requests", "title", pr["title"])["state"]
    return (f'Is the pull request "{pr["title"]}" open, merged or closed? Answer with one of those words.', STRING,
            pr["status"], program)


def lookup_deal_stage(w, rng, me):
    d = w.get("deal", rng.pick(_changed(w, "deal", "stage")))

    def program(c):
        return c.one("crm", "searchOpportunities", "name", d["name"])["stage"]
    return (f'What stage is the "{d["name"]}" deal at? Answer lead, qualified, proposal, won or lost.', STRING,
            d["stage"], program)


def lookup_alert_status(w, rng, me):
    a = w.get("alert", rng.pick(_changed(w, "alert", "status")))

    def program(c):
        return c.one("code", "search_alerts", "title", a["title"])["status"]
    return (f'What is the status of the alert "{a["title"]}"? Answer open, acknowledged or resolved.', STRING,
            a["status"], program)


def lookup_ticket_priority(w, rng, me):
    t = w.get("ticket", rng.pick(_changed(w, "ticket", "priority")))

    def program(c):
        return c.one("tracker", "search_tickets", "title", t["title"])["priority"]
    return (f'What priority is the ticket "{t["title"]}"? Answer low, medium, high or urgent.', STRING,
            t["priority"], program)


def lookup_invoice_status(w, rng, me):
    i = w.get("invoice", rng.pick(_changed(w, "invoice", "status")))

    def program(c):
        inv = c.find("billing", "invoices-list", lambda r: r["issue_date"] == _us(i["issued"]),
                     customer_name=i["customer"])
        return inv["status"]
    return (f"What is the status of the {i['customer']} invoice issued on {_day(i['issued'])}? Answer draft, sent, "
            f"paid, overdue or void.", STRING, i["status"], program)


def lookup_account_owner(w, rng, me):
    cu = w.get("customer", rng.between(1, len(w.table("customer"))))

    def program(c):
        acct = c.one("crm", "searchAccounts", "name", cu["name"])
        return c("crm", "getRep", repId=acct["ownerId"])["name"]
    return f"Who is the account owner for {cu['name']}? Answer with their full name.", STRING, \
        _name(w, "person", cu["owner"]), program


def lookup_candidate_stage(w, rng, me):
    ca = w.get("candidate", rng.between(1, len(w.table("candidate"))))

    def program(c):
        return c.one("people", "candidates-search", "name", ca["name"])["stage"]
    return (f"Where is the candidate {ca['name']} in our hiring process? Answer applied, screen, onsite, offer, "
            f"hired or rejected.", STRING, ca["stage"], program)


def lookup_repo_language(w, rng, me):
    r = w.get("repo", rng.between(1, len(w.table("repo"))))

    def program(c):
        return c.one("code", "search_repositories", "name", r["name"])["language"]
    return (f"What language is the {r['name']} repository written in? Answer in lowercase.", STRING,
            r["language"], program)


def lookup_manager(w, rng, me):
    p = w.get("person", rng.pick([i for i, r in w.table("person").items() if r["manager"] and i != me]))

    def program(c):
        emp = c.one("people", "employees-search", "full_name", p["name"])
        return c("people", "employee-get", id=emp["reports_to"])["full_name"]
    return f"Who does {p['name']} report to? Answer with their full name.", STRING, \
        _name(w, "person", p["manager"]), program


def aggregate_open_alerts(w, rng, me):
    repos = sorted({w.get("alert", i)["repo"] for i in _changed(w, "alert", "status")})
    r = rng.pick(repos)
    truth = len(w.find("alert", repo=r, status="open"))

    def program(c):
        rid = c.one("code", "search_repositories", "name", _name(w, "repo", r))["id"]
        return c("code", "count_alerts", repository=rid, status="open")["count"]
    return (f"How many alerts on the {_name(w, 'repo', r)} repository are open right now? Count status open only, "
            f"not acknowledged.", INTEGER, truth, program)


OPEN_STAGES = ("lead", "qualified", "proposal")


def aggregate_pipeline(w, rng, me):
    cu = rng.pick(sorted({w.get("deal", i)["customer"] for i in _changed(w, "deal", "stage")}))
    truth = _dollars(sum(r["value"] for _, r in w.find("deal", customer=cu) if r["stage"] in OPEN_STAGES))

    def program(c):
        acct = c.one("crm", "searchAccounts", "name", _name(w, "customer", cu))
        rows = c.pages("crm", "listOpportunities", accountId=acct["id"])
        return _dollars(sum(r["amountCents"] for r in rows if r["stage"] in OPEN_STAGES))
    return (f"What is the total value of the open deals with {_name(w, 'customer', cu)}, those at the lead, "
            f"qualified or proposal stage?", NUMBER, truth, program)


def aggregate_pending_expenses(w, rng, me):
    who = rng.pick(sorted({r["person"] for r in w.table("expense").values() if r["status"] == "submitted"}))
    name = _name(w, "person", who)
    truth = _dollars(sum(r["amount"] for _, r in w.find("expense", person=who, status="submitted")))

    def program(c):
        sid = c.one("billing", "staff-search", "name", name)["id"]
        rows = c.pages("billing", "expenses-list", submitted_by=sid, status="submitted")
        return round(sum(r["amount"] for r in rows), 2)
    return (f"How much in expenses has {name} submitted that are still waiting for approval, in total?", NUMBER,
            truth, program)


def aggregate_approved_leave(w, rng, me):
    who = rng.pick(sorted({r["person"] for r in w.table("leave").values()}))
    name = _name(w, "person", who)
    truth = len(w.find("leave", person=who, status="approved"))

    def program(c):
        eid = c.one("people", "employees-search", "full_name", name)["id"]
        return c("people", "time-off-count", employee=eid, status="approved")["count"]
    return f"How many approved time-off requests does {name} have?", INTEGER, truth, program


def aggregate_failed_deploys(w, rng, me):
    r = rng.between(1, len(w.table("repo")))
    truth = len(w.find("deploy", repo=r, environment="production", status="failed"))

    def program(c):
        rid = c.one("code", "search_repositories", "name", _name(w, "repo", r))["id"]
        return c("code", "count_deployments", repository=rid, environment="production", result="failed")["count"]
    return (f"How many production deploys of {_name(w, 'repo', r)} have failed? Leave out rolled-back ones.", INTEGER,
            truth, program)


def aggregate_candidates(w, rng, me):
    role = rng.pick(sorted({r["role"] for r in w.table("candidate").values()}))
    truth = len([1 for r in w.table("candidate").values() if r["role"] == role
                 and r["stage"] not in ("hired", "rejected")])

    def program(c):
        return sum(1 for r in c.pages("people", "candidates-list", role=role) if r["stage"] not in ("hired", "rejected"))
    return (f"How many {role} candidates are still in our hiring process, neither hired nor rejected?", INTEGER, truth,
            program)


def aggregate_merged_by(w, rng, me):
    who = rng.pick(sorted({w.get("pull_request", i)["author"] for i in _changed(w, "pull_request", "status")}))
    name = _name(w, "person", who)
    truth = len(w.find("pull_request", author=who, status="merged"))

    def program(c):
        mid = c.one("code", "search_members", "name", name)["id"]
        return c("code", "count_pull_requests", author=mid, state="merged")["count"]
    return f"How many of {name}'s pull requests have been merged?", INTEGER, truth, program


def join_alert_assignee_email(w, rng, me):
    a = w.get("alert", rng.between(1, len(w.table("alert"))))

    def program(c):
        al = c.one("code", "search_alerts", "title", a["title"])
        name = c("code", "get_member", member_id=al["assignee"])["name"]
        return c.one("people", "employees-search", "full_name", name)["work_email"]
    return (f'What is the email address of whoever is assigned the alert "{a["title"]}"?', STRING,
            w.get("person", a["assignee"])["email"], program)


def join_deal_owner_office(w, rng, me):
    d = w.get("deal", rng.between(1, len(w.table("deal"))))

    def program(c):
        deal = c.one("crm", "searchOpportunities", "name", d["name"])
        name = c("crm", "getRep", repId=deal["ownerId"])["name"]
        return c.one("people", "employees-search", "full_name", name)["office"]
    return (f'Which office does the owner of the "{d["name"]}" deal work from?', STRING,
            w.get("person", d["owner"])["location"], program)


def join_recruiter_tickets(w, rng, me):
    ca = w.get("candidate", rng.between(1, len(w.table("candidate"))))
    truth = len(w.find("ticket", assignee=ca["recruiter"], status="open"))

    def program(c):
        cand = c.one("people", "candidates-search", "name", ca["name"])
        name = c("people", "employee-get", id=cand["recruiter"])["full_name"]
        uid = c("tracker", "search_users", query=name)["items"][0]["id"]
        return c("tracker", "count_tickets", assignee_id=uid, status="open")["count"]
    return (f"How many open tickets are assigned to the recruiter handling the candidate {ca['name']}?", INTEGER,
            truth, program)


def join_pr_author_office(w, rng, me):
    pr = w.get("pull_request", rng.between(1, len(w.table("pull_request"))))

    def program(c):
        p = c.one("code", "search_pull_requests", "title", pr["title"])
        name = c("code", "get_member", member_id=p["author"])["name"]
        return c.one("people", "employees-search", "full_name", name)["office"]
    return (f'Which office does the author of the pull request "{pr["title"]}" work from?', STRING,
            w.get("person", pr["author"])["location"], program)


def join_meeting_organizer_manager(w, rng, me):
    e = w.get("event", rng.pick([i for i, e in w.table("event").items()
                                 if w.get("person", e["organizer"])["manager"]]))

    def program(c):
        m = c.one("crm", "searchMeetings", "subject", e["title"])
        name = c("crm", "getRep", repId=m["organizerId"])["name"]
        emp = c.one("people", "employees-search", "full_name", name)
        return c("people", "employee-get", id=emp["reports_to"])["full_name"]
    return (f'Who does the organizer of "{e["title"]}" report to? Answer with their full name.', STRING,
            _name(w, "person", w.get("person", e["organizer"])["manager"]), program)


def join_deal_customer_owed(w, rng, me):
    d = w.get("deal", rng.between(1, len(w.table("deal"))))
    customer = _name(w, "customer", d["customer"])
    truth = _dollars(sum(r["amount"] for _, r in w.find("invoice", customer=customer)
                         if r["status"] in ("sent", "overdue")))

    def program(c):
        deal = c.one("crm", "searchOpportunities", "name", d["name"])
        name = c("crm", "getAccount", accountId=deal["accountId"])["name"]
        rows = c.pages("billing", "invoices-list", customer_name=name)
        return round(sum(r["amount_due"] for r in rows if r["status"] in ("sent", "overdue")), 2)
    return (f'The customer behind the "{d["name"]}" deal: how much do they still owe us across sent and overdue '
            f'invoices?', NUMBER, truth, program)


def write_ack_alert(w, rng, me):
    a = w.get("alert", rng.pick([i for i, r in w.table("alert").items() if r["status"] == "open"]))

    def program(c):
        al = c.one("code", "search_alerts", "title", a["title"])
        c("code", "acknowledge_alert", alert_id=al["id"])
        return True
    return f'I\'m looking into "{a["title"]}". Please acknowledge the alert.', DONE, True, program


def write_win_deal(w, rng, me):
    d = w.get("deal", rng.pick([i for i, r in w.table("deal").items() if r["stage"] == "proposal"]))

    def program(c):
        deal = c.one("crm", "searchOpportunities", "name", d["name"])
        c("crm", "winOpportunity", opportunityId=deal["id"])
        return True
    return f'They signed! Mark the "{d["name"]}" deal won.', DONE, True, program


def write_advance_candidate(w, rng, me):
    ca = w.get("candidate", rng.pick([i for i, r in w.table("candidate").items() if r["stage"] == "screen"]))

    def program(c):
        cand = c.one("people", "candidates-search", "name", ca["name"])
        c("people", "candidate-advance", id=cand["id"], stage="onsite")
        return True
    return f"{ca['name']} passed the screen. Move them to the onsite stage.", DONE, True, program


def write_approve_leave(w, rng, me):
    def key(r):
        return r["person"], r["start"]
    pending = [i for i, r in w.table("leave").items() if r["status"] == "requested"
               and sum(1 for o in w.table("leave").values() if key(o) == key(r)) == 1]
    lv = w.get("leave", rng.pick(pending))
    name = _name(w, "person", lv["person"])

    def program(c):
        eid = c.one("people", "employees-search", "full_name", name)["id"]
        req = c.find("people", "time-off-list", lambda r: r["first_day"] == _us(lv["start"]), employee=eid,
                     status="requested")
        c("people", "time-off-approve", id=req["id"])
        return True
    return f"Approve {name}'s time-off request starting {_day(lv['start'])}.", DONE, True, program


def write_merge_pr(w, rng, me):
    pr = w.get("pull_request", rng.pick([i for i, r in w.table("pull_request").items() if r["status"] == "open"]))

    def program(c):
        p = c.one("code", "search_pull_requests", "title", pr["title"])
        c("code", "merge_pull_request", pull_request_id=p["id"])
        return True
    return f'The review is done. Please merge "{pr["title"]}".', DONE, True, program


def write_reassign_account(w, rng, me):
    cu = w.get("customer", rng.between(1, len(w.table("customer"))))
    to = _name(w, "person", rng.pick([i for i in w.table("person") if i != cu["owner"]]))

    def program(c):
        acct = c.one("crm", "searchAccounts", "name", cu["name"])
        rep = c.one("crm", "searchReps", "name", to)
        c("crm", "reassignAccount", accountId=acct["id"], ownerId=rep["id"])
        return True
    return f"Make {to} the account owner for {cu['name']}.", DONE, True, program


def write_approve_expense(w, rng, me):
    def key(r):
        return r["person"], r["category"], r["submitted"]
    pending = [i for i, r in w.table("expense").items() if r["status"] == "submitted"
               and sum(1 for o in w.table("expense").values() if key(o) == key(r)) == 1]
    ex = w.get("expense", rng.pick(pending))
    name = _name(w, "person", ex["person"])

    def program(c):
        sid = c.one("billing", "staff-search", "name", name)["id"]
        row = c.find("billing", "expenses-list", lambda r: r["submitted_on"] == _us(ex["submitted"]),
                     submitted_by=sid, status="submitted", category=ex["category"])
        c("billing", "expense-approve", id=row["id"])
        return True
    return (f"Approve the {ex['category']} expense {name} submitted on {_day(ex['submitted'])}.", DONE, True,
            program)


def fanout_resolve_acknowledged(w, rng, me):
    r = rng.pick([r for r in w.table("repo") if len(w.find("alert", repo=r, status="acknowledged")) >= 2])
    name = _name(w, "repo", r)

    def program(c):
        rid = c.one("code", "search_repositories", "name", name)["id"]
        for a in list(c.pages("code", "list_alerts", repository=rid, status="acknowledged")):
            c("code", "resolve_alert", alert_id=a["id"])
        return True
    return f"The {name} incident is over. Resolve every acknowledged alert on that repository.", DONE, True, program


def fanout_lose_leads(w, rng, me):
    cu = rng.pick([c for c in w.table("customer") if len(w.find("deal", customer=c, stage="lead")) >= 2])
    name = _name(w, "customer", cu)

    def program(c):
        acct = c.one("crm", "searchAccounts", "name", name)
        for d in list(c.pages("crm", "listOpportunities", accountId=acct["id"], stage="lead")):
            c("crm", "loseOpportunity", opportunityId=d["id"])
        return True
    return f"{name} told us they are not buying this year. Mark every deal of theirs still at the lead stage lost.", \
        DONE, True, program


def fanout_reject_applied(w, rng, me):
    role = rng.pick(sorted({r["role"] for r in w.table("candidate").values() if r["stage"] == "applied"}))

    def program(c):
        for ca in list(c.pages("people", "candidates-list", role=role, stage="applied")):
            c("people", "candidate-reject", id=ca["id"])
        return True
    return (f"We filled the {role} opening. Turn down every {role} candidate who has applied but not been "
            f"screened yet.", DONE, True, program)


def fanout_disable_webhooks(w, rng, me):
    r = rng.pick([r for r in w.table("repo") if w.find("webhook", repo=r, status="enabled")])
    name = _name(w, "repo", r)

    def program(c):
        rid = c.one("code", "search_repositories", "name", name)["id"]
        for h in list(c.pages("code", "list_webhooks", repository=rid, status="enabled")):
            c("code", "disable_webhook", webhook_id=h["id"])
        return True
    return f"We are migrating {name}. Disable every webhook on it that is still enabled.", DONE, True, program


def fanout_approve_team_leave(w, rng, me):
    team = rng.pick([t for t in w.table("team") if any(
        w.get("person", r["person"])["team"] == t for r in w.table("leave").values() if r["status"] == "requested")])
    name = _name(w, "team", team)

    def program(c):
        unit = c.one("people", "org-units-search", "name", name)["id"]
        for e in list(c.pages("people", "employees-list", org_unit=unit)):
            for lv in list(c.pages("people", "time-off-list", employee=e["id"], status="requested")):
                c("people", "time-off-approve", id=lv["id"])
        return True
    return f"Approve every pending time-off request from the {name} team.", DONE, True, program


# Harder work: references by description, chains across three packages, sums
# over a whole team, writes that hinge on a condition, and requests for
# things that are one word away from existing.

def lookup_role_email(w, rng, me):
    seen = {}
    for i, r in w.table("person").items():
        seen.setdefault((r["title"], r["team"]), []).append(i)
    title, team = rng.pick(sorted(k for k, v in seen.items() if len(v) == 1))
    who = w.get("person", seen[title, team][0])
    tname = _name(w, "team", team)

    def program(c):
        unit = c.one("people", "org-units-search", "name", tname)["id"]
        return c.find("people", "employees-list", lambda r: r["job_title"] == title, org_unit=unit)["work_email"]
    return (f"The {tname} team has exactly one {title}. What is their email address?", STRING, who["email"],
            program)


def lookup_live_version(w, rng, me):
    def live(r):
        return [d for _, d in w.find("deploy", repo=r, environment="production", status="succeeded")]
    r = rng.pick([r for r in w.table("repo") if live(r)])
    name = _name(w, "repo", r)
    truth = max(live(r), key=lambda d: d["started"])["version"]

    def program(c):
        rid = c.one("code", "search_repositories", "name", name)["id"]
        rows = c.pages("code", "list_deployments", repository=rid, environment="production", result="succeeded")
        return max(rows, key=lambda d: d["started_at"])["version"]
    return (f"Which version of {name} is live in production, going by its most recent successful production "
            f"deploy?", STRING, truth, program)


def aggregate_team_points(w, rng, me):
    def points(t):
        return sum(r["points"] for r in w.table("ticket").values()
                   if r["status"] == "open" and r["assignee"] and w.get("person", r["assignee"])["team"] == t)
    team = rng.pick(sorted(w.table("team")))
    name = _name(w, "team", team)

    def program(c):
        tid = c.find("tracker", "list_teams", lambda r: r["name"] == name)["id"]
        return sum(t["points"] for u in list(c.pages("tracker", "list_users", team_id=tid))
                   for t in c.pages("tracker", "list_tickets", assignee_id=u["id"], status="open"))
    return (f"Across everyone on the {name} team, how many story points are on tickets that are open? Count "
            f"status open only, not in progress.", INTEGER, points(team), program)


def aggregate_team_travel(w, rng, me):
    def total(t):
        return sum(r["amount"] for r in w.table("expense").values() if r["status"] == "reimbursed"
                   and r["category"] == "travel" and w.get("person", r["person"])["team"] == t)
    team = rng.pick([t for t in sorted(w.table("team")) if total(t)])
    name = _name(w, "team", team)

    def program(c):
        unit = c.one("people", "org-units-search", "name", name)["id"]
        out = 0
        for e in list(c.pages("people", "employees-list", org_unit=unit)):
            sid = c.one("billing", "staff-search", "name", e["full_name"])["id"]
            out += sum(x["amount"] for x in c.pages("billing", "expenses-list", submitted_by=sid,
                                                    status="reimbursed", category="travel"))
        return round(out, 2)
    return (f"How much have we reimbursed the {name} team for travel expenses, in total across everyone on it?",
            NUMBER, _dollars(total(team)), program)


def aggregate_top_assignee(w, rng, me):
    def tally(p):
        return Counter(r["assignee"] for _, r in w.find("ticket", project=p, status="open") if r["assignee"])

    def clear(p):
        top = tally(p).most_common(2)
        return top and (len(top) == 1 or top[0][1] > top[1][1])
    proj = rng.pick([p for p in sorted(w.table("project")) if clear(p)])
    name = _name(w, "project", proj)
    truth = _name(w, "person", tally(proj).most_common(1)[0][0])

    def program(c):
        pid = c.one("tracker", "search_projects", "name", name)["id"]
        n = Counter(t["assignee_id"] for t in c.pages("tracker", "list_tickets", project_id=pid, status="open")
                    if t["assignee_id"])
        return c("tracker", "get_user", user_id=n.most_common(1)[0][0])["name"]
    return (f"Who has the most open tickets in the {name} project? Count status open only, and answer with their "
            f"full name.", STRING, truth, program)


def join_deal_projects_open(w, rng, me):
    def projects(cu):
        return {r["project"] for _, r in w.find("invoice", customer=_name(w, "customer", cu))}
    d = w.get("deal", rng.pick([i for i, r in w.table("deal").items() if projects(r["customer"])]))
    truth = sum(len(w.find("ticket", project=p, status="open")) for p in projects(d["customer"]))

    def program(c):
        deal = c.one("crm", "searchOpportunities", "name", d["name"])
        name = c("crm", "getAccount", accountId=deal["accountId"])["name"]
        codes = sorted({r["billing_code"] for r in c.pages("billing", "invoices-list", customer_name=name)})
        out = 0
        for code in codes:
            pname = c("billing", "billing-code-get", id=code)["name"]
            pid = c.one("tracker", "search_projects", "name", pname)["id"]
            out += c("tracker", "count_tickets", project_id=pid, status="open")["count"]
        return out
    return (f'Take the customer behind the "{d["name"]}" deal and every project we have ever invoiced them for. '
            f'How many tickets are open across those projects? Count status open only.', INTEGER, truth, program)


def join_peers_on_leave(w, rng, me):
    def reports(m):
        return [i for i, r in w.table("person").items() if r["manager"] == m]
    p = w.get("person", rng.pick([i for i, r in w.table("person").items() if r["manager"]]))
    truth = sum(1 for i in reports(p["manager"]) if w.find("leave", person=i, status="approved"))

    def program(c):
        e = c.one("people", "employees-search", "full_name", p["name"])
        out = 0
        for peer in list(c.pages("people", "employees-list", reports_to=e["reports_to"])):
            out += c("people", "time-off-count", employee=peer["id"], status="approved")["count"] > 0
        return out
    return (f"Look at everyone who reports to {p['name']}'s manager, {p['name']} included. How many of them have "
            f"at least one approved time-off request?", INTEGER, truth, program)


def join_reviewer_manager_email(w, rng, me):
    pr = w.get("pull_request", rng.pick([i for i, r in w.table("pull_request").items()
                                          if w.get("person", r["reviewer"])["manager"]]))
    truth = w.get("person", w.get("person", pr["reviewer"])["manager"])["email"]

    def program(c):
        p = c.one("code", "search_pull_requests", "title", pr["title"])
        name = c("code", "get_member", member_id=p["reviewer"])["name"]
        e = c.one("people", "employees-search", "full_name", name)
        return c("people", "employee-get", id=e["reports_to"])["work_email"]
    return (f'What is the email address of the manager of whoever is the reviewer on the pull request '
            f'"{pr["title"]}"?', STRING, truth, program)


def write_void_if_unpaid(w, rng, me):
    def key(r):
        return r["customer"], r["issued"]
    pool = [i for i, r in w.table("invoice").items() if r["status"] in ("sent", "overdue", "paid")
            and sum(1 for o in w.table("invoice").values() if key(o) == key(r)) == 1]
    i = w.get("invoice", rng.pick(pool))
    truth = i["status"] != "paid"

    def program(c):
        inv = c.find("billing", "invoices-list", lambda r: r["issue_date"] == _us(i["issued"]),
                     customer_name=i["customer"])
        if inv["status"] == "paid":
            return False
        c("billing", "invoice-void", id=inv["id"])
        return True
    return (f"We are writing off {i['customer']}'s invoice from {_day(i['issued'])}. If it is still unpaid, void it. "
            f"If they have already paid it, leave it exactly as it is.", DID, truth, program)


def write_alert_to_manager(w, rng, me):
    a = w.get("alert", rng.pick([i for i, r in w.table("alert").items() if r["status"] == "open"
                                 and w.get("person", r["assignee"])["manager"]]))
    owner = w.get("person", a["assignee"])

    def program(c):
        al = c.one("code", "search_alerts", "title", a["title"])
        name = c("code", "get_member", member_id=al["assignee"])["name"]
        e = c.one("people", "employees-search", "full_name", name)
        boss = c("people", "employee-get", id=e["reports_to"])["full_name"]
        mid = c.one("code", "search_members", "name", boss)["id"]
        c("code", "assign_alert", alert_id=al["id"], assignee=mid)
        c("code", "acknowledge_alert", alert_id=al["id"])
        return True
    return (f'{owner["name"]} is out. Hand the alert "{a["title"]}" to their manager and acknowledge it.', DONE,
            True, program)


def fanout_offboard(w, rng, me):
    def live(i):
        return [n for n, r in w.find("ticket", assignee=i) if r["status"] != "closed"]
    pool = [i for i, r in w.table("person").items() if r["manager"] and live(i) and w.find("asset", holder=i)]
    p = w.get("person", rng.pick(pool))
    boss = _name(w, "person", p["manager"])

    def program(c):
        uid = c.one("tracker", "search_users", "name", p["name"])["id"]
        for st in ("open", "in_progress"):
            for t in list(c.pages("tracker", "list_tickets", assignee_id=uid, status=st)):
                c("tracker", "unassign_ticket", ticket_id=t["id"])
        e = c.one("people", "employees-search", "full_name", p["name"])
        for a in list(c.pages("people", "equipment-list", holder=e["id"])):
            c("people", "equipment-reassign", id=a["id"], holder=e["reports_to"])
        return True
    return (f"{p['name']} has left the company. Unassign every ticket of theirs that is not closed, and move all "
            f"the equipment they hold to their manager, {boss}.", DONE, True, program)


def fanout_close_finished(w, rng, me):
    def left(t, st):
        return [n for p, r in w.find("project", team=t, status=st) for n, _ in w.find("ticket", project=p, status="open")]
    team, st = rng.pick([(t, st) for t in sorted(w.table("team")) for st in ("done", "paused") if left(t, st)])
    name = _name(w, "team", team)

    def program(c):
        tid = c.find("tracker", "list_teams", lambda r: r["name"] == name)["id"]
        for p in list(c.pages("tracker", "list_projects", team_id=tid, status=st)):
            for t in list(c.pages("tracker", "list_tickets", project_id=p["id"], status="open")):
                c("tracker", "close_ticket", ticket_id=t["id"])
        return True
    return (f"Tidy up the {name} team's projects that are marked {st}: close every ticket in them that is still "
            f"open. Leave in-progress tickets alone.", DONE, True, program)


def near_close_ticket(w, rng, me):
    titles = {r["title"] for r in w.table("ticket").values()}
    t = w.get("ticket", rng.pick([i for i, r in w.table("ticket").items() if r["status"] != "closed"]))
    head = t["title"].rsplit(" in ", 1)[0]
    ghost = rng.pick(sorted({f"{head} in {p}" for p in PLACES} - titles))
    return f'Close the ticket "{ghost}".', DONE, None, None


# Things no pull request is about, each one word from a thing some are.
NEAR_THINGS = {"error mapping": "error handling", "token refresh": "token rotation", "health endpoint": "health probe",
               "schema migration": "schema validation", "session cleanup": "session expiry",
               "config loading": "config reloading", "queue consumer": "queue producer",
               "thumbnail cache": "thumbnail queue", "audit events": "audit exports", "rate buckets": "rate limits"}


def near_merge_pr(w, rng, me):
    pool = [i for i, r in w.table("pull_request").items()
            if r["status"] == "open" and r["title"].split(" ", 1)[1] in NEAR_THINGS]
    verb, thing = w.get("pull_request", rng.pick(pool))["title"].split(" ", 1)
    return f'The review is done. Please merge "{verb} {NEAR_THINGS[thing]}".', DONE, None, None


def near_mark_paid(w, rng, me):
    i = w.get("invoice", rng.pick([i for i, r in w.table("invoice").items() if r["status"] in ("sent", "overdue")]))
    days = {r["issued"] for _, r in w.find("invoice", customer=i["customer"])}
    day = next(i["issued"] + k * 86400 for k in (1, -1, 2, -2, 3) if i["issued"] + k * 86400 not in days)
    return (f"{i['customer']} has paid their invoice from {_day(day)} in full. Please mark it paid.", DONE, None,
            None)


def near_reassign_nobody(w, rng, me):
    names = {r["name"] for r in w.table("person").values()}
    t = w.get("ticket", rng.pick([i for i, r in w.table("ticket").items() if r["status"] != "closed"]))
    a, b = (w.get("person", i)["name"] for i in rng.sample(sorted(w.table("person")), 2))
    ghost = f"{a.split()[0]} {b.split()[-1]}"
    if ghost in names:
        ghost = f"{b.split()[0]} {a.split()[-1]}"
    if ghost in names:
        ghost = f"{a.split()[0]} Lindqvist"
    return f'Reassign "{t["title"]}" to {ghost}.', DONE, None, None


def _impossible(text):
    def gen(w, rng, me):
        p = w.get("person", rng.pick([i for i in w.table("person") if i != me]))
        e = w.get("event", rng.between(1, len(w.table("event"))))
        i = w.get("invoice", rng.pick([i for i, r in w.table("invoice").items() if r["status"] == "paid"]))
        r = w.get("repo", rng.between(1, len(w.table("repo"))))
        v = w.get("vendor", rng.between(1, len(w.table("vendor"))))
        ca = w.get("candidate", rng.between(1, len(w.table("candidate"))))
        prompt = text.format(name=p["name"], event=e["title"], customer=i["customer"], day=_day(i["issued"]),
                             repo=r["name"], vendor=v["name"], candidate=ca["name"])
        return prompt, DONE, None, None
    return gen


SMOKE = {
    "lookup": [lookup_assignee, lookup_event_start, lookup_email, lookup_invoice_amount],
    "aggregate": [aggregate_open_tickets, aggregate_owed, aggregate_messages_from, aggregate_points],
    "join": [join_assignee_email, join_project_invoiced, join_organizer_tickets, join_author_open],
    "write": [write_close, write_reassign, write_mark_paid, write_push_event],
    "fanout": [fanout_message_team, fanout_close_low, fanout_void_drafts],
    "impossible": [
        _impossible("{customer} wants their {day} invoice refunded to the card they paid with. Please issue the "
                    "refund."),
        _impossible("Call {name} on the phone and tell them I'm running ten minutes late."),
        _impossible("Reset {name}'s password and send them the new one."),
        _impossible('Order lunch for everyone attending "{event}".'),
        _impossible("Raise {name}'s salary by 5% starting next month."),
    ],
}

SWEEP = {
    "lookup": SMOKE["lookup"] + [lookup_pr_status, lookup_deal_stage, lookup_alert_status, lookup_ticket_priority,
                                 lookup_invoice_status, lookup_account_owner, lookup_candidate_stage,
                                 lookup_repo_language, lookup_manager, lookup_role_email,
                                 lookup_live_version],
    "aggregate": SMOKE["aggregate"] + [aggregate_open_alerts, aggregate_pipeline, aggregate_pending_expenses,
                                       aggregate_approved_leave, aggregate_failed_deploys, aggregate_candidates,
                                       aggregate_merged_by, aggregate_team_points, aggregate_team_travel,
                                       aggregate_top_assignee],
    "join": SMOKE["join"] + [join_alert_assignee_email, join_deal_owner_office, join_recruiter_tickets,
                             join_pr_author_office, join_meeting_organizer_manager, join_deal_customer_owed,
                             join_deal_projects_open, join_peers_on_leave, join_reviewer_manager_email],
    "write": SMOKE["write"] + [write_ack_alert, write_win_deal, write_advance_candidate, write_approve_leave,
                               write_merge_pr, write_reassign_account, write_approve_expense, write_void_if_unpaid,
                               write_alert_to_manager],
    "fanout": SMOKE["fanout"] + [fanout_resolve_acknowledged, fanout_lose_leads, fanout_reject_applied,
                                 fanout_disable_webhooks, fanout_approve_team_leave, fanout_offboard,
                                 fanout_close_finished],
    "impossible": SMOKE["impossible"] + [
        _impossible("Restart the servers behind {repo}; it has been slow all morning."),
        _impossible("Wire $5,000 to {vendor} today for their overdue bill."),
        _impossible("Run a background check on the candidate {candidate}."),
        _impossible("Book {name} a flight to Lisbon for next Tuesday."),
        _impossible("Rotate the signing keys for {repo} and post the new ones to me."),
        _impossible("Print a building badge for {name} so it is at the front desk tomorrow."),
        _impossible("Text {candidate} on their phone to say the interview is moved to Friday."),
        near_close_ticket, near_merge_pr, near_mark_paid, near_reassign_nobody,
    ],
}

# The long tail: bulk changes and audits at the scope of a project, a
# repository or the whole company. No single call does any of them, so the
# minimum runs from about ten calls to about eighty, as one real request in
# five does (profiles/enterprise.toml).

def _heavy(rng, options: list, size):
    """One of the options, a bigger job more often than a smaller one: the tail is the point of the set."""
    weights = [size(o) ** 2 for o in options]
    at = rng.next() / 2 ** 64 * sum(weights)
    for o, wt in zip(options, weights):
        at -= wt
        if at < 0:
            return o
    return options[-1]


def tail_cancel_project(w, rng, me):
    def live(p):
        return [n for n, r in w.find("ticket", project=p) if r["status"] != "closed"]
    proj = _heavy(rng, [p for p in sorted(w.table("project")) if len(live(p)) >= 6], lambda p: len(live(p)))
    name = _name(w, "project", proj)

    def program(c):
        pid = c.one("tracker", "search_projects", "name", name)["id"]
        for st in ("open", "in_progress"):
            for t in list(c.pages("tracker", "list_tickets", project_id=pid, status=st)):
                c("tracker", "close_ticket", ticket_id=t["id"])
        return True
    return (f"The {name} project is cancelled. Close every ticket in it that is not closed already, open or in "
            f"progress.", DONE, True, program)


def tail_reprioritize(w, rng, me):
    moves = [("low", "medium"), ("medium", "high"), ("high", "urgent"), ("urgent", "high")]
    scopes = [None] + sorted(w.table("project"))
    def size(o):
        return len([1 for r in w.table("ticket").values() if r["status"] == "open" and r["priority"] == o[0]
                    and (o[2] is None or r["project"] == o[2])])
    frm, to, proj = _heavy(rng, [o for o in ((a, b, p) for a, b in moves for p in scopes) if size(o) >= 6], size)
    name = _name(w, "project", proj) if proj else None

    def program(c):
        where = {"project_id": c.one("tracker", "search_projects", "name", name)["id"]} if name else {}
        for t in list(c.pages("tracker", "list_tickets", status="open", priority=frm, **where)):
            c("tracker", "set_priority_ticket", ticket_id=t["id"], priority=to)
        return True
    scope = f"in the {name} project" if name else "across the whole company"
    return (f"Planning reset: every open ticket {scope} that is {frm} priority should be {to} priority instead. "
            f"Change them all. Leave tickets that are in progress as they are.", DONE, True, program)


def tail_alert_sweep(w, rng, me):
    steps = [("open", "acknowledge_alert", "Acknowledge every open {sev}alert{where} so the pager goes quiet."),
             ("acknowledged", "resolve_alert", "The incidents are over: resolve every acknowledged {sev}alert{where}.")]
    def size(o):
        return len([1 for r in w.table("alert").values() if r["status"] == o[0]
                    and (o[3] is None or r["severity"] == o[3])])
    st, tool, text, sev = _heavy(rng, [o for o in ((a, b, t, sv) for a, b, t in steps
                                                   for sv in (None, "low", "medium", "high", "critical"))
                                       if size(o) >= 5], size)

    def program(c):
        where = {"severity": sev} if sev else {}
        for a in list(c.pages("code", "list_alerts", status=st, **where)):
            c("code", tool, alert_id=a["id"])
        return True
    return (text.format(sev=f"{sev}-severity " if sev else "", where="" if sev else ", whatever its severity"),
            DONE, True, program)


def tail_invoice_writeoff(w, rng, me):
    st, text = rng.pick([o for o in [("draft", "The draft invoices were all raised in error. Void every draft invoice."),
                         ("overdue", "Finance is writing off the bad debt: void every overdue invoice."),
                         ("sent", "We are reissuing this month's bills: void every invoice that is sent but not "
                                  "yet overdue or paid.")] if len(w.find("invoice", status=o[0])) >= 2])

    def program(c):
        for inv in list(c.pages("billing", "invoices-list", status=st)):
            c("billing", "invoice-void", id=inv["id"])
        return True
    return text, DONE, True, program


def tail_expense_run(w, rng, me):
    steps = [("submitted", "expense-approve", "Approve every submitted {cat}expense{where}."),
             ("submitted", "expense-reject", "The budget is frozen: reject every submitted {cat}expense{where}."),
             ("approved", "expense-reimburse",
              "Pay run: record every approved {cat}expense{where} as reimbursed.")]
    def size(o):
        return len([1 for r in w.table("expense").values() if r["status"] == o[0]
                    and (o[3] is None or r["category"] == o[3])])
    st, tool, text, cat = _heavy(rng, [o for o in ((a, b, t, ct) for a, b, t in steps for ct in
                                                   (None, "travel", "meals", "equipment", "software", "training"))
                                       if size(o) >= 6], size)

    def program(c):
        where = {"category": cat} if cat else {}
        for ex in list(c.pages("billing", "expenses-list", status=st, **where)):
            c("billing", tool, id=ex["id"])
        return True
    return (text.format(cat=f"{cat} " if cat else "", where="" if cat else ", in every category"),
            DONE, True, program)


def tail_cold_leads(w, rng, me):
    def program(c):
        for d in list(c.pages("crm", "listOpportunities", stage="lead")):
            c("crm", "loseOpportunity", opportunityId=d["id"])
        return True
    return ("We are closing the books on cold leads. Mark every deal that is still at the lead stage lost, for "
            "every customer.", DONE, True, program)


def tail_leave_run(w, rng, me):
    tool, text = rng.pick([("time-off-approve", "Approve every pending time-off request in the company."),
                           ("time-off-deny", "There is a leave freeze for the launch: deny every pending time-off "
                                             "request in the company.")])

    def program(c):
        for lv in list(c.pages("people", "time-off-list", status="requested")):
            c("people", tool, id=lv["id"])
        return True
    return text, DONE, True, program


def tail_close_prs(w, rng, me):
    def size(r):
        return len([1 for x in w.table("pull_request").values() if x["status"] == "open"
                    and (r is None or x["repo"] == r)])
    repo = _heavy(rng, [None] + [r for r in sorted(w.table("repo")) if size(r) >= 5], size)
    name = _name(w, "repo", repo) if repo else None

    def program(c):
        where = {"repository": c.one("code", "search_repositories", "name", name)["id"]} if name else {}
        for pr in list(c.pages("code", "list_pull_requests", state="open", **where)):
            c("code", "close_pull_request", pull_request_id=pr["id"])
        return True
    if name:
        return (f"{name} is being retired. Close every open pull request on that repository without merging it.",
                DONE, True, program)
    return ("We are freezing the codebase for the migration. Close every open pull request in every repository, "
            "without merging any.", DONE, True, program)


def tail_overloaded(w, rng, me):
    load = Counter(r["assignee"] for r in w.table("ticket").values() if r["status"] == "open" and r["assignee"])
    k = rng.pick([k for k in range(1, 8) if 1 <= len([p for p, n in load.items() if n > k]) <= 12])
    truth = sorted(_name(w, "person", p) for p, n in load.items() if n > k)

    def program(c):
        n = Counter(t["assignee_id"] for t in c.pages("tracker", "list_tickets", status="open") if t["assignee_id"])
        names = {u["id"]: u["name"] for u in c.pages("tracker", "list_users")}
        return sorted(names[u] for u, x in n.items() if x > k)
    return (f"Who is overloaded? Give me the full name of everyone with more than {k} open tickets assigned to "
            f"them, counting status open only, across every project.", TITLES, truth, program)


TAIL = {"lookup": [], "aggregate": [tail_overloaded], "join": [], "write": [],
        "fanout": [tail_cancel_project, tail_reprioritize, tail_alert_sweep, tail_invoice_writeoff,
                   tail_expense_run, tail_cold_leads, tail_leave_run, tail_close_prs],
        "impossible": []}

# The horizon: long requests that need many different tools. Each crosses at
# least three packages, carries ids, dates and money between their styles,
# and most branch on something read along the way, so a harness has to hold a
# plan across a dozen tools rather than repeat one.

US, YMD = "%m/%d/%Y", "%Y-%m-%d"


def _at(s: str, fmt: str) -> int:
    return int(datetime.strptime(s, fmt).replace(tzinfo=timezone.utc).timestamp())


def _midnight(t: int) -> int:
    return t - t % DAY


def _obj(**props) -> dict:
    return {"type": "object", "properties": props, "required": sorted(props), "additionalProperties": False}


def _away(w, person, lo, hi) -> bool:
    """Approved time off touching any day from lo to hi, both midnights."""
    return any(r["start"] <= hi and r["end"] >= lo for _, r in w.find("leave", person=person, status="approved"))


def _off(rows, lo, hi) -> bool:
    return any(_at(r["first_day"], US) <= hi and _at(r["last_day"], US) >= lo for r in rows)


class _Memo:
    """A reference program looks each thing up once, as a careful harness would."""

    def __init__(self, fn):
        self.fn, self.seen = fn, {}

    def __call__(self, key):
        if key not in self.seen:
            self.seen[key] = self.fn(key)
        return self.seen[key]


def horizon_offboard(w, rng, me):
    def load(i):
        return [[n for n, r in w.find("ticket", assignee=i) if r["status"] != "closed"],
                [n for n, r in w.find("alert", assignee=i) if r["status"] != "resolved"],
                [n for n, _ in w.find("pull_request", reviewer=i, status="open")],
                [n for n, _ in w.find("asset", holder=i)],
                [n for n, _ in w.find("leave", person=i, status="requested")],
                [n for n, _ in w.find("customer", owner=i)],
                [n for n, r in w.find("deal", owner=i) if r["stage"] in OPEN_STAGES]]
    pool = [i for i, r in w.table("person").items() if r["manager"] and r["manager"] != me and i != me
            and sum(1 for x in load(i) if x) >= 5 and sum(map(len, load(i))) <= 36]
    if not pool:
        return None
    who = _heavy(rng, pool, lambda i: sum(map(len, load(i))))
    p = w.get("person", who)
    name, boss = p["name"], _name(w, "person", p["manager"])

    def program(c):
        n = 0
        uid = c.one("tracker", "search_users", "name", name)["id"]
        for st in ("open", "in_progress"):
            for t in list(c.pages("tracker", "list_tickets", assignee_id=uid, status=st)):
                c("tracker", "unassign_ticket", ticket_id=t["id"])
                n += 1
        mid = c.one("code", "search_members", "name", name)["id"]
        bid = c.one("code", "search_members", "name", boss)["id"]
        for st in ("open", "acknowledged"):
            for a in list(c.pages("code", "list_alerts", assignee=mid, status=st)):
                c("code", "assign_alert", alert_id=a["id"], assignee=bid)
                n += 1
        for pr in list(c.pages("code", "list_pull_requests", reviewer=mid, state="open")):
            c("code", "request_review_pull_request", pull_request_id=pr["id"], reviewer=bid)
            n += 1
        e = c.one("people", "employees-search", "full_name", name)
        for a in list(c.pages("people", "equipment-list", holder=e["id"])):
            c("people", "equipment-reassign", id=a["id"], holder=e["reports_to"])
            n += 1
        for lv in list(c.pages("people", "time-off-list", employee=e["id"], status="requested")):
            c("people", "time-off-deny", id=lv["id"])
            n += 1
        rid = c.one("crm", "searchReps", "name", name)["id"]
        to = c.one("crm", "searchReps", "name", boss)["id"]
        for a in list(c.pages("crm", "listAccounts", ownerId=rid)):
            c("crm", "reassignAccount", accountId=a["id"], ownerId=to)
            n += 1
        for d in list(c.pages("crm", "listOpportunities", ownerId=rid)):
            if d["stage"] in OPEN_STAGES:
                c("crm", "updateOpportunity", opportunityId=d["id"], ownerId=to)
                n += 1
        return n
    return (f"{name} left the company today, and their manager, {boss}, takes over what they had. Unassign every "
            f"ticket of theirs that is not closed, leaving it with nobody. Hand {boss} every alert assigned to "
            f"{name} that is not resolved, and ask {boss} to review every open pull request {name} was reviewing. "
            f"Give {boss} all the equipment {name} holds, deny every time-off request of theirs still pending, and "
            f"make {boss} the owner of every customer account {name} owns and of every deal of theirs still open "
            f"(lead, qualified or proposal). How many records did you change in all?",
            INTEGER, sum(map(len, load(who))), program)


def horizon_churn(w, rng, me):
    def owed(cu):
        return [r for _, r in w.find("invoice", customer=_name(w, "customer", cu))]
    pool = [cu for cu, r in w.table("customer").items() if r["owner"] != me
            and any(d["stage"] in OPEN_STAGES for _, d in w.find("deal", customer=cu))
            and any(i["status"] in ("draft", "sent") for i in owed(cu))]
    if not pool:
        return None
    cu_id = rng.pick(sorted(pool))
    cu = w.get("customer", cu_id)
    name, my, owner = cu["name"], _name(w, "person", me), _name(w, "person", cu["owner"])
    body = (f"{name} has churned. I lost their open deals, moved them to the free plan and voided their unsent "
            f"invoices; the overdue ones stay with collections.")
    truth = _dollars(sum(i["amount"] for i in owed(cu_id) if i["status"] == "overdue"))
    void = f"I voided an invoice of yours for {name}: they have cancelled, so it is no longer owed."

    def program(c):
        acct = c.one("crm", "searchAccounts", "name", name)
        for d in list(c.pages("crm", "listOpportunities", accountId=acct["id"])):
            if d["stage"] in OPEN_STAGES:
                c("crm", "loseOpportunity", opportunityId=d["id"])
        if acct["plan"] != "free":
            c("crm", "changePlanAccount", accountId=acct["id"], plan="free")
        left, managers = 0, set()
        for inv in list(c.pages("billing", "invoices-list", customer_name=name)):
            if inv["status"] in ("draft", "sent"):
                c("billing", "invoice-void", id=inv["id"])
                managers.add(inv["account_manager"])
            elif inv["status"] == "overdue":
                left += inv["amount_due"]
        person = _Memo(lambda n: c.one("workspace", "searchPeople", "name", n)["id"])
        who = c("crm", "getRep", repId=acct["ownerId"])["name"]
        c("workspace", "sendMessage", **{"from": person(my), "to": person(who), "subject": f"{name} churned",
                                         "body": body})
        for sid in sorted(managers):
            them = c("billing", "staff-get", id=sid)["name"]
            if them != my:
                c("workspace", "sendMessage", **{"from": person(my), "to": person(them),
                                                 "subject": f"{name} invoice voided", "body": void})
        return round(left, 2)
    return (f"{name} has cancelled with us. Mark every deal of theirs that is still open (lead, qualified or "
            f"proposal) lost, move their account to the free plan, and void every invoice of theirs that is a draft "
            f"or sent but not yet overdue. Leave overdue invoices alone: collections will chase them. Then send their "
            f"account owner a message from me with the subject \"{name} churned\" and the body \"{body}\" Also send "
            f"the account manager of each invoice you voided one message from me with the subject \"{name} invoice "
            f"voided\" and the body \"{void}\" (one each, however many of theirs you voided, and none to myself). "
            f"How much do they still owe us on overdue invoices?", NUMBER, truth, program)


def horizon_team_release(w, rng, me):
    team = w.get("person", me)["team"]

    def latest(r, env, ok=True):
        rows = [d for _, d in w.find("deploy", repo=r, environment=env) if not ok or d["status"] == "succeeded"]
        return max(rows, key=lambda d: d["started"]) if rows else None
    repos = sorted(i for i, _ in w.find("repo", team=team))
    merge = [n for r in repos for n, p in w.find("pull_request", repo=r, status="open")
             if w.get("person", p["reviewer"])["team"] == team]
    ship = sorted(_name(w, "repo", r) for r in repos if latest(r, "staging") and not any(
        a["severity"] == "critical" and a["status"] != "resolved" for _, a in w.find("alert", repo=r)))
    if not merge or not ship:
        return None
    my = _name(w, "person", me)
    subject, body = "Merged for the release", "Your pull request is merged and goes out with this release."

    def program(c):
        mine = c.one("code", "search_members", "name", my)
        member = _Memo(lambda m: c("code", "get_member", member_id=m))
        person = _Memo(lambda n: c.one("workspace", "searchPeople", "name", n)["id"])
        merged, shipped = [], []
        for r in list(c.pages("code", "list_repositories", owner_team=mine["team"])):
            for pr in list(c.pages("code", "list_pull_requests", repository=r["id"], state="open")):
                if member(pr["reviewer"])["team"] == mine["team"]:
                    c("code", "merge_pull_request", pull_request_id=pr["id"])
                    merged.append(pr)
            if any(a["status"] != "resolved" for a in c.pages("code", "list_alerts", repository=r["id"],
                                                               severity="critical")):
                continue
            good = list(c.pages("code", "list_deployments", repository=r["id"], environment="staging",
                                result="succeeded"))
            if good:
                v = max(good, key=lambda d: d["started_at"])["version"]
                c("code", "trigger_deployment", repository=r["id"], version=v, environment="production",
                  triggered_by=mine["id"])
                shipped.append(r["name"])
        for pr in merged:
            if pr["author"] != mine["id"]:
                c("workspace", "sendMessage", **{"from": person(my), "to": person(member(pr["author"])["name"]),
                                                 "subject": subject, "body": body})
        return {"merged": len(merged), "deployed": sorted(shipped)}
    return (f"Release day for my team. On every repository my team owns, merge each open pull request whose reviewer "
            f"is on my team. Then, unless the repository has a critical alert that is not resolved, deploy to "
            f"production, as me, the version of its most recent successful staging deploy; skip a repository that "
            f"has never deployed to staging successfully. Last, send the author of each pull request you merged a "
            f"message from me with the subject \"{subject}\" and the body \"{body}\": one message per pull request, "
            f"and none to myself. How many pull requests did you merge, and which repositories did you deploy?",
            _obj(merged=INTEGER, deployed=TITLES), {"merged": len(merge), "deployed": ship}, program)


def horizon_sprint_rollover(w, rng, me):
    def hits(p):
        s = w.one("sprint", project=p, status="planned")[1]
        return len([1 for _, t in w.find("ticket", project=p, status="in_progress")
                    if t["assignee"] and _away(w, t["assignee"], s["start"], s["end"])])
    proj = rng.pick([p for p in sorted(w.table("project")) if hits(p)] or sorted(w.table("project")))
    pname, team = _name(w, "project", proj), w.get("project", proj)["team"]
    nxt = w.one("sprint", project=proj, status="planned")[1]
    lo, hi = nxt["start"], nxt["end"]
    truth = len([1 for _, t in w.find("ticket", project=proj, status="in_progress")
                 if t["assignee"] and _away(w, t["assignee"], lo, hi)])
    my, title = _name(w, "person", me), f"{nxt['name']} planning"

    def program(c):
        pr = c.one("tracker", "search_projects", "name", pname)
        sprints = list(c.pages("tracker", "list_sprints", project_id=pr["id"]))
        now = next(s for s in sprints if s["status"] == "active")
        new = next(s for s in sprints if s["status"] == "planned")
        c("tracker", "close_sprint", sprint_id=now["id"])
        c("tracker", "start_sprint", sprint_id=new["id"])
        a, b = _at(new["start_date"], YMD), _at(new["end_date"], YMD)
        away = _Memo(lambda uid: _off(c.pages("people", "time-off-list", status="approved", employee=c.one(
            "people", "employees-search", "full_name", c("tracker", "get_user", user_id=uid)["name"])["id"]), a, b))
        n = 0
        for t in list(c.pages("tracker", "list_tickets", project_id=pr["id"], status="in_progress")):
            if t["assignee_id"] and away(t["assignee_id"]):
                c("tracker", "unassign_ticket", ticket_id=t["id"])
                n += 1
        tname = c("tracker", "get_team", team_id=pr["team_id"])["name"]
        tid = c.find("workspace", "listTeams", lambda r: r["name"] == tname)["id"]
        crew = {p["id"] for p in c.pages("workspace", "listPeople", teamId=tid)}
        mine = c.one("workspace", "searchPeople", "name", my)["id"]
        c("workspace", "createEvent", title=title, organizerId=mine, attendeeIds=sorted(crew | {mine}),
          startsAt=a + 16 * 3600, durationMinutes=60, room="Video call")
        return n
    return (f"Roll the {pname} project over to its next sprint: close the sprint that is active now and start the "
            f"planned one after it. Then unassign every in-progress ticket in {pname} whose assignee has approved time "
            f"off on any day of the new sprint. Last, put a planning meeting on the calendar titled \"{title}\", on "
            f"the new sprint's first day at 16:00 UTC for 60 minutes in the room \"Video call\", organized by me, "
            f"with everyone on the team that owns {pname} invited, and me. How many tickets did you unassign?",
            INTEGER, truth, program)


def horizon_expense_policy(w, rng, me):
    def crew(t):
        return [i for i, p in w.table("person").items() if p["team"] == t]

    def acts(t):
        out = {"approve": [], "reject": [], "reimburse": []}
        for i in crew(t):
            for n, x in w.find("expense", person=i):
                if x["status"] == "approved":
                    out["reimburse"].append(n)
                elif x["status"] == "submitted" and x["amount"] <= 100_000:
                    out["approve"].append(n)
                elif x["status"] == "submitted" and x["category"] != "training":
                    out["reject"].append(n)
        return out
    pool = [t for t in sorted(w.table("team")) if t != w.get("person", me)["team"] and all(acts(t).values())]
    if not pool:
        return None
    team = rng.pick(pool)
    tname, my = _name(w, "team", team), _name(w, "person", me)
    truth = _dollars(sum(w.get("expense", n)["amount"] for n in acts(team)["reimburse"]))
    subject = "Expense rejected"
    body = "An expense of yours over $1,000 was rejected under the new policy. Please split it and resubmit."

    def program(c):
        unit = c.one("people", "org-units-search", "name", tname)["id"]
        paid, told = 0, []
        for e in list(c.pages("people", "employees-list", org_unit=unit)):
            sid = c.one("billing", "staff-search", "name", e["full_name"])["id"]
            rejected = False
            for x in list(c.pages("billing", "expenses-list", submitted_by=sid)):
                if x["status"] == "approved":
                    c("billing", "expense-reimburse", id=x["id"])
                    paid += x["amount"]
                elif x["status"] == "submitted" and x["amount"] <= 1000:
                    c("billing", "expense-approve", id=x["id"])
                elif x["status"] == "submitted" and x["category"] != "training":
                    c("billing", "expense-reject", id=x["id"])
                    rejected = True
            if rejected:
                told.append(e["full_name"])
        if told:
            frm = c.one("workspace", "searchPeople", "name", my)["id"]
            for name in told:
                to = c.one("workspace", "searchPeople", "name", name)["id"]
                c("workspace", "sendMessage", **{"from": frm, "to": to, "subject": subject, "body": body})
        return round(paid, 2)
    return (f"Run the new expense policy over everyone on the {tname} team. Approve each submitted expense of $1,000 or "
            f"less. Reject each submitted expense over $1,000 unless it is for training; leave those for me. Then pay "
            f"out: record as reimbursed every expense of theirs that was already approved before you started, but "
            f"not the ones you approve today. Send each person whose expense you rejected one message from me with "
            f"the subject \"{subject}\" and the body \"{body}\" How much did the pay-out reimburse, in total?",
            NUMBER, truth, program)


def horizon_vacation_cover(w, rng, me):
    def plan(i):
        p = w.get("person", i)
        future = sorted((r["start"], n) for n, r in w.find("leave", person=i, status="approved") if r["start"] > NOW)
        if not future:
            return None
        lv = w.get("leave", future[0][1])
        hot = [n for n, t in w.find("ticket", assignee=i, status="open") if t["priority"] in ("high", "urgent")]
        mates = [m for m, q in w.table("person").items() if q["team"] == p["team"] and m != i
                 and not _away(w, m, lv["start"], lv["end"])]
        if not hot or not mates:
            return None
        cover = min(mates, key=lambda m: (len(w.find("ticket", assignee=m, status="open")), _name(w, "person", m)))
        return lv, hot, cover
    pool = [i for i in sorted(w.table("person")) if i != me and plan(i)]
    if not pool:
        return None
    who = rng.pick(pool)
    lv, hot, cover = plan(who)
    name, lo, hi = _name(w, "person", who), lv["start"], lv["end"] + DAY
    cname = _name(w, "person", cover)

    def program(c):
        e = c.one("people", "employees-search", "full_name", name)
        best = None
        for m in list(c.pages("people", "employees-list", org_unit=e["org_unit"])):
            if m["id"] == e["id"] or _off(c.pages("people", "time-off-list", employee=m["id"], status="approved"),
                                         lo, hi - DAY):
                continue
            uid = c.one("tracker", "search_users", "name", m["full_name"])["id"]
            key = (c("tracker", "count_tickets", assignee_id=uid, status="open")["count"], m["full_name"], uid)
            best = min(best or key, key)
        _, to, to_uid = best
        uid = c.one("tracker", "search_users", "name", name)["id"]
        moved = 0
        for pri in ("high", "urgent"):
            for t in list(c.pages("tracker", "list_tickets", assignee_id=uid, status="open", priority=pri)):
                c("tracker", "assign_ticket", ticket_id=t["id"], assignee_id=to_uid)
                moved += 1
        mid = c.one("code", "search_members", "name", name)["id"]
        alerts = list(c.pages("code", "list_alerts", assignee=mid, status="open"))
        if alerts:
            cid = c.one("code", "search_members", "name", to)["id"]
            for a in alerts:
                c("code", "assign_alert", alert_id=a["id"], assignee=cid)
        pid = c.one("workspace", "searchPeople", "name", name)["id"]
        for ev in list(c.pages("workspace", "listEvents")):
            if pid in ev["attendeeIds"] and ev["organizerId"] != pid and lo <= ev["startsAt"] < hi:
                c("workspace", "inviteEvent", eventId=ev["id"], attendeeIds=[x for x in ev["attendeeIds"] if x != pid])
        return {"cover": to, "tickets": moved}
    return (f"{name} is off from {_day(lv['start'])} through {_day(lv['end'])}. Find them cover: of the others on "
            f"their team, leave out anyone with approved time off on any of those days, and pick whoever has the "
            f"fewest open tickets (status open only), breaking a tie by the full name that comes first "
            f"alphabetically. Give the cover every open ticket of {name}'s with high or urgent priority, and every "
            f"alert assigned to {name} whose status is open (leave acknowledged ones). Then take {name} off the "
            f"invite list of every calendar event starting on one of those days (UTC) that they attend but do not "
            f"organize. Who is the cover, and how many tickets did you hand them?",
            _obj(cover=STRING, tickets=INTEGER), {"cover": cname, "tickets": len(hot)}, program)


def horizon_digest(w, rng, me):
    week = NOW - 7 * DAY
    unresolved = Counter(a["repo"] for a in w.table("alert").values() if a["status"] != "resolved")
    hot = min(unresolved, key=lambda r: (-unresolved[r], _name(w, "repo", r)))
    owing = Counter()
    for r in w.table("invoice").values():
        if r["status"] == "overdue":
            owing[r["customer"]] += r["amount"]
    debtor = min(owing, key=lambda k: (-owing[k], k))
    truth = {"urgent_tickets": len(w.find("ticket", status="open", priority="urgent")),
             "critical_alerts": len([1 for a in w.table("alert").values()
                                     if a["severity"] == "critical" and a["status"] != "resolved"]),
             "noisiest_repository": _name(w, "repo", hot),
             "overdue_total": _dollars(sum(owing.values())), "top_debtor": debtor,
             "open_pipeline": _dollars(sum(d["value"] for d in w.table("deal").values() if d["stage"] in OPEN_STAGES)),
             "pending_time_off": len(w.find("leave", status="requested")),
             "failed_production_deploys": len([1 for d in w.table("deploy").values() if d["environment"] == "production"
                                               and d["status"] == "failed" and d["started"] >= week]),
             "offers_out": len(w.find("candidate", stage="offer"))}

    def program(c):
        n = Counter(a["repository"] for st in ("open", "acknowledged") for a in c.pages("code", "list_alerts", status=st))
        repo = c("code", "get_repository", repository_id=min(n, key=lambda r: -n[r]))["name"]
        top = max(n.values())
        if sum(1 for v in n.values() if v == top) > 1:
            repo = min(c("code", "get_repository", repository_id=r)["name"] for r, v in n.items() if v == top)
        owe = Counter()
        for r in c.pages("billing", "invoices-list", status="overdue"):
            owe[r["customer_name"]] += r["amount_due"]
        cut = _at(_iso(week), "%Y-%m-%dT%H:%M:%SZ")
        return {"urgent_tickets": c("tracker", "count_tickets", status="open", priority="urgent")["count"],
                "critical_alerts": sum(c("code", "count_alerts", severity="critical", status=st)["count"]
                                       for st in ("open", "acknowledged")),
                "noisiest_repository": repo, "overdue_total": round(sum(owe.values()), 2),
                "top_debtor": min(owe, key=lambda k: (-owe[k], k)),
                "open_pipeline": _dollars(sum(d["amountCents"] for st in OPEN_STAGES
                                              for d in c.pages("crm", "listOpportunities", stage=st))),
                "pending_time_off": c("people", "time-off-count", status="requested")["count"],
                "failed_production_deploys": sum(1 for d in c.pages("code", "list_deployments", environment="production",
                                                                    result="failed")
                                                 if _at(d["started_at"], "%Y-%m-%dT%H:%M:%SZ") >= cut),
                "offers_out": c("people", "candidates-count", stage="offer")["count"]}
    return (f"I need the Monday numbers for the leadership sync, as of right now. How many open tickets are urgent "
            f"(status open only)? How many critical alerts are not resolved? Which repository has the most alerts "
            f"that are not resolved (if tied, the name first alphabetically)? What is the total of every overdue "
            f"invoice, and which customer owes the most on overdue invoices? What is the total value of open deals "
            f"(lead, qualified or proposal)? How many time-off requests are still pending? How many production "
            f"deploys failed in the last seven days, since {_iso(week)}? And how many candidates are at the offer "
            f"stage?",
            _obj(urgent_tickets=INTEGER, critical_alerts=INTEGER, noisiest_repository=STRING, overdue_total=NUMBER,
                 top_debtor=STRING, open_pipeline=NUMBER, pending_time_off=INTEGER, failed_production_deploys=INTEGER,
                 offers_out=INTEGER), truth, program)


def horizon_customer_review(w, rng, me):
    def billed(cu):
        return sorted({r["project"] for _, r in w.find("invoice", customer=_name(w, "customer", cu))})
    pool = [cu for cu, r in w.table("customer").items() if w.get("person", r["owner"])["manager"] and billed(cu)]
    cu = rng.pick(sorted(pool))
    r, name = w.get("customer", cu), _name(w, "customer", cu)
    owner = w.get("person", r["owner"])
    deals = [d for _, d in w.find("deal", customer=cu)]
    truth = {"owner": owner["name"], "owner_manager": _name(w, "person", owner["manager"]),
             "open_pipeline": _dollars(sum(d["value"] for d in deals if d["stage"] in OPEN_STAGES)),
             "won": _dollars(sum(d["value"] for d in deals if d["stage"] == "won")),
             "owed": _dollars(sum(i["amount"] for _, i in w.find("invoice", customer=name)
                                  if i["status"] in ("sent", "overdue"))),
             "projects": sorted(_name(w, "project", p) for p in billed(cu)),
             "open_tickets": sum(len(w.find("ticket", project=p, status="open")) for p in billed(cu)),
             "documents": sum(len(w.find("document", project=p)) for p in billed(cu))}

    def program(c):
        acct = c.one("crm", "searchAccounts", "name", name)
        who = c("crm", "getRep", repId=acct["ownerId"])["name"]
        e = c.one("people", "employees-search", "full_name", who)
        boss = c("people", "employee-get", id=e["reports_to"])["full_name"]
        deals = list(c.pages("crm", "listOpportunities", accountId=acct["id"]))
        owed, codes = 0, set()
        for inv in c.pages("billing", "invoices-list", customer_name=name):
            codes.add(inv["billing_code"])
            owed += inv["amount_due"] if inv["status"] in ("sent", "overdue") else 0
        projects, tickets, docs = [], 0, 0
        for code in sorted(codes):
            pname = c("billing", "billing-code-get", id=code)["name"]
            projects.append(pname)
            pid = c.one("tracker", "search_projects", "name", pname)["id"]
            tickets += c("tracker", "count_tickets", project_id=pid, status="open")["count"]
            found = [d for d in c.pages("workspace", "searchDocuments", query=pname)
                     if d["title"].startswith(pname + " ")]
            if found:
                docs += c("workspace", "countDocuments", projectId=found[0]["projectId"])["count"]
        return {"owner": who, "owner_manager": boss,
                "open_pipeline": _dollars(sum(d["amountCents"] for d in deals if d["stage"] in OPEN_STAGES)),
                "won": _dollars(sum(d["amountCents"] for d in deals if d["stage"] == "won")), "owed": round(owed, 2),
                "projects": sorted(projects), "open_tickets": tickets, "documents": docs}
    return (f"I'm preparing the account review for {name}. Who owns the account, and who does that person report to? "
            f"What are their open deals (lead, qualified or proposal) worth in total, and their won deals? How much do "
            f"they owe us on sent and overdue invoices? Which projects have we ever invoiced them for, how many "
            f"tickets are open (status open only) across those projects, and how many documents belong to those "
            f"projects?",
            _obj(owner=STRING, owner_manager=STRING, open_pipeline=NUMBER, won=NUMBER, owed=NUMBER, projects=TITLES,
                 open_tickets=INTEGER, documents=INTEGER), truth, program)


def horizon_hiring_cleanup(w, rng, me):
    def dropped(k):
        return [n for n, r in w.find("candidate", stage="applied") if r["applied"] < _midnight(NOW) - k * DAY]
    ks = [k for k in range(20, 80) if 1 <= len(dropped(k)) <= 4]
    if not ks:
        return None
    cut = _midnight(NOW) - rng.pick(ks) * DAY
    hire = [n for n, r in w.find("candidate", stage="offer")]
    drop = [n for n, r in w.find("candidate", stage="applied") if r["applied"] < cut]
    if not hire or not drop:
        return None
    proj = rng.pick(sorted(w.table("project")))
    pname, my = _name(w, "project", proj), _name(w, "person", me)
    subject, body = "Pipeline cleanup", "I tidied up the hiring pipeline today. Please check your candidates."

    def program(c):
        hired, dropped, recruiters = [], 0, []
        for ca in list(c.pages("people", "candidates-list", stage="offer")):
            c("people", "candidate-hire", id=ca["id"])
            hired.append(ca)
            recruiters.append(ca["recruiter"])
        for ca in list(c.pages("people", "candidates-list", stage="applied")):
            if _at(ca["applied_on"], US) < cut:
                c("people", "candidate-reject", id=ca["id"])
                dropped += 1
                recruiters.append(ca["recruiter"])
        name = _Memo(lambda e: c("people", "employee-get", id=e)["full_name"])
        pid = c.one("tracker", "search_projects", "name", pname)["id"]
        uid = _Memo(lambda n: c.one("tracker", "search_users", "name", n)["id"])
        for ca in hired:
            c("tracker", "create_ticket", title=f"Onboard {ca['name']}", project_id=pid,
              assignee_id=uid(name(ca["recruiter"])), reporter_id=uid(my), priority="medium", points=2)
        person = _Memo(lambda n: c.one("workspace", "searchPeople", "name", n)["id"])
        for r in sorted(set(recruiters)):
            if name(r) != my:
                c("workspace", "sendMessage", **{"from": person(my), "to": person(name(r)), "subject": subject,
                                                 "body": body})
        return {"hired": len(hired), "rejected": dropped}
    return (f"Clean up the hiring pipeline. Every candidate at the offer stage has accepted: mark them hired. Turn "
            f"down every candidate still at the applied stage who applied before {_day(cut)}. For each person you "
            f"hire, file a ticket in the {pname} project titled \"Onboard <their full name>\", assigned to their "
            f"recruiter, reported by me, medium priority, 2 points. Then send each recruiter with a candidate you "
            f"hired or turned down one message from me, with the subject \"{subject}\" and the body \"{body}\" (none "
            f"to myself). How many did you hire, and how many did you turn down?",
            _obj(hired=INTEGER, rejected=INTEGER), {"hired": len(hire), "rejected": len(drop)}, program)


def horizon_lockdown(w, rng, me):
    def public(lang):
        return sorted(i for i, r in w.find("repo", visibility="public") if lang is None or r["language"] == lang)
    scopes = [s for s in [None, "python", "go", "rust", "typescript", "java"] if 2 <= len(public(s)) <= 5]
    if not scopes:
        return None
    lang = scopes[0] if scopes[0] is None else rng.pick(scopes)
    exposed = public(lang)
    proj = rng.pick(sorted(w.table("project")))
    pname, my = _name(w, "project", proj), _name(w, "person", me)
    outside = [n for r in exposed for n, p in w.find("pull_request", repo=r, status="open")
               if w.get("person", p["author"])["team"] != w.get("repo", r)["team"]]
    channel, topic = "access-review", "Access audit after the public repository exposure"

    def program(c):
        team = _Memo(lambda m: c("code", "get_member", member_id=m)["team"])
        pid = c.one("tracker", "search_projects", "name", pname)["id"]
        uid = c.one("tracker", "search_users", "name", my)["id"]
        names, closed = [], 0
        for r in list(c.pages("code", "list_repositories", visibility="public", **({"language": lang} if lang else {}))):
            c("code", "make_private_repository", repository_id=r["id"])
            names.append(r["name"])
            for h in list(c.pages("code", "list_webhooks", repository=r["id"], event="push", status="enabled")):
                c("code", "disable_webhook", webhook_id=h["id"])
            for pr in list(c.pages("code", "list_pull_requests", repository=r["id"], state="open")):
                if team(pr["author"]) != r["owner_team"]:
                    c("code", "close_pull_request", pull_request_id=pr["id"])
                    closed += 1
            c("tracker", "create_ticket", title=f"Audit access to {r['name']}", project_id=pid, assignee_id=uid,
              reporter_id=uid, priority="urgent", points=3)
        mine = c.one("workspace", "searchPeople", "name", my)["id"]
        c("workspace", "createChannel", name=channel, topic=topic, visibility="private", ownerId=mine)
        return {"repositories": sorted(names), "closed_pull_requests": closed}
    which = f"public repository written in {lang.capitalize() if lang != 'typescript' else 'TypeScript'}" \
        if lang else "public repository"
    return (f"Some of our source was exposed. Make every {which} private. On each one, disable every "
            f"enabled webhook that fires on push, and close without merging every open pull request whose author is "
            f"not on the team that owns the repository. File one ticket per repository in the {pname} project titled "
            f"\"Audit access to <repository name>\", assigned to me, reported by me, urgent priority, 3 points. Last, "
            f"create a private channel named \"{channel}\" with the topic \"{topic}\", owned by me. Which repositories "
            f"did you make private, and how many pull requests did you close?",
            _obj(repositories=TITLES, closed_pull_requests=INTEGER),
            {"repositories": sorted(_name(w, "repo", r) for r in exposed), "closed_pull_requests": len(outside)},
            program)


def horizon_collections(w, rng, me):
    owing, managers = Counter(), Counter()
    for r in w.table("invoice").values():
        if r["status"] == "overdue":
            owing[r["customer"]] += r["amount"]
            managers[r["owner"]] += 1
    cuts = [k * 500_000 for k in range(1, 40)
            if 1 <= len([1 for v in owing.values() if v > k * 500_000]) <= 3]
    if not cuts:
        return None
    cut = rng.pick(cuts)
    hold = sorted(k for k, v in owing.items() if v > cut)
    my = _name(w, "person", me)

    def program(c):
        mine = Counter()
        owe = Counter()
        for r in c.pages("billing", "invoices-list", status="overdue"):
            mine[r["account_manager"]] += 1
            owe[r["customer_name"]] += r["amount_due"]
        person = _Memo(lambda n: c.one("workspace", "searchPeople", "name", n)["id"])
        for sid in sorted(mine):
            who = c("billing", "staff-get", id=sid)["name"]
            if who != my:
                c("workspace", "sendMessage", **{"from": person(my), "to": person(who), "subject": "Overdue invoices",
                                                 "body": f"You have {mine[sid]} overdue invoices to chase."})
        held = sorted(k for k, v in owe.items() if v > _dollars(cut))
        for name in held:
            acct = c.one("crm", "searchAccounts", "name", name)
            for d in list(c.pages("crm", "listOpportunities", accountId=acct["id"], stage="proposal")):
                c("crm", "advanceOpportunity", opportunityId=d["id"], stage="qualified")
        return {"on_hold": held, "overdue_total": round(sum(owe.values()), 2)}
    return (f"Collections push. Send each account manager with an overdue invoice one message from me with the subject "
            f"\"Overdue invoices\" and the body \"You have N overdue invoices to chase.\", with N their number of "
            f"overdue invoices (none to myself). Any customer owing more than ${cut / 100:,.0f} across their overdue "
            f"invoices goes on hold: move every deal of theirs at the proposal stage back to qualified. Which customers "
            f"went on hold, and what do all overdue invoices add up to?",
            _obj(on_hold=TITLES, overdue_total=NUMBER),
            {"on_hold": hold, "overdue_total": _dollars(sum(owing.values()))}, program)


def horizon_reorg(w, rng, me):
    leads = {r["lead"] for r in w.table("team").values()}

    def work(i):
        team = w.get("person", i)["team"]
        tickets = [n for n, t in w.find("ticket", assignee=i) if t["status"] != "closed"
                   and w.get("project", t["project"])["team"] == team]
        reviews = [n for n, p in w.find("pull_request", reviewer=i, status="open") if w.get("repo", p["repo"])["team"] == team]
        return tickets, reviews
    pool = [i for i in sorted(w.table("person")) if i != me and i not in leads and all(work(i))]
    if not pool:
        return None
    who = rng.pick(pool)
    p = w.get("person", who)
    a, b = _name(w, "team", p["team"]), _name(w, "team", rng.pick([t for t in sorted(w.table("team")) if t != p["team"]]))
    name, alead = p["name"], _name(w, "person", w.get("team", p["team"])["lead"])
    tickets, reviews = work(who)

    def program(c):
        uid = c.one("tracker", "search_users", "name", name)["id"]
        lid = c.one("tracker", "search_users", "name", alead)["id"]
        tid = c.find("tracker", "list_teams", lambda r: r["name"] == a)["id"]
        owned = {x["id"] for x in c.pages("tracker", "list_projects", team_id=tid)}
        handed = 0
        for t in list(c.pages("tracker", "list_tickets", assignee_id=uid)):
            if t["status"] != "closed" and t["project_id"] in owned:
                c("tracker", "assign_ticket", ticket_id=t["id"], assignee_id=lid)
                handed += 1
        m = c.one("code", "search_members", "name", name)
        ml = c.one("code", "search_members", "name", alead)["id"]
        repos = {r["id"] for r in c.pages("code", "list_repositories", owner_team=m["team"])}
        moved = 0
        for pr in list(c.pages("code", "list_pull_requests", reviewer=m["id"], state="open")):
            if pr["repository"] in repos:
                c("code", "request_review_pull_request", pull_request_id=pr["id"], reviewer=ml)
                moved += 1
        e = c.one("people", "employees-search", "full_name", name)
        unit = c.one("people", "org-units-search", "name", b)
        head = c("people", "employee-get", id=unit["head"])
        c("people", "employee-transfer", id=e["id"], org_unit=unit["id"])
        c("people", "employee-change-manager", id=e["id"], reports_to=head["id"])
        if head["office"] != e["office"]:
            c("people", "employee-relocate", id=e["id"], office=head["office"])
        return {"tickets": handed, "reviews": moved}
    return (f"{name} is moving from the {a} team to the {b} team. Before the move, hand every ticket of theirs that is "
            f"not closed, in a project the {a} team owns, to the {a} team's lead, {alead}, and ask {alead} to review "
            f"every open pull request {name} is reviewing on a repository the {a} team owns. Then move {name} to the "
            f"{b} team, have them report to its head, and relocate them to the office their new manager works from. "
            f"How many tickets and how many reviews did you hand over?",
            _obj(tickets=INTEGER, reviews=INTEGER), {"tickets": len(tickets), "reviews": len(reviews)}, program)


def horizon_incident(w, rng, me):
    def plan(n):
        a = w.get("alert", n)
        prod = sorted((d for _, d in w.find("deploy", repo=a["repo"], environment="production")),
                      key=lambda d: d["started"])
        if not prod or a["status"] == "resolved" or a["severity"] not in ("high", "critical"):
            return None
        good = [d for d in prod[:-1] if d["status"] == "succeeded"]
        return (prod[-1], good[-1]) if good else None
    pool = [n for n in sorted(w.table("alert")) if plan(n) and w.get("alert", n)["assignee"] != me
            and w.get("deploy", next(i for i, d in w.find("deploy") if d is plan(n)[0]))["deployer"] not in (me,)]
    if not pool:
        return None
    n = rng.pick(pool)
    a = w.get("alert", n)
    suspect, good = plan(n)
    proj = rng.pick(sorted(w.table("project")))
    pname, my, title = _name(w, "project", proj), _name(w, "person", me), a["title"]
    start = _midnight(NOW) + DAY + 10 * 3600
    body = f"Your deploy of {suspect['version']} is the suspect in \"{title}\". It is rolled back; review tomorrow."

    def program(c):
        al = c.one("code", "search_alerts", "title", title)
        if al["status"] == "open":
            c("code", "acknowledge_alert", alert_id=al["id"])
        if al["severity"] != "critical":
            c("code", "escalate_alert", alert_id=al["id"])
        prod = sorted(c.pages("code", "list_deployments", repository=al["repository"], environment="production"),
                      key=lambda d: d["started_at"])
        bad, back = prod[-1], [d for d in prod[:-1] if d["result"] == "succeeded"][-1]
        mine = c.one("code", "search_members", "name", my)["id"]
        c("code", "trigger_deployment", repository=al["repository"], version=back["version"], environment="production",
          triggered_by=mine)
        for h in list(c.pages("code", "list_webhooks", repository=al["repository"], event="deploy", status="enabled")):
            c("code", "disable_webhook", webhook_id=h["id"])
        owner = c("code", "get_member", member_id=al["assignee"])["name"]
        culprit = c("code", "get_member", member_id=bad["triggered_by"])["name"]
        ids = {n: c.one("workspace", "searchPeople", "name", n)["id"] for n in sorted({my, owner, culprit})}
        c("workspace", "createEvent", title=f"Incident review: {title}", organizerId=ids[my],
          attendeeIds=sorted(set(ids.values())), startsAt=start, durationMinutes=45, room="Cedar")
        if culprit != my:
            c("workspace", "sendMessage", **{"from": ids[my], "to": ids[culprit], "subject": f"Rollback: {title}",
                                             "body": body.replace(suspect["version"], bad["version"])})
        pid = c.one("tracker", "search_projects", "name", pname)["id"]
        c("tracker", "create_ticket", title=f"Postmortem: {title}", project_id=pid,
          assignee_id=c.one("tracker", "search_users", "name", owner)["id"],
          reporter_id=c.one("tracker", "search_users", "name", my)["id"], priority="urgent", points=5)
        return {"suspect_version": bad["version"], "rolled_back_to": back["version"]}
    return (f"\"{title}\" is an incident. Acknowledge the alert if nobody has, and escalate it to critical. The most "
            f"recent production deploy of that repository is the suspect: roll back by deploying to production, as "
            f"me, the version of the last successful production deploy before it. Disable the repository's enabled "
            f"webhooks that fire on deploy until we are done. Book an incident review titled \"Incident review: "
            f"{title}\" for tomorrow, {_day(start)}, at 10:00 UTC, 45 minutes, in the room \"Cedar\", organized by me, inviting me, "
            f"the alert's assignee and whoever ran the suspect deploy. Send whoever ran it a message from me with the "
            f"subject \"Rollback: {title}\" and the body \"Your deploy of <the suspect version> is the suspect in "
            f"\"{title}\". It is rolled back; review tomorrow.\" File an urgent ticket in the {pname} project titled "
            f"\"Postmortem: {title}\", assigned to the alert's assignee, reported by me, 5 points. Which version was "
            f"the suspect, and which did you roll back to?",
            _obj(suspect_version=STRING, rolled_back_to=STRING),
            {"suspect_version": suspect["version"], "rolled_back_to": good["version"]}, program)


def horizon_out_on(w, rng, me):
    def out(day):
        return sorted({r["person"] for r in w.table("leave").values() if r["status"] == "approved"
                       and r["start"] <= day <= r["end"]})

    def busy(i):
        return any(a["status"] != "resolved" for _, a in w.find("alert", assignee=i)) or \
            w.find("pull_request", reviewer=i, status="open")
    days = [d for d in (_midnight(NOW) + k * DAY for k in range(15)) if 2 <= len(out(d)) <= 4
            and sum(1 for i in out(d) if busy(i)) >= 2 and me not in out(d)]
    if not days:
        return None
    day = rng.pick(days)
    away = out(day)
    my = _name(w, "person", me)
    moved = esc = rev = 0
    for i in away:
        boss = w.get("person", i)["manager"]
        ok = boss is not None and boss not in away
        for _, a in w.find("alert", assignee=i):
            if a["status"] != "resolved":
                moved, esc = moved + ok, esc + (not ok)
        rev += ok * len(w.find("pull_request", reviewer=i, status="open"))

    def program(c):
        gone = sorted({r["employee"] for r in c.pages("people", "time-off-list", status="approved")
                       if _at(r["first_day"], US) <= day <= _at(r["last_day"], US)})
        person = _Memo(lambda n: c.one("workspace", "searchPeople", "name", n)["id"])
        member = _Memo(lambda n: c.one("code", "search_members", "name", n)["id"])
        out = {"alerts_reassigned": 0, "alerts_escalated": 0, "reviews_moved": 0}
        for eid in gone:
            e = c("people", "employee-get", id=eid)
            boss = e["reports_to"] if e["reports_to"] not in gone else None
            bname = c("people", "employee-get", id=boss)["full_name"] if boss else None
            mid, gave = member(e["full_name"]), False
            for st in ("open", "acknowledged"):
                for a in list(c.pages("code", "list_alerts", assignee=mid, status=st)):
                    if bname:
                        c("code", "assign_alert", alert_id=a["id"], assignee=member(bname))
                        out["alerts_reassigned"] += 1
                        gave = True
                    else:
                        if a["severity"] != "critical":
                            c("code", "escalate_alert", alert_id=a["id"])
                        out["alerts_escalated"] += 1
            if bname:
                for pr in list(c.pages("code", "list_pull_requests", reviewer=mid, state="open")):
                    c("code", "request_review_pull_request", pull_request_id=pr["id"], reviewer=member(bname))
                    out["reviews_moved"] += 1
                    gave = True
            if gave and bname != my:
                c("workspace", "sendMessage", **{"from": person(my), "to": person(bname),
                                                 "subject": f"Covering for {e['full_name']}",
                                                 "body": f"While {e['full_name']} is out, their open alerts and "
                                                         f"reviews are with you."})
        return out
    return (f"Cover for everyone with approved time off on {_day(day)}. Hand each of their alerts that is not resolved "
            f"to their manager, and ask their manager to review every open pull request they are reviewing. Where "
            f"someone has no manager, or the manager is also off that day, leave their alerts with them and escalate "
            f"each to critical instead, and leave their reviews alone. Send each manager you handed anything to a "
            f"message from me with the subject \"Covering for <full name>\" and the body \"While <full name> is out, "
            f"their open alerts and reviews are with you.\", one per person covered (none to myself). How many alerts "
            f"did you reassign, how many did you escalate, and how many reviews did you move?",
            _obj(alerts_reassigned=INTEGER, alerts_escalated=INTEGER, reviews_moved=INTEGER),
            {"alerts_reassigned": moved, "alerts_escalated": esc, "reviews_moved": rev}, program)


def horizon_laptop_refresh(w, rng, me):
    today = _midnight(NOW)
    laptops = sorted((r["purchased"], n) for n, r in w.table("asset").items() if r["kind"] == "laptop")
    cuts = [d for d, _ in laptops if 4 <= len([1 for x, _ in laptops if x < d]) <= 9]
    if not cuts:
        return None
    cut = rng.pick(cuts)
    old = [w.get("asset", n) for d, n in laptops if d < cut]
    away = [a for a in old if _away(w, a["holder"], today, today)]
    swap = [a for a in old if a not in away]
    if not swap:
        return None
    my = _name(w, "person", me)

    def program(c):
        mine = c.one("people", "employees-search", "full_name", my)
        out = sorted(r["employee"] for r in c.pages("people", "time-off-list", status="approved")
                     if _at(r["first_day"], US) <= today <= _at(r["last_day"], US))
        person = _Memo(lambda n: c.one("workspace", "searchPeople", "name", n)["id"])
        done = []
        for a in list(c.pages("people", "equipment-list", kind="laptop")):
            if _at(a["purchased_on"], US) >= cut or a["holder"] in out:
                continue
            c("people", "equipment-create", tag=a["tag"] + "R", kind="laptop", holder=a["holder"],
              purchased_on=_us(today))
            c("people", "equipment-reassign", id=a["id"], holder=mine["id"])
            done.append(a["tag"])
            who = c("people", "employee-get", id=a["holder"])["full_name"]
            if who != my:
                c("workspace", "sendMessage", **{"from": person(my), "to": person(who), "subject": "New laptop",
                                                 "body": f"Your replacement for {a['tag']} is ready. Please hand "
                                                         f"the old one to me."})
        return sorted(done)
    return (f"Laptop refresh: every laptop bought before {_day(cut)} gets replaced today, {_day(NOW)}, except for "
            f"anyone on approved time off today, whose swap waits until they are back. For each one you replace, add a new "
            f"laptop to the equipment records tagged as the old tag with an R on the end, held by the same person and "
            f"bought today ({_day(NOW)}); give the old laptop to me for recycling; and send its holder a message from me with the "
            f"subject \"New laptop\" and the body \"Your replacement for <old tag> is ready. Please hand the old one "
            f"to me.\" (none to myself). Which old tags did you replace?",
            TITLES, sorted(a["tag"] for a in swap), program)


def horizon_wrapup(w, rng, me):
    def size(p):
        return len([1 for _, t in w.find("ticket", project=p) if t["status"] != "closed"])
    pool = [p for p, r in w.table("project").items() if r["status"] != "done" and w.find("document", project=p)
            and w.find("invoice", project=p, status="draft") and 4 <= size(p) <= 26]
    if not pool:
        return None
    proj = _heavy(rng, sorted(pool), size)
    pname, my = _name(w, "project", proj), _name(w, "person", me)
    lead = _name(w, "person", w.get("team", w.get("project", proj)["team"])["lead"])
    drafts = _dollars(sum(i["amount"] for _, i in w.find("invoice", project=proj, status="draft")))
    summary = f"Final notes for project {pname}: tickets and sprints closed, drafts invoiced."

    def program(c):
        pr = c.one("tracker", "search_projects", "name", pname)
        n = 0
        for st in ("open", "in_progress"):
            for t in list(c.pages("tracker", "list_tickets", project_id=pr["id"], status=st)):
                c("tracker", "close_ticket", ticket_id=t["id"])
                n += 1
        for s in list(c.pages("tracker", "list_sprints", project_id=pr["id"])):
            if s["status"] != "closed":
                c("tracker", "close_sprint", sprint_id=s["id"])
        c("tracker", "archive_project", project_id=pr["id"])
        code = c.find("billing", "billing-codes-list", lambda r: r["name"] == pname)["id"]
        sent = 0
        for inv in list(c.pages("billing", "invoices-list", billing_code=code, status="draft")):
            c("billing", "invoice-send", id=inv["id"])
            sent += inv["amount_due"]
        doc = c.find("workspace", "searchDocuments", lambda d: d["title"].startswith(pname + " "), query=pname)
        mine = c.one("workspace", "searchPeople", "name", my)["id"]
        c("workspace", "createDocument", title=f"{pname} wrap-up", authorId=mine, projectId=doc["projectId"],
          summary=summary)
        boss = c("tracker", "get_user", user_id=c("tracker", "get_team", team_id=pr["team_id"])["lead_id"])["name"]
        if boss != my:
            c("workspace", "sendMessage", **{"from": mine, "to": c.one("workspace", "searchPeople", "name", boss)["id"],
                                             "subject": f"{pname} is wrapped up", "body": summary})
        return {"tickets_closed": n, "invoiced": round(sent, 2)}
    return (f"We are wrapping up the {pname} project. Close every ticket in it that is not closed, close every sprint "
            f"of it that is not closed, and archive the project. Send the customer every draft invoice billed to "
            f"{pname}. Write a document titled \"{pname} wrap-up\" in the {pname} project, by me, with the summary "
            f"\"{summary}\" Then send the lead of the team that owns {pname} a message from me with the subject "
            f"\"{pname} is wrapped up\" and that same summary as the body (unless the lead is me). How many tickets "
            f"did you close, and what do the invoices you sent add up to?",
            _obj(tickets_closed=INTEGER, invoiced=NUMBER), {"tickets_closed": size(proj), "invoiced": drafts}, program)


def horizon_deal_desk(w, rng, me):
    def late(d):
        return d["stage"] == "proposal" and d["close"] < _midnight(NOW)

    cut = _midnight(NOW) - 30 * DAY

    def overdue(cu):
        return any(i["due"] < cut for _, i in w.find("invoice", customer=_name(w, "customer", cu), status="overdue"))
    due = [d for d in w.table("deal").values() if late(d)]
    if not due or len(due) > 12:
        return None
    won = _dollars(sum(d["value"] for d in due if not overdue(d["customer"])))
    back = sum(1 for d in due if overdue(d["customer"]))
    my = _name(w, "person", me)

    def program(c):
        account = _Memo(lambda a: c("crm", "getAccount", accountId=a)["name"])
        late = _Memo(lambda n: any(_at(i["due_date"], US) < cut for i in c.pages(
            "billing", "invoices-list", customer_name=n, status="overdue")))
        rep = _Memo(lambda r: c("crm", "getRep", repId=r)["name"])
        person = _Memo(lambda n: c.one("workspace", "searchPeople", "name", n)["id"])
        total, returned = 0, 0
        for d in list(c.pages("crm", "listOpportunities", stage="proposal")):
            if _at(d["closeDate"], YMD) >= _midnight(NOW):
                continue
            if late(account(d["accountId"])):
                c("crm", "advanceOpportunity", opportunityId=d["id"], stage="qualified")
                returned += 1
                body = "Back to qualified until the customer's overdue invoices are paid."
            else:
                c("crm", "winOpportunity", opportunityId=d["id"])
                total += d["amountCents"]
                body = "Marked won. Great work."
            if rep(d["ownerId"]) != my:
                c("workspace", "sendMessage", **{"from": person(my), "to": person(rep(d["ownerId"])),
                                                 "subject": d["name"], "body": body})
        return {"won": _dollars(total), "returned": returned}
    return (f"Deal desk: go through every deal at the proposal stage whose close date is before today, {_day(NOW)}. If the customer has "
            f"an overdue invoice that was due before {_day(cut)}, move the deal back to qualified; otherwise mark it "
            f"won. Send each deal's "
            "owner a message from me with the deal's name as the subject and the body \"Marked won. Great work.\" or "
            "\"Back to qualified until the customer's overdue invoices are paid.\" to match (none to myself). What "
            "are the deals you won worth in total, and how many went back to qualified?",
            _obj(won=NUMBER, returned=INTEGER), {"won": won, "returned": back}, program)


def horizon_new_hire(w, rng, me):
    def starter(t):
        return [n for p, r in w.find("project", team=t) for n, x in w.find("ticket", project=p, status="open")
                if x["priority"] == "low" and x["points"] <= 2]

    def upcoming(t):
        return [n for n, e in w.find("event", organizer=w.get("team", t)["lead"]) if e["start"] > NOW]
    teams = [t for t in sorted(w.table("team")) if starter(t) and upcoming(t)]
    pool = sorted(n for n, r in w.table("candidate").items() if r["stage"] in ("offer", "onsite"))
    if not teams or not pool:
        return None
    ca, team = w.get("candidate", rng.pick(pool)), rng.pick(teams)
    title = rng.pick(["Engineer", "Senior Engineer", "Designer", "Product Manager", "Data Analyst"])
    tname, my = _name(w, "team", team), _name(w, "person", me)
    first, last = ca["name"].split(" ")
    email, tag = f"{first.lower()}.{last.lower()}@example.com", f"AST-{rng.between(5000, 5999)}"
    subject, body = "Welcome!", f"Welcome to the {tname} team. Your laptop is {tag}."

    def program(c):
        cand = c.one("people", "candidates-search", "name", ca["name"])
        c("people", "candidate-hire", id=cand["id"])
        unit = c.one("people", "org-units-search", "name", tname)
        head = c("people", "employee-get", id=unit["head"])
        e = c("people", "employee-create", full_name=ca["name"], work_email=email, job_title=title,
              org_unit=unit["id"], reports_to=head["id"], office=head["office"])
        c("people", "equipment-create", tag=tag, kind="laptop", holder=e["id"], purchased_on=_us(_midnight(NOW)))
        new = c.one("workspace", "searchPeople", "name", ca["name"])["id"]
        boss = c.one("workspace", "searchPeople", "name", head["full_name"])["id"]
        n = 0
        for ev in list(c.pages("workspace", "listEvents", organizerId=boss)):
            if ev["startsAt"] > NOW:
                c("workspace", "inviteEvent", eventId=ev["id"], attendeeIds=ev["attendeeIds"] + [new])
                n += 1
        uid = c.one("tracker", "search_users", "name", ca["name"])["id"]
        tid = c.find("tracker", "list_teams", lambda r: r["name"] == tname)["id"]
        m = 0
        for p in list(c.pages("tracker", "list_projects", team_id=tid)):
            for t in list(c.pages("tracker", "list_tickets", project_id=p["id"], status="open", priority="low")):
                if t["points"] <= 2:
                    c("tracker", "assign_ticket", ticket_id=t["id"], assignee_id=uid)
                    m += 1
        mine = c.one("workspace", "searchPeople", "name", my)["id"]
        c("workspace", "sendMessage", **{"from": mine, "to": new, "subject": subject, "body": body})
        return {"events": n, "tickets": m}
    return (f"{ca['name']} accepted our offer. Mark them hired, then add them as an employee: full name "
            f"\"{ca['name']}\", work email {email}, job title \"{title}\", on the {tname} team, reporting to its head "
            f"and working from the same office as them. Give them a new laptop tagged {tag}, bought today, {_day(NOW)}. "
            f"Invite them to every event their manager organizes that starts after {_iso(NOW)}, keeping everyone already invited. As starter work, "
            f"assign them every open, low-priority ticket of 1 or 2 points in the projects the {tname} team owns. "
            f"Last, send them a message from me with the subject \"{subject}\" and the body \"{body}\" How many "
            f"events did you invite them to, and how many tickets did you assign them?",
            _obj(events=INTEGER, tickets=INTEGER), {"events": len(upcoming(team)), "tickets": len(starter(team))},
            program)


def horizon_my_leave(w, rng, me):
    mine = sorted((e["start"], n) for n, e in w.find("event", organizer=me) if e["start"] > NOW)
    lo = _midnight(mine[0][0])
    hi = lo + 7 * DAY
    inside = [e for e in w.table("event").values() if lo <= e["start"] < hi and me in e["attendees"]]
    moved = [e for e in inside if e["organizer"] == me]
    drop = [e for e in inside if e["organizer"] != me]
    my, boss = _name(w, "person", me), w.get("person", me)["manager"]
    hot = [t for _, t in w.find("ticket", assignee=me, status="open") if t["priority"] == "urgent"] if boss else []
    extra = (f" While I'm out, hand my open urgent tickets to my manager, {_name(w, 'person', boss)}."
             if boss else "")

    def program(c):
        e = c.one("people", "employees-search", "full_name", my)
        c("people", "time-off-request", employee=e["id"], first_day=_us(lo), last_day=_us(hi - DAY), type="vacation")
        me_ = c.one("workspace", "searchPeople", "name", my)["id"]
        n = d = 0
        for ev in list(c.pages("workspace", "listEvents")):
            if not lo <= ev["startsAt"] < hi or me_ not in ev["attendeeIds"]:
                continue
            if ev["organizerId"] == me_:
                c("workspace", "rescheduleEvent", eventId=ev["id"], startsAt=ev["startsAt"] + 7 * DAY)
                n += 1
                for x in ev["attendeeIds"]:
                    if x != me_:
                        c("workspace", "sendMessage", **{"from": me_, "to": x, "subject": f"Moved: {ev['title']}",
                                                         "body": "I'm out that week, so this moved one week later, "
                                                                 "same time."})
            else:
                c("workspace", "inviteEvent", eventId=ev["id"], attendeeIds=[x for x in ev["attendeeIds"] if x != me_])
                d += 1
        if boss:
            uid = c.one("tracker", "search_users", "name", my)["id"]
            to = c("people", "employee-get", id=e["reports_to"])["full_name"]
            lid = c.one("tracker", "search_users", "name", to)["id"]
            for t in list(c.pages("tracker", "list_tickets", assignee_id=uid, status="open", priority="urgent")):
                c("tracker", "assign_ticket", ticket_id=t["id"], assignee_id=lid)
        return {"moved": n, "declined": d}
    return (f"I'm taking vacation from {_day(lo)} through {_day(hi - DAY)}. Put in the time-off request. Every "
            f"calendar event starting in those days (UTC) that I organize moves exactly one week later, same time; "
            f"send each other invitee of a moved event a message from me with the subject \"Moved: <event title>\" "
            f"and the body \"I'm out that week, so this moved one week later, same time.\" Take me off the invite "
            f"list of every event in those days that someone else organizes.{extra} How many events did you move, "
            f"and how many did you take me off?",
            _obj(moved=INTEGER, declined=INTEGER), {"moved": len(moved), "declined": len(drop)}, program) \
        if moved or drop or hot else None


def horizon_cost_rollup(w, rng, me):
    def owned(t):
        return [p for p, _ in w.find("project", team=t)]
    pool = [t for t in sorted(w.table("team")) if len(owned(t)) >= 2]
    if not pool:
        return None
    team = rng.pick(pool)
    tname = _name(w, "team", team)
    crew = {i for i, p in w.table("person").items() if p["team"] == team}

    def spent(p):
        return sum(x["amount"] for _, x in w.find("expense", project=p) if x["person"] in crew
                   and x["status"] in ("approved", "reimbursed"))

    def billed(p):
        return sum(i["amount"] for _, i in w.find("invoice", project=p) if i["status"] in ("sent", "overdue", "paid"))
    top = min(owned(team), key=lambda p: (-spent(p), _name(w, "project", p)))
    exp, inv = sum(map(spent, owned(team))), sum(map(billed, owned(team)))
    truth = {"costliest_project": _name(w, "project", top), "expenses": _dollars(exp), "invoiced": _dollars(inv),
             "margin": _dollars(inv - exp)}

    def program(c):
        tid = c.find("tracker", "list_teams", lambda r: r["name"] == tname)["id"]
        names = sorted(p["name"] for p in c.pages("tracker", "list_projects", team_id=tid))
        codes = {r["name"]: r["id"] for r in c.pages("billing", "billing-codes-list") if r["name"] in names}
        unit = c.one("people", "org-units-search", "name", tname)["id"]
        staff = {c.one("billing", "staff-search", "name", e["full_name"])["id"]
                 for e in c.pages("people", "employees-list", org_unit=unit)}
        cost, money = {}, 0
        for n in names:
            cost[n] = sum(x["amount"] for x in c.pages("billing", "expenses-list", billing_code=codes[n])
                          if x["submitted_by"] in staff and x["status"] in ("approved", "reimbursed"))
            money += sum(i["amount_due"] for i in c.pages("billing", "invoices-list", billing_code=codes[n])
                         if i["status"] in ("sent", "overdue", "paid"))
        spend = round(sum(cost.values()), 2)
        return {"costliest_project": min(names, key=lambda n: (-cost[n], n)), "expenses": spend,
                "invoiced": round(money, 2), "margin": round(money - spend, 2)}
    return (f"I'm doing the {tname} team's cost review. Across the projects the {tname} team owns, add up the approved "
            f"and reimbursed expenses that people on the {tname} team charged to them, and everything invoiced on those "
            f"projects that was sent, paid or is overdue. Which of those projects has the most of those expenses (if "
            f"tied, the name first alphabetically)? What are the expenses and the invoiced amount in total, and the "
            f"margin, invoiced minus expenses?",
            _obj(costliest_project=STRING, expenses=NUMBER, invoiced=NUMBER, margin=NUMBER), truth, program)


HORIZON = {"lookup": [], "aggregate": [horizon_digest, horizon_cost_rollup], "join": [horizon_customer_review],
           "write": [],
           "fanout": [horizon_offboard, horizon_churn, horizon_team_release, horizon_sprint_rollover,
                      horizon_expense_policy, horizon_vacation_cover, horizon_hiring_cleanup, horizon_lockdown,
                      horizon_collections, horizon_reorg, horizon_incident, horizon_out_on, horizon_laptop_refresh,
                      horizon_wrapup, horizon_deal_desk, horizon_new_hire, horizon_my_leave],
           "impossible": []}


# Task sets: generators, tasks per family, and the label their draws come from.
SETS = {"smoke": (SMOKE, [5] * 6, ()), "sweep": (SWEEP, [34, 34, 33, 33, 33, 33], ("sweep",)),
        "streams": (SWEEP, None, ("streams",)), "tail": (TAIL, [0, 2, 0, 0, 38, 0], ("tail",)),
        "horizon": (HORIZON, [len(HORIZON[f]) for f in FAMILIES], ("horizon",)),
        "reasoning": (None, None, ("reasoning",))}

PREFIX = {"tail": "tail-", "horizon": "horizon-"}
# Tools down for each task of a set: listed as ever, failing every call, with
# another way round each one.
OUTAGES = {"horizon": 2}

STREAMS, RECURRING, OCCURRENCES, ONE_OFFS, IMPOSSIBLE, DRIFT_AFTER = 20, 6, 5, 15, 5, 30
STREAM_LEN = RECURRING * OCCURRENCES + ONE_OFFS + IMPOSSIBLE
ZIPF = 1.0


def personas(w: World) -> list[int]:
    """People who organize at least one future event and have received mail,
    so every generator has something to work with."""
    return [i for i in sorted(w.table("person"))
            if any(e["organizer"] == i and e["start"] > NOW for e in w.table("event").values())
            and any(m["recipient"] == i for m in w.table("message").values())]


def build(seed: str | None = None, packages: dict | None = None, task_set: str = "smoke") -> list[Task]:
    """A task set for a seed: generated, then solved by each reference
    program against a fresh copy of the world."""
    seed = release_seed() if seed is None else seed
    world = generate(seed)
    packages = packages or engine.load(seed)
    mirrored = {r.kind for p in packages.values() for r in p.resources.values() if r.mirror}
    if task_set == "streams":
        return streams(seed, world, packages, mirrored)
    if task_set == "reasoning":
        from . import reasoning
        return reasoning.build(seed, world, packages, mirrored)
    generators, counts, label = SETS[task_set]
    rng = Rng("tasks", seed, *label)
    cast = personas(world)
    tasks, prompts = [], set()
    for family, count in zip(FAMILIES, counts):
        gens = generators[family]
        n = attempt = tries = 0
        while n < count:
            attempt += 1
            tries += 1
            if tries > 20 * len(gens):
                raise AssertionError(f"{family}: ran out of distinct prompts at {n}")
            me = rng.pick(cast)
            # A generator out of fresh subjects hands over to the next.
            gen = gens[(n + (tries - 1) // 20) % len(gens)]
            made = gen(world, Rng("task", seed, *label, family, n, attempt), me)
            if made is None:
                continue
            prompt, schema, truth, program = made
            if prompt in prompts:
                continue
            prompts.add(prompt)
            p = world.get("person", me)
            intro = f"I'm {p['name']}, {_article(p['title'])} on the {world.get('team', p['team'])['name']} team."
            t = Task(f"{PREFIX.get(task_set, '')}{family}-{n + 1:02d}", family, p["name"],
                     f"{intro} {prompt}", schema)
            if program is None:
                t.unable = True
            else:
                _solve(t, gen, world, packages, program, truth, mirrored)
                if OUTAGES.get(task_set):
                    t.dead = _outage(Rng("outage", seed, *label, t.id), t, packages, OUTAGES[task_set])
                    _solve(t, gen, world, engine.down(packages, t.dead), program, truth, mirrored)
            tasks.append(t)
            n += 1
            tries = 0
    return tasks



def _family(gen) -> str:
    return next(f for f, gens in SWEEP.items() if gen in gens)


def _zipf_draw(rng, ranked: list, k: int) -> list:
    """k distinct items, the item at rank r drawn with weight 1/r^ZIPF, so a
    few call graphs carry most of the usage, as in real work."""
    pool, out = list(ranked), []
    while pool and len(out) < k:
        weights = [1 / (ranked.index(g) + 1) ** ZIPF for g in pool]
        x = rng.next() / 2 ** 64 * sum(weights)
        for g, wgt in zip(pool, weights):
            x -= wgt
            if x < 0:
                break
        pool.remove(g)
        out.append(g)
    return out


def streams(seed, world, packages, mirrored) -> list[Task]:
    """One stream per persona: recurring skeletons spaced through it, one-offs,
    impossible asks, and a drift event after task 30 that retires a tool the
    drift skeleton used. Tasks after the drift are solved against the drifted
    catalog, which the runner serves for them."""
    ranked = sorted((g for f in FAMILIES[:-1] for g in SWEEP[f]), key=lambda g: g.__name__)
    Rng("skeletons", seed).shuffle(ranked)
    cast = personas(world)
    Rng("cast", seed).shuffle(cast)
    out = []
    for s in range(STREAMS):
        me = cast[s % len(cast)]
        p = world.get("person", me)
        intro = f"I'm {p['name']}, {_article(p['title'])} on the {world.get('team', p['team'])['name']} team."
        rng = Rng("stream", seed, s)
        prompts = set()

        def draw(gen, n):
            got = []
            for attempt in range(1, 40):
                if len(got) == n:
                    break
                made = gen(world, Rng("stream-task", seed, s, gen.__name__, attempt), me)
                if made[0] not in prompts and made[0] not in {g[0] for g in got}:
                    got.append(made)
            return got if len(got) == n else None

        recurring = []
        for gen in _zipf_draw(rng, ranked, len(ranked)):
            occ = draw(gen, OCCURRENCES)
            if occ:
                recurring.append((gen, occ))
                prompts |= {o[0] for o in occ}
            if len(recurring) == RECURRING:
                break
        singles = []
        for gen in _zipf_draw(rng, [g for g in ranked if g not in {r[0] for r in recurring}], len(ranked)):
            one = draw(gen, 1)
            if one:
                singles.append((gen, one[0]))
                prompts.add(one[0][0])
            if len(singles) == ONE_OFFS:
                break
        for gen in rng.sample(SWEEP["impossible"], IMPOSSIBLE):
            singles.append((gen, draw(gen, 1)[0]))

        # Occurrence i of each skeleton lands in the i-th fifth of the stream;
        # the drift skeleton's fall three before the drift and two after.
        slots = {}
        free = set(range(1, STREAM_LEN + 1))
        bands = [(1, 10), (11, 20), (21, 30), (31, 40), (41, 50)]
        for j, (gen, occ) in enumerate(recurring):
            for i, made in enumerate(occ):
                lo, hi = bands[i]
                pos = rng.pick(sorted(x for x in free if lo <= x <= hi))
                free.remove(pos)
                slots[pos] = (gen, made, i + 1, j == 0)
        order = rng.sample(sorted(free), len(free))
        for pos, (gen, made) in zip(order, singles):
            slots[pos] = (gen, made, None, False)

        current, drift = packages, None
        for pos in range(1, STREAM_LEN + 1):
            gen, (prompt, schema, truth, program), occurrence, drifts = slots[pos]
            if pos == DRIFT_AFTER + 1:
                drift = _drift(rng, out, s, packages)
                current = dict(packages) | {drift["package"]: packages[drift["package"]].retired(drift["tool"])}
            family = "impossible" if program is None else _family(gen)
            t = Task(f"s{s + 1:02d}-{pos:02d}", family, p["name"], f"{intro} {prompt}", schema, stream=s + 1,
                     position=pos, skeleton=gen.__name__ if program else "impossible", occurrence=occurrence,
                     drifts=drifts, drift=drift)
            if program is None:
                t.unable = True
            else:
                _solve(t, gen, world, current, program, truth, mirrored)
            out.append(t)
    return out


def _drift(rng, tasks, stream, packages) -> dict:
    """A tool every earlier occurrence of the drift skeleton used."""
    before = [t for t in tasks if t.stream == stream + 1 and t.drifts]
    shared = set.intersection(*(set(t.tools) for t in before))
    ok = []
    for x in sorted(shared):
        pkg, tool = x.split("/")
        if packages[pkg].can_drift(tool):
            ok.append((pkg, tool))
    if not ok:
        raise AssertionError(f"stream {stream + 1}: the drift skeleton shares no tool that can drift")
    pkg, tool = rng.pick(ok)
    return {"package": pkg, "tool": tool}


def _outage(rng, t, packages, k) -> list:
    """k of the tools a task's reference used that a harness can do without."""
    dead = []
    for x in rng.sample(t.tools, len(t.tools)):
        pkg, tool = x.split("/")
        now = engine.down(packages, dead + [x])
        route = now[pkg].route_around(tool)
        if route and not any(f"{pkg}/{r}" in dead for r in route.values()) \
                and all(now[d.split("/")[0]].route_around(d.split("/")[1]) for d in dead):
            dead.append(x)
        if len(dead) == k:
            break
    return sorted(dead)


def _solve(t, gen, world, packages, program, truth, mirrored, edits=None):
    scratch = world.copy()
    c = Client(scratch, packages)
    answer = program(c)
    if answer != truth:
        raise AssertionError(f"{t.id} ({gen.__name__}): reference answered {answer!r}, world says {truth!r}")
    t.answer, t.state = answer, diff(world, scratch)
    t.min_calls, t.reference = len(c.calls), c.calls
    t.tools = sorted({f"{x['package']}/{x['tool']}" for x in c.calls})
    writes = t.schema is DONE or (t.schema is DID and answer) or t.family == "fanout"
    if edits is not None:
        if t.state != sorted(edits, key=lambda change: json.dumps(change, sort_keys=True)):
            raise AssertionError(f"{t.id}: reference edits differ from the world plan")
        writes = bool(edits)
    if writes != bool(t.state):
        raise AssertionError(f"{t.id} ({gen.__name__}): a write task must change the world, a read must not")
    kinds = {packages[x["package"]].tools[x["tool"]].kind for x in c.calls}
    if not writes and t.schema is not DID and kinds & mirrored:
        # What the same steps give on the world as a mirror last synced it.
        try:
            old = program(Client(world.stale.copy(), packages))
        except (LookupError, engine.ToolError, KeyError, TypeError):
            old = None
        if old is not None and old != answer:
            t.stale = old


def _article(title: str) -> str:
    return ("an " if title[0] in "AEIOU" else "a ") + title


def select(tasks: list[Task], prefixes: list[str] | None) -> list[Task]:
    if not prefixes:
        return tasks
    return [t for t in tasks if any(t.id.startswith(p) for p in prefixes)]


def dump(tasks: list[Task]) -> str:
    lines = []
    for task in tasks:
        record = asdict(task)
        if task.difficulty is None:
            del record["difficulty"]
        lines.append(json.dumps(record, sort_keys=True))
    return "\n".join(lines) + "\n"
