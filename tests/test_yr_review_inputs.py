"""Offline examples with deliberately synthetic markers and anonymous references."""
import csv
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from yichen_research.cli import main
from yichen_research.cli import _autoload_dotenv as read_fixture_env
from yichen_research.providers.social_sba.client import SocialBatchClient
from test_yr_growth_comments import URLS, export, run
from test_yr_growth_mcp import GROUP, LINKS, Wire, quote


class AnonymousEvidenceTests(unittest.TestCase):
    def test_sb_credential_variants_never_enter_summary_or_evidence_csv(self):
        markers = ["sb_oat_offline123", "sb_ort_offline456", "这是sb_live_offline789末尾",
                   "中文sb_oac_offline123", "job_offline987", "订单bat_offline123结束",
                   "看sb_oat_offline111", "中文SB_ORT_offline222", "备注sb_test_offline333",
                   "中文sb_\u200blive_offline444"]
        rows = [{"text": t, "comment_id": str(i)} for i, t in enumerate(markers)]
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "safe.csv"
            rc, data = run("analyze", "-", "--evidence-csv", str(target),
                           stdin=export(*rows, {"comment_id": "100", "text": "regular words"}))
            self.assertEqual((rc, data["unique_comments"]), (0, 1))
            self.assertEqual(data["excluded"], {"sensitive_text": len(markers)})
            self.assertNotIn("offline", str(data))
            self.assertNotIn("offline", target.read_text())

    def test_anonymous_refs_dates_and_source_rows_do_not_collapse_blank_ids(self):
        text = ("status,comment_id,post_url,published_at,reference,text\n"
                f"completed,,{URLS[0]},2026-01-01,C01,Same\n"
                f"completed,,{URLS[0]},2026-01-01,C02,Same\n"
                f"completed,,{URLS[0]},2026-01-01,C01,Same\n"
                f"completed,,{URLS[1]},2026-01-01,,Same\n"
                f"completed,,{URLS[1]},2026-01-02,,Same\n"
                f"completed,,{URLS[0]},2026-01-02,,Same\n"
                f"completed,,{URLS[1]},2026-01-02,,Same\n"
                f"completed,,{URLS[1]},,,Same\n"
                f"completed,,{URLS[1]},,,Same\n")
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "evidence.csv"
            rc, report = run("analyze", "-", "--evidence-csv", str(target), stdin=text)
            self.assertEqual((rc, report["unique_comments"], report["duplicate_rows"]), (0, 7, 2))
            self.assertEqual(report["without_comment_id"], 7)
            self.assertEqual(report["evidence"][0]["refs"], ["F1:R2", "F1:R4"])
            self.assertEqual(report["evidence"][1]["reference"], "C02")
            self.assertIn("reference", report["ai_prompt"]["zh"])
            self.assertIn("reference", report["ai_prompt"]["en"])
            rows = list(csv.DictReader(io.StringIO(target.read_text(encoding="utf-8-sig"))))
            self.assertEqual(rows[0]["reference"], "C01")

    def test_reference_only_citations_no_fake_video_no_formula_or_token(self):
        text = ("status,comment_id,reference,text\ncompleted,,S-01,anonymous\n"
                "completed,,S-02,anonymous\nfailed,,S-03,discard\n"
                "completed,,=1+1,example\ncompleted,,注sb_oat_offline000,drop\n")
        rc, report = run("analyze", "-", stdin=text)
        self.assertEqual(rc, 0)
        self.assertEqual(report["videos_with_comments"], 0)
        self.assertEqual([x.get("reference") for x in report["evidence"]], ["S-01", "S-02", "'=1+1"])
        self.assertTrue(all(x["post_url"] is None for x in report["evidence"]))
        self.assertNotIn("offline000", str(report))

    def test_same_anonymous_label_across_dates_and_videos_does_not_hide_evidence(self):
        text = ("status,comment_id,post_url,date,reference,text\n"
                f"completed,,{URLS[0]},2026-01-01,R01,Same\n"
                f"completed,,{URLS[0]},2026-01-02,R01,Same\n"
                f"completed,,{URLS[1]},2026-01-01,R01,Same\n")
        rc, report = run("analyze", "-", stdin=text)
        self.assertEqual((rc, report["unique_comments"], report["videos_with_comments"]), (0, 3, 2))

    def test_source_row_identity_survives_the_same_file_supplied_twice(self):
        text = ("status,comment_id,post_url,text\n"
                f"completed,,{URLS[0]},Same\ncompleted,,{URLS[0]},Same\n")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "detail.csv"
            path.write_text(text, encoding="utf-8")
            rc, report = run("analyze", str(path), str(path))
        self.assertEqual((rc, report["unique_comments"], report["duplicate_rows"]), (0, 2, 2))
        self.assertEqual(report["evidence"][1]["refs"], ["F1:R3", "F2:R3"])


class QuoteEntryTests(unittest.TestCase):
    def setUp(self):
        self.wire = Wire()
        init = SocialBatchClient.__init__

        def inject(client, *args, **kwargs):
            kwargs["transport"] = self.wire
            init(client, *args, **kwargs)

        for p in (patch.object(SocialBatchClient, "__init__", inject),
                  patch.dict(os.environ, {"SOCIALBATCH_BASE_URL": "https://elsewhere.invalid"}, clear=True),
                  patch("yichen_research.cli._autoload_dotenv", side_effect=AssertionError("dotenv"))):
            p.start()
            self.addCleanup(p.stop)

    def cli(self, *args, stdin=None):
        output = io.StringIO()
        with redirect_stdout(output), patch("sys.stdin", io.StringIO(json.dumps(stdin))):
            try:
                rc = main(["tiktok-comments", "quote", *args, *GROUP])
            except SystemExit as exc:
                return exc.code, {}
        self.assertNotIn("private_", output.getvalue())
        return rc, json.loads(output.getvalue())

    def test_cli_uses_direct_keyless_rest_even_with_ambient_credential(self):
        for key in ("", "private_fixture"):
            os.environ["SOCIALBATCH_API_KEY"] = key
            self.wire.calls.clear()
            rc, data = self.cli()
            self.assertEqual((rc, self.wire.paths), (0, ["/v1/quote"]))
            self.assertEqual(data["source"], "POST /v1/quote")

    def test_explicit_mcp_needs_environment_key_before_any_network(self):
        rc, data = self.cli("--mcp")
        self.assertEqual((rc, data.get("code")), (2, "missing_api_key"))
        self.assertEqual(self.wire.paths, [])

    def test_native_authenticated_result_import_stays_offline(self):
        rc, data = self.cli("--mcp-result", "-", stdin={"structuredContent":quote(LINKS[3:])})
        self.assertEqual((rc, data["source"], self.wire.paths), (0, "batch_quote (import)", []))
        self.assertEqual(self.cli("--mcp-result", "")[0], 2)
        self.assertFalse(self.wire.paths)

    def test_embedded_cli_does_not_reuse_a_previous_commands_dotenv_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fixture.env"
            path.write_text("SOCIALBATCH_API_KEY=private_fixture\n")
            with patch("yichen_research.cli._autoload_dotenv", lambda: read_fixture_env(path)), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(main(["matrix"]), 0)
            rc, data = self.cli("--mcp")
            self.assertEqual((rc, data.get("code"), self.wire.paths), (2, "missing_api_key", []))

    def test_ordinary_command_can_use_its_own_dotenv_without_exporting_it(self):
        from yichen_research.core.registry import default_registry

        def registry(**kwargs):
            result = default_registry(**kwargs)
            self.assertTrue(result.get("social_sba").client.has_api_key)
            self.assertNotIn("SOCIALBATCH_API_KEY", os.environ)
            result.get("social_sba").client._transport = self.wire
            return result

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fixture.env"
            path.write_text("SOCIALBATCH_API_KEY=private_fixture\n")
            with patch("yichen_research.cli._autoload_dotenv", lambda: read_fixture_env(path)), \
                    patch("yichen_research.cli.default_registry", registry), redirect_stdout(io.StringIO()):
                rc = main(["--base-url", "https://socialbatchapi.com", "quote",
                           "--action", "comments", "--target", LINKS[0], "--limit", "20"])
                self.assertEqual(rc, 0)
            self.assertEqual(self.wire.paths, ["/v1/quote"])

    def test_mcp_redirect_never_follows_or_falls_through_to_another_transport(self):
        os.environ["SOCIALBATCH_API_KEY"] = "private_fixture"
        attempts = []

        def redirect(method, url, headers, body, timeout):
            attempts.append(url)
            self.assertEqual(headers.get("Authorization"), "Bearer private_fixture")
            self.assertNotIn(b"private_fixture", body)
            return 307, {"Location": "https://elsewhere.invalid/mcp"}, b""

        self.wire = redirect
        self.assertEqual(self.cli("--mcp")[0], 2)
        self.assertEqual(attempts, ["https://socialbatchapi.com/mcp"])

    def test_tiktok_replay_keeps_stable_key_and_shows_no_new_charge(self):
        wire = self.wire

        def replay(method, url, headers, body, timeout):
            status, resp, data = wire(method, url, headers, body, timeout)
            if wire.paths.count("/v1/comments") == 2 and url.endswith("/v1/comments"):
                resp["Idempotent-Replayed"] = "true"
            return status, resp, data

        self.wire = replay
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "YICHEN_RESEARCH_STATE_DIR": tmp, "SOCIALBATCH_API_KEY": "private_fixture"}), \
                patch("yichen_research.providers.social_sba.client.time.sleep"):
            for is_replay in (False, True):
                rc, offer = self.cli()
                self.assertEqual(rc, 0)
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = main(["tiktok-comments", "fetch", "--confirm", offer["confirmation_code"],
                               "--max-credits", "3", *GROUP])
                self.assertNotIn("private_", buf.getvalue())
                result = json.loads(buf.getvalue())
                self.assertEqual((rc, result.get("charged_credits")), (0, 3))
                self.assertIs(result.get("idempotent_replayed"), is_replay)
                self.assertEqual(result["new_charged_credits"], 0 if is_replay else 3)
        keys = [key for path, body, key in wire.calls if path == "/v1/comments"]
        self.assertEqual(len(keys), 2)
        self.assertTrue(keys[0] and keys[0] == keys[1])
