import argparse
import json
import sys

from . import tasks as T


def _provider(a):
    if not a.provider:
        return None
    from .providers import make, parse_opts
    return make(a.provider, a.model, parse_opts(a.opt))


def _tasks(a):
    return T.select(T.build(), a.tasks.split(",") if a.tasks else None)


def cmd_doctor(a):
    from .doctor import doctor
    sys.exit(0 if doctor(_provider(a)) else 1)


def cmd_tools(a):
    from . import engine
    for p in engine.load().values():
        if a.package and p.name != a.package:
            continue
        print(f"{p.name}: {p.description} ({len(p.tools)} tools; "
              + ", ".join(f"{k} {v}" for k, v in p.style.items()) + ")")
        for t in p.tools.values():
            print(f"  {t.name:<22} {t.description}")
            if a.schemas:
                print("    " + json.dumps(t.input_schema))


def cmd_gen(a):
    ts = _tasks(a)
    if a.json:
        sys.stdout.write(T.dump(ts))
        return
    for t in ts:
        want = "unable" if t.unable else json.dumps(t.answer)
        print(f"{t.id:<14} min {t.min_calls:>2} calls  {want[:40]:<40}  {t.prompt}")
    print(f"{len(ts)} tasks, seed key {T.seed_key(T.release_seed())}", file=sys.stderr)


def cmd_verify(a):
    from .verify import verify
    sys.exit(0 if verify(a.seeds.split(",") if a.seeds else None) else 1)


def cmd_serve(a):
    from . import engine
    from .server import Backend, Server
    from .world import generate
    backend = Backend(generate(T.release_seed()), engine.load(), open_tokens=True)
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
    from .analysis import load, report
    from .harness import make
    from .run import run
    harness = make(a.harness, _provider(a), a.tools, a.model)
    out = run(harness, _tasks(a), a.run, a.trials)
    print()
    print(report(*load(str(out))))
    print(f"rows: {out / 'rows.jsonl'}")


def cmd_score(a):
    from .analysis import load, report
    for r in a.runs:
        print(report(*load(r)))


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

    s = sub.add_parser("doctor", help="check this machine can run everything")
    provider_args(s)
    s.set_defaults(fn=cmd_doctor)

    s = sub.add_parser("tools", help="list the packages and their tools")
    s.add_argument("package", nargs="?")
    s.add_argument("--schemas", action="store_true")
    s.set_defaults(fn=cmd_tools)

    s = sub.add_parser("gen", help="list the tasks for this seed")
    s.add_argument("--tasks", help="comma-separated id prefixes: lookup, join-0, ...")
    s.add_argument("--json", action="store_true", help="full task records, reference programs included")
    s.set_defaults(fn=cmd_gen)

    s = sub.add_parser("verify", help="check every reference program, here and over the wire")
    s.add_argument("--seeds", help="comma-separated seeds (default: TPZ_SEED and three others)")
    s.set_defaults(fn=cmd_verify)

    s = sub.add_parser("serve", help="serve the backend to explore by hand or with any MCP client")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=7341)
    s.set_defaults(fn=cmd_serve)

    s = sub.add_parser("run", help="run a harness on the tasks and score it")
    s.add_argument("--harness", default="reference", help="reference, agent, cmd:<command> or module:Class")
    s.add_argument("--tools", default="all", help="for --harness agent: all, oracle or search")
    s.add_argument("--tasks", help="comma-separated id prefixes")
    s.add_argument("--trials", type=int, default=1)
    s.add_argument("--run", help="run id; rerunning one resumes it")
    provider_args(s)
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("score", help="report on runs")
    s.add_argument("runs", nargs="+")
    s.set_defaults(fn=cmd_score)

    s = sub.add_parser("compare", help="compare two runs, paired by task")
    s.add_argument("a")
    s.add_argument("b")
    s.set_defaults(fn=cmd_compare)

    a = p.parse_args(argv)
    a.fn(a)
