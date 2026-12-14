import argparse
import json
import sys

from . import engine
from . import tasks as T


def _provider(a):
    if not a.provider:
        return None
    from .providers import make, parse_opts
    return make(a.provider, a.model, parse_opts(a.opt))


def _packages(a):
    return engine.load(T.release_seed(), a.mess, a.tier)


def _tasks(a):
    built = T.build(T.release_seed(), _packages(a), a.set)
    return T.select(built, a.tasks.split(",") if a.tasks else None)


def cmd_doctor(a):
    from .doctor import doctor
    sys.exit(0 if doctor(_provider(a)) else 1)


def cmd_tools(a):
    packages = _packages(a)
    print(f"{sum(len(p.tools) for p in packages.values())} tools in {len(packages)} packages, "
          f"tier {a.tier}, mess {a.mess}")
    for p in packages.values():
        if a.package and p.name != a.package:
            continue
        print(f"{p.name}: {p.description} ({len(p.tools)} tools; "
              + ", ".join(f"{k} {v}" for k, v in p.style.items()) + ")")
        if a.tier != "S" and not a.package:
            continue
        for t in p.tools.values():
            print(f"  {t.name:<30} {t.description}")
            if a.schemas:
                print("    " + json.dumps(t.input_schema))


def cmd_gen(a):
    ts = _tasks(a)
    if a.json:
        sys.stdout.write(T.dump(ts))
        return
    for t in ts:
        want = "unable" if t.unable else json.dumps(t.answer)
        twin = f"  (stale twin says {json.dumps(t.stale)[:30]})" if t.stale is not None else ""
        print(f"{t.id:<14} min {t.min_calls:>2} calls  {want[:40]:<40}  {t.prompt}{twin}")
    print(f"{len(ts)} tasks, seed key {T.seed_key(T.release_seed())}", file=sys.stderr)


def cmd_verify(a):
    from .verify import verify
    sys.exit(0 if verify(a.seeds.split(",") if a.seeds else None, tier=a.tier) else 1)


def cmd_synth(a):
    from pathlib import Path

    from .specio import dumps
    from .synth import specs
    out = Path(a.dir)
    out.mkdir(parents=True, exist_ok=True)
    for spec in specs():
        (out / f"{spec['name']}.toml").write_text(dumps(spec))
    print(f"wrote {len(specs())} synthesized package specs (tiers M and L) to {out}")


def cmd_import(a):
    from .importer import convert, load_document
    from .specio import dumps
    spec, skipped = convert(load_document(a.document), a.name, a.tier, a.vendor)
    engine.Package(spec, source=a.document)
    sys.stdout.write(dumps(spec))
    for s in skipped:
        print(f"left out: {s}", file=sys.stderr)


def cmd_stats(a):
    from .probe import usage
    print(usage(T.release_seed(), a.mess, a.tier, a.set))


def cmd_realism(a):
    from pathlib import Path

    from .realism import write_kits
    for line in write_kits(Path(a.dir), T.release_seed(), a.mess, a.tier, Path(a.corpus) if a.corpus else None):
        print(line)


def cmd_corpus(a):
    from pathlib import Path

    from . import corpus
    d = Path(a.dir)
    if a.action == "fetch":
        print(f"{corpus.fetch(d, a.count)} documents in {d}")
        return
    tools = corpus.load(d)
    if not tools:
        raise SystemExit(f"{d}: no operations found; run `tpz corpus fetch` first")
    m = corpus.measure(tools)
    print(f"{m['tools']} operations in {len({t['doc'] for t in tools})} documents under {d}\n")
    print("| Defect | Rate here | Share at mess 3 |\n|---|---|---|")
    for k in ("missing_description", "autogen_description", "bloated_schema"):
        print(f"| {k} | {m[k]:.1%} | {engine.MESS[k]:.0%} |")


def cmd_paraphrase(a):
    from pathlib import Path

    from .paraphrase import make
    provider = _provider(a)
    if provider is None:
        raise SystemExit("paraphrasing needs --provider")
    doc = make(provider, _tasks(a), _packages(a), T.release_seed(), Path(a.file))
    print(f"{len(doc['prompts'])} prompts reworded, {len(doc['rejected'])} left as generated: {a.file}")


def _paraphrases(a):
    from pathlib import Path
    return Path(a.paraphrases) if a.paraphrases else None


def cmd_campaign(a):
    from .campaign import campaign
    baselines = [] if a.baselines == "none" else a.baselines.split(",")
    root = campaign(a.name, _provider(a), a.harness or [], baselines, a.tiers.split(","), a.trials, a.mess,
                    not a.no_ablation, a.learning, a.tasks.split(",") if a.tasks else None, a.streams,
                    paraphrases=_paraphrases(a), budget=a.budget)
    print((root / "report.md").read_text())
    print(f"report: {root / 'report.md'}")


def cmd_report(a):
    from pathlib import Path

    from .campaign import report
    root = Path(a.campaign)
    if not root.exists():
        root = Path.cwd() / "out" / "campaigns" / a.campaign
    print(report(root))


def cmd_seed(a):
    import secrets
    seed = secrets.token_urlsafe(24)
    print(f"{seed}\n\nKey {T.seed_key(seed)}. Keep the seed itself private: set TPZ_SEED to it for an official "
          f"campaign, and publish only the key, which every row and report carries.")


def cmd_shape(a):
    from .shape import shape
    packages = engine.load(T.release_seed(), a.mess, a.tier)
    tasks = [t for name in a.set.split("+") for t in T.build(T.release_seed(), packages, name)]
    print(shape(packages, tasks, a.profile, f" at tier {a.tier}, mess {a.mess},"))


def cmd_probe(a):
    from .probe import probe
    print(probe(T.release_seed(), tier=a.tier, task_set=a.set))


def cmd_serve(a):
    from .server import Backend, Server
    from .world import generate
    backend = Backend(generate(T.release_seed()), _packages(a), open_tokens=True)
    with Server(backend, a.host, a.port) as s:
        print(f"Toolapalooza is serving. Any token works and gets its own fresh world:\n"
              f"  catalog  {s.catalog_url('play')}\n"
              f"  MCP      {s.url}/t/play/mcp/<package>\n"
              f"  HTTP     POST {s.url}/t/play/http/<package>/<tool>\nCtrl-C to stop.", flush=True)
        try:
            s.thread.join()
        except KeyboardInterrupt:
            pass


def cmd_run(a):
    from .analysis import installs, load, report
    from .harness import make
    from .run import run
    harness = make(a.harness, _provider(a), a.tools, a.model)
    out = run(harness, _tasks(a), a.run, a.trials, mess=a.mess, tier=a.tier, task_set=a.set, track=a.track,
              paraphrases=_paraphrases(a), budget=a.budget)
    print()
    print(report(*load(str(out)), base=load(a.base) if a.base else None, install=installs(str(out))))
    print(f"rows: {out / 'rows.jsonl'}")


def cmd_score(a):
    from .analysis import installs, load, report
    base = load(a.base) if a.base else None
    for r in a.runs:
        print(report(*load(r), base=base, install=installs(r)))


def cmd_compare(a):
    from .analysis import compare, load
    print(compare(load(a.a), load(a.b)))


def main(argv=None):
    p = argparse.ArgumentParser(prog="python3 -m tpz", description="Toolapalooza: how harnesses cope with "
                                "a big, messy tool surface. TPZ_SEED picks the world (default: the public seed).")
    sub = p.add_subparsers(dest="cmd", required=True)

    def provider_args(s):
        s.add_argument("--provider", help="anthropic, openai (any OpenAI-compatible server) or module:Class")
        s.add_argument("--model", help="model id (anthropic default claude-opus-5-5)")
        s.add_argument("--opt", action="append", metavar="KEY=VALUE", help="provider option; repeatable")

    def bench_args(s, sets=True):
        s.add_argument("--mess", type=int, choices=range(4), default=3, help="planted mess, 0 (none) to 3 (default)")
        s.add_argument("--tier", default="S", choices=engine.TIERS, help="catalog size tier (default S)")
        if sets:
            s.add_argument("--set", default="sweep", choices=sorted(T.SETS),
                           help="task set: sweep (200 tasks, default), smoke (30), streams (1,000), "
                                "tail (40), horizon (20), reasoning (1,290)")

    s = sub.add_parser("doctor", help="check this machine can run everything")
    provider_args(s)
    s.set_defaults(fn=cmd_doctor)

    s = sub.add_parser("tools", help="list the packages and their tools")
    s.add_argument("package", nargs="?")
    s.add_argument("--schemas", action="store_true")
    bench_args(s, sets=False)
    s.set_defaults(fn=cmd_tools)

    s = sub.add_parser("gen", help="list the tasks for this seed")
    s.add_argument("--tasks", help="comma-separated id prefixes: lookup, join-0, ...")
    s.add_argument("--json", action="store_true", help="full task records, reference programs included")
    bench_args(s)
    s.set_defaults(fn=cmd_gen)

    s = sub.add_parser("verify", help="check every reference program, here and over the wire")
    s.add_argument("--seeds", help="comma-separated seeds (default: TPZ_SEED and three others)")
    s.add_argument("--tier", default="S", choices=engine.TIERS, help="catalog size tier (default S)")
    s.set_defaults(fn=cmd_verify)

    s = sub.add_parser("campaign", help="run every configuration a published result needs, and write its report")
    s.add_argument("name")
    s.add_argument("--baselines", default="oracle,naive,search", help="comma-separated, or none")
    s.add_argument("--harness", action="append", help="another harness to run alongside them; repeatable")
    s.add_argument("--tiers", default="S,M,L")
    s.add_argument("--trials", type=int, default=3)
    s.add_argument("--mess", type=int, choices=range(4), default=3)
    s.add_argument("--no-ablation", action="store_true", help="skip the mess 0 runs at the largest tier")
    s.add_argument("--learning", action="store_true", help="also run the streams on both tracks at the largest tier")
    s.add_argument("--tasks", help="comma-separated sweep id prefixes, to try a campaign small first")
    s.add_argument("--streams", type=int, help="with --learning, only the first N streams")
    s.add_argument("--paraphrases", help="a file from `tpz paraphrase`: use its rewordings of the prompts")
    s.add_argument("--budget", type=float, default=3.0,
                   help="calls a task may make, as a multiple of its minimum (default 3, floor 10; 0 for no budget)")
    provider_args(s)
    s.set_defaults(fn=cmd_campaign)

    s = sub.add_parser("report", help="rewrite a campaign's report from its runs")
    s.add_argument("campaign")
    s.set_defaults(fn=cmd_report)

    s = sub.add_parser("seed", help="seed new: make a private seed for an official campaign")
    s.add_argument("action", choices=["new"])
    s.set_defaults(fn=cmd_seed)

    s = sub.add_parser("synth", help="write the synthesized tier M and L package specs out as TOML")
    s.add_argument("dir")
    s.set_defaults(fn=cmd_synth)

    s = sub.add_parser("import", help="turn an OpenAPI 3 JSON document into a package spec (TOML on stdout)")
    s.add_argument("document")
    s.add_argument("--name", required=True, help="the package's name")
    s.add_argument("--tier", default="L", choices=engine.TIERS)
    s.add_argument("--vendor", help="the vendor name to replace (default: the first word of info.title)")
    s.set_defaults(fn=cmd_import)

    s = sub.add_parser("corpus", help="real API descriptions: fetch a sample, or measure how messy they are")
    s.add_argument("action", choices=["fetch", "measure"])
    s.add_argument("dir", nargs="?", default="out/corpus")
    s.add_argument("--count", type=int, default=200, help="documents to fetch (default 200)")
    s.set_defaults(fn=cmd_corpus)

    s = sub.add_parser("paraphrase", help="have a model reword the prompts once, into a file runs can take")
    s.add_argument("file")
    s.add_argument("--tasks", help="comma-separated id prefixes")
    bench_args(s)
    provider_args(s)
    s.set_defaults(fn=cmd_paraphrase)

    s = sub.add_parser("stats", help="usage skew: how the reference programs' calls spread over the catalog")
    bench_args(s)
    s.set_defaults(fn=cmd_stats, set="streams")

    s = sub.add_parser("realism", help="write the three realism-check kits for people to run")
    s.add_argument("dir")
    s.add_argument("--corpus", help="a directory of real OpenAPI JSON documents (for the distribution and blind test)")
    bench_args(s, sets=False)
    s.set_defaults(fn=cmd_realism)

    s = sub.add_parser("shape", help="a tier and a task set beside a measured profile of a real tool surface")
    s.add_argument("--tier", default="X", choices=engine.TIERS)
    s.add_argument("--mess", type=int, default=3, choices=(0, 1, 2, 3))
    s.add_argument("--set", default="sweep+tail", choices=sorted(T.SETS) + ["sweep+tail"])
    s.add_argument("--profile", default="enterprise")
    s.set_defaults(fn=cmd_shape)
    s = sub.add_parser("probe", help="without a model: how well BM25 finds each task's tools, by mess level")
    bench_args(s)
    s.set_defaults(fn=cmd_probe)

    s = sub.add_parser("serve", help="serve the backend to explore by hand or with any MCP client")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=7341)
    bench_args(s, sets=False)
    s.set_defaults(fn=cmd_serve)

    s = sub.add_parser("run", help="run a harness on the tasks and score it")
    s.add_argument("--harness", default="reference",
                   help="reference, learner, agent, cmd:<command> or module:Class")
    s.add_argument("--track", default="stateless", choices=("stateless", "persistent"),
                   help="persistent keeps the harness across each stream (needs --set streams)")
    s.add_argument("--tools", default="all", help="for --harness agent: all, oracle or search")
    s.add_argument("--tasks", help="comma-separated id prefixes")
    s.add_argument("--trials", type=int, default=1)
    s.add_argument("--run", help="run id; rerunning one resumes it")
    s.add_argument("--base", help="an oracle run on the same seed, set, mess and model, for token resistance")
    s.add_argument("--paraphrases", help="a file from `tpz paraphrase`: use its rewordings of the prompts")
    s.add_argument("--budget", type=float, default=3.0,
                   help="calls a task may make, as a multiple of its minimum (default 3, floor 10; 0 for no budget)")
    bench_args(s)
    provider_args(s)
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("score", help="report on runs")
    s.add_argument("runs", nargs="+")
    s.add_argument("--base", help="an oracle run on the same seed, set, mess and model, for token resistance")
    s.set_defaults(fn=cmd_score)

    s = sub.add_parser("compare", help="compare two runs, paired by task")
    s.add_argument("a")
    s.add_argument("b")
    s.set_defaults(fn=cmd_compare)

    a = p.parse_args(argv)
    a.fn(a)
