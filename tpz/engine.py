import base64
import copy
import dataclasses
import json
import re
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from datetime import datetime, timezone
from pathlib import Path

from .rng import Rng, seed_of
from .world import NOW, SCHEMA, SYNCED, World

PACKAGES_DIR = Path(__file__).resolve().parent.parent / "packages"

PREFIXES = {"person": "USR", "team": "TEAM", "project": "PRJ", "ticket": "TCK", "document": "DOC", "message": "MSG",
            "event": "EVT", "invoice": "INV", "repo": "REPO", "pull_request": "PR", "deploy": "DEP", "alert": "ALR",
            "customer": "CUS", "deal": "DEAL", "candidate": "CAN", "leave": "LV", "expense": "EXP", "label": "LBL",
            "sprint": "SPR", "channel": "CH", "room": "ROOM", "webhook": "HOOK", "vendor": "VEN", "asset": "AST"}

FORMAT = 1
TIERS = ("S", "M", "L", "X")
# Which specs a tier loads. S, M and L nest; X is S plus the namespaces drawn from a measured profile.
HOLDS = {"S": "S", "M": "SM", "L": "SML", "X": "SX"}
OPS = ("list", "get", "search", "count", "create", "update", "delete")
READ_OPS = ("list", "get", "search", "count")
SPEC_KEYS = {"format", "name", "title", "description", "tier", "style", "mess", "resources"}
RESOURCE_KEYS = {"kind", "names", "noun", "plural", "fields", "ops", "filters", "search", "required", "writable", "defaults",
                 "actions", "describe", "verbs", "mirror", "view", "share", "notes", "lists", "flags", "dry_run", "explain"}

# Planted defects and the share of tools each reaches at mess 3; the dial
# scales them linearly. The description and schema shares are the rates
# `tpz corpus measure` finds in real API descriptions; the rest cannot be read
# off a spec and are the design's proposals. Twins are mirror resources,
# present with this chance each.
MESS = {"missing_description": 0.19, "autogen_description": 0.15, "twins": 1.0, "versions": 0.05,
        "wrong_description": 0.01, "undocumented_paging": 0.20, "bloated_schema": 0.03}

# Optional parameters a bloated schema accepts and ignores, as real APIs do.
BLOAT = [("include_archived", "boolean"), ("locale", "string"), ("fields", "string"), ("expand", "string"),
         ("sort_order", "string"), ("trace_id", "string"), ("client_version", "string"), ("timezone", "string"),
         ("format", "string"), ("verbose", "boolean"), ("cache_ttl", "integer"), ("region", "string"),
         ("tenant_id", "string"), ("request_source", "string"), ("pretty", "boolean"), ("callback", "string"),
         ("api_version", "string"), ("include_meta", "boolean"), ("idempotency_key", "string"),
         ("highlight", "boolean"), ("view", "string"), ("depth", "integer"), ("since_version", "integer"),
         ("include_deleted", "boolean"), ("lang", "string"), ("annotate", "boolean"), ("compress", "boolean"),
         ("partition", "string"), ("consistency", "string"), ("hint", "string"), ("strict_mode", "boolean"),
         ("correlation_id", "string"), ("experimental", "boolean"), ("source_app", "string"), ("shard", "integer"),
         ("include_counts", "boolean")]

# Flags a tool may take that change how a call is handled and never what it
# does. Each is accepted, documented and without effect on the result.
FLAGS = {
    "reason": ("string", "A short note recorded in the audit log beside this call, for whoever reviews it later."),
    "request_id": ("string", "An id of your choosing, echoed in the server logs so the call can be traced."),
    "timeout_seconds": ("integer", "Give up after this many seconds and return an error. Defaults to 30."),
    "no_cache": ("boolean", "Bypass the read cache and ask the primary store, at some cost in latency."),
    "trace": ("boolean", "Record a full trace of this call for debugging; it does not change the result."),
    "profile": ("string", "The named credentials profile to call with, when you have more than one."),
    "retries": ("integer", "How many times to retry after a transient failure before giving up. Defaults to 2."),
    "quiet": ("boolean", "Leave warnings about this call out of the server logs."),
    "change_ticket": ("string", "The change ticket this call belongs to, recorded for audit and never checked."),
    "priority_class": ("string", "Scheduling class for the call: interactive (the default) or batch."),
    "caller": ("string", "The calling tool's name, used only for usage reports."),
    "cost_center": ("string", "The cost center charged for this call's compute. Defaults to the caller's own."),
    "deadline_ms": ("integer", "A hard deadline for the call, in milliseconds from when it is received."),
    "debug": ("boolean", "Keep extra detail about this call in the server logs for a day."),
    "cluster": ("string", "Send the call to this cluster instead of the default one. Results are the same."),
    "wait": ("boolean", "Wait for replicas to catch up before answering, so a later read sees this call."),
    "oncall_override": ("string", "The on-call engineer who approved a call made outside working hours."),
    "experiment": ("string", "An experiment name to tag this call with in usage data."),
    "max_staleness_seconds": ("integer", "The oldest replica, in seconds behind the primary, that may answer."),
    "span_parent": ("string", "The tracing span this call should be recorded under, if you are tracing."),
}

STYLES = {"naming": ("snake", "camel", "kebab"), "ids": ("prefixed", "numeric", "opaque"),
          "dates": ("iso", "unix", "us"), "paging": ("cursor", "page", "offset"),
          "errors": ("object", "flag", "text"), "money": ("decimal", "cents")}


class ToolError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    op: str
    kind: str
    action: dict = field(default_factory=dict)
    mirror: bool = False
    v1: str = ""
    v2: str = ""
    page_cap: int | None = None
    dead: bool = False
    ignored: frozenset = frozenset()
    resource: str = ""
    flags: frozenset = frozenset()
    dry: str = ""

    def definition(self) -> dict:
        return {"name": self.name, "description": self.description, "inputSchema": self.input_schema}


@dataclass
class Resource:
    name: str
    kind: str
    noun: str
    plural: str
    fields: dict
    ops: list
    filters: list
    search: list
    required: list
    writable: list
    defaults: dict
    actions: list
    describe: dict
    verbs: dict
    mirror: bool
    names: dict
    view: str = ""
    share: float = 0.4
    notes: dict = field(default_factory=dict)
    lists: list = field(default_factory=list)
    flags: dict = field(default_factory=dict)
    dry_run: bool = False
    explain: bool = False


VIEW_SHARE = 0.4


@lru_cache(maxsize=None)
def _in_view(res_view: str, kind: str, n: int, share: float = VIEW_SHARE) -> bool:
    return Rng("view", res_view, kind, n).chance(share)


class Package:
    """One package spec, served over any world. Tools have no code of their
    own: each is an operation on a resource, rendered in the package's style."""

    def __init__(self, spec: dict, seed: str = "dev", mess: int = 0, source: str = "spec"):
        if not 0 <= mess <= 3:
            raise ValueError("mess runs from 0 to 3")
        bad = set(spec) - SPEC_KEYS
        if bad:
            raise ValueError(f"{source}: unknown key {sorted(bad)[0]!r}")
        if spec.get("format") != FORMAT:
            raise ValueError(f"{source}: needs format = {FORMAT}")
        if spec.get("tier") not in TIERS:
            raise ValueError(f"{source}: tier must be one of {', '.join(TIERS)}")
        self.tier, self.seed, self.mess = spec["tier"], seed, mess
        self.shares = MESS | spec.get("mess", {})
        if set(self.shares) - set(MESS):
            raise ValueError(f"{source}: unknown defect {sorted(set(self.shares) - set(MESS))[0]!r}")
        self.name = spec["name"]
        self.title = spec.get("title", self.name)
        self.description = spec.get("description", "")
        self.style = {k: spec.get("style", {}).get(k, v[0]) for k, v in STYLES.items()}
        for k, allowed in STYLES.items():
            if self.style[k] not in allowed:
                raise ValueError(f"{self.name}: style.{k} must be one of {', '.join(allowed)}")
        self.page_size = spec.get("style", {}).get("page_size", 20)
        self.prefixes = PREFIXES | spec.get("style", {}).get("prefixes", {})
        self.resources = {}
        for k, r in spec.get("resources", {}).items():
            bad = set(r) - RESOURCE_KEYS
            if bad:
                raise ValueError(f"{source}: resources.{k} has unknown key {sorted(bad)[0]!r}")
            res = self._resource(k, r.get("kind", k), r)
            if res.mirror and not Rng("twin", seed, self.name, k).chance(self.shares["twins"] * mess / 3):
                continue
            self.resources[k] = res
        self.tools = {}
        for res in self.resources.values():
            for op in res.ops:
                self._add(self._tool(res, op))
            for act in res.actions:
                self._add(self._action_tool(res, act))
            for lst in res.lists:
                self._add(self._list_tool(res, lst))
        self.logical = {}
        if mess:
            self._plant()

    def _plant(self):
        """Puts this package's share of each defect on its tools, chosen by
        the seed. Every defect shows itself to a caller who probes."""
        scale = self.mess / 3
        sh = {k: v * scale for k, v in self.shares.items()}
        clean = {n: t.description for n, t in self.tools.items()}
        for name in list(self.tools):
            t = self.tools[name]
            rng = Rng("mess", self.seed, self.name, name)
            u_desc, u_wrong, u_ver, u_bloat, u_page = (rng.next() / 2 ** 64 for _ in range(5))
            if u_desc < sh["missing_description"]:
                t.description = ""
            elif u_desc < sh["missing_description"] + sh["autogen_description"]:
                t.description = " ".join(re.sub(r"([a-z])([A-Z])", r"\1 \2", name).replace("_", " ")
                                         .replace("-", " ").lower().split()).capitalize() + "."
            elif u_wrong < sh["wrong_description"]:
                others = sorted(n for n in clean if self.tools[n].op != t.op and clean[n])
                if others:  # a namespace of one tool has no other description to wear
                    t.description = clean[rng.pick(others)]
            if u_bloat < sh["bloated_schema"]:
                extra = rng.sample(BLOAT, rng.between(30, len(BLOAT)))
                props = t.input_schema["properties"]
                names = []
                for p, typ in extra:
                    pname = self.param(*p.split("_"))
                    if pname not in props:
                        props[pname] = {"type": typ}
                        names.append(pname)
                t.ignored = t.ignored | frozenset(names)
            if t.op in ("list", "search") and u_page < sh["undocumented_paging"]:
                t.page_cap = rng.between(max(2, self.page_size // 4), self.page_size - 1)
            if u_ver < sh["versions"] and not t.mirror:
                v2 = dataclasses.replace(t, name=self._versioned(name), description=clean[name],
                                         input_schema=copy.deepcopy(t.input_schema), page_cap=None)
                if v2.name in self.tools:
                    continue
                t.v1 = "partial" if t.op in READ_OPS and rng.chance(0.5) else "retired"
                t.v2 = v2.name
                self.tools[v2.name] = v2
                self.logical[name] = v2.name

    def _versioned(self, name: str) -> str:
        if self.style["naming"] == "camel":
            return name + "V2"
        return name + ("-v2" if self.style["naming"] == "kebab" else "_v2")

    def retired(self, name: str) -> "Package":
        """This package after a drift event: name now fails, naming the v2
        that replaces it. The original is left as it was."""
        t = self.tools[name]
        if not self.can_drift(name):
            raise ValueError(f"{self.name}: {name} cannot drift")
        p = copy.copy(self)
        p.tools, p.logical = dict(self.tools), dict(self.logical)
        v2 = dataclasses.replace(t, name=self._versioned(name))
        p.tools[name] = dataclasses.replace(t, v1="retired", v2=v2.name)
        p.tools[v2.name] = v2
        p.logical[name] = v2.name
        return p

    def outage(self, names) -> "Package":
        """This package with names down: each still listed as it was, failing
        every call with an error that points nowhere, so the work has to go
        another way. The original is left as it was."""
        p = copy.copy(self)
        p.tools = dict(self.tools)
        for name in names:
            p.tools[name] = dataclasses.replace(self.tools[name], dead=True)
        return p

    def route_around(self, name: str):
        """The live tools a caller can do name's work with when it is down, or
        None: a search, count or get through a list of the same records, and
        an action through an update that writes the same fields."""
        t = self.tools[name]
        if not self.can_drift(name):
            return None
        res = self.resources[t.resource]

        def live(op):
            return next((x.name for x in self.tools.values() if x.resource == t.resource and x.op == op
                         and not (x.v1 or x.dead or x.mirror or x.action.get("where"))), None)
        if t.op in ("search", "count", "get"):
            lst = live("list")
            return {"list": lst} if lst else None
        if t.op == "action":
            fields = list(t.action.get("params", [])) + list(t.action.get("set", {}))
            upd = live("update")
            return {"update": upd} if upd and all(f in res.writable for f in fields) else None
        return None

    def can_drift(self, name: str) -> bool:
        """Only a plain tool drifts: not a mirror, nor either side of a version."""
        t = self.tools[name]
        return not (t.mirror or t.v1 or t.v2 or name in self.logical.values()
                    or self._versioned(name) in self.tools)

    def resolve(self, name: str) -> str:
        """The working tool for a logical name: v2 where mess retired v1."""
        return self.logical.get(name, name)

    def _add(self, tool: Tool):
        if tool.name in self.tools:
            raise ValueError(f"{self.name}: two tools named {tool.name}")
        self.tools[tool.name] = tool

    def _resource(self, name, kind, r) -> Resource:
        if kind not in SCHEMA:
            raise ValueError(f"{self.name}: no entity type {kind!r}")
        fields = r["fields"]
        for f in fields:
            if f not in SCHEMA[kind]:
                raise ValueError(f"{self.name}: {kind} has no field {f!r}")
        noun = r.get("noun", name)
        mirror = r.get("mirror", False)
        ops = r.get("ops", list(READ_OPS) if mirror else ["list", "get"])
        for op in ops:
            if op not in OPS:
                raise ValueError(f"{self.name}: {kind} has unknown op {op!r}")
            if mirror and op not in READ_OPS:
                raise ValueError(f"{self.name}: {kind} is a mirror, so it can only be read")
        return Resource(name, kind, noun, r.get("plural", noun + "s"), fields, ops,
                        r.get("filters", []), r.get("search", []), r.get("required", []),
                        r.get("writable", list(fields)), r.get("defaults", {}), r.get("actions", []),
                        r.get("describe", {}), r.get("verbs", {}), mirror, r.get("names", {}), r.get("view", ""),
                        r.get("share", VIEW_SHARE), r.get("notes", {}), r.get("lists", []), r.get("flags", {}),
                        r.get("dry_run", False), r.get("explain", False))

    def name_for(self, verb: str, noun: str) -> str:
        words = verb.split("_") + noun.split("_")
        if self.style["naming"] == "camel":
            return words[0] + "".join(w.capitalize() for w in words[1:])
        if self.style["naming"] == "kebab":
            return "-".join(noun.split("_") + verb.split("_"))
        return "_".join(words)

    def param(self, *words) -> str:
        if self.style["naming"] == "camel":
            return words[0] + "".join(w.capitalize() for w in words[1:])
        return "_".join(words)

    def id_param(self, res: Resource) -> str:
        return "id" if self.style["naming"] == "kebab" else self.param(res.noun, "id")

    # Tool definitions

    def _tool(self, res: Resource, op: str) -> Tool:
        noun = res.plural if op in ("list", "search", "count") else res.noun
        props, required = {}, []
        if op in ("get", "update", "delete"):
            props[self.id_param(res)] = self._id_schema(res.kind, f"The {res.noun}'s id.")
            required.append(self.id_param(res))
        if op == "search":
            props["query"] = {"type": "string", "description": f"Text to find in {self._or(res, res.search)}."}
            required.append("query")
        if op in ("list", "search", "count"):
            for f in res.filters:
                props[res.fields[f]] = self._field_schema(res.kind, f, "Only " + res.plural + " with this value.")
        if op in ("list", "search"):
            props |= self._paging_schema()
        if op in ("create", "update"):
            for f in res.writable:
                props[res.fields[f]] = self._field_schema(res.kind, f)
            if op == "create":
                required += [res.fields[f] for f in res.required]
        text = res.describe.get(op) or self._describe(res, op)
        if res.view:
            text += f" A partial view: {res.view} records only."
        text += " " + res.notes[op] if res.notes.get(op) else ""
        name = res.names.get(op) or self.name_for(res.verbs.get(op, op), noun)
        if res.explain:
            for f in res.writable if op in ("create", "update") else []:
                props[res.fields[f]].setdefault("description", f"The {res.noun}'s {res.fields[f]}.".replace("_", " "))
        return self._decorate(res, op, Tool(name, text, _object(props, required), op, res.kind, mirror=res.mirror,
                                            resource=res.name), op in ("create", "update", "delete"))

    def _action_tool(self, res: Resource, act: dict) -> Tool:
        props = {self.id_param(res): self._id_schema(res.kind, f"The {res.noun}'s id.")}
        params = act.get("params", [])
        for f in params:
            props[res.fields[f]] = self._field_schema(res.kind, f)
        required = [self.id_param(res)] + [res.fields[f] for f in params]
        text = act.get("description") or f"{act['name'].capitalize()} a {res.noun}."
        if res.view:
            text += f" A partial view: {res.view} records only."
        text += " " + res.notes[act["name"]] if res.notes.get(act["name"]) else ""
        name = res.names.get(act["name"]) or self.name_for(act["name"], res.noun)
        return self._decorate(res, act["name"], Tool(name, text, _object(props, required), "action", res.kind, act,
                                                     resource=res.name), True)

    def _list_tool(self, res: Resource, lst: dict) -> Tool:
        """A list with some fields already fixed: `tickets-show-closed`."""
        for f in lst["where"]:
            if f not in res.fields:
                raise ValueError(f"{self.name}: {res.name} lists by {f!r}, which it does not have")
        props = {res.fields[f]: self._field_schema(res.kind, f, "Only " + res.plural + " with this value.")
                 for f in res.filters if f not in lst["where"]} | self._paging_schema()
        fixed = " and ".join(f"{res.fields[f]} is {v}" for f, v in lst["where"].items())
        text = lst.get("description") or f"List {res.plural} whose {fixed}."
        if res.view:
            text += f" A partial view: {res.view} records only."
        text += " " + res.notes[lst["name"]] if res.notes.get(lst["name"]) else ""
        return self._decorate(res, lst["name"], Tool(self.name_for(lst["name"], res.plural), text,
                                                     _object(props, []), "list", res.kind, lst, mirror=res.mirror,
                                                     resource=res.name), False)

    def _decorate(self, res: Resource, key: str, tool: Tool, write: bool) -> Tool:
        """Adds what a resource says its tools carry: a dry-run switch on writes and handling flags."""
        props = tool.input_schema["properties"]
        if write and res.dry_run:
            tool.dry = self.param("dry", "run")
            props[tool.dry] = {"type": "boolean",
                               "description": "Report what the call would do without changing anything."}
        names = []
        for flag in res.flags.get(key, []):
            if flag not in FLAGS:
                raise ValueError(f"{self.name}: {res.name} has unknown flag {flag!r}")
            name = self.param(*flag.split("_"))
            if name not in props:
                props[name] = {"type": FLAGS[flag][0], "description": FLAGS[flag][1]}
                names.append(name)
        tool.flags = frozenset(names)
        tool.ignored = tool.ignored | tool.flags
        return tool

    def _describe(self, res: Resource, op: str) -> str:
        paging = {"cursor": f"Returns up to {self.page_size} at a time; pass next_cursor back as cursor for more.",
                  "page": f"Pages are numbered from 1, at most {self.page_size} per page.",
                  "offset": f"Use offset and limit (at most {self.page_size}) to page through results."}
        paging = paging[self.style["paging"]]
        if op == "list":
            by = f" Filter by {self._or(res, res.filters)}." if res.filters else ""
            return f"List {res.plural}.{by} {paging}"
        if op == "search":
            return f"Search {res.plural} by text in {self._or(res, res.search)}, ignoring case. {paging}"
        if op == "count":
            by = f" Filter by {self._or(res, res.filters)}." if res.filters else ""
            return f"Count {res.plural}.{by}"
        if op == "get":
            return f"Get one {res.noun} by id."
        if op == "create":
            return f"Create a {res.noun}. Returns the new {res.noun}."
        if op == "update":
            return f"Change fields of a {res.noun}. Fields left out are unchanged."
        if op == "delete":
            return f"Delete a {res.noun} for good."
        raise ValueError(f"{self.name}: unknown op {op!r}")

    def _or(self, res, fields) -> str:
        names = [res.fields[f] for f in fields]
        return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]

    def _paging_schema(self) -> dict:
        n = self.page_size
        if self.style["paging"] == "cursor":
            return {"cursor": {"type": "string", "description": "next_cursor from the previous page."}}
        if self.style["paging"] == "page":
            return {"page": {"type": "integer", "minimum": 1},
                    self.param("per", "page"): {"type": "integer", "minimum": 1, "maximum": n}}
        return {"offset": {"type": "integer", "minimum": 0}, "limit": {"type": "integer", "minimum": 1, "maximum": n}}

    def _id_schema(self, kind: str, text: str = "") -> dict:
        s = {"type": "integer"} if self.style["ids"] == "numeric" else {"type": "string"}
        if self.style["ids"] == "prefixed":
            text = f"{text} Looks like {self.prefixes[kind]}-12.".strip()
        return s | ({"description": text} if text else {})

    def _field_schema(self, kind: str, f: str, text: str = "") -> dict:
        t = SCHEMA[kind][f]
        if t.startswith("ref:"):
            return self._id_schema(t[4:], text)
        if t.startswith("refs:"):
            return {"type": "array", "items": self._id_schema(t[5:])} | ({"description": text} if text else {})
        if t.startswith("enum:"):
            s = {"type": "string", "enum": t[5:].split(",")}
        elif t == "int":
            s = {"type": "integer"}
        elif t == "money":
            s = {"type": "integer", "description": "In cents."} if self.style["money"] == "cents" else \
                {"type": "number", "description": "In dollars."}
        elif t in ("date", "datetime"):
            s = {"type": "integer", "description": "Unix seconds."} if self.style["dates"] == "unix" else \
                {"type": "string", "description": _DATE_HINT[self.style["dates"], t]}
        else:
            s = {"type": "string"}
        if text:
            s["description"] = (s.get("description", "") + " " + text).strip()
        return s

    # Encoding between the world and this package's wire format

    def encode_id(self, kind: str, n: int):
        if self.style["ids"] == "numeric":
            return n
        if self.style["ids"] == "prefixed":
            return f"{self.prefixes[kind]}-{n}"
        return f"{self.prefixes[kind].lower()}_{seed_of(self.name, kind, n) & 0xFFFFFFFF:08x}"

    def decode_id(self, world: World, kind: str, value) -> int:
        bad = ToolError("invalid_id", f"{value!r} is not a valid {kind} id")
        if self.style["ids"] == "numeric":
            if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).isdigit():
                raise bad
            return int(value)
        if not isinstance(value, str):
            raise bad
        if self.style["ids"] == "prefixed":
            m = re.fullmatch(re.escape(self.prefixes[kind]) + r"-(\d+)", value)
            if not m:
                raise bad
            return int(m.group(1))
        if not re.fullmatch(re.escape(self.prefixes[kind].lower()) + r"_[0-9a-f]{8}", value):
            raise bad
        for n in world.table(kind):
            if self.encode_id(kind, n) == value:
                return n
        return -1

    def encode(self, kind: str, f: str, v):
        t = SCHEMA[kind][f]
        if v is None:
            return None
        if t.startswith("ref:"):
            return self.encode_id(t[4:], v)
        if t.startswith("refs:"):
            return [self.encode_id(t[5:], x) for x in v]
        if t == "money":
            return v if self.style["money"] == "cents" else round(v / 100, 2)
        if t in ("date", "datetime"):
            return _fmt_time(v, t, self.style["dates"])
        return v

    def decode(self, world: World, res: Resource, f: str, v):
        t, api = SCHEMA[res.kind][f], res.fields[f]
        if v is None and t.startswith("ref:"):
            return None
        if t.startswith("ref:"):
            return self._ref(world, t[4:], v, api)
        if t.startswith("refs:"):
            if not isinstance(v, list):
                raise ToolError("invalid_argument", f"{api} must be a list")
            return sorted({self._ref(world, t[5:], x, api) for x in v})
        if t.startswith("enum:"):
            if v not in t[5:].split(","):
                raise ToolError("invalid_argument", f"{api} must be one of {t[5:].replace(',', ', ')}")
            return v
        if t == "int":
            if isinstance(v, bool) or not isinstance(v, int):
                raise ToolError("invalid_argument", f"{api} must be an integer")
            return v
        if t == "money":
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ToolError("invalid_argument", f"{api} must be a number")
            return int(v) if self.style["money"] == "cents" else round(v * 100)
        if t in ("date", "datetime"):
            return _parse_time(v, t, self.style["dates"], api)
        if not isinstance(v, str):
            raise ToolError("invalid_argument", f"{api} must be a string")
        return v

    def _ref(self, world, kind, x, api):
        n = self.decode_id(world, kind, x)
        if world.get(kind, n) is None:
            raise ToolError("not_found", f"{api}: no {kind} {x!r}")
        return n

    def render(self, res: Resource, n: int, record: dict) -> dict:
        out = {"id": self.encode_id(res.kind, n)}
        for f, api in res.fields.items():
            out[api] = self.encode(res.kind, f, record.get(f))
        return out

    # Calls

    def call(self, world: World, name: str, args: dict):
        """Runs one tool call against the world. Returns the result object, or
        raises ToolError, which the caller renders with error()."""
        tool = self.tools.get(name)
        if tool is None:
            raise ToolError("unknown_tool", f"{self.name} has no tool {name!r}")
        if not isinstance(args, dict):
            raise ToolError("invalid_argument", "arguments must be an object")
        if tool.v1 == "retired":
            raise ToolError("deprecated", f"{name} was retired; use {tool.v2}")
        if tool.dead:
            raise ToolError("unavailable", f"{name} is not responding: the service behind it is down")
        kept = {k: v for k, v in args.items() if k not in tool.ignored}
        if tool.dry and kept.pop(tool.dry, False):
            out = self._call(world.copy(), tool, kept)  # on a copy, so nothing is changed
            return out | {tool.dry: True} if isinstance(out, dict) else out
        out = self._call(world.stale if tool.mirror else world, tool, kept)
        if tool.mirror:
            out = self._stamp(out)
        if tool.v1 == "partial":
            out = self._partial(out, tool)
        return out

    def _stamp(self, out):
        synced = _fmt_time(SYNCED, "datetime", self.style["dates"])
        for rec in _records(out):
            rec["synced_at"] = synced
        return out

    def _partial(self, out, tool):
        for rec in _records(out):
            for k in list(rec)[3:]:
                del rec[k]
        if isinstance(out, dict):
            out["deprecated"] = f"use {tool.v2}"
        return out

    def _call(self, world: World, tool: Tool, args: dict):
        known = set(tool.input_schema["properties"]) - tool.ignored
        extra = sorted(set(args) - known)
        if extra:
            raise ToolError("invalid_argument", f"unknown argument {extra[0]!r}; expected {', '.join(sorted(known))}")
        for r in tool.input_schema.get("required", []):
            if args.get(r) is None:
                raise ToolError("invalid_argument", f"missing required argument {r!r}")
        res = self.resources[tool.resource]
        if tool.op in ("list", "search"):
            return self._list(world, res, args, tool.op == "search", tool.page_cap, tool.action.get("where"))
        if tool.op == "count":
            match = self._fields(world, res, args, res.filters)
            return {"count": len(self._match(world, res, match))} | ({"view": res.view} if res.view else {})
        if tool.op == "create":
            record = {f: None for f in SCHEMA[res.kind]}
            for f, v in res.defaults.items():
                record[f] = _default(res.kind, f, v)
            record |= self._fields(world, res, args, res.writable)
            n = world.insert(res.kind, record)
            return self.render(res, n, record)
        n, record = self._target(world, res, args)
        if tool.op == "get":
            return self.render(res, n, record)
        if tool.op == "delete":
            del world.table(res.kind)[n]
            return {"deleted": True, "id": self.encode_id(res.kind, n)}
        if tool.op == "update":
            record |= self._fields(world, res, args, res.writable)
            return self.render(res, n, record)
        record |= self._fields(world, res, args, tool.action.get("params", []))
        for f, v in tool.action.get("set", {}).items():
            record[f] = _default(res.kind, f, v)
        return self.render(res, n, record)

    def _target(self, world, res, args):
        raw = args[self.id_param(res)]
        n = self.decode_id(world, res.kind, raw)
        record = world.get(res.kind, n)
        if record is None or (res.view and (res.kind, n) not in world.fresh
                              and not _in_view(res.view, res.kind, n, res.share)):
            raise ToolError("not_found", f"no {res.noun} {raw!r}")
        return n, record

    def _fields(self, world, res, args, allowed) -> dict:
        return {f: self.decode(world, res, f, args[res.fields[f]]) for f in allowed if res.fields[f] in args}

    def _match(self, world, res, match) -> list:
        return [(n, r) for n, r in sorted(world.table(res.kind).items())
                if (not res.view or (res.kind, n) in world.fresh or _in_view(res.view, res.kind, n, res.share)) and all(r.get(f) == v or (isinstance(r.get(f), list) and v in r[f]) for f, v in match.items())]

    def _list(self, world, res, args, search: bool, cap: int | None, fixed: dict | None = None) -> dict:
        out = self._rows(world, res, args, search, cap, fixed)
        if res.view:
            out["view"] = res.view
        return out

    def _rows(self, world, res, args, search: bool, cap: int | None, fixed: dict | None = None) -> dict:
        match = self._fields(world, res, args, res.filters) | (fixed or {})
        rows = self._match(world, res, match)
        if search:
            q = args["query"]
            if not isinstance(q, str) or not q.strip():
                raise ToolError("invalid_argument", "query must be a non-empty string")
            q = q.strip().casefold()
            rows = [(n, r) for n, r in rows if any(q in str(r.get(f) or "").casefold() for f in res.search)]
        start, size = self._page(args)
        if cap and size > cap:
            # Pages are numbered in the size actually served, so paging through still reaches every item.
            start = start // size * cap if self.style["paging"] == "page" else start
            size = cap
        items = [self.render(res, n, r) for n, r in rows[start:start + size]]
        more = start + size < len(rows)
        p = self.style["paging"]
        if p == "cursor":
            cursor = base64.urlsafe_b64encode(f"o:{start + size}".encode()).decode().rstrip("=") if more else None
            return {"items": items, "next_cursor": cursor}
        if p == "page":
            return {"data": items, "page": start // size + 1, self.param("per", "page"): size, "total": len(rows)}
        return {"results": items, "offset": start, "limit": size, "count": len(rows)}

    def _page(self, args) -> tuple[int, int]:
        n, p = self.page_size, self.style["paging"]
        if p == "cursor":
            c = args.get("cursor")
            if c is None:
                return 0, n
            try:
                raw = base64.urlsafe_b64decode(c + "=" * (-len(c) % 4)).decode()
                return int(raw.removeprefix("o:")), n
            except (ValueError, UnicodeDecodeError):
                raise ToolError("invalid_argument", "cursor is not one this server gave out") from None
        if p == "page":
            page, size = args.get("page", 1), args.get(self.param("per", "page"), n)
        else:
            page, size = None, args.get("limit", n)
        if not isinstance(size, int) or isinstance(size, bool) or not 1 <= size <= n:
            raise ToolError("invalid_argument", f"page size must be 1 to {n}")
        if page is not None:
            if not isinstance(page, int) or isinstance(page, bool) or page < 1:
                raise ToolError("invalid_argument", "page must be 1 or more")
            return (page - 1) * size, size
        off = args.get("offset", 0)
        if not isinstance(off, int) or isinstance(off, bool) or off < 0:
            raise ToolError("invalid_argument", "offset must be 0 or more")
        return off, size

    def error(self, e: ToolError):
        if self.style["errors"] == "object":
            return {"error": {"code": e.code, "message": e.message}}
        if self.style["errors"] == "flag":
            return {"ok": False, "error": e.message}
        return f"ERROR: {e.message}"


_DATE_HINT = {("iso", "date"): "A date, like 2026-03-16.", ("iso", "datetime"): "UTC, like 2026-03-16T09:00:00Z.",
              ("us", "date"): "A date, like 03/16/2026.", ("us", "datetime"): "UTC, like 03/16/2026 09:00."}
_FORMATS = {("iso", "date"): "%Y-%m-%d", ("iso", "datetime"): "%Y-%m-%dT%H:%M:%SZ",
            ("us", "date"): "%m/%d/%Y", ("us", "datetime"): "%m/%d/%Y %H:%M"}


def _fmt_time(v: int, t: str, style: str):
    if style == "unix":
        return v
    return datetime.fromtimestamp(v, timezone.utc).strftime(_FORMATS[style, t])


def _parse_time(v, t: str, style: str, api: str) -> int:
    if style == "unix":
        if isinstance(v, bool) or not isinstance(v, int):
            raise ToolError("invalid_argument", f"{api} must be unix seconds")
        return v
    try:
        return int(datetime.strptime(v, _FORMATS[style, t]).replace(tzinfo=timezone.utc).timestamp())
    except (TypeError, ValueError):
        raise ToolError("invalid_argument", f"{api} must look like {_DATE_HINT[style, t].split('like ')[1][:-1]}") \
            from None


def _default(kind: str, f: str, v):
    if v == "now":
        return NOW - NOW % 86_400 if SCHEMA[kind][f] == "date" else NOW
    if v == "none":
        return None
    return copy.deepcopy(v)


def _records(out) -> list[dict]:
    if not isinstance(out, dict):
        return []
    for key in ("items", "data", "results"):
        if isinstance(out.get(key), list):
            return out[key]
    return [out] if "id" in out else []


def _object(props: dict, required: list) -> dict:
    s = {"type": "object", "properties": props}
    if required:
        s["required"] = required
    return s


def load(seed: str = "dev", mess: int = 0, tier: str = "S", directory: Path = PACKAGES_DIR) -> dict[str, Package]:
    """Every package in the tier (tiers nest: S is in M, M is in L), with
    the seed's mess at this level."""
    from .synth import enterprise, specs
    if tier not in TIERS:
        raise ValueError(f"tier must be one of {', '.join(TIERS)}")
    found = [(tomllib.loads(p.read_text()), p.name) for p in sorted(directory.glob("*.toml"))]
    found += [(spec, f"synthesized {spec['name']}") for spec in specs()]
    if tier == "X":
        found += [(spec, f"profiled {spec['name']}") for spec in enterprise()]
    pkgs = {}
    for spec, source in found:
        if spec.get("tier") in HOLDS[tier]:
            pkg = Package(spec, seed, mess, source)
            if pkg.name in pkgs:
                raise ValueError(f"{source}: a second package named {pkg.name}")
            pkgs[pkg.name] = pkg
    return pkgs


def down(packages: dict, dead: list) -> dict:
    """A catalog with the tools named "package/tool" in dead failing."""
    out = dict(packages)
    by = {}
    for x in dead:
        pkg, tool = x.split("/")
        by.setdefault(pkg, []).append(tool)
    for pkg, tools in by.items():
        out[pkg] = packages[pkg].outage(tools)
    return out


def result_text(value) -> str:
    return value if isinstance(value, str) else json.dumps(value)
