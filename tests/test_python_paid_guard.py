"""Paid Python contract. All transports and state are isolated."""
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import patch
from urllib.parse import urlsplit

from yichen_research.providers.social_sba.adapter import SocialBatchProvider
from yichen_research.providers.social_sba.client import SocialBatchError
from yichen_research.providers.social_sba.receipts import cli_delivery, confirm_delivery
from yichen_research.providers.social_tiered.router import TieredSocialProvider
from yichen_research.core.interface import ResearchEnvelope

TARGET = "youtube:@fixture"


class Wallet:
    def __init__(self):
        self.paths = []
        self.orders = []
        self.timeout = False
        self.barrier = None

    def __call__(self, method, url, headers, body, timeout):
        path = urlsplit(url).path
        self.paths.append(path)
        data = json.loads(body or "{}")
        if path == "/v1/status":
            result = dict(platforms=[dict(platform="youtube", actions=["profile"])])
        elif path == "/v1/quote":
            if self.barrier:
                self.barrier.wait(5)
            row = dict(platform="youtube", input=TARGET, estimated_credits=25, valid=True)
            result = dict(action="profile", total_items=1, valid_items=1, invalid_items=0,
                          duplicate_items=0, unexpanded_links=0, estimate_is_minimum=False,
                          estimated_total_credits=25, reserved_total_credits=25, items=[row])
        elif path == "/v1/profiles" or path.startswith("/v1/batches/b"):
            if path == "/v1/profiles":
                self.orders.append((headers["Idempotency-Key"], data))
                if self.timeout:
                    raise TimeoutError()
            batch = dict(id=f"b{len(self.orders)}", action="profile", total=1, status="completed", charged_credits=25)
            item = dict(status="completed", platform="youtube", target=TARGET,
                        result={"profile": {"name": "Fixture", "handle": "fixture"}})
            result = dict(batch=batch, items=[item])
        else:
            raise AssertionError(path)
        return 200, {}, json.dumps(result).encode()


class PythonPaidGuard(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        env = patch.dict(os.environ, YICHEN_RESEARCH_STATE_DIR=str(self.state))
        env.start()
        self.addCleanup(env.stop)
        self.wallet = Wallet()

    def provider(self, **kw):
        return SocialBatchProvider(api_key="fixture", transport=self.wallet, **kw)

    def buy(self, **kw):
        return self.provider().fetch("profile", [TARGET], include_posts=False, wait=False, max_credits=25, **kw)

    def reject(self, code, fn, *args, **kw):
        with self.assertRaises(SocialBatchError) as caught:
            fn(*args, **kw)
        self.assertEqual(caught.exception.code, code)

    def test_paid_scope_and_budget_are_explicit_even_with_transport_and_key(self):
        p = self.provider()
        for options in [{}, *[dict(max_credits=n) for n in (0, -1, True, 2.5, None, "5")]]:
            with self.subTest(options=options):
                self.reject("budget_required", p.fetch, "profile", [TARGET], include_posts=False, **options)
                self.reject("budget_required", p.search, ["youtube:fixture"], **options)
        for options in ({}, {"include_posts": None}, {"include_posts": "false"}):
            with self.subTest(options=options):
                self.reject("scope_required", p.fetch, "profiles", [TARGET], max_credits=25, **options)
        self.assertEqual(self.wallet.paths, [])

    def test_unprotected_client_cannot_place_an_order(self):
        client = self.provider().client
        self.reject("budget_required", client.profiles, [TARGET])
        self.reject("budget_required", client.submit_order, "profile", {"targets": [TARGET]}, "fixture")
        self.assertEqual(self.wallet.paths, [])

    def test_plan_needs_cap_and_confirmed_plan_ids(self):
        client = self.provider().client
        for cap in (None, -1, True, "1"):
            self.reject("budget_required", client.run_plan, {"max_credits": cap})
        self.reject("invalid_plan", client.run_plan, {"max_credits": 25})
        self.assertFalse(self.wallet.paths)

    def test_auto_cannot_repurchase_when_free_results_and_key_change(self):
        self.wallet.timeout = True
        router = TieredSocialProvider(sba_provider=self.provider())
        inputs = [TARGET, "youtube:@other"]

        def partial(target):
            return ResearchEnvelope("social_free", "social", "profile", "partial",
                                    errors=[{"platform": "youtube", "target": target, "code": "fetch_failed"}])

        with patch.object(router.official, "can_handle", return_value=False), \
                patch.object(router.local, "can_handle", return_value=False), \
                patch.object(router.free, "fetch", side_effect=[partial(t) for t in inputs]):
            for key in ("original", "changed"):
                result = router.fetch("profile", inputs, include_posts=False, tier="auto",
                                      max_credits=25, idempotency_key=key, wait=False)
                self.assertIn("submission_unconfirmed", [e["code"] for e in result.errors])
        self.assertEqual(len(self.wallet.orders), 1)

    def test_preflight_false_cannot_skip_quote_or_budget(self):
        self.reject("budget_exceeded", self.provider().fetch, "profile", [TARGET],
                    include_posts=False, max_credits=24, preflight=False)
        self.assertEqual(self.wallet.paths, ["/v1/status", "/v1/quote"])
        self.assertTrue(self.buy(preflight=False).items)
        self.assertEqual(self.wallet.orders[0][1]["max_new_hold_credits"], 25)

    def test_timeout_blocks_fresh_instance_and_new_keys(self):
        self.wallet.timeout = True
        for key in ("original", "changed", None):
            with self.subTest(key=key):
                env = self.buy(idempotency_key=key)
                self.assertEqual(env.errors[0]["code"], "submission_unconfirmed")
        self.assertEqual(len(self.wallet.orders), 1)
        self.assertTrue((self.state / "paid-batches.sqlite3").is_file())

    def test_omitted_and_empty_wire_options_do_not_split_pending_orders(self):
        self.wallet.timeout = True
        for options in ({}, {"products": None}, {"fields": []}):
            self.assertEqual(self.buy(**options).errors[0]["code"], "submission_unconfirmed")
        self.assertEqual(len(self.wallet.orders), 1)

    def test_auto_overlap_covers_free_read_until_late_reservation(self):
        # Begin the second request before the first one delivers. Its public
        # results differ, and it reaches the journal after the first delivery.
        waiting, resume = Event(), Event()
        router = TieredSocialProvider(sba_provider=self.provider())

        def free(action, inputs, **options):
            late = options["idempotency_key"] == "late"
            if late:
                waiting.set()
                self.assertTrue(resume.wait(5))
            error = dict(platform="youtube", target=inputs[int(late)], code="fetch_failed")
            return ResearchEnvelope("social_free", "social", "profile", "partial", errors=[error])

        def buy(key):
            return router.fetch("profile", [TARGET, "youtube:@other"], include_posts=False,
                                tier="auto", max_credits=25, idempotency_key=key, wait=False)

        with patch.object(router.official, "can_handle", return_value=False), \
                patch.object(router.local, "can_handle", return_value=False), \
                patch.object(router.free, "fetch", side_effect=free), ThreadPoolExecutor(max_workers=1) as pool:
            late = pool.submit(buy, "late")
            try:
                self.assertTrue(waiting.wait(5))
                self.assertTrue(buy("first").items)
            finally:
                resume.set()
            self.assertTrue(late.result().items)
        self.assertEqual(len(self.wallet.orders), 1)

    def test_cli_delivery_and_fresh_python_purchase(self):
        with cli_delivery():
            self.assertTrue(self.buy().items)
            self.assertEqual(self.buy().batch_id, "b1")
            self.assertEqual(len(self.wallet.orders), 1)
            self.assertTrue(confirm_delivery())
        self.assertEqual(self.buy().batch_id, "b2")
        self.assertEqual(self.buy().batch_id, "b3")

    def test_unsupported_receipt_storage_blocks_submission(self):
        path = self.state / "file"
        path.touch()
        p = self.provider(receipt_dir=path)
        self.reject("receipt_unavailable", p.fetch, "profile", [TARGET], include_posts=False, max_credits=25)
        self.assertFalse(self.wallet.orders)

    def test_concurrent_requests_share_one_charge(self):
        self.wallet.barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda key: self.buy(idempotency_key=key), ("one", "two")))
        self.assertTrue(any(result.items for result in results))
        self.assertEqual(len(self.wallet.orders), 1)
