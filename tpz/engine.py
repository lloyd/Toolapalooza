import base64
import copy
import json
import re
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .rng import seed_of
from .world import NOW, SCHEMA, World

PACKAGES_DIR = Path(__file__).resolve().parent.parent / "packages"

PREFIXES = {"person": "USR", "team": "TEAM", "project": "PRJ", "ticket": "TCK", "document": "DOC", "message": "MSG",
            "event": "EVT", "invoice": "INV"}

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

    def definition(self) -> dict:
        return {"name": self.name, "description": self.description, "inputSchema": self.input_schema}


@dataclass
class Resource:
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


class Package:
    """One package spec, served over any world. Tools have no code of their
    own: each is an operation on a resource, rendered in the package's style."""

    def __init__(self, spec: dict):
        self.name = spec["name"]
        self.title = spec.get("title", self.name)
        self.description = spec.get("description", "")
        self.style = {k: spec.get("style", {}).get(k, v[0]) for k, v in STYLES.items()}
        for k, allowed in STYLES.items():
            if self.style[k] not in allowed:
                raise ValueError(f"{self.name}: style.{k} must be one of {', '.join(allowed)}")
        self.page_size = spec.get("style", {}).get("page_size", 20)
        self.prefixes = PREFIXES | spec.get("style", {}).get("prefixes", {})
        self.resources = {k: self._resource(k, r) for k, r in spec.get("resources", {}).items()}
        self.tools = {}
        for res in self.resources.values():
            for op in res.ops:
                self._add(self._tool(res, op))
            for act in res.actions:
                self._add(self._action_tool(res, act))

    def _add(self, tool: Tool):
        if tool.name in self.tools:
            raise ValueError(f"{self.name}: two tools named {tool.name}")
        self.tools[tool.name] = tool

    def _resource(self, kind, r) -> Resource:
        if kind not in SCHEMA:
            raise ValueError(f"{self.name}: no entity type {kind!r}")
        fields = r["fields"]
        for f in fields:
            if f not in SCHEMA[kind]:
                raise ValueError(f"{self.name}: {kind} has no field {f!r}")
        noun = r.get("noun", kind)
        return Resource(kind, noun, r.get("plural", noun + "s"), fields, r.get("ops", ["list", "get"]),
                        r.get("filters", []), r.get("search", []), r.get("required", []),
                        r.get("writable", list(fields)), r.get("defaults", {}), r.get("actions", []),
                        r.get("describe", {}), r.get("verbs", {}))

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
        noun = res.plural if op in ("list", "search") else res.noun
        props, required = {}, []
        if op in ("get", "update", "delete"):
            props[self.id_param(res)] = self._id_schema(res.kind, f"The {res.noun}'s id.")
            required.append(self.id_param(res))
        if op == "search":
            props["query"] = {"type": "string", "description": f"Text to find in {self._or(res, res.search)}."}
            required.append("query")
        if op in ("list", "search"):
            for f in res.filters:
                props[res.fields[f]] = self._field_schema(res.kind, f, "Only " + res.plural + " with this value.")
            props |= self._paging_schema()
        if op in ("create", "update"):
            for f in res.writable:
                props[res.fields[f]] = self._field_schema(res.kind, f)
            if op == "create":
                required += [res.fields[f] for f in res.required]
        text = res.describe.get(op) or self._describe(res, op)
        return Tool(self.name_for(res.verbs.get(op, op), noun), text, _object(props, required), op, res.kind)

    def _action_tool(self, res: Resource, act: dict) -> Tool:
        props = {self.id_param(res): self._id_schema(res.kind, f"The {res.noun}'s id.")}
        params = act.get("params", [])
        for f in params:
            props[res.fields[f]] = self._field_schema(res.kind, f)
        required = [self.id_param(res)] + [res.fields[f] for f in params]
        text = act.get("description") or f"{act['name'].capitalize()} a {res.noun}."
        return Tool(self.name_for(act["name"], res.noun), text, _object(props, required), "action", res.kind, act)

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

    def decode(self, world: World, kind: str, f: str, v):
        t, api = SCHEMA[kind][f], self.resources[kind].fields[f]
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

    def render(self, kind: str, n: int, record: dict) -> dict:
        res = self.resources[kind]
        out = {"id": self.encode_id(kind, n)}
        for f, api in res.fields.items():
            out[api] = self.encode(kind, f, record.get(f))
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
        known = set(tool.input_schema["properties"])
        extra = sorted(set(args) - known)
        if extra:
            raise ToolError("invalid_argument", f"unknown argument {extra[0]!r}; expected {', '.join(sorted(known))}")
        for r in tool.input_schema.get("required", []):
            if args.get(r) is None:
                raise ToolError("invalid_argument", f"missing required argument {r!r}")
        res = self.resources[tool.kind]
        if tool.op in ("list", "search"):
            return self._list(world, res, args, tool.op == "search")
        if tool.op == "create":
            record = {f: None for f in SCHEMA[res.kind]}
            for f, v in res.defaults.items():
                record[f] = _default(res.kind, f, v)
            record |= self._fields(world, res, args, res.writable)
            n = world.insert(res.kind, record)
            return self.render(res.kind, n, record)
        n, record = self._target(world, res, args)
        if tool.op == "get":
            return self.render(res.kind, n, record)
        if tool.op == "delete":
            del world.table(res.kind)[n]
            return {"deleted": True, "id": self.encode_id(res.kind, n)}
        if tool.op == "update":
            record |= self._fields(world, res, args, res.writable)
            return self.render(res.kind, n, record)
        record |= self._fields(world, res, args, tool.action.get("params", []))
        for f, v in tool.action.get("set", {}).items():
            record[f] = _default(res.kind, f, v)
        return self.render(res.kind, n, record)

    def _target(self, world, res, args):
        raw = args[self.id_param(res)]
        n = self.decode_id(world, res.kind, raw)
        record = world.get(res.kind, n)
        if record is None:
            raise ToolError("not_found", f"no {res.noun} {raw!r}")
        return n, record

    def _fields(self, world, res, args, allowed) -> dict:
        return {f: self.decode(world, res.kind, f, args[res.fields[f]]) for f in allowed if res.fields[f] in args}

    def _list(self, world, res, args, search: bool) -> dict:
        match = self._fields(world, res, args, res.filters)
        rows = [(n, r) for n, r in sorted(world.table(res.kind).items())
                if all(r.get(f) == v or (isinstance(r.get(f), list) and v in r[f]) for f, v in match.items())]
        if search:
            q = args["query"]
            if not isinstance(q, str) or not q.strip():
                raise ToolError("invalid_argument", "query must be a non-empty string")
            q = q.strip().casefold()
            rows = [(n, r) for n, r in rows if any(q in str(r.get(f) or "").casefold() for f in res.search)]
        start, size = self._page(args)
        items = [self.render(res.kind, n, r) for n, r in rows[start:start + size]]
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
    return copy.deepcopy(v)


def _object(props: dict, required: list) -> dict:
    s = {"type": "object", "properties": props}
    if required:
        s["required"] = required
    return s


def load(names: list[str] | None = None, directory: Path = PACKAGES_DIR) -> dict[str, Package]:
    paths = sorted(directory.glob("*.toml"))
    pkgs = {}
    for p in paths:
        pkg = Package(tomllib.loads(p.read_text()))
        if names is None or pkg.name in names:
            pkgs[pkg.name] = pkg
    return pkgs


def result_text(value) -> str:
    return value if isinstance(value, str) else json.dumps(value)
