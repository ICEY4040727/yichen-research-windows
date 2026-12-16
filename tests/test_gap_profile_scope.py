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
        self.sent, self.settled, self.lost, self.gone, self.cut = {}, True, False, False, False
        self.orders, self.kept = [], {}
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
            rows = [dict(input=t, platform="youtube", estimated_credits=PRICE[posts], valid=True) for t in data["targets"]]
            out = dict(action="profile", total_items=len(rows), valid_items=len(rows), invalid_items=0, duplicate_items=0,
                       unexpanded_links=0, estimate_is_minimum=False, estimated_total_credits=PRICE[posts] * len(rows),
                       reserved_total_credits=PRICE[posts] * len(rows), items=rows)
            if posts:
                out["requested_limit"] = data["limit"]
                for row in rows:
                    row["effective_limit"] = data["limit"]
        elif path == "/v1/batches/by-idempotency":
            self.assertEqual(method, "GET")
            row = self.kept.get((headers["Authorization"], headers["Idempotency-Key"]))
            if not row:
                return 404, {}, b'{"error":{"code":"idempotency_not_found"}}'
            out = dict(batch_id=row[1], action="profile", durable=True,
                       request_hash=SocialBatchClient.request_hash("profile", json.loads(row[0])))
        elif path == "/v1/profiles":
            # As the service does: one order per key. The same key with the same body is answered with that order.
            key, body, replayed = (headers["Authorization"], headers["Idempotency-Key"]), json.dumps(data, sort_keys=True), {}
            self.orders.append((key[1], data))
            if key in self.kept:
                if self.kept[key][0] != body:
                    return 409, {}, json.dumps({"error": {"code": "idempotency_key_reused", "message": "another body"}}).encode()
                name, replayed = self.kept[key][1], {"Idempotent-Replayed": "true"}
            else:
                name = "sample%d" % (len(self.sent) + 1)                # one name per order that was really created
                self.sent[name] = data["targets"]
                self.kept[key] = (body, name)
            if self.lost:                                               # accepted, and the answer never arrives
                raise TimeoutError("synthetic timeout")
            return 202, replayed, json.dumps({"batch_id": name, "batch": {"status": "queued", "total": len(data["targets"])}}).encode()
        else:
            name = path.rsplit("/", 1)[-1]
            self.assertRegex(path, r"^/v1/batches/sample[0-9]*$")
            if self.gone:                                               # this key may not read it, for now or for good
                return 403, {}, json.dumps({"error": {"code": "forbidden", "message": "not allowed"}}).encode()
            targets = self.sent.get(name) or [self.owner[1]]            # a batch this journal never submitted
            out = {"batch": dict(id=name, action="profile", total=len(targets), status="queued"), "items": []}
            if self.cut:                                                # finished, and the page of rows did not arrive
                out = {"batch": dict(id=name, action="profile", total=len(targets), status="completed",
                                     charged_credits=60 * len(targets)), "items": []}
            elif self.settled:
                out = {"batch": dict(id=name, action="profile", total=len(targets), status="completed",
                                     charged_credits=60 * len(targets)),
                       "items": [dict(status="completed", platform=self.owner[0], target=t,
                                      result={"profile": {"name": "Fixture", "handle": "fixture"}}) for t in targets]}
            order = next((json.loads(saved) for saved, batch in self.kept.values() if batch == name), {})
            out["batch"]["scope"] = ({"include_posts": True, "limit": order.get("limit", 20)}
                                     if order.get("include_posts", True) else {"include_posts": False})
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

    def test_a_post_supplement_refuses_an_option_that_selects_another_product(self):
        """The review knows nothing of --products. Dropped without a word, the default content would be quoted and bought."""
        from yichen_research import gap_quote
        from yichen_research.providers.social_sba.adapter import SocialBatchProvider
        parse = cli.build_parser().parse_args
        command = ["posts", "https://mp.weixin.qq.com/s/WxExample"]
        plan = Review(parse(command)).selector([1])
        code = ".".join([plan, "1800000000", "0" * 32, "1" * 32, digest([plan, 1800000000, "0" * 32, "1" * 32])])
        for extra in (["--products", "metrics"], ["--products", "content,metrics,comments"]):
            with self.subTest(extra=extra), patch("time.time", return_value=1800000000):
                quote = ["--tier", "sba", *command, *extra, "--quote-gaps", plan]
                fill = ["--tier", "sba", *command, *extra, "--fill-gaps", code, "--max-credits", "275"]
                self.assertNotIn("confirmation", self.run_cli(quote))
                self.assertNotIn("items", self.run_cli(fill))
                # A caller that skips the command line checks gets the same refusal.
                with self.assertRaises(ValueError):
                    gap_quote.quote_gaps(parse(quote))
                with self.assertRaises(ValueError):
                    gap_quote.fill_gaps(parse(fill), SocialBatchProvider())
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

    def two_approvals(self, target=TARGET):
        """One request approved twice: once among two missing accounts, once when only it was missing."""
        other = "youtube:@other"
        both = ["profiles", target, other, "--with-posts", "--no-wait"]
        found = [NormalizedItem("social", "social_free", "youtube", "profile", "https://www.youtube.com/@other",
                                title="Other", metrics={"posts": 1}),
                 NormalizedItem("social", "social_free", "youtube", "post", "https://www.youtube.com/watch?v=U14gMv-ZZeI",
                                title="A post")]

        def only_fixture_fails(action, platform, value, *, options):
            if value == "@other":
                return list(found), {}, {}
            raise PublicSourceError("public_timeout", "synthetic interruption")

        with patch.object(SocialFreeProvider, "_fetch_one", side_effect=timeout):
            first = self.run_cli(["--tier", "free", *both, "--review-gaps"])["follow_up"]["plan"]
        with patch.object(SocialFreeProvider, "_fetch_one", side_effect=only_fixture_fails):
            second = self.run_cli(["--tier", "free", *both, "--review-gaps"])["follow_up"]["plan"]
        earlier = self.run_cli([*both, "--quote-gaps", first, "--inputs", "1"])["confirmation"]
        later = self.run_cli([*both, "--quote-gaps", second])["confirmation"]
        self.assertNotEqual(first, second)
        self.calls.clear()
        return both, earlier, later

    def fill(self, command, code):
        return self.run_cli([*command, "--fill-gaps", code, "--max-credits", "60"])

    def test_an_approval_issued_before_the_delivery_reads_that_batch_back(self):
        """Both approvals exist before anything is bought. Whichever order they run in, one purchase is made."""
        both, earlier, later = self.two_approvals()
        self.assertEqual(self.fill(both, earlier)["status"], "queued")
        delivered = self.run_cli(["batch", "sample1", "--wait"])       # settled and delivered: the pending receipt is cleared
        self.assertEqual((delivered["status"], self.calls.count("/v1/profiles")), ("completed", 1))
        for attempt in range(3):
            result = self.fill(both, later)
            self.assertEqual((result["batch_id"], result["billing"].get("new_charged_credits")), ("sample1", 0), attempt)
        self.assertEqual(self.calls.count("/v1/profiles"), 1)

    def test_the_check_and_the_reservation_are_one_step(self):
        """The later approval found nothing in flight. The earlier one is bought and delivered before it reserves."""
        from yichen_research.providers.social_sba.receipts import ReceiptStore
        both, earlier, later = self.two_approvals()
        reserve, raced = ReceiptStore.reserve, []

        def overtaken(store, *args, **kwargs):
            if not raced:
                raced.append(True)
                self.assertEqual(self.fill(both, earlier)["status"], "queued")
                self.run_cli(["batch", "sample1", "--wait"])
            return reserve(store, *args, **kwargs)

        with patch.object(ReceiptStore, "reserve", overtaken):
            first = self.fill(both, later)
        self.assertEqual((first["batch_id"], first["billing"].get("new_charged_credits")), ("sample1", 0))
        again = self.fill(both, later)
        self.assertEqual((again["batch_id"], again["billing"].get("new_charged_credits")), ("sample1", 0))
        self.assertEqual(self.calls.count("/v1/profiles"), 1)

    def approve(self, *flags):
        """A fresh review and quote of the single account, as a later decision would be made."""
        plan = self.review(*flags)["plan"]
        return self.run_cli([*BASE, *flags, "--quote-gaps", plan])["confirmation"]

    def journal(self, sql, *values):
        import sqlite3
        with sqlite3.connect(os.path.join(os.environ["YICHEN_RESEARCH_STATE_DIR"], "paid-batches.sqlite3")) as db:
            return db.execute(sql, values).fetchall()

    def claims(self, batch="sample"):
        """The requests a batch is on record for, and the rows that takes: each is written under two names, like an order."""
        return self.journal("SELECT count(CASE WHEN fingerprint NOT LIKE 'quoted:%' THEN 1 END), count(*) "
                            "FROM purchases WHERE batch=?", batch)[0]

    def test_an_approval_issued_after_the_delivery_is_a_new_purchase(self):
        """Fresh data is a new decision. Only an approval that predates the delivery is served by it."""
        with patch("time.time", return_value=1800000000):
            both, earlier, later = self.two_approvals()
            self.assertEqual(self.fill(both, earlier)["status"], "queued")
        with patch("time.time", return_value=1800000100.5):
            self.run_cli(["batch", "sample1", "--wait"])
        # Approvals carry whole seconds. One issued in the second of the delivery is not provably later.
        with patch("time.time", return_value=1800000100.9):
            unclear = self.fill([*BASE, "--with-posts"], self.approve("--with-posts"))
        self.assertEqual((unclear["batch_id"], unclear["billing"]["new_charged_credits"]), ("sample1", 0))
        with patch("time.time", return_value=1800000101):
            fresh = self.fill([*BASE, "--with-posts"], self.approve("--with-posts"))
            again = self.fill([*BASE, "--with-posts"], self.approve("--with-posts"))
            stale = self.fill(both, later)
        self.assertEqual((fresh["batch_id"], fresh["billing"].get("new_charged_credits")), ("sample2", None))
        # While the new purchase is under way every approval of that request reads it, not the older batch.
        self.assertEqual([again["batch_id"], stale["batch_id"]], ["sample2", "sample2"])
        self.assertEqual(self.calls.count("/v1/profiles"), 2)

    def test_an_approval_that_read_a_batch_can_read_it_again_after_it_expired(self):
        with patch("time.time", return_value=1800000000):
            both, earlier, later = self.two_approvals()
            self.assertEqual(self.fill(both, earlier)["status"], "queued")
            self.assertEqual(self.fill(both, later)["batch_id"], "sample1")     # read with every row checked
        with patch("time.time", return_value=1800000000 + 1000):               # both quotes are long expired
            for code in (later, earlier):
                again = self.fill(both, code)
                self.assertEqual((again["batch_id"], again["billing"]["new_charged_credits"]), ("sample1", 0))
            # Reading binds no plan. And an expired quote that nothing serves still buys nothing.
            self.assertEqual(self.journal("SELECT count(*) FROM gap_alias"), [(0,)])
            unserved = self.run_cli([*BASE, "--no-posts", "--fill-gaps", self.approve("--no-posts"), "--max-credits", "25"])
            late = self.approve("--with-posts", "--limit", "5")
        with patch("time.time", return_value=1800000000 + 2000):
            expired = self.run_cli([*BASE, "--with-posts", "--limit", "5", "--fill-gaps", late, "--max-credits", "60"])
        self.assertEqual((unserved["batch_id"], expired.get("code"), len(self.orders)), ("sample2", "quote_expired", 2))
        self.assertEqual(self.journal("SELECT count(*) FROM pending WHERE batch_id IS NULL"), [(0,)])

    def test_an_expired_approval_buys_nothing_when_the_purchase_it_counted_on_is_gone(self):
        """The look at the journal before the order is only a hint. The estimate checks the time again."""
        from yichen_research.providers.social_sba.receipts import ReceiptStore
        with patch("time.time", return_value=1800000000):
            late = self.approve("--with-posts")
        # Another process dropped the purchase between the look and the reservation.
        with patch("time.time", return_value=1800000000 + 1000), patch.object(ReceiptStore, "serving", return_value=True):
            expired = self.fill([*BASE, "--with-posts"], late)
        self.assertEqual((expired.get("code"), len(self.orders)), ("quote_expired", 0))
        self.assertEqual(self.journal("SELECT (SELECT count(*) FROM pending), (SELECT count(*) FROM purchases)"), [(0, 0)])

    def test_the_same_targets_in_another_order_are_the_same_purchase(self):
        """Two reviews list the same two accounts differently. It is one purchase, and other options still make another."""
        with patch.object(SocialFreeProvider, "_fetch_one", side_effect=timeout):
            def approval(*accounts, extra=()):
                command = ["profiles", *accounts, "--with-posts", "--no-wait", *extra]
                plan = self.run_cli(["--tier", "free", *command, "--review-gaps"])["follow_up"]["plan"]
                return command, self.run_cli([*command, "--quote-gaps", plan])["confirmation"]
            forward = approval(TARGET, "youtube:@other")
            backward = approval("youtube:@other", TARGET)
            fewer = approval("youtube:@other", TARGET, extra=("--limit", "5"))
        ask = lambda pair: self.run_cli([*pair[0], "--fill-gaps", pair[1], "--max-credits", "120"])
        self.assertEqual((ask(forward)["batch_id"], len(self.orders)), ("sample1", 1))
        self.run_cli(["batch", "sample1", "--wait"])
        again = ask(backward)
        self.assertEqual((again["batch_id"], again["billing"]["new_charged_credits"], len(self.orders)), ("sample1", 0, 1))
        self.assertEqual((ask(fewer)["batch_id"], len(self.orders)), ("sample2", 2))

    def test_only_the_same_request_is_read_back(self):
        """Another scope, another number of posts or another account is another purchase."""
        both, earlier, later = self.two_approvals()
        details_only = self.approve("--no-posts")
        fewer_posts = self.approve("--with-posts", "--limit", "5")
        self.calls.clear()
        self.assertEqual(self.fill(both, earlier)["status"], "queued")
        self.run_cli(["batch", "sample1", "--wait"])
        self.assertEqual(self.run_cli([*BASE, "--no-posts", "--fill-gaps", details_only, "--max-credits", "25"])["batch_id"],
                         "sample2")
        self.assertEqual(self.fill([*BASE, "--with-posts", "--limit", "5"], fewer_posts)["batch_id"], "sample3")
        with patch.dict(os.environ, {"SOCIALBATCH_API_KEY": "offline-another"}):
            self.assertEqual(self.fill(both, later)["batch_id"], "sample4")
        self.assertEqual(self.fill(both, later)["batch_id"], "sample1")
        self.assertEqual(self.calls.count("/v1/profiles"), 4)

    def test_a_refused_submission_leaves_nothing_to_read_back(self):
        both, earlier, later = self.two_approvals()
        refused = self.run_cli([*both, "--fill-gaps", earlier, "--max-credits", "59"])
        self.assertEqual((refused.get("batch_id"), self.calls.count("/v1/profiles")), (None, 0))
        self.assertEqual(self.journal("SELECT count(*) FROM purchases"), [(0,)])
        self.assertEqual(self.fill(both, later)["batch_id"], "sample1")
        self.assertEqual(self.journal("SELECT DISTINCT batch, delivered IS NULL FROM purchases"), [("sample1", 1)])
        # The purchase is recorded under the request itself, the identity its pending receipt carries without a key.
        self.assertEqual(self.journal("SELECT count(*) FROM purchases p JOIN pending q ON p.fingerprint=q.fingerprint "
                                      "AND p.operation=q.operation"), [(1,)])
        self.assertEqual(self.journal("SELECT count(*) FROM pending"), [(2,)])

    def test_a_batch_reserved_by_the_previous_release_is_read_back_too(self):
        """0.8.0 kept the pending receipt only. Everything that receipt knows is kept at delivery."""
        bought = 0
        for target in (TARGET, "youtube:@foo1", "youtube:@alpha", "youtube:@beta", "youtube:@gamma"):
            with self.subTest(target=target):
                both, earlier, later = self.two_approvals(target)
                batch = self.fill(both, earlier)["batch_id"]
                bought += 1
                self.journal("DELETE FROM purchases WHERE batch=?", batch)
                self.run_cli(["batch", batch, "--wait"])
                # Both identities of the old receipt, whichever the journal happens to list first.
                self.assertEqual(self.journal("SELECT count(*) FROM purchases WHERE batch=? AND delivered IS NOT NULL", batch), [(2,)])
                result = self.fill(both, later)
                self.assertEqual((result["batch_id"], result["billing"]["new_charged_credits"]), (batch, 0))
                self.assertEqual(len(self.orders), bought)

    def test_a_delivery_is_remembered_for_a_month_and_keeps_its_first_time(self):
        with patch("time.time", return_value=1800000000):
            both, earlier, later = self.two_approvals()
            self.assertEqual(self.fill(both, earlier)["status"], "queued")
        with patch("time.time", return_value=1800000100):
            self.run_cli(["batch", "sample1", "--wait"])
        with patch("time.time", return_value=1800000500):
            self.run_cli(["batch", "sample1", "--wait"])                # a second look is not a second delivery
        self.assertEqual(self.journal("SELECT DISTINCT batch, delivered FROM purchases"), [("sample1", 1800000100.0)])
        # Kept far longer than the service keeps a key, so a forgotten delivery can never bring an old order back.
        with patch("time.time", return_value=1800000100 + 29 * 86400):
            self.run_cli(["batch", "sample1", "--wait"])
        self.assertEqual(self.journal("SELECT count(DISTINCT batch) FROM purchases"), [(1,)])
        with patch("time.time", return_value=1800000100 + 30 * 86400 + 1):
            self.run_cli(["batch", "sample1", "--wait"])
        self.assertEqual(self.journal("SELECT count(*) FROM purchases"), [(0,)])
        self.assertEqual(self.journal("SELECT count(*) FROM pending"), [(0,)])

    def test_recovering_a_batch_another_approval_already_owns_is_not_a_conflict(self):
        both, earlier, later = self.two_approvals()
        self.assertEqual(self.fill(both, earlier)["status"], "queued")
        found = self.run_cli([*both, "--fill-gaps", later, "--max-credits", "60", "--recover-batch", "sample1"])
        self.assertEqual((found.get("error"), found["batch_id"], found["count"]), (None, "sample1", 1))
        for code in (later, earlier, later):
            self.assertEqual(self.fill(both, code)["batch_id"], "sample1")
        other = self.run_cli([*both, "--fill-gaps", later, "--max-credits", "60", "--recover-batch", "sample9"])
        self.assertNotIn("batch_id", other)
        self.assertEqual(self.calls.count("/v1/profiles"), 1)

    def test_an_undelivered_purchase_made_with_its_own_key_serves_the_approval(self):
        """A caller's own idempotency key hides the pending receipt. The purchase record still finds the batch."""
        code = self.approve("--with-posts")
        self.calls.clear()
        own = self.run_cli(["--tier", "sba", *BASE, "--with-posts", "--max-credits", "60", "--idempotency-key", "own-key-1"])
        self.assertEqual((own["status"], own["batch_id"]), ("queued", "sample1"))
        for attempt in range(2):
            result = self.fill([*BASE, "--with-posts"], code)
            self.assertEqual((result["batch_id"], result["billing"]["new_charged_credits"]), ("sample1", 0), attempt)
        self.assertEqual(self.calls.count("/v1/profiles"), 1)

    def test_a_batch_recovered_without_a_receipt_also_serves_an_earlier_approval(self):
        both, earlier, later = self.two_approvals()
        found = self.run_cli([*both, "--fill-gaps", earlier, "--max-credits", "60", "--recover-batch", "sample"])
        self.assertEqual((found["batch_id"], found["count"]), ("sample", 1))
        result = self.fill(both, later)
        self.assertEqual((result["batch_id"], result["billing"]["new_charged_credits"]), ("sample", 0))
        self.assertNotIn("/v1/profiles", self.calls)

    def test_a_batch_known_to_be_another_request_cannot_be_named_for_this_one(self):
        """The journal remembers what a batch was bought for. Naming it under another scope is refused."""
        details_only = self.approve("--no-posts")
        with_posts = self.approve("--with-posts")
        self.calls.clear()
        first = self.run_cli([*BASE, "--no-posts", "--fill-gaps", details_only, "--max-credits", "25"])
        self.assertEqual((first["batch_id"], first["status"]), ("sample1", "queued"))
        for attempt in ("in flight", "delivered"):
            named = self.run_cli([*BASE, "--with-posts", "--fill-gaps", with_posts, "--max-credits", "60",
                                  "--recover-batch", "sample1"])
            self.assertEqual((named.get("error"), named.get("batch_id")), ("Conflicting supplement receipt", None), attempt)
            self.assertEqual(self.journal("SELECT count(*) FROM gap_alias"), [(0,)])
            self.run_cli(["batch", "sample1", "--wait"])
        # The approval for details plus posts was never tied to that batch: it still buys its own.
        self.assertEqual(self.fill([*BASE, "--with-posts"], with_posts)["batch_id"], "sample2")
        self.assertEqual(self.calls.count("/v1/profiles"), 2)

    def test_the_approval_that_lost_its_answer_settles_it_by_naming_the_batch(self):
        both, earlier, later = self.two_approvals()
        self.lost = True
        self.assertEqual([e["code"] for e in self.fill(both, earlier)["errors"]], ["submission_unconfirmed"])
        self.lost = False
        # Another approval of the same request can read the named batch. It cannot close a receipt it did not open.
        other = self.run_cli([*both, "--fill-gaps", later, "--max-credits", "60", "--recover-batch", "sample1"])
        self.assertEqual((other["batch_id"], self.journal("SELECT count(*) FROM pending WHERE batch_id IS NULL")), ("sample1", [(2,)]))
        own = self.run_cli([*both, "--fill-gaps", earlier, "--max-credits", "60", "--recover-batch", "sample1"])
        self.assertEqual((own["batch_id"], own["count"], self.journal("SELECT count(*) FROM pending")), ("sample1", 1, [(0,)]))
        for code in (earlier, later):
            self.assertEqual(self.fill(both, code)["batch_id"], "sample1")
        self.assertEqual(len(self.orders), 1)

    def test_a_lost_answer_is_never_settled_with_the_batch_of_another_submission(self):
        """The confirmation that lost its answer names an older batch of the same request. That is not its outcome."""
        with patch("time.time", return_value=1800000000):
            both, earlier, later = self.two_approvals()
            self.assertEqual(self.fill(both, earlier)["status"], "queued")
        with patch("time.time", return_value=1800000100):
            self.run_cli(["batch", "sample1", "--wait"])
        with patch("time.time", return_value=1800000200):
            fresh = self.approve("--with-posts")
            self.lost = True
            self.assertEqual([e["code"] for e in self.fill([*BASE, "--with-posts"], fresh)["errors"]], ["submission_unconfirmed"])
            self.lost = False
            name = [*BASE, "--with-posts", "--fill-gaps", fresh, "--max-credits", "60", "--recover-batch"]
            wrong = self.run_cli([*name, "sample1"])
            self.assertEqual((wrong.get("error"), wrong.get("batch_id")), ("Conflicting pending batch.", None))
            self.assertEqual((self.journal("SELECT count(*) FROM pending WHERE batch_id IS NULL"),
                              self.journal("SELECT count(*) FROM gap_alias")), ([(2,)], [(0,)]))
            right = self.run_cli([*name, "sample2"])
            self.assertEqual((right["batch_id"], self.journal("SELECT count(*) FROM pending")), ("sample2", [(0,)]))
        self.assertEqual(len(self.orders), 2)

    def test_a_supplement_settled_under_an_earlier_release_never_closes_a_later_submission(self):
        """Its plan is bound to that batch, and the receipts are long gone. It is still another submission's outcome."""
        with patch("time.time", return_value=1800000000):
            both, earlier, later = self.two_approvals()
            self.assertEqual(self.fill(both, earlier)["status"], "queued")
        with patch("time.time", return_value=1800000100):
            self.run_cli(["batch", "sample1", "--wait"])
            self.journal("DELETE FROM purchases")                      # 0.8.0 kept the plan binding only
        with patch("time.time", return_value=1800000200):
            fresh = self.approve("--with-posts")
            self.lost = True
            self.assertEqual([e["code"] for e in self.fill([*BASE, "--with-posts"], fresh)["errors"]], ["submission_unconfirmed"])
            self.lost = False
        with patch("time.time", return_value=1800000200 + 901):     # long enough that anyone may close a lost submission
            for code in (earlier, earlier, later):                  # naming it once leaves a record. It is still a purchase
                named = self.run_cli([*both, "--fill-gaps", code, "--max-credits", "60", "--recover-batch", "sample1"])
                self.assertEqual((named["batch_id"], self.journal("SELECT count(*) FROM pending WHERE batch_id IS NULL")),
                                 ("sample1", [(2,)]))
            again = self.fill([*BASE, "--with-posts"], self.approve("--with-posts"))
        self.assertEqual(([e["code"] for e in again["errors"]], len(self.orders)), (["submission_unconfirmed"], 2))

    def test_unrelated_approval_cannot_close_an_order_even_after_fifteen_minutes(self):
        """A timeout never authorizes a different approval to settle an unknown submission."""
        with patch("time.time", return_value=1800000000):
            code = self.approve("--with-posts")
            self.lost = True
            own = self.run_cli(["--tier", "sba", *BASE, "--with-posts", "--max-credits", "60"])
            self.assertEqual([e["code"] for e in own["errors"]], ["submission_unconfirmed"])
            self.lost = False
            named = [*BASE, "--with-posts", "--fill-gaps", code, "--max-credits", "60", "--recover-batch", "sample1"]
            self.assertEqual((self.run_cli(named)["batch_id"], self.journal("SELECT count(*) FROM pending")), ("sample1", [(1,)]))
        with patch("time.time", return_value=1800000000 + 901):
            self.assertEqual((self.run_cli(named)["batch_id"], self.journal("SELECT count(*) FROM pending")), ("sample1", [(1,)]))
            again = self.run_cli(["--tier", "sba", *BASE, "--with-posts", "--max-credits", "60"])
        self.assertEqual((again["errors"][0]["code"], len(self.orders)), ("submission_unconfirmed", 1))

    def test_naming_an_old_batch_never_settles_another_approval_in_flight(self):
        """A submission without a batch yet belongs to the approval that made it. Nobody else may close its receipt."""
        from yichen_research.providers.social_sba.receipts import ReceiptStore
        with patch("time.time", return_value=1800000000):
            both, earlier, later = self.two_approvals()
            self.assertEqual(self.fill(both, earlier)["status"], "queued")
        with patch("time.time", return_value=1800000100):
            self.run_cli(["batch", "sample1", "--wait"])
        acknowledge, raced = ReceiptStore.acknowledge, []

        def interrupted(store, *args, **kwargs):
            if not raced:                                               # accepted by the service, not yet written down
                raced.append(True)
                again = self.run_cli([*both, "--fill-gaps", earlier, "--max-credits", "60", "--recover-batch", "sample1"])
                self.assertEqual(again["batch_id"], "sample1")
            return acknowledge(store, *args, **kwargs)

        with patch("time.time", return_value=1800000200), patch.object(ReceiptStore, "acknowledge", interrupted):
            second = self.fill([*BASE, "--with-posts"], self.approve("--with-posts"))
        self.assertEqual((second["batch_id"], second["status"], self.calls.count("/v1/profiles")), ("sample2", "queued", 2))
        self.assertEqual(self.journal("SELECT batch_id, count(*) FROM pending GROUP BY batch_id"), [("sample2", 2)])
        self.assertEqual(self.journal("SELECT DISTINCT delivered FROM purchases WHERE batch='sample2'"), [(None,)])
        with patch("time.time", return_value=1800000300):
            third = self.run_cli([*both, "--quote-gaps", later.rsplit(".", 4)[0]])["confirmation"]
            result = self.fill(both, third)
        self.assertEqual((result["batch_id"], self.calls.count("/v1/profiles")), ("sample2", 2))

    def state_file(self):
        return os.path.join(os.environ["YICHEN_RESEARCH_STATE_DIR"], "paid-batches.sqlite3")

    def test_one_confirmation_orders_under_one_key_wherever_it_is_run(self):
        """The key comes from the confirmation alone. Another directory, with another history, sends the same order."""
        with patch("time.time", return_value=1800000000):
            earlier = self.run_cli(["--tier", "sba", *BASE, "--with-posts", "--max-credits", "60"])   # an ordinary order
            self.assertEqual(earlier["batch_id"], "sample1")
        with patch("time.time", return_value=1800000100):
            self.run_cli(["batch", "sample1", "--wait"])
        with patch("time.time", return_value=1800000200):
            code = self.approve("--with-posts")
            first = self.fill([*BASE, "--with-posts"], code)                     # sent without waiting
            self.assertEqual((first["batch_id"], first["status"]), ("sample2", "queued"))
            os.unlink(self.state_file())                                         # another machine: none of this history
            again = self.run_cli(["profiles", TARGET, "--with-posts", "--fill-gaps", code, "--max-credits", "60"])   # and it waits
        self.assertEqual((again["batch_id"], again["status"], again["billing"]["new_charged_credits"],
                          again["billing"]["idempotent_replayed"]), ("sample2", "completed", 0, True))
        keys, bodies = zip(*self.orders[1:])
        self.assertEqual((len(keys), len(set(keys)), bodies[0], len(self.sent)), (2, 1, bodies[1], 2))
        self.assertIs(bodies[0]["wait"], False)                                  # the body never differs by how the caller waits

    def unread_order_of_an_earlier_release(self, *flags):
        """An order placed under the caller's own key by 0.8.0: one receipt, and nothing that tells its request."""
        own = self.run_cli(["--tier", "sba", *BASE, *flags, "--max-credits", "60", "--idempotency-key", "own-key-1"])
        self.assertEqual(own["status"], "queued")
        self.journal("DELETE FROM purchases")
        return own["batch_id"]

    def test_an_unread_order_of_an_earlier_release_is_read_before_anything_is_bought(self):
        with patch("time.time", return_value=1800000000):
            code = self.approve("--with-posts")
            elsewhere = self.two_approvals("youtube:@foo1")
            batch = self.unread_order_of_an_earlier_release("--with-posts")
            for command, approval in (([*BASE, "--with-posts"], code), (elsewhere[0], elsewhere[1])):
                refused = self.fill(command, approval)
                self.assertEqual((refused.get("code"), len(self.orders)), ("reconcile_required", 1))
                self.assertIn(batch, refused["error"])
        with patch("time.time", return_value=1800000100):
            self.run_cli(["batch", batch, "--wait"])
            # Read after these approvals were issued: what it held cannot be ruled out for them.
            self.assertEqual((self.fill([*BASE, "--with-posts"], code).get("code"), len(self.orders)), ("quote_expired", 1))
        with patch("time.time", return_value=1800000200):
            fresh = self.fill([*BASE, "--with-posts"], self.approve("--with-posts"))
        self.assertEqual((fresh["batch_id"], len(self.orders)), ("sample2", 2))

    def test_an_order_of_an_earlier_release_with_two_receipts_under_its_own_key_is_unknown_too(self):
        """The auto tier wrote two receipts for a part it bought, both under the caller's key. Neither names the request."""
        both = ["profiles", TARGET, "youtube:@other", "--with-posts", "--no-wait"]
        found = [NormalizedItem("social", "social_free", "youtube", "profile", "https://www.youtube.com/@other",
                                title="Other", metrics={"posts": 1})]

        def one_fails(action, platform, value, *, options):
            if value == "@other":
                return list(found), {}, {}
            raise PublicSourceError("fetch_failed", "synthetic failure")

        with patch("time.time", return_value=1800000000):
            code = self.approve("--with-posts")
            with patch.object(SocialFreeProvider, "_fetch_one", side_effect=one_fails):
                self.run_cli(["--tier", "auto", *both, "--max-credits", "120", "--idempotency-key", "own-key-1"])
            self.assertEqual((len(self.orders), self.journal("SELECT count(*) FROM pending")), (1, [(2,)]))
            self.journal("DELETE FROM purchases")
            refused = self.fill([*BASE, "--with-posts"], code)
        self.assertEqual((refused.get("code"), len(self.orders)), ("reconcile_required", 1))

    def test_legacy_unknown_requires_proof_even_after_a_quarter_hour(self):
        """Accepted under the caller's key, its batch never written down. A timeout is never proof that it was not accepted."""
        with patch("time.time", return_value=1800000000):
            code = self.approve("--with-posts")
            self.lost = True
            self.run_cli(["--tier", "sba", *BASE, "--with-posts", "--max-credits", "60", "--idempotency-key", "own-key-1"])
            self.lost = False
            self.journal("DELETE FROM purchases")
            refused = self.fill([*BASE, "--with-posts"], code)
            self.assertEqual((refused.get("code"), len(self.orders)), ("reconcile_required", 1))
        with patch("time.time", return_value=1800000000 + 600):
            self.assertEqual(self.fill([*BASE, "--with-posts"], self.approve("--with-posts")).get("code"), "reconcile_required")
            waiting = self.approve("--with-posts")
        with patch("time.time", return_value=1800000000 + 901):
            # Issued while that order could still be answered: it cannot be ruled out for this approval.
            self.assertEqual((self.fill([*BASE, "--with-posts"], waiting).get("code"), len(self.orders)), ("reconcile_required", 1))
            fresh = self.fill([*BASE, "--with-posts"], self.approve("--with-posts"))
        self.assertEqual((fresh["code"], len(self.orders)), ("reconcile_required", 1))

    def test_unread_legacy_order_requires_delivery_even_after_two_days(self):
        with patch("time.time", return_value=1800000000):
            self.unread_order_of_an_earlier_release("--with-posts")
            self.assertEqual(self.fill([*BASE, "--with-posts"], self.approve("--with-posts")).get("code"), "reconcile_required")
        with patch("time.time", return_value=1800000000 + 2 * 86400 + 1):
            self.assertEqual(self.fill([*BASE, "--with-posts"], self.approve("--with-posts"))["code"], "reconcile_required")
            self.assertEqual(len(self.orders), 1)
            self.run_cli(["batch","sample1","--wait"])
        with patch("time.time", return_value=1800000000 + 2 * 86400 + 2):
            self.assertEqual(self.fill([*BASE, "--with-posts"], self.approve("--with-posts"))["batch_id"], "sample2")

    def test_a_receipt_of_an_earlier_release_that_names_its_request_stops_nothing_else(self):
        with patch("time.time", return_value=1800000000):
            both, earlier, later = self.two_approvals()
            other = self.two_approvals("youtube:@foo1")
            self.assertEqual(self.fill(both, earlier)["status"], "queued")
            self.journal("DELETE FROM purchases")                      # the two receipts a supplement of 0.8.0 left
            self.assertEqual(self.fill(other[0], other[1])["batch_id"], "sample2")
            self.assertEqual((self.fill(both, later)["batch_id"], len(self.orders)), ("sample1", 2))

    def test_an_approval_older_than_the_delivery_records_must_be_quoted_again(self):
        """A journal written by 0.8.0 holds receipts but not what was delivered. It cannot vouch for an older approval."""
        with patch("time.time", return_value=1800000000):
            both, earlier, later = self.two_approvals()
        self.journal("CREATE TABLE pending (account TEXT, fingerprint TEXT, operation TEXT, batch_id TEXT, "
                     "PRIMARY KEY (account, fingerprint))")
        with patch("time.time", return_value=1800000050):
            refused = self.fill(both, later)
        self.assertEqual((refused.get("code"), refused.get("batch_id"), len(self.orders)), ("quote_expired", None, 0))
        with patch("time.time", return_value=1800000060):
            # The moment the records began is fixed. It does not move with each run.
            self.assertEqual(self.fill(both, earlier).get("code"), "quote_expired")
            fresh = self.fill([*BASE, "--with-posts"], self.approve("--with-posts"))
        self.assertEqual((fresh["batch_id"], len(self.orders)), ("sample1", 1))

    def test_after_an_upgrade_a_recorded_delivery_is_read_back_and_only_an_unknown_one_needs_a_new_quote(self):
        """The receipt 0.8.0 left behind is delivered by this release. Its approval is served, another old one is not."""
        with patch("time.time", return_value=1800000000):
            both, earlier, later = self.two_approvals("youtube:@foo1")
            details_only = self.approve("--no-posts")
            self.assertEqual(self.fill(both, earlier)["status"], "queued")
        for table in ("purchases", "journal"):
            self.journal("DROP TABLE " + table)                        # what 0.8.0 would have left: receipts only
        with patch("time.time", return_value=1800000050):
            self.run_cli(["batch", "sample1", "--wait"])
            result = self.fill(both, later)
            self.assertEqual((result["batch_id"], result["billing"]["new_charged_credits"]), ("sample1", 0))
            other = self.run_cli([*BASE, "--no-posts", "--fill-gaps", details_only, "--max-credits", "25"])
            self.assertEqual((other.get("code"), len(self.orders)), ("quote_expired", 1))
            self.assertEqual(self.journal("SELECT count(*) FROM pending"), [(0,)])
        with patch("time.time", return_value=1800000060):
            fresh = self.run_cli([*BASE, "--no-posts", "--fill-gaps", self.approve("--no-posts"), "--max-credits", "25"])
        self.assertEqual((fresh["batch_id"], len(self.orders)), ("sample2", 2))

    def test_a_new_journal_accepts_an_approval_issued_before_its_first_use(self):
        with patch("time.time", return_value=1800000000):
            both, earlier, later = self.two_approvals()
        with patch("time.time", return_value=1800000050):
            self.assertEqual((self.fill(both, later)["batch_id"], len(self.orders)), ("sample1", 1))
            self.assertEqual((self.fill(both, earlier)["batch_id"], len(self.orders)), ("sample1", 1))

    def test_an_order_accepted_under_its_own_key_blocks_the_approval_before_its_batch_is_written(self):
        from yichen_research.providers.social_sba.receipts import ReceiptStore
        code = self.approve("--with-posts")
        acknowledge, raced, seen = ReceiptStore.acknowledge, [], []

        def interrupted(store, *args, **kwargs):
            if not raced:                                               # accepted by the service, not yet written down
                raced.append(True)
                seen.append(self.fill([*BASE, "--with-posts"], code))
            return acknowledge(store, *args, **kwargs)

        with patch.object(ReceiptStore, "acknowledge", interrupted):
            own = self.run_cli(["--tier", "sba", *BASE, "--with-posts", "--max-credits", "60", "--idempotency-key", "own-key-1"])
        self.assertEqual((own["batch_id"], len(self.orders)), ("sample1", 1))
        self.assertEqual([e["code"] for e in seen[0]["errors"]], ["submission_unconfirmed"])
        result = self.fill([*BASE, "--with-posts"], code)              # written down a moment later
        self.assertEqual((result["batch_id"], result["billing"]["new_charged_credits"], len(self.orders)), ("sample1", 0, 1))

    def test_a_batch_named_while_still_in_flight_is_remembered_for_its_request(self):
        """No local receipt, and the named batch cannot be checked yet. Whoever delivers it later, it is not bought again."""
        both, earlier, later = self.two_approvals()
        self.settled = False
        named = self.run_cli([*both, "--fill-gaps", earlier, "--max-credits", "60", "--recover-batch", "sample"])
        self.assertEqual((named["status"], named["batch_id"]), ("queued", "sample"))
        self.settled = True
        self.run_cli(["batch", "sample", "--wait"])
        for code in (later, earlier):
            result = self.fill(both, code)
            self.assertEqual((result["batch_id"], result["billing"]["new_charged_credits"]), ("sample", 0))
        self.assertFalse(self.sent)

    def test_a_named_batch_is_on_record_before_it_is_read(self):
        """While one approval is still reading the batch it named, another approval of the request must find it."""
        from yichen_research.providers.social_sba.adapter import SocialBatchProvider
        both, earlier, later = self.two_approvals()
        read, raced, meanwhile = SocialBatchProvider.fetch_batch, [], []

        def slow(provider, *args, **kwargs):
            if not raced:
                raced.append(True)
                meanwhile.append(self.fill(both, later))
            return read(provider, *args, **kwargs)

        with patch.object(SocialBatchProvider, "fetch_batch", slow):
            named = self.run_cli([*both, "--fill-gaps", earlier, "--max-credits", "60", "--recover-batch", "sample"])
        self.assertEqual((named["batch_id"], meanwhile[0]["batch_id"], meanwhile[0]["billing"]["new_charged_credits"]),
                         ("sample", "sample", 0))
        self.assertFalse(self.sent)

    def test_a_named_batch_stays_on_record_when_the_wait_for_it_is_cut_short(self):
        from yichen_research.providers.social_sba.client import SocialBatchClient
        both, earlier, later = self.two_approvals()
        self.settled = False
        with patch.object(SocialBatchClient, "wait_for_batch", return_value={"batch_id": "sample", "_poll_interrupted": "timeout"}):
            cut = self.run_cli([*both[:-1], "--fill-gaps", earlier, "--max-credits", "60", "--recover-batch", "sample"])
        self.assertNotEqual(cut["status"], "completed")
        self.settled = True
        self.run_cli(["batch", "sample", "--wait"])
        self.assertEqual((self.fill(both, later)["batch_id"], len(self.orders)), ("sample", 0))

    def test_forgetting_a_wrongly_named_batch_leaves_the_request_it_does_belong_to(self):
        """One batch named for two requests. Only the one it does not answer loses it."""
        both, earlier, later = self.two_approvals()
        wrong = self.two_approvals("youtube:@foo1")
        self.settled = False
        for command, code in ((wrong[0], wrong[1]), (both, earlier)):
            self.assertEqual(self.run_cli([*command, "--fill-gaps", code, "--max-credits", "60", "--recover-batch", "sample"])["status"],
                             "queued")
        self.assertEqual(self.claims(), (2, 4))
        self.settled = True                                             # its rows are the fixture account's
        mismatch = self.fill(wrong[0], wrong[2])
        self.assertEqual([e["code"] for e in mismatch["errors"]], ["supplement_target_mismatch"])
        self.assertEqual(self.claims(), (1, 2))                         # both names of the wrong claim are gone
        self.assertEqual((self.fill(both, later)["batch_id"], len(self.orders)), ("sample", 0))

    def test_a_delivered_batch_stays_on_record_when_it_cannot_be_read_again(self):
        """Only a claim that was never checked is dropped. What was read and delivered is evidence."""
        both, earlier, later = self.two_approvals()
        named = [*both, "--fill-gaps", earlier, "--max-credits", "60", "--recover-batch", "sample"]
        self.assertEqual(self.run_cli(named)["count"], 1)
        self.gone = True
        self.assertEqual([e["code"] for e in self.run_cli(named)["errors"]], ["batch_unavailable"])
        self.assertEqual(self.journal("SELECT DISTINCT batch, delivered IS NOT NULL FROM purchases"), [("sample", 1)])
        self.assertEqual(self.claims(), (1, 2))
        unread = self.fill(both, later)
        self.assertEqual(([e["code"] for e in unread["errors"]], len(self.orders)), (["batch_unavailable"], 0))
        self.gone = False
        self.assertEqual((self.fill(both, later)["batch_id"], len(self.orders)), ("sample", 0))

    def test_a_batch_number_is_checked_before_anything_is_written(self):
        both, earlier, later = self.two_approvals()
        for odd in ("x ", " sample", "sam ple", "", "sample/../x", "s" * 200):
            with self.subTest(batch=odd):
                refused = self.run_cli([*both, "--fill-gaps", earlier, "--max-credits", "60", "--recover-batch", odd])
                self.assertEqual(refused.get("error"), "Check the original batch ID.")
        self.assertFalse(os.path.exists(self.state_file()) and self.journal("SELECT count(*) FROM purchases")[0][0])
        self.assertEqual((self.fill(both, later)["batch_id"], len(self.orders)), ("sample1", 1))

    def test_a_batch_named_in_vain_leaves_no_record(self):
        both, earlier, later = self.two_approvals()
        self.owner = ("youtube", "youtube:@someone_else")              # readable at once, and not this request's
        named = self.run_cli([*both, "--fill-gaps", earlier, "--max-credits", "60", "--recover-batch", "sample"])
        self.assertEqual([e["code"] for e in named["errors"]], ["supplement_target_mismatch"])
        self.assertEqual(self.journal("SELECT count(*) FROM purchases"), [(0,)])
        self.assertEqual((self.fill(both, later)["batch_id"], len(self.orders)), ("sample1", 1))

    def test_a_batch_whose_rows_did_not_all_arrive_is_not_judged(self):
        """A page that was cut short says nothing about whose batch it is. The claim stays until it can be read."""
        both, earlier, later = self.two_approvals()
        self.settled = False
        self.assertEqual(self.run_cli([*both, "--fill-gaps", earlier, "--max-credits", "60", "--recover-batch", "sample"])["status"],
                         "queued")
        self.cut = True
        for command in ([*both, "--fill-gaps", later, "--max-credits", "60"],
                        [*both, "--fill-gaps", earlier, "--max-credits", "60", "--recover-batch", "sample"]):
            incomplete = self.run_cli(command)
            self.assertNotIn("supplement_target_mismatch", [e["code"] for e in incomplete["errors"]])
            self.assertEqual((incomplete["count"], self.claims()), (0, (1, 2)))
        self.cut, self.settled = False, True
        self.run_cli(["batch", "sample", "--wait"])
        self.assertEqual((self.fill(both, later)["batch_id"], len(self.orders)), ("sample", 0))

    def test_a_wrongly_named_batch_is_forgotten_once_it_can_be_read(self):
        both, earlier, later = self.two_approvals()
        self.settled, self.owner = False, ("youtube", "youtube:@someone_else")
        named = self.run_cli([*both, "--fill-gaps", earlier, "--max-credits", "60", "--recover-batch", "sample"])
        self.assertEqual(named["status"], "queued")
        self.settled = True
        wrong = self.fill(both, later)                                  # its rows are another account's
        self.assertEqual(([e["code"] for e in wrong["errors"]], len(self.orders)), (["supplement_target_mismatch"], 0))
        self.assertEqual(self.journal("SELECT count(*) FROM purchases"), [(0,)])
        self.assertEqual((self.fill(both, later)["batch_id"], len(self.orders)), ("sample1", 1))

    def test_a_batch_bought_here_is_never_forgotten_when_its_rows_look_wrong(self):
        """Only a batch someone named can be dropped. One that was paid for stays on record until it is reconciled."""
        both, earlier, later = self.two_approvals()
        self.assertEqual(self.fill(both, earlier)["status"], "queued")
        self.run_cli(["batch", "sample1", "--wait"])
        self.sent["sample1"] = ["youtube:@someone_else"]               # the service now answers with other rows
        for attempt in range(2):
            wrong = self.fill(both, later)
            self.assertEqual(([e["code"] for e in wrong["errors"]], len(self.orders)), (["supplement_target_mismatch"], 1), attempt)
        self.assertEqual(self.journal("SELECT DISTINCT batch FROM purchases"), [("sample1",)])

    def test_an_order_under_way_is_never_forgotten_when_its_rows_look_wrong(self):
        """Bought here under the caller's own key and not delivered yet. Rows that look wrong do not free the request."""
        code = self.approve("--with-posts")
        own = self.run_cli(["--tier", "sba", *BASE, "--with-posts", "--max-credits", "60", "--idempotency-key", "own-key-1"])
        self.assertEqual((own["status"], own["batch_id"]), ("queued", "sample1"))
        self.sent["sample1"] = ["youtube:@someone_else"]
        for attempt in range(2):
            wrong = self.fill([*BASE, "--with-posts"], code)
            self.assertEqual(([e["code"] for e in wrong["errors"]], len(self.orders)), (["supplement_target_mismatch"], 1), attempt)
        self.assertEqual(self.journal("SELECT batch, origin FROM purchases"), [("sample1", "order")])

    def test_an_interrupt_before_anything_is_sent_releases_the_reservation(self):
        from yichen_research.providers.social_sba.adapter import SocialBatchProvider
        both, earlier, later = self.two_approvals()
        with patch.object(SocialBatchProvider, "checked_quote", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt), redirect_stdout(io.StringIO()):
            cli.main([*both, "--fill-gaps", earlier, "--max-credits", "60"])
        self.assertEqual((self.journal("SELECT count(*) FROM pending"), self.journal("SELECT count(*) FROM purchases")),
                         ([(0,)], [(0,)]))
        self.assertEqual((self.fill(both, later)["batch_id"], len(self.orders)), ("sample1", 1))

    def test_a_part_bought_by_the_auto_tier_is_not_taken_for_the_whole_approval(self):
        """Auto bought the one account it could not read. An approval for both accounts is another request."""
        both = ["profiles", TARGET, "youtube:@other", "--with-posts", "--no-wait"]
        found = [NormalizedItem("social", "social_free", "youtube", "profile", "https://www.youtube.com/@other",
                                title="Other", metrics={"posts": 1}),
                 NormalizedItem("social", "social_free", "youtube", "post", "https://www.youtube.com/watch?v=U14gMv-ZZeI",
                                title="A post")]

        def one_fails(action, platform, value, *, options):
            if value == "@other":
                return list(found), {}, {}
            raise PublicSourceError("fetch_failed", "synthetic failure")

        self.settled = False
        with patch.object(SocialFreeProvider, "_fetch_one", side_effect=one_fails):
            self.run_cli(["--tier", "auto", *both, "--max-credits", "120"])
        self.assertEqual([len(targets) for targets in self.sent.values()], [1])
        with patch.object(SocialFreeProvider, "_fetch_one", side_effect=timeout):
            plan = self.run_cli(["--tier", "free", *both, "--review-gaps"])["follow_up"]["plan"]
        code = self.run_cli([*both, "--quote-gaps", plan])["confirmation"]
        whole = [*both, "--fill-gaps", code, "--max-credits", "120"]
        # In flight, then settled but not yet delivered: the part is reported, never bought again and never bound.
        self.assertEqual(self.run_cli(whole)["status"], "queued")
        self.settled = True
        unmatched = self.run_cli(whole)
        self.assertEqual([e["code"] for e in unmatched["errors"]], ["supplement_target_mismatch"])
        self.assertEqual((len(self.orders), self.journal("SELECT count(*) FROM gap_history"),
                          self.journal("SELECT count(*) FROM gap_alias")), (1, [(0,)], [(0,)]))
        self.run_cli(["batch", "sample1", "--wait"])
        # Once that part is delivered the approval for both is an ordinary purchase, made once.
        bought = self.run_cli(whole)
        self.assertEqual((bought["batch_id"], bought["supplement_inputs"], len(self.sent["sample2"])), ("sample2", [1, 2], 2))
        again = self.run_cli(whole)
        self.assertEqual((again["batch_id"], again["billing"]["new_charged_credits"], again["count"]), ("sample2", 0, 2))
        self.assertEqual(self.calls.count("/v1/profiles"), 2)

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
                     ["--tier", "auto", "--tier", "sba", *fill, "--max-credits", "60"],
                     [*fill, "--max-credits", "60", "--tier", "auto", "--tier", "sba"]):
            with self.subTest(argv=argv[3:]), self.assertRaises(SystemExit), patch("sys.stderr", io.StringIO()), \
                    redirect_stdout(io.StringIO()):
                cli.main(argv)
        self.assertFalse(self.calls)
        # One value written twice says one thing. Only two different values are ambiguous.
        review = [*BASE, "--with-posts", "--review-gaps"]
        for argv in (["--tier", "free", "--tier", "free", *review], [*review, "--tier", "free", "--tier", "free"],
                     ["--tier", "free", "--tier", "free", *review, "--tier", "free"]):
            with self.subTest(argv=argv), patch.object(SocialFreeProvider, "_fetch_one", side_effect=timeout):
                self.assertEqual(self.run_cli(argv)["follow_up"]["plan"], plan)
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
