"""An unanswered order survives a new provider, a CLI invocation and equivalent options."""
import hashlib
import io
import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from yichen_research.cli import main
from yichen_research.core.registry import default_registry
from yichen_research.providers.social_sba.client import SocialBatchError


ARTICLE = "https://mp.weixin.qq.com/s/x"
VIDEO = "https://www.tiktok.com/@fixture/video/7106594312292453675"
QUERY = "tiktok:fixture"


class PaidOptionIdentity(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        env = patch.dict(os.environ, {"SOCIALBATCH_API_KEY": "fixture",
                                      "YICHEN_RESEARCH_STATE_DIR": directory.name}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.db_path = Path(directory.name) / "paid-batches.sqlite3"
        self.orders = []
        self.quotes = []
        self.timeout = True

    def registry(self, **options):
        reg = default_registry(**options)
        reg.get("social_sba").client._transport = self.wire
        return reg

    def wire(self, method, url, headers, body, timeout):
        path = urlsplit(url).path
        data = json.loads(body or "{}")
        if path == "/v1/status":
            payload = {"platforms": [{"platform": "wechat_mp", "actions": ["post"]},
                                     {"platform": "tiktok", "actions": ["post", "comments", "search"]}]}
        elif path == "/v1/quote":
            self.quotes.append(data)
            target = data.get("urls", [QUERY])[0]
            item = dict(platform="wechat_mp" if target == ARTICLE else "tiktok", canonical=target, valid=True)
            if data.get("products"):
                item.update(billing_unit="article", product_credits={key: 10 for key in data["products"]})
            payload = dict(action=data["action"], total_items=1, valid_items=1, invalid_items=0,
                           estimated_total_credits=20, reserved_total_credits=20, items=[item])
        elif path == "/v1/batches/old_scope":
            self.assertEqual(method, "GET")
            payload = {"batch": {"id": "old_scope", "status": "queued", "total": 1}, "items": []}
        elif path in {"/v1/posts", "/v1/search", "/v1/comments"}:
            self.assertEqual(method, "POST")
            self.assertEqual(data["max_new_hold_credits"], 20)
            self.orders.append((headers["Idempotency-Key"], data))
            if self.timeout:
                raise TimeoutError("lost order acknowledgement")
            return 202, {}, json.dumps({"batch": {"id": "new_scope", "status": "queued", "total": 1}}).encode()
        else:
            self.fail(path)
        return 200, {}, json.dumps(payload).encode()

    def python(self, action, target, **options):
        router = self.registry().get("social")
        options.update(tier="sba", max_credits=20, wait=False)
        if action == "search":
            return router.search([target], **options)
        return router.fetch(action, [target], **options)

    def assert_pending(self, result):
        self.assertEqual(len(self.orders), 1)
        self.assertEqual(result.errors[0]["code"], "submission_unconfirmed")

    def assert_cli_pending(self, *args):
        out = io.StringIO()
        with patch("yichen_research.cli._autoload_dotenv", return_value={}), \
                patch("yichen_research.cli.default_registry", self.registry), redirect_stdout(out):
            rc = main(["--tier", "sba", *args, "--max-credits", "20", "--no-wait"])
        self.assertEqual(len(self.orders), 1)
        self.assertEqual(rc, 2)
        result = json.loads(out.getvalue())
        self.assertEqual(result["errors"][0]["code"], "submission_unconfirmed")
        self.assertEqual(result["billing"]["settlement"], "unknown")

    def assert_new_scope(self, action, target, **options):
        self.timeout = False
        result = self.python(action, target, **options)
        self.assertEqual((result.status, result.batch_id), ("queued", "new_scope"))
        self.assertEqual(len(self.orders), 2)
        self.assertNotEqual(self.orders[0][0], self.orders[1][0])
        for key, expected in options.items():
            self.assertEqual(self.orders[1][1][key], expected)

    def test_python_products_then_cli_same_literal(self):
        self.assert_pending(self.python("post", ARTICLE, products=["comments", "content"]))
        self.assert_cli_pending("posts", ARTICLE, "--products", "comments,content")
        self.assert_new_scope("post", ARTICLE, products=["metrics"])

    def test_python_products_reordered(self):
        self.assert_pending(self.python("post", ARTICLE, products=["comments", "content"]))
        self.assert_pending(self.python("post", ARTICLE, products=["content", "comments"]))
        self.assertEqual(self.orders[0][1]["products"], ["content", "comments"])
        self.assertEqual(self.quotes[0]["products"], self.orders[0][1]["products"])
        self.assert_new_scope("post", ARTICLE, products=["content"])

    def test_python_fields_reordered(self):
        self.assert_pending(self.python("post", VIDEO, fields=["title", "text"]))
        self.assert_pending(self.python("post", VIDEO, fields=["text", "title"]))
        self.assert_new_scope("post", VIDEO, fields=["title"])

    def test_duplicate_products_have_one_quote_scope_and_one_order(self):
        self.assert_pending(self.python("post", ARTICLE, products=["comments", "content", "comments"]))
        self.assert_pending(self.python("post", ARTICLE, products=["content", "comments"]))
        self.assertEqual(self.orders[0][1]["products"], ["content", "comments"])
        self.assertEqual(self.quotes[0]["products"], self.orders[0][1]["products"])

    def test_comma_separated_fields_match_a_list_without_duplicates(self):
        self.assert_pending(self.python("post", VIDEO, fields="title, text,title"))
        self.assert_pending(self.python("post", VIDEO, fields=["text", "title", "text"]))
        self.assert_pending(self.python("post", VIDEO, fields=["title", "text"]))
        self.assertEqual(self.orders[0][1]["fields"], ["text", "title"])

    def test_comments_null_sort_is_popular(self):
        self.assert_pending(self.python("comments", VIDEO, sort=None))
        self.assert_cli_pending("comments", VIDEO)
        self.assert_pending(self.python("comments", VIDEO, sort="popular"))
        self.assert_pending(self.python("comments", VIDEO))
        self.assertEqual(self.orders[0][1]["sort"], "popular")
        self.assert_new_scope("comments", VIDEO, sort="latest")

    def test_search_null_sort_is_relevance(self):
        self.assert_pending(self.python("search", QUERY, sort=None))
        self.assert_pending(self.python("search", QUERY))
        self.assert_pending(self.python("search", QUERY, sort="relevance"))
        self.assert_cli_pending("search", "--query", QUERY)
        self.assertEqual(self.orders[0][1]["sort"], "relevance")
        self.assert_new_scope("search", QUERY, sort="latest")

    def legacy_order(self, batch):
        # Frozen hashes captured on 1695725 from the original options below.
        # Seeding the former tables directly also tests opening the pre-upgrade journal.
        operation = "yrs-3cbbd837b97749c0abb5ac9862fa29f7"
        original = "ee08de406b1e304972a3cf58b857a3492bbdf8cd01b9ad1c600f8d62aa211b91"
        quoted = "quoted:123d1f00b1c28e5d84336d6d488e97b188aa27030d62935c392f741ecc196d11"
        body_hash = "8677d10c5b5c742e67a4b7e0630b61dccbb95d40fc9baab374ebd885eec18ec6"
        key_hash = hashlib.sha256(operation.encode()).hexdigest()
        account = hashlib.sha256(b"fixture").hexdigest()
        now = time.time()
        with closing(sqlite3.connect(str(self.db_path))) as db, db:
            db.executescript("""
                CREATE TABLE pending (account TEXT, fingerprint TEXT, operation TEXT, batch_id TEXT,
                                      PRIMARY KEY (account, fingerprint));
                CREATE TABLE purchases (account TEXT, operation TEXT, fingerprint TEXT, batch TEXT, delivered REAL,
                                        origin TEXT, approval TEXT, created REAL,
                                        PRIMARY KEY (account, operation, fingerprint));
                CREATE TABLE dispatch (account TEXT, operation TEXT, body_hash TEXT, key_hash TEXT,
                                       generated_key TEXT, guarded INTEGER, created REAL, details TEXT,
                                       PRIMARY KEY (account, operation));
            """)
            db.execute("INSERT INTO pending VALUES (?,?,?,?)", (account, original, operation, batch))
            for name in (original, quoted):
                db.execute("INSERT INTO purchases VALUES (?,?,?,?,NULL,'order',NULL,?)",
                           (account, operation, name, batch, now))
            db.execute("INSERT INTO dispatch VALUES (?,?,?,?,?,0,?,'null')",
                       (account, operation, body_hash, key_hash, operation, now))

    def test_legacy_exact_scope_reads_existing_batch(self):
        self.legacy_order("old_scope")
        result = self.python("post", ARTICLE, products=["comments", "content"], fields=["title", "text"])
        self.assertEqual(self.orders, [])
        self.assertEqual(result.batch_id, "old_scope")
        self.assertEqual(result.status, "queued")

    def test_legacy_unknown_order_with_reordered_options_cannot_be_purchased_again(self):
        self.legacy_order(None)
        try:
            result = self.python("post", ARTICLE, products=["content", "comments"], fields=["text", "title"])
        except SocialBatchError as exc:
            self.assertEqual(exc.code, "reconcile_required")
        else:
            self.assertIn(result.errors[0]["code"], ("submission_unconfirmed", "reconcile_required"))
        self.assertEqual(self.orders, [])
