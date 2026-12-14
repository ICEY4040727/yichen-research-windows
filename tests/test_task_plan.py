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
