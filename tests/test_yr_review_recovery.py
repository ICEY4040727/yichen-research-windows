"""Public CLI regressions for changed free coverage, accepted jobs and replay accounting."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from yichen_research.cli import main
from yichen_research.core.interface import NormalizedItem, ResearchEnvelope
from yichen_research.core.normalize import extract_metrics, render_envelope_markdown
from yichen_research.core.registry import default_registry
from yichen_research.providers.social_sba.adapter import SocialBatchProvider
from yichen_research.providers.social_sba.client import SocialBatchClient
from yichen_research.providers.social_sba.receipts import ReceiptStore

A, B = ("https://www.tiktok.com/@fixture/video/710659431229245367" + n for n in ("1", "2"))


class RoutingWire:
    """Simulate the HTTP interface, including 202 with a null detail list."""
    def __init__(self):
        self.mode = "timeout"
        self.calls = []
        self.submits = []
        self.replay = False
        self.accepted = []
        self.polls = 0
        self.post_header = {}
        self.poison_body = False

    def complete(self):
        rows = [{"status": "completed", "platform": "tiktok", "target": link, "id": str(i),
                 "result": {"comments": [{"id": str(i), "text": "fixture", "replies_count": i}]}}
                for i, link in enumerate(self.accepted)]
        return {"batch": {"status": "completed", "action": "comments", "id": "bat_review",
                          "total": len(rows), "charged_credits": 35 * len(rows), "charged_usd": .0035 * len(rows)},
                "items": rows, "_idempotent_replayed": self.poison_body}

    def __call__(self, method, url, headers, body, timeout):
        path = urlsplit(url).path
        self.calls.append(path)
        args = json.loads(body) if body else {}
        response_headers = {}
        if path == "/v1/status":
            payload = {"platforms": [{"platform": "tiktok", "actions": ["comments", "search"]}]}
        elif path == "/v1/quote":
            targets = args.get("urls") or args["queries"]
            n = len(targets)
            payload = {"action": args["action"], "total_items": n, "valid_items": n, "invalid_items": 0,
                       "items": [{"platform": "tiktok", "valid": True} for _ in targets],
                       "estimated_total_credits": 35*n, "reserved_total_credits": 35*n}
        elif path in {"/v1/comments", "/v1/search"}:
            self.accepted = args.get("urls") or args["queries"]
            self.submits.append((self.accepted, headers["Idempotency-Key"]))
            if self.mode == "timeout":
                raise TimeoutError("submit interrupted")
            response_headers = dict(self.post_header)
            if self.replay:
                response_headers["iDeMpOtEnT-RePlAyEd"] = "true"
            if self.mode != "sync":
                return 202, response_headers, json.dumps({
                    "batch": {"status": "queued", "action": "comments", "id": "bat_review",
                              "total": len(self.accepted), "queued": len(self.accepted)},
                    "items": None}).encode()
            payload = self.complete()
        elif path == "/v1/batches/bat_review":
            self.polls += 1
            if self.mode == "poll_error":
                raise OSError("poll interrupted")
            if self.mode == "processing" and self.polls == 1:
                payload = {"batch": {"status": "processing", "id": "bat_review"}, "items": None}
            else:
                payload = self.complete()
        else:
            raise AssertionError(path)
        return 200, response_headers, json.dumps(payload).encode()


class RoutingRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.wire = RoutingWire()
        self.free_calls = 0
        self.failures = [A, B]
        for p in (patch.dict(os.environ, {"SOCIALBATCH_API_KEY": "isolated-account-marker",
                                           "YICHEN_RESEARCH_STATE_DIR": tmp.name}, clear=True),
                  patch("yichen_research.cli._autoload_dotenv"),
                  patch("yichen_research.cli.default_registry", self.registry),
                  patch("yichen_research.providers.social_sba.client.time.sleep")):
            p.start()
            self.addCleanup(p.stop)

    def registry(self, **kwargs):
        reg = default_registry(**kwargs)
        reg.get("social_sba").client._transport = self.wire
        tiered = reg.get("social")
        tiered.official.can_handle = lambda *args, **kwargs: False
        tiered.free.fetch = self.free
        tiered.free.search = lambda queries, **opts: self.free("search", queries)
        return reg

    def free(self, action, targets, **opts):
        self.free_calls += 1
        errors, items = [], []
        for t in targets:
            if t in self.failures:
                err = {"code": "unavailable", "platform": "tiktok"}
                err.update({"query": t.split(":", 1)[1]} if action == "search" else {"target": t})
                errors.append(err)
            else:
                items.append(NormalizedItem("social", "social_free", "tiktok", "comment", t, text="public"))
        return ResearchEnvelope("social_free", "social", action, "partial" if items else "failed",
                                items=items, errors=errors, billing={"charged_credits": 0})

    def cli(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = main(list(argv))
        return rc, json.loads(out.getvalue())

    def comments(self, *extra):
        return self.cli("comments", A, B, "--max-credits", "70", *extra)

    def test_explicit_zero_does_not_escalate_to_paid(self):
        def empty(action, targets, **opts):
            return ResearchEnvelope("social_free", "social", action, "failed",
                                    errors=[{"platform": "facebook", "target": targets[0],
                                             "code": "public_comments_empty"}])
        self.free = empty
        self.wire.mode = "sync"
        self.cli("comments", "https://www.facebook.com/fixture/posts/123456789", "--max-credits", "90")
        self.assertFalse(self.wire.submits)
        self.assertNotIn("/v1/quote", self.wire.calls)

    def test_unreadable_cursor_checked_before_submit(self):
        cursor = self.directory / "seen.json"
        cursor.write_text("{broken")
        self.wire.mode = "sync"
        rc, _ = self.cli("comments", A, "--max-credits", "35", "--state-file", str(cursor), "--stream", "demo")
        self.assertEqual(rc, 2)
        self.assertEqual(self.wire.submits, [])
        self.assertEqual(cursor.read_text(), "{broken")

    def test_cursor_write_failure_retries_original_batch_only(self):
        cursor = self.directory / "seen.json"
        args = ("comments", A, "--max-credits", "35", "--state-file", str(cursor), "--stream", "demo")
        self.wire.mode = "sync"
        with patch("yichen_research.core.state.IncrementalCursorStore._save", side_effect=OSError("unwritable")):
            self.assertEqual(self.cli(*args)[0], 2)
        self.assertEqual(len(self.wire.submits), 1)
        self.assertFalse(cursor.exists())
        rc, delivered = self.cli(*args)
        self.assertEqual(len(self.wire.submits), 1)
        self.assertEqual(self.wire.polls, 1)
        self.assertEqual(rc, 0)
        self.assertEqual(len(delivered["items"]), 1)
        self.assertTrue(cursor.exists())

    def test_output_error_does_not_commit_cursor_or_release_receipt(self):
        cursor = self.directory / "seen.json"
        args = ("comments", A, "--max-credits", "35", "--state-file", str(cursor), "--stream", "demo")
        self.wire.mode = "sync"
        with patch("yichen_research.cli._emit", side_effect=[OSError("write interrupted"), None]):
            self.assertEqual(main(list(args)), 2)
        self.assertFalse(cursor.exists())
        rc, delivered = self.cli(*args)
        self.assertEqual((rc, len(delivered["items"]), len(self.wire.submits)), (0, 1, 1))

    def test_aggregate_does_not_load_credentials(self):
        doc = self.directory / "empty.json"
        doc.write_text('{"items":[]}')
        with patch("yichen_research.cli._autoload_dotenv") as load:
            self.assertEqual(self.cli("aggregate", str(doc))[0], 0)
            load.assert_not_called()

    def test_double_failure_timeout_then_only_a_fails_no_second_submission(self):
        self.assertEqual(self.comments()[0], 2)
        self.assertEqual(self.wire.submits[0][0], [A, B])
        self.failures = [A]
        self.wire.mode = "sync"
        rc, result = self.comments()
        self.assertEqual([len(t) * 35 for t, key in self.wire.submits], [70])
        self.assertEqual((rc, self.free_calls), (2, 1))
        self.assertEqual(result["billing"]["settlement"], "unknown")
        self.assertEqual(result["errors"][0]["code"], "submission_unconfirmed")
        self.assertEqual(self.wire.calls, ["/v1/status", "/v1/quote", "/v1/comments"])

    def test_changed_subset_and_budget_and_no_wait_do_not_escape_uncertain_request(self):
        self.failures = [B]
        self.comments("--no-wait")
        self.failures = [A]
        self.cli("comments", A, B, "--max-credits", "100")
        self.assertEqual((self.free_calls, len(self.wire.submits)), (1, 1))
        self.assertEqual(self.wire.submits[0][0], [B])
        # The original receipt must not replace the actual subset's lock.
        self.cli("--tier", "sba", "comments", B, "--max-credits", "35")
        self.assertEqual(len(self.wire.submits), 1)
        for path in self.directory.iterdir():
            for raw in (A, B, "isolated-account-marker"):
                self.assertNotIn(raw.encode(), path.read_bytes())

    def test_search_reconciles_before_free_even_when_all_now_public(self):
        self.failures = ["tiktok:sample-one", "tiktok:sample-two"]
        args = ("search", "--query", self.failures[0], "--query", self.failures[1], "--max-credits", "70")
        self.cli(*args)
        self.failures = []
        rc, result = self.cli(*args)
        self.assertEqual((rc, self.free_calls, len(self.wire.submits)), (2, 1, 1))
        self.assertEqual(result["billing"]["settlement"], "unknown")

    def test_mixed_known_receipt_reads_only_pending_batch_then_releases_all_aliases(self):
        self.wire.mode = "queued"
        self.failures = [A]
        _, original = self.comments("--no-wait")
        self.assertEqual(original["billing"]["settlement"], "pending")
        self.failures = [B]
        rc, result = self.comments()
        self.assertEqual((rc, self.free_calls, len(self.wire.submits)), (0, 1, 1))
        self.assertEqual(self.wire.calls[-1], "/v1/batches/bat_review")
        self.assertEqual(result["billing"]["charged_credits"], 35)
        self.assertEqual(result["billing"]["new_charged_credits"], 0)
        self.assertIn("resumed_paid_batch", result["warnings"])
        self.assertEqual(result["items"][0]["canonical_url"], A)
        self.comments()
        self.assertEqual([s[0] for s in self.wire.submits], [[A], [B]])

    def test_202_null_items_processing_then_completed_replies_count(self):
        self.wire.mode = "processing"
        rc, data = self.comments()
        self.assertEqual((rc, data["status"], self.wire.polls), (0, "completed", 2))
        self.assertEqual([x["metrics"]["comments"] for x in data["items"]], [0, 1])
        self.assertEqual(data["billing"]["charged_credits"], 70)
        self.assertEqual(data["billing"]["new_charged_credits"], 70)
        self.assertFalse(data["billing"]["idempotent_replayed"])

    def test_full_pending_resume_is_complete_and_cannot_submit_again(self):
        self.wire.mode = "queued"
        self.comments("--no-wait")
        self.failures = []
        rc, data = self.comments()
        self.assertEqual((rc, data["status"], len(data["items"])), (0, "completed", 2))
        self.assertTrue(data["billing"]["batch_lookup"])
        self.assertEqual(data["billing"]["new_charged_credits"], 0)
        self.assertEqual((self.free_calls, len(self.wire.submits)), (1, 1))

    def test_atomic_reserve_rechecks_original_after_concurrent_free_attempts(self):
        first = ReceiptStore(self.directory, "fixture")
        second = ReceiptStore(self.directory, "fixture")
        scope = first.fingerprint("comments", [A, B], {"limit": 20})
        self.assertIsNone(first.lookup(scope))
        self.assertIsNone(second.lookup(scope))
        op, _, created = first.reserve("comments", [B], {"limit": 20}, original=scope)
        self.assertTrue(created)
        self.assertEqual(second.reserve("comments", [A], {"limit": 20}, original=scope), (op, None, False))
        first.acknowledge(op, "bat_review")
        self.assertEqual(second.lookup(scope), (op, "bat_review"))
        self.assertEqual(second.reserve("comments", [B], {"limit": 20}), (op, "bat_review", False))
        second.resolve(batch_id="bat_review")
        self.assertIsNone(first.lookup(scope))
        self.assertIsNone(first.lookup(first.fingerprint("comments", [B], {"limit": 20})))

    def test_replies_count_alias_preserves_zero_null_and_existing_precedence(self):
        for raw, expected in (({"replies_count": 0}, 0), ({"replies_count": "2"}, 2),
                              ({"reply_count": 1, "replies_count": 3}, 1), ({}, None)):
            self.assertEqual(extract_metrics(raw)[0]["comments"], expected)

    def test_replay_header_survives_new_post_poll_and_merge(self):
        self.wire.mode = "queued"
        self.wire.replay = True
        rc, data = self.comments("--idempotency-key", "same-request")
        self.assertEqual((rc, data["status"]), (0, "completed"))
        self.assertTrue(data["billing"]["idempotent_replayed"])
        self.assertEqual(data["billing"]["charged_credits"], 70)
        self.assertEqual(data["billing"]["new_charged_credits"], 0)
        self.assertEqual(data["billing"]["new_charged_usd"], 0)
        self.assertEqual(self.wire.submits[0][1], "same-request")

    def test_sync_replay_markdown_lookup_and_aggregate_keep_charge_meaning(self):
        self.wire.mode = "sync"
        self.wire.post_header = {"Idempotent-Replayed": "1", "X-Internal": "private_marker"}
        provider = SocialBatchProvider(api_key="fixture", transport=self.wire)
        env = provider.fetch("comments", [A], max_credits=35)
        self.assertEqual(env.billing.get("new_charged_credits"), 0)
        self.assertTrue(env.to_public_dict()["billing"]["idempotent_replayed"])
        self.assertIn("replay", render_envelope_markdown(env).lower())
        self.assertNotIn("private_marker", str(env.to_dict()))
        saved = self.directory / "saved.json"
        saved.write_text(json.dumps(env.to_public_dict()))
        rc, brief = self.cli("aggregate", str(saved))
        self.assertEqual((rc, brief["source"]["billing"]["new_charged_credits"]), (0, 0))
        self.assertTrue(brief["source"]["billing"]["idempotent_replayed"])
        reread = provider.fetch_batch("bat_review")
        self.assertEqual(reread.billing["new_charged_credits"], 0)
        self.assertEqual(reread.billing["charged_credits"], 35)

    def test_json_body_cannot_forge_replay_header(self):
        self.wire.mode = "sync"
        self.wire.poison_body = True
        self.wire.post_header = {"Idempotent-Replayed": "false"}
        _, data = self.comments()
        self.assertIs(data["billing"].get("idempotent_replayed"), False)
        self.assertEqual(data["billing"].get("new_charged_credits"), 70)

    def test_missing_dollar_charge_is_not_reported_as_zero(self):
        self.wire.mode = "sync"
        response = self.wire.complete

        def without_usd():
            data = response()
            data["batch"].pop("charged_usd")
            return data

        self.wire.complete = without_usd
        _, data = self.comments()
        self.assertNotIn("charged_usd", data["billing"])
        self.assertNotIn("new_charged_usd", data["billing"])
        self.assertEqual(data["billing"]["new_charged_credits"], 70)

    def test_null_does_not_make_completed_or_malformed_job_valid(self):
        for items in (None, "broken", {}):
            def wire(*args):
                return 200, {}, json.dumps({"batch": {"id": "bat_review", "status": "completed"},
                                            "items": items}).encode()
            client = SocialBatchClient(api_key="fixture", transport=wire)
            with self.assertRaisesRegex(RuntimeError, "Invalid batch"):
                client.get_batch("bat_review")
