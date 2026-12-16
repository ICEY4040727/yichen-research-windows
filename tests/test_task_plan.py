import unittest
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from unittest.mock import patch
from yichen_research.cli import main
from yichen_research.providers.social_sba.client import SocialBatchClient


class TaskPlan(unittest.TestCase):
    def test_guard(self):
        with patch.object(SocialBatchClient, "_request", return_value=(200, {})) as send, redirect_stdout(StringIO()):
            for target in ("wechat_mp:gh_example", "youtube:@Example", "x:example"):
                self.assertEqual(main(["--tier","sba","profiles",target,"--max-credits","900"]),2)
            args = ["quote","--action","profile","--target","wechat_mp:gh_example","--intent","只拿标题"]
            self.assertEqual(main(["--tier","free",*args]),2)
            self.assertEqual(main([*args,"--no-posts"]),2)
            send.assert_not_called()
            self.assertEqual(main(args),0)
            send.assert_called_once_with("POST","/v1/plan",json_body={"targets":["wechat_mp:gh_example"],"intent":"只拿标题"})

    def test_quote_scope(self):
        from yichen_research.core.interface import QuoteResult
        result = QuoteResult(provider_id="social_sba", action="profile", total_items=1, valid_items=1,
                             invalid_items=0, items=[dict(valid=True, effective_limit=30, billing_unit_items=30,
                                                        reserved_pages=1, target="untrusted")],
                             raw={"planning": dict(scope="profile_and_posts", directory_credits=260,
                                                   directory_max=30, message="untrusted")}).to_public_dict()
        self.assertEqual(result["planning"]["directory_credits"], 260)
        self.assertEqual(result["billing_terms"][0]["effective_limit"], 30)
        self.assertNotIn("untrusted", str(result))

    def test_contract(self):
        task = ["--target", "wechat_mp:gh_example", "--intent", "标题", "--choice", "titles"]
        paid = ["run-plan", *task, "--plan-id", "a"*64, "--request-id", "test-1234", "--max-credits", "260"]
        with patch.object(SocialBatchClient, "_request", return_value=(200, {})) as send, redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(main(["--tier", "free", "plan", *task]), 2)
            self.assertEqual(main([*paid, "--confirm"]), 2)
            self.assertEqual(main(["plan-status", "plan_../x"]), 2)
            with self.assertRaises(SystemExit):
                main(["--tier", "sba", *paid])
            self.assertEqual(main(["--tier", "sba", *paid[:-1], "0", "--confirm"]), 2)
            send.assert_not_called()
            self.assertEqual(main(["plan", *task]), 0)
            send.assert_called_once_with("POST", "/v1/plan", json_body={"targets":[task[1]], "intent":"标题", "choice":"titles"})
            self.assertEqual(main(["--tier", "sba", *paid, "--confirm"]), 0)
            self.assertEqual(send.call_args.args[1], "/v1/plan/run")
            self.assertTrue(send.call_args.kwargs["require_auth"])
            self.assertEqual(send.call_args.kwargs["json_body"]["max_credits"], 260)
            first = send.call_args
            self.assertEqual(main(["--tier", "sba", *paid, "--confirm"]), 0)
            self.assertEqual(send.call_args, first)
            self.assertEqual(main(["plan-status", "plan_example"]), 0)
            send.assert_called_with("GET", "/v1/plan/runs/plan_example", require_auth=True)

    def test_same_budget_and_reuse_quote(self):
        import json
        result = {"status": "ready", "reserved_credits": 120, "reuse_cap_credits": 0}
        options = ["--intent", "标题", "--target", "x:example", "--budget-credits", "120",
                   "--fit-budget", "--check-reuse", "--choice", "titles"]
        with patch.object(SocialBatchClient, "_request", return_value=(200, result)) as send:
            for command in (["plan"], ["quote", "--action", "profile"]):
                with redirect_stdout(StringIO()) as out:
                    self.assertEqual(main(["--tier", "sba", *command, *options]), 0)
                self.assertEqual(json.loads(out.getvalue()), result)
                send.assert_called_once_with("POST", "/v1/plan", require_auth=True, json_body={
                    "intent": "标题", "targets": ["x:example"], "budget_credits": 120,
                    "fit_budget": True, "choice": "titles"})
                send.reset_mock()

    def test_no_budget_bypass_or_unrequested_auth(self):
        with patch.object(SocialBatchClient, "_request") as send, redirect_stdout(StringIO()):
            for args in (["quote", "--action", "profile", "--budget-credits", "1"],
                         ["quote", "--action", "profile", "--limit", "5", "--budget-credits", "1"],
                         ["plan", "--budget-credits", "0"], ["plan", "--check-reuse"],
                         ["--tier", "sba", "run-plan", "--budget-credits", "1", "--max-credits", "2",
                          "--confirm", "--plan-id", "a"*64, "--request-id", "test-1234"]):
                self.assertEqual(main([*args, "--target", "x:example"]), 2)
            send.assert_not_called()

    def test_zero_reuse_is_explicit_and_never_escalates(self):
        args = ["--tier", "sba", "run-plan", "--target", "x:example", "--check-reuse",
                "--max-credits", "0", "--confirm", "--plan-id", "b"*64, "--request-id", "test-0000"]
        with patch.object(SocialBatchClient, "_request", return_value=(200, {})) as send, redirect_stdout(StringIO()):
            self.assertEqual(main(args), 0)
            send.assert_called_once_with("POST", "/v1/plan/run", require_auth=True, json_body={
                "targets": ["x:example"], "plan_id": "b"*64, "request_id": "test-0000", "max_credits": 0})

    def test_product_matrix_distinguishes_unknown_paused_and_unsupported(self):
        from yichen_research.providers.social_free.catalog import paid_availability
        matrix = paid_availability({"platforms": [
            {"platform": "youtube", "actions": ["profile", "post"], "paused_actions": ["post"]}
        ]})
        products = matrix["youtube"]["paid_products"]
        self.assertEqual(products["account_posts"], "available")
        self.assertEqual(products["transcript"], "paused")
        self.assertEqual(products["search_posts"], "unknown")
        self.assertEqual(products["search_accounts"], "unknown")
        self.assertEqual(products["collection"], "unknown")
        self.assertEqual(products["trending"], "unavailable")
        self.assertEqual(matrix["linkedin"]["paid_products"]["search_accounts"], "unavailable")
        self.assertEqual(matrix["x"]["paid_products"]["profile"], "unknown")

    def test_offline_product_states_and_markdown(self):
        import json
        with patch.object(SocialBatchClient, "status") as status:
            with redirect_stdout(StringIO()) as out:
                self.assertEqual(main(["matrix"]), 0)
            rows = json.loads(out.getvalue())["platforms"]
            self.assertEqual(len(rows), 16)
            for platform, row in rows.items():
                unavailable = set()
                if platform in {"linkedin", "wechat_channels"}:
                    unavailable.add("search_accounts")
                if platform not in {"youtube", "tiktok", "douyin", "wechat_channels"}:
                    unavailable.add("collection")
                if platform in {"instagram", "youtube", "facebook", "linkedin", "wechat", "wechat_channels"}:
                    unavailable.add("trending")
                for key, state in row["paid_products"].items():
                    self.assertEqual(state, "unavailable" if key in unavailable else "unknown", (platform, key))
            with redirect_stdout(StringIO()) as out:
                self.assertEqual(main(["matrix", "--format", "markdown"]), 0)
            self.assertIn("Paid (catalog only)", out.getvalue().splitlines()[2])
            self.assertIn("Catalog only", out.getvalue().splitlines()[-1])
            self.assertIn("matrix --live", out.getvalue().splitlines()[-1])
            status.assert_not_called()
            status.return_value = {"platforms": [{"platform": "youtube", "actions": ["profile"]}]}
            with redirect_stdout(StringIO()) as out:
                self.assertEqual(main(["matrix", "--live", "--format", "markdown"]), 0)
            self.assertIn("Paid (live)", out.getvalue())
            self.assertNotIn("catalog only", out.getvalue().lower())
