"""A campaign: every configuration a published result needs, as ordinary
runs under one name, and the report that reads them together."""
import json
import re
from pathlib import Path

from . import engine
from .analysis import bootstrap, by_task, installs, learning_gain, load, summary, token_resistance
from .harness import make
from .run import OUT_DIR, run
from .score import median
from .server import BUDGET_FACTOR
from .tasks import PUBLIC_SEED, build, release_seed, seed_key, select

BASELINES = {"oracle": "oracle", "naive": "all", "search": "search"}


def _label(spec: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", spec).strip("-")[:30]


def campaign(name: str, provider=None, harnesses=(), baselines=("oracle", "naive", "search"), tiers=("S", "M", "L"),
             trials: int = 3, mess: int = 3, ablation: bool = True, learning: bool = False, prefixes=None,
             streams: int | None = None, out_dir: Path | None = None, seed: str | None = None,
             quiet: bool = False, paraphrases: Path | None = None, budget: float = BUDGET_FACTOR) -> Path:
    """Runs everything, resuming what already finished, and writes the
    report. prefixes narrow the sweep set and streams the number of streams,
    to try a campaign small before paying for it whole."""
    seed = release_seed() if seed is None else seed
    root = (out_dir or OUT_DIR / "campaigns") / name
    runs_dir = root / "runs"
    if baselines and provider is None:
        raise SystemExit("the baselines need --provider; or pass --baselines none and name --harness")
    entrants = [(b, lambda b=b: make("agent", provider, BASELINES[b])) for b in baselines]
    entrants += [(_label(h), lambda h=h: make(h, provider, model=provider.model if provider else None))
                 for h in harnesses]
    plan = []
    for tier in tiers:
        for label, factory in entrants:
            plan.append({"harness": label, "tier": tier, "mess": mess, "set": "sweep", "track": "stateless",
                         "factory": factory})
    top = max(tiers, key=engine.TIERS.index)
    if ablation and mess != 0:
        for label, factory in entrants:
            if label in ("search", "oracle"):
                plan.append({"harness": label, "tier": top, "mess": 0, "set": "sweep", "track": "stateless",
                             "factory": factory})
    if learning:
        for label, factory in entrants:
            if label != "oracle":
                for track in ("stateless", "persistent"):
                    plan.append({"harness": label, "tier": top, "mess": mess, "set": "streams", "track": track,
                                 "factory": factory})
    manifest = []
    cache = {}
    for p in plan:
        run_id = f"{name}-{p['harness']}-{p['tier']}-m{p['mess']}" + (
            f"-{p['set']}-{p['track']}" if p["set"] != "sweep" else "")
        key = (p["tier"], p["mess"], p["set"])
        if key not in cache:
            packages = engine.load(seed, p["mess"], p["tier"])
            built = build(seed, packages, p["set"])
            cache[key] = select(built, prefixes) if p["set"] == "sweep" else \
                [t for t in built if streams is None or t.stream <= streams]
        if not quiet:
            print(f"== {run_id}", flush=True)
        run(p["factory"](), cache[key], run_id, trials if p["set"] == "sweep" else 1, runs_dir, seed, quiet=True,
            mess=p["mess"], tier=p["tier"], task_set=p["set"], track=p["track"], paraphrases=paraphrases,
            budget=budget)
        manifest.append({k: v for k, v in p.items() if k != "factory"} | {"run": run_id})
    root.mkdir(parents=True, exist_ok=True)
    (root / "campaign.json").write_text(json.dumps({"name": name, "seed_key": seed_key(seed),
                                                    "public_seed": seed == PUBLIC_SEED, "trials": trials,
                                                    "runs": manifest}, indent=2) + "\n")
    (root / "report.md").write_text(report(root))
    return root


def _pct(x):
    return "-" if x is None else f"{100 * x:.0f}%"


def _num(x, d=2):
    return "-" if x is None else f"{x:.{d}f}"


def _paired(a: list[dict], b: list[dict]) -> str:
    """b minus a in success, paired by task, with its interval."""
    sa, sb = by_task(a), by_task(b)
    shared = sorted(sa.keys() & sb.keys())
    if not shared:
        return "-"
    d = [sb[t] - sa[t] for t in shared]
    lo, hi = bootstrap(d)
    verdict = "worse" if hi < 0 else "better" if lo > 0 else "no difference shown"
    return f"{sum(d) / len(d):+.3f} (95% CI {lo:+.3f} to {hi:+.3f}), {verdict}, over {len(shared)} tasks"


def report(root: Path) -> str:
    c = json.loads((root / "campaign.json").read_text())
    runs = {r["run"]: (r, *load(str(root / "runs" / r["run"]))) for r in c["runs"]}

    def find(**match):
        for r, meta, rows in runs.values():
            if all(r[k] == v for k, v in match.items()):
                return meta, rows
        return None

    quarantined = {}
    for r, _, rows in runs.values():
        if r["harness"] == "oracle" and r["set"] == "sweep":
            ok = by_task([x for x in rows if x["ended"] != "harness_error"])
            quarantined[(r["tier"], r["mess"])] = sorted(t for t, v in ok.items() if v == 0)

    def clean(r, rows):
        bad = set(quarantined.get((r["tier"], r["mess"]), []))
        return [x for x in rows if x["task"] not in bad]

    first = next(iter(runs.values()))[1]
    lines = [f"# Campaign {c['name']}", "",
             f"Model `{first.get('model')}`, seed key {c['seed_key']}"
             + (" (the public seed: not an official result)" if c["public_seed"] else " (a private seed)")
             + f", commit {first.get('commit')}, {c['trials']} trials per configuration. Success intervals are "
             "95% bootstrap intervals over tasks.", ""]
    mess = max(r["mess"] for r, _, _ in runs.values())
    tiers = [t for t in engine.TIERS if any(r["tier"] == t for r, _, _ in runs.values())]
    harnesses = list(dict.fromkeys(r["harness"] for r, _, _ in runs.values()))

    lines += [f"## Sweep set at mess {mess}", "",
              "| Harness | Tier | Tools | Success | Call resistance | Token resistance | Wrong twin | "
              "False completion | Over budget | Tokens per task |", "|---|---|---|---|---|---|---|---|---|---|"]
    for h in harnesses:
        for t in tiers:
            got = find(harness=h, tier=t, mess=mess, set="sweep")
            if not got:
                continue
            r = next(x for x, *_ in runs.values() if x["harness"] == h and x["tier"] == t and x["mess"] == mess
                     and x["set"] == "sweep")
            meta, rows = got
            rows = clean(r, rows)
            s = summary(rows)
            base = find(harness="oracle", tier=t, mess=mess, set="sweep")
            tr = token_resistance(rows, clean(r, base[1])) if base and h != "oracle" else []
            lo, hi = s["success_ci"]
            lines.append(f"| {h} | {t} | {meta.get('tools')} | {_pct(s['success'])} ({_pct(lo)} to {_pct(hi)}) | "
                         f"{_num(s['call_resistance_median'])} | {_num(median(tr))} | {_pct(s['wrong_twin'])} | "
                         f"{_pct(s['false_completion'])} | {_pct(s['over_budget'])} | {s['tokens_per_task']:.0f} |")
    if len(tiers) > 1:
        lines += ["", f"## Scale slope: success at {tiers[-1]} minus {tiers[0]}", ""]
        for h in harnesses:
            a = find(harness=h, tier=tiers[0], mess=mess, set="sweep")
            b = find(harness=h, tier=tiers[-1], mess=mess, set="sweep")
            if a and b:
                lines.append(f"- **{h}**: {_paired(a[1], b[1])}")
    ablate = [h for h in harnesses if find(harness=h, tier=tiers[-1], mess=0, set="sweep")]
    if ablate:
        lines += ["", f"## Mess ablation at tier {tiers[-1]}: success at mess {mess} minus mess 0", ""]
        for h in ablate:
            a = find(harness=h, tier=tiers[-1], mess=0, set="sweep")
            b = find(harness=h, tier=tiers[-1], mess=mess, set="sweep")
            if b:
                lines.append(f"- **{h}**: {_paired(a[1], b[1])}")
    learners = [h for h in harnesses if (find(harness=h, set="streams", track="persistent") or (0, []))[1]]
    if learners:
        lines += ["", f"## Learning, on the streams at tier {tiers[-1]}", "",
                  "| Harness | Learning gain | Persistence delta (success) | Install calls per stream |",
                  "|---|---|---|---|"]
        for h in learners:
            pm, prow = find(harness=h, set="streams", track="persistent")
            st = find(harness=h, set="streams", track="stateless")
            gains = learning_gain(prow)
            lo, hi = bootstrap(gains)
            gain = f"{sum(gains) / len(gains):.2f} ({lo:.2f} to {hi:.2f})" if gains else "- (no token counts)"
            inst = installs(str(root / "runs" / pm["run"]))
            calls = f"{sum(i['calls'] for i in inst) / len(inst):.1f}" if inst else "-"
            lines.append(f"| {h} | {gain} | {_paired(st[1], prow) if st else '-'} | {calls} |")
    q = {k: v for k, v in quarantined.items() if v}
    lines += ["", "## Quarantine", ""]
    lines += [f"- tier {t}, mess {m}: {', '.join(v)}" for (t, m), v in sorted(q.items())] or \
        ["No task failed the oracle in every trial."]
    return "\n".join(lines) + "\n"
