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
