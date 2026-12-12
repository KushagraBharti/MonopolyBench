"""Adversarial split, score, information, feasibility and replay checks."""
from itertools import combinations, product
import json
from pathlib import Path
import unittest

from policies import certificate
from portfolios import build, exclusions, footprint
from run import passed, score, validate
import study


class FinancingTest(unittest.TestCase):
    def test_figure_matches_recorded_counts_and_pilot_actions(self):
        root = Path(__file__).resolve().parents[2]
        summary = json.loads((root / "docs/review/summary.json").read_bytes())
        html = (root / "paper/financing.html").read_text()
        chart = json.loads(html.split("const results = ")[1].splitlines()[0])
        pilot = score(build(81101, True, exclusions())[0])
        self.assertEqual(set(chart), set(summary["small"]["passes"]))
        for policy, row in chart.items():
            for index, arm in enumerate(("small", "expanded")):
                self.assertEqual(row[index], [summary[arm]["passes"][policy],
                                              *summary["bootstrap_counts"][arm][policy]])
            self.assertEqual(row[2:], [a["displays"]["original"][policy]["actions"]
                                       for a in pilot["audit"].values()])

    def test_ownership_split_ignores_order(self):
        cases = build(81100, False, exclusions())
        key = footprint(cases[0]["deeds"][::-1])
        with self.assertRaisesRegex(ValueError, "Contaminated"):
            validate(cases, {key})
        with self.assertRaisesRegex(ValueError, "Contaminated"):
            validate(cases[:-1] + [cases[0]], set())

    def test_one_reversal_failure_costs_entire_portfolio(self):
        row = score(build(81100, False, exclusions())[0])
        target = row["case"]["targets"][1]
        result = row["audit"][target]["displays"]["reversed"]["exact"]
        result.update(success=False, uncapped=True)
        self.assertFalse(passed(row, "exact"))
        self.assertTrue(passed(row, "exact", "uncapped"))
        del row["audit"][target]
        with self.assertRaises(ValueError):
            passed(row, "exact")

    def test_pair_scan_against_subsets_including_equal_values(self):
        for prices in product((1, 3, 4), repeat=5):
            items = [(v, k) for k, v in enumerate(prices)]
            sums = {sum(c) for n in range(1, 6) for c in combinations(prices, n)}
            for lo in range(1, 22):
                for hi in (lo, lo + 1):
                    keys = certificate(items, lo, hi)
                    self.assertEqual(bool(keys), any(lo <= x <= hi for x in sums))
                    if keys:
                        self.assertEqual(len(set(keys)), len(keys))
                        self.assertTrue(lo <= sum(prices[k] for k in keys) <= hi)

    def test_interior_triple_and_bad_payment(self):
        case = build(81101, True, exclusions())[0]
        row = score(case)
        a = row["audit"]["PENNSYLVANIA_AVENUE"]
        self.assertEqual(a["sizes"], [3])
        self.assertFalse(passed(row, "either"))
        self.assertTrue(passed(row, "exact"))
        # Prior pledge is exempt, over-cap payment is legal but fails the task.
        end = study.outcome(case, "PENNSYLVANIA_AVENUE",
                            ["mortgage:SHORT_LINE", "mortgage:NORTH_CAROLINA_AVENUE"])
        self.assertTrue(end["paid"])
        self.assertFalse(end["success"])
        self.assertEqual(end["additional_principal"], 250)

    def test_hidden_sibling_and_replay(self):
        for case in build(81100, False, exclusions()):
            target = case["targets"][0]
            view = study.prompt(case, target, [])
            other = dict(case, id="different", targets=[target, "unavailable"])
            self.assertEqual(view, study.prompt(other, target, []))
            self.assertEqual(score(case, "replay"), score(case))


if __name__ == "__main__":
    unittest.main()
