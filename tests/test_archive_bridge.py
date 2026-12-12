import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from yichen_research.providers.social_local_ext.adapter import SocialLocalExtProvider
from yichen_research.providers.social_tiered.router import TieredSocialProvider


class ArchiveIntegration(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.a={"url":"https://mp.weixin.qq.com/s/a?tracking=private","title":"A","account_name":"Author",
                "published_at":"2026-11-30", "digest":"Small"}

    def test_public_article_archive_metadata_body_and_no_network(self):
        for name in ("item","copy"):
            folder=self.root/"Author"/name
            folder.mkdir(parents=True)
            (folder/"manifest.json").write_text(json.dumps({"article":self.a}))
            (folder/"article.md").write_text("# A\n\n> Author\n\nFull post about AI.")
        p=SocialLocalExtProvider(archive_path=str(self.root),xreach_bin="",local_fetcher=Mock())
        router=TieredSocialProvider(local_provider=p,api_key="fixture")
        router.sba.search=router.free.search=Mock(side_effect=AssertionError("local-only query"))
        e=router.search(["wechat:AI"],tier="local")
        self.assertEqual(len(e.items),1)
        self.assertEqual(e.items[0].text,"Full post about AI.")
        self.assertNotIn("private",json.dumps(e.to_public_dict()))
        self.assertEqual(router.search(["wechat:unavailable"],tier="local").status,"failed")
        router.sba.search.assert_not_called()
        p.local_fetcher.assert_not_called()

    def test_jsonl_and_batch_catalog_are_distinct_from_live_profile(self):
        entry=dict(self.a,content_text="Body")
        for name, source in [("test.jsonl",json.dumps(entry)+"\n"), ("batch.json",json.dumps({"catalog":[entry]}))]:
            f=self.root/name
            f.write_text(source)
            p=SocialLocalExtProvider(archive_path=str(f),auto_enabled=True,xreach_bin="")
            e=TieredSocialProvider(local_provider=p).fetch("collection",["wechat:archive"])
            self.assertEqual(e.items[0].text,"Body")
            self.assertEqual(e.items[0].extra["content_scope"], "archive_body")
            self.assertEqual(p.fetch("collection",["wechat:Other"]).status,"failed")
            self.assertEqual(p.fetch("profile",["wechat:Author"]).status,"failed")

    def test_archive_disabled_and_no_implicit_public_search(self):
        p=SocialLocalExtProvider(archive_path=str(self.root),disabled=True)
        self.assertFalse(p.can_handle("wechat","search"))
        self.assertEqual(p.search(["wechat:AI"]).status,"failed")

    def test_x_profile_without_timeline(self):
        cmd=Mock(return_value=(0,json.dumps({"screenName":"Demo","name":"Demo Person","followersCount":0}),""))
        p=SocialLocalExtProvider(xreach_bin="/mock/xreach",cmd_runner=cmd)
        e=p.fetch("profile",["x:Demo"],include_posts=False)
        self.assertEqual([i.item_type for i in e.items],["profile"])
        self.assertEqual(e.items[0].metrics["followers"],0)
        self.assertEqual(cmd.call_args.args[0][1],"user")
        self.assertEqual(cmd.call_count,1)
