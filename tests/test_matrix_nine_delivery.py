"""Delivery and ledger evidence for the three additional /search products."""
import unittest
from unittest.mock import patch

from yichen_research.cli import _item_from_dict
from yichen_research.core.attribution import report_products
from yichen_research.core.delivery import delivery_report, receipt_products
from yichen_research.core.interface import NormalizedItem, ResearchEnvelope
from yichen_research.core.normalize import render_envelope_markdown
from yichen_research.core.verification import sample_records
from yichen_research.providers.social_sba.adapter import SocialBatchProvider


def item(platform, kind, **fields):
    return NormalizedItem("social", "social_sba", platform, kind, None, **fields)


def result(row, query, **details):
    job = dict(platform=row.platform, start=0, stop=1, _target=query, state="completed", **details)
    return ResearchEnvelope("social_sba", "social", "search", "completed", items=[row], coverage={"_jobs": [job]})


class DeliveryNine(unittest.TestCase):
    def test_normalized_search_survives_public_export_and_ledger_import(self):
        provider = SocialBatchProvider(transport=lambda *_: self.fail("unexpected request"))
        cases = [
            ("accounts", "facebook", "K:Q", dict(id="11", handle="member", name="Member"),
             "searched_units", 2, "search_accounts"),
            ("collection", "wechat_channels", "sample@finder:123456", dict(id="12", title="Clip", position=2),
             "nonempty_list", 1, "collection"),
            ("trending", "reddit", "hot", dict(id="13", title="Story", position=3),
             "nonempty_list", 1, "trending"),
        ]
        for mode, platform, query, hit, basis, units, product in cases:
            with self.subTest(mode=mode):
                batch = dict(id="example", action="search", status="completed", total=1, charged_credits=0,
                             scope=dict(search_type=mode, limit=40, sort="relevance"))
                job = dict(platform=platform, action="search", target=query, status="completed", charged_credits=0,
                           search_type=mode, result=dict(platform=platform, query=query, search_type=mode, count=1,
                                                        items=[hit], billing_basis=basis, billable_units=units))
                env = provider._to_envelope("search", dict(batch=batch, items=[job]), 200)
                report_products(env, "search", [platform + ":" + query], {"search_type": mode})
                public = env.to_public_dict()
                entry, = public["input_delivery"]
                self.assertEqual(entry["products"], {product: dict(state="observed", evidence_items=1)})
                self.assertEqual((entry["input"], entry["batch_input"]), (1, 1))
                self.assertEqual((entry["billing_basis"], entry["billable_units"], entry["charged_credits"]),
                                 (basis, units, 0))
                with patch("yichen_research.core.verification._read", return_value=(public, "a" * 64)):
                    saved, = sample_records("unused", "2026-12-16T10:00:00Z", "0.11.1", "sba", _item_from_dict)
                self.assertEqual((saved["product"], saved["state"], saved["evidence_items"]),
                                 (product, "observed", 1))
                if mode == "trending":
                    self.assertIn("position", saved["fields"])
                    self.assertNotIn("hot_rank", saved["fields"])

    def test_collection_membership_and_target_keep_inner_colon(self):
        target = "sample@finder:123456"
        row = item("wechat_channels", "search_hit", title="Member", item_id="123",
                   extra={"search_type": "collection", "position": 4, "_collection_member": True})
        env = result(row, target)
        report_products(env, "search", ["wechat_channels:" + target], {"search_type": "collection"})
        public = env.to_public_dict()
        self.assertEqual(public["input_delivery"][0]["input"], 1)
        self.assertEqual(public["product_delivery"]["wechat_channels"],
                         {"collection": dict(state="observed", evidence_items=1)})
        self.assertNotIn(target, str(public))
        self.assertEqual(receipt_products("search", [row]), ("collection",))
        self.assertEqual(delivery_report(["search_posts"], [row])["search_posts"]["evidence_items"], 0)
        row.extra = {"position": 2}
        self.assertEqual(delivery_report(["collection"], [row])["collection"]["evidence_items"], 0)

    def test_typed_search_results_cannot_certify_separate_products(self):
        rows = [
            item("x", "profile", item_id="1", title="Person", metrics={"followers": 12},
                 extra={"search_type": "accounts"}),
            item("youtube", "post", item_id="2", text="Preview",
                 extra={"search_type": "collection", "_collection_member": True}),
            item("reddit", "post", item_id="3", title="Topic", text="Preview",
                 extra={"search_type": "trending", "position": 1}),
        ]
        report = delivery_report(["profile", "post", "account_posts", "search_posts"], rows)
        for key, evidence in report.items():
            self.assertEqual(evidence, dict(state="missing", evidence_items=0), key)

    def test_position_is_list_evidence_not_an_inferred_rank(self):
        row = item("bilibili", "search_hit", item_id="BV123", title="Video",
                   extra={"position": 3, "search_type": "trending"})
        env = result(row, "hot")
        report_products(env, "hot", ["bilibili"], {})
        self.assertEqual(env.status, "completed")
        self.assertEqual(env.coverage["input_delivery"][0]["input"], 1)
        self.assertEqual(env.coverage["product_delivery"]["bilibili"],
                         {"trending": dict(state="observed", evidence_items=1)})
        self.assertEqual(receipt_products("search", [row]), ("trending",))
        text = render_envelope_markdown(env)
        self.assertIn("位置 3", text)
        self.assertNotIn("排名", text)
        self.assertEqual(delivery_report(["search_posts"], [row])["search_posts"]["evidence_items"], 0)
        for extra in ({"position": 1}, {"search_type": "trending", "position": True},
                      {"content_scope": "curated_collection", "hot_rank": 3}):
            row.extra = extra
            self.assertEqual(delivery_report(["trending"], [row])["trending"]["evidence_items"], 0)

    def test_actual_units_come_from_receipt_not_number_of_profiles(self):
        row = item("facebook", "profile", item_id="42", title="Account")
        for units in (1, 2):
            env = result(row, "a:b", billing_basis="searched_units", billable_units=units)
            report_products(env, "search", ["facebook:a:b"], {"search_type": "accounts"})
            public = env.to_public_dict()
            self.assertEqual(public["product_delivery"]["facebook"],
                             {"search_accounts": dict(state="observed", evidence_items=1)})
            received = public["input_delivery"][0]
            self.assertEqual((received["billing_basis"], received["billable_units"]), ("searched_units", units))
            self.assertIn(f"计费 {units} 档", render_envelope_markdown(env))
        self.assertEqual(receipt_products("search", [row]), ("search_accounts",))
        env = result(row, "a:b")
        report_products(env, "search", ["facebook:a:b"], {"search_type": "accounts"})
        self.assertNotIn("billable_units", env.coverage["input_delivery"][0])

    def test_batch_without_rows_preserves_product_and_state(self):
        jobs = [dict(platform="youtube", start=0, stop=0, state=s) for s in ("empty", "failed", "pending")]
        env = ResearchEnvelope("social_sba", "social", "search", "processing",
                               coverage={"_jobs": jobs, "_batch_products": ("collection",)})
        report_products(env, "search", [], {}, batch=True)
        self.assertEqual([entry["products"]["collection"]["state"] for entry in env.coverage["input_delivery"]],
                         ["empty", "failed", "pending"])
        self.assertEqual(env.coverage["product_delivery"]["youtube"],
                         {"collection": dict(state="limited", evidence_items=0)})

    def test_batch_receipt_units_follow_the_paid_position(self):
        row = item("facebook", "profile", item_id="42", title="Account")
        for p, mode, position, binds in [("facebook", "accounts", 4, True), ("facebook", "accounts", 1, False),
                                         ("facebook", "posts", 4, False), ("x", "accounts", 4, False)]:
            env = result(row, "a:b")
            env.coverage.update(resume_offset=3, _batch_products=("search_accounts",))
            env.billing["search_receipts"] = [
                dict(input=position, platform=p, search_type=mode, billing_basis="searched_units",
                     billable_units=2, charged_credits=0, delivered=1)]
            report_products(env, "search", [], {}, batch=True)
            entry, = env.coverage["input_delivery"]
            self.assertEqual(entry["input"], 4)
            self.assertEqual(entry.get("billable_units"), 2 if binds else None)
            if binds:
                text = render_envelope_markdown(env)
                self.assertIn("计费 2 档", text)
                self.assertIn("实扣 0 积分", text)
            else:
                self.assertNotIn("charged_credits", entry)

    def test_ambiguous_or_unsettled_receipts_do_not_prove_a_debit(self):
        row = item("facebook", "profile", item_id="42", title="Account")
        receipt = dict(input=1, platform="facebook", search_type="accounts", state="completed",
                       billing_basis="searched_units", billable_units=2, charged_credits=55)
        for billing in [dict(search_receipts=[receipt, receipt]),
                        dict(search_receipts=[receipt], settlement_unknown=True),
                        dict(search_receipts=[dict(receipt, state="pending")])]:
            env = result(row, "a:b")
            env.billing.update(billing)
            report_products(env, "search", ["facebook:a:b"], {"search_type": "accounts"})
            entry, = env.coverage["input_delivery"]
            self.assertNotIn("charged_credits", entry)
            self.assertNotIn("billable_units", entry)
            self.assertNotIn("实扣", render_envelope_markdown(env))

    def test_saved_search_rechecks_public_list_evidence(self):
        for product, platform, evidence in [
            ("collection", "youtube", {"collection_member": True}),
            ("trending", "reddit", {"search_type": "trending", "position": 1}),
        ]:
            row = dict(platform=platform, item_type="search_hit", title="Entry", item_id="123", extra=evidence)
            payload = dict(action="search", status="completed", count=1, items=[row],
                           product_delivery={platform: {product: dict(evidence_items=1, state="observed")}})
            for marker, expected in [(evidence, "observed"), ({}, "limited")]:
                row["extra"] = marker
                with patch("yichen_research.core.verification._read", return_value=(payload, "0" * 64)):
                    record, = sample_records("unused", "2026-12-16T10:00:00Z", "0.11.1", "sba", _item_from_dict)
                self.assertEqual(record["state"], expected)
                self.assertEqual(record["evidence_items"], int(expected == "observed"))
