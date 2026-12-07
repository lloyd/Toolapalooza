"""Package specs to TOML and back. The standard library reads TOML but does
not write it, and specs only need strings, numbers, booleans, lists and
tables, so this writes exactly that."""
import json
import tomllib


def _value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, list):
        return "[" + ", ".join(_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_key(k)} = {_value(x)}" for k, x in v.items()) + " }" if v else "{}"
    raise TypeError(f"cannot write {type(v).__name__} to a spec")


def _key(k: str) -> str:
    return k if k.replace("_", "").replace("-", "").isalnum() else json.dumps(k)


def dumps(spec: dict) -> str:
    lines = []
    for k in ("format", "tier", "name", "title", "description"):
        if k in spec:
            lines.append(f"{k} = {_value(spec[k])}")
    for k, v in spec.items():
        if k not in ("format", "tier", "name", "title", "description", "style", "resources", "mess"):
            lines.append(f"{_key(k)} = {_value(v)}")
    for table in ("style", "mess"):
        if spec.get(table):
            lines += ["", f"[{table}]"] + [f"{_key(k)} = {_value(v)}" for k, v in spec[table].items()]
    for name, r in spec.get("resources", {}).items():
        lines += ["", f"[resources.{_key(name)}]"] + [f"{_key(k)} = {_value(v)}" for k, v in r.items()]
    text = "\n".join(lines) + "\n"
    if tomllib.loads(text) != spec:
        raise ValueError(f"{spec.get('name')}: the spec does not survive a round trip")
    return text
