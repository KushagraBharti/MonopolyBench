"""An in-memory HTTP transport without credentials. All positions are hand-written."""
from contextlib import contextmanager
from decimal import Decimal
from hashlib import sha256
import json
import unittest
from unittest.mock import patch

import httpx
from monopoly_arena import financing

from analysis.financing.test_trial import fixture_folder
from analysis.financing.trial import collect, ledger, prepare
from analysis.financing.trial.funding import check_endpoint, interpret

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
        identity = collect.freeze(folder, CONFIG, ceiling)

        def send(**kw):
            return collect.operate(folder, "send", approved=identity, ceiling=ceiling, **kw)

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
            self.assertEqual(send(), result)
            self.assertEqual(len(posts), 3)
            with ledger.locked(folder / "collection/ledger.sqlite", result["plan_sha256"]) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM prompts").fetchone()[0], 2)

    def test_budget_uses_the_payer_and_does_not_forgive_invalid_answers(self):
        def parse(payload):
            return interpret(SOL, ["declare"], 200, prepare.encode(payload), None, set())

        self.assertEqual(parse(answer(1, "illegal")).charge, Decimal(".01"))
        self.assertEqual(parse(dict(answer(2), choices=[])).status, "invalid_response")
        self.assertEqual(parse(dict(answer(3), usage={"is_byok": False, "cost": 0})).status, "route_mismatch")
        for value in (True, -1, "NaN", "Infinity", None):
            data = answer(4)
            data["usage"]["cost_details"]["upstream_inference_cost"] = value
            self.assertEqual(parse(data).held, Decimal("7.20"))
        info = catalog()
        base = info["data"]["endpoints"][0]
        info["data"]["endpoints"].append(dict(base, tag=base["tag"] + "/variant", max_completion_tokens=1_000_000))
        with self.assertRaisesRegex(ValueError, "Reserve"):
            check_endpoint(SOL, prepare.encode(info))
        with operator(lambda n, _: answer(n, "illegal"), ceiling="15.58") as (_, send, posts):
            self.assertEqual(send()["closure"], "budget")
            self.assertEqual(len(posts), 2)
        with operator(lambda n, _: answer(1)) as (_, send, posts):
            self.assertEqual(send()["closure"], "duplicate_generation")
            self.assertEqual(len(posts), 2)
