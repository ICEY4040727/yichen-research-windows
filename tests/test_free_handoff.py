"""User-facing constraints for history, external leads and free routing."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from yichen_research.cli import main
from yichen_research.core.interface import NormalizedItem
from yichen_research.core.registry import default_registry
from yichen_research.providers.social_free import discovery as d
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.free_state import FreeState


def cli(argv, data=None):
    out = StringIO()
    with redirect_stdout(out), patch("sys.stdin", StringIO(json.dumps(data))):
        rc = main(argv)
    return rc, json.loads(out.getvalue())


class PublicHandoffTests(unittest.TestCase):
    def test_plan_does_not_initialize_providers_or_load_env(self):
        with patch("yichen_research.cli.default_registry", side_effect=AssertionError), \
                patch("yichen_research.cli._autoload_dotenv", side_effect=AssertionError):
            rc, schema = cli(["--tier", "free", "search", "--query", "linkedin:engineer", "--plan"])
        self.assertEqual(rc, 0)
        self.assertEqual(schema["site_query"], "site:linkedin.com/jobs/view/ engineer")
        self.assertEqual(schema["network_requests"], 0)
        self.assertFalse(schema["input"]["results"])

    def test_public_plan_cannot_widen_or_charge(self):
        with patch("yichen_research.cli.default_registry", side_effect=AssertionError):
            for flags in (["--tier","auto","search","--query","x:word","--no-index"],
                          ["--tier","official","search","--query","x:test","--explain"],
                          ["--tier","sba","search","--query","x:test","--cache-hours","1"],
                          ["--tier","free","search","--query","instagram:lab","--search-type","ads","--plan"],
                          ["--tier","free","search","--query","linkedin:job","--location","NY","--plan"],
                          ["--tier","free","search","--query","reddit:word","--query","x:word","--plan"],
                          ["--tier","free","search","--query","x:word","--cache-hours","169"],
                          ["--tier","free","search","--query","x:word","--recheck-cache"],
                          ["--tier","auto","search","--query","x:word","--recheck-cache","--cache-hours","2"],
                          ["--tier","free","search","--query","x:word","--recheck-cache","--cache-hours","2","--read-limit","0"],
                          ["--tier","free","search","--query","weibo:word","--recheck-cache","--cache-hours","1"],
                          ["--tier","free","search","--query","x:abc","--query","reddit:abc","--recheck-cache","--cache-hours","1"],
                          ["--tier","free","search","--query","x:word","--candidates","-","--cache-hours","1"],
                          ["--tier","free","search","--query","x:word","--within","post:x:2","--plan"],
                          ["--tier","free","collection","youtube:@user","--plan"]):
                self.assertEqual(cli(flags)[0], 2, flags)

    def test_candidate_import_never_researches_or_passes_credentials(self):
        common = ["--tier","free","search","--query","weibo:news","--read-limit","0"]
        schema = cli(common + ["--plan"])[1]["input"]
        url = "https://weibo.com/2/detail/5375261008987564"
        invalid = ["https://login.weibo.com/2/detail/12", "https://weibo.com/u/123",
                   "https://weibo.com.example.org/2/detail/123", "https://example.org/",
                   "https://foo@weibo.com/2/detail/123", "http://127.0.0.1/2/detail/123",
                   "https://weibo.com/2/detail/123?xsec_token=SECRET", url + "/%2e%2e/",
                   "https://www.weibo.com:7777/2/detail/123"]
        schema["results"] = [{"url": x, "title": "news"} for x in invalid] + [
            {"url": url+"?tracking=skip", "title":"news", "description":"Bearer SECRET"},
            {"url":"https://m.weibo.cn/detail/5375261008987564","title":"news","metrics":{"views":111111}},
        ]
        reg = default_registry(api_key="fixture")
        free = reg.get("social_free")
        free.transport = Mock(side_effect=AssertionError("unexpected network"))
        paid = reg.get("social_sba")
        with patch("yichen_research.cli.default_registry", return_value=reg), \
                patch.object(paid, "search", side_effect=AssertionError("paid lookup")):
            rc, info = cli(common + ["--explain","--candidates","-"], schema)
        free.transport.assert_not_called()
        self.assertEqual((rc, info["count"], info["status"]), (0, 1, "partial"))
        self.assertEqual(info["items"][0]["canonical_url"], url)
        self.assertNotIn("SECRET", str(info))
        self.assertNotIn("111111", str(info))
        self.assertEqual([e["route"] for e in info["attempts"]], ["supplied_links"])

    def test_candidate_bounds_and_mismatched_queries_fail_before_network(self):
        argv = ["--tier","free","search","--query","reddit:r/AI ML","--candidates","-"]
        base = {"platform":"reddit","mode":"content","query":"r/AI ML","results":[]}
        with patch("yichen_research.cli.default_registry",side_effect=AssertionError):
            for updates in ({"mode":"user"}, {"query":"other"}, {"extra":"data"}, {"results":[{}]*51},
                            {"results":[{"title":"a"*270000}]}):
                self.assertEqual(cli(argv,{**base,**updates})[0], 2)
        x = {"url": "https://www.reddit.com/r/Music/comments/abcd/xyz", "title": "ML"}
        rc, info = cli(argv + ["--read-limit","0"],{**base,"results":[x]})
        self.assertEqual((rc, info["count"]), (2,0))

    def test_history_opt_in_and_exact_scope_expiry(self):
        with tempfile.TemporaryDirectory() as root:
            pool = d.MirrorHealthPool(state_dir=Path(root))
            p = SocialFreeProvider(transport=Mock(side_effect=AssertionError))
            p.discovery_pool = pool
            post = NormalizedItem("social","social_free","instagram","search_hit",
                                  "https://www.instagram.com/p/abc/",title="private phrase",text="private text")
            with patch.object(p, "_search_one", return_value=([post],{},{})):
                p.search(["instagram:private phrase"])
                self.assertFalse(pool.state.path.exists())
                p.search(["instagram:private phrase"],cache_hours=1)
            payload = pool.state.path.read_bytes()
            self.assertNotIn(b"private phrase",payload)
            self.assertNotIn(b"private text",payload)
            self.assertEqual(pool.state.path.stat().st_mode & 0o777,0o600)
            self.assertFalse(p.search(["instagram:private phrase"],no_index=True).items)
            self.assertFalse(p.search(["instagram:other"],no_index=True,cache_hours=1).items)
            env = p.search(["instagram:private phrase"],no_index=True,cache_hours=1,explain=True)
            self.assertEqual(env.status,"partial")
            self.assertEqual(env.items[0].extra["content_scope"],"historical_link")
            self.assertIn("cached_at",env.to_public_dict()["items"][0]["extra"])
            self.assertIsNone(env.items[0].title)
            self.assertIsNone(env.items[0].text)
            self.assertIn("public_index_disabled",env.coverage["warnings"])
            self.assertIn("historical_links_only",env.coverage["warnings"])
            with patch("yichen_research.providers.social_free.free_state.time.time", return_value=10**10):
                self.assertFalse(p.search(["instagram:private phrase"],no_index=True,cache_hours=168).items)

    def test_history_ignores_unverified_links_and_sensitive_parameters(self):
        with tempfile.TemporaryDirectory() as root:
            state = FreeState(Path(root))
            a = "https://www.xiaohongshu.com/explore/"
            items=[NormalizedItem("social","social_free","xiaohongshu","search_hit",a+u) for u in
                   ["abcd?xsec_token=SECRET", "bcde", "dabc", "dead#SECRET"]]
            items[1].extra["query_match"]="unverified"
            state.remember("xiaohongshu", "example", "content", items, 1)
            self.assertNotIn(b"SECRET",state.path.read_bytes())
            self.assertEqual([i.canonical_url for i in state.recover("xiaohongshu","example","content",5,1)], [a+"dabc"])
            self.assertFalse(state.recover("xiaohongshu","example","user",5,1))

    def test_corruption_and_unsafe_paths_degrade_without_overwriting_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            st=FreeState(root)
            original=root/"unchanged"
            original.write_text("preserve")
            st.path.symlink_to(original)
            st.mark("key",2000)
            self.assertTrue(st.degraded)
            self.assertEqual(original.read_text(), "preserve")
            pool=d.MirrorHealthPool(state_dir=root)
            pool.mark_limited("example", 45)
            self.assertTrue(pool.limited("example"))
            self.assertTrue(pool.state.degraded)

    def test_multiple_writers_cannot_shorten_the_longer_cooldown(self):
        with tempfile.TemporaryDirectory() as root:
            first = d.MirrorHealthPool(state_dir=Path(root),clock=lambda:1.0)
            second = d.MirrorHealthPool(state_dir=Path(root),clock=lambda:1.0)
            first.mark_limited("anysearch_anonymous",12345)
            second.mark_limited("anysearch_anonymous",5)
            self.assertEqual(second.remaining("anysearch_anonymous"),12345)
            self.assertEqual(first.remaining("anysearch_anonymous"),12345)

    def test_history_validates_the_same_urls_on_write_and_retrieval(self):
        import sqlite3
        from contextlib import closing
        with tempfile.TemporaryDirectory() as root:
            state = FreeState(Path(root))
            good = "https://www.youtube.com/watch?v=abcdefghijk"
            links = [good, good + "#secret", good + "&foo=secret", good + "?secret",
                     "https://www.youtube.com/shorts/abcdefghijk?v=secret",
                     "https://www.youtube.com/shorts/%2e%2e?secret"]
            row = NormalizedItem("social", "social_free", "youtube", "search_hit", good)
            state.remember("youtube", "term", "content", [row], 1)
            with closing(sqlite3.connect(state.path)) as db, db:
                db.execute("UPDATE history SET urls=?", (json.dumps(links + [good]),))
            out = state.recover("youtube", "term", "content", 10, 1)
            self.assertEqual([i.canonical_url for i in out], [good])

    def test_keyless_recovery_does_not_read_working_directory_dotenv(self):
        with patch("yichen_research.cli._autoload_dotenv", side_effect=AssertionError):
            rc, out = cli(["--tier", "free", "search", "--query", "facebook:test", "--no-index"])
        self.assertEqual(rc, 2)
        self.assertEqual(out["errors"][0]["code"], "public_index_disabled")

    def test_link_import_rejects_order_and_cursor_constraints(self):
        for extra in (["--sort", "latest", "--plan"], ["--sort", "popular", "--candidates", "-"],
                      ["--within", "profile:youtube:@demo", "--state-file", "unused", "--stream", "case"]):
            with patch("yichen_research.cli.default_registry", side_effect=AssertionError):
                self.assertEqual(cli(["--tier", "free", "search", "--query", "youtube:demo", *extra])[0], 2)

    def test_linkedin_post_recovery_does_not_switch_to_jobs_or_people(self):
        base = ["--tier", "free", "search", "--query", "linkedin:science", "--search-type", "posts"]
        with patch("yichen_research.cli.default_registry", side_effect=AssertionError("no registry for plans")):
            rc, info = cli(base + ["--plan"])
            self.assertEqual(rc, 0)
            self.assertIn("site:linkedin.com/posts", info["site_query"])
            self.assertNotIn("jobs", info["site_query"])
            self.assertEqual(info["input"]["mode"], "posts")
        valid = ["https://www.linkedin.com/posts/acme_science-123456789",
                 "https://www.linkedin.com/pulse/science-story"]
        invalid = ["https://www.linkedin.com/jobs/view/123456789",
                   "https://www.linkedin.com/company/science", "https://www.linkedin.com/in/scientist"]
        data = info["input"]
        data["results"] = [{"url":url,"title":"science"} for url in valid + invalid]
        rc, hits = cli(base + ["--read-limit","0","--candidates","-"], data)
        self.assertEqual(rc, 0)
        self.assertEqual([i["canonical_url"] for i in hits["items"]], valid)
        data["mode"] = "content"
        rc, jobs = cli(base[:-2] + ["--read-limit","0","--candidates","-"],data)
        self.assertEqual(rc, 0)
        self.assertEqual([i["canonical_url"] for i in jobs["items"]], invalid[:1])

    def test_post_discovery_is_explicitly_free_and_not_a_job_location_filter(self):
        with patch("yichen_research.cli.default_registry", side_effect=AssertionError("no external lookup")):
            for extra in ([],["--tier","sba"],["--tier","auto"],["--tier","official"]):
                self.assertEqual(cli(extra+["search","--query","linkedin:demo","--search-type","posts"])[0],2)
            for query, rest in (("facebook:term",[]), ("linkedin:term",["--location","Los Angeles"])):
                self.assertEqual(cli(["--tier","free","search","--query",query,"--search-type","posts",*rest,"--plan"])[0],2)
        rc, res = cli(["--tier","free","search","--query","linkedin:demo","--search-type","posts","--no-index","--explain"])
        self.assertEqual(rc, 2)
        self.assertEqual(res["errors"][0]["code"],"public_index_disabled")
        self.assertFalse(any(x["route"] == "jobs" for x in res["attempts"]))
