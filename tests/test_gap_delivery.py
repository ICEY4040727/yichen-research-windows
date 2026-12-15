"""A gap approval made before the same purchase was delivered must not buy it twice."""
import os
import unittest
from unittest.mock import patch

from yichen_research.gap_merge import merge_gaps
from yichen_research.providers.social_sba.receipts import ReceiptStore

if __package__:
    from . import test_gap_review as fixture
else:
    import test_gap_review as fixture


class GapDelivery(unittest.TestCase):
    def setUp(self):
        self.app = fixture.TestFreeReview()
        self.addCleanup(self.app.doCleanups)
        self.app.setUp()
        self.only_b = ["comments", fixture.B, "--limit", "4", "--no-wait"]
        self.one = self.app.review(self.only_b)
        self.plan = self.one["follow_up"]["plan"]

    def second_quote(self):
        return self.app.run_cli([*self.only_b, "--quote-gaps", self.plan])["confirmation"]

    def second_fill(self, token, *flags):
        return self.app.run_cli([*self.only_b, "--fill-gaps", token, "--max-credits", "4", *flags])

    def test_two_approvals_then_delivery_then_other_list(self):
        # [A, B] needs only B. A second list [B] is quoted before delivery.
        with patch("time.time", return_value=1800000000):
            first = self.app.quote()["confirmation"]
            second = self.second_quote()
            self.assertEqual(self.app.fill(first)["supplement_inputs"], [2])
        with patch("time.time", return_value=1800000001):
            result = self.second_fill(second)
            self.assertEqual(len(self.app.posts), 1)
            self.assertEqual(result["billing"]["new_charged_credits"], 0)
            self.assertEqual(result["supplement_plan"], self.plan)
            self.assertEqual(merge_gaps(self.one, result)["supplement_inputs"], [1])
        with patch("time.time", return_value=1800001000):
            self.assertEqual(self.second_fill(second)["batch_id"], "sample")
            self.assertEqual(self.app.fill(first)["supplement_inputs"], [2])
            self.assertEqual(len(self.app.posts), 1)

    def test_recover_same_batch_with_alias_is_read_only(self):
        self.app.reply = "pending"
        first = self.app.quote()["confirmation"]
        self.app.fill(first)
        second = self.second_quote()
        self.assertEqual(self.second_fill(second)["supplement_inputs"], [1])
        result = self.second_fill(second, "--recover-batch", "sample")
        self.assertEqual(result.get("supplement_inputs"), [1], result)
        self.assertEqual(self.app.fill(first)["supplement_inputs"], [2])
        self.assertEqual(len(self.app.posts), 1)

    def test_recover_unconfirmed_then_use_other_approval(self):
        first = self.app.quote()["confirmation"]
        second = self.second_quote()
        self.app.reply = "timeout"
        self.app.fill(first)
        self.app.reply = "success"
        self.assertEqual(self.second_fill(second)["billing"]["settlement"], "unknown")
        self.app.run_cli([*fixture.BASE, "--fill-gaps", first, "--max-credits", "4", "--recover-batch", "sample"])
        self.assertEqual(self.second_fill(second)["billing"]["new_charged_credits"], 0)
        self.assertEqual(len(self.app.posts), 1)

    def test_another_key_is_independent(self):
        first = self.app.quote()["confirmation"]
        second = self.second_quote()
        self.app.fill(first)
        with patch.dict(os.environ, {"SOCIALBATCH_API_KEY": "other-offline-fixture"}):
            self.second_fill(second)
        self.assertEqual(len(self.app.posts), 2)

    def test_preflight_failure_does_not_consume_another_approval(self):
        first = self.app.quote()["confirmation"]
        second = self.second_quote()
        self.assertEqual(self.app.fill(first, "3")["code"], "budget_exceeded")
        self.assertEqual(self.second_fill(second)["billing"]["new_charged_credits"], 4)
        self.assertEqual(len(self.app.posts), 1)

    def test_atomic_recheck_after_another_worker_finishes(self):
        writer = ReceiptStore(self.app.home, "fixture")
        reader = ReceiptStore(self.app.home, "fixture")
        params = {"limit": 4, "sort": "popular"}
        targets = [fixture.B, fixture.A]
        operation, _, created = writer.reserve("comments", targets, params)
        self.assertTrue(created)
        other = dict(params, idempotency_key="other", wait=False)

        def reserve():
            return reader.reserve("comments", targets[::-1], other, gap={"key": "other"}, issued=1800000000)

        self.assertEqual(reserve(), (operation, None, False))
        writer.acknowledge(operation, "original")
        self.assertEqual(reserve(), (operation, "original", False))
        # A delivery happens after the initial check but before the second
        # worker can acquire the reservation. Neither path creates an order.
        with patch("time.time", return_value=1800000000):
            writer.on_delivery(batch_id="original")
        self.assertIsNone(reader.lookup(writer.fingerprint("comments", targets, params)))
        self.assertEqual(reserve(), (operation, "original", False))

    def test_two_links_with_the_same_confirmed_canonical_target(self):
        store = ReceiptStore(self.app.home, "fixture")
        params = {"limit": 4, "sort": "popular"}
        first = dict(key="original", expected="same-server-target")
        second = dict(key="another", expected="same-server-target")
        op, _, _ = store.reserve("comments", [fixture.B], params, gap=first, issued=1800000000)
        store.acknowledge(op, "original", first)
        with patch("time.time", return_value=1800000001):
            store.on_delivery(batch_id="original")
        variant = fixture.B.replace("@test", "@renamed")
        sibling = store.reserve("comments", [variant], params, gap=second, issued=1800000000)
        self.assertEqual(sibling, (op, "original", False))
        changed = store.reserve("comments", [variant], dict(params, limit=5), gap=second, issued=1800000000)
        self.assertTrue(changed[2])

    def test_a_named_batch_is_known_by_its_confirmed_canonical_target_too(self):
        """A batch a caller pointed at under one spelling serves the other spelling of the same target."""
        store = ReceiptStore(self.app.home, "fixture")
        params = {"limit": 4, "sort": "popular"}
        variant = fixture.B.replace("@test", "@renamed")
        names = store.names("comments", [fixture.B], params, "same-server-target")
        approval = dict(gap=dict(key="another", expected="same-server-target"), issued=1800000000)
        store.name("external", names)
        self.assertEqual(store.reserve("comments", [variant], params, **approval)[1:], ("external", False))
        # Other options are another purchase. And a claim that does not hold is dropped under every name.
        other = store.reserve("comments", [variant], dict(params, limit=5), **approval)
        self.assertTrue(other[2])
        store.resolve(operation=other[0])
        store.forget("external", names)
        self.assertTrue(store.reserve("comments", [variant], params, **approval)[2])

    def test_only_the_paid_subset_and_identical_options_can_be_reused(self):
        store = ReceiptStore(self.app.home, "fixture")
        both = [fixture.A, fixture.B]
        params = {"limit": 4, "sort": "popular"}
        original = store.fingerprint("comments", both, params)
        operation, _, _ = store.reserve("comments", [fixture.B], params, original=original)
        store.acknowledge(operation, "subset")
        with patch("time.time", return_value=1800000000):
            store.on_delivery(batch_id="subset")
        approval = dict(gap={"key": "gap"}, issued=1800000000)
        self.assertEqual(store.reserve("comments", [fixture.B], params, **approval), (operation, "subset", False))
        for targets, opts in ((both, params), ([fixture.B], dict(params, limit=5)),
                              ([fixture.B], dict(params, sort="latest"))):
            with self.subTest(targets=targets, opts=opts):
                self.assertTrue(store.reserve("comments", targets, opts, **approval)[2])

    def test_readback_does_not_extend_first_delivery_time(self):
        store = ReceiptStore(self.app.home, "fixture")
        op, _, _ = store.reserve("comments", [fixture.B], {"limit": 4})
        store.acknowledge(op, "previous")
        with patch("time.time", return_value=1800000000):
            store.on_delivery(batch_id="previous")
        with patch("time.time", return_value=1800000002):
            store.on_delivery(batch_id="previous")
        fresh = store.reserve("comments", [fixture.B], {"limit": 4},
                              gap={"key": "new"}, issued=1800000001)
        self.assertTrue(fresh[2])
