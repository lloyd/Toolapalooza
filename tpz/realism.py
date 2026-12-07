"""The three realism checks the design asks for before any result is
published. Two need people, so this writes their kits; the third is a
comparison against real specs, which it runs when given a corpus."""
import csv
import json
from collections import Counter
from pathlib import Path

from . import engine
from .corpus import load as corpus_tools
from .corpus import words as _words
from .rng import Rng
from .tasks import build


def ours(seed: str, mess: int, tier: str) -> list[dict]:
    return [{"name": t.name, "description": t.description, "params": list(t.input_schema["properties"])}
            for p in engine.load(seed, mess, tier).values() for t in p.tools.values()]


def _ks(a: list[float], b: list[float]) -> float:
    """Two-sample Kolmogorov-Smirnov distance: 0 is the same distribution, 1 disjoint."""
    xs = sorted(set(a) | set(b))
    sa, sb = sorted(a), sorted(b)
    best, i, j = 0.0, 0, 0
    for x in xs:
        while i < len(sa) and sa[i] <= x:
            i += 1
        while j < len(sb) and sb[j] <= x:
            j += 1
        best = max(best, abs(i / len(sa) - j / len(sb)))
    return best


def distribution(mine: list[dict], real: list[dict]) -> str:
    def lens(ts):
        return [len(_words(t["description"])) for t in ts]

    def params(ts):
        return [len(t["params"]) for t in ts]

    def vocab(ts):
        return Counter(w for t in ts for w in _words(t["name"]))

    def jaccard(a, b):
        ta, tb = ({w for w, _ in vocab(x).most_common(200)} for x in (a, b))
        return len(ta & tb) / len(ta | tb)

    # Real catalogs differ from each other too. Splitting the corpus in two
    # by document gives the distance that counts as none.
    docs = sorted({t.get("doc") for t in real})
    h1 = [t for t in real if docs.index(t.get("doc")) % 2 == 0]
    h2 = [t for t in real if docs.index(t.get("doc")) % 2] or h1
    mean = lambda xs: sum(xs) / len(xs)  # noqa: E731
    return "\n".join([
        "| Measure | Generated | Real | Distance | Real against real |", "|---|---|---|---|---|",
        f"| Tools | {len(mine)} | {len(real)} | | |",
        f"| Description words, mean | {mean(lens(mine)):.1f} | {mean(lens(real)):.1f} | "
        f"KS {_ks(lens(mine), lens(real)):.2f} | KS {_ks(lens(h1), lens(h2)):.2f} |",
        f"| Empty descriptions | {sum(1 for x in lens(mine) if not x) / len(mine):.0%} | "
        f"{sum(1 for x in lens(real) if not x) / len(real):.0%} | | |",
        f"| Parameters, mean | {mean(params(mine)):.1f} | {mean(params(real)):.1f} | "
        f"KS {_ks(params(mine), params(real)):.2f} | KS {_ks(params(h1), params(h2)):.2f} |",
        f"| Name vocabulary, top 200 words shared | | | Jaccard {jaccard(mine, real):.2f} | "
        f"Jaccard {jaccard(h1, h2):.2f} |",
    ]) + "\n"


def write_kits(out: Path, seed: str, mess: int = 3, tier: str = "L", corpus: Path | None = None) -> list[str]:
    out.mkdir(parents=True, exist_ok=True)
    rng = Rng("realism", seed)
    made = []

    pool = build(seed, engine.load(seed, mess, "S"), "streams") + build(seed, engine.load(seed, mess, "S"), "sweep")
    sample = rng.sample(pool, 100)
    with (out / "review.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["task", "prompt", "would a person in this role ask this? (yes/no)", "note"])
        for t in sample:
            w.writerow([t.id, t.prompt, "", ""])
    made.append("review.csv: 100 sampled tasks; a reviewer answers one question for each")

    if corpus is None:
        made.append("distribution and blind test: skipped, they need --corpus DIR of real OpenAPI JSON documents")
        return made
    real = corpus_tools(corpus)
    if len(real) < 50:
        raise SystemExit(f"{corpus}: found {len(real)} operations; the blind test needs at least 50")
    mine = ours(seed, mess, tier)
    (out / "distribution.md").write_text(f"# Generated (tier {tier}, mess {mess}) against {corpus}\n\n"
                                         + distribution(mine, real))
    made.append("distribution.md: description length, parameter count and name vocabulary against the corpus")

    cards = [("generated", t) for t in rng.sample(mine, 50)] + [("real", t) for t in rng.sample(real, 50)]
    rng.shuffle(cards)
    lines = ["# Which of these tool definitions are real?", "",
             "Mark each one real or generated. Vendor names may appear in the real ones; judge the shape.", ""]
    for i, (_, t) in enumerate(cards, 1):
        lines += [f"## {i}. `{t['name']}`", "", t["description"] or "(no description)", "",
                  "Parameters: " + (", ".join(f"`{p}`" for p in t["params"]) or "none"), "", "Real or generated: ", ""]
    blind = out / "blind"
    blind.mkdir(exist_ok=True)
    (blind / "sheet.md").write_text("\n".join(lines))
    (out / "blind-key.json").write_text(json.dumps({i: k for i, (k, _) in enumerate(cards, 1)}, indent=1) + "\n")
    made.append("blind/sheet.md: 50 generated and 50 real definitions, shuffled; blind-key.json holds the answers "
                "and stays with whoever scores it")
    return made
