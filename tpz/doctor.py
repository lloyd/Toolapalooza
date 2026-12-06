import sys
import tempfile
from pathlib import Path


def doctor(provider=None) -> bool:
    """Checks, in order, everything a run needs. Every failure names a fix."""
    ok = True

    def check(name, fn, fix):
        nonlocal ok
        try:
            detail = fn()
            print(f"ok    {name}" + (f": {detail}" if detail else ""))
            return True
        except Exception as e:
            print(f"FAIL  {name}: {type(e).__name__}: {e}\n      fix: {fix}")
            ok = False
            return False

    def python():
        if sys.version_info < (3, 12):
            raise RuntimeError(f"Python {sys.version.split()[0]}")
        return sys.version.split()[0]
    check("Python 3.12 or later", python, "install Python 3.12+ (python.org, brew, apt or uv)")

    from . import engine, tasks
    from .world import generate
    seed = tasks.release_seed()
    check("package specs", lambda: ", ".join(f"{p.name} ({len(p.tools)} tools)" for p in engine.load(seed, 3).values())
          + " at mess 3",
          "a spec in packages/ is malformed: the error names the file and field")
    check("world", lambda: f"{sum(len(t) for t in generate(tasks.release_seed()).data.values())} records", "file a bug")
    check("tasks", lambda: f"{len(tasks.build(seed, engine.load(seed, 3), 'sweep'))} sweep tasks at mess 3, "
          f"seed key {tasks.seed_key(seed)}",
          "a reference program disagrees with the world: the error names the task")

    def wire():
        from .analysis import load
        from .harness import ReferenceHarness
        from .run import run
        with tempfile.TemporaryDirectory() as d:
            sweep = tasks.build(seed, engine.load(seed, 3), "sweep")
            out = run(ReferenceHarness(), tasks.select(sweep, ["lookup-01", "write-01"]), "doctor",
                      out_dir=Path(d), quiet=True, mess=3, task_set="sweep")
            _, rows = load(str(out))
        if not all(r["success"] for r in rows):
            raise RuntimeError("the reference replay failed")
        return "served on a local port, two tasks replayed over HTTP"
    check("server", wire, "something is blocking local ports; try `python3 -m tpz serve` to see the error")

    def mcp():
        from .harness import Mcp
        from .server import Backend, Server
        with Server(Backend(generate(tasks.release_seed()), engine.load())) as s:
            s.backend.open("doctor")
            n = len(Mcp(f"{s.url}/t/doctor/mcp/tracker").tools())
        return f"tools/list over MCP gave {n} tools"
    check("MCP", mcp, "file a bug")

    if provider is not None:
        check(f"provider {provider.name} ({provider.model})", provider.check,
              "anthropic: pip install anthropic, then `ant auth login` or set ANTHROPIC_API_KEY; "
              "openai: start the server and pass --opt base_url=...")
    print("all good" if ok else "some checks failed")
    return ok
