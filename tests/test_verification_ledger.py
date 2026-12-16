"""Local, additive and redacted acceptance records. No network, writes or keys required."""
import hashlib
import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from yichen_research import __version__
from yichen_research.cli import main
from yichen_research.providers.social_free.catalog import PLATFORM_FUNCTION_MATRIX


def saved(state="observed"):
    row = {"platform": "youtube", "item_type": "post", "text": "private",
           "author_handle": "private", "canonical_url": "https://example.org/private",
           "extra": {"public_source": "private", "token": "private", "content_scope": "body"}}
    return {"status": "completed", "action": "post", "count": 1, "items": [row],
            "billing": {"charged_usd": "private"}, "batch_id": "private",
            "product_delivery": {"youtube": {"post": {"state": state, "evidence_items": 1},
                                             "transcript": {"state": "missing", "evidence_items": 0}}}}


def run(*args, files=None, rc=0):
    def read(path):
        return json.dumps(files[str(path)]).encode("utf-8")
    with patch.object(Path, "read_bytes", read), patch.object(Path, "is_file", return_value=True), patch.object(
            Path, "stat", return_value=SimpleNamespace(st_size=100)), redirect_stdout(StringIO()) as out, patch(
            "yichen_research.cli.default_registry", side_effect=AssertionError("Unexpected registry")):
        code = main(["matrix", "--ledger", *args])
    result = out.getvalue()
    if code != rc:
        raise AssertionError((code, result[:200]))
    return result if "markdown" in args else json.loads(result)


def stamp(age=1):
    return (datetime.now(timezone.utc) - timedelta(hours=age)).isoformat()


def add(receipt, age=1, version=__version__, extra=(), rc=0):
    return run("--record", "r", "--source-version", version, "--captured-at", stamp(age), "--route",
               "free", *extra, files={"r": receipt}, rc=rc)


def cell(view, p="youtube", k="post"):
    return view["platforms"][p]["products"][k]["verification"]


class VerificationLedger(unittest.TestCase):
    def test_complete_ledger_distinct_from_declarations(self):
        view = run()
        self.assertEqual(sum(view["ledger"]["summary"].values()), 144)
        self.assertEqual(cell(view)["state"], "unverified")
        self.assertEqual(cell(view, "weibo", "collection")["state"], "no_route")
        self.assertFalse(view["ledger"]["records"])
        self.assertNotIn("verification", PLATFORM_FUNCTION_MATRIX["youtube"]["products"]["post"])
        self.assertIn("未验", run("--format", "markdown"))

    def test_separates_receipts_product_scope_redacts_secrets(self):
        view = add(saved())
        self.assertNotIn("private", json.dumps(view))
        self.assertEqual(cell(view)["state"], "observed")
        last = cell(view)["last"]
        self.assertEqual(last["receipt_sha256"], hashlib.sha256(json.dumps(saved()).encode()).hexdigest())
        self.assertEqual(last["evidence_items"], 1)
        self.assertEqual(last["fields"], ["author_handle", "canonical_url", "text"])
        self.assertEqual(last["full_text"], "body_marked")
        self.assertEqual(last["pagination"], "unknown")
        transcript = cell(view, k="transcript")
        self.assertEqual(transcript["state"], "missing")
        self.assertFalse(transcript["last"]["fields"])
        self.assertEqual(transcript["last"]["evidence_items"], 0)

    def test_history_roundtrip_overlay_idempotence_and_filtered_export(self):
        earlier = add(saved(), age=200)
        self.assertEqual(cell(earlier)["state"], "stale")
        newer = add(saved("limited"))
        prior = run("--history", "n", "--history", "o", "--history", "o",
                    files={"o": earlier, "n": newer})
        self.assertEqual(cell(prior)["state"], "limited")
        self.assertEqual(len(prior["ledger"]["records"]), 4)
        narrowed = run("--history", "p", "--platform", "youtube", "--product", "transcript", files={"p": prior})
        self.assertEqual(len(narrowed["ledger"]["records"]), 2)
        self.assertEqual(narrowed["ledger"]["summary"], {"missing": 1})
        self.assertEqual(cell(add(saved(), version="0.0.1"))["state"], "historical")
        text = run("--history", "p", "--format", "markdown", files={"p": prior})
        self.assertIn("受限", text)
        self.assertIn(cell(prior)["last"]["receipt_sha256"][:12], text)

    def test_bad_envelopes_future_dates_no_field_injection(self):
        add(saved(), age=-24, rc=2)
        add(saved(), version="private", rc=2)
        add({"status": "completed", "items": []}, rc=2)
        add(dict(saved(), count=0), rc=2)
        add(dict(saved(), items=[] , count=0), rc=2)
        for malformed in [None, ["private"], {"private": {}}, {"youtube": {"post": None}}]:
            add(dict(saved(), product_delivery=malformed), rc=2)
        view = add(saved())
        view["ledger"]["records"][0]["fields"].append("private")
        self.assertNotIn("private", str(run("--history", "p", files={"p": view}, rc=2)))

    def test_published_age_paging_and_partial_collection(self):
        row = saved()
        row["items"][0]["published_at"] = "2020-02-02T01:23:45+08:00"
        published = cell(add(row))
        self.assertEqual(published["last"]["latest_publication_day"], "2020-02-01")
        self.assertGreater(published["content_age_days"], published["age_days"])
        row["action"] = "profile"
        row["product_delivery"] = {"youtube": {"account_posts": {"state": "observed", "evidence_items": 1}}}
        row["has_more"] = True
        result = cell(add(row), k="account_posts")
        self.assertEqual(result["last"]["pagination"], "more")
        row["action"] = "collection"
        row["product_delivery"] = {"youtube": {"collection": {"state": "observed", "evidence_items": 1}}}
        self.assertEqual(cell(add(row), k="collection")["state"], "limited")
        row["items"][0]["extra"]["collection_member"] = True
        self.assertEqual(cell(add(row), k="collection")["state"], "observed")

    def test_mixed_batch_keeps_completed_pending_and_failed(self):
        payload = {"status": "processing", "action": "comments", "count": 1,
                   "items": [{"platform": "youtube", "item_type": "comment", "text": "comment"}]}
        details = {p: {"comments": {"state": state, "evidence_items": int(state == "observed")}}
                   for p, state in [("youtube", "observed"), ("douyin", "pending"), ("x", "failed")]}
        payload["product_delivery"] = details
        payload["input_delivery"] = [{"input": i, "platform": p, "products": d}
                                     for i, (p, d) in enumerate(details.items(), 1)]
        view = run("--record", "r", "--source-version", __version__, "--captured-at", stamp(),
                   "--route", "sba", files={"r": payload})
        for platform, entry in details.items():
            self.assertEqual(cell(view, platform, "comments")["state"], entry["comments"]["state"])

    def test_empty_and_failed_pending_no_success_and_mixed_counts(self):
        for state in ["empty", "failed", "pending"]:
            report = {"youtube": {"comments": {"state": state, "evidence_items": 0}}}
            row = dict(saved(), action="comments", count=0, items=[], product_delivery=report)
            self.assertEqual(cell(add(row), k="comments")["state"], state)
        self.assertEqual(cell(add(dict(saved(), status="partial")))["state"], "limited")
        row = saved()
        row["items"][0]["extra"] = {"content_scope": "video_description"}
        self.assertEqual(cell(add(row))["state"], "limited")
        row = saved()
        row["input_delivery"] = [{"platform": "youtube", "input": n, "products": {
            "post": {"state": s, "evidence_items": int(s == "observed")}}}
            for n, s in enumerate(("observed", "failed"), 1)]
        self.assertEqual(cell(add(row))["state"], "limited")

class LimitedPublicSamples(unittest.TestCase):
    def test_old_observed_record_rechecked_against_product_warnings(self):
        from yichen_research.core.delivery import delivery_report
        from yichen_research.cli import _item_from_dict
        for action, product, reason in [("profile","account_posts","photo_posts_only"),
                                        ("search","search_posts","feed_only"),
                                        ("search","search_posts","exact_topic_only"),
                                        ("comments","comments","public_comment_sample")]:
            with self.subTest(product=product, reason=reason):
                data = saved()
                if product == "comments":
                    data["items"][0].update(item_type="comment")
                data.update(action=action, status="partial", warnings=[reason, "private"])
                evidence = {product: {"state":"observed","evidence_items":1}}
                data.update(input_delivery=[dict(input=1, platform="youtube", products=evidence)],
                            product_delivery={"youtube":evidence})
                last = cell(add(data), k=product)["last"]
                self.assertEqual((last["state"], last["evidence_items"]), ("limited",1))
                self.assertEqual(last["reasons"], [reason])
                result = delivery_report([product], [_item_from_dict(data["items"][0])],
                                         action=action,warnings=[reason])
                self.assertEqual(result[product]["state"], "limited")
