"""Tiers M and L: packages synthesized from vocabularies rather than written
by hand. They are product like the specs in packages/, fixed for every seed
(only the mess on them moves with the seed), and `tpz synth DIR` writes them
out as spec files to read."""
from functools import lru_cache

from .rng import Rng
from .world import SCHEMA

# The kinds of thing each area of the company keeps, and what it calls them.
NOUNS = {
    "ticket": ["ticket", "issue", "case", "work_item", "task", "request", "incident", "bug", "story"],
    "person": ["user", "member", "agent", "employee", "contact", "profile", "collaborator", "staff_member"],
    "team": ["team", "group", "squad", "department", "unit", "crew"],
    "project": ["project", "initiative", "program", "workstream", "board", "portfolio_item"],
    "document": ["document", "page", "note", "article", "file", "doc", "report"],
    "message": ["message", "comment", "reply", "post", "chat_message", "notification", "memo"],
    "event": ["event", "meeting", "session", "appointment", "booking", "calendar_entry"],
    "invoice": ["invoice", "bill", "statement", "charge", "receivable"],
    "repo": ["repository", "repo", "codebase", "source", "module"],
    "pull_request": ["pull_request", "merge_request", "change", "patch", "review"],
    "deploy": ["deployment", "release", "rollout", "build", "pipeline_run"],
    "alert": ["alert", "alarm", "signal", "page", "monitor_hit"],
    "customer": ["customer", "account", "client", "organization", "company", "tenant"],
    "deal": ["deal", "opportunity", "quote", "pipeline_item", "proposal"],
    "candidate": ["candidate", "applicant", "recruit", "application", "referral"],
    "leave": ["leave", "time_off", "absence", "pto_request", "holiday_request"],
    "expense": ["expense", "reimbursement", "spend_item", "claim", "receipt"],
    "label": ["label", "tag", "category", "topic", "marker"],
    "sprint": ["sprint", "iteration", "cycle", "milestone", "timebox"],
    "channel": ["channel", "thread", "stream", "conversation", "space"],
    "room": ["room", "desk", "location", "venue", "meeting_space"],
    "webhook": ["webhook", "hook", "subscription", "callback", "integration"],
    "vendor": ["vendor", "supplier", "partner", "provider", "contractor"],
    "asset": ["asset", "device", "hardware_item", "machine", "laptop_record"],
}

QUALIFIERS = ["", "archived", "shared", "team", "org", "global", "legacy", "external", "internal", "nightly",
              "weekly", "starred", "recent", "assigned", "watched", "linked", "related", "default", "custom",
              "scheduled", "template", "imported", "exported", "public", "private", "my", "regional", "audit",
              "admin", "bulk", "batch", "tracked", "sandbox", "staging", "primary", "secondary", "child", "parent",
              "workspace", "personal", "favorite", "pinned", "flagged", "reviewed", "verified", "offline", "sponsored",
              "beta", "classic", "enterprise", "partner", "vendor", "customer", "inbound", "outbound", "queued",
              "synced", "mirrored", "historical", "upcoming", "quarterly", "escalated", "priority", "routed",
              "federated", "delegated", "local", "remote", "cached", "snapshot", "versioned", "annotated"]

# Real descriptions have a long tail (a tenth of them run past 70 words), and
# most of the extra length says nothing a caller can act on. These say only
# things that are true of every package.
NOTE_TEXT = ["Requires an authenticated caller.", "Part of the {title} public API.",
             "Access is limited to what the calling user is permitted to see.",
             "See the {title} developer guide for field definitions.",
             "Use this when you need {plural} from {title}."]
LONG_TEXT = ("{title} exposes {plural} as first-class objects. Each {noun} has a stable identifier that does not "
             "change over its lifetime and can be used to refer to it from other objects. Clients should treat "
             "identifiers as opaque strings, should not rely on the order of fields in a response, and should ignore "
             "fields they do not recognise, so that additions to the API do not break them.")
LIST_TEXT = ["Returns {plural} visible to the caller.", "Retrieve a paginated collection of {plural}.",
             "Fetch {plural} in {title}.", "Lists all {plural} the current user can see.",
             "Enumerate {plural}, newest last.", "Get {plural}. Supports filtering.", "{Plural} index."]
GET_TEXT = ["Fetch a single {noun}.", "Returns the {noun} with the given id.", "Retrieve {noun} details.",
            "Look up one {noun} in {title}.", "Get {noun} by identifier."]
CREATE_TEXT = ["Creates a new {noun}.", "Add a {noun} to {title}.", "Register a {noun}.", "Open a new {noun}."]
UPDATE_TEXT = ["Updates a {noun}. Only the fields sent are changed.", "Modify an existing {noun}.",
               "Patch {noun} fields.", "Edit a {noun} in {title}."]
DELETE_TEXT = ["Deletes a {noun}.", "Remove a {noun} permanently.", "Destroy the {noun}.", "Purge a {noun}."]

SYLLABLES = ["ar", "bel", "cor", "dan", "el", "fen", "gor", "hal", "il", "jun", "kel", "lor", "mar", "nor", "or",
             "pel", "quin", "ros", "sel", "tor", "ul", "vel", "wyn", "xan", "yor", "zel", "bri", "cal", "dex", "fio",
             "gra", "lum", "nex", "pra", "tal", "vor"]

# Areas of a company's software. Each synthesized package covers one.
AREAS = [
    ("Helpdesk", "Customer support cases, agents and replies.", ["ticket", "person", "team", "message", "customer"]),
    ("Analytics", "Dashboards, reports and the people who read them.", ["document", "person", "team", "project"]),
    ("Campaigns", "Marketing campaigns, audiences and sends.", ["message", "customer", "deal", "event", "label"]),
    ("Procurement", "Purchasing from suppliers and paying them.", ["vendor", "invoice", "expense", "person"]),
    ("Inventory", "Hardware, where it is and who holds it.", ["asset", "person", "room", "vendor"]),
    ("Security", "Security findings, alerts and access reviews.", ["alert", "repo", "person", "ticket", "team"]),
    ("Observability", "Logs, metrics, monitors and incident signals.", ["alert", "repo", "deploy", "person"]),
    ("Knowledge", "Wiki pages, articles and how-tos.", ["document", "person", "team", "label", "project"]),
    ("Finance", "Ledgers, receivables and spend.", ["invoice", "expense", "customer", "project", "vendor"]),
    ("Learning", "Courses, sessions and who attended them.", ["event", "person", "document", "team"]),
    ("Facilities", "Offices, rooms, desks and bookings.", ["room", "event", "person", "asset"]),
    ("Legal", "Contracts, matters and counterparties.", ["document", "customer", "vendor", "person", "deal"]),
    ("Travel", "Trips, bookings and travel spend.", ["event", "expense", "person", "vendor"]),
    ("Payroll", "Pay runs, time off and employee records.", ["person", "leave", "expense", "team"]),
    ("Chat", "Channels, threads and messages.", ["channel", "message", "person", "team"]),
    ("Forms", "Forms, submissions and reviewers.", ["document", "person", "message", "label"]),
    ("Signing", "Envelopes to sign and their signers.", ["document", "person", "customer", "deal"]),
    ("Storage", "Files, folders and sharing.", ["document", "person", "team", "label"]),
    ("Builds", "Continuous integration: builds, pipelines and artifacts.", ["deploy", "repo", "pull_request", "person"]),
    ("Registry", "Packages, images and their versions.", ["repo", "deploy", "person", "label"]),
    ("Flags", "Feature flags and their rollouts.", ["deploy", "repo", "label", "person", "customer"]),
    ("Status", "Public status pages and incidents.", ["alert", "message", "customer", "ticket"]),
    ("Oncall", "Schedules, escalations and pages.", ["alert", "person", "team", "event"]),
    ("Identity", "Directory users, groups and access.", ["person", "team", "asset", "webhook"]),
    ("Contracts", "Agreements, renewals and terms.", ["deal", "customer", "document", "invoice"]),
    ("Quotes", "Quotes, price books and approvals.", ["deal", "customer", "person", "document"]),
    ("Subscriptions", "Plans, subscriptions and renewals.", ["customer", "invoice", "deal", "label"]),
    ("Tax", "Tax filings, rates and documents.", ["invoice", "expense", "document", "vendor"]),
    ("Treasury", "Bank accounts, payments and cash.", ["invoice", "vendor", "expense", "customer"]),
    ("Recruiting", "Job openings, candidates and interviews.", ["candidate", "event", "person", "document"]),
    ("Onboarding", "New hire checklists and equipment.", ["person", "asset", "document", "ticket"]),
    ("Surveys", "Surveys, responses and results.", ["document", "person", "message", "team"]),
    ("Roadmaps", "Roadmap items, goals and sprints.", ["project", "sprint", "ticket", "label"]),
    ("Design", "Design files, reviews and comments.", ["document", "message", "person", "project"]),
    ("Webhooks", "Event subscriptions and deliveries.", ["webhook", "repo", "deploy", "alert"]),
    ("Expenses", "Cards, receipts and reimbursements.", ["expense", "person", "vendor", "project"]),
    ("Pipeline", "Leads, contacts and sales stages.", ["deal", "customer", "person", "event"]),
    ("Community", "Forums, posts and members.", ["message", "person", "channel", "label"]),
    ("Email", "Mailboxes, threads and drafts.", ["message", "person", "label", "channel"]),
    ("Calendar", "Calendars, events and rooms.", ["event", "room", "person", "team"]),
    ("Assets", "Asset lifecycle, warranties and audits.", ["asset", "vendor", "person", "expense"]),
    ("Reviews", "Performance reviews and feedback.", ["person", "document", "team", "message"]),
    ("Audit", "Audit logs and evidence.", ["document", "person", "alert", "ticket"]),
    ("Backups", "Backup jobs and restores.", ["deploy", "repo", "alert", "asset"]),
    ("Translation", "Strings, locales and translators.", ["document", "person", "label", "project"]),
    ("Partners", "Partner programs and referrals.", ["vendor", "deal", "customer", "person"]),
    ("Events", "Conferences, sessions and attendees.", ["event", "person", "customer", "room"]),
    ("Research", "User research studies and notes.", ["document", "customer", "person", "event"]),
    ("Data", "Datasets, jobs and lineage.", ["deploy", "repo", "document", "alert"]),
    ("Billing", "Usage, rating and invoices.", ["invoice", "customer", "deal", "label"]),
    ("Suite", "An all-in-one work platform.", list(SCHEMA)),
    ("Cloud", "Everything a cloud provider's console can do.", list(SCHEMA)),
    ("Hub", "One API for the whole business.", list(SCHEMA)),
    ("Portal", "The intranet portal.", ["document", "person", "event", "message", "team", "room"]),
]

# Qualifiers that promise a part of the whole. A resource named with one
# serves a fixed share of the records, as a real `archived_` or `sandbox_`
# endpoint would: the catalog grows by tools that look right and are not.
# None reads as a status, which would be a lie about the records it holds.
VIEWS = {"archived", "legacy", "external", "internal", "nightly", "weekly", "starred", "recent", "assigned",
         "watched", "scheduled", "template", "imported", "exported", "public", "private", "my", "regional",
         "sandbox", "staging", "secondary", "child", "personal", "favorite", "pinned", "flagged", "reviewed",
         "verified", "offline", "sponsored", "beta", "partner", "vendor", "customer", "inbound", "outbound",
         "queued", "historical", "upcoming", "quarterly", "escalated", "priority", "routed", "federated",
         "delegated", "local", "remote", "cached", "snapshot", "versioned", "annotated"}

# Tier M: 14 packages of about 190 tools. Tier L adds 3 of about 4,000, 12 of
# about 800 and 25 more of about 200: a long tail, as in real catalogs.
PLAN = [("M", 190)] * 14 + [("L", 4000)] * 3 + [("L", 800)] * 12 + [("L", 200)] * 25


def _brand(rng, taken) -> str:
    while True:
        name = "".join(rng.pick(SYLLABLES) for _ in range(rng.between(2, 3)))
        if name not in taken and len(name) >= 5:
            taken.add(name)
            return name


def _api(field: str, ftype: str, naming: str) -> str:
    words = field.split("_") + (["id"] if ftype.startswith("ref:") else ["ids"] if ftype.startswith("refs:") else [])
    if naming == "camel":
        return words[0] + "".join(w.capitalize() for w in words[1:])
    return "_".join(words)


def _resource(rng, kind, noun, title, naming, mirror) -> dict:
    schema = SCHEMA[kind]
    names = list(schema)
    keep = [f for f in names if rng.chance(0.7)] or names[:2]
    fields = {f: _api(f, schema[f], naming) for f in keep}
    strs = [f for f in keep if schema[f] == "str"]
    pickable = [f for f in keep if schema[f].startswith(("enum:", "ref:"))]
    ops = ["list", "get"]
    for op, p in (("search", 0.5), ("count", 0.4), ("create", 0.35), ("update", 0.35), ("delete", 0.25)):
        if op == "search" and not strs:
            continue
        if mirror and op not in ("search", "count"):
            continue
        if rng.chance(p):
            ops.append(op)
    plural = noun[:-1] + "ies" if noun.endswith("y") and noun[-2] not in "aeiou" else \
        noun + ("es" if noun.endswith(("s", "x", "ch", "sh")) else "s")
    # Drawn apart from rng, so tuning the wording leaves each package's shape alone.
    extra = Rng("synth-tune", title, noun)
    rng.sample(pickable, min(len(pickable), rng.between(0, 3)))  # keeps the draws where they were
    r = {"kind": kind, "noun": noun, "plural": plural, "fields": fields, "ops": ops,
         "filters": [f for f in pickable if extra.chance(0.8)]}
    if "search" in ops:
        r["search"] = strs
    if mirror:
        r["mirror"] = True
    if "create" in ops:
        r["required"] = strs[:1]
    words = {"noun": noun.replace("_", " "), "plural": plural.replace("_", " "), "title": title}
    words["Plural"] = words["plural"].capitalize()
    describe = {}
    for op, pool in (("list", LIST_TEXT), ("get", GET_TEXT), ("create", CREATE_TEXT), ("update", UPDATE_TEXT),
                     ("delete", DELETE_TEXT)):
        if op in ops and rng.chance(0.5):
            describe[op] = rng.pick(pool).format(**words)
            if extra.chance(0.1):
                describe[op] += " " + LONG_TEXT.format(**words)
            elif extra.chance(0.33):
                describe[op] += " " + extra.pick(NOTE_TEXT).format(**words)
    if describe:
        r["describe"] = describe
    enums = [f for f in keep if schema[f].startswith("enum:")]
    if enums and not mirror and rng.chance(0.3):
        f = rng.pick(enums)
        values = schema[f][5:].split(",")
        r["actions"] = [{"name": f"mark_{v}", "set": {f: v}, "description": f"Set a {words['noun']}'s {f} to {v}."}
                        for v in rng.sample(values, min(2, len(values)))]
    return r


def _count(r) -> int:
    return len(r["ops"]) + len(r.get("actions", []))


@lru_cache(maxsize=None)
def specs() -> tuple:
    """Every synthesized package spec, in tier order. Fixed: no seed."""
    rng = Rng("synth")
    taken = set()
    out = []
    big = [a for a in AREAS if len(a[2]) == len(SCHEMA)]
    rest = [a for a in AREAS if a not in big]
    for i, (tier, size) in enumerate(PLAN):
        area, about, kinds = big.pop(0) if size >= 4000 else rest.pop(0)
        r = Rng("synth", i)
        brand = _brand(rng, taken)
        style = {"naming": r.pick(["snake", "camel", "kebab"]), "ids": r.pick(["prefixed", "numeric", "opaque"]),
                 "dates": r.pick(["iso", "unix", "us"]), "paging": r.pick(["cursor", "page", "offset"]),
                 "page_size": r.pick([10, 20, 25, 50, 100]), "errors": r.pick(["object", "flag", "text"]),
                 "money": r.pick(["decimal", "cents"])}
        title = f"{brand.capitalize()} {area}"
        target = round(size * (0.8 + 0.4 * r.next() / 2 ** 64))
        resources, nouns, n = {}, set(), 0
        combos = [(q, k, b) for q in QUALIFIERS for k in kinds for b in NOUNS[k]]
        r.shuffle(combos)
        combos.sort(key=lambda c: QUALIFIERS.index(c[0]) // 8)
        for q, kind, base in combos:
            if n >= target:
                break
            noun = f"{q}_{base}" if q else base
            if noun in nouns:
                continue
            nouns.add(noun)
            res = _resource(r, kind, noun, title, style["naming"], r.chance(0.08))
            if q in VIEWS:
                res["view"] = q
                # A record made through a view might fall outside it and vanish from its maker.
                res["ops"] = [op for op in res["ops"] if op != "create"]
                res.pop("required", None)
            resources[noun] = res
            n += _count(res)
        out.append({"format": 1, "tier": tier, "name": brand, "title": title, "description": about,
                    "style": style, "resources": resources})
    return tuple(out)
