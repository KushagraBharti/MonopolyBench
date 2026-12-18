"""Fast checks for the published arithmetic result. No samples or study runners."""
from itertools import combinations, combinations_with_replacement
import json
from pathlib import Path
import re
import unittest

from analysis.financing.policies import POLICIES, certificate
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

    def test_published_rates_and_intervals_match_the_frozen_counts(self):
        root = Path(__file__).resolve().parents[2]
        summary = json.loads((root / "docs/review/summary.json").read_bytes())
        html = (root / "paper/financing.html").read_text(encoding="utf-8")
        tex = (root / "paper/financing.tex").read_text(encoding="utf-8")
        tex = re.sub(r"\\textbf\{([^{}]+)\}", r"\1", tex)
        labels = dict(re.findall(r'<option value="(\w+)">([^<]+)</option>', html))
        chart = json.loads(html.split("const results = ")[1].splitlines()[0])
        self.assertEqual(set(chart), set(POLICIES))
        self.assertEqual(set(labels), set(POLICIES))
        intervals = summary["bootstrap_counts"]
        for policy in POLICIES:
            cells = [labels[policy]]
            for i, arm in enumerate(("small", "expanded")):
                n = summary[arm]["passes"][policy]
                lo, hi = intervals[arm][policy]
                self.assertEqual(chart[policy][i], [n, lo, hi])
                cells.append(f"{n:,} [{lo:,}, {hi:,}]")
            self.assertIn(" & ".join(cells) + r"\\", tex)
        self.assertEqual(summary["small"]["n"], summary["expanded"]["n"])
        difference = summary["small"]["passes"]["either"] - summary["expanded"]["passes"]["either"]
        gap, lo, hi = [100 * v / summary["small"]["n"]
                       for v in (difference, *intervals["contrast"]["small_minus_expanded"])]
        self.assertIn(f"{gap:.1f} percentage points [{lo:.1f}, {hi:.1f}]", tex)
