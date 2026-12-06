import hashlib
import json
import re
import subprocess
import time
import traceback
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from . import __version__, engine
from .score import score
from .server import Backend, Server
from .tasks import PUBLIC_SEED, build, release_seed, seed_key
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


def run(harness, tasks=None, run_id: str | None = None, trials: int = 1, out_dir: Path | None = None,
        seed: str | None = None, quiet: bool = False, mess: int = 0, tier: str = "S",
        task_set: str = "smoke") -> Path:
    """Runs the tasks against the catalog for (seed, mess, tier). Tasks
    passed in must have been built against that same catalog."""
    seed = release_seed() if seed is None else seed
    packages = engine.load(seed, mess, tier)
    world = generate(seed)
    tasks = build(seed, packages, task_set) if tasks is None else tasks
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    run_id = run_id or re.sub(r"[^A-Za-z0-9_.-]+", "-", f"{harness.name}-{harness.model}-{stamp}")[:80]
    out = (out_dir or OUT_DIR / "runs") / run_id
    out.mkdir(parents=True, exist_ok=True)
    rows_path = out / "rows.jsonl"
    done = set()
    if rows_path.exists():
        for line in rows_path.read_text().splitlines():
            r = json.loads(line)
            if r["ended"] != "harness_error":
                done.add((r["task"], r["trial"]))
    meta = {"run": run_id, "harness": harness.name, "model": harness.model, "track": "stateless",
            "seed_key": seed_key(seed), "public_seed": seed == PUBLIC_SEED, "set": task_set, "mess": mess,
            "tier": tier, "tools": sum(len(p.tools) for p in packages.values()), "commit": commit(),
            "version": __version__, "packages": _digest("".join(sorted(p.read_text() for p in
                                                                         engine.PACKAGES_DIR.glob("*.toml")))),
            "tasks": len(tasks), "trials": trials}
    meta_path = out / "meta.json"
    if done and meta_path.exists():
        before = json.loads(meta_path.read_text())
        for k in ("harness", "model", "seed_key", "set", "mess", "tier"):
            if before.get(k, meta[k]) != meta[k]:
                raise SystemExit(f"run {run_id} has {k} {before[k]!r}, not {meta[k]!r}: name a new run to change it")
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")

    backend = Backend(world, packages)
    with Server(backend) as server, rows_path.open("a") as rows:
        harness.start("stateless", server.catalog_url("install"))
        for trial in range(1, trials + 1):
            for t in tasks:
                if (t.id, trial) in done:
                    continue
                row = _one(harness, backend, server, world, t, trial, run_id, quiet)
                rows.write(json.dumps(row, sort_keys=True) + "\n")
                rows.flush()
                if not quiet:
                    mark = "pass" if row["success"] else "FAIL"
                    extra = f" ({row['error']})" if row.get("error") else ""
                    print(f"{t.id:<14} trial {trial}  {mark}  {row['calls']:>3} calls  "
                          f"min {row['min_calls']}{extra}", flush=True)
        usage = harness.end()
    if usage:
        (out / "usage.json").write_text(json.dumps(usage, indent=2) + "\n")
    return out


def _one(harness, backend, server, world, t, trial, run_id, quiet=False) -> dict:
    token = f"{t.id}.{trial}"
    session = backend.open(token)
    public = t.public()
    if harness.sees_reference:
        public["reference"] = {"calls": t.reference, "answer": t.answer, "unable": t.unable, "tools": t.tools}
    t0 = time.monotonic()
    error, ended = None, "done"
    try:
        reply = harness.task(public, server.catalog_url(token))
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
    if len(session.calls) >= 200:
        ended = "call_budget"
    return {"run": run_id, "task": t.id, "family": t.family, "trial": trial, "harness": harness.name,
            "model": harness.model, **s, "reply_value": reply.get("answer", reply.get("unable")),
            "error": error, "ended": ended, "tokens_input": usage.get("input", 0),
            "tokens_output": usage.get("output", 0), "tokens_cache_read": usage.get("cache_read", 0),
            "tokens_cache_write": usage.get("cache_write", 0), "seconds": round(seconds, 3)}


def stable(rows: list[dict]) -> list[dict]:
    return [{k: v for k, v in r.items() if k not in VOLATILE} for r in rows]


def task_file(tasks) -> str:
    return "\n".join(json.dumps(asdict(t), sort_keys=True) for t in tasks) + "\n"
