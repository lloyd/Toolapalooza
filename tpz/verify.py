import tempfile
from pathlib import Path

from . import engine
from .analysis import load
from .harness import ReferenceHarness
from .run import run
from .tasks import build, release_seed

EXTRA_SEEDS = ["verify-1", "verify-2", "verify-3"]


# Streams are long, so they are checked at full mess only.
PLAN = [(0, "smoke"), (0, "sweep"), (3, "smoke"), (3, "sweep"), (3, "tail"), (3, "horizon"), (3, "streams"),
        (3, "reasoning")]


def verify(seeds: list[str] | None = None, plan=PLAN, tier: str = "S") -> bool:
    """Every task must be solvable: each reference program reaches the
    answer the world gives (checked inside build), and replaying it over
    HTTP against the live server scores every task a success."""
    seeds = seeds or [release_seed()] + EXTRA_SEEDS
    ok = True
    for seed in seeds:
        for mess in sorted({m for m, _ in plan}):
            packages = engine.load(seed, mess, tier)
            for task_set in [x for m, x in plan if m == mess]:
                where = f"seed {seed!r}, {task_set}, mess {mess}"
                try:
                    tasks = build(seed, packages, task_set)
                except AssertionError as e:
                    print(f"{where}: {e}")
                    ok = False
                    continue
                with tempfile.TemporaryDirectory() as d:
                    out = run(ReferenceHarness(), tasks, "verify", out_dir=Path(d), seed=seed, quiet=True,
                              mess=mess, tier=tier, task_set=task_set)
                    _, rows = load(str(out))
                bad = [r["task"] for r in rows if not r["success"] or r["call_resistance"] not in (None, 1.0)]
                print(f"{where}: {len(tasks)} tasks, {len(rows) - len(bad)} pass over the wire"
                      + (f"; FAILED {', '.join(bad)}" if bad else ""), flush=True)
                ok = ok and not bad
    return ok
