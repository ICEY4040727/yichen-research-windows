"""Cross-entry checks for accounts shared by a Python app and an agent CLI."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from yichen_research import cli
from yichen_research.core import default_registry
from yichen_research.providers.social_sba.adapter import SocialBatchProvider
from yichen_research.providers.social_tiered.router import TieredSocialProvider


class RegistryBoundaryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.calls = []
        self.orders = []
        env = patch.dict(os.environ, {"YICHEN_RESEARCH_STATE_DIR": str(self.path)})
        env.start()
        self.addCleanup(env.stop)

    def wire(self, method, url, headers, body, timeout):
        path = urlsplit(url).path
        self.calls.append(path)
        data = json.loads(body or "{}")
        if path == "/v1/status":
            status = {"platforms": [{"platform": "youtube", "actions": ["profile"]}]}
            return 200, {}, json.dumps(status).encode()
        if path == "/v1/quote":
            row = dict(platform="youtube", input=data["targets"][0], valid=True, estimated_credits=25)
            quote = dict(action="profile", total_items=1, valid_items=1, invalid_items=0,
                         duplicate_items=0, unexpanded_links=0, estimate_is_minimum=False,
                         estimated_total_credits=25, reserved_total_credits=25, items=[row])
            return 200, {}, json.dumps(quote).encode()
        if path == "/v1/profiles":
            self.orders.append((headers["Idempotency-Key"], data))
            raise TimeoutError("response lost")
        raise AssertionError(path)

    def registry(self, **kwargs):
        reg = default_registry(api_key="offline-account", **kwargs)
        reg.get("social_sba").client._transport = self.wire
        return reg

    def test_explicit_path_wins_and_does_not_create_state_on_discovery(self):
        custom = self.path / "app"
        reg = self.registry(receipt_dir=custom)
        self.assertIs(reg.get("social").sba, reg.get("social_sba"))
        self.assertEqual(reg.get("social_sba").receipt_dir, custom)
        self.assertEqual(TieredSocialProvider(receipt_dir=custom).sba.receipt_dir, custom)
        self.assertFalse(custom.exists())

    def test_same_account_lost_response_reopening_python_then_cli_cannot_rebill(self):
        def buy(reg):
            return reg.get("social").fetch(
                "profile", ["youtube:@fixture"], tier="sba", max_credits=25,
                include_posts=False, wait=False)

        self.assertEqual(buy(self.registry()).errors[0]["code"], "submission_unconfirmed")
        self.assertEqual(len(self.orders), 1)
        self.assertFalse(self.orders[0][1]["include_posts"])
        self.assertEqual(self.orders[0][1]["max_new_hold_credits"], 25)
        self.assertEqual(buy(self.registry()).errors[0]["code"], "submission_unconfirmed")
        self.assertEqual(len(self.orders), 1)
        self.assertTrue((self.path / "paid-batches.sqlite3").is_file())
        buf = StringIO()
        with patch.object(cli, "default_registry", return_value=self.registry()), \
                patch.object(cli, "_autoload_dotenv", return_value={}), redirect_stdout(buf):
            cli.main(["--tier", "sba", "profiles", "youtube:@fixture", "--no-posts",
                      "--max-credits", "25", "--no-wait"])
        self.assertEqual(json.loads(buf.getvalue())["errors"][0]["code"], "submission_unconfirmed")
        self.assertEqual(len(self.orders), 1)

    def test_custom_transport_in_auto_does_not_inherit_paid_permission(self):
        provider = SocialBatchProvider(api_key="offline-account", transport=self.wire)
        social = TieredSocialProvider(sba_provider=provider)
        with patch.object(social.official, "can_handle", return_value=False), \
                patch.object(social.local, "can_handle", return_value=False), \
                patch.object(social.free, "_fetch_one", side_effect=ValueError("offline miss")):
            result = social.fetch("profile", ["youtube:@fixture"], tier="auto",
                                  include_posts=False, wait=False)
        self.assertFalse(self.calls)
        self.assertTrue(result.errors)
