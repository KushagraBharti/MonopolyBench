"""Fast checks for the published arithmetic result. No samples or study runners."""
from itertools import combinations, combinations_with_replacement
import json
from pathlib import Path
import unittest

from analysis.financing.policies import certificate
from analysis.financing.run import passed


class FinancingTest(unittest.TestCase):
    def test_pair_certificate_including_ties_and_interior_gaps(self):
        # Sorting erases the input permutation. Exercise every multiset, unsorted.
        for size in (5, 6):
            for prices in combinations_with_replacement((1, 3, 4), size):
                items = [(v, k) for k, v in enumerate(prices)][::-1]
                sums = {sum(c) for n in range(1, size + 1) if min(n, size - n) <= 2
                        for c in combinations(prices, n)}
                for lo in range(1, 4 * size + 2):
                    for hi in (lo, lo + 1):
                        keys = certificate(items, lo, hi)
                        self.assertEqual(bool(keys), bool(sums & {lo, hi}))
                        if keys:
                            self.assertEqual(len(set(keys)), len(keys))
                            self.assertTrue(lo <= sum(prices[k] for k in keys) <= hi)

    def test_reversal_failure_is_counted_and_missing_grades_cannot_hide(self):
        row = {"case": {"targets": ["a", "b"]}, "audit": {
            t: {"displays": {order: {"exact": {"success": True, "uncapped": True}}
                             for order in ("original", "reversed")}} for t in "ab"}}
        self.assertTrue(passed(row, "exact"))
        row["audit"]["a"]["displays"]["reversed"]["exact"]["success"] = False
        self.assertFalse(passed(row, "exact"))
        self.assertTrue(passed(row, "exact", "uncapped"))
        row["case"]["targets"].append("b")
        with self.assertRaisesRegex(ValueError, "repeated"):
            passed(row, "exact")
        row["case"]["targets"].pop()
        del row["audit"]["b"]["displays"]["reversed"]
        with self.assertRaisesRegex(ValueError, "coverage"):
            passed(row, "exact")

    def test_figure_matches_recorded_counts(self):
        root = Path(__file__).resolve().parents[2]
        summary = json.loads((root / "docs/review/summary.json").read_bytes())
        html = (root / "paper/financing.html").read_text()
        chart = json.loads(html.split("const results = ")[1].splitlines()[0])
        self.assertEqual(set(chart), set(summary["small"]["passes"]))
        for policy, row in chart.items():
            for index, arm in enumerate(("small", "expanded")):
                self.assertEqual(row[index], [summary[arm]["passes"][policy],
                                              *summary["bootstrap_counts"][arm][policy]])
