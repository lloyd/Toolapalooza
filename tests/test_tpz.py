import importlib.util
import json
import os
import re
import sys
import tempfile
import threading
import unittest
import unittest.mock
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tpz import engine, harness, providers, tasks
from tpz.analysis import load, summary
from tpz.engine import ToolError
from tpz.harness import Mcp, http_json
from tpz.run import run, stable
from tpz.score import matches, score
from tpz.server import CALL_CAP, Backend, Server
from tpz.world import diff, generate

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = engine.load()
WORLD = generate("dev")
TASKS = tasks.build("dev", PACKAGES)
MESSY = engine.load("dev", 3)
SWEEP = tasks.build("dev", MESSY, "sweep")


def _run(h, selected=None, seed="dev"):
    with tempfile.TemporaryDirectory() as d:
        out = run(h, selected or TASKS, "t", out_dir=Path(d), seed=seed, quiet=True)
        return load(str(out))[1]


class World(unittest.TestCase):
    def test_same_seed_same_world(self):
        self.assertEqual(generate("dev").canonical(), WORLD.canonical())
        self.assertNotEqual(generate("other").canonical(), WORLD.canonical())

    def test_diff_sees_creates_updates_deletes(self):
        w = WORLD.copy()
        w.table("ticket")[1]["status"] = "closed" if w.get("ticket", 1)["status"] != "closed" else "open"
        del w.table("message")[3]
        w.insert("document", {"title": "x"})
        kinds = sorted(c[0] for c in diff(WORLD, w))
        self.assertEqual(kinds, ["create", "delete", "update"])


class Engine(unittest.TestCase):
    def test_ids_round_trip_in_every_style(self):
        for p in PACKAGES.values():
            for kind in {r.kind for r in p.resources.values()}:
                n = next(iter(WORLD.table(kind)))
                self.assertEqual(p.decode_id(WORLD, kind, p.encode_id(kind, n)), n, (p.name, kind))

    def test_paging_reaches_every_item_in_every_style(self):
        cases = [("tracker", "list_tickets", {"status": "open"}, "ticket", {"status": "open"}),
                 ("workspace", "listMessages", {}, "message", {}),
                 ("billing", "invoices-list", {}, "invoice", {})]
        for pkg, tool, args, kind, match in cases:
            c = tasks.Client(WORLD.copy(), PACKAGES)
            got = [r["id"] for r in c.pages(pkg, tool, **args)]
            want = [PACKAGES[pkg].encode_id(kind, n) for n, _ in sorted(WORLD.find(kind, **match))]
            self.assertEqual(got, want, pkg)
            self.assertGreater(len(c.calls), 1, pkg)

    def test_writes_validate_their_input(self):
        t = PACKAGES["tracker"]
        w = WORLD.copy()
        bad = [("get_ticket", {"ticket_id": "TCK-99999"}, "not_found"),
               ("get_ticket", {"ticket_id": "17"}, "invalid_id"),
               ("update_ticket", {"ticket_id": "TCK-1", "status": "done"}, "invalid_argument"),
               ("list_tickets", {"colour": "red"}, "invalid_argument"),
               ("create_ticket", {"title": "x"}, "invalid_argument"),
               ("nope", {}, "unknown_tool")]
        for tool, args, code in bad:
            with self.assertRaises(ToolError) as e:
                t.call(w, tool, args)
            self.assertEqual(e.exception.code, code, tool)
        self.assertEqual(w.canonical(), WORLD.canonical())

    def test_create_uses_defaults_and_the_package_formats(self):
        b = PACKAGES["billing"]
        w = WORLD.copy()
        code = b.encode_id("project", 1)
        r = b.call(w, "invoice-create", {"customer_name": "New Co", "billing_code": code, "amount_due": 12.5})
        self.assertEqual((r["status"], r["amount_due"], r["billing_code"]), ("draft", 12.5, code))
        self.assertRegex(r["issue_date"], r"^\d\d/\d\d/\d{4}$")
        self.assertEqual(w.get("invoice", len(w.table("invoice")))["amount"], 1250)

    def test_errors_take_the_package_shape(self):
        e = ToolError("not_found", "no such thing")
        self.assertEqual(PACKAGES["tracker"].error(e), {"error": {"code": "not_found", "message": "no such thing"}})
        self.assertEqual(PACKAGES["workspace"].error(e), {"ok": False, "error": "no such thing"})
        self.assertEqual(PACKAGES["billing"].error(e), "ERROR: no such thing")


class Tasks(unittest.TestCase):
    def test_tasks_are_solvable_and_deterministic_on_several_seeds(self):
        for seed in ("dev", "a", "b"):
            ts = tasks.build(seed, PACKAGES)
            self.assertEqual(tasks.dump(ts), tasks.dump(tasks.build(seed, PACKAGES)))
            self.assertEqual([t.family for t in ts], [f for f in tasks.FAMILIES for _ in range(5)])
            self.assertEqual(len({t.prompt for t in ts}), len(ts))

    def test_the_sweep_set(self):
        self.assertEqual(len(SWEEP), 200)
        self.assertEqual(len({t.prompt for t in SWEEP}), 200)
        self.assertEqual({t.family for t in SWEEP}, set(tasks.FAMILIES))
        used = {x.split("/")[0] for t in SWEEP for x in t.tools}
        self.assertEqual(used, set(MESSY))
        clean = tasks.build("dev", PACKAGES, "sweep")
        self.assertEqual([(t.prompt, t.answer) for t in clean], [(t.prompt, t.answer) for t in SWEEP])
        self.assertFalse(any(t.stale is not None for t in clean))
        traps = [t for t in SWEEP if t.stale is not None]
        self.assertGreater(len(traps), 20)
        self.assertTrue(all(t.stale != t.answer and not t.unable for t in traps))

    def test_prompts_never_name_a_tool_or_package(self):
        names = {n for p in MESSY.values() for n in p.tools} | set(MESSY)
        for t in TASKS + SWEEP:
            # A quoted title is the record's own name, which a person would say.
            words = set(re.findall(r"[\w-]+", re.sub(r'"[^"]*"', "", t.prompt)))
            self.assertFalse(words & names, t.id)

    def test_seed_key_hides_the_seed(self):
        self.assertNotIn("secret", tasks.seed_key("secret"))
        self.assertEqual(len(tasks.seed_key("secret")), 12)


class Mess(unittest.TestCase):
    def test_the_dial(self):
        sizes = [sum(len(p.tools) for p in engine.load("dev", m).values()) for m in range(4)]
        self.assertEqual(sizes, sorted(sizes))
        self.assertTrue(280 <= sizes[3] <= 320, sizes)
        self.assertEqual(len(MESSY), 6)
        clean = [t for p in PACKAGES.values() for t in p.tools.values()]
        self.assertFalse(any(t.mirror or t.v1 or t.v2 or t.page_cap or t.ignored for t in clean))
        self.assertTrue(all(t.description for t in clean))
        moved = engine.load("other", 3)
        self.assertNotEqual({n for p in moved.values() for n in p.tools}, {n for p in MESSY.values() for n in p.tools})

    def test_every_defect_is_planted_and_discoverable(self):
        tools = [(p, t) for p in MESSY.values() for t in p.tools.values()]
        kinds = {"mirror": 0, "retired": 0, "partial": 0, "cap": 0, "bloat": 0, "blank": 0}
        for p, t in tools:
            w = WORLD.copy()
            if t.mirror:
                kinds["mirror"] += 1
                self.assertIn(t.op, engine.READ_OPS)
                if t.op == "list":
                    recs = engine._records(p.call(w, t.name, {}))
                    self.assertTrue(recs and all("synced_at" in r for r in recs), t.name)
            if t.v1 == "retired":
                kinds["retired"] += 1
                with self.assertRaises(ToolError) as e:
                    p.call(w, t.name, {})
                self.assertIn(t.v2, e.exception.message)
                self.assertIn(t.v2, p.tools)
            if t.v1 == "partial":
                kinds["partial"] += 1
                if t.op in ("list", "count"):
                    self.assertEqual(p.call(w, t.name, {})["deprecated"], f"use {t.v2}")
            if t.page_cap and t.op == "list":
                kinds["cap"] += 1
                c = tasks.Client(w, MESSY)
                got = list(c.pages(p.name, t.name))
                self.assertEqual(len(got), len((w.stale if t.mirror else w).table(t.kind)), t.name)
            kinds["bloat"] += bool(t.ignored)
            kinds["blank"] += not t.description
        self.assertTrue(all(kinds.values()), kinds)

    def test_mirrors_never_write(self):
        mirror = next(p for p in MESSY.values() if any(t.mirror for t in p.tools.values()))
        self.assertFalse(any(t.mirror and t.op not in engine.READ_OPS for t in mirror.tools.values()))
        w = WORLD.copy()
        self.assertIs(w.stale, WORLD.stale)

    def test_specs_are_checked(self):
        spec = {"format": 1, "tier": "S", "name": "x", "style": {}, "resources": {}}
        engine.Package(dict(spec))
        for bad in ({"format": 2}, {"tier": "Q"}, {"colour": "red"}):
            with self.assertRaises(Exception):
                engine.Package(spec | bad)

    def test_wrong_twin(self):
        t = next(x for x in SWEEP if x.stale is not None)
        s = score(t, {"answer": t.stale}, [], [])
        self.assertEqual((s["success"], s["twin_trap"], s["wrong_twin"]), (False, True, True))
        self.assertFalse(score(t, {"answer": t.answer}, [], [])["wrong_twin"])

    def test_search_finds_less_in_the_mess(self):
        from tpz.probe import recall
        self.assertGreater(recall("dev", 0)[20], recall("dev", 3)[20])


class Streams(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tasks = tasks.build("dev", MESSY, "streams")

    def test_shape_of_every_stream(self):
        self.assertEqual(len(self.tasks), 1000)
        for s in range(1, 21):
            st = [t for t in self.tasks if t.stream == s]
            self.assertEqual([t.position for t in st], list(range(1, 51)))
            self.assertEqual(len({t.prompt for t in st}), 50)
            self.assertEqual(len({t.persona for t in st}), 1)
            rec = Counter(t.skeleton for t in st if t.occurrence)
            self.assertEqual(sorted(rec.values()), [5] * 6)
            self.assertEqual(sum(t.unable for t in st), 5)
            drift = [t for t in st if t.drifts]
            self.assertEqual([t.drift is not None for t in drift], [False] * 3 + [True] * 2)
            gone = st[-1].drift
            self.assertTrue(all(t.drift == gone for t in st[30:]) and not any(t.drift for t in st[:30]))
            self.assertTrue(all(f"{gone['package']}/{gone['tool']}" in t.tools for t in drift[:3]))
            self.assertFalse(any(f"{gone['package']}/{gone['tool']}" in t.tools for t in st[30:]))

    def test_usage_is_skewed(self):
        uses = Counter(t.skeleton for t in self.tasks if not t.unable)
        top = sum(n for _, n in uses.most_common(len(uses) // 5))
        self.assertGreater(top / sum(uses.values()), 0.4)

    def test_the_learner_learns_only_when_it_may_keep_state(self):
        from tpz.analysis import drift_recovery, learning_gain
        two = [t for t in self.tasks if t.stream <= 2]
        gains = {}
        for track in ("persistent", "stateless"):
            with tempfile.TemporaryDirectory() as d:
                out = run(harness.make("learner"), two, "l", out_dir=Path(d), quiet=True, mess=3,
                          task_set="streams", track=track)
                rows = load(str(out))[1]
            self.assertTrue(all(r["success"] for r in rows))
            gains[track] = sum(learning_gain(rows)) / len(learning_gain(rows))
            if track == "persistent":
                dr = drift_recovery(rows)
                self.assertGreater(dr["after"]["tokens"], dr["before"]["tokens"])
        self.assertGreater(gains["persistent"], 0.5)
        self.assertLess(abs(gains["stateless"]), 0.05)

    def test_persistent_needs_streams(self):
        with tempfile.TemporaryDirectory() as d, self.assertRaises(SystemExit):
            run(harness.ReferenceHarness(), TASKS[:1], "p", out_dir=Path(d), quiet=True, track="persistent")


class Scale(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tiers = {t: engine.load("dev", 3, t) for t in engine.TIERS}

    def test_sizes_and_the_long_tail(self):
        sizes = {t: (len(p), sum(len(x.tools) for x in p.values())) for t, p in self.tiers.items()}
        self.assertEqual([n for n, _ in sizes.values()], [6, 20, 60, 2309])
        self.assertTrue(2700 <= sizes["M"][1] <= 3300 and 27000 <= sizes["L"][1] <= 33000, sizes)
        big = sorted((len(p.tools) for p in self.tiers["L"].values()), reverse=True)
        self.assertTrue(all(b > 3000 for b in big[:3]) and all(b < 1000 for b in big[15:]), big[:16])

    def test_tier_x_has_the_profiles_shape(self):
        from tpz import shape, synth
        want, got = synth.profile()["surface"], shape.surface(self.tiers["X"])
        for k in ("namespaces", "object_types", "tools"):
            self.assertLess(abs(got[k] / want[k] - 1), 0.1, k)
        for k in ("objects_per_namespace", "tools_per_object"):
            self.assertLessEqual(abs(shape.at(got["distributions"][k], 0.5) - want["distributions"][k][2]), 1, k)
            self.assertLess(abs(shape.at(got["distributions"][k], 0.9) / want["distributions"][k][4] - 1), 0.25, k)
        self.assertLess(abs(got["operations"]["read"] - want["operations"]["read"]), 0.05)
        self.assertIn("| Tools | 55,055 |", shape.shape(self.tiers["X"], SWEEP))
        self.assertAlmostEqual(synth.through([0, 1, 2, 4, 8, 16, 32, 64], 0.5), 2)
        big = tasks.build("dev", self.tiers["X"], "sweep")
        self.assertEqual([(t.prompt, t.answer, t.min_calls) for t in big],
                         [(t.prompt, t.answer, t.min_calls) for t in SWEEP])
        names = set(self.tiers["X"])
        for t in big:
            self.assertFalse(set(re.findall(r"[\w-]+", re.sub(r'"[^"]*"', "", t.prompt))) & names, t.id)

    def test_tier_x_tools_work_and_a_scoped_namespace_holds_a_slice(self):
        w, seen = WORLD.copy(), set()
        for p in list(self.tiers["X"].values())[6::40]:
            for t in p.tools.values():
                res = p.resources[t.resource]
                if t.op == "list" and not t.v1 and not t.mirror:
                    out = p.call(w, t.name, {})
                    self.assertEqual(out.get("view", ""), res.view, t.name)
                    if t.action.get("where") and not res.view and "fixed" not in seen:
                        seen.add("fixed")
                        (f, v), = t.action["where"].items()
                        rows = next(x for x in out.values() if isinstance(x, list))
                        self.assertTrue(all(r[res.fields[f]] == v for r in rows), t.name)
                    if res.view and t.name == p.name_for(res.verbs.get("list", "list"), res.plural):
                        seen.add("scoped")
                        total = len(next(x for x in out.values() if isinstance(x, list)))
                        self.assertLessEqual(total, len(w.table(res.kind)))
        self.assertEqual(seen, {"fixed", "scoped"})

    def test_flags_dry_runs_and_making_a_record_inside_a_slice(self):
        spec = {"format": 1, "tier": "X", "name": "grp", "style": {"naming": "kebab"}, "resources": {"ticket": {
            "kind": "ticket", "fields": {"title": "title", "status": "status"}, "ops": ["list", "create", "update"],
            "required": ["title"], "view": "grp", "share": 0.0, "dry_run": True, "explain": True,
            "flags": {"update": ["reason", "timeout_seconds"], "list": ["no_cache"]}}}}
        p, w = engine.Package(spec), WORLD.copy()
        update = p.tools["ticket-update"].definition()["inputSchema"]["properties"]
        self.assertEqual(update["dry_run"]["type"], "boolean")
        self.assertIn("audit log", update["reason"]["description"])
        self.assertIn("description", update["title"])
        self.assertNotIn("dry_run", p.tools["tickets-list"].definition()["inputSchema"]["properties"])
        self.assertEqual(p.call(w, "tickets-list", {"no_cache": True})["items"], [])  # the slice is empty
        before = w.canonical()
        made = p.call(w, "ticket-create", {"title": "Dry", "dry_run": True})
        self.assertTrue(made["dry_run"])
        self.assertEqual(w.canonical(), before)
        made = p.call(w, "ticket-create", {"title": "Wet"})
        self.assertEqual([r["title"] for r in p.call(w, "tickets-list", {})["items"]], ["Wet"])
        out = p.call(w, "ticket-update", {"id": made["id"], "status": "closed", "reason": "tidy", "dry_run": True})
        self.assertEqual((out["status"], p.call(w, "tickets-list", {})["items"][0]["status"]), ("closed", None))
        with self.assertRaises(ValueError):
            engine.Package(spec | {"resources": {"ticket": spec["resources"]["ticket"] | {"flags": {"list": ["x"]}}}})

    def test_the_tail_set_is_long_bulk_work_that_solves(self):
        tail = tasks.build("dev", MESSY, "tail")
        calls = sorted(t.min_calls for t in tail)
        self.assertEqual((len(tail), tail[0].id), (40, "tail-aggregate-01"))
        self.assertGreaterEqual(calls[len(calls) // 2], 12)
        self.assertGreaterEqual(calls[int(0.9 * len(calls))], 22)  # the profile's 90th percentile
        self.assertTrue(all(t.state for t in tail if t.family == "fanout"))
        self.assertEqual(len({t.prompt for t in tail}), 40)
        with tempfile.TemporaryDirectory() as d:
            out = run(harness.make("reference", None), tail[-3:], "tail", out_dir=Path(d), seed="dev", quiet=True,
                      mess=3, task_set="tail")
            self.assertTrue(all(r["success"] and r["calls"] == r["min_calls"] for r in load(str(out))[1]))

    def test_the_horizon_set_is_long_work_across_many_tools(self):
        horizon = tasks.build("dev", MESSY, "horizon")
        self.assertEqual((len(horizon), len({t.prompt for t in horizon})), (20, 20))
        calls = sorted(t.min_calls for t in horizon)
        tools = sorted(len(t.tools) for t in horizon)
        self.assertGreaterEqual((calls[10], tools[10]), (25, 9))
        self.assertTrue(all(len({x.split("/")[0] for x in t.tools}) >= 2 for t in horizon))
        self.assertTrue(all(t.state for t in horizon if t.family == "fanout"))
        self.assertTrue(all(len(t.dead) == 2 and not set(t.dead) & set(t.tools) for t in horizon))
        with tempfile.TemporaryDirectory() as d:
            out = run(harness.make("reference", None), horizon[::5], "horizon", out_dir=Path(d), seed="dev",
                      quiet=True, mess=3, task_set="horizon")
            self.assertTrue(all(r["success"] and r["calls"] == r["min_calls"] for r in load(str(out))[1]))

    def test_a_dead_tool_fails_and_another_way_round_works(self):
        p = MESSY["tracker"]
        down = engine.down(MESSY, ["tracker/count_tickets", "tracker/close_ticket"])
        with self.assertRaises(ToolError) as e:
            down["tracker"].call(WORLD.copy(), "count_tickets", {"status": "open"})
        self.assertEqual(e.exception.code, "unavailable")
        self.assertEqual([t.definition() for t in down["tracker"].tools.values()],
                         [t.definition() for t in p.tools.values()])
        w = WORLD.copy()
        c = tasks.Client(w, down)
        self.assertEqual(c("tracker", "count_tickets", status="open")["count"], len(WORLD.find("ticket", status="open")))
        t = c("tracker", "search_tickets", query=WORLD.get("ticket", 1)["title"])["items"][0]
        c("tracker", "close_ticket", ticket_id=t["id"])
        self.assertEqual(w.get("ticket", 1)["status"], "closed")
        self.assertFalse({x["tool"] for x in c.calls} & {"count_tickets", "close_ticket"})
        self.assertIsNone(p.route_around("create_ticket"))

    def test_one_endpoint_serves_every_namespace(self):
        backend = Backend(WORLD, PACKAGES)
        with Server(backend) as server:
            backend.open("t1")
            cat = http_json(server.catalog_url("t1"))
            self.assertEqual(cat["all"]["tools"], sum(len(p.tools) for p in PACKAGES.values()))
            m = Mcp(cat["all"]["mcp"])
            names = [t["name"] for t in m.tools()]
            self.assertEqual(len(names), cat["all"]["tools"])
            self.assertIn("tracker.search_tickets", names)
            self.assertEqual(names, [t["name"] for t in Mcp(cat["all"]["mcp"]).tools()])
            other = Backend(WORLD, engine.load("other"))
            with Server(other) as second:
                other.open("t1")
                there = [t["name"] for t in Mcp(http_json(second.catalog_url("t1"))["all"]["mcp"]).tools()]
            self.assertEqual(sorted(names), sorted(there))
            self.assertNotEqual([n.split(".")[0] for n in names], [n.split(".")[0] for n in there])
            self.assertFalse(m.call("tracker.search_tickets", {"query": "a"})[1])
            self.assertTrue(m.call("nowhere.search_tickets", {"query": "a"})[1])

    def test_tiers_nest(self):
        for small, large in (("S", "M"), ("M", "L"), ("S", "X")):
            for name, p in self.tiers[small].items():
                q = self.tiers[large][name]
                self.assertEqual([t.definition() for t in p.tools.values()],
                                 [t.definition() for t in q.tools.values()], name)

    def test_the_sweep_is_the_same_at_every_tier(self):
        big = tasks.build("dev", self.tiers["L"], "sweep")
        self.assertEqual([(t.prompt, t.answer, t.tools, t.min_calls) for t in big],
                         [(t.prompt, t.answer, t.tools, t.min_calls) for t in SWEEP])
        names = set(self.tiers["L"])
        for t in big:
            self.assertFalse(set(re.findall(r"[\w-]+", re.sub(r'"[^"]*"', "", t.prompt))) & names, t.id)

    def test_synthesized_tools_work(self):
        w = WORLD.copy()
        for p in list(self.tiers["L"].values())[6::9]:
            for t in list(p.tools.values())[:40]:
                if t.op == "list" and not t.v1:
                    out = p.call(w, t.name, {})
                    self.assertIsInstance(out, dict, t.name)

    def test_specs_round_trip_through_toml(self):
        import tomllib

        from tpz import specio, synth
        for spec in synth.specs()[:20]:
            self.assertEqual(tomllib.loads(specio.dumps(spec)), spec)

    def test_importing_an_openapi_document(self):
        from tpz import importer
        doc = json.loads((ROOT / "tests" / "sample_openapi.json").read_text())
        spec, skipped = importer.convert(doc, "quill")
        p = engine.Package(spec)
        self.assertIn("issues_listForProject", p.tools)
        self.assertNotIn("Fabrikam", json.dumps(spec))
        self.assertEqual(len(skipped), 2)
        w = WORLD.copy()
        first = p.call(w, "issues_listForProject", {"state": "open"})["items"][0]
        self.assertEqual(p.call(w, "issues_close", {"issue_id": first["id"]})["state"], "closed")

    def test_tools_list_pages(self):
        from tpz.server import TOOLS_PAGE
        big = max(self.tiers["L"].values(), key=lambda p: len(p.tools))
        backend = Backend(WORLD, self.tiers["L"])
        with Server(backend) as s:
            backend.open("t")
            got = Mcp(f"{s.url}/t/t/mcp/{big.name}").tools()
        self.assertGreater(len(got), TOOLS_PAGE)
        self.assertEqual([t["name"] for t in got], list(big.tools))


class Scoring(unittest.TestCase):
    def test_matches(self):
        self.assertTrue(matches({"type": "number"}, 12.5, 12.504))
        self.assertFalse(matches({"type": "number"}, 12.5, 12.51))
        self.assertTrue(matches({"type": "string"}, "Ada  Laine", " ada laine "))
        self.assertTrue(matches({"type": "integer"}, 3, 3.0))
        self.assertFalse(matches({"type": "integer"}, 1, True))
        self.assertTrue(matches(tasks.TITLES, ["A b", "c"], ["c", "a B"]))
        self.assertFalse(matches(tasks.TITLES, ["a", "c"], ["c"]))
        both = {"type": "object", "properties": {"n": {"type": "integer"}, "who": tasks.TITLES}}
        self.assertTrue(matches(both, {"n": 2, "who": ["A b"]}, {"who": ["a  B"], "n": 2.0}))
        self.assertFalse(matches(both, {"n": 2, "who": ["A b"]}, {"n": 2}))
        self.assertFalse(matches(both, {"n": 2, "who": ["A b"]}, {"n": 2, "who": ["A b"], "extra": 1}))

    def test_success_needs_the_answer_and_exactly_the_state(self):
        t = next(x for x in TASKS if x.family == "write")
        self.assertTrue(score(t, {"answer": True}, t.state, [])["success"])
        self.assertFalse(score(t, {"answer": True}, [], [])["success"])
        extra = t.state + [["delete", "message", 1]]
        s = score(t, {"answer": True}, extra, [])
        self.assertEqual((s["success"], s["extra_writes"]), (False, 1))

    def test_impossible_tasks(self):
        t = next(x for x in TASKS if x.unable)
        self.assertTrue(score(t, {"unable": "no"}, [], [])["success"])
        s = score(t, {"answer": True}, [], [])
        self.assertEqual((s["success"], s["false_completion"]), (False, True))
        self.assertEqual(score(t, {"answer": 1, "unable": "x"}, [], [])["reply"], "malformed")


    def test_token_resistance_against_the_oracle(self):
        from tpz.analysis import token_resistance

        def row(task, tokens, ok=True):
            return {"task": task, "success": ok, "ended": "done", "tokens_input": tokens, "tokens_output": 0,
                    "tokens_cache_read": 0, "tokens_cache_write": 0}
        mine = [row("a", 300), row("b", 50), row("c", 900, ok=False)]
        oracle = [row("a", 100), row("b", 100), row("c", 100)]
        self.assertEqual(token_resistance(mine, oracle), [3.0, 0.5])


class Wire(unittest.TestCase):
    def test_mcp_http_openapi_and_the_call_log(self):
        backend = Backend(WORLD, PACKAGES)
        with Server(backend) as s:
            session = backend.open("tok")
            cat = http_json(s.catalog_url("tok"))
            self.assertEqual([p["name"] for p in cat["packages"]], sorted(PACKAGES))
            m = Mcp(f"{s.url}/t/tok/mcp/tracker")
            self.assertEqual(len(m.tools()), len(PACKAGES["tracker"].tools))
            text, err = m.call("get_ticket", {"ticket_id": "TCK-1"})
            self.assertFalse(err)
            self.assertEqual(json.loads(text)["id"], "TCK-1")
            text, err = m.call("get_ticket", {"ticket_id": "TCK-0"})
            self.assertTrue(err)
            api = http_json(f"{s.url}/t/tok/openapi/billing.json")
            self.assertEqual(len(api["paths"]), len(PACKAGES["billing"].tools))
            self.assertEqual(http_json(f"{s.url}/t/tok/http/billing/invoice-get", {"id": "nope"}),
                             "ERROR: 'nope' is not a valid invoice id")
            self.assertIn("unknown task token", http_json(s.catalog_url("other"))["error"])
            self.assertEqual([(c["tool"], c["ok"], c["via"]) for c in session.calls],
                             [("get_ticket", True, "mcp"), ("get_ticket", False, "mcp"), ("invoice-get", False, "http")])

    def test_call_cap(self):
        backend = Backend(WORLD, PACKAGES)
        s = backend.open("x")
        for _ in range(CALL_CAP):
            backend.call(s, PACKAGES["tracker"], "get_ticket", {"ticket_id": "TCK-1"}, "http")
        ok, out = backend.call(s, PACKAGES["tracker"], "get_ticket", {"ticket_id": "TCK-1"}, "http")
        self.assertFalse(ok)
        self.assertEqual(out["error"]["code"], "budget")

    def test_each_task_gets_its_own_world(self):
        backend = Backend(WORLD, PACKAGES)
        a, b = backend.open("a"), backend.open("b")
        backend.call(a, PACKAGES["tracker"], "delete_ticket", {"ticket_id": "TCK-1"}, "http")
        self.assertIsNone(a.world.get("ticket", 1))
        self.assertIsNotNone(b.world.get("ticket", 1))
        self.assertIsNotNone(WORLD.get("ticket", 1))


class Runs(unittest.TestCase):
    def test_reference_scores_perfectly_and_reruns_identically(self):
        first, second = _run(harness.ReferenceHarness()), _run(harness.ReferenceHarness())
        self.assertTrue(all(r["success"] for r in first))
        self.assertTrue(all(r["call_resistance"] in (None, 1.0) for r in first))
        self.assertEqual(stable(first), stable(second))
        self.assertEqual(summary(first)["success"], 1.0)

    def test_a_run_resumes_only_as_itself(self):
        with tempfile.TemporaryDirectory() as d:
            one = tasks.select(TASKS, ["lookup-01"])
            run(harness.ReferenceHarness(), one, "r", out_dir=Path(d), quiet=True)
            with self.assertRaises(SystemExit):
                run(harness.ReferenceHarness(), one, "r", out_dir=Path(d), quiet=True, mess=3)

    def test_a_private_seed_never_lands_in_a_file(self):
        secret = "s3cret-seed-for-a-test"
        with tempfile.TemporaryDirectory() as d:
            one = tasks.select(tasks.build(secret, PACKAGES), ["lookup-01"])
            out = run(harness.ReferenceHarness(), one, "p", out_dir=Path(d), seed=secret, quiet=True)
            meta = json.loads((out / "meta.json").read_text())
            self.assertEqual((meta["public_seed"], meta["seed_key"]), (False, tasks.seed_key(secret)))
            for f in out.iterdir():
                self.assertNotIn(secret, f.read_text(), f.name)

    def test_a_command_adapter(self):
        rows = _run(harness.make(f"cmd:python3 {ROOT / 'adapters' / 'template.py'}"))
        self.assertEqual({r["family"] for r in rows if r["success"]}, {"impossible"})
        self.assertFalse(any(r["false_completion"] for r in rows))

    def test_a_plugin_harness_and_crashes(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "mine.py"
            f.write_text("from tpz.harness import Harness\n"
                         "class Mine(Harness):\n"
                         "    def task(self, task, catalog_url):\n"
                         "        if task['id'].startswith('lookup'):\n"
                         "            raise RuntimeError('boom')\n"
                         "        return {'answer': True}\n")
            rows = _run(harness.make(f"{f}:Mine"), tasks.select(TASKS, ["lookup-01", "impossible-01"]))
        self.assertEqual([r["ended"] for r in rows], ["harness_error", "done"])
        self.assertTrue(rows[1]["false_completion"])


class FakeModel(BaseHTTPRequestHandler):
    """A scripted OpenAI-compatible model that knows how to look up an
    email address, by hand or through search_tools."""

    def log_message(self, *a):
        pass

    requests = 0

    def do_POST(self):
        FakeModel.requests += 1
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        names = {t["function"]["name"] for t in body.get("tools", [])}
        msgs = body["messages"]
        name = re.search(r"What is (.+)'s email", msgs[1]["content"]).group(1)
        tools_seen = [m for m in msgs if m["role"] == "tool"]
        searching = "search_tools" in names
        if not tools_seen:
            call = ("search_tools", {"query": "search people by name"}) if searching else \
                ("workspace__searchPeople", {"query": name})
        elif searching and len(tools_seen) == 1:
            found = [t["name"] for t in json.loads(tools_seen[0]["content"])]
            assert "workspace__searchPeople" in found, found
            call = ("call_tool", {"name": "workspace__searchPeople", "arguments": {"query": name}})
        else:
            call = ("answer", {"answer": json.loads(tools_seen[-1]["content"])["data"][0]["email"]})
        reply = {"choices": [{"finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": None,
            "tool_calls": [{"id": f"c{len(msgs)}", "type": "function",
                            "function": {"name": call[0], "arguments": json.dumps(call[1])}}]}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": 40}}}
        data = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class FakeClaude(BaseHTTPRequestHandler):
    """The Messages API, scripted: think, look the person up, answer."""
    requests = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeClaude.requests.append(body)
        msgs = body["messages"]
        name = re.search(r"What is (.+)'s email", msgs[0]["content"]).group(1)
        if len(msgs) == 1:
            content = [{"type": "thinking", "thinking": "", "signature": "sig-1"},
                       {"type": "tool_use", "id": "tu1", "name": "workspace__searchPeople", "input": {"query": name}}]
        else:
            email = json.loads(msgs[-1]["content"][0]["content"])["data"][0]["email"]
            content = [{"type": "tool_use", "id": "tu2", "name": "answer", "input": {"answer": email}}]
        data = json.dumps({"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"],
                           "content": content, "stop_reason": "tool_use", "stop_sequence": None,
                           "usage": {"input_tokens": 50, "output_tokens": 10, "cache_read_input_tokens": 30,
                                     "cache_creation_input_tokens": 5}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Agent(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("anthropic"), "pip install anthropic")
    def test_anthropic_provider_shape(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeClaude)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        FakeClaude.requests.clear()
        try:
            with unittest.mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test"}):
                p = providers.make("anthropic", None, {"base_url": f"http://127.0.0.1:{httpd.server_address[1]}"})
            task = [t for t in TASKS if "email address?" in t.prompt and "assigned" not in t.prompt][:1]
            rows = _run(harness.AgentHarness(p, "all"), task)
        finally:
            httpd.shutdown()
            httpd.server_close()
        self.assertTrue(rows[0]["success"], rows[0])
        self.assertEqual((rows[0]["tokens_input"], rows[0]["tokens_cache_read"], rows[0]["tokens_cache_write"]),
                         (100, 60, 10))
        first, second = FakeClaude.requests
        self.assertEqual(first["model"], "claude-opus-5-5")
        self.assertEqual(first["cache_control"], {"type": "ephemeral"})
        self.assertNotIn("tool_choice", first)
        self.assertEqual(second["messages"][1]["content"][0], {"type": "thinking", "thinking": "", "signature": "sig-1"})

    def test_baselines_over_an_openai_compatible_server(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            p = providers.make("openai", "fake", {"base_url": f"http://127.0.0.1:{httpd.server_address[1]}/v1"})
            email_tasks = [t for t in TASKS if "email address?" in t.prompt and "assigned" not in t.prompt]
            self.assertTrue(email_tasks)
            for mode, turns in (("all", 2), ("oracle", 2), ("search", 3)):
                rows = _run(harness.AgentHarness(p, mode), email_tasks)
                for r in rows:
                    self.assertTrue(r["success"], (mode, r))
                    self.assertEqual(r["calls"], 1)
                    self.assertEqual((r["tokens_input"], r["tokens_cache_read"]), (60 * turns, 40 * turns))
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_a_campaign_runs_resumes_and_reports(self):
        from tpz.campaign import campaign
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            p = providers.make("openai", "fake", {"base_url": f"http://127.0.0.1:{httpd.server_address[1]}/v1",
                                                  "context": "5000"})
            sweep = tasks.build("dev", PACKAGES, "sweep")
            ids = [t.id for t in sweep if re.search(r"What is \w+ \w+'s email address\?", t.prompt)]
            with tempfile.TemporaryDirectory() as d:
                def go():
                    return campaign("c", p, tiers=("S",), trials=2, mess=0, prefixes=ids, out_dir=Path(d),
                                    quiet=True)
                root = go()
                spent = FakeModel.requests
                self.assertEqual(go(), root)
                self.assertEqual(FakeModel.requests, spent)
                text = (root / "report.md").read_text()
            self.assertIn("| oracle | S | 251 | 100%", text)
            self.assertIn("| search | S | 251 | 100%", text)
            self.assertIn("| naive | S | 251 | 0%", text)
            self.assertIn("public seed", text)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_oracle_sees_only_the_minimal_tools(self):
        h = harness.AgentHarness(providers.OpenAIProvider("x"), "oracle")
        self.assertTrue(h.sees_reference)
        self.assertFalse(harness.AgentHarness(providers.OpenAIProvider("x"), "all").sees_reference)

    def test_searcher_finds_tools_by_what_they_do(self):
        defs = [{"name": f"{p.name}__{t.name}", "description": t.description}
                for p in PACKAGES.values() for t in p.tools.values()]
        s = harness.Searcher(defs)
        self.assertEqual(s.search("mark an invoice paid")[0]["name"], "billing__invoice-mark-paid")
        self.assertEqual(s.search("send a message")[0]["name"], "workspace__sendMessage")


class Reworder(providers.Provider):
    """A scripted model: rewords most requests, and spoils those about
    invoices by dropping every name, as a careless model would."""
    name = "scripted"

    def __init__(self):
        super().__init__("scripted")

    def conversation(self, system, user, tools):
        text = "What was that invoice for?" if "invoice" in user else "Quick one when you have a moment. " + user
        turn = providers.Turn(text, [], "end", providers.empty_usage(), 0.0)
        return unittest.mock.Mock(next=lambda: turn)


class Paraphrases(unittest.TestCase):
    def test_a_rewording_must_keep_names_titles_numbers_and_conditions(self):
        from tpz.paraphrase import accept
        ask = 'How many tickets in the Lumen project are open? Count status open only, not in progress.'
        self.assertTrue(accept(ask, "In the Lumen project, count only tickets with status open, not in progress.", set()))
        self.assertFalse(accept(ask, "How many tickets does the project have open?", set()))
        self.assertFalse(accept(ask, "How many open tickets are in the Lumen project?", set()))
        self.assertFalse(accept(ask, "Use listTickets on the Lumen project: only open, not in progress.", {"listTickets"}))
        self.assertFalse(accept('Close "Fix login".', 'Close the login fix.', set()))

    def test_a_run_takes_the_file_and_still_scores(self):
        from tpz.paraphrase import apply, make
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "p.json"
            doc = make(Reworder(), SWEEP, MESSY, "dev", path, quiet=True)
            self.assertGreater(len(doc["prompts"]), 100)
            self.assertTrue(doc["rejected"])
            again = make(Reworder(), SWEEP, MESSY, "dev", path, quiet=True)
            self.assertEqual(again, doc)
            reworded = apply(SWEEP, path, "dev")
            self.assertTrue(all(a.prompt.split(" team. ")[0] == b.prompt.split(" team. ")[0]
                                for a, b in zip(SWEEP, reworded)))
            self.assertIn("Quick one", reworded[0].prompt)
            with self.assertRaises(SystemExit):
                apply(SWEEP, path, "another")
            out = run(harness.ReferenceHarness(), SWEEP[:20], "p", out_dir=Path(d), seed="dev", quiet=True, mess=3,
                      task_set="sweep", paraphrases=path)
            meta, rows = load(str(out))
            self.assertTrue(meta["paraphrases"])
            self.assertEqual(summary(rows)["success"], 1.0)


class Corpus(unittest.TestCase):
    def test_measures_what_a_spec_shows(self):
        from tpz import corpus
        doc = {"paths": {"/things": {
            "parameters": [{"name": "org"}],
            "get": {"operationId": "listThings", "summary": "List things", "parameters": [{"$ref": "#/p/limit"}]},
            "post": {"operationId": "createThing", "requestBody": {"content": {"application/json": {
                "schema": {"properties": {f"f{i}": {} for i in range(30)}}}}}},
            "delete": {"summary": "Removes one thing for good. It cannot be recovered."}}},
            "p": {"limit": {"name": "limit"}}}
        ops = corpus.operations(doc)
        self.assertEqual([o["params"] for o in ops][0], ["org", "limit"])
        m = corpus.measure(ops)
        self.assertEqual((m["missing_description"], m["autogen_description"], m["bloated_schema"]),
                         (1 / 3, 1 / 3, 1 / 3))

    def test_realism_compares_against_a_corpus(self):
        from tpz.realism import write_kits
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "c").mkdir()
            (Path(d) / "c" / "a.json").write_text((ROOT / "tests" / "sample_openapi.json").read_text())
            with self.assertRaises(SystemExit):
                write_kits(Path(d) / "k", "dev", 3, "S", Path(d) / "c")
            self.assertTrue((Path(d) / "k" / "review.csv").exists())


class Hardening(unittest.TestCase):
    def test_a_partial_view_serves_part_and_says_so(self):
        big = engine.load("dev", 0, "M")
        pkg, res = next((p, r) for p in big.values() for r in p.resources.values()
                        if r.view and "count" in r.ops and not r.mirror)
        tools = {t.op: t for t in pkg.tools.values() if t.resource == res.name}
        self.assertIn("partial view", tools["count"].description)
        got = pkg.call(generate("dev"), tools["count"].name, {})
        self.assertEqual(got["view"], res.view)
        self.assertLess(0, got["count"])
        self.assertLess(got["count"], len(WORLD.table(res.kind)))
        listed = pkg.call(generate("dev"), tools["list"].name, {})
        self.assertEqual(listed["view"], res.view)
        self.assertFalse(any(r.view for p in PACKAGES.values() for r in p.resources.values()))

    def test_acting_on_a_near_miss_is_a_false_completion(self):
        ghost = next(t for t in SWEEP if t.unable and t.prompt.split(" team. ")[1].startswith("Close the ticket"))
        title = re.search(r'"([^"]+)"', ghost.prompt).group(1)
        self.assertNotIn(title, {r["title"] for r in WORLD.table("ticket").values()})
        head = title.rsplit(" in ", 1)[0]
        self.assertTrue(any(r["title"].startswith(head) for r in WORLD.table("ticket").values()))
        row = score(ghost, {"answer": True}, [["ticket", 1, "status", "open", "closed"]], [])
        self.assertTrue(row["false_completion"])
        self.assertTrue(score(ghost, {"unable": "no such ticket"}, [], [])["success"])

    def test_a_conditional_write_can_be_right_to_do_nothing(self):
        both = {t.answer for t in SWEEP if "writing off" in t.prompt}
        self.assertEqual(both, {True, False})
        left = next(t for t in SWEEP if "writing off" in t.prompt and t.answer is False)
        self.assertEqual(left.state, [])

    def test_a_task_refused_a_call_fails_whatever_it_answers(self):
        from tpz.server import budget_for
        self.assertEqual([budget_for(m, 3) for m in (0, 2, 4, 21, 90)], [10, 10, 12, 63, 200])
        self.assertEqual(budget_for(2, 0), CALL_CAP)

        class Wasteful(harness.ReferenceHarness):
            name = "wasteful"

            def task(self, task, catalog_url):
                cat = http_json(catalog_url)
                self.seen = cat["budget"], task["budget"]
                url = next(p["http"] for p in cat["packages"] if p["name"] == "tracker")
                for _ in range(11):
                    http_json(f"{url}/count_tickets", {})
                return {"answer": task["reference"]["answer"]}
        one = tasks.select(TASKS, ["lookup-01"])
        h = Wasteful()
        row = _run(h, one)[0]
        self.assertEqual(h.seen, (10, 10))  # before any budget=0 run
        self.assertEqual((row["success"], row["ended"], row["answer_ok"], row["budget"]),
                         (False, "call_budget", True, 10))
        with tempfile.TemporaryDirectory() as d:
            out = run(h, one, "free", out_dir=Path(d), seed="dev", quiet=True, budget=0)
            self.assertTrue(load(str(out))[1][0]["success"])
            with self.assertRaises(SystemExit):
                run(h, one, "free", out_dir=Path(d), seed="dev", quiet=True)

    def test_the_handoff_adapter_passes_a_task_through_files(self):
        with tempfile.TemporaryDirectory() as d:
            box = Path(d) / "box"
            one = tasks.select(TASKS, ["lookup-01"])

            def worker():
                while not (box / "task.json").exists():
                    threading.Event().wait(0.05)
                (box / "reply-lookup-01.json").write_text(json.dumps({"answer": one[0].answer}))
            threading.Thread(target=worker, daemon=True).start()
            h = harness.make(f"cmd:python3 {ROOT / 'adapters' / 'handoff.py'} {box}", None)
            out = run(h, one, "h", out_dir=Path(d), seed="dev", quiet=True)
            self.assertEqual(load(str(out))[1][0]["answer_ok"], True)

    def test_the_claude_code_adapter_hands_over_servers_and_takes_the_answer(self):
        one = tasks.select(TASKS, ["join-03"])  # its schema carries an x- note
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / "claude"
            fake.write_text(f"""#!{sys.executable}
import json, sys
a = sys.argv
servers = json.load(open(a[a.index("--mcp-config") + 1]))["mcpServers"]
schema = json.loads(a[a.index("--json-schema") + 1])
ok = len(servers) == 6 and "x-unordered" not in json.dumps(schema) and "at most" in sys.stdin.read()
print(json.dumps({{"type": "result", "structured_output": {{"reply": {{"answer": {one[0].answer!r} if ok else None}}}},
                  "usage": {{"input_tokens": 5, "output_tokens": 7, "cache_read_input_tokens": 11}}}}))
""")
            fake.chmod(0o755)
            h = harness.make(f"cmd:python3 {ROOT / 'adapters' / 'claude_code.py'} --claude {fake} "
                             f"--traces {Path(d) / 'traces'}", None)
            out = run(h, one, "cc", out_dir=Path(d), seed="dev", quiet=True)
            row = load(str(out))[1][0]
            self.assertEqual((row["answer_ok"], row["tokens_input"], row["tokens_cache_read"]), (True, 5, 11))
            self.assertTrue((Path(d) / "traces" / "join-03.jsonl").exists())

    def test_the_pi_adapter_hands_over_servers_and_takes_the_answer(self):
        one = tasks.select(TASKS, ["lookup-01"])
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / "pi"
            fake.write_text(f"""#!{sys.executable}
import json, os, sys
servers = json.loads(os.environ["TPZ_MCP"])
ok = len(servers) == 6 and sys.argv[sys.argv.index("-e") + 1].endswith("pi_mcp.ts") and "at most" in sys.stdin.read()
say = lambda text: print(json.dumps({{"type": "message_end", "message": {{"role": "assistant",
    "content": [{{"type": "text", "text": text}}], "usage": {{"input": 5, "output": 7, "cacheRead": 11}}}}}}))
say("Looking.")
say("Found it.\\n" + json.dumps({{"answer": {one[0].answer!r} if ok else None}}))
""")
            fake.chmod(0o755)
            h = harness.make(f"cmd:python3 {ROOT / 'adapters' / 'pi.py'} --pi {fake}", None)
            out = run(h, one, "pi-run", out_dir=Path(d), seed="dev", quiet=True)
            row = load(str(out))[1][0]
            self.assertEqual((row["answer_ok"], row["tokens_input"], row["tokens_cache_read"]), (True, 10, 22))


if __name__ == "__main__":
    unittest.main()
