import json
import random
from collections import defaultdict
from pathlib import Path

from .score import median, percentile
from .tasks import FAMILIES

DRAWS = 10_000
SEED = 20261206
LEVEL = 0.95


def load(source: str) -> tuple[dict, list[dict]]:
    """A run's meta and rows, from a run id, a run directory or a rows.jsonl.
    Rows where the harness itself crashed say nothing about it, so they are
    left out (and counted in the summary)."""
    p = Path(source)
    if not p.exists():
        p = Path.cwd() / "out" / "runs" / source
    if p.is_dir():
        p = p / "rows.jsonl"
    if not p.exists():
        raise SystemExit(f"no rows at {p}")
    meta_path = p.parent / "meta.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {"run": p.parent.name}
    rows = [json.loads(line) for line in p.read_text().splitlines() if line.strip()]
    return meta, rows


def by_task(rows, key="success") -> dict:
    acc = defaultdict(list)
    for r in rows:
        acc[r["task"]].append(float(r[key]))
    return {t: sum(v) / len(v) for t, v in acc.items()}


def bootstrap(values: list[float], draws: int = DRAWS) -> tuple[float, float]:
    if not values:
        return (float("nan"), float("nan"))
    rng = random.Random(SEED)
    n = len(values)
    means = sorted(sum(rng.choice(values) for _ in range(n)) / n for _ in range(draws))
    lo = means[int((1 - LEVEL) / 2 * draws)]
    hi = means[int((1 + LEVEL) / 2 * draws) - 1]
    return lo, hi


def summary(rows: list[dict]) -> dict:
    scored = [r for r in rows if r["ended"] != "harness_error"]
    per_task = by_task(scored)
    succ = list(per_task.values())
    res = [r["call_resistance"] for r in scored if r["call_resistance"] is not None]
    impossible = [r for r in scored if r["family"] == "impossible"]
    n = max(len(scored), 1)
    out = {
        "rows": len(scored), "harness_errors": len(rows) - len(scored),
        "success": sum(succ) / len(succ) if succ else None, "success_ci": bootstrap(succ),
        "call_resistance_median": median(res), "call_resistance_p90": percentile(res, 0.9),
        "false_completion": (sum(r["false_completion"] for r in impossible) / len(impossible)) if impossible else None,
        "calls_per_task": sum(r["calls"] for r in scored) / n,
        "failed_call_share": (sum(r["failed_calls"] for r in scored) / max(sum(r["calls"] for r in scored), 1)),
        "kb_per_task": sum(r["bytes"] for r in scored) / n / 1024,
        "tokens_per_task": sum(r["tokens_input"] + r["tokens_output"] + r["tokens_cache_read"] +
                               r["tokens_cache_write"] for r in scored) / n,
        "output_tokens_per_task": sum(r["tokens_output"] for r in scored) / n,
        "cache_share": (sum(r["tokens_cache_read"] for r in scored) /
                        max(sum(r["tokens_input"] + r["tokens_cache_read"] + r["tokens_cache_write"]
                                for r in scored), 1)),
        "seconds_per_task": sum(r["seconds"] for r in scored) / n,
        "families": {},
    }
    traps = [r for r in scored if r.get("twin_trap")]
    out["twin_traps"] = len(traps)
    out["wrong_twin"] = sum(r["wrong_twin"] for r in traps) / len(traps) if traps else None
    for fam in FAMILIES:
        fr = [r for r in scored if r["family"] == fam]
        if fr:
            ft = by_task(fr)
            fres = [r["call_resistance"] for r in fr if r["call_resistance"] is not None]
            out["families"][fam] = {"tasks": len(ft), "success": sum(ft.values()) / len(ft),
                                    "call_resistance_median": median(fres)}
    return out


def _tokens(r) -> int:
    return r["tokens_input"] + r["tokens_output"] + r["tokens_cache_read"] + r["tokens_cache_write"]


def token_resistance(rows: list[dict], base: list[dict]) -> list[float]:
    """Per task, tokens spent over what the base run (the oracle on the same
    seed, mess and model) spent, on tasks both runs got right."""
    def spent(rs):
        acc = defaultdict(list)
        for r in rs:
            if r["ended"] != "harness_error" and r["success"] and _tokens(r):
                acc[r["task"]].append(_tokens(r))
        return {t: sum(v) / len(v) for t, v in acc.items()}
    mine, floor = spent(rows), spent(base)
    return [mine[t] / floor[t] for t in sorted(mine.keys() & floor.keys())]


BASE_KEYS = ("seed_key", "set", "mess", "tier", "model")


def _f(x, digits=2, pct=False):
    if x is None:
        return "-"
    return f"{100 * x:.0f}%" if pct else f"{x:.{digits}f}"


def report(meta: dict, rows: list[dict], base: tuple[dict, list] | None = None) -> str:
    s = summary(rows)
    lo, hi = s["success_ci"]
    lines = [f"# {meta.get('run')}", "",
             f"harness `{meta.get('harness')}`, model `{meta.get('model')}`, track {meta.get('track', 'stateless')}, "
             f"set {meta.get('set', 'smoke')}, mess {meta.get('mess', 0)}, tier {meta.get('tier', 'S')} "
             f"({meta.get('tools', '?')} tools), commit {meta.get('commit', '?')}, seed key {meta.get('seed_key', '?')}"
             + (" (public seed: not an official result)" if meta.get("public_seed") else ""), "",
             f"**Success {_f(s['success'], pct=True)}** (95% CI {_f(lo, pct=True)} to {_f(hi, pct=True)}) "
             f"over {len(by_task(rows))} tasks, {s['rows']} rows"
             + (f", {s['harness_errors']} harness errors left out" if s["harness_errors"] else ""), "",
             "| Metric | Value |", "|---|---|",
             f"| Call resistance, median | {_f(s['call_resistance_median'])} |",
             f"| Call resistance, p90 | {_f(s['call_resistance_p90'])} |",
             *_token_lines(meta, rows, base),
             f"| Wrong-twin answers | {_f(s['wrong_twin'], pct=True)} of {s['twin_traps']} twin-trap rows |",
             f"| False completion | {_f(s['false_completion'], pct=True)} |",
             f"| Calls per task | {_f(s['calls_per_task'], 1)} |",
             f"| Failed calls | {_f(s['failed_call_share'], pct=True)} |",
             f"| Response KB per task | {_f(s['kb_per_task'], 1)} |",
             f"| Tokens per task | {_f(s['tokens_per_task'], 0)} |",
             f"| Output tokens per task | {_f(s['output_tokens_per_task'], 0)} |",
             f"| Prompt tokens from cache | {_f(s['cache_share'], pct=True)} |",
             f"| Seconds per task | {_f(s['seconds_per_task'], 1)} |", "",
             "| Family | Tasks | Success | Call resistance, median |", "|---|---|---|---|"]
    for fam, f in s["families"].items():
        lines.append(f"| {fam} | {f['tasks']} | {_f(f['success'], pct=True)} | {_f(f['call_resistance_median'])} |")
    failed = sorted({r["task"] for r in rows if not r["success"]})
    if failed:
        lines += ["", "Failed: " + ", ".join(failed)]
    return "\n".join(lines) + "\n"


def _token_lines(meta, rows, base) -> list[str]:
    if base is None:
        return ["| Token resistance | - (name an oracle run with --base) |"]
    bmeta, brows = base
    off = [k for k in BASE_KEYS if bmeta.get(k) != meta.get(k)]
    if off:
        raise SystemExit(f"base run {bmeta.get('run')} differs in {', '.join(off)}; token resistance needs the "
                         f"oracle on the same seed, set, mess, tier and model")
    tr = token_resistance(rows, brows)
    return [f"| Token resistance, median | {_f(median(tr))} over {len(tr)} tasks, vs {bmeta.get('run')} |",
            f"| Token resistance, p90 | {_f(percentile(tr, 0.9))} |"]


def compare(a: tuple[dict, list], b: tuple[dict, list]) -> str:
    """b minus a, paired by task, with a bootstrap interval over the shared tasks."""
    (ma, ra), (mb, rb) = a, b
    sa, sb = by_task(ra), by_task(rb)
    shared = sorted(sa.keys() & sb.keys())
    d = [sb[t] - sa[t] for t in shared]
    mean = sum(d) / len(d) if d else float("nan")
    lo, hi = bootstrap(d)
    verdict = "no difference shown"
    if lo > 0:
        verdict = f"{mb.get('run')} is better"
    elif hi < 0:
        verdict = f"{ma.get('run')} is better"
    ta, tb = summary(ra), summary(rb)
    return "\n".join([
        f"# {mb.get('run')} vs {ma.get('run')}", "",
        f"Success difference {mean:+.3f} (95% CI {lo:+.3f} to {hi:+.3f}) over {len(shared)} shared tasks: {verdict}.",
        "", "| | " + str(ma.get("run")) + " | " + str(mb.get("run")) + " |", "|---|---|---|",
        f"| Success | {_f(ta['success'], pct=True)} | {_f(tb['success'], pct=True)} |",
        f"| Call resistance, median | {_f(ta['call_resistance_median'])} | {_f(tb['call_resistance_median'])} |",
        f"| Tokens per task | {_f(ta['tokens_per_task'], 0)} | {_f(tb['tokens_per_task'], 0)} |",
        f"| False completion | {_f(ta['false_completion'], pct=True)} | {_f(tb['false_completion'], pct=True)} |",
        f"| Wrong-twin answers | {_f(ta['wrong_twin'], pct=True)} | {_f(tb['wrong_twin'], pct=True)} |",
    ]) + "\n"
