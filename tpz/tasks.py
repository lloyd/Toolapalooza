import json
import os
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from . import engine
from .rng import Rng, seed_of
from .world import NOW, PLACES, World, diff, generate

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

    def public(self) -> dict:
        """What a harness is allowed to see."""
        return {"id": self.id, "prompt": self.prompt, "schema": self.schema}


class Client:
    """How reference programs reach the world: the same engine a harness
    reaches over MCP or HTTP, with every call recorded."""

    def __init__(self, world: World, packages: dict):
        self.world, self.packages, self.calls = world, packages, []

    def __call__(self, pkg: str, tool: str, **args):
        tool = self.packages[pkg].resolve(tool)
        self.calls.append({"package": pkg, "tool": tool, "args": args})
        return self.packages[pkg].call(self.world, tool, args)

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

# Task sets: generators, tasks per family, and the label their draws come from.
SETS = {"smoke": (SMOKE, [5] * 6, ()), "sweep": (SWEEP, [34, 34, 33, 33, 33, 33], ("sweep",)),
        "streams": (SWEEP, None, ("streams",)), "tail": (TAIL, [0, 2, 0, 0, 38, 0], ("tail",))}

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
    generators, counts, label = SETS[task_set]
    mirrored = {r.kind for p in packages.values() for r in p.resources.values() if r.mirror}
    if task_set == "streams":
        return streams(seed, world, packages, mirrored)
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
            prompt, schema, truth, program = gen(world, Rng("task", seed, *label, family, n, attempt), me)
            if prompt in prompts:
                continue
            prompts.add(prompt)
            p = world.get("person", me)
            intro = f"I'm {p['name']}, {_article(p['title'])} on the {world.get('team', p['team'])['name']} team."
            t = Task(f"{'tail-' if task_set == 'tail' else ''}{family}-{n + 1:02d}", family, p["name"],
                     f"{intro} {prompt}", schema)
            if program is None:
                t.unable = True
            else:
                _solve(t, gen, world, packages, program, truth, mirrored)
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


def _solve(t, gen, world, packages, program, truth, mirrored):
    scratch = world.copy()
    c = Client(scratch, packages)
    answer = program(c)
    if answer != truth:
        raise AssertionError(f"{t.id} ({gen.__name__}): reference answered {answer!r}, world says {truth!r}")
    t.answer, t.state = answer, diff(world, scratch)
    t.min_calls, t.reference = len(c.calls), c.calls
    t.tools = sorted({f"{x['package']}/{x['tool']}" for x in c.calls})
    writes = t.schema is DONE or (t.schema is DID and answer)
    if writes != bool(t.state):
        raise AssertionError(f"{t.id} ({gen.__name__}): a write task must change the world, a read must not")
    kinds = {packages[x["package"]].tools[x["tool"]].kind for x in c.calls}
    if t.schema is not DONE and t.schema is not DID and kinds & mirrored:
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
    return "\n".join(json.dumps(asdict(t), sort_keys=True) for t in tasks) + "\n"
