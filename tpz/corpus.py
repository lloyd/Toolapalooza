"""Real API descriptions, fetched on demand and never committed. They feed
measurement (how messy real catalogs are, how far ours sit from them), not
the catalog itself, so one seed still gives one catalog on every machine.

The source is the APIs.guru OpenAPI directory, published under CC0."""
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path

INDEX = "https://api.apis.guru/v2/list.json"
MAX_BYTES = 3_000_000
METHODS = ("get", "post", "put", "patch", "delete")


def _get(url: str, limit: int | None = None) -> bytes:
    url = urllib.parse.quote(url, safe=":/?&=%")
    req = urllib.request.Request(url, headers={"User-Agent": "toolapalooza"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read() if limit is None else r.read(limit + 1)


def fetch(out: Path, count: int = 200, quiet: bool = False) -> int:
    """An evenly spaced sample of the directory's OpenAPI 3 documents, the
    same sample for everyone on the same index. Already-fetched files are kept."""
    out.mkdir(parents=True, exist_ok=True)
    index = json.loads(_get(INDEX))
    v3 = []
    for name in sorted(index):
        v = index[name]["versions"][index[name]["preferred"]]
        if str(v.get("openapiVer", "")).startswith("3") and v.get("swaggerUrl", "").endswith(".json"):
            v3.append((name, v["swaggerUrl"]))
    step = max(1, len(v3) // count)
    got = 0
    for name, url in v3[::step][:count]:
        path = out / (re.sub(r"[^A-Za-z0-9.-]+", "_", name) + ".json")
        if not path.exists():
            try:
                data = _get(url, MAX_BYTES)
                if len(data) > MAX_BYTES:
                    continue
                json.loads(data)
            except (OSError, ValueError) as e:
                if not quiet:
                    print(f"skipped {name}: {type(e).__name__}")
                continue
            path.write_bytes(data)
        got += 1
    return got


def _resolve(doc: dict, node, depth: int = 0):
    while isinstance(node, dict) and "$ref" in node and depth < 8:
        ref, depth = node["$ref"], depth + 1
        if not ref.startswith("#/"):
            return {}
        node = doc
        for part in ref[2:].split("/"):
            node = node.get(part.replace("~1", "/").replace("~0", "~"), {}) if isinstance(node, dict) else {}
    return node if isinstance(node, dict) else {}


def operations(doc: dict) -> list[dict]:
    """Every operation as a tool definition would show it: name, description
    and parameter names (path, query and top-level body properties)."""
    out = []
    for path, item in (doc.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        shared = item.get("parameters") or []
        for method, op in item.items():
            if method not in METHODS or not isinstance(op, dict):
                continue
            params = []
            for p in shared + (op.get("parameters") or []):
                p = _resolve(doc, p)
                if p.get("name") and p["name"] not in params:
                    params.append(p["name"])
            body = _resolve(doc, op.get("requestBody"))
            for media in (body.get("content") or {}).values():
                schema = _resolve(doc, (media or {}).get("schema"))
                params += [k for k in (schema.get("properties") or {}) if k not in params]
                break
            out.append({"name": op.get("operationId") or f"{method} {path}", "named": bool(op.get("operationId")),
                        "description": " ".join(str(op.get("summary") or op.get("description") or "").split()),
                        "params": params, "method": method})
    return out


def load(directory: Path) -> list[dict]:
    out = []
    for p in sorted(directory.glob("*.json")):
        try:
            out += [t | {"doc": p.stem} for t in operations(json.loads(p.read_text()))]
        except (ValueError, AttributeError):
            continue
    return out


def words(text: str) -> list[str]:
    return re.findall(r"[a-z]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", text or "").lower())


def restates(tool: dict) -> bool:
    """A description that only says the name again: every word of it is in
    the name, give or take a plural and the small words."""
    small = {"a", "an", "the", "of", "for", "to", "by", "in", "all", "and", "or", "with", "from", "on"}
    stem = lambda w: w[:-1] if w.endswith("s") and len(w) > 3 else w  # noqa: E731
    name = {stem(w) for w in words(tool["name"])}
    desc = [stem(w) for w in words(tool["description"]) if w not in small]
    return bool(desc) and all(w in name for w in desc)


def measure(tools: list[dict]) -> dict:
    """Rates over operations, pooled: what an agent facing all of these
    catalogs at once would meet."""
    n = len(tools)
    return {"tools": n,
            "missing_description": sum(1 for t in tools if not t["description"]) / n,
            "autogen_description": sum(1 for t in tools if restates(t)) / n,
            "bloated_schema": sum(1 for t in tools if len(t["params"]) >= 30) / n,
            "description_words": sum(len(words(t["description"])) for t in tools) / n,
            "params": sum(len(t["params"]) for t in tools) / n}
