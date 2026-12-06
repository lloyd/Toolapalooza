import math
from collections import Counter

from . import engine
from .harness import Searcher
from .tasks import build

KS = (5, 10, 20)


def recall(seed: str, mess: int, tier: str = "S", task_set: str = "sweep") -> dict:
    """How much of each task's minimal tool set BM25 finds from the prompt
    alone, over the whole catalog: a model-free reading of what mess does to
    search."""
    packages = engine.load(seed, mess, tier)
    defs = [{"name": f"{p.name}__{t.name}", "description": f"[{p.title}] {t.description}"}
            for p in packages.values() for t in p.tools.values()]
    searcher = Searcher(defs)
    found = {k: [] for k in KS}
    for t in build(seed, packages, task_set):
        if t.unable:
            continue
        want = {x.replace("/", "__") for x in t.tools}
        ranked = [d["name"] for d in searcher.search(t.prompt.split(" team. ", 1)[-1], max(KS))]
        for k in KS:
            found[k].append(len(want & set(ranked[:k])) / len(want))
    return {"tools": len(defs), **{k: sum(v) / len(v) for k, v in found.items()}}


def probe(seed: str, messes=(0, 1, 2, 3), tier: str = "S", task_set: str = "sweep") -> str:
    lines = [f"BM25 recall of each task's minimal tool set, from its prompt ({task_set} set, tier {tier})", "",
             "| Mess | Tools | " + " | ".join(f"Recall@{k}" for k in KS) + " |",
             "|---|---|" + "---|" * len(KS)]
    for m in messes:
        r = recall(seed, m, tier, task_set)
        lines.append(f"| {m} | {r['tools']} | " + " | ".join(f"{100 * r[k]:.1f}%" for k in KS) + " |")
    return "\n".join(lines) + "\n"


def usage(seed: str, mess: int = 3, tier: str = "S", task_set: str = "streams") -> str:
    """How concentrated the reference programs' calls are across the catalog.
    The design targets 80% of calls on 2% of tools: without skew there is
    nothing for a harness that reshapes its surface to find."""
    packages = engine.load(seed, mess, tier)
    total = sum(len(p.tools) for p in packages.values())
    calls = Counter(f"{c['package']}/{c['tool']}" for t in build(seed, packages, task_set) for c in t.reference)
    n = sum(calls.values())
    counts = [c for _, c in calls.most_common()]
    top = max(1, math.ceil(0.02 * total))
    xs = [math.log(i + 1) for i in range(len(counts))]
    ys = [math.log(c) for c in counts]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / max(sum((x - mx) ** 2 for x in xs), 1e-9)
    return "\n".join([
        f"Reference calls on the {task_set} set, tier {tier}, mess {mess}", "",
        "| Measure | Value |", "|---|---|",
        f"| Tools in the catalog | {total} |",
        f"| Tools any reference calls | {len(calls)} ({100 * len(calls) / total:.1f}%) |",
        f"| Calls | {n} |",
        f"| Calls on the top 2% of tools ({top}) | {100 * sum(counts[:top]) / n:.1f}% |",
        f"| Zipf exponent (log-log slope of calls by rank) | {-slope:.2f} |",
    ]) + "\n"
