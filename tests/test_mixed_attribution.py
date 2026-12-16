"""Regression tests for attribution across paid subsets, free reads and recovery."""
from contextlib import redirect_stdout
from io import StringIO
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from yichen_research import cli
from yichen_research.core.registry import default_registry
from yichen_research.core.verification import sample_records
from yichen_research.providers.social_free.adapter import PublicSourceError


A, B, C = ["youtube:" + letter * 11 for letter in "abc"]


def _timeout():
    return PublicSourceError("public_timeout", "offline fixture")


def _job(target, state="completed"):
    return dict(id="fixture", platform="youtube", target=target, status=state,
                result={"text": "actual sample body", "id": "example"} if state == "completed" else {})


def _states(data, key="post"):
    return [(row.get("input"), row.get("batch_input"), row["products"][key]["state"])
            for row in data["input_delivery"]]


def _ledger(data):
    with patch("yichen_research.core.verification._read", return_value=(data, "a" * 64)):
        return sample_records("offline.json", "2026-12-16T00:30:00+08:00", "0.11.0",
                              "auto", cli._item_from_dict)[0]["state"]


class MixedAttribution(TestCase):
    def setUp(self):
        self.reg = default_registry(api_key="fake-offline")
        self.service = self.reg.get("social")
        self.service.official.can_handle = self.service.local.can_handle = Mock(return_value=False)
        self.service.sba.auto_receipt = Mock(return_value=(None, None))
        self.service.sba.fetch = Mock(side_effect=AssertionError("unexpected paid call"))
        self.service.free._fetch_one = Mock(side_effect=AssertionError("unexpected free call"))

    def batch(self, *jobs, action="post", status="completed"):
        batch = dict(id="fake", action=action, total=len(jobs), status=status, charged_credits=0)
        return self.service.sba._to_envelope(action, dict(batch=batch, items=list(jobs)), 200)

    def posts(self, *ids):
        out = StringIO()
        with patch.object(cli, "default_registry", return_value=self.reg), \
                patch.object(cli, "_autoload_dotenv", return_value={}), redirect_stdout(out):
            cli.main(["--tier", "auto", "posts", *ids, "--max-credits", "12"])
        return json.loads(out.getvalue())

    def test_same_platform_timeout_with_paid_success_in_both_orders(self):
        for ids in ((A, B), (B, A)):
            with self.subTest(ids=ids):
                self.service.free._fetch_one.side_effect = [_timeout() if x == A else ValueError() for x in ids]
                self.service.sba.fetch.side_effect = [self.batch(_job(B))]
                data = self.posts(*ids)
                self.assertEqual(self.service.sba.fetch.call_args.args[1], [B])
                self.assertEqual((data["status"], len(data["errors"])), ("partial", 1))
                self.assertEqual(_states(data), [(i, None, "failed") if x == A else (i, 1, "observed")
                                                 for i, x in enumerate(ids, 1)])
                self.assertEqual(data["product_delivery"]["youtube"]["post"],
                                 dict(state="limited", evidence_items=1))
                self.assertEqual(_ledger(data), "limited")

    def test_reordered_jobs_and_unfinished_occurrence_via_python(self):
        self.service.free._fetch_one.side_effect = [ValueError(), _timeout(), ValueError()]
        self.service.sba.fetch.side_effect = [self.batch(_job(C), _job(A, "processing"), status="processing")]
        env = self.service.fetch("post", [A, B, C], max_credits=12)
        data = env.to_public_dict()
        self.assertEqual(_states(data), [(1, 2, "pending"), (2, None, "failed"), (3, 1, "observed")])
        self.assertEqual(_ledger(data), "limited")
        for payload in (env.to_dict(), data):
            self.assertNotIn("_target", json.dumps(payload))
        self.assertNotIn("_target", repr(env))

    def test_resume_only_covers_matched_inputs(self):
        self.service.sba.auto_receipt.return_value = ("key", self.batch(_job(B)))
        data = self.posts(A, B)
        self.service.free._fetch_one.assert_not_called()
        self.service.sba.fetch.assert_not_called()
        self.assertEqual(_states(data), [(1, None, "missing"), (2, 1, "observed")])
        self.assertEqual(data["status"], "partial")
        self.assertEqual(_ledger(data), "limited")

    def test_legacy_partial_receipt_does_not_certify_failure(self):
        self.service.free._fetch_one.side_effect = [_timeout(), ValueError()]
        self.service.sba.fetch.side_effect = [self.batch(_job(B))]
        data = self.posts(A, B)
        data["input_delivery"] = [row for row in data["input_delivery"] if row.get("batch_input")]
        data["input_delivery"][0].pop("input", None)
        data["product_delivery"]["youtube"]["post"]["state"] = "observed"
        self.assertEqual(_ledger(data), "limited")

    def test_identical_targets_preserve_free_and_paid_occurrences(self):
        from yichen_research.core.interface import NormalizedItem
        for paid_first in (False, True):
            free = NormalizedItem("social", "social_free", "youtube", "post", A, text="body")
            attempts = [ValueError(), ([free], {}, {})]
            self.service.free._fetch_one.side_effect = attempts if paid_first else attempts[::-1]
            self.service.sba.fetch.side_effect = [self.batch(_job(A, "failed"))]
            data = self.posts(A, A)
            self.assertEqual(_states(data), ([(1, 1, "failed"), (2, None, "observed")] if paid_first
                                            else [(1, None, "observed"), (2, 1, "failed")]))
            self.assertEqual(_ledger(data), "limited")

    def test_replay_duplicate_count_and_offset_are_not_input_numbers(self):
        replay = self.batch(_job(A), _job(A, "failed"), _job(A))
        self.service.sba.auto_receipt.return_value = ("key", replay)
        data = self.posts(A, A, A)
        self.assertEqual(_states(data), [(1, 1, "observed"), (2, 2, "failed"), (3, 3, "observed")])
        replay = self.batch(_job(A))
        replay.coverage["resume_offset"] = 3
        self.service.sba.auto_receipt.return_value = ("key", replay)
        data = self.posts(A, A)
        self.assertEqual(_states(data), [(1, None, "missing"), (2, None, "missing"), (None, 4, "observed")])
        self.assertEqual(_ledger(data), "limited")

    def test_unknown_or_wrong_job_targets_never_claim_a_free_failure(self):
        for target in (None, C, A):
            self.service.free._fetch_one.side_effect = [_timeout(), ValueError()]
            self.service.sba.fetch.side_effect = [self.batch(_job(target))]
            data = self.posts(A, B)
            self.assertEqual(_states(data), [(1, None, "failed"), (2, None, "missing"), (None, 1, "observed")])
            self.assertEqual(_ledger(data), "limited")

    def test_search_dicts_and_queries_use_the_same_keys(self):
        self.service.free._with_history = Mock(side_effect=[_timeout(), ValueError()])
        job = dict(platform="youtube", query="second", status="completed",
                   result={"items": [dict(id="id", text="body")]})
        self.service.sba.search = Mock(return_value=self.batch(job, action="search"))
        data = self.service.search(["youtube:first", dict(platform="youtube", query="second")],
                                   max_credits=12).to_public_dict()
        self.assertEqual(_states(data, "search_posts"), [(1, None, "failed"), (2, 1, "observed")])
        self.assertEqual(_ledger(data), "limited")

    def test_pending_batch_does_not_cover_public_timeout(self):
        self.service.free._fetch_one.side_effect = [_timeout(), ValueError()]
        self.service.sba.fetch.side_effect = [self.batch(status="queued")]
        data = self.posts(A, B)
        self.assertEqual(_states(data), [(1, None, "failed"), (2, None, "pending")])
        self.assertEqual(_ledger(data), "limited")

    def test_markdown_distinguishes_original_and_paid_indices(self):
        from yichen_research.core.normalize import render_envelope_markdown
        self.service.free._fetch_one.side_effect = [_timeout(), ValueError()]
        self.service.sba.fetch.side_effect = [self.batch(_job(B))]
        md = render_envelope_markdown(self.service.fetch("post", [A, B], max_credits=12))
        self.assertIn("#2（批内 #1）", md)

    def test_reject_conflicting_journals(self):
        from pathlib import Path
        from yichen_research.providers.social_tiered.router import TieredSocialProvider
        original = self.service.sba.receipt_dir
        with self.assertRaisesRegex(ValueError, "receipt_dir"):
            TieredSocialProvider(sba_provider=self.service.sba, receipt_dir=Path("other"))
        self.assertEqual(self.service.sba.receipt_dir, original)

    def test_batch_lookup_uses_receipt_positions_only(self):
        env = self.batch(_job(B))
        env.coverage["resume_offset"] = 2
        self.service.sba.fetch_batch = Mock(return_value=env)
        result = self.service.fetch_batch("fake")
        self.assertEqual(_states(result.to_public_dict()), [(3, None, "observed")])

    def test_structured_query_preserves_colon_and_remains_private(self):
        query = "x:fixture-sensitive-query"
        job = dict(platform="youtube", query=query, status="completed",
                   result={"items": [dict(id="id", text="body")]})
        self.service.sba.auto_receipt.return_value = ("key", self.batch(job, action="search"))
        result = self.service.search([dict(platform="youtube", query=query)], max_credits=12)
        self.assertEqual(_states(result.to_public_dict(), "search_posts"), [(1, 1, "observed")])
        self.assertNotIn(query, repr(result))
        self.assertNotIn(query, json.dumps(result.to_dict()))
        self.assertNotIn(query, json.dumps(result.to_public_dict()))

    def test_identical_public_failures_remain_failures_without_a_batch(self):
        self.service.free._fetch_one.side_effect = [_timeout(), _timeout()]
        data = self.posts(A, A)
        self.assertEqual(_states(data), [(1, None, "failed"), (2, None, "failed")])
        self.assertEqual(_ledger(data), "failed")
        self.service.sba.fetch.assert_not_called()

    def test_unidentified_failed_job_does_not_fail_all_missing_inputs(self):
        replay = self.batch(_job(None, "failed"), _job(B))
        self.service.sba.auto_receipt.return_value = ("key", replay)
        data = self.posts(A, B, C)
        self.assertEqual(_states(data), [(1, None, "missing"), (2, 2, "observed"),
                                         (3, None, "missing"), (None, 1, "failed")])
        self.assertEqual(_ledger(data), "limited")

    def test_only_the_eligible_duplicate_search_is_credited(self):
        self.service.official._youtube_key = "offline"
        self.service.official.can_handle = Mock(return_value=True)
        job = dict(platform="youtube", query="same", status="completed",
                   result={"items": [dict(id="id", text="body")]})
        for first in (False, True):
            self.service.free._with_history = Mock(side_effect=[ValueError(), ValueError()])
            events = [([], {}, {}), ValueError()]
            self.service.official._youtube_search = Mock(side_effect=events[::-1] if first else events)
            self.service.sba.search = Mock(return_value=self.batch(job, action="search"))
            doc = self.service.search(["youtube:same", "youtube:same"], max_credits=12).to_public_dict()
            self.assertEqual(len(self.service.sba.search.call_args.args[0]), 1)
            self.assertEqual(_states(doc, "search_posts"),
                             [(1, 1, "observed"), (2, None, "failed")] if first else
                             [(1, None, "failed"), (2, 1, "observed")])
            self.assertEqual(_ledger(doc), "limited")

    def test_empty_search_term_is_a_failed_input(self):
        from yichen_research.core.interface import NormalizedItem
        item = NormalizedItem("social", "social_free", "youtube", "search_hit", B, text="body")
        self.service.free._with_history = Mock(return_value=([item], {}, {}))
        data = self.service.search(["", "ok"], platform="youtube").to_public_dict()
        self.assertEqual(_states(data, "search_posts"), [(1, None, "failed"), (2, None, "observed")])
