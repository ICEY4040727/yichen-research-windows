"""Reduced public examples for the installed Skill. No account or network."""
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from io import StringIO
import json
import os
import unittest
from unittest.mock import patch, Mock

from yichen_research import cli, gap_quote
from yichen_research.core.interface import QuoteResult, ResearchEnvelope
from yichen_research.gap_merge import merge_gaps
from yichen_research.core.normalize import render_envelope_markdown
from yichen_research.gap_review import Review
from yichen_research.providers.social_free import SocialFreeProvider
from yichen_research.providers.social_free.http_utils import HttpResponse
from yichen_research.providers.social_sba.adapter import SocialBatchProvider
from yichen_research.providers.social_sba.client import SocialBatchError

VIDEO = "https://www.tiktok.com/@crumbl/video/7711421287968673037"
ARGS = ["posts", VIDEO, "--include-transcript"]
FLAG = "--transcript-budget-credits"


def estimate(budget=None):
    row = dict(valid=True, platform="tiktok", input=VIDEO, canonical=VIDEO, estimated_credits=60)
    if budget:
        row["max_credits_paid_tier"] = budget
    raw = dict(action="post", total_items=1, valid_items=1, invalid_items=0, duplicate_items=0,
               items=[row], estimated_total_credits=60, reserved_total_credits=60, estimate_is_minimum=True,
               unexpanded_links=0, max_total_credits_paid_tier=budget, max_total_credits_free_tier=280,
               transcript_pricing=dict(paid_tier_max_minutes_per_item=None,
                   paid_billing_mode="capped" if budget else "metered", transcript_budget_credits=budget,
                   default_transcription_credits=3000 if budget else None, speech_to_text_per_minute_credits=50))
    return QuoteResult("social_sba", "post", 1, 1, 0, estimated_credits=60, reserved_credits=60, items=[row], raw=raw)


class Promotion(unittest.TestCase):
    def setUp(self):
        self.parse = cli.build_parser().parse_args
        self.plan = Review(self.parse(ARGS)).selector([1])

    def test_uncapped_quote_is_informational(self):
        q = estimate()
        with patch.object(SocialBatchProvider, "checked_quote", return_value=q):
            result = gap_quote.quote_gaps(self.parse(ARGS + ["--quote-gaps", self.plan]))
        self.assertEqual(result["status"], "needs_transcript_budget")
        self.assertEqual(result["quote"]["transcript_pricing"]["speech_to_text_per_minute_credits"], 50)
        self.assertNotIn("confirmation", result)
        self.assertNotIn("ceiling_credits", result)
        self.assertFalse(result["submitted"])
        self.assertEqual(result["charged_credits"], 0)
        with self.assertRaises(SocialBatchError) as blocked:
            SocialBatchProvider.quote_ceiling(q, {"include_transcript": True})
        self.assertEqual(blocked.exception.code, "transcript_budget_required")

    def test_budget_added_to_existing_review_is_bound_before_lookup(self):
        with patch.object(SocialBatchProvider, "checked_quote", return_value=estimate(6135)):
            result = gap_quote.quote_gaps(self.parse(ARGS + ["--quote-gaps", self.plan, FLAG, "6135"]))
        self.assertEqual(result["ceiling_credits"], 6135)
        auth = result["confirmation"]
        for flags in ([], [FLAG, "6136"], [FLAG, "6134"]):
            provider = Mock()
            with self.assertRaises(ValueError):
                gap_quote.fill_gaps(self.parse(ARGS + ["--fill-gaps", auth, *flags, "--max-credits", "6135"]), provider)
            self.assertFalse(provider.mock_calls)
        # A matching budget makes it to the credential check. No key is read or sent.
        with self.assertRaises(SocialBatchError) as exc:
            gap_quote.fill_gaps(self.parse(ARGS + ["--fill-gaps", auth, FLAG, "6135", "--max-credits", "6135"]),
                                SocialBatchProvider(api_key=""))
        self.assertEqual(exc.exception.code, "missing_api_key")

    def test_budget_and_subset_survive_fill_and_offline_merge(self):
        inputs = ["posts", "https://youtu.be/dQw4w9WgXcQ", VIDEO, "--include-transcript"]
        plan = Review(self.parse(inputs)).selector([1, 2])
        q = estimate(6135)
        def checked(provider, action, targets, params):
            provider.client.guarded_orders = True
            self.assertEqual(targets, [VIDEO])
            return q

        with patch.object(SocialBatchProvider, "checked_quote", checked):
            quote = gap_quote.quote_gaps(self.parse(
                inputs + ["--quote-gaps", plan, "--inputs", "2", FLAG, "6135"]))
        provider = Mock()
        provider.client.base_url = gap_quote.DEFAULT_BASE_URL
        provider.client.guarded_orders = True
        provider._receipts.return_value = None
        provider.auto_receipt.return_value = (None, None)
        provider.fetch.return_value = ResearchEnvelope("social_sba", "social", "post", "completed",
                                                      batch_id="offline-only")
        args = self.parse(inputs + ["--fill-gaps", quote["confirmation"], FLAG, "6135", "--max-credits", "6200"])
        result = gap_quote.fill_gaps(args, provider)
        sent = provider.fetch.call_args
        self.assertEqual(sent.args, ("post", [VIDEO]))
        self.assertEqual(sent.kwargs["max_credits"], 6200)
        self.assertEqual(sent.kwargs["transcript_budget_credits"], 6135)
        sent.kwargs["_review_quote"](q, 6135)
        self.assertEqual(result.coverage["supplement_plan"], plan)
        self.assertEqual(result.coverage["supplement_inputs"], [2])
        item = dict(item_type="post", platform="tiktok", canonical_url=VIDEO)
        free = dict(action="post", count=1, items=[dict(item, title="original")], follow_up=dict(plan=plan))
        paid = dict(action="post", count=1, items=[dict(item, transcript="example")],
                    status="completed", batch_id=result.batch_id, billing=dict(charged_credits=60),
                    **result.coverage)
        merged = merge_gaps(free, paid)
        self.assertEqual(merged["count"], 1)
        self.assertEqual(merged["items"][0]["title"], "original")
        self.assertEqual(merged["items"][0]["transcript"], "example")

    def test_changed_budget_or_target_never_reuses_capped_plan(self):
        plan = Review(self.parse(ARGS + [FLAG, "800"])).selector([1])
        with patch.object(SocialBatchProvider, "checked_quote") as quote:
            for flags in ([], [FLAG,"801"]):
                with self.assertRaises(ValueError):
                    gap_quote.quote_gaps(self.parse(ARGS + ["--quote-gaps",plan,*flags]))
            with self.assertRaises(ValueError):
                gap_quote.quote_gaps(self.parse(["posts", VIDEO[:-1]+"8", "--include-transcript",
                                                 "--quote-gaps",self.plan,FLAG,"6135"]))
            quote.assert_not_called()

    def test_tinyfish_key_and_sharing_do_not_authorize_wallet(self):
        with patch.dict(os.environ, {"TINYFISH_API_KEY": "offline-placeholder"}, clear=True):
            wire = Mock(return_value=HttpResponse(200,"",{},b'{"results":[]}'))
            provider = SocialFreeProvider(wire)
            for consent in (None, False, 1, "false"):
                with self.assertRaisesRegex(ValueError, "TinyFish"):
                    provider.search(["x:Moon"], free_source="tinyfish", accept_tinyfish_charges=consent)
            wire.assert_not_called()
            with redirect_stdout(StringIO()) as buf:
                self.assertEqual(cli.main(["--tier","free","search","--query","x:Moon","--free-source","tinyfish"]),2)
            self.assertIn("accept-tinyfish-charges",json.loads(buf.getvalue())["error"])
            result = provider.search(["x:Moon"], free_source="tinyfish", accept_tinyfish_charges=True)
            wire.assert_called_once()
            self.assertNotIn("charged_usd",result.billing)
            self.assertEqual(result.to_public_dict()["third_party_billing"]["status"], "unknown")
            self.assertIn("TinyFish",render_envelope_markdown(result))

    def test_unconfirmed_metered_limit_still_requires_explicit_input(self):
        q = estimate()
        q.raw["max_total_credits_paid_tier"] = 1000
        self.assertEqual(q.to_public_dict()["status"], "needs_transcript_budget")
        with self.assertRaises(SocialBatchError) as blocked:
            SocialBatchProvider.quote_ceiling(q, {"include_transcript": True})
        self.assertEqual(blocked.exception.code, "transcript_budget_required")

    def test_consent_applies_to_one_cli_query_only(self):
        consent = "--accept-tinyfish-charges"
        cmd = ["search", "--query", "reddit:Moon", "--free-source", "tinyfish"]
        with patch.dict(os.environ, {"TINYFISH_API_KEY": "offline-placeholder"}, clear=True):
            registry = cli.default_registry(include_local=False)
            wire = Mock(return_value=HttpResponse(200, "", {}, json.dumps({"results": [
                {"url": "https://www.reddit.com/r/space/comments/ab1234/moon/",
                 "title": "Moon orbit", "snippet": "Moon orbit candidate"}]}).encode()))
            registry.get("social_free").transport = wire
            with patch.object(cli, "default_registry", return_value=registry):
                with redirect_stderr(StringIO()), redirect_stdout(StringIO()):
                    for tier, flags in (("auto", [consent]), ("free", [consent, "--query", "reddit:Moon"]),
                                        ("free", [consent, "--read-limit", "11"])):
                        self.assertEqual(cli.main(["--tier", tier, *cmd, *flags]), 2)
                    with self.assertRaises(SystemExit):
                        self.parse(["--tier", "free", *cmd, "--accept"])
                wire.assert_not_called()
                with redirect_stdout(StringIO()) as buf:
                    self.assertEqual(cli.main(["--tier", "free", *cmd, consent]), 0, buf.getvalue())
                wire.assert_called_once()
                result = json.loads(buf.getvalue())
                self.assertEqual(result["count"], 1)
                self.assertEqual(result["third_party_billing"]["status"], "unknown")

    def test_published_examples_and_skill_match_billing_rules(self):
        root = Path(__file__).resolve().parents[1]
        for path in ("README.md", "README.zh-CN.md", "skills/yichen-research/SKILL.md"):
            doc = (root / path).read_text(encoding="utf-8")
            self.assertNotRegex(doc, r"--max-credits +[0-9]|没有对应付费路径|保留默认额度")
            for term in ("needs_transcript_budget", "--accept-tinyfish-charges", "--plan",
                         "--platform-only comments", "matrix --live --rates"):
                self.assertIn(term, doc, (path, term))

    def test_receipts_keep_per_video_limits_separate(self):
        provider = SocialBatchProvider(api_key="")
        def names(amount):
            params = dict(include_transcript=True, transcript_budget_credits=amount)
            return set(provider.purchase_names("post", [VIDEO], params, expected="a" * 32))
        self.assertTrue(names(6135) and names(6136))
        self.assertTrue(names(6135).isdisjoint(names(6136)))
        self.assertIn(provider.request_identity("post", [VIDEO], dict(
            include_transcript=True, transcript_budget_credits=6135)), names(6135))

    def test_x_gives_safe_next_step(self):
        with patch.dict(os.environ, {}, clear=True):
            out = SocialFreeProvider(Mock(side_effect=AssertionError)).search(["x:OpenAI"], platform_only=True)
        self.assertFalse(out.items)
        message = out.to_public_dict()["errors"][0]["message"]
        self.assertIn("--plan", message)
        self.assertIn("当前来源设置限制了 X 关键词搜索", message)
        self.assertNotIn("未获辅助来源授权", message)
