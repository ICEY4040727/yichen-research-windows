"""Regression cases for ambiguous paid submissions and approvals with different scopes."""
import json
import os
import unittest
from unittest.mock import patch

from yichen_research.gap_quote import _match_batch
from yichen_research.gap_review import digest
from yichen_research.providers.social_sba.receipts import ReceiptStore
if __package__:
    from . import test_gap_profile_scope as fixture
else:
    import test_gap_profile_scope as fixture


class OrderContract(unittest.TestCase):
    def setUp(self):
        app = self.app = fixture.ProfileSupplementScope()
        self.addCleanup(app.doCleanups)
        app.setUp()

    def test_untrusted_scope_cannot_be_guessed_from_rows(self):
        url = "https://www.youtube.com/watch?v=abcdefghijk"
        expected = digest([("youtube", url)])
        for action, scope, other in [
            ("comments", {"limit": 10, "sort": "popular"}, {"limit": 100}),
            ("comments", {"limit": 10, "sort": "popular"}, {"sort": "recent"}),
            ("post", {"include_transcript": True}, {"include_transcript": False}),
            ("post", {"include_transcript": False}, {"products": ["comments"]}),
            ("profile", {"limit": 20, "include_posts": True}, {"include_posts": False}),
            ("profile", {"limit": 20, "include_posts": True}, {"history_only": True}),
            ("search", {"limit": 20, "sort": "relevance"}, {"search_type": "accounts"}),
        ]:
            batch = {"action": action, "total": 1, "id": "a"}
            payload = {"batch": batch, "items": [{"platform": "youtube", "target": url}]}
            def check():
                return _match_batch(action, 1, expected, payload, "a", scope=scope, require_scope=True)
            with self.subTest(action=action, other=other):
                self.assertFalse(check())
                batch["scope"] = dict(scope, **other)
                self.assertFalse(check())
                batch["scope"] = scope
                self.assertTrue(check())

    def test_approval_does_not_expire_into_ownership(self):
        from pathlib import Path
        store = ReceiptStore(Path(os.environ["YICHEN_RESEARCH_STATE_DIR"]), "a")
        with patch("time.time", return_value=1800000000):
            op, _, _ = store.reserve("post", ["x"], {}, approval="original")
        with patch("time.time", return_value=1800000901):
            self.assertFalse(store.may_settle(op, "other", ""))

    def test_no_pending_during_preflight_and_bound_at_transport(self):
        from yichen_research.providers.social_sba.adapter import SocialBatchProvider
        a = self.app
        code = a.approve("--with-posts")
        real = SocialBatchProvider.checked_quote
        def inspect(provider, *args):
            self.assertEqual(a.journal("SELECT count(*) FROM pending"), [(0,)])
            return real(provider, *args)
        with patch.object(SocialBatchProvider, "checked_quote", inspect):
            self.assertEqual(a.fill([*fixture.BASE, "--with-posts"], code)["status"], "queued")
        self.assertEqual(a.orders[0][1]["max_new_hold_credits"], 60)

    def test_legacy_081_unordered_purchase_requires_reconciliation(self):
        from pathlib import Path
        store = ReceiptStore(Path(os.environ["YICHEN_RESEARCH_STATE_DIR"]), "a")
        with patch("time.time", return_value=1800000000):
            gap = {"expected": "canonical", "key": "old", "action": "profile"}
            op, _, _ = store.reserve("profile", ["b", "a"], {}, gap=gap, approval="old", issued=1800000000)
            store.acknowledge(op, "batch1", gap)
            with store._transaction() as db:
                db.execute("DELETE FROM purchases")
                db.execute("INSERT INTO purchases VALUES(?,?,?,?,NULL,'order',?,?)",
                           (store.account, op, store.fingerprint("profile", ["b","a"], {"idempotency_key":None}),
                            "batch1","old",1800000000))
            from yichen_research.providers.social_sba.receipts import Unrecorded
            with self.assertRaises(Unrecorded):
                store.reserve("profile", ["alias_a","alias_b"], {}, gap=dict(gap,key="new"),
                              approval="new", issued=1800000000)

    def test_unanswered_raw_reordered_or_rekeyed_uses_original_operation(self):
        from pathlib import Path
        store = ReceiptStore(Path(os.environ["YICHEN_RESEARCH_STATE_DIR"]), "a")
        original, _, _ = store.reserve("comments", ["B", "A"], {"limit": 10})
        for key in ("first", "second", None):
            params = {"limit": 10, "idempotency_key": key}
            self.assertEqual(store.reserve("comments", ["A", "B"], params), (original, None, False))
        store.acknowledge(original, "existing")
        self.assertEqual(store.reserve("comments", ["A", "B"], {"limit": 10}), (original, "existing", False))
        self.assertTrue(store.reserve("comments", ["A", "B"], {"limit": 100})[-1])
        store.resolve(batch_id="existing")
        self.assertTrue(store.reserve("comments", ["A", "B"], {"limit": 10})[-1])

    def test_old_unknown_operations_do_not_time_out_into_another_purchase(self):
        from pathlib import Path
        from yichen_research.providers.social_sba.receipts import Unrecorded
        store = ReceiptStore(Path(os.environ["YICHEN_RESEARCH_STATE_DIR"]), "a")
        with patch("time.time", return_value=1800000000):
            op, _, _ = store.reserve("profile", ["b","a"], {"limit": 20}, approval="old")
        with store._transaction() as db:
            db.execute("UPDATE purchases SET fingerprint=?", (store.fingerprint(
                "profile", ["b","a"], {"limit":20, "idempotency_key": None}),))
        with patch("time.time", return_value=1800000000 + 4 * 86400):
            for bid in (None, "existing"):
                if bid:
                    store.acknowledge(op, bid)
                for opts in ({}, {"gap":{"key":"other","expected":"other"}, "issued":1800345600}):
                    with self.assertRaises(Unrecorded):
                        store.reserve("profile", ["a","b"], {"limit": 20}, inspect_only=True, **opts)

    def test_account_only_ignores_feed_limit(self):
        from pathlib import Path
        store = ReceiptStore(Path(os.environ["YICHEN_RESEARCH_STATE_DIR"]), "a")
        op, _, _ = store.reserve("profile", ["a"], {"include_posts": False, "limit": 1})
        store.acknowledge(op, "old")
        self.assertEqual(store.reserve("profile", ["a"], {"include_posts": False,"limit":2}),
                         (op, "old", False))

    def test_normal_preflight_race_and_untrusted_pending_claim(self):
        from pathlib import Path
        from yichen_research.providers.social_sba.receipts import Unrecorded
        store = ReceiptStore(Path(os.environ["YICHEN_RESEARCH_STATE_DIR"]), "a")
        params = {"limit": 20}
        with patch("time.time", return_value=1800000001):
            op, _, _ = store.reserve("comments", ["B"], params)
            store.acknowledge(op, "already_paid")
            store.resolve(batch_id="already_paid")
        self.assertEqual(store.reserve("comments", ["B"], params, started=1800000000),
                         (op,"already_paid",False))
        store.name("unverified", store.names("comments",["C"],params))
        with self.assertRaises(Unrecorded):
            store.reserve("comments", ["C"], params)

    def test_ordinary_preflight_overlap(self):
        from yichen_research.providers.social_sba.adapter import SocialBatchProvider
        a = self.app
        call=["--tier", "sba", *fixture.BASE, "--with-posts", "--max-credits","60"]
        original=SocialBatchProvider.checked_quote
        overtaken=[]
        def slow(provider,*args):
            res=original(provider,*args)
            if not overtaken:
                overtaken.append(True)
                self.assertEqual(a.run_cli(call)["batch_id"],"sample1")
                self.assertEqual(a.run_cli(call)["status"], "completed")
            return res
        with patch.object(SocialBatchProvider,"checked_quote",slow):
            self.assertEqual(a.run_cli(call)["batch_id"],"sample1")
        self.assertEqual(len(a.orders),1)

    def test_pending_foreign_scope_rejected_before_delivery(self):
        a = self.app
        args = [*fixture.BASE, "--with-posts"]
        code = a.approve("--with-posts")
        a.settled = False
        a.kept[("unrelated", "other")] = (json.dumps({"limit": 5}), "sample")
        result = a.run_cli([*args,"--fill-gaps", code, "--max-credits", "60","--recover-batch","sample"])
        self.assertEqual(result["errors"][0]["code"], "supplement_target_mismatch")
        self.assertEqual(a.claims(), (0,0))

    def test_guarded_lost_202_resumes_by_hash_without_resubmitting(self):
        a = self.app
        real = a.wire
        def guarded(method, url, headers, body, timeout):
            status, hd, data = real(method,url,headers,body,timeout)
            if url.endswith("/v1/status"):
                data = json.dumps(dict(json.loads(data), order_safety=dict(
                    version=1, durable=True, lookup=True))).encode()
            return status, hd, data
        with patch.object(a,"wire",guarded):
            code=a.approve("--with-posts")
            a.lost=True
            self.assertEqual(a.fill([*fixture.BASE,"--with-posts"],code)["errors"][0]["code"],
                             "submission_unconfirmed")
            a.lost=False
            result=a.fill([*fixture.BASE,"--with-posts"],code)
        self.assertEqual(result["billing"]["new_charged_credits"],0)
        self.assertEqual(len(a.orders),1)
        self.assertEqual(a.orders[0][1]["max_credits"],60)
        self.assertEqual(a.orders[0][1]["order_safety"],1)
        self.assertTrue(a.orders[0][0].startswith("yr2-gap-"))
        self.assertIn("/v1/batches/by-idempotency",a.calls)

    def test_retry_cannot_be_new_purchase_or_change_budget(self):
        a=self.app
        cmd=["--tier","sba",*fixture.BASE,"--with-posts","--max-credits"]
        self.assertEqual(a.run_cli([*cmd,"60","--retry-unconfirmed"])["code"], "retry_not_found")
        self.assertEqual(a.run_cli([*cmd,"60","--close-unsubmitted"])["code"], "retry_not_found")
        self.assertFalse(a.orders)
        a.lost=True
        a.run_cli([*cmd,"60"])
        a.lost=False
        self.assertEqual(a.run_cli([*cmd,"61","--retry-unconfirmed"])["errors"][0]["code"],
                         "submission_unconfirmed")
        self.assertEqual(len(a.orders),1)
        again=a.run_cli([*cmd,"60","--retry-unconfirmed"])
        self.assertEqual(again["batch_id"],"sample1")
        self.assertEqual(a.orders,[a.orders[0],a.orders[0]])
        self.assertEqual(len(a.sent),1)
