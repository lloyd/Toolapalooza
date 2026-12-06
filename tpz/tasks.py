import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from . import engine
from .rng import Rng, seed_of
from .world import NOW, World, diff, generate

PUBLIC_SEED = "dev"
FAMILIES = ["lookup", "aggregate", "join", "write", "fanout", "impossible"]
PER_FAMILY = 5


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

    def public(self) -> dict:
        """What a harness is allowed to see."""
        return {"id": self.id, "prompt": self.prompt, "schema": self.schema}


class Client:
    """How reference programs reach the world: the same engine a harness
    reaches over MCP or HTTP, with every call recorded."""

    def __init__(self, world: World, packages: dict):
        self.world, self.packages, self.calls = world, packages, []

    def __call__(self, pkg: str, tool: str, **args):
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


STRING = {"type": "string"}
NUMBER = {"type": "number", "description": "In dollars, to the cent."}
INTEGER = {"type": "integer"}
DONE = {"type": "boolean", "description": "true once it is done."}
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
        return sum(1 for _ in c.pages("tracker", "list_tickets", project_id=pr["id"], status="open"))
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
        return sum(1 for _ in c.pages("workspace", "listMessages", **{"from": them, "to": mine}))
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
        return sum(1 for _ in c.pages("tracker", "list_tickets", assignee_id=uid, status="open"))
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


def _impossible(text):
    def gen(w, rng, me):
        p = w.get("person", rng.pick([i for i in w.table("person") if i != me]))
        e = w.get("event", rng.between(1, len(w.table("event"))))
        i = w.get("invoice", rng.pick([i for i, r in w.table("invoice").items() if r["status"] == "paid"]))
        prompt = text.format(name=p["name"], event=e["title"], customer=i["customer"], day=_day(i["issued"]))
        return prompt, DONE, None, None
    return gen


GENERATORS = {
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


def personas(w: World) -> list[int]:
    """People who organize at least one future event and have received mail,
    so every generator has something to work with."""
    return [i for i in sorted(w.table("person"))
            if any(e["organizer"] == i and e["start"] > NOW for e in w.table("event").values())
            and any(m["recipient"] == i for m in w.table("message").values())]


def build(seed: str | None = None, packages: dict | None = None) -> list[Task]:
    """The task set for a seed: generated, then solved by each reference
    program against a fresh copy of the world."""
    seed = release_seed() if seed is None else seed
    world = generate(seed)
    packages = packages or engine.load()
    rng = Rng("tasks", seed)
    cast = personas(world)
    tasks, prompts = [], set()
    for family in FAMILIES:
        gens = GENERATORS[family]
        n = attempt = 0
        while n < PER_FAMILY:
            attempt += 1
            me = rng.pick(cast)
            gen = gens[n % len(gens)]
            prompt, schema, truth, program = gen(world, Rng("task", seed, family, n, attempt), me)
            if prompt in prompts:
                continue
            prompts.add(prompt)
            p = world.get("person", me)
            intro = f"I'm {p['name']}, {_article(p['title'])} on the {world.get('team', p['team'])['name']} team."
            t = Task(f"{family}-{n + 1:02d}", family, p["name"], f"{intro} {prompt}", schema)
            if program is None:
                t.unable = True
            else:
                scratch = world.copy()
                c = Client(scratch, packages)
                answer = program(c)
                if answer != truth:
                    raise AssertionError(f"{t.id} ({gen.__name__}): reference answered {answer!r}, world says {truth!r}")
                t.answer, t.state = answer, diff(world, scratch)
                t.min_calls, t.reference = len(c.calls), c.calls
                t.tools = sorted({f"{x['package']}/{x['tool']}" for x in c.calls})
                if (schema is DONE) != bool(t.state):
                    raise AssertionError(f"{t.id} ({gen.__name__}): a write task must change the world, a read must not")
            tasks.append(t)
            n += 1
    return tasks


def _article(title: str) -> str:
    return ("an " if title[0] in "AEIOU" else "a ") + title


def select(tasks: list[Task], prefixes: list[str] | None) -> list[Task]:
    if not prefixes:
        return tasks
    return [t for t in tasks if any(t.id.startswith(p) for p in prefixes)]


def dump(tasks: list[Task]) -> str:
    return "\n".join(json.dumps(asdict(t), sort_keys=True) for t in tasks) + "\n"
