"""How a tier's catalog and a task set sit beside a measured profile
(profiles/*.toml): the same statistics, taken the same way, side by side."""
import json

from .engine import READ_OPS
from .synth import PERCENTILES, profile

PAGING = {"cursor", "page", "per_page", "perPage", "limit", "offset"}
SHOWN = (0.25, 0.5, 0.9, 0.99, 1.0)


def at(values: list, q: float) -> float:
    if not values:
        return 0
    values = sorted(values)
    x = q * (len(values) - 1)
    lo = int(x)
    hi = min(lo + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (x - lo)


def verb_of(pkg, tool) -> str:
    if tool.action.get("name"):
        return tool.action["name"]
    return pkg.resources[tool.resource].verbs.get(tool.op, tool.op)


def surface(packages: dict) -> dict:
    """The profile's surface statistics, measured on a catalog."""
    d = {k: [] for k in ("objects_per_namespace", "tools_per_namespace", "tools_per_object", "description_words",
                         "description_characters", "definition_tokens", "domain_parameters",
                         "required_parameters")}
    ops, verbs, missing, names, n, bare, dry = {}, {}, 0, 0, 0, 0, 0
    for p in packages.values():
        per = {}
        for t in p.tools.values():
            n += 1
            per[t.resource] = per.get(t.resource, 0) + 1
            d["description_words"].append(len(t.description.split()))
            d["description_characters"].append(len(t.description))
            d["definition_tokens"].append(len(json.dumps(t.definition())) // 4)
            props = t.input_schema.get("properties", {})
            d["domain_parameters"].append(len([k for k in props if k not in PAGING and (k in t.flags or k not in t.ignored)]))
            d["required_parameters"].append(len(t.input_schema.get("required", [])))
            kind = "read" if t.op in READ_OPS else "update" if t.op in ("update", "action") else t.op
            ops[kind] = ops.get(kind, 0) + 1
            v = verb_of(p, t)
            verbs[v] = verbs.get(v, 0) + 1
            missing += not t.description
            bare += not t.input_schema.get("required")
            dry += bool(t.dry)
            names += len(f"{p.name}.{t.name}")
        d["objects_per_namespace"].append(len(per))
        d["tools_per_namespace"].append(len(p.tools))
        d["tools_per_object"] += list(per.values())
    return {"namespaces": len(packages), "object_types": len(d["tools_per_object"]), "tools": n,
            "distinct_verbs": len(verbs), "definition_tokens_total": sum(d["definition_tokens"]),
            "name_tokens_total": names // 4, "missing_description": missing / n,
            "flags": {"no_required_parameter": bare / n, "dry_run": dry / n}, "distributions": d,
            "operations": {k: v / n for k, v in ops.items()}, "verbs": {k: v / n for k, v in verbs.items()}}


def usage(tasks: list) -> dict:
    return {"calls": [len(t.reference) for t in tasks],
            "distinct_commands": [len({(c["package"], c["tool"]) for c in t.reference})
                                  for t in tasks]}


def _row(label, want, got) -> str:
    cells = [f"{at(got, q):,.0f}" for q in SHOWN] + [f"{sum(got) / max(1, len(got)):,.1f}"]
    wanted = [f"{want[PERCENTILES.index(q)]:,.0f}" for q in SHOWN]
    return f"| {label} | {' / '.join(wanted)} | {' / '.join(cells[:-1])} | {cells[-1]} |"


def shape(packages: dict, tasks: list, name: str = "enterprise", label: str = "") -> str:
    prof = profile(name)
    want, got = prof["surface"], surface(packages)
    lines = [f"The catalog{label} beside the `{name}` profile", "",
             "| Count | Profile | Catalog |", "|---|---|---|"]
    for k in ("namespaces", "object_types", "tools", "distinct_verbs", "definition_tokens_total"):
        lines.append(f"| {k.replace('_', ' ').capitalize()} | {want[k]:,} | {got[k]:,} |")
    lines += [f"| Tokens to list every tool's name | - | {got['name_tokens_total']:,} |",
              f"| Tools with no description | - | {got['missing_description']:.1%} |", "",
              "| Per tool or namespace: p25 / p50 / p90 / p99 / max | Profile | Catalog | Catalog mean |",
              "|---|---|---|---|"]
    for k in got["distributions"]:
        lines.append(_row(k.replace("_", " ").capitalize(), want["distributions"][k], got["distributions"][k]))
    lines += ["", "| Share of tools | Profile | Catalog |", "|---|---|---|"]
    for k, v in want["operations"].items():
        lines.append(f"| {k.capitalize()} | {v:.1%} | {got['operations'].get(k, 0):.1%} |")
    for k in ("no_required_parameter", "dry_run"):
        lines.append(f"| {k.replace('_', ' ').capitalize()} | {want['flags'][k]:.1%} | {got['flags'][k]:.1%} |")
    for k, v in list(want["verbs"].items())[:8]:
        lines.append(f"| Verb `{k}` | {v:.1%} | {got['verbs'].get(k, 0):.1%} |")
    top = sum(got["verbs"].get(k, 0) for k in want["verbs"])
    lines.append(f"| The profile's 16 common verbs | {sum(want['verbs'].values()):.1%} | {top:.1%} |")
    if tasks:
        u, w = usage(tasks), prof["usage"]["distributions"]
        lines += ["", f"| Per request ({len(tasks)} tasks): p25 / p50 / p90 / p99 / max | Profile | Tasks | Tasks mean |",
                  "|---|---|---|---|", _row("Calls", w["calls"], u["calls"]),
                  _row("Distinct commands", w["distinct_commands"], u["distinct_commands"])]
    return "\n".join(lines)
