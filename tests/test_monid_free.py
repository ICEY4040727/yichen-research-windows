"""No CLI, network or real credentials are needed for these tests."""
from contextlib import redirect_stdout
from io import StringIO
import json
import unittest
from unittest.mock import patch, Mock

from yichen_research.cli import main
from yichen_research.providers.social_free import monid
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.discovery import PublicSourceError


def video(ident):
    return dict(url="https://www.youtube.com/watch?v=" + ident, title="coffee", id=ident)


class MonidFree(unittest.TestCase):
    def setUp(self):
        binary = patch.object(monid, "resolve_binary", return_value="monid")
        binary.start()
        self.addCleanup(binary.stop)
        self.calls = []
        self.price = dict(type="PER_CALL", amount=dict(value=0, currency="USD"))
        self.output = {"videos": [video("abcdefghijk"), video("12345678901")]}
        self.provider = SocialFreeProvider(cmd_runner=self.cli)
        self.provider.free_source = "monid"

    def cli(self, args, timeout):
        self.calls.append(args)
        self.assertEqual(args[2:5], ["-p", "sft", "-e"])
        response = dict(method="POST", provider="sft", endpoint=args[5], price=self.price)
        if args[1] == "run":
            response.update(status="COMPLETED", output=self.output, billing={"reportedCost": {"value": 0}},
                            providerResponse={"httpStatus": 200})
        return 0, json.dumps(response), ""

    def test_stop_entire_task_on_unknown_or_nonzero_bill(self):
        for direct in (True, False):
            for cost, code in ((1, "monid_nonzero_cost"), (None, "monid_billing_unknown"),
                               (False, "monid_billing_unknown")):
                self.calls.clear()
                def runner(args, timeout):
                    rc, out, err = self.cli(args, timeout)
                    data = json.loads(out)
                    if args[1] == "run":
                        data["billing"]["reportedCost"]["value"] = cost
                    return rc, json.dumps(data), err
                self.provider.cmd_runner = runner
                self.provider.free_source = "monid" if direct else ""
                self.provider.allow_monid = not direct
                def query():
                    return self.provider.search(["youtube:coffee", "youtube:tea"], limit=2)
                if direct:
                    result = query()
                else:
                    native = monid._row("youtube", "search_hit", video("abcdefghijk"))
                    with patch.object(self.provider, "_search_one", return_value=([native], {}, {})):
                        result = query()
                    self.assertIn(native, result.items)
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.billing["monid_alert"], code)
                self.assertNotIn("charged_credits", result.billing)
                self.assertEqual(len(self.calls), 2)

    def test_price_preflight_fails_closed(self):
        for price in (None, {}, {"amount": {"value": 0}}, {"type":"PER_CALL","amount":{"value":1,"currency":"USD"}},
                      {"type":"PER_CALL","amount":{"value":False,"currency":"USD"}}):
            self.calls.clear()
            self.price = price
            result = self.provider.search(["youtube:coffee"])
            self.assertEqual(result.status, "failed")
            self.assertEqual([args[1] for args in self.calls], ["inspect"])

    def test_direct_search_caps_and_labels(self):
        result = self.provider.search(["youtube:coffee"], limit=90)
        self.assertEqual(len(result.items), 2)
        self.assertEqual(result.items[0].extra["public_source"], "monid-sft")
        self.assertEqual(json.loads(self.calls[1][-3]), {"query":"coffee","limit":10})
        self.assertEqual([a[5] for a in self.calls], ["/free/youtube/search"]*2)

    def test_no_opt_in_no_call_and_no_call_for_full_result(self):
        self.provider.free_source = ""
        item = monid._row("youtube", "search_hit", video("abcdefghijk"))
        with patch.object(self.provider, "_search_one", return_value=([item], {}, {})):
            self.provider.search(["youtube:coffee"], limit=3)
            self.provider.allow_monid = True
            self.provider.search(["youtube:coffee"], limit=1)
            self.assertFalse(self.calls)
            result = self.provider.search(["youtube:coffee"], limit=2)
            self.assertEqual([i.item_id for i in result.items], ["abcdefghijk","12345678901"])

    def test_unverified_full_page_keeps_old_lead_and_deduplicates_calls(self):
        self.provider.free_source = ""
        self.provider.allow_monid = True
        hit = monid._row("youtube", "search_hit", video("99999999999"))
        hit.extra["query_match"] = "unverified"
        with patch.object(self.provider, "_search_one", return_value=([hit], {}, {})):
            env = self.provider.search(["youtube:coffee", "youtube:coffee"], limit=1)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(env.items[0].extra["query_match"], "literal")
        self.assertTrue(env.coverage["leads"])

    def test_no_recovery_after_restricted_source(self):
        self.provider.free_source = ""
        self.provider.allow_monid = True
        with patch.object(self.provider, "_search_one", side_effect=PublicSourceError("public_login_required","login")):
            self.assertEqual(self.provider.search(["youtube:coffee"]).status, "failed")
        self.assertFalse(self.calls)

    def test_preserves_results_on_failure_and_hides_cli_message(self):
        self.provider.free_source = ""
        self.provider.allow_monid = True
        item = monid._row("youtube", "search_hit", video("abcdefghijk"))
        for failure in (TimeoutError("secret_pixel"), FileNotFoundError("secret_pixel")):
            self.provider.cmd_runner = Mock(side_effect=failure)
            with patch.object(self.provider, "_search_one", return_value=([item], {}, {})):
                result = self.provider.search(["youtube:coffee"],limit=2)
                self.assertEqual(result.items, [item])
                self.assertNotIn("secret_pixel",str(result))
                self.assertIn("monid_skipped",result.coverage["warnings"])

    def test_block_invalid_modes(self):
        for args in [["--tier","sba","search","--query","youtube:coffee","--allow-monid"],
                     ["--tier","free","search","--query","youtube:coffee","--allow-monid","--plan"],
                     ["--tier","free","search","--query","reddit:test","--free-source","monid","--no-index"]]:
            with redirect_stdout(StringIO()):
                self.assertEqual(main(args), 2)

    def test_block_unsupported_and_sensitive(self):
        for query in ["x:hello","youtube:person@example.org","reddit:https://example.org"]:
            self.assertEqual(self.provider.search([query]).status,"failed")
        self.assertFalse(self.calls)

    def test_reject_wrong_parent(self):
        self.output = {"postId":"other","comments":[{"id":"1","text":"wrong"}]}
        self.assertFalse(self.provider.fetch("comments",["reddit:abc123"]).items)

    def test_optional_transcript_and_profile(self):
        self.output = video("abcdefghijk")
        result = self.provider.fetch("post",["youtube:abcdefghijk"],include_transcript=True)
        self.assertEqual(len(result.items),1)
        self.assertIn("transcript_unavailable",result.coverage["warnings"])
        self.output = {"handle":"wrong","url":"https://www.tiktok.com/@wrong"}
        self.assertFalse(self.provider.fetch("profile",["tiktok:@nasa"]).items)

    def test_only_expected_catalog(self):
        self.assertEqual(set(monid.ROUTES),{"reddit","youtube","tiktok"})
        self.assertEqual(sum(map(len,monid.ROUTES.values())),17)
