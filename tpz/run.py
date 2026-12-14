import hashlib
import json
import re
import subprocess
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

from . import __version__, engine
from .score import score
from .harness import TASK_SECONDS
from .server import BUDGET_FACTOR, Backend, Server, budget_for
from .tasks import PUBLIC_SEED, build, dump, release_seed, seed_key
from .world import diff, generate

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = Path.cwd() / "out"

# Columns that measure the machine rather than the harness; everything else
# in a row is the same on every rerun of a deterministic harness.
VOLATILE = ("run", "seconds")


def commit() -> str:
    try:
        return subprocess.run(["git", "describe", "--always", "--dirty"], cwd=ROOT, capture_output=True, text=True,
                              timeout=10).stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


TRACKS = ("stateless", "persistent")


def run(harness, tasks=None, run_id: str | None = None, trials: int = 1, out_dir: Path | None = None,
        seed: str | None = None, quiet: bool = False, mess: int = 0, tier: str = "S",
        task_set: str = "smoke", track: str = "stateless", paraphrases: Path | None = None, budget: float = BUDGET_FACTOR) -> Path:
    """Runs the tasks against the catalog for (seed, mess, tier). Tasks
    passed in must have been built against that same catalog.

    Stateless wraps every task in its own start and end, so nothing carries
    over. Persistent wraps each stream: the harness keeps what it likes
    until the stream ends, and the calls it makes in start are the stream's
    install phase."""
    if track not in TRACKS:
        raise SystemExit(f"--track is {' or '.join(TRACKS)}")
    seed = release_seed() if seed is None else seed
    packages = engine.load(seed, mess, tier)
    world = generate(seed)
    tasks = build(seed, packages, task_set) if tasks is None else tasks
    if paraphrases:
        from .paraphrase import apply
        tasks = apply(tasks, paraphrases, seed)
    if track == "persistent" and any(t.stream is None for t in tasks):
        raise SystemExit("the persistent track runs streams: use --set streams")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    run_id = run_id or re.sub(r"[^A-Za-z0-9_.-]+", "-", f"{harness.name}-{harness.model}-{stamp}")[:80]
    out = (out_dir or OUT_DIR / "runs") / run_id
    out.mkdir(parents=True, exist_ok=True)
    rows_path, install_path = out / "rows.jsonl", out / "install.jsonl"
    units = _units(tasks, track)
    kept = _resume(rows_path, units, track)
    meta = {"run": run_id, "harness": harness.name, "model": harness.model, "track": track,
            "seed_key": seed_key(seed), "public_seed": seed == PUBLIC_SEED, "set": task_set, "mess": mess,
            "tier": tier, "tools": sum(len(p.tools) for p in packages.values()), "commit": commit(),
            "version": __version__, "packages": _digest("".join(sorted(p.read_text() for p in
                                                                         engine.PACKAGES_DIR.glob("*.toml")))),
            "tasks": len(tasks), "trials": trials,
            "paraphrases": _digest(paraphrases.read_text()) if paraphrases else None, "budget": budget}
    meta_path = out / "meta.json"
    if kept and meta_path.exists():
        before = json.loads(meta_path.read_text())
        for k in ("harness", "model", "seed_key", "set", "mess", "tier", "track", "paraphrases", "budget"):
            if before.get(k, meta[k]) != meta[k]:
                raise SystemExit(f"run {run_id} has {k} {before[k]!r}, not {meta[k]!r}: name a new run to change it")
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")

    drifted = {}

    def catalog_for(t):
        if not t.drift and not t.dead:
            return packages
        key = (t.drift["package"], t.drift["tool"]) if t.drift else None, tuple(t.dead)
        if key not in drifted:
            base = packages
            if t.drift:
                base = dict(packages) | {key[0][0]: packages[key[0][0]].retired(key[0][1])}
            drifted[key] = engine.down(base, t.dead)
        return drifted[key]

    backend = Backend(world, packages)
    usage = {}
    with Server(backend) as server, rows_path.open("a") as rows, install_path.open("a") as installs:
        for trial in range(1, trials + 1):
            for unit in units:
                if all((t.id, trial) in kept for t in unit):
                    continue
                if track == "persistent":
                    installs.write(json.dumps(_install(harness, backend, server, unit[0], trial)) + "\n")
                for t in unit:
                    row = _one(harness, backend, server, world, t, trial, run_id, quiet, catalog_for(t),
                               wrap=track == "stateless", budget=budget)
                    rows.write(json.dumps(row, sort_keys=True) + "\n")
                    rows.flush()
                    if not quiet:
                        mark = "pass" if row["success"] else "FAIL"
                        extra = f" ({row['error']})" if row.get("error") else ""
                        print(f"{t.id:<14} trial {trial}  {mark}  {row['calls']:>3} calls  "
                              f"min {row['min_calls']}{extra}", flush=True)
                if track == "persistent":
                    _add(usage, _safe_end(harness))
    if usage:
        (out / "usage.json").write_text(json.dumps(usage, indent=2) + "\n")
    return out


def _units(tasks, track) -> list[list]:
    if track == "stateless":
        return [[t] for t in tasks]
    by = {}
    for t in tasks:
        by.setdefault(t.stream, []).append(t)
    return [sorted(v, key=lambda t: t.position) for _, v in sorted(by.items())]


def _resume(rows_path: Path, units, track) -> set:
    """Finished (task, trial) pairs. A stream on the persistent track only
    counts as a whole, since its later tasks depend on what the harness kept
    from earlier ones; a partial one is dropped and run again."""
    if not rows_path.exists():
        return set()
    rows = [json.loads(line) for line in rows_path.read_text().splitlines() if line.strip()]
    rows = [r for r in rows if r["ended"] != "harness_error"]
    if track == "persistent":
        done = {(r["task"], r["trial"]) for r in rows}
        whole = set()
        for unit in units:
            for trial in {r["trial"] for r in rows}:
                if all((t.id, trial) in done for t in unit):
                    whole |= {(t.id, trial) for t in unit}
        rows = [r for r in rows if (r["task"], r["trial"]) in whole]
    rows_path.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
    return {(r["task"], r["trial"]) for r in rows}


def _add(total: dict, usage):
    for k, v in (usage or {}).items():
        if isinstance(v, (int, float)):
            total[k] = total.get(k, 0) + v


def _safe_end(harness) -> dict:
    try:
        return harness.end() or {}
    except Exception:
        traceback.print_exc()
        return {}


def _install(harness, backend, server, first, trial) -> dict:
    token = f"install.{first.stream}.{trial}"
    session = backend.open(token)
    t0 = time.monotonic()
    error = None
    try:
        usage = harness.start("persistent", server.catalog_url(token)) or {}
    except Exception as e:
        usage, error = {}, f"{type(e).__name__}: {e}"
    backend.close(token)
    usage = usage.get("usage", usage) if isinstance(usage, dict) else {}
    return {"stream": first.stream, "trial": trial, "calls": len(session.calls),
            "bytes": sum(c["bytes"] for c in session.calls), "tokens": _tokens(usage), "error": error,
            "seconds": round(time.monotonic() - t0, 3)}


def _tokens(usage: dict) -> int:
    return sum(int(usage.get(k, 0)) for k in ("input", "output", "cache_read", "cache_write"))


def _one(harness, backend, server, world, t, trial, run_id, quiet=False, packages=None, wrap=True,
         budget: float = BUDGET_FACTOR) -> dict:
    token = f"{t.id}.{trial}"
    session = backend.open(token, packages)
    session.budget = budget_for(t.min_calls, budget)
    public = t.public() | {"budget": session.budget}
    if harness.sees_reference:
        public["reference"] = {"calls": t.reference, "answer": t.answer, "unable": t.unable, "tools": t.tools}
    t0 = time.monotonic()
    error, ended = None, "done"
    try:
        if wrap:
            harness.start("stateless", server.catalog_url(token))
        try:
            reply = harness.task(public, server.catalog_url(token))
        finally:
            if wrap:
                harness.end()
    except Exception as e:
        reply, error, ended = {}, f"{type(e).__name__}: {e}", "harness_error"
        if not quiet:
            traceback.print_exc()
    seconds = time.monotonic() - t0
    backend.close(token)
    if not isinstance(reply, dict):
        reply = {"error": f"reply was {type(reply).__name__}, not an object"}
    usage = reply.pop("usage", None) or {}
    if "error" in reply and error is None:
        error = str(reply.pop("error"))
    s = score(t, reply, diff(world, session.world), session.calls)
    if len(session.calls) > session.budget:
        # It was refused a call: it needed more than it was given, whatever it answered.
        ended, s["success"], s["call_resistance"] = "call_budget", False, None
    if seconds > TASK_SECONDS and ended == "done":
        ended, s["success"], s["call_resistance"] = "time_budget", False, None
    return {"run": run_id, "task": t.id, "family": t.family, "trial": trial, "harness": harness.name,
            "model": harness.model, **s, "reply_value": reply.get("answer", reply.get("unable")),
            "error": error, "ended": ended, "budget": session.budget, "tokens_input": usage.get("input", 0),
            "tokens_output": usage.get("output", 0), "tokens_cache_read": usage.get("cache_read", 0),
            "tokens_cache_write": usage.get("cache_write", 0), "seconds": round(seconds, 3),
            "stream": t.stream, "skeleton": t.skeleton, "occurrence": t.occurrence, "drifts": t.drifts,
            "after_drift": t.drift is not None, **({"difficulty": t.difficulty} if t.difficulty else {})}


def stable(rows: list[dict]) -> list[dict]:
    return [{k: v for k, v in r.items() if k not in VOLATILE} for r in rows]


def task_file(tasks) -> str:
    return dump(tasks)
