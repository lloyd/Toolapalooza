"""Tiers M and L: packages synthesized from vocabularies rather than written
by hand. They are product like the specs in packages/, fixed for every seed
(only the mess on them moves with the seed), and `tpz synth DIR` writes them
out as spec files to read."""
from functools import lru_cache
from pathlib import Path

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


# Tier X: namespaces drawn through a measured profile (profiles/*.toml), so
# the catalog has a real surface's shape: thousands of small namespaces, a
# few tools to an object, a long tail of domain verbs.

PROFILES = Path(__file__).resolve().parent.parent / "profiles"
PERCENTILES = (0.0, 0.25, 0.5, 0.75, 0.9, 0.95, 0.99, 1.0)

SUFFIXES = ["emea", "apac", "na", "latam", "core", "platform", "infra", "internal", "tools", "ops", "next", "v2",
            "legacy", "labs", "mobile", "web", "data", "ml", "growth", "ads", "pay", "trust", "edge", "partner",
            "studio", "prod", "corp", "eng", "field", "hq", "west", "east", "beta", "lite", "pro", "x", "one", "hub"]
MODIFIERS = ["all", "recent", "mine", "by_owner", "by_team", "raw", "full", "brief", "latest", "pending", "stale",
             "tree", "graph", "batch", "quick", "deep", "live", "cached", "weekly", "daily", "summary", "detail",
             "json", "csv", "since", "between", "top", "bottom", "open", "changed", "flat", "wide", "short", "long"]
VERBS = {
    "list": ["show", "export", "browse", "dump", "fetch", "scan", "audit", "enumerate", "report", "print", "view",
             "rank", "digest", "snapshot", "review", "monitor", "watch", "poll", "sample", "tail"],
    "get": ["show", "inspect", "explain", "trace", "resolve", "check", "preview", "peek", "render", "probe", "diff",
            "locate", "open", "cat", "info", "summarize", "whois", "lookup"],
    "search": ["find", "query", "lookup", "grep", "match", "discover", "filter", "seek", "hunt"],
    "count": ["count", "tally", "total", "stat", "measure", "size", "census", "volume"],
    "update": ["edit", "modify", "patch", "amend", "set", "revise", "touch", "write"],
    "create": ["add", "new", "register", "open", "file", "submit", "launch", "provision", "init", "spawn", "draft",
               "log", "record", "enroll"],
    "delete": ["remove", "purge", "drop", "destroy", "revoke", "retire", "erase", "expire", "discard"],
    "value": ["mark", "flag", "set", "move", "push", "promote", "transition", "flip", "force", "sync", "apply",
              "commit", "stage", "route", "defer", "queue", "stamp", "bump", "toggle", "switch", "run", "start"],
    "field": ["assign", "set", "change", "edit", "amend", "override", "rewrite", "adjust", "correct", "replace",
              "swap", "update", "fix", "move"],
}
# How often an operation keeps a common verb, from the profile's verb shares.
COMMON = {"list": [("list", 0.56), ("history", 0.03)],
          "get": [("describe", 0.55), ("status", 0.17), ("get", 0.07), ("metadata", 0.07), ("read", 0.04),
                  ("verify", 0.035)],
          "search": [("search", 0.18)], "count": [],
          "update": [("update", 0.5)], "create": [("create", 0.41), ("add", 0.07)],
          "delete": [("delete", 0.75), ("remove", 0.18)]}
FILLER = ["Requires an authenticated caller.", "Access is limited to what the calling user is permitted to see.",
          "Output is JSON unless another format is requested.", "Safe to retry.",
          "Results reflect the state at the time of the call and may lag recent writes by a few seconds.",
          "Identifiers are opaque strings and should be passed back exactly as they were returned.",
          "Fields that are not recognised should be ignored, so that additions do not break callers.",
          "Rate limits apply per caller and are shared with the other commands in this namespace.",
          "Owned by the {title} team; ask in their support channel before relying on undocumented behaviour.",
          "Prefer this over the older commands for {plural}, which are kept only for existing scripts.",
          "Use it when you need {plural} from {title} and nowhere else.",
          "For bulk work, call it once per {noun} and wait for each call to finish before the next.",
          "Changes are recorded in the audit log with the caller's identity.",
          "This command was generated from the service definition and is kept in step with it."]


FLAG_NAMES = ["reason", "request_id", "timeout_seconds", "no_cache", "trace", "profile", "retries", "quiet",
              "change_ticket", "priority_class", "caller", "cost_center", "deadline_ms", "debug", "cluster", "wait",
              "oncall_override", "experiment", "max_staleness_seconds", "span_parent"]


def profile(name: str = "enterprise") -> dict:
    import tomllib
    return tomllib.loads((PROFILES / f"{name}.toml").read_text())


def through(points, u: float, tail: float = 1.0) -> float:
    """The value at quantile u of a distribution known by its percentiles,
    interpolated on a log scale between them, as long-tailed counts want.
    `tail` bends the last stretch, from the 99th percentile to the maximum,
    which the percentiles leave open and the mean pins down."""
    import math
    for (p0, v0), (p1, v1) in zip(zip(PERCENTILES, points), zip(PERCENTILES[1:], points[1:])):
        if u <= p1:
            t = (u - p0) / (p1 - p0)
            t = t ** tail if p1 == 1.0 else t
            return math.exp(math.log(v0 + 1) + t * (math.log(v1 + 1) - math.log(v0 + 1))) - 1
    return points[-1]


def fit_tail(points, mean: float, least: int = 0, most: float = float("inf")) -> float:
    """The bend of the last stretch that brings the drawn mean to the reported one."""
    def drawn(tail):
        n = 20000
        return sum(min(most, max(least, round(through(points, (i + 0.5) / n, tail)))) for i in range(n)) / n
    lo, hi = 1.0, 200.0
    if drawn(lo) <= mean:
        return lo
    for _ in range(30):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if drawn(mid) > mean else (lo, mid)
    return hi


def _unit(rng) -> float:
    return rng.next() / 2 ** 64


def _verb(rng, op: str, taken: set, tail: str = "") -> str:
    """A verb for an operation: a common one as often as the profile says, a domain verb otherwise."""
    u, at = _unit(rng), 0.0
    for verb, share in COMMON.get(op, []):
        at += share
        if u < at and verb not in taken:
            taken.add(verb)
            return verb
    for _ in range(40):
        verb = rng.pick(VERBS[op]) + (f"_{tail}" if tail else "")
        verb += f"_{rng.pick(MODIFIERS)}" if rng.chance(0.3 if tail else 0.85) else ""
        verb += f"_{rng.pick(MODIFIERS)}" if rng.chance(0.2) else ""
        if verb not in taken:
            taken.add(verb)
            return verb
    verb = f"{op}_{len(taken)}"
    taken.add(verb)
    return verb


def _object(rng, kind, noun, title, want: int, scope: str, share: float, shares: dict, words_at, params_at) -> dict:
    """One object type with about `want` tools, their kinds in the profile's mix."""
    schema = SCHEMA[kind]
    keep = [f for f in schema if rng.chance(0.7)] or list(schema)[:2]
    fields = {f: _api(f, schema[f], "kebab") for f in keep}
    strs = [f for f in keep if schema[f] == "str"]
    enums = [(f, v) for f in keep if schema[f].startswith("enum:") for v in schema[f][5:].split(",")]
    mirror = rng.chance(0.05)
    reads = ["list", "get"] + (["search"] if strs else []) + ["count"]
    plural = noun[:-1] + "ies" if noun.endswith("y") and noun[-2] not in "aeiou" else \
        noun + ("es" if noun.endswith(("s", "x", "ch", "sh")) else "s")
    text = {"noun": noun.replace("_", " "), "plural": plural.replace("_", " "), "title": title}
    text["Plural"] = text["plural"].capitalize()
    ops, verbs, actions, lists, taken = [], {}, [], [], set()
    create = shares["create"] * 1.6  # one to an object at most, so offered more often than it lands
    # Reads run out on a big object and its later tools become updates, so updates are offered less often.
    kinds = [("read", shares["read"] + 0.1), ("update", shares["update"] + shares.get("mutate", 0) - 0.1),
             ("create", create), ("delete", shares["delete"])]
    for _ in range(want):
        u, at, pick = _unit(rng) * sum(w for _, w in kinds), 0.0, "read"
        for k, w in kinds:
            at += w
            if u < at:
                pick = k
                break
        if mirror or (pick == "create" and "create" in ops) or (pick == "delete" and "delete" in ops):
            pick = "read"
        left = [op for op in reads if op not in ops]
        if pick == "read" and not left:
            if enums:
                f, v = rng.pick(enums)
                lists.append({"name": _verb(rng, "list", taken, v), "where": {f: v}})
            pick = "" if enums or mirror else "update"
        if pick == "read":
            # list and describe lead, as they do in the profile's verbs
            op = left[0] if rng.chance(0.7) else rng.pick(left)
            ops.append(op)
            verbs[op] = _verb(rng, op, taken)
        elif pick in ("create", "delete"):
            ops.append(pick)
            verbs[pick] = _verb(rng, pick, taken)
        elif pick == "update":
            if "update" not in ops and rng.chance(0.2):
                ops.append("update")
                verbs["update"] = _verb(rng, "update", taken)
            elif enums and rng.chance(0.5):
                f, v = rng.pick(enums)
                actions.append({"name": _verb(rng, "value", taken, v), "set": {f: v},
                                "description": f"Set a {text['noun']}'s {fields[f]} to {v}."})
            else:
                f = rng.pick(keep)
                actions.append({"name": _verb(rng, "field", taken, f), "params": [f],
                                "description": f"Change a {text['noun']}'s {fields[f]}."})
    if not ops and not actions and not lists:
        ops, verbs = ["list"], {"list": "list"}
    r = {"kind": kind, "noun": noun, "plural": plural, "fields": fields, "ops": ops, "verbs": verbs,
         "filters": [f for f in keep if schema[f].startswith(("enum:", "ref:")) and rng.chance(0.6)]}
    if "search" in ops:
        r["search"] = strs
    if mirror:
        r["mirror"] = True
    if "create" in ops:
        r["required"] = strs[:1]
    if actions:
        r["actions"] = actions
    if lists:
        r["lists"] = lists
    if scope:
        r["view"], r["share"] = scope, share
    describe, notes = {}, {}
    for op, pool in (("list", LIST_TEXT), ("get", GET_TEXT), ("create", CREATE_TEXT), ("update", UPDATE_TEXT),
                     ("delete", DELETE_TEXT)):
        if op in ops and rng.chance(0.5):
            describe[op] = rng.pick(pool).format(**text)
    for key in ops + [a["name"] for a in actions + lists]:
        have = (len(describe.get(key, "").split()) or 9) + (7 if scope else 0)
        want_words, pad = min(300, round(words_at(_unit(rng)))), []
        while have + sum(len(p.split()) for p in pad) < want_words - 4:
            pad.append((LONG_TEXT if want_words > 80 and rng.chance(0.3) else rng.pick(FILLER)).format(**text))
        if pad:
            notes[key] = " ".join(pad)
    if describe:
        r["describe"] = describe
    if notes:
        r["notes"] = notes
    # Handling flags, until each tool takes about as many parameters as the profile's do.
    writes = ("create", "update", "delete")
    r["dry_run"], r["explain"] = rng.chance(0.95), True
    have = {op: len(r["filters"]) + (op == "search") for op in ("list", "search", "count")}
    have |= {"get": 1, "delete": 1 + r["dry_run"], "create": len(keep) + r["dry_run"],
             "update": 1 + len(keep) + r["dry_run"]}
    have |= {a["name"]: 1 + len(a.get("params", [])) + r["dry_run"] for a in actions}
    have |= {x["name"]: max(0, len(r["filters"]) - 1) for x in lists}
    flags = {}
    for key in ops + [a["name"] for a in actions + lists]:
        more = min(len(FLAG_NAMES), round(params_at(_unit(rng)))) - have[key]
        if more > 0:
            flags[key] = rng.sample(FLAG_NAMES, more)
    if flags:
        r["flags"] = flags
    return r


@lru_cache(maxsize=None)
def enterprise(name: str = "enterprise") -> tuple:
    """Tier X's namespaces, drawn through the profile's percentiles. Fixed: no seed."""
    prof = profile(name)
    dist, shares = prof["surface"]["distributions"], prof["surface"]["operations"]
    means = prof["surface"]["means"]
    bend = {k: fit_tail(dist[k], means[k], 0 if k == "description_words" else 1,
                        300 if k == "description_words" else float("inf"))
            for k in ("objects_per_namespace", "tools_per_object", "description_words")}
    bend["domain_parameters"] = fit_tail(dist["domain_parameters"], means["domain_parameters"], 0, len(FLAG_NAMES))
    areas = [a for a in AREAS if len(a[2]) < len(SCHEMA)]
    taken = {s["name"] for s in specs()} | {"workspace", "tracker", "people", "billing", "code", "crm"}
    out = []
    for i in range(prof["surface"]["namespaces"] - 6):
        r = Rng("enterprise", name, i)
        area, about, kinds = areas[i % len(areas)]
        while True:
            ns = _brand(r, set()) if r.chance(0.45) else f"{area.lower()}-{r.pick(SUFFIXES)}"
            ns += f"-{r.pick(SUFFIXES)}" if ns in taken else ""
            if ns not in taken:
                taken.add(ns)
                break
        title = ns.replace("-", " ").title()
        scoped = r.chance(SCOPED)
        share = r.pick([0.05, 0.1, 0.2, 0.3, 0.5])
        style = {"naming": "kebab", "ids": r.pick(["prefixed", "numeric", "opaque"]),
                 "dates": r.pick(["iso", "unix", "us"]), "paging": r.pick(["cursor", "page", "offset"]),
                 "page_size": r.pick([10, 20, 25, 50, 100]), "errors": r.pick(["object", "flag", "text"]),
                 "money": r.pick(["decimal", "cents"])}
        objects = max(1, round(through(dist["objects_per_namespace"], _unit(r), bend["objects_per_namespace"])))
        combos = [(q, k, b) for q in QUALIFIERS for k in kinds for b in NOUNS[k]]
        r.shuffle(combos)
        combos.sort(key=lambda c: QUALIFIERS.index(c[0]) // 8)
        resources = {}
        for q, kind, base in combos:
            if len(resources) >= objects:
                break
            noun = f"{q}_{base}" if q else base
            if noun in resources:
                continue
            want = max(1, round(through(dist["tools_per_object"], _unit(r), bend["tools_per_object"])))
            scope = q if q in VIEWS else (ns if scoped else "")
            resources[noun] = _object(r, kind, noun, title, want, scope, VIEW_SHARE_X if q in VIEWS else share,
                                      shares, lambda u: through(dist["description_words"], u, bend["description_words"]),
                                      lambda u: through(dist["domain_parameters"], u, bend["domain_parameters"]))
        out.append({"format": 1, "tier": "X", "name": ns, "title": title,
                    "description": about + (" Holds only the records this group works with." if scoped else ""),
                    "mess": {"missing_description": 0.05, "autogen_description": 0.08},
                    "style": style, "resources": resources})
    return tuple(out)


VIEW_SHARE_X = 0.4
SCOPED = 0.6  # the share of namespaces that hold one group's slice of the records
