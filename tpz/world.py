import copy
import json
from datetime import datetime, timezone

from .rng import Rng

# The backend has no clock: "now" is this constant, so every run sees the same world.
NOW = int(datetime(2026, 3, 16, 9, 0, tzinfo=timezone.utc).timestamp())
DAY = 86_400

# Field types: str, int, money (integer cents), date and datetime (epoch
# seconds), enum:<a,b,...>, ref:<type>, refs:<type>.
SCHEMA = {
    "person": {"name": "str", "email": "str", "title": "str", "team": "ref:team", "manager": "ref:person",
               "location": "str"},
    "team": {"name": "str", "lead": "ref:person"},
    "project": {"name": "str", "team": "ref:team", "status": "enum:active,paused,done", "due": "date"},
    "ticket": {"title": "str", "project": "ref:project", "assignee": "ref:person", "reporter": "ref:person",
               "status": "enum:open,in_progress,closed", "priority": "enum:low,medium,high,urgent",
               "created": "datetime", "points": "int"},
    "document": {"title": "str", "author": "ref:person", "project": "ref:project", "updated": "datetime",
                 "words": "int", "summary": "str"},
    "message": {"sender": "ref:person", "recipient": "ref:person", "sent": "datetime", "subject": "str",
                "body": "str"},
    "event": {"title": "str", "organizer": "ref:person", "attendees": "refs:person", "start": "datetime",
              "minutes": "int", "room": "str"},
    "invoice": {"customer": "str", "project": "ref:project", "owner": "ref:person", "amount": "money",
                "status": "enum:draft,sent,paid,overdue,void", "issued": "date", "due": "date"},
}

SIZES = {"team": 6, "person": 48, "project": 12, "ticket": 240, "document": 90, "message": 300, "event": 60,
         "invoice": 80}

FIRST = ["Ada", "Bea", "Cyrus", "Dana", "Eli", "Farah", "Gus", "Hana", "Ivo", "June", "Kofi", "Lena", "Milo",
         "Nadia", "Omar", "Priya", "Quinn", "Rosa", "Sami", "Tess", "Uma", "Viktor", "Wren", "Xia", "Yusuf",
         "Zoe", "Aria", "Bruno", "Chloe", "Dev", "Esme", "Felix"]
LAST = ["Abara", "Brandt", "Castillo", "Dimitrov", "Eriksen", "Fontaine", "Gallo", "Hoshino", "Ilunga",
        "Jansen", "Kowalski", "Laine", "Moreau", "Nakamura", "Okafor", "Petrov", "Quist", "Reyes", "Sato",
        "Tanaka", "Ueda", "Varga", "Weiss", "Yilmaz"]
TEAMS = ["Platform", "Payments", "Growth", "Mobile", "Data", "Support"]
TITLES = ["Engineer", "Senior Engineer", "Designer", "Product Manager", "Data Analyst", "Support Specialist"]
LOCATIONS = ["Berlin", "Toronto", "Austin", "Lisbon", "Nairobi", "Remote"]
PROJECTS = ["Atlas", "Beacon", "Cobalt", "Driftwood", "Ember", "Falcon", "Granite", "Harbor", "Iris", "Jetty",
            "Kestrel", "Lumen"]
VERBS = ["Fix", "Add", "Remove", "Speed up", "Document", "Refactor", "Investigate", "Upgrade", "Test", "Migrate"]
THINGS = ["login timeout", "CSV export", "retry logic", "dark mode", "rate limiter", "search ranking", "audit log",
          "billing webhook", "SSO redirect", "cache eviction", "image upload", "email digest", "pagination",
          "timezone handling", "error banner", "password reset"]
PLACES = ["the API", "the dashboard", "the mobile app", "the worker", "the admin panel", "the importer"]
DOC_KINDS = ["design doc", "launch plan", "retro notes", "runbook", "onboarding guide", "quarterly review",
             "API notes", "roadmap"]
EVENT_KINDS = ["sync", "planning", "demo", "retro", "design review", "kickoff"]
ROOMS = ["Maple", "Cedar", "Birch", "Willow", "Video call"]
CUSTOMERS = ["Acme Freight", "Bluewater Labs", "Cinder Health", "Dunmore Foods", "Elmwood Bank", "Foxglove Media",
             "Greyline Logistics", "Halcyon Air", "Ironbridge Steel", "Kiteworks Studio", "Lakeshore Clinics",
             "Meridian Hotels", "Oakridge Retail", "Pinecrest Realty"]
SUBJECTS = ["Quick question", "Status update", "Review request", "Heads up", "Can we sync?", "Notes from today",
            "Draft attached", "Following up", "Blocked on this", "Thanks!"]
BODIES = ["Could you take a look when you have a minute?", "This is ready for review.",
          "I moved the deadline by a week.", "Let's discuss at the next sync.", "The numbers look off to me.",
          "Shipping this tomorrow unless anyone objects.", "Can you add this to the agenda?",
          "I left comments in the doc."]


class World:
    """Every tool is a view over one of these. Entities are plain dicts keyed
    by type and integer id; ids are dense from 1 and new ones count up."""

    def __init__(self, data: dict):
        self.data = data

    def copy(self) -> "World":
        return World(copy.deepcopy(self.data))

    def table(self, kind: str) -> dict:
        return self.data[kind]

    def get(self, kind: str, id_: int) -> dict | None:
        return self.data[kind].get(id_)

    def find(self, kind: str, **match) -> list[tuple[int, dict]]:
        return [(i, r) for i, r in self.data[kind].items() if all(r.get(k) == v for k, v in match.items())]

    def one(self, kind: str, **match) -> tuple[int, dict]:
        found = self.find(kind, **match)
        if len(found) != 1:
            raise LookupError(f"{kind} {match}: {len(found)} matches")
        return found[0]

    def insert(self, kind: str, record: dict) -> int:
        new = max(self.data[kind], default=0) + 1
        self.data[kind][new] = record
        return new

    def canonical(self) -> str:
        return json.dumps(self.data, sort_keys=True)


def diff(before: World, after: World) -> list:
    """The state change between two worlds, canonically ordered. Created
    records are compared without their ids, since a harness may burn ids on
    scratch records it later deletes."""
    out = []
    for kind in SCHEMA:
        a, b = before.table(kind), after.table(kind)
        for i in sorted(a.keys() - b.keys()):
            out.append(["delete", kind, i])
        for i in sorted(b.keys() - a.keys()):
            out.append(["create", kind, b[i]])
        for i in sorted(a.keys() & b.keys()):
            for f in SCHEMA[kind]:
                if a[i].get(f) != b[i].get(f):
                    out.append(["update", kind, i, f, b[i].get(f)])
    return sorted(out, key=lambda c: json.dumps(c, sort_keys=True))


def generate(seed: str) -> World:
    rng = Rng("world", seed)
    d = {k: {} for k in SCHEMA}

    names = rng.sample([f"{f} {l}" for f in FIRST for l in LAST], SIZES["person"])
    for i, name in enumerate(names, 1):
        first, last = name.split(" ")
        d["person"][i] = {"name": name, "email": f"{first.lower()}.{last.lower()}@example.com",
                          "title": rng.pick(TITLES), "team": (i - 1) % SIZES["team"] + 1, "manager": None,
                          "location": rng.pick(LOCATIONS)}
    for t, name in enumerate(TEAMS, 1):
        members = [i for i, p in d["person"].items() if p["team"] == t]
        lead = members[0]
        d["team"][t] = {"name": name, "lead": lead}
        d["person"][lead]["title"] = "Engineering Manager"
        for m in members[1:]:
            d["person"][m]["manager"] = lead

    for i, name in enumerate(PROJECTS, 1):
        d["project"][i] = {"name": name, "team": rng.between(1, SIZES["team"]),
                           "status": rng.pick(["active", "active", "active", "paused", "done"]),
                           "due": _midnight(NOW + rng.between(-30, 120) * DAY)}

    titles = rng.sample([f"{v} {t} in {p}" for v in VERBS for t in THINGS for p in PLACES], SIZES["ticket"])
    for i, title in enumerate(titles, 1):
        project = rng.between(1, SIZES["project"])
        team = d["project"][project]["team"]
        crew = [p for p, r in d["person"].items() if r["team"] == team]
        d["ticket"][i] = {"title": title, "project": project, "assignee": rng.pick(crew),
                          "reporter": rng.between(1, SIZES["person"]),
                          "status": rng.pick(["open", "open", "open", "in_progress", "closed", "closed"]),
                          "priority": rng.pick(["low", "low", "medium", "medium", "high", "urgent"]),
                          "created": NOW - rng.between(1, 90 * 24) * 3600, "points": rng.pick([1, 2, 3, 5, 8])}

    doc_titles = rng.sample([f"{p} {k}" for p in PROJECTS for k in DOC_KINDS], SIZES["document"])
    for i, title in enumerate(doc_titles, 1):
        d["document"][i] = {"title": title, "author": rng.between(1, SIZES["person"]),
                            "project": PROJECTS.index(title.split(" ")[0]) + 1,
                            "updated": NOW - rng.between(1, 60 * 24) * 3600, "words": rng.between(200, 4000),
                            "summary": f"The {title.split(' ', 1)[1]} for project {title.split(' ')[0]}."}

    for i in range(1, SIZES["message"] + 1):
        sender, recipient = rng.sample(range(1, SIZES["person"] + 1), 2)
        d["message"][i] = {"sender": sender, "recipient": recipient, "sent": NOW - rng.between(1, 30 * 24 * 60) * 60,
                           "subject": rng.pick(SUBJECTS), "body": rng.pick(BODIES)}

    event_titles = rng.sample([f"{p} {k}" for p in PROJECTS for k in EVENT_KINDS], SIZES["event"])
    for i, title in enumerate(event_titles, 1):
        organizer = rng.between(1, SIZES["person"])
        others = rng.sample([p for p in range(1, SIZES["person"] + 1) if p != organizer], rng.between(1, 5))
        day = _midnight(NOW) + rng.between(-14, 21) * DAY
        d["event"][i] = {"title": title, "organizer": organizer, "attendees": sorted([organizer] + others),
                         "start": day + rng.between(16, 34) * 1800, "minutes": rng.pick([15, 30, 45, 60, 90]),
                         "room": rng.pick(ROOMS)}

    seen = set()
    while len(d["invoice"]) < SIZES["invoice"]:
        customer = rng.pick(CUSTOMERS)
        issued = _midnight(NOW - rng.between(0, 180) * DAY)
        if (customer, issued) in seen:
            continue
        seen.add((customer, issued))
        due = issued + 30 * DAY
        status = rng.pick(["draft", "sent", "sent", "paid", "paid", "paid", "void"])
        if status == "sent" and due < NOW:
            status = "overdue"
        d["invoice"][len(d["invoice"]) + 1] = {
            "customer": customer, "project": rng.between(1, SIZES["project"]), "owner": rng.between(1, SIZES["person"]),
            "amount": rng.between(200, 50_000) * 100 + rng.pick([0, 50, 99]), "status": status,
            "issued": issued, "due": due}
    return World(d)


def _midnight(t: int) -> int:
    return t - t % DAY
