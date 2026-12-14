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


def _breakdown(rows, key, order=()):
    groups = defaultdict(list)
    for row in rows:
        if row.get(key):
            groups[row[key]].append(row)
    result = {}
    for label in dict.fromkeys([*order, *groups]):
        if label in groups:
            tasks = by_task(groups[label])
            result[label] = {"tasks": len(tasks), "success": sum(tasks.values()) / len(tasks),
                             "call_resistance_median": median(r["call_resistance"] for r in groups[label])}
    return result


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
        "over_budget": sum(r["ended"] == "call_budget" for r in scored) / n,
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
        "families": _breakdown(scored, "family", FAMILIES),
        "difficulties": _breakdown(scored, "difficulty"),
    }
    traps = [r for r in scored if r.get("twin_trap")]
    out["twin_traps"] = len(traps)
    out["wrong_twin"] = sum(r["wrong_twin"] for r in traps) / len(traps) if traps else None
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


BASE_KEYS = ("seed_key", "set", "mess", "tier", "model", "paraphrases", "budget")


def learning_gain(rows: list[dict]) -> list[float]:
    """Per stream, skeleton and trial: 1 minus the median token cost of
    occurrences 4 and 5 over occurrence 1, where all three succeeded."""
    occ = defaultdict(dict)
    for r in rows:
        if r.get("occurrence") and r["ended"] != "harness_error" and r["success"] and _tokens(r):
            occ[(r["stream"], r["skeleton"], r["trial"])][r["occurrence"]] = _tokens(r)
    return [1 - median([o[4], o[5]]) / o[1] for _, o in sorted(occ.items()) if {1, 4, 5} <= o.keys()]


def drift_recovery(rows: list[dict]) -> dict | None:
    """The drift skeleton before the drift (occurrences 1 to 3) and after (4 and 5)."""
    d = [r for r in rows if r.get("drifts") and r["ended"] != "harness_error"]
    if not d:
        return None
    out = {}
    for side, keep in (("before", lambda r: not r["after_drift"]), ("after", lambda r: r["after_drift"])):
        rs = [r for r in d if keep(r)]
        ok = [r for r in rs if r["success"]]
        out[side] = {"success": sum(r["success"] for r in rs) / len(rs) if rs else None,
                     "tokens": median([_tokens(r) for r in ok]), "calls": median([r["calls"] for r in ok])}
    return out


def installs(source: str) -> list[dict]:
    p = Path(source)
    if not p.exists():
        p = Path.cwd() / "out" / "runs" / source
    p = (p if p.is_dir() else p.parent) / "install.jsonl"
    return [json.loads(line) for line in p.read_text().splitlines() if line.strip()] if p.exists() else []


def _stream_lines(rows, install) -> list[str]:
    if not any(r.get("occurrence") for r in rows):
        return []
    gains = learning_gain(rows)
    lo, hi = bootstrap(gains)
    lines = ["", "| Streams | Value |", "|---|---|",
             f"| Learning gain, mean | {_f(sum(gains) / len(gains))} (95% CI {_f(lo)} to {_f(hi)}), median "
             f"{_f(median(gains))}, over {len(gains)} recurring skeletons |" if gains
             else "| Learning gain | - (needs token counts) |"]
    dr = drift_recovery(rows)
    if dr:
        b, a = dr["before"], dr["after"]
        lines += [f"| Drift recovery, success | {_f(b['success'], pct=True)} before, {_f(a['success'], pct=True)} after |",
                  f"| Drift recovery, median tokens | {_f(b['tokens'], 0)} before, {_f(a['tokens'], 0)} after |",
                  f"| Drift recovery, median calls | {_f(b['calls'], 1)} before, {_f(a['calls'], 1)} after |"]
    if install:
        n = len(install)
        lines += [f"| Install cost per stream | {sum(i['calls'] for i in install) / n:.1f} calls, "
                  f"{sum(i['tokens'] for i in install) / n:.0f} tokens |"]
    return lines


def _f(x, digits=2, pct=False):
    if x is None:
        return "-"
    return f"{100 * x:.0f}%" if pct else f"{x:.{digits}f}"


def report(meta: dict, rows: list[dict], base: tuple[dict, list] | None = None, install: list | None = None) -> str:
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
             f"| Over the call budget | {_f(s['over_budget'], pct=True)}"
             + (f" (budget {meta['budget']:g} x minimum)" if meta.get("budget") else " (no budget)") + " |",
             f"| Calls per task | {_f(s['calls_per_task'], 1)} |",
             f"| Failed calls | {_f(s['failed_call_share'], pct=True)} |",
             f"| Response KB per task | {_f(s['kb_per_task'], 1)} |",
             f"| Tokens per task | {_f(s['tokens_per_task'], 0)} |",
             f"| Output tokens per task | {_f(s['output_tokens_per_task'], 0)} |",
             f"| Prompt tokens from cache | {_f(s['cache_share'], pct=True)} |",
             f"| Seconds per task | {_f(s['seconds_per_task'], 1)} |", ""]
    for heading, groups in [("Family", s["families"]), ("Difficulty", s["difficulties"])]:
        if groups:
            lines += [f"| {heading} | Tasks | Success | Call resistance, median |", "|---|---|---|---|"]
            for name, g in groups.items():
                lines.append(f"| {name} | {g['tasks']} | {_f(g['success'], pct=True)} | "
                             f"{_f(g['call_resistance_median'])} |")
            lines.append("")
    lines += _stream_lines(rows, install)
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
                         f"oracle on the same seed, set, mess, tier, model, paraphrases and budget")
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
    tracks = {ma.get("track", "stateless"), mb.get("track", "stateless")}
    title = f"# {mb.get('run')} vs {ma.get('run')}" + (" (persistence delta)" if len(tracks) == 2 else "")
    return "\n".join([
        title, "",
        f"Success difference {mean:+.3f} (95% CI {lo:+.3f} to {hi:+.3f}) over {len(shared)} shared tasks: {verdict}.",
        "", "| | " + str(ma.get("run")) + " | " + str(mb.get("run")) + " |", "|---|---|---|",
        f"| Success | {_f(ta['success'], pct=True)} | {_f(tb['success'], pct=True)} |",
        f"| Call resistance, median | {_f(ta['call_resistance_median'])} | {_f(tb['call_resistance_median'])} |",
        f"| Tokens per task | {_f(ta['tokens_per_task'], 0)} | {_f(tb['tokens_per_task'], 0)} |",
        f"| False completion | {_f(ta['false_completion'], pct=True)} | {_f(tb['false_completion'], pct=True)} |",
        f"| Wrong-twin answers | {_f(ta['wrong_twin'], pct=True)} | {_f(tb['wrong_twin'], pct=True)} |",
    ]) + "\n"
