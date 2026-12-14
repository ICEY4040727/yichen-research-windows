"""Paid account supplements must name their scope. WeChat accounts go through the planner."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from urllib.parse import urlsplit

from yichen_research import cli
from yichen_research.core.interface import NormalizedItem
from yichen_research.gap_review import Review, digest
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.discovery import PublicSourceError
from yichen_research.providers.social_sba.client import SocialBatchClient

TARGET = "youtube:@fixture"
BASE = ["profiles", TARGET, "--no-wait"]
PRICE = {True: 60, False: 25}


def timeout(*args, **kwargs):
    raise PublicSourceError("public_timeout", "synthetic interruption")


class ProfileSupplementScope(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.calls, self.bodies = [], []
        self.owner = ("youtube", TARGET)
        original = SocialBatchClient.__init__

        def init(obj, *a, **kw):
            original(obj, *a, **kw)
            obj._transport = self.wire

        for p in (patch.dict(os.environ, {"SOCIALBATCH_API_KEY": "offline-example",
                                          "YICHEN_RESEARCH_STATE_DIR": temp.name}, clear=True),
                  patch.object(SocialBatchClient, "__init__", init),
                  patch.object(cli, "_autoload_dotenv", return_value={})):
            p.start()
            self.addCleanup(p.stop)

    def wire(self, method, url, headers, body, timeout):
        self.assertEqual(urlsplit(url).hostname, "socialbatchapi.com")
        path = urlsplit(url).path
        data = json.loads(body or "{}")
        self.calls.append(path)
        self.bodies.append(data)
        if path in ("/v1/status", "/v1/quote"):
            self.assertNotIn("Authorization", headers)
        if path == "/v1/status":
            out = {"platforms": [dict(platform="youtube", actions=["profile"])]}
        elif path == "/v1/quote":
            posts = data.get("include_posts", True)
            row = dict(input=data["targets"][0], platform="youtube", estimated_credits=PRICE[posts], valid=True)
            out = dict(action="profile", total_items=1, valid_items=1, invalid_items=0, duplicate_items=0,
                       unexpanded_links=0, estimate_is_minimum=False, estimated_total_credits=PRICE[posts],
                       reserved_total_credits=PRICE[posts], items=[row])
            if posts:
                row["effective_limit"] = out["requested_limit"] = data["limit"]
        elif path == "/v1/profiles":
            self.assertIn("Idempotency-Key", headers)
            name = "sample%d" % self.calls.count("/v1/profiles")
            return 202, {}, json.dumps({"batch_id": name, "batch": {"status": "queued", "total": 1}}).encode()
        else:
            name = path.rsplit("/", 1)[-1]
            self.assertRegex(path, r"^/v1/batches/sample[0-9]*$")
            out = {"batch": dict(id=name, action="profile", total=1, status="completed", charged_credits=60),
                   "items": [dict(status="completed", platform=self.owner[0], target=self.owner[1],
                                  result={"profile": {"name": "Fixture", "handle": "fixture"}})]}
        return 200, {}, json.dumps(out).encode()

    @staticmethod
    def run_cli(argv):
        output = io.StringIO()
        with redirect_stdout(output):
            cli.main(argv)
        return json.loads(output.getvalue())

    def review(self, *flags, target=TARGET):
        with patch.object(SocialFreeProvider, "_fetch_one", side_effect=timeout):
            return self.run_cli(["--tier", "free", "profiles", target, "--no-wait", *flags, "--review-gaps"])["follow_up"]

    @staticmethod
    def forged(*flags):
        """The code an agent could only have obtained from an earlier release or by guessing."""
        return Review(cli.build_parser().parse_args([*BASE, *flags])).selector([1])

    def test_wechat_account_gap_points_to_the_planner_and_cannot_be_quoted(self):
        argv = ["--tier", "free", "profiles", "wechat:gh_example", "--review-gaps"]
        follow = self.run_cli(argv)["follow_up"]
        self.assertNotIn("plan", follow)
        self.assertEqual(follow["candidates"], [])
        self.assertEqual(follow["manual"][0]["blocked_by"], "plan_required")
        self.assertIn("plan", follow["notice"])
        for flags in ([], ["--no-posts"], ["--with-posts"]):
            review = Review(cli.build_parser().parse_args(["profiles", "wechat:gh_example", *flags]))
            with self.assertRaises(ValueError):
                review.selected(review.selector([1]))
            result = self.run_cli(["profiles", "wechat:gh_example", *flags, "--quote-gaps", review.selector([1])])
            self.assertNotIn("confirmation", result)
        self.assertFalse(self.calls)

    def test_review_without_scope_lists_the_gap_but_offers_no_quote(self):
        follow = self.review()
        self.assertEqual(follow["candidates"], [dict(input=1, platform="youtube", reason="public_timeout")])
        self.assertNotIn("plan", follow)
        self.assertTrue(follow["scope_required"])
        for flag in ("--no-posts", "--with-posts", "plan"):
            self.assertIn(flag, follow["notice"])
        self.assertFalse(self.calls)

    def test_quote_and_fill_without_scope_never_contact_the_service(self):
        self.assertNotIn("confirmation", self.run_cli([*BASE, "--quote-gaps", self.forged()]))
        self.assertFalse(self.calls)
        # A genuine, unexpired approval for details plus posts. Dropping the flag must not spend it.
        plan = self.review("--with-posts")["plan"]
        code = self.run_cli([*BASE, "--with-posts", "--quote-gaps", plan])["confirmation"]
        self.calls.clear()
        for tier in ([], ["--tier", "sba"]):
            self.assertNotIn("items", self.run_cli([*tier, *BASE, "--fill-gaps", code, "--max-credits", "60"]))
        self.assertFalse(self.calls)
        self.assertEqual(self.run_cli([*BASE, "--with-posts", "--fill-gaps", code, "--max-credits", "60"])
                         ["supplement_inputs"], [1])
        self.assertEqual(self.calls.count("/v1/profiles"), 1)

    def test_chosen_scope_is_what_gets_quoted_and_bought(self):
        for flag, posts, label in (("--no-posts", False, "account_only"), ("--with-posts", True, "account_and_posts")):
            with self.subTest(flag=flag):
                self.calls.clear()
                self.bodies.clear()
                follow = self.review(flag)
                self.assertNotIn("scope_required", follow)
                quote = self.run_cli([*BASE, flag, "--quote-gaps", follow["plan"]])
                self.assertEqual((quote["ceiling_credits"], quote["scope"]), (PRICE[posts], label))
                self.assertEqual(self.calls, ["/v1/status", "/v1/quote"])
                self.assertIs(self.bodies[-1]["include_posts"], posts)
                paid = self.run_cli([*BASE, flag, "--fill-gaps", quote["confirmation"],
                                     "--max-credits", str(PRICE[posts])])
                self.assertEqual(paid["supplement_inputs"], [1])
                self.assertEqual(self.calls[-1], "/v1/profiles")
                self.assertIs(self.bodies[-1]["include_posts"], posts)
        self.assertEqual(self.calls.count("/v1/profiles"), 1)

    def test_scope_cannot_change_between_review_quote_and_fill(self):
        plan = self.review("--no-posts")["plan"]
        self.assertNotIn("confirmation", self.run_cli([*BASE, "--with-posts", "--quote-gaps", plan]))
        self.assertFalse(self.calls)
        code = self.run_cli([*BASE, "--no-posts", "--quote-gaps", plan])["confirmation"]
        self.assertNotIn("items", self.run_cli([*BASE, "--with-posts", "--fill-gaps", code, "--max-credits", "60"]))
        self.assertNotIn("/v1/profiles", self.calls)

    def test_article_history_and_products_are_not_supplements(self):
        plan = self.review("--with-posts")["plan"]
        code = self.run_cli([*BASE, "--with-posts", "--quote-gaps", plan])["confirmation"]
        self.calls.clear()
        page = ["--cursor", "pg_" + "0" * 32]
        # With a stated scope and a valid approval, the page option is the only thing wrong.
        self.assertNotIn("confirmation", self.run_cli(["--tier", "sba", *BASE, "--with-posts", *page, "--quote-gaps", plan]))
        self.assertNotIn("items", self.run_cli(["--tier", "sba", *BASE, "--with-posts", *page,
                                                "--fill-gaps", code, "--max-credits", "60"]))
        for extra in (["--history-only"], ["--products", "content", "--limit", "4"], page):
            self.assertNotIn("confirmation", self.run_cli(["--tier", "sba", *BASE, *extra, "--quote-gaps", plan]))
        # An empty value is still a page option. It must not be dropped silently.
        for empty in (["--cursor", ""], ["--cursor="]):
            self.assertNotIn("confirmation", self.run_cli(["--tier", "sba", *BASE, "--with-posts", *empty, "--quote-gaps", plan]))
            self.assertNotIn("items", self.run_cli(["--tier", "sba", *BASE, "--with-posts", *empty,
                                                    "--fill-gaps", code, "--max-credits", "60"]))
        self.assertFalse(self.calls)

    def test_an_untrusted_ambient_endpoint_is_never_used(self):
        plan = self.review("--no-posts")["plan"]
        with patch.dict(os.environ, {"SOCIALBATCH_BASE_URL": "https://untrusted.test"}), \
                patch.object(cli, "_autoload_dotenv", side_effect=AssertionError("dotenv")):
            quote = self.run_cli([*BASE, "--no-posts", "--quote-gaps", plan])
        self.assertEqual((quote["ceiling_credits"], self.calls), (25, ["/v1/status", "/v1/quote"]))
        self.calls.clear()
        with patch.dict(os.environ, {"SOCIALBATCH_BASE_URL": "https://untrusted.test"}):
            refused = self.run_cli([*BASE, "--no-posts", "--fill-gaps", quote["confirmation"], "--max-credits", "25"])
        self.assertEqual((refused.get("code"), self.calls), ("untrusted_base_url", []))

    def test_an_earlier_wechat_purchase_can_be_looked_up_but_not_repeated(self):
        argv = ["profiles", "wechat:gh_example", "--no-wait"]
        plan = Review(cli.build_parser().parse_args(argv)).selector([1])
        self.owner = ("wechat_mp", "wechat_mp:gh_example")
        expected = digest(sorted([("wechat", "wechat_mp:gh_example")]))
        code = ".".join([plan, "1700000000", "0" * 32, expected, digest([plan, 1700000000, "0" * 32, expected])])
        found = self.run_cli([*argv, "--fill-gaps", code, "--max-credits", "840", "--recover-batch", "sample"])
        self.assertEqual((found["count"], found["supplement_inputs"]), (1, [1]))
        self.assertEqual(self.calls, ["/v1/batches/sample"])
        self.calls.clear()
        for flags in ([], ["--with-posts"], ["--no-posts"]):
            self.assertNotIn("items", self.run_cli([*argv, *flags, "--fill-gaps", code, "--max-credits", "840"]))
            self.assertNotIn("confirmation", self.run_cli([*argv, *flags, "--quote-gaps", plan]))
        self.assertFalse(self.calls)

    def test_an_earlier_unscoped_purchase_can_still_be_looked_up_but_not_repeated(self):
        plan = self.forged()
        expected = digest(sorted([("youtube", TARGET)]))
        code = ".".join([plan, "1700000000", "0" * 32, expected, digest([plan, 1700000000, "0" * 32, expected])])
        found = self.run_cli([*BASE, "--fill-gaps", code, "--max-credits", "60", "--recover-batch", "sample"])
        self.assertEqual((found["count"], found["supplement_inputs"]), (1, [1]))
        self.assertEqual(self.calls, ["/v1/batches/sample"])

    def test_a_second_approval_for_a_pending_purchase_never_buys_it_twice(self):
        """The set of missing accounts changed, so the plan code changed. The purchase is still the same one."""
        other = "youtube:@other"
        both = ["profiles", TARGET, other, "--with-posts", "--no-wait"]
        found = [NormalizedItem("social", "social_free", "youtube", "profile", "https://www.youtube.com/@other",
                                title="Other", metrics={"posts": 1}),
                 NormalizedItem("social", "social_free", "youtube", "post", "https://www.youtube.com/watch?v=U14gMv-ZZeI",
                                title="A post")]

        def only_fixture_fails(action, platform, value, *, options):
            if value == "@other":
                return list(found), {}, {}
            raise PublicSourceError("public_timeout", "synthetic interruption")

        with patch.object(SocialFreeProvider, "_fetch_one", side_effect=timeout):
            first = self.run_cli(["--tier", "free", *both, "--review-gaps"])["follow_up"]
        self.assertEqual([row["input"] for row in first["candidates"]], [1, 2])
        earlier = self.run_cli([*both, "--quote-gaps", first["plan"], "--inputs", "1"])["confirmation"]
        self.assertEqual(self.run_cli([*both, "--fill-gaps", earlier, "--max-credits", "60"])["status"], "queued")

        with patch.object(SocialFreeProvider, "_fetch_one", side_effect=only_fixture_fails):
            second = self.run_cli(["--tier", "free", *both, "--review-gaps"])["follow_up"]
        self.assertEqual([row["input"] for row in second["candidates"]], [1])
        self.assertNotEqual(second["plan"], first["plan"])
        later = self.run_cli([*both, "--quote-gaps", second["plan"]])["confirmation"]
        for attempt in range(3):
            result = self.run_cli([*both, "--fill-gaps", later, "--max-credits", "60"])
            self.assertEqual((result["batch_id"], result["billing"].get("new_charged_credits")), ("sample1", 0), attempt)
            self.assertEqual(result["supplement_plan"], second["plan"])
        self.assertEqual(self.calls.count("/v1/profiles"), 1)
        # The earlier approval still reads the same batch back.
        again = self.run_cli([*both, "--fill-gaps", earlier, "--max-credits", "60"])
        self.assertEqual((again["batch_id"], self.calls.count("/v1/profiles")), ("sample1", 1))

    def test_the_quote_and_the_purchase_check_the_scope_themselves(self):
        """A caller that skips the command line checks gets the same refusal."""
        from yichen_research import gap_quote
        from yichen_research.providers.social_sba.adapter import SocialBatchProvider
        plan = self.review("--with-posts")["plan"]
        code = self.run_cli([*BASE, "--with-posts", "--quote-gaps", plan])["confirmation"]
        self.calls.clear()
        parse = cli.build_parser().parse_args
        with self.assertRaises(ValueError):
            gap_quote.quote_gaps(parse([*BASE, "--quote-gaps", plan]))
        with self.assertRaises(ValueError):
            gap_quote.quote_gaps(parse(["--tier", "sba", *BASE, "--with-posts", "--cursor", "", "--quote-gaps", plan]))
        with self.assertRaises(ValueError):
            gap_quote.fill_gaps(parse([*BASE, "--fill-gaps", code, "--max-credits", "60"]), SocialBatchProvider())
        self.assertFalse(self.calls)

    def test_a_repeated_ceiling_or_two_different_tiers_are_refused(self):
        plan = self.review("--with-posts")["plan"]
        code = self.run_cli([*BASE, "--with-posts", "--quote-gaps", plan])["confirmation"]
        self.calls.clear()
        fill = [*BASE, "--with-posts", "--fill-gaps", code]
        for argv in ([*fill, "--max-credits", "25", "--max-credits", "60"], [*fill, "--fill-gaps", code, "--max-credits", "60"],
                     [*fill, "--max-credits", "60", "--recover-batch", "a", "--recover-batch", "b"],
                     [*BASE, "--with-posts", "--quote-gaps", plan, "--inputs", "1", "--inputs", "1"],
                     [*BASE, "--with-posts", "--quote-gaps", plan, "--quote-gaps", plan],
                     ["--tier", "free", *fill, "--max-credits", "60", "--tier", "sba"],
                     ["--tier", "auto", "--tier", "sba", *fill, "--max-credits", "60"]):
            with self.subTest(argv=argv[3:]), self.assertRaises(SystemExit), patch("sys.stderr", io.StringIO()), \
                    redirect_stdout(io.StringIO()):
                cli.main(argv)
        self.assertFalse(self.calls)
        same = self.run_cli(["--tier", "auto", *fill, "--max-credits", "60", "--tier", "auto"])
        self.assertEqual((same["supplement_inputs"], self.calls.count("/v1/profiles")), ([1], 1))

    def test_posts_missing_after_a_scoped_review_is_a_gap_for_posts(self):
        profile = NormalizedItem("social", "social_free", "youtube", "profile",
                                 "https://www.youtube.com/@fixture", title="Fixture", metrics={"posts": 5})
        with patch.object(SocialFreeProvider, "_fetch_one", return_value=([profile], {}, {})):
            follow = self.run_cli(["--tier", "free", *BASE, "--with-posts", "--review-gaps"])["follow_up"]
            self.assertEqual(follow["candidates"][0]["reason"], "recent_posts_unavailable")
            self.assertIn("plan", follow)
            lean = self.run_cli(["--tier", "free", *BASE, "--no-posts", "--review-gaps"])["follow_up"]
        self.assertEqual(lean["candidates"], [])
        self.assertNotIn("plan", lean)


if __name__ == "__main__":
    unittest.main()
