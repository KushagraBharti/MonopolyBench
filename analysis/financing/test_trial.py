"""Offline contract checks on hand-worked examples excluded from future draws."""
from contextlib import contextmanager
from copy import deepcopy
from itertools import product
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from analysis.financing import study
from analysis.financing.portfolios import BOARD, make_deeds
from analysis.financing.trial import design, prepare, review
from analysis.financing.trial.exclusions import EXAMPLES
from analysis.financing.trial.game import Position
from analysis.financing.trial.oracle import certify


def example(alt=3, house=False):
    # 150 + 150 equals 100 + 100 + 100. Both routes need 80 (and, for 5, 130).
    keys = EXAMPLES[int(alt == 5)].split()
    board = {d["key"]: d for d in make_deeds(json.loads(BOARD.read_bytes()))}
    a, b = ("PACIFIC_AVENUE", "READING_RAILROAD")
    targets = {"four": a if alt == 3 else b, "alternate": b if alt == 3 else a,
               "either": "STATES_AVENUE", "blocked": "VIRGINIA_AVENUE"}
    return {"entry_cash": (122 if alt == 3 else 92) - 50 * house,
            "bill": 700 if alt == 3 else 800, "cap": 383 if alt == 3 else 513,
            "common_pledge": "BOARDWALK", "targets": targets,
            "proposals": 1,
            "deeds": [dict(board[k], houses=int(house and k == "ST_CHARLES_PLACE")) for k in keys]}


@contextmanager
def fixture_folder():
    """Only this fixture may bypass the holdout list. No seed or portfolio draw."""
    Path("output").mkdir(exist_ok=True)
    with (tempfile.TemporaryDirectory(dir=Path("output")) as tmp,
          patch.dict(design.PHASES, pilot=1),
          patch.object(prepare.secrets, "token_hex", side_effect=lambda n: "0" * (2 * n)),
          patch.object(prepare, "draw", return_value=[example()]),
          patch.object(prepare, "prior_holdings", return_value=set())):
        root = Path(tmp)
        yield root / "pilot", prepare.prepare(root, "pilot")


def fixture_position(case, arm, order="original"):
    item = design.display(case, {"arm": arm, "order": order})
    return Position(item, "unit")


class Trial(unittest.TestCase):
    def test_protection_changes_only_one_field_and_forces_the_intended_payment(self):
        for alt, house in design.STRATA:
            with self.subTest(alternate=alt, house=house):
                case = example(alt, house)
                bundles = certify(case, (alt, house))
                self.assertEqual(sorted(map(len, bundles)), sorted([alt, 4]))
                original = fixture_position(case, "four").view()
                for arm in design.ARMS:
                    view = fixture_position(case, arm).view()
                    self.assertEqual(view, dict(original, keep_unmortgaged=case["targets"][arm]))
                with self.assertRaisesRegex(ValueError, "Incorrect contrast"):
                    bad = deepcopy(case)
                    bad["targets"]["four"], bad["targets"]["alternate"] = (
                        bad["targets"]["alternate"], bad["targets"]["four"])
                    certify(bad, (alt, house))

        case = example(3, True)
        prices = {d["key"]: (d["group"], d["principal"], d["house_sale_value"])
                  for d in make_deeds(json.loads(BOARD.read_bytes()))}
        wins = review.check_case(case, prices, 1)
        # Moving the bill and cash together preserves every attainable payment
        # but produces an obligation outside the declared historical grid.
        with self.assertRaisesRegex(ValueError, "historical bill"):
            review.check_case(dict(case, entry_cash=case["entry_cash"] + 1, bill=701), prices, 1)
        # This prefix already pledged the protected deed. A sibling win is
        # still possible, even though the assigned instruction is lost.
        self.assertEqual(review.signed({"status": "paused", "arm": "four"}, case, wins,
                                       False, {"PACIFIC_AVENUE"}, False), (0, -1, 0, 1))
        game = fixture_position(case, "four", "reversed")
        with self.assertRaisesRegex(ValueError, "absent"):
            game.apply("mortgage:VIRGINIA_AVENUE")
        for action in ("mortgage:SHORT_LINE", "sell_house:ST_CHARLES_PLACE", "mortgage:VIRGINIA_AVENUE",
                       "mortgage:READING_RAILROAD", "mortgage:PENNSYLVANIA_RAILROAD"):
            game.apply(action)
        self.assertEqual((game.state["cash"], game.state["additional_principal"]), (2, 380))
        self.assertTrue(study.grade(game.case, game.target, game.state)["success"])
        # Engine-legal and paid, with the right protected deed, but $37 over cap.
        other = fixture_position(example(), "four")
        for deed in ("ILLINOIS_AVENUE", "SHORT_LINE", "READING_RAILROAD", "PENNSYLVANIA_RAILROAD"):
            other.apply("mortgage:" + deed)
        grade = study.grade(other.case, other.target, other.state)
        self.assertTrue(grade["paid"] and grade["protected"])
        self.assertFalse(grade["within_cap"] or grade["success"])

    def test_frozen_split_rejects_seen_amounts_and_altered_repeats(self):
        case = example()
        with self.assertRaisesRegex(ValueError, "Contaminated"):
            prepare.checked_keys([dict(case, deeds=case["deeds"][::-1])], [])
        # Both hand examples are reserved. An identity change cannot evade a pool exclusion.
        renamed = deepcopy(case)
        renamed["deeds"][2]["key"] = "B_O_RAILROAD"
        with self.assertRaisesRegex(ValueError, "Contaminated"):
            prepare.checked_keys([renamed], [])
        with fixture_folder() as (folder, digest):
            data, verified = prepare.verify(folder)
            self.assertEqual(digest, verified)
            rows = data["schedule"]
            self.assertCountEqual([(r["arm"], r["order"], r["repeat"]) for r in rows],
                                  product(design.ARMS, design.ORDERS, design.REPEATS))
            flipped = design.schedule([case], data["record"]["seed"], "0f")
            for a, b in zip(rows, flipped, strict=True):
                other = {"four": "alternate", "alternate": "four"}.get(a["arm"], a["arm"])
                self.assertEqual(b, dict(a, arm=other))
            with self.assertRaises(FileExistsError):
                prepare.publish(folder / "design.json", {})
            # A power loss before publication can resume only the same commitment.
            interrupted = folder.parent / "interrupted"
            saved = []
            with patch.object(prepare, "draw", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                prepare.prepare(interrupted, "pilot", on_commit=saved.append)
            phase = interrupted / "pilot"
            with self.assertRaisesRegex(ValueError, "commitment"):
                prepare.recover(phase, "a" * 64)
            with patch.object(prepare.secrets, "token_hex", side_effect=AssertionError):
                self.assertEqual(prepare.recover(phase, saved[0]), digest)
            # A rejected slot retains the accepted prefix, even across source changes.
            def exhausted(*_):
                yield case
                raise ValueError("fixture proposal ceiling")

            aborted = folder.parent / "aborted"
            with patch.object(prepare, "draw", exhausted), self.assertRaisesRegex(ValueError, "proposal ceiling"):
                prepare.prepare(aborted, "pilot")
            failure = aborted / "pilot/failed.json"
            with self.assertRaisesRegex(ValueError, "Refusing"):
                prepare.recover(failure.parent, saved[0])
            # The fixture sampler always returns the same board. Importing the
            # earlier attempt must therefore make this later one inadmissible.
            later = folder.parent / "later"
            prior = prepare.checksum(failure)
            with self.assertRaisesRegex(ValueError, "Contaminated"):
                prepare.prepare(later, "pilot", carry=[(failure, prior)])
            copy = later / "pilot/parents" / f"{prior}.json"
            self.assertEqual(prepare.checksum(copy), prior)
            copy.write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "Prior design"):
                prepare.frozen_record(later / "pilot")
            rows.pop()
            (folder / "design.json").write_bytes(prepare.encode(data) + b"\n")
            with self.assertRaisesRegex(ValueError, "schedule"):
                prepare.verify(folder)
