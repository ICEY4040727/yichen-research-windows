"""The packaged guide and the command line must describe the same public contract."""
import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import unittest
from unittest.mock import Mock, patch

from yichen_research.cli import main, build_parser
from yichen_research.core.doctor import run_doctor, render_doctor_markdown
from yichen_research.core.interface import NormalizedItem, ResearchEnvelope
from yichen_research.core.registry import default_registry
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.catalog import ALL_SOCIAL_PLATFORMS, PLATFORM_FUNCTION_MATRIX
from yichen_research.providers.social_official.adapter import SocialOfficialProvider
from yichen_research.providers.social_tiered.router import TieredSocialProvider


def call(*args):
    buf=io.StringIO()
    with contextlib.redirect_stdout(buf),contextlib.redirect_stderr(buf):
        try:
            code=main(list(args))
        except SystemExit as ex:
            code=ex.code
    return code,buf.getvalue()


class AccessGuideTests(unittest.TestCase):
    def test_setup_is_static_and_runnable_for_all_16(self):
        with patch("yichen_research.cli._autoload_dotenv",side_effect=AssertionError("no config read")), \
                patch("yichen_research.cli.default_registry",side_effect=AssertionError("no provider init")):
            rc,text=call("setup")
        self.assertEqual(rc,0)
        info=json.loads(text)
        self.assertEqual(set(info["platforms"]),set(ALL_SOCIAL_PLATFORMS))
        parser=build_parser()
        for name,row in info["platforms"].items():
            with self.subTest(name=name):
                self.assertEqual(row["free_actions"],PLATFORM_FUNCTION_MATRIX[name]["free"])
                self.assertEqual(row["native"],PLATFORM_FUNCTION_MATRIX[name]["native"])
                self.assertEqual(row["limited"],PLATFORM_FUNCTION_MATRIX[name]["limited"])
                self.assertTrue(row["sources"] and row["limits"])
                args=parser.parse_args(shlex.split(row["example"])[1:])
                self.assertEqual(args.tier,"free")
                self.assertTrue(args.command)
                for item in row["official"]:
                    self.assertEqual(parser.parse_args(shlex.split(item["example"])[1:]).tier,"official")
                    self.assertTrue(item["requirements"])
        self.assertNotIn("/Users/",text)
        _,md=call("setup","meta","--format","markdown")
        self.assertEqual(md.count("10/2332002"),1)
        self.assertIn("受限入口",md)
        self.assertIn("Facebook 和 Instagram",md)
        self.assertIn("instagram:technology",md)
        self.assertIn("facebook:technology",md)
        self.assertIn("META_IG_USER_ID",md)
        self.assertIn("yt-dlp",str(info["platforms"]["youtube"]))
        self.assertIn("非商业",str(info["platforms"]["reddit"]))

    def test_setup_guide_is_packaged_and_generated_from_same_source(self):
        root=Path(__file__).resolve().parents[1]
        p=root/"skills"/"yichen-research"/"references"/"access-guide.md"
        rc,text=call("setup","--format","markdown")
        self.assertEqual(rc,0)
        self.assertEqual(p.read_text(),text)
        self.assertIn("references/access-guide.md",(root/"scripts"/"package_skill.py").read_text())

    def test_meta_ad_and_business_discovery_setup_are_separate(self):
        rc,text=call("setup","meta")
        self.assertEqual(rc,0)
        info=json.loads(text)["platforms"]
        self.assertEqual(set(info),{"instagram","facebook"})
        ig={row["operation"]:row for row in info["instagram"]["official"]}
        self.assertEqual(ig["ads"]["requirements"],["META_GRAPH_ACCESS_TOKEN"])
        self.assertIn("META_IG_USER_ID",ig["profile"]["requirements"])
        self.assertNotIn("META_IG_USER_ID",str(info["facebook"]))
        _,guide=call("setup","facebook","--format","markdown")
        for value in ("--region","真实","中国大陆","手机号","10/2332002","190",
                      "近一年","近七年","https://www.facebook.com/ads/library/"):
            self.assertIn(value,guide)

    def test_aliases_invalid_and_secret_safety(self):
        with patch.dict(os.environ,{"THREADS_ACCESS_TOKEN":"do-not-show-value","REDDIT_CLIENT_ID":"do-not-show-id",
                                   "META_GRAPH_ACCESS_TOKEN":"never-render-example","SOCIALBATCH_API_KEY":"hidden-key"}):
            for cmd in (["setup","rednote"],["setup","视频号"],["setup","threads"],["doctor"]):
                rc,text=call(*cmd)
                self.assertEqual(rc,0)
                for value in ("do-not-show-value","do-not-show-id","never-render-example","hidden-key"):
                    self.assertNotIn(value,text)
        self.assertNotEqual(call("setup","unrecognized-source")[0],0)

    def test_missing_or_insufficient_ad_configuration(self):
        official=SocialOfficialProvider(meta_graph_token="",meta_ig_user_id="")
        router=TieredSocialProvider(official_provider=official,api_key="fixture")
        with patch.object(router,"_safe_sba_call",side_effect=AssertionError("no paid call")):
            for tier in ("auto","free","official"):
                res=router.search(["instagram:test"],tier=tier,search_type="ads",region="DE")
                self.assertEqual(res.status,"failed")
                self.assertIn("setup meta",str(res.to_public_dict()))
        env=SocialOfficialProvider(meta_graph_token="fixture",meta_ig_user_id="").fetch("profile",["instagram:test"])
        self.assertIn("META_IG_USER_ID",str(env.errors))

    def test_doctor_distinguishes_index_from_body_and_partial_configuration(self):
        reg=default_registry(api_key="")
        provider=SocialOfficialProvider(reddit_client_id="example",reddit_client_secret="",meta_graph_token="demo",
                                         meta_ig_user_id="")
        reg.get("social_tiered").official=provider
        def sample(p,action,kind,scope):
            item=NormalizedItem("social","social_free",p,kind,"https://example.org/",title="sample",extra={"content_scope":scope})
            return ResearchEnvelope("social_free","social",action,"completed",items=[item])
        free=reg.get("social_free")
        free.search=Mock(side_effect=lambda q,**kw:sample(q[0].split(":")[0],"search","search_hit","snippet"))
        free.fetch=Mock(side_effect=lambda act,t,**kw:sample(t[0].split(":")[0],act,
            {"hot":"hot_topic","profile":"profile"}.get(act,"post"),"body"))
        report=run_doctor(reg,tier="free",live=True)
        checks=report["official_keys"]["checks"]
        self.assertEqual(checks["reddit_official_oauth"]["missing"],["REDDIT_CLIENT_SECRET"])
        self.assertTrue(checks["meta_graph_and_ads"]["configured"])
        self.assertFalse(checks["meta_graph_and_ads"]["instagram_profile_configured"])
        self.assertIsNone(checks["meta_graph_and_ads"]["authorized"])
        self.assertGreater(report["free_tier"]["index_only"],0)
        self.assertFalse(report["free_tier"]["ready"])
        samples={row["platform"]:row for row in report["live_probes"]}
        for p in ("instagram","facebook","threads"):
            self.assertEqual(samples[p]["action"],"profile")
        by_platform={entry.args[0][0].split(":")[0]:entry.kwargs["read_limit"] for entry in free.search.call_args_list}
        self.assertEqual(by_platform["wechat_channels"],1)
        self.assertEqual(by_platform["wechat"],1)
        self.assertEqual(by_platform["linkedin"],0)
        self.assertEqual(report["free_tier"]["sampled_actions"],16)
        self.assertEqual(report["free_tier"]["declared_actions"],sum(len(v["free"]) for v in PLATFORM_FUNCTION_MATRIX.values()))
        self.assertIn("索引",render_doctor_markdown(report))
        self.assertIn("setup",render_doctor_markdown(report))
