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
    "repo": {"name": "str", "team": "ref:team", "language": "enum:python,go,rust,typescript,java",
             "visibility": "enum:public,internal,private", "stars": "int", "created": "date"},
    "pull_request": {"title": "str", "repo": "ref:repo", "author": "ref:person", "reviewer": "ref:person",
                     "status": "enum:open,merged,closed", "created": "datetime", "additions": "int"},
    "deploy": {"repo": "ref:repo", "version": "str", "environment": "enum:staging,production",
               "status": "enum:succeeded,failed,rolled_back", "started": "datetime", "deployer": "ref:person"},
    "alert": {"title": "str", "repo": "ref:repo", "severity": "enum:low,medium,high,critical",
              "status": "enum:open,acknowledged,resolved", "opened": "datetime", "assignee": "ref:person"},
    "customer": {"name": "str", "industry": "str", "plan": "enum:free,pro,enterprise", "owner": "ref:person",
                 "since": "date"},
    "deal": {"name": "str", "customer": "ref:customer", "owner": "ref:person",
             "stage": "enum:lead,qualified,proposal,won,lost", "value": "money", "close": "date"},
    "candidate": {"name": "str", "email": "str", "role": "str",
                  "stage": "enum:applied,screen,onsite,offer,hired,rejected", "recruiter": "ref:person",
                  "applied": "date"},
    "leave": {"person": "ref:person", "start": "date", "end": "date", "kind": "enum:vacation,sick,parental",
              "status": "enum:requested,approved,denied"},
    "expense": {"person": "ref:person", "amount": "money", "category": "enum:travel,meals,equipment,software,training",
                "status": "enum:submitted,approved,rejected,reimbursed", "submitted": "date", "project": "ref:project"},
    "label": {"name": "str", "color": "str", "project": "ref:project"},
    "sprint": {"name": "str", "project": "ref:project", "start": "date", "end": "date",
               "status": "enum:planned,active,closed"},
    "channel": {"name": "str", "topic": "str", "visibility": "enum:public,private", "owner": "ref:person"},
    "room": {"name": "str", "floor": "int", "seats": "int"},
    "webhook": {"url": "str", "repo": "ref:repo", "event": "enum:push,deploy,alert", "status": "enum:enabled,disabled"},
    "vendor": {"name": "str", "category": "str", "email": "str"},
    "asset": {"tag": "str", "kind": "enum:laptop,monitor,phone", "holder": "ref:person", "purchased": "date"},
}

SIZES = {"team": 6, "person": 48, "project": 12, "ticket": 240, "document": 90, "message": 300, "event": 60,
         "invoice": 80, "repo": 20, "pull_request": 150, "deploy": 120, "alert": 80, "customer": 14, "deal": 70,
         "candidate": 40, "leave": 90, "expense": 150, "label": 30, "sprint": 36, "channel": 24, "room": 8,
         "webhook": 30, "vendor": 15, "asset": 70}

# Twin mirrors serve the world as it was synced, a little under a week ago.
SYNCED = NOW - 6 * DAY + 3 * 3600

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
REPOS = ["api-gateway", "billing-service", "web-dashboard", "mobile-app", "search-indexer", "auth-service",
         "data-pipeline", "notifier", "image-resizer", "admin-console", "rate-limiter", "export-worker",
         "feature-flags", "audit-trail", "ledger", "scheduler", "sso-bridge", "metrics-agent", "docs-site",
         "importer"]
PR_VERBS = ["Bump", "Tidy", "Harden", "Cache", "Log", "Retry", "Validate", "Paginate", "Trace", "Batch"]
PR_THINGS = ["config loading", "startup checks", "error mapping", "token refresh", "health endpoint",
             "schema migration", "request parsing", "queue consumer", "feature toggles", "CSV writer",
             "webhook signing", "session cleanup", "thumbnail cache", "rate buckets", "audit events"]
SIGNALS = ["High latency", "Error rate spike", "Memory pressure", "Disk almost full", "Queue backlog",
           "Certificate expiring", "CPU saturation", "Failed health checks"]
INDUSTRIES = ["Logistics", "Biotech", "Healthcare", "Food", "Banking", "Media", "Logistics", "Aviation", "Steel",
              "Design", "Healthcare", "Hospitality", "Retail", "Real estate"]
PRODUCTS = ["renewal", "expansion", "pilot", "migration", "support plan"]
ROLES = ["Backend Engineer", "Frontend Engineer", "Data Scientist", "Product Designer", "Support Specialist",
         "Sales Engineer"]
COLORS = ["red", "orange", "yellow", "green", "teal", "blue", "purple", "grey"]
LABELS = ["bug", "chore", "security", "performance", "ux", "docs", "regression", "tech-debt", "customer",
          "flaky"]
CHANNELS = ["general", "random", "incidents", "deploys", "design", "hiring", "sales-wins", "support", "data",
            "mobile", "payments", "platform", "growth", "offsite", "books", "pets", "music", "running",
            "standups", "releases", "security", "oncall", "ask-it", "kudos"]
TOPICS = ["Company-wide news", "Anything goes", "Live incidents", "Deploy notifications", "Show your work",
          "Interview loops", "Celebrate wins", "Customer questions"]
ROOM_NAMES = ["Maple", "Cedar", "Birch", "Willow", "Aspen", "Elm", "Oak", "Pine"]
VENDORS = ["Northlight Cloud", "Paperclip Supply", "Quillon Legal", "Redwood Travel", "Silverline Catering",
           "Tidewater Hardware", "Umbra Security", "Vantage Recruiting", "Westgate Insurance", "Yarrow Design",
           "Zenith Telecom", "Ashford Payroll", "Brightline Training", "Copperfield Audit", "Dovetail Furniture"]


class World:
    """Every tool is a view over one of these. Entities are plain dicts keyed
    by type and integer id; ids are dense from 1 and new ones count up."""

    def __init__(self, data: dict, stale: "World | None" = None):
        self.data = data
        self.stale = stale
        self.fresh = set()  # (type, id) of records made in this copy: a view shows its own makings

    def copy(self) -> "World":
        """A copy to change. Its stale view is shared: mirrors never write."""
        w = World(copy.deepcopy(self.data), self.stale)
        w.fresh = set(self.fresh)
        return w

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
        self.fresh.add((kind, new))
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
    _generate_more(d, rng, names)
    w = World(d)
    w.stale = stale(w, seed)
    return w


def _generate_more(d, rng, staff):
    """Entity types added after the first release. Drawn after everything
    above from the same stream, so the earlier types stay byte-identical."""
    people = range(1, SIZES["person"] + 1)
    for i, name in enumerate(rng.sample(REPOS, SIZES["repo"]), 1):
        d["repo"][i] = {"name": name, "team": rng.between(1, SIZES["team"]),
                        "language": rng.pick(["python", "go", "rust", "typescript", "java"]),
                        "visibility": rng.pick(["internal", "internal", "private", "public"]),
                        "stars": rng.between(0, 400), "created": _midnight(NOW - rng.between(60, 1500) * DAY)}
    titles = rng.sample([f"{v} {t}" for v in PR_VERBS for t in PR_THINGS], SIZES["pull_request"])
    for i, title in enumerate(titles, 1):
        author, reviewer = rng.sample(people, 2)
        d["pull_request"][i] = {"title": title, "repo": rng.between(1, SIZES["repo"]), "author": author,
                                "reviewer": reviewer, "status": rng.pick(["open", "open", "merged", "merged", "closed"]),
                                "created": NOW - rng.between(1, 45 * 24) * 3600, "additions": rng.between(3, 900)}
    for i in range(1, SIZES["deploy"] + 1):
        d["deploy"][i] = {"repo": rng.between(1, SIZES["repo"]),
                          "version": f"v{rng.between(1, 4)}.{rng.between(0, 19)}.{rng.between(0, 9)}",
                          "environment": rng.pick(["staging", "production"]),
                          "status": rng.pick(["succeeded", "succeeded", "succeeded", "failed", "rolled_back"]),
                          "started": NOW - rng.between(1, 30 * 24 * 60) * 60, "deployer": rng.pick(people)}
    # Repositories got their names in a drawn order, so a name finds its id here, never by its place in REPOS.
    repo_id = {r["name"]: i for i, r in d["repo"].items()}
    alert_titles = rng.sample([f"{s} on {r}" for s in SIGNALS for r in REPOS], SIZES["alert"])
    for i, title in enumerate(alert_titles, 1):
        d["alert"][i] = {"title": title, "repo": repo_id[title.split(" on ")[1]],
                         "severity": rng.pick(["low", "low", "medium", "high", "critical"]),
                         "status": rng.pick(["open", "acknowledged", "resolved", "resolved"]),
                         "opened": NOW - rng.between(1, 20 * 24 * 60) * 60, "assignee": rng.pick(people)}
    for i, name in enumerate(CUSTOMERS, 1):
        d["customer"][i] = {"name": name, "industry": INDUSTRIES[i - 1], "plan": rng.pick(["free", "pro", "enterprise"]),
                            "owner": rng.pick(people), "since": _midnight(NOW - rng.between(30, 1800) * DAY)}
    deal_names = rng.sample([f"{c} {p}" for c in CUSTOMERS for p in PRODUCTS], SIZES["deal"])
    for i, name in enumerate(deal_names, 1):
        customer = next(c for c in range(len(CUSTOMERS), 0, -1) if name.startswith(CUSTOMERS[c - 1] + " "))
        d["deal"][i] = {"name": name, "customer": customer, "owner": rng.pick(people),
                        "stage": rng.pick(["lead", "qualified", "proposal", "proposal", "won", "lost"]),
                        "value": rng.between(50, 2000) * 10_000, "close": _midnight(NOW + rng.between(-90, 120) * DAY)}
    pool = [f"{f} {l}" for f in FIRST for l in LAST if f"{f} {l}" not in staff]
    for i, name in enumerate(rng.sample(pool, SIZES["candidate"]), 1):
        d["candidate"][i] = {"name": name, "email": name.lower().replace(" ", ".") + "@mail.example.net",
                             "role": rng.pick(ROLES),
                             "stage": rng.pick(["applied", "screen", "screen", "onsite", "offer", "hired", "rejected"]),
                             "recruiter": rng.pick(people), "applied": _midnight(NOW - rng.between(1, 90) * DAY)}
    for i in range(1, SIZES["leave"] + 1):
        start = _midnight(NOW + rng.between(-60, 90) * DAY)
        d["leave"][i] = {"person": rng.pick(people), "start": start, "end": start + rng.between(0, 13) * DAY,
                         "kind": rng.pick(["vacation", "vacation", "vacation", "sick", "parental"]),
                         "status": rng.pick(["requested", "approved", "approved", "denied"])}
    for i in range(1, SIZES["expense"] + 1):
        d["expense"][i] = {"person": rng.pick(people), "amount": rng.between(500, 250_000),
                           "category": rng.pick(["travel", "meals", "equipment", "software", "training"]),
                           "status": rng.pick(["submitted", "submitted", "approved", "rejected", "reimbursed"]),
                           "submitted": _midnight(NOW - rng.between(0, 60) * DAY),
                           "project": rng.between(1, SIZES["project"])}
    for i in range(1, SIZES["label"] + 1):
        d["label"][i] = {"name": LABELS[(i - 1) % len(LABELS)], "color": rng.pick(COLORS),
                         "project": rng.between(1, SIZES["project"])}
    for i in range(1, SIZES["sprint"] + 1):
        project = (i - 1) % SIZES["project"] + 1
        start = _midnight(NOW + ((i - 1) // SIZES["project"] - 1) * 14 * DAY)
        d["sprint"][i] = {"name": f"{PROJECTS[project - 1]} sprint {(i - 1) // SIZES['project'] + 1}",
                          "project": project, "start": start, "end": start + 13 * DAY,
                          "status": ["closed", "active", "planned"][(i - 1) // SIZES["project"]]}
    for i, name in enumerate(CHANNELS, 1):
        d["channel"][i] = {"name": name, "topic": rng.pick(TOPICS), "visibility": rng.pick(["public", "public", "private"]),
                           "owner": rng.pick(people)}
    for i, name in enumerate(ROOM_NAMES, 1):
        d["room"][i] = {"name": name, "floor": rng.between(1, 4), "seats": rng.pick([4, 6, 8, 12, 20])}
    for i in range(1, SIZES["webhook"] + 1):
        repo = rng.between(1, SIZES["repo"])
        d["webhook"][i] = {"url": f"https://hooks.example.com/{d['repo'][repo]['name']}/{i}", "repo": repo,
                           "event": rng.pick(["push", "deploy", "alert"]), "status": rng.pick(["enabled", "enabled", "disabled"])}
    for i, name in enumerate(VENDORS, 1):
        d["vendor"][i] = {"name": name, "category": name.split(" ")[1].lower(),
                          "email": f"billing@{name.split(' ')[0].lower()}.example.org"}
    for i in range(1, SIZES["asset"] + 1):
        d["asset"][i] = {"tag": f"AST-{1000 + i}", "kind": rng.pick(["laptop", "laptop", "monitor", "phone"]),
                         "holder": rng.pick(people), "purchased": _midnight(NOW - rng.between(10, 1400) * DAY)}


# What a stale twin shows: records made since the last sync are missing, and
# these fields hold older values on a share of records.
STALE = {"ticket": ("created", {"status": 0.3, "assignee": 0.1, "priority": 0.15}),
         "invoice": ("issued", {"status": 0.3, "amount": 0.1}),
         "event": (None, {"start": 0.2}),
         "deal": ("close", {"stage": 0.3, "value": 0.1}),
         "alert": ("opened", {"status": 0.35, "severity": 0.1}),
         "pull_request": ("created", {"status": 0.3})}


def stale(world: World, seed: str) -> World:
    """The world as a twin mirror last synced it: a week old, deterministic per seed."""
    rng = Rng("stale", seed)
    w = world.copy()
    for kind, (born, fields) in STALE.items():
        t = w.table(kind)
        for i in sorted(t):
            r = t[i]
            if born and kind != "deal" and r[born] > SYNCED:
                del t[i]
                continue
            for f, share in fields.items():
                if rng.chance(share):
                    r[f] = _older(rng, kind, f, r[f])
    return w


def _older(rng, kind, f, v):
    ftype = SCHEMA[kind][f]
    if ftype.startswith("enum:"):
        return rng.pick([o for o in ftype[5:].split(",") if o != v])
    if ftype.startswith("ref:"):
        return rng.pick([i for i in range(1, SIZES[ftype[4:]] + 1) if i != v])
    if ftype == "money":
        return v + rng.pick([-1, 1]) * rng.between(1, 20) * 500
    if ftype == "datetime":
        return v + rng.pick([-2, -1, 1, 2]) * DAY
    raise ValueError(f"no older value for {kind}.{f}")


def _midnight(t: int) -> int:
    return t - t % DAY
