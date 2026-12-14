"""Exercise the CLI and actual REST serialization with an offline transport."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from yichen_research.cli import main
from yichen_research.core.registry import default_registry
from yichen_research.providers.social_sba.receipts import ReceiptStore

GH = "gh_ab123456"
TARGET = "wechat_mp:" + GH
CURSOR = "pg_" + "f" * 32


class WechatHistory(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.reg = default_registry(api_key="offline-placeholder")
        self.provider = self.reg.get("social_sba")
        self.provider.client._transport = self.transport
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    @staticmethod
    def row(status, token=None, owner=GH):
        result = {"profile": {"id": owner}, "history_status": status,
                  "recent_posts": [{"id": "11", "title": "Sample", "url": "https://mp.weixin.qq.com/s/test"}],
                  "page_token": "never-expose"}
        if token:
            result["next_cursor"] = token
        return {"target": "wechat_mp:" + owner, "platform": "wechat_mp", "result": result, "status": "completed"}

    def transport(self, method, url, headers, body, timeout):
        path = urlsplit(url).path
        params = json.loads(body) if body else {}
        self.calls.append((path, params))
        if path == "/v1/status":
            data = {"platforms": [{"platform": "wechat_mp", "actions": ["profile"], "status": "operational"}]}
        elif path == "/v1/quote":
            self.assertNotIn("Authorization", headers)
            data = {"action": "profile", "total_items": 1, "valid_items": 1, "invalid_items": 0,
                    "reserved_total_credits": 840, "estimated_total_credits": 840,
                    "items": [{"valid": True, "platform": "wechat_mp"}]}
        elif path in ("/v1/profiles", "/v1/batches/bat_test"):
            row = self.row("end") if params.get("cursor") else self.row("more", CURSOR)
            data = {"batch": {"action": "profile", "id": "bat_test", "status": "completed",
                              "total": 1, "charged_credits": 840}, "items": [row]}
        else:
            self.fail(path)
        return 200, {}, json.dumps(data).encode()

    def invoke(self, *args, code=0):
        out = StringIO()
        with patch.dict(os.environ, YICHEN_RESEARCH_STATE_DIR=self.tmp.name), \
                patch("yichen_research.cli.default_registry", return_value=self.reg), redirect_stdout(out):
            result = main(list(args))
        self.assertEqual(result, code, out.getvalue())
        self.assertNotIn("never-expose", out.getvalue())
        return out.getvalue() if "markdown" in args else json.loads(out.getvalue())

    def test_per_article_billing(self):
        url = "https://mp.weixin.qq.com/s/TSNQKkRpN1qbKsT7BvzqIw"
        def transport(method, endpoint, headers, body, timeout):
            params = json.loads(body) if body else {}
            path = urlsplit(endpoint).path
            self.calls.append((path, params))
            if path == "/v1/status":
                data = {"platforms": [{"platform":"wechat_mp","actions":["post","profile"],"status":"operational"}]}
            elif path == "/v1/quote":
                data = {"action":params["action"],"total_items":1,"valid_items":1,"invalid_items":0,
                        "reserved_total_credits":850,"estimated_total_credits":850,
                        "items":[{"valid":True,"platform":"wechat_mp","billing_unit":"article",
                                  "product_credits":{"content":275,"metrics":260,"comments":315}}]}
            else:
                entry = self.row("more",CURSOR)
                entry["result"]["articles"] = [{
                    "url":url, "content":{"title":"标题","text":"正文","author":"作者"},
                    "metrics":{"read_count":28,"watching_count":0}, "comments":[{"text":"留言","replies_count":2}],
                    "delivered":["content","metrics","comments"],"failed":[],"charged_credits":850}]
                data = {"batch":{"action":"profile" if path.endswith("profiles") else "post",
                                 "id":"bat_articles","status":"completed","total":1,"charged_credits":850},
                        "items":[entry]}
            return 200,{},json.dumps(data).encode()
        self.provider.client._transport=transport
        for command,target in (("profiles",TARGET),("posts",url)):
            result = self.invoke("--tier","sba",command,target,"--products","content,metrics,comments",
                                 "--max-credits","850")
            self.assertEqual(self.calls[-2][1]["products"],["content","metrics","comments"])
            self.assertEqual(self.calls[-1][1]["products"],self.calls[-2][1]["products"])
            self.assertEqual(result["items"][0]["metrics"]["watching_count"],0)
            self.assertEqual(result["items"][0]["text"],"正文")
            self.assertEqual(result["items"][1]["text"],"留言")
            self.assertEqual(result["items"][0]["extra"]["article_products"]["charged_credits"],850)
        self.assertEqual(self.invoke("quote","--action","profile","--target",TARGET,"--limit","100",
                                     "--products","metrics")["estimated_credits"],850)
        self.assertEqual(self.calls[-1][1]["products"],["metrics"])

    def test_unrecognized_old_quote_cannot_submit_products(self):
        error = self.invoke("--tier","sba","profiles",TARGET,"--products","content","--max-credits","9000",code=2)
        self.assertEqual(error["code"], "invalid_quote")
        self.assertFalse(any(path=="/v1/profiles" for path, _ in self.calls))

    def test_continuation_and_recovery(self):
        base = ["--tier", "sba", "profiles", "wechat:" + GH, "--history-only", "--max-credits", "840"]
        first = self.invoke(*base)
        self.assertEqual((first["article_count"], first["next_cursor"], first["has_more"]), (1, CURSOR, True))
        self.assertEqual(first["items"][-1]["canonical_url"], "https://mp.weixin.qq.com/s/test")
        self.assertIn(CURSOR, self.invoke("batch", "bat_test", "--format", "markdown"))
        self.assertEqual(self.invoke("batch", "bat_test")["billing"]["new_charged_credits"], 0)
        last = self.invoke(*base, "--cursor", CURSOR)
        self.assertEqual((last["history_status"], last["has_more"]), ("end", False))
        self.assertNotIn("next_cursor", last)
        sent = [p for path, p in self.calls if path in ("/v1/quote", "/v1/profiles")]
        self.assertEqual([p.get("cursor") for p in sent], [None, None, CURSOR, CURSOR])
        for p in sent:
            self.assertEqual((p["targets"], p["limit"], p["history_only"]), ([TARGET], 20, True))

    def test_quote_does_not_submit_and_rejects_bad_options(self):
        self.invoke("quote", "--action", "profile", "--target", GH, "--platform", "wechat",
                    "--history-only", "--cursor", CURSOR)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][1]["cursor"], CURSOR)
        self.calls.clear()
        for args in (["quote", "--action", "post", "--target", TARGET, "--history-only"],
                     ["quote", "--action", "profile", "--target", "x:example", "--history-only"],
                     ["quote", "--action", "profile", "--target", TARGET, "--cursor", "bad"],
                     ["quote", "--action", "profile", "--target", TARGET, "--cursor", CURSOR, "--target", TARGET],
                     ["--tier", "free", "profiles", TARGET, "--history-only"],
                     ["--tier", "sba", "profiles", TARGET, "--history-only", "--no-posts"],
                     ["--tier", "sba", "profiles", TARGET, "--history-only", "--limit", "51"]):
            self.invoke(*args, code=2)
        self.assertFalse(self.calls)
        self.invoke("--tier", "sba", "profiles", TARGET, "--history-only", "--max-credits", "839", code=2)
        self.assertNotIn("/v1/profiles", [p for p, _ in self.calls])

    def test_multiple_accounts_and_stalled_page(self):
        for status in ("unknown", "stalled", "end", "more"):
            rows = [self.row("more", CURSOR), self.row(status, "unsafe", "gh_another")]
            result = self.provider._to_envelope("profile", {"items": rows}, 200).to_public_dict()
            self.assertNotIn("next_cursor", result)
            one, two = result["history_pages"]
            self.assertEqual((one["input"], one["next_cursor"]), (1, CURSOR))
            self.assertEqual(two["input"], 2)
            self.assertNotIn("next_cursor", two)
            self.assertEqual(two["history_status"], "unknown" if status == "more" else status)

    def test_receipt_is_specific_to_cursor_and_mode(self):
        def fp(**opts):
            params = self.provider._submission_params("profile", opts)
            return ReceiptStore.fingerprint("profile", [TARGET], params)
        self.assertEqual(fp(), fp(history_only=False, cursor=None))
        self.assertEqual(len({fp(), fp(history_only=True), fp(cursor=CURSOR),
                              fp(history_only=True, cursor=CURSOR)}), 4)

    def test_ordinary_profile_request_is_unchanged(self):
        self.invoke("quote", "--action", "profile", "--target", "youtube:sample")
        body = self.calls[0][1]
        self.assertNotIn("cursor", body)
        self.assertNotIn("history_only", body)
