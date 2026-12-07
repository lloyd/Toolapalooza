"""Real API descriptions to package specs: the pipeline that seeds packages
from public OpenAPI documents. It keeps what makes real catalogs real (the
operation names, the description wording, the parameter shapes that map)
and maps each path onto a world entity, so every imported tool works."""
import json
import re

from .synth import NOUNS
from .world import SCHEMA

KIND_OF = {n: k for k, nouns in NOUNS.items() for n in nouns} | {k: k for k in SCHEMA}

# Parameter names real APIs use for the world's fields.
FIELD_WORDS = {
    "status": ["state", "status"], "assignee": ["assignee", "assigned_to", "owner"], "title": ["title", "subject"],
    "name": ["name", "display_name", "full_name", "login"], "email": ["email", "email_address", "mail"],
    "amount": ["amount", "total", "amount_due"], "start": ["start", "start_time", "starts_at", "start_date"],
    "priority": ["priority", "severity_level"], "body": ["body", "text", "content", "message"],
    "author": ["author", "creator", "created_by", "user"], "repo": ["repo", "repository"],
    "customer": ["customer", "account", "client"], "created": ["created", "created_at", "creation_date"],
}

HTTP_OPS = {"get": "read", "post": "create", "put": "update", "patch": "update", "delete": "delete"}


def _singular(word: str) -> str:
    if word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith(("sses", "xes", "ches", "shes")):
        return word[:-2]
    return word[:-1] if word.endswith("s") and not word.endswith("ss") else word


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", re.sub(r"([a-z])([A-Z])", r"\1_\2", s).lower()).strip("_")


def _field(kind: str, param: str) -> str | None:
    p = _norm(param)
    for f in SCHEMA[kind]:
        if p in (f, f + "_id", f + "_ids") or p in FIELD_WORDS.get(f, []):
            return f
    return None


def _effect(kind: str, verb: str) -> dict | None:
    """close sets status closed; merge, merged; approve, approved."""
    forms = {verb, verb + "d", verb + "ed", verb[:-1] + "ied", verb + verb[-1:] + "ed"}
    for f, t in SCHEMA[kind].items():
        if t.startswith("enum:"):
            hit = forms & set(t[5:].split(","))
            if hit:
                return {f: sorted(hit)[0]}
    return None


def _params(op: dict, doc: dict) -> list[str]:
    names = [p.get("name", "") for p in op.get("parameters", []) if isinstance(p, dict)]
    body = op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema", {})
    if "$ref" in body:
        body = doc
        for part in op["requestBody"]["content"]["application/json"]["schema"]["$ref"].lstrip("#/").split("/"):
            body = body.get(part, {})
    return names + list(body.get("properties", {}))


def convert(doc: dict, name: str, tier: str = "L", vendor: str | None = None) -> tuple[dict, list[str]]:
    """A package spec from an OpenAPI 3 document, and the operations left out
    (with why). The vendor's name is replaced by the package's title."""
    title = name.capitalize()
    vendor = vendor or doc.get("info", {}).get("title", "").split(" ")[0]

    def scrub(text: str) -> str:
        text = " ".join((text or "").split())[:300]
        return re.sub(re.escape(vendor), title, text, flags=re.I) if vendor else text

    resources, skipped = {}, []
    for path, item in sorted(doc.get("paths", {}).items()):
        segs = [s for s in path.strip("/").split("/") if s]
        for method, op in sorted(item.items()):
            if method not in HTTP_OPS or not isinstance(op, dict):
                continue
            label = op.get("operationId") or f"{method} {path}"
            words = [i for i, s in enumerate(segs) if not s.startswith("{")]
            if not words:
                skipped.append(f"{label}: no resource in the path")
                continue
            last, item_path = words[-1], segs[-1].startswith("{")
            noun, action = segs[last], None
            nested = _singular(_norm(segs[last])) in KIND_OF
            if (not item_path and not nested and last > 0 and segs[last - 1].startswith("{") and method == "post"
                    and len(words) > 1):
                action, noun = segs[last], segs[words[-2]]
            noun = _singular(_norm(noun))
            kind = KIND_OF.get(noun) or next((KIND_OF[w] for w in reversed(noun.split("_")) if w in KIND_OF), None)
            if kind is None:
                skipped.append(f"{label}: no world entity for {noun!r}")
                continue
            if action:
                kind_op = None
            elif method == "get":
                params = {_norm(p) for p in _params(op, doc)}
                kind_op = "get" if item_path else ("search" if params & {"q", "query", "search"} else "list")
            elif method == "post" and item_path:
                skipped.append(f"{label}: a POST to one item that is not a named action")
                continue
            else:
                kind_op = HTTP_OPS[method]
            r = resources.setdefault(noun, {"kind": kind, "noun": noun, "fields": {}, "ops": [], "filters": [],
                                            "names": {}, "describe": {}})
            mapped = {}
            for p in _params(op, doc):
                f = _field(kind, p)
                if f and f not in mapped:
                    mapped[f] = p
            for f, p in mapped.items():
                r["fields"].setdefault(f, p)
            tool_name = re.sub(r"[^A-Za-z0-9_-]", "_", op.get("operationId") or f"{method}_{noun}")
            text = scrub(op.get("summary") or op.get("description") or "")
            if action:
                act = {"name": _norm(action), "description": text or f"{action} a {noun}."}
                effect = _effect(kind, act["name"])
                params = [f for f in mapped if SCHEMA[kind][f] != "str"][:2]
                if effect:
                    act["set"] = effect
                elif params:
                    act["params"] = params
                else:
                    skipped.append(f"{label}: no world change for the action {action!r}")
                    continue
                r.setdefault("actions", []).append(act)
                r["names"][act["name"]] = tool_name
                continue
            if kind_op in r["ops"]:
                skipped.append(f"{label}: a second {kind_op} for {noun}")
                continue
            r["ops"].append(kind_op)
            r["names"][kind_op] = tool_name
            if text:
                r["describe"][kind_op] = text
            if kind_op in ("list", "search"):
                r["filters"] += [f for f in mapped if f not in r["filters"]
                                 and SCHEMA[kind][f].startswith(("enum:", "ref:"))]
    for noun, r in list(resources.items()):
        if not r["ops"] and not r.get("actions"):
            del resources[noun]
            continue
        if not r["fields"]:
            r["fields"] = {f: f for f in list(SCHEMA[r["kind"]])[:2]}
        for act in r.get("actions", []):
            if "params" in act:
                for f in act["params"]:
                    r["fields"].setdefault(f, f)
        strs = [f for f in r["fields"] if SCHEMA[r["kind"]][f] == "str"]
        if "search" in r["ops"]:
            if not strs:
                r["ops"].remove("search")
            else:
                r["search"] = strs
        r["filters"] = [f for f in r["filters"] if f in r["fields"]]
        for k in ("names", "describe", "filters"):
            if not r[k]:
                del r[k]
    style = {"naming": "snake", "ids": "opaque", "dates": "iso", "paging": "cursor", "errors": "object"}
    spec = {"format": 1, "tier": tier, "name": name, "title": title,
            "description": scrub(doc.get("info", {}).get("description", "")) or f"{title}'s API.",
            "style": style, "resources": resources}
    return spec, skipped


def load_document(path: str) -> dict:
    with open(path) as f:
        text = f.read()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        raise SystemExit(f"{path}: give the OpenAPI document as JSON (convert YAML first)") from None
