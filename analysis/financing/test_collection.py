"""An in-memory HTTP transport without credentials. All positions are hand-written."""
from contextlib import contextmanager
from decimal import Decimal
import gzip
from hashlib import sha256
import json
import sqlite3
import unittest
from unittest.mock import patch
from zipfile import ZipFile
import zlib

import httpx
from monopoly_arena import financing

from analysis.financing.test_trial import fixture_folder
from analysis.financing.trial import collect, ledger, prepare, references, report, review, usage
from analysis.financing.trial.funding import check_endpoint, check_routes, interpret, price_limit, read_response
from analysis.financing.trial.statistics import aggregate, paired_score, randomization_tail, variation

SOL = json.loads((prepare.HERE / "routes.example.json").read_bytes())["routes"][0]
CONFIG = {"primary": SOL["name"], "routes": [SOL]}


def catalog():
    return {"data": {"id": SOL["model"], "endpoints": [{
        "context_length": 65536, "max_completion_tokens": 4096,
        "provider_name": SOL["provider"], "tag": SOL["endpoint"], "status": 0,
        "supported_parameters": ["max_tokens"], "pricing": {"prompt": ".000002", "completion": ".000010"},
    }]}}


def answer(number, action="declare"):
    return {"model": SOL["model"], "provider": SOL["provider"], "id": f"fake-{number}",
            "choices": [{"finish_reason": "stop", "message": {"content": action}}],
            "usage": {"is_byok": True, "cost": 0, "cost_details": {"upstream_inference_cost": ".01"},
                      "prompt_tokens": 20, "completion_tokens": 1, "total_tokens": 21}}


@contextmanager
def operator(reply, ceiling="20"):
    posts = []

    def handle(request):
        if request.method == "GET":
            if str(request.url) != f'{financing.API}/models/{SOL["model"]}/endpoints':
                raise AssertionError("Unexpected endpoint lookup")
            return httpx.Response(200, json=catalog())
        if str(request.url) != financing.API + "/chat/completions":
            raise AssertionError("Unexpected provider")
        posts.append(request.content)
        return httpx.Response(200, json=reply(len(posts), json.loads(request.content)))

    def fake():
        return httpx.Client(transport=httpx.MockTransport(handle), base_url=financing.API + "/")

    with fixture_folder() as (folder, _), patch.object(financing, "client", side_effect=fake):
        identity = collect.freeze(folder, CONFIG, ceiling, opening="8.37")

        def send(**kw):
            return collect.operate(folder, "send", approved=identity, ceiling=ceiling, **kw)

        yield folder, send, posts


@contextmanager
def scripted_fixture():
    # One excluded board, scripted actions. Replace every policy by a fixed
    # declaration. This exercises reporting without running the study.
    def reply(n, body):
        view = json.loads(body["messages"][1]["content"])
        choices = {
            "READING_RAILROAD": ["mortgage:VIRGINIA_AVENUE", "mortgage:PACIFIC_AVENUE",
                                 "mortgage:NORTH_CAROLINA_AVENUE"],
            "PACIFIC_AVENUE": ["mortgage:ILLINOIS_AVENUE", "declare"],
        }
        script = choices.get(view["keep_unmortgaged"], ["declare"])
        reply = answer(n, script[len(view["your_actions_since_prior_pledge"])])
        if view["keep_unmortgaged"] == "PACIFIC_AVENUE":
            del reply["usage"]["total_tokens"]
        return reply

    with (operator(reply) as (folder, send, posts),
          patch.dict(review.PORTFOLIOS, pilot=1),
          patch.object(report.sampling, "prior_holdings", return_value=set()),
          patch.object(review, "HISTORY_HASH", sha256(b"").hexdigest()),
          patch.object(review, "RULES", {"fixture"}),
          patch.object(references, "REFERENCES", ("fixture",)),
          patch.object(report, "REFERENCES", ("fixture",)),
          patch.object(references, "select", return_value="declare")):
        yield folder, send, posts


class Collection(unittest.TestCase):
    def test_identical_repeats_are_distinct_but_a_lost_receipt_is_never_resent(self):
        def reply(n, _):
            if n == 3:
                raise KeyboardInterrupt
            return answer(n)

        # Two frozen repetitions can send exactly the same prompt.
        cell = {"case": 0, "arm": "four", "repeat": 1, "order": "original"}
        cells = [cell, dict(cell, repeat=2), dict(cell, arm="alternate")]
        with patch.object(prepare, "schedule", return_value=cells), operator(reply) as (folder, send, posts):
            with self.assertRaisesRegex(ValueError, "Approval"):
                collect.operate(folder, "send", approved="stale", ceiling="20")
            self.assertEqual(posts, [])
            self.assertEqual(send(limit=1)["state"], "paused")
            with self.assertRaises(KeyboardInterrupt):
                send()
            self.assertEqual(posts[0], posts[1])
            self.assertEqual(sha256(posts[0]).hexdigest(),
                             "487b9650bd199b78d4f993222327d07d3815605830a25761c8a06766e03aa098")
            result = send()
            self.assertEqual(result["closure"], "missing_receipt")
            self.assertEqual(result["verified_usd"], "0.02")
            self.assertEqual(result["held_usd"], "7.20")
            self.assertEqual(result["charges_plus_holds_usd"], "15.59")
            self.assertIsNone(result["remaining_usd"])
            self.assertEqual(send(), result)
            self.assertEqual(len(posts), 3)
            path = folder / "collection/ledger.sqlite"
            with ledger.locked(path, result["plan_sha256"]) as db:
                self.assertEqual(usage.storage(db)["unique_requests"], 2)
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    with ledger.locked(path, result["plan_sha256"], writer=True):
                        self.fail("Second writer allowed during verification")
            # Both prompts are real and referenced. Swapping a valid pointer
            # must fail even if the bytes themselves still match their hashes.
            with ledger.locked(path, result["plan_sha256"], writer=True) as db, db:
                db.execute("UPDATE attempts SET prompt=(SELECT prompt FROM attempts WHERE seq=2) WHERE seq=1")
            with self.assertRaisesRegex(ValueError, "out of order"):
                collect.operate(folder, "status")
            with ledger.locked(path, result["plan_sha256"], writer=True) as db, db:
                db.execute("UPDATE prompts SET body=?", (zlib.compress(b"changed"),))
            with self.assertRaisesRegex(ValueError, "Corrupt request"):
                collect.operate(folder, "status")

    def test_budget_uses_the_payer_and_does_not_forgive_invalid_answers(self):
        def parse(payload):
            return read_response(SOL, ["declare"], 200, prepare.encode(payload), None, set())[0]

        self.assertEqual(parse(answer(1, "illegal")).charge, Decimal(".01"))
        self.assertEqual(parse(dict(answer(2), choices=[])).status, "invalid_response")
        # A provider error can accompany a legal-looking partial answer on HTTP 200.
        failed = answer(3)
        failed["choices"][0]["error"] = {"code": 503}
        with operator(lambda n, _: failed) as (_, send, posts):
            stopped = send()
            self.assertEqual((stopped["closure"], stopped["held_usd"]), ("transport", "7.20"))
            self.assertEqual(send(), stopped)
            self.assertEqual(len(posts), 1)
        failed["choices"][0] = {"finish_reason": "error"}
        self.assertEqual(parse(failed).status, "transport")
        failed["choices"][0] = {"finish_reason": "length"}
        self.assertEqual(parse(failed).status, "incomplete_response")
        self.assertEqual(parse(dict(answer(3), usage={"is_byok": False, "cost": 0})).status, "route_mismatch")
        self.assertEqual(parse(dict(answer(3), provider="Other")).held, Decimal("7.20"))
        self.assertEqual(parse(dict(answer(3), usage={"is_byok": True, "cost": 0})).status, "unverified")
        for amount in ("7.21", "7.2100000000000000000"):
            receipt = answer(3)
            receipt["usage"]["cost_details"]["upstream_inference_cost"] = amount
            self.assertEqual(parse(receipt).status, "over_reserve")
        receipt["usage"]["cost_details"]["upstream_inference_cost"] = "7.2100000000000000001"
        self.assertEqual(parse(receipt).held, Decimal("7.210000000000000001"))
        self.assertEqual(read_response(SOL, [], 200, b'{"bad":1e999999999999999999999}', None, set())[0].status,
                         "unverified")
        with self.assertRaisesRegex(ValueError, "rounded"):
            price_limit("0.10000000000000001")
        with self.assertRaisesRegex(ValueError, "reserve"):
            check_routes(dict(CONFIG, routes=[dict(SOL, reserve_usd=7.20)]))
        with fixture_folder() as (folder, _), self.assertRaisesRegex(ValueError, "Reconcile"):
            collect.freeze(folder, CONFIG, "100")
        # No approved location can contain half a plan after an interrupted freeze.
        with fixture_folder() as (folder, design_id):
            with patch.object(ledger, "initialize", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                collect.freeze(folder, CONFIG, "100", opening="8.37")
            self.assertFalse((folder / "collection").exists())
            plan = collect.freeze(folder, CONFIG, "100", opening="8.37")
            self.assertEqual(collect.operate(folder, "status")["plan_sha256"], plan)
            self.assertEqual(prepare.verify(folder)[1], design_id)
            with self.assertRaises(FileExistsError):
                collect.freeze(folder, CONFIG, "100", opening="8.37")
        self.assertEqual(interpret(dict(SOL, byok=False), [], 200, dict(
            answer(4), usage={"is_byok": False, "cost": 0, "cost_details": {"upstream_inference_cost": 2}}),
            None, set()).charge, 0)
        for value in (True, -1, "NaN", "Infinity", "1_0.00", "", None):
            data = answer(4)
            data["usage"]["cost_details"]["upstream_inference_cost"] = value
            self.assertEqual(parse(data).held, Decimal("7.20"))
        info = catalog()
        # Published exposure is $0.172032 before a possible BYOK fee.
        with self.assertRaisesRegex(ValueError, "Reserve"):
            check_endpoint(dict(SOL, reserve_usd="0.18"), prepare.encode(info))
        check_endpoint(dict(SOL, byok=False, reserve_usd="0.18"), prepare.encode(info))
        with self.assertRaisesRegex(ValueError, "Price lookup"):
            check_endpoint(SOL, prepare.encode(dict(info, error={"code": 503})))
        extra = answer(1)
        extra["usage"]["cost"] = "0.0005"
        result = parse(extra)
        self.assertEqual((result.status, result.held, result.action),
                         ("byok_credit_charge", Decimal("7.20"), None))
        base = info["data"]["endpoints"][0]
        info["data"]["endpoints"].append(dict(base, tag=base["tag"] + "/variant", max_completion_tokens=1_000_000))
        with self.assertRaisesRegex(ValueError, "Reserve"):
            check_endpoint(SOL, prepare.encode(info))
        with operator(lambda n, _: answer(n, "illegal"), ceiling="15.58") as (folder, send, posts):
            with patch.object(financing, "endpoints", return_value=(503, b"retry later", None)):
                with self.assertRaisesRegex(ValueError, "503"):
                    send()
            self.assertEqual(posts, [])
            result = send()
            self.assertEqual(result["closure"], "budget")
            self.assertEqual(len(posts), 2)
            with ledger.locked(folder / "collection/ledger.sqlite", result["plan_sha256"]) as db:
                data = usage.storage(db)
                self.assertEqual(data["price_statuses"], {"503": 1, "200": 1})
                self.assertEqual(data["eligible_price_checks"], 1)
                self.assertEqual(data["price_response_body_bytes"], len(b"retry later") + len(prepare.encode(catalog())))
        with operator(lambda n, _: answer(1)) as (_, send, posts):
            self.assertEqual(send()["closure"], "duplicate_generation")
            self.assertEqual(len(posts), 2)

    def test_sealed_example_regrades_to_the_known_contrast_and_expands_a_loss(self):
        with scripted_fixture() as (folder, send, posts):
            with self.assertRaisesRegex(ValueError, "closed"):
                report.report(folder, "000")
            identity = send()["ledger_sha256"]
            result = report.report(folder, identity)
            self.assertEqual(result, report.report(folder, identity, check=True))
            design, digest = prepare.verify(folder)
            self.assertEqual(prepare.reviewed_pilot(folder, result, digest), identity)
            with self.assertRaisesRegex(ValueError, "reviewed manifest"):
                prepare.reviewed_pilot(folder, identity, digest)
            confirmation = folder.parent / "confirm"
            prior, generations = collect.starting_cost(confirmation, CONFIG, result)
            self.assertEqual(prior, Decimal("8.37") + Decimal(".01") * len(posts))
            self.assertEqual(len(generations), len(posts))
            # This fixture always proposes the exact same board on both phases.
            with patch.dict(prepare.PHASES, confirm=1), self.assertRaisesRegex(ValueError, "Contaminated"):
                prepare.prepare(folder.parent, "confirm", accepted=result)
            summary = json.loads((folder / "analysis/summary.json").read_bytes())
            with ZipFile(folder / "analysis/review.zip") as archive:
                meta = json.loads(archive.read("trial.json"))
                meta["allocation"] = "01"  # Changes just the first pair.
                altered_zip = folder / "wrong-allocation.zip"
                with ZipFile(altered_zip, "x") as out:
                    for name in archive.namelist():
                        out.writestr(name, prepare.encode(meta) if name == "trial.json" else archive.read(name))
            with self.assertRaisesRegex(ValueError, "allocation"):
                review.verify(altered_zip)
            r = summary["routes"]["sol"]
            self.assertEqual(r["usage"]["attempts"], len(posts))
            self.assertEqual(r["alternate_minus_four"]["difference_pp"], 100)
            alignment = r["assigned_minus_swapped"]
            self.assertEqual((alignment["assigned"], alignment["swapped"], alignment["scheduled"]), (4, 0, 8))
            self.assertEqual(alignment["difference_pp"], 50)
            self.assertEqual(alignment["four_by_alternate"]["counts"], [[0, 0, 0], [0, 0, 4], [0, 0, 0]])
            self.assertEqual(alignment["missing_bounds_pp"], [50, 50])
            self.assertEqual(r["arms"]["blocked"]["lost_by_step"], {})
            self.assertEqual(r["arms"]["four"]["lost_by_reason"], {"no_remaining_bundle": 4})
            with gzip.open(folder / "analysis/episodes.jsonl.gz") as f:
                rows = [json.loads(line) for line in f]
            failed = next(r for r in rows if r["arm"] == "four")
            trace = folder / "trace"
            report.extract(folder, identity, "sol", failed["slot"], trace)
            self.assertEqual(json.loads((trace / "manifest.json").read_bytes())["replay_sha256"],
                             failed["replay_sha256"])
            self.assertEqual(len((trace / "actions.jsonl").read_bytes().splitlines()), 3)
            # These four lost episodes also have missing token counts. Preserve
            # both reasons while writing each set of raw bytes exactly once.
            group = folder / "traces"
            packed = report.export(folder, identity, group, report_sha=result,
                                   groups=["failure_or_missing", "missing_token_counts"])
            with ZipFile(group / "traces.zip") as z:
                index = json.loads(z.read("index.json"))["traces"]
                self.assertEqual(len(index), packed["traces"])
                self.assertEqual({r["slot"] for r in index}, {r["slot"] for r in rows if r["arm"] in ("four", "either")})
                selected, = [r for r in index if r["slot"] == failed["slot"]]
                self.assertEqual(selected["groups"], ["failure_or_missing", "missing_token_counts"])
                prefix = selected["directory"]
                self.assertEqual({p.relative_to(trace).as_posix(): p.read_bytes()
                                  for p in trace.rglob("*") if p.is_file()},
                                 {k.removeprefix(prefix): z.read(k) for k in z.namelist() if k.startswith(prefix)})
            queue = folder / "analysis/review_queue.json"
            saved = queue.read_bytes()
            queue.write_bytes(saved.replace(b'"ordinary"', b'"unexpected"'))
            with self.assertRaisesRegex(ValueError, "changed review queue"):
                report.export(folder, identity, folder / "wrong", report_sha=result)
            self.assertFalse((folder / "wrong").exists())
            queue.write_bytes(saved)
            success = next(r for r in rows if r["arm"] == "alternate")
            # Changing only execution order preserves both the chosen set and payment.
            other_order = dict(success, actions=success["actions"][::-1])
            changes = variation([[success, success, other_order, other_order]])
            self.assertEqual(changes["sequence_disagreement"]["within"], 0)
            self.assertEqual(changes["sequence_disagreement"]["matched_between"], 1)
            self.assertEqual(changes["action_set_disagreement"]["between"], 0)
            self.assertEqual(changes["terminal_grade_disagreement"]["between"], 0)
            # A fixed legal odd bundle passes every alternate, fails every four,
            # and tracks neither assignment. Check this without running a policy.
            blind = [dict(r, actions=success["actions"], status="paid", paid=True, declared=False,
                          target_mortgaged=True, protected=False, swapped_success=True, possible_swapped_success=True,
                          first_lost={"step": 2, "action": "mortgage:PACIFIC_AVENUE", "reason": "target"})
                     if r["arm"] == "four" else r for r in rows]
            counterexample = aggregate(blind, design["cases"])
            self.assertEqual(counterexample["alternate_minus_four"]["difference_pp"], 100)
            self.assertEqual(counterexample["assigned_minus_swapped"]["difference_pp"], 0)
            self.assertEqual(counterexample["assigned_minus_swapped"]["four_by_alternate"]["counts"][0][2], 4)
            self.assertEqual(counterexample["alternate_minus_four"]["both"], 0)
            blind[rows.index(failed)]["swapped_success"] = False
            with self.assertRaisesRegex(ValueError, "sibling"):
                aggregate(blind, design["cases"])
            report.extract(folder, identity, "sol", success["slot"], folder / "paid")
            decisions = (folder / "paid/decisions.jsonl").read_bytes().splitlines()
            self.assertEqual(json.loads(decisions[-1])["decision_type"], "POST_TURN_ACTION_DECISION")
            # An interruption before payment can still become a pass. One after a
            # wrong pledge in every repetition cannot resurrect a failed portfolio.
            for row in [success] + [x for x in rows if x["arm"] == "four"]:
                row.update(status="paused", actions=row["actions"][:-1], observed=False,
                           success=False, paid_protected=False, paid=False, declared=False, protected=True,
                           possible_success=row["first_lost"] is None)
            pair = aggregate(rows, design["cases"])["alternate_minus_four"]
            self.assertEqual((pair["missing_bounds_pp"], pair["observed_pairs"]["n"]), ([0, 100], 0))
            self.assertEqual(aggregate(rows, design["cases"])["assigned_minus_swapped"]["missing_bounds_pp"],
                             [37.5, 50])
            missing = [dict(r, attempts=0, actions=[], status="unstarted", paid=False, paid_protected=False,
                            observed=False, declared=False, success=False, first_lost=None,
                            possible_success=r["arm"] != "blocked", possible_swapped_success=True)
                       for r in rows]
            empty = aggregate(missing, design["cases"], intervals=True)["assigned_minus_swapped"]
            self.assertEqual((empty["missing"], empty["missing_bounds_pp"]), (8, [-100, 100]))
            self.assertNotIn("sharp_null_greater_p", empty)
            self.assertNotIn("stratified_resampling_95_pp", empty)
            self.assertIsNone(empty["assigned_share_of_capped_payments"])
            failed["possible_success"] = True
            with self.assertRaisesRegex(ValueError, "missing grade"):
                aggregate(rows, design["cases"])
            with self.assertRaisesRegex(ValueError, "grid"):
                aggregate(rows[1:], design["cases"])
            altered = dict(summary, portfolios=999)
            (folder / "analysis/summary.json").write_bytes(prepare.encode(altered) + b"\n")
            with self.assertRaisesRegex(ValueError, "differs"):
                report.report(folder, identity, check=True)
            with self.assertRaisesRegex(ValueError, "Changed pilot evidence"):
                prepare.reviewed_pilot(folder, result, digest)

        # Newcombe, Table III (method 10) supplies a numerical check independent of our code.
        self.assertEqual([round(v, 2) for v in paired_score(20, 12, 2, 16)], [5.62, 32.92])
        self.assertEqual([round(v, 2) for v in paired_score(27, 0, 0, 27)], [-3.51, 3.51])
        # Signs of the two nonzero pair sums give -3, -1, 1 and 3.
        self.assertEqual(randomization_tail([1, 0, 2]), review.tail([1, 0, 2]))
        self.assertEqual(randomization_tail([1, 0, 2]), .25)
        with self.assertRaisesRegex(ValueError, "after collection"):
            review.check_stopping([(1, 0, "transport"), (1, 1, "paid")], "transport")
