import json
import re
import tempfile
import unittest
from collections import Counter
from itertools import permutations
from pathlib import Path

from tpz import analysis, engine, harness, reasoning, tasks
from tpz.run import run
from tpz.score import matches
from tpz.server import CALL_CAP
from tpz.world import DAY


class Reasoning(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.packages = engine.load("dev", 3)
        cls.cases = tasks.build("dev", cls.packages, "reasoning")

    def test_distribution_and_novelty(self):
        families = {"propagation", "scheduling", "packing", "reconciliation", "matching", "dispatch"}
        bands = {"basic", "intermediate", "advanced", "hard", "extreme"}
        self.assertEqual(Counter((t.family, t.difficulty) for t in self.cases),
                         {(f, b): 43 for f in families for b in bands})
        self.assertEqual(len({t.id for t in self.cases}), 1290)
        self.assertEqual(len({t.prompt.split(" team. ", 1)[1] for t in self.cases}), 1290)
        self.assertEqual(len({json.dumps(t.answer, sort_keys=True) for t in self.cases}), 1290)
        names = {n for p in self.packages.values() for n in p.tools} | set(self.packages)
        for t in self.cases:
            words = set(re.findall(r"[\w-]+", re.sub(r'"[^"]*"', "", t.prompt)))
            self.assertFalse(words & names, t.id)
            self.assertTrue(0 < t.min_calls == len(t.reference) <= CALL_CAP, t.id)
            self.assertTrue(matches(t.schema, t.answer, t.answer), t.id)
            if "blockers" in t.answer:
                source = t.prompt.split("suppose ")[1].split(" alone")[0]
                self.assertNotIn(source, t.answer["blockers"], t.id)

    def test_extreme_work_and_replay(self):
        hardest = tasks.select(self.cases, ["extreme-"])
        self.assertEqual(len(hardest), 258)
        for t in hardest:
            if t.family == "dispatch":
                self.assertGreaterEqual(len(t.state), 60)
            elif t.family == "matching":
                self.assertEqual(len(t.state), 12)
                self.assertNotEqual(t.answer["reviewers"], t.answer["second"])
                self.assertLessEqual(t.answer["cost"], t.answer["second_cost"])
            elif t.family == "scheduling":
                self.assertEqual(len(t.answer), 14)
                self.assertTrue(t.state)
            elif t.family == "propagation":
                self.assertEqual(len(t.answer["blockers"]), 2)
            elif t.family == "packing":
                self.assertEqual(len(t.answer["titles"]), 10)
                self.assertGreater(t.answer["optimal_count"], 1)
            elif t.family == "reconciliation":
                self.assertGreater(t.answer["deposit"], 0)
                self.assertLessEqual(t.answer["reduced_fees"] * 2, t.answer["fees"])
        with tempfile.TemporaryDirectory() as d:
            out = run(harness.ReferenceHarness(), hardest[::43], "extreme", out_dir=Path(d),
                      seed="dev", mess=3, task_set="reasoning", quiet=True)
            meta, rows = analysis.load(str(out))
        summary = analysis.summary(rows)
        self.assertEqual(summary["success"], 1)
        self.assertEqual(len(summary["families"]), 6)
        self.assertIn("| extreme | 6 | 100% |", analysis.report(meta, rows))

    def test_packing_counts_ties_across_both_halves(self):
        groups = [[("A", 1), ("B", 2)], [("C", 3), ("D", 3)], [("E", 1), ("F", 2)]]
        self.assertEqual(reasoning._pack(groups, 6), {"words": 6, "titles": ["A", "C", "F"], "optimal_count": 4})

    def test_matching_ranks_distinct_tied_plans(self):
        costs = [{"A": 2, "B": 1}, {"B": 2, "C": 2}, {"A": 3, "C": 2}]
        ranked = sorted((sum(row[name] for row, name in zip(costs, order)), order)
                        for order in permutations("ABC") if all(name in row for row, name in zip(costs, order)))
        self.assertEqual(reasoning._matching(costs, "ABC"), ranked[:2])

    def test_fees_compound_on_idle_days_and_round_up(self):
        self.assertEqual(reasoning._ledger({0: -100, 2 * DAY: 150}, 0, 100),
                         {"closing": 47, "minimum": -103, "first_low": "1970-01-02", "fees": 3})
