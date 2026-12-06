import tempfile
from pathlib import Path

from . import engine
from .analysis import load
from .harness import ReferenceHarness
from .run import run
from .tasks import build, release_seed

EXTRA_SEEDS = ["verify-1", "verify-2", "verify-3"]


def verify(seeds: list[str] | None = None) -> bool:
    """Every task must be solvable: each reference program reaches the
    answer the world gives (checked inside build), and replaying it over
    HTTP against the live server scores every task a success."""
    seeds = seeds or [release_seed()] + EXTRA_SEEDS
    ok = True
    packages = engine.load()
    for seed in seeds:
        try:
            tasks = build(seed, packages)
        except AssertionError as e:
            print(f"seed {seed!r}: {e}")
            ok = False
            continue
        with tempfile.TemporaryDirectory() as d:
            out = run(ReferenceHarness(), tasks, "verify", out_dir=Path(d), seed=seed, quiet=True)
            _, rows = load(str(out))
        bad = [r["task"] for r in rows if not r["success"] or r["call_resistance"] not in (None, 1.0)]
        print(f"seed {seed!r}: {len(tasks)} tasks, {len(rows) - len(bad)} pass over the wire"
              + (f"; FAILED {', '.join(bad)}" if bad else ""))
        ok = ok and not bad
    return ok
