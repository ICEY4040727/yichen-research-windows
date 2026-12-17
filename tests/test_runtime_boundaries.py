"""Offline execution and transport boundaries. All credentials below are fixtures."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from urllib.request import ProxyHandler

from yichen_research.providers.social_free import http_utils as http
from yichen_research.providers.social_local_ext.adapter import SocialLocalExtProvider
from yichen_research.providers.social_official.adapter import SocialOfficialProvider


class RuntimeBoundaries(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"PATH": "/bin:/usr/bin"}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_retired_and_exact_hosts(self):
        retired = ("v1.apizero.cn", "api.tinyfish.ai", "agent.tinyfish.ai", "aihot.news", "api.vxtwitter.com", "vxtwitter.com", "nitter.mizuki.st", "nitter.net",
                   "poast.org", "privacydev.net", "hn.algolia.com", "tophub.today", "v2.xxapi.cn",
                   "returnyoutubedislikeapi.com", "mie.foundation", "other.mie.foundation")
        exact = ("api.search.tinyfish.ai", "api.fetch.tinyfish.ai", "api.fxtwitter.com", "nitter.mie.foundation", "arctic-shift.photon-reddit.com",
                 "www.tikwm.com", "newsnow.busiyi.world", "trends24.in", "qnmlgb.tech", "mastodon.social")
        for host in retired + tuple("other." + host for host in exact):
            with self.subTest(host=host), self.assertRaises(ValueError):
                http.validate_public_url("https://" + host, enforce_allowlist=True)
        for host in exact + ("www.googleapis.com", "graph.facebook.com", "www.youtube.com"):
            http.validate_public_url("https://" + host, enforce_allowlist=True)

    def test_policy_precedes_dns_on_every_hop(self):
        first, second = "https://x.com/a", "https://www.youtube.com/b"
        events = []

        def check(url, previous=None):
            self.assertEqual(previous, first if url == second else None)
            events.append(("policy", url))
            if url == second:
                raise ValueError("not allowed here")

        def dns(host, *_args, **_kw):
            events.append(("dns", host))
            return [(None, None, None, None, ("8.8.8.8", 443))]

        redirect = io.BytesIO(b"")
        redirect.status, redirect.headers = 302, {"Location": second}
        policy = Mock(check_hop=check)
        with patch.dict(sys.modules, {http.__package__ + ".source_policy": policy}), \
                patch.object(http.socket, "getaddrinfo", dns), patch("urllib.request.build_opener") as build:
            build.return_value.open.side_effect = [redirect, AssertionError("unexpected second request")]
            with self.assertRaisesRegex(ValueError, "not allowed here"):
                http.default_http_transport("GET", first, {}, None, 1)
            self.assertEqual(events, [("policy", first), ("dns", "x.com"), ("policy", second)])
            self.assertEqual(build.return_value.open.call_count, 1)
            self.assertTrue(any(isinstance(p, ProxyHandler) and not p.proxies for p in build.call_args.args))

    def test_actual_policy_prevents_redirect_to_unapproved_mirror(self):
        from yichen_research.providers.social_free import source_policy
        redirect = io.BytesIO(b"")
        redirect.status, redirect.headers = 302, {"Location": "https://nitter.mie.foundation/sample"}
        scope = source_policy.ReadScope(Mock(commercial=False, platform_only=True, allow_sources=[]), {})
        token = source_policy._CURRENT.set(scope)
        self.addCleanup(source_policy._CURRENT.reset, token)
        with patch.object(http.socket, "getaddrinfo", return_value=[(0, 0, 0, "", ("8.8.8.8", 443))]) as dns, \
                patch("urllib.request.build_opener") as build:
            build.return_value.open.return_value = redirect
            with self.assertRaises(source_policy.PublicSourceError):
                http.default_http_transport("GET", "https://x.com/a", {}, None, 1)
            self.assertEqual(scope.blocked, {"nitter"})
            self.assertEqual([c.args[0] for c in dns.call_args_list], ["x.com"])
            self.assertEqual(build.return_value.open.call_count, 1)

    def test_meta_redirect_does_not_expose_query_or_location(self):
        redirect = io.BytesIO(b"")
        redirect.status, redirect.headers = 302, {"Location": "https://x.com/?access_token=fixture"}
        with patch.object(http.socket, "getaddrinfo", return_value=[(0, 0, 0, "", ("8.8.8.8", 443))]), \
                patch("urllib.request.build_opener") as build:
            build.return_value.open.return_value = redirect
            result = http.default_http_transport("GET", "https://graph.facebook.com/me?access_token=fixture",
                                                 {}, None, 1, False)
            self.assertEqual(result.status, 302)
            self.assertNotIn("fixture", repr(result))
            self.assertEqual(build.return_value.open.call_count, 1)

    def test_sph_does_not_run_system_utilities_or_expose_command(self):
        for command in ("/bin/echo", "/usr/bin/printenv", "/usr/bin/true", "/usr/bin/python3 /bin/sh"):
            with self.subTest(command=command):
                p = SocialLocalExtProvider(sph_extractor_cmd=command)
                self.assertFalse(p.can_handle("wechat_channels", "post"))

    def test_local_tool_can_return_safe_metadata_alongside_an_unusable_media_url(self):
        runner = Mock(return_value=(0, '{"title":"demo","video_url":"https://cdn.invalid/v?token=fixture"}', ""))
        p = SocialLocalExtProvider(sph_extractor_cmd="/mock/sph-yuanbao", cmd_runner=runner)
        out = p.fetch("post", ["https://weixin.qq.com/sph/AbCdEf"])
        self.assertEqual([i.title for i in out.items], ["demo"])
        self.assertNotIn("fixture", str(out.to_public_dict()))

    def test_no_ambient_execution_or_relative_override(self):
        with patch.dict(os.environ, {"PATH": ".:" + str(Path.cwd()) + ":/bin"}), patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, "", "")
            self.assertFalse(http.resolve_binary("./scripts/test_offline.py"))
            self.assertFalse(SocialLocalExtProvider(xreach_bin="./bin/xreach").can_handle("x", "search"))
            self.assertFalse(SocialOfficialProvider(douyin_cli_bin="./douyin-open-cli").douyin_authorized())
            self.assertFalse(SocialOfficialProvider(zhihu_cli_bin="/bin/sh").can_handle("zhihu", "search"))
            run.assert_not_called()
            self.assertTrue(Path(http.resolve_binary("ls")).is_absolute())

    def test_child_environment_timeout_and_sensitive_options(self):
        env = {"PATH": ".:/bin:relative::/usr/bin", "HTTP_PROXY": "http://user:fixture@proxy.invalid",
               "HTTPS_PROXY": "https://proxy.invalid", "YOUTUBE_API_KEY": "fixture", "NODE_OPTIONS": "unsafe"}
        with patch.dict(os.environ, env), patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, "{}", "Cookie: sid=fixture")
            _, _, err = http.default_cmd_runner(["yt-dlp", "--version"])
            child = run.call_args.kwargs["env"]
            self.assertEqual(child["PATH"], "/bin:/usr/bin")
            self.assertFalse(any("PROXY" in key or key in {"NODE_OPTIONS", "YOUTUBE_API_KEY"} for key in child))
            self.assertNotIn("fixture", err)
            run.reset_mock()
            with self.assertRaises(ValueError):
                http.default_cmd_runner(["yt-dlp", "--cookies-from-browser", "chrome"])
            run.assert_not_called()
            run.side_effect = subprocess.TimeoutExpired(["yt-dlp", "private-query"], 1, output=b"partial")
            with self.assertRaises(subprocess.TimeoutExpired) as error:
                http.default_cmd_runner(["yt-dlp", "--version"])
            self.assertNotIn("private-query", str(error.exception))
            self.assertIsNone(error.exception.output)

    def test_sph_requires_safe_command_and_public_target(self):
        target = "https://weixin.qq.com/sph/AbCdEf"
        runner = Mock(return_value=(0, '{"title":"demo"}', ""))
        for command in ("sh -c echo", "/bin/bash -lc echo", "/usr/bin/env python -c pass",
                        "python3 -c pass", "node -e pass", "./extract", "/mock/tool --token fixture",
                        "/mock/tool --cookies-from-browser chrome", "/mock/tool --proxy=http://user:fixture@p",
                        "/mock/tool | cat", "/mock/tool --header 'Authorization: Bearer fixture'"):
            with self.subTest(command=command):
                p = SocialLocalExtProvider(sph_extractor_cmd=command, cmd_runner=runner)
                self.assertEqual(p.fetch("post", [target]).status, "failed")
                self.assertFalse(p.can_handle("wechat_channels", "post"))
                self.assertNotIn("fixture", str(p.detected_extensions()))
        runner.assert_not_called()
        p = SocialLocalExtProvider(sph_extractor_cmd="/mock/sph-yuanbao --json", cmd_runner=runner)
        for bad in ("file:///tmp/a", "http://127.0.0.1/", "https://evil.invalid/sph/A",
                    target + "?access_token=fixture", target + "?%74oken%3Dfixture"):
            self.assertEqual(p.fetch("post", ["wechat_channels:" + bad]).status, "failed")
        runner.assert_not_called()
        self.assertEqual(p.fetch("post", [target]).items[0].title, "demo")
        runner.assert_called_once_with(["/mock/sph-yuanbao", "--json", target], 30.0)

    def test_local_outputs_and_diagnostics_do_not_reveal_configuration(self):
        runner = Mock(return_value=(0, '{"title":"demo","video_url":"https://cdn.invalid/v?access_token=fixture"}', ""))
        p = SocialLocalExtProvider(sph_extractor_cmd="/private/fixture/tool --json", xreach_bin="/private/fixture/xreach",
                                   wewe_rss_base_url="http://user:fixture@localhost:4000", cmd_runner=runner)
        self.assertNotIn("fixture", str(p.detected_extensions()))
        out = p.fetch("post", ["https://weixin.qq.com/sph/AbCdEf"])
        self.assertNotIn("fixture", json.dumps(out.to_public_dict()))
        runner.side_effect = RuntimeError("failure /private/fixture/tool")
        self.assertNotIn("fixture", str(p.search(["x:ordinary"]).errors))

    def test_private_arguments_never_reach_tools(self):
        runner = Mock(return_value=(0, "[]", ""))
        x = SocialLocalExtProvider(xreach_bin="/mock/xreach", cmd_runner=runner)
        z = SocialOfficialProvider(zhihu_cli_bin="/mock/zhihu-cli", cmd_runner=runner)
        for provider, plat in ((x, "x"), (z, "zhihu")):
            for query in ("token=fixture", "Cookie: sid=fixture", "access%5Ftoken%3Dfixture", "Bearer fixture"):
                self.assertNotIn("fixture", str(provider.search([plat + ":" + query]).errors))
        for target, flags in (("ytsearch2:token=fixture", []), ("file:///tmp/a", []),
                              ("ytsearch2:query", ["--exec", "echo"]), ("ytsearch2:query", ["--config-location", "a"])):
            with self.subTest(target=target, flags=flags), self.assertRaises(ValueError):
                http.run_ytdlp_json(target, cmd_runner=runner, extra_args=flags)
        runner.assert_not_called()

    def test_redact_sensitive_headers_proxy_and_cli(self):
        for message in ("{'X-Goog-Api-Key': 'fixture'}", "X-API-Key: fixture", "Cookie: sid=fixture; id=fixture",
                        "https://user:fixture@proxy.invalid", "error --token fixture",
                        "https://site.invalid/?%61ccess_token=fixture", "client_secret=fixture"):
            with self.subTest(message=message):
                self.assertNotIn("fixture", http.redact_secrets(message))

    def test_official_tool_does_not_publish_credential_echo(self):
        runner = Mock(return_value=(0, '{"data":{"text":"Authorization: Bearer fixture"}}', ""))
        provider = SocialOfficialProvider(douyin_cli_bin="/mock/douyin-open-cli", cmd_runner=runner)
        result = provider.fetch("post", ["douyin:7400000000001"])
        self.assertNotIn("fixture", str(result.to_public_dict()))
        self.assertFalse(result.items)
        wire = Mock(side_effect=RuntimeError("transport leaked test+fixture"))
        result = SocialOfficialProvider(meta_graph_token="test+fixture", transport=wire).search(
            ["facebook:example"], search_type="ads")
        self.assertNotIn("fixture", str(result.errors))

    def test_authorized_x_fallback_and_private_local_feed(self):
        from yichen_research.providers.social_free.adapter import SocialFreeProvider
        from yichen_research.providers.social_tiered.router import TieredSocialProvider
        rss = (b'<rss xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><item>'
               b'<link>https://nitter.mie.foundation/alice/status/777#m</link><dc:creator>@alice</dc:creator>'
               b'<description>Fallback Nitter hit</description></item></channel></rss>')
        feed = Mock(return_value=http.HttpResponse(200, "", {}, b'{"items":[{"title":"Article"}]}'))
        local = SocialLocalExtProvider(auto_enabled=True, xreach_bin="/mock/xreach", local_fetcher=feed,
                                       wewe_rss_base_url="http://127.0.0.1:4000",
                                       cmd_runner=Mock(return_value=(1, "", "cookie expired")))
        free = SocialFreeProvider(transport=Mock(return_value=http.HttpResponse(200, "", {}, rss)))
        free.allow_sources = ("nitter",)
        router = TieredSocialProvider(local_provider=local, free_provider=free, api_key="")
        result = router.search(["x:FAIL_COOKIE"])
        self.assertEqual(result.status, "partial")
        self.assertEqual(result.items[0].extra["query_match"], "unverified")
        self.assertEqual(result.items[0].text, "Fallback Nitter hit")
        self.assertEqual(router.fetch("collection", ["wechat:all"]).items[0].title, "Article")
        feed.assert_called_once_with("http://127.0.0.1:4000/feeds/all.json", 12.0)

    def test_official_credentials_and_redirects(self):
        def transport(_method, url, headers, _body, _timeout, follow):
            p = urlsplit(url)
            if p.path.endswith("/channels"):
                body = {"items": [{"id": "UC1", "contentDetails": {"relatedPlaylists": {"uploads": "PL1"}}}]}
            else:
                body = {}
            return http.HttpResponse(200, url, {}, json.dumps(body).encode())

        wire = Mock(side_effect=transport)
        provider = SocialOfficialProvider(youtube_api_key="yt-fixture", meta_graph_token="meta-fixture",
                                          meta_ig_user_id="1234", transport=wire)
        provider.search(["youtube:example"])
        provider.fetch("hot", ["youtube"])
        provider.fetch("profile", ["youtube:creator", "instagram:creator"])
        provider.fetch("comments", ["youtube:dQw4w9WgXcQ"])
        provider.search(["facebook:example"], search_type="ads")
        self.assertEqual(len(wire.call_args_list), 7)
        for call in wire.call_args_list:
            _, url, headers, _, _, follow = call.args
            self.assertFalse(follow)
            if urlsplit(url).hostname == "www.googleapis.com":
                self.assertEqual(headers.get("X-Goog-Api-Key"), "yt-fixture")
                self.assertNotIn("key", parse_qs(urlsplit(url).query))
            else:
                self.assertEqual(urlsplit(url).hostname, "graph.facebook.com")
                self.assertEqual(parse_qs(urlsplit(url).query)["access_token"], ["meta-fixture"])
        wire.side_effect = RuntimeError("transport leaked raw yt-fixture and meta-fixture")
        self.assertNotIn("fixture", str(provider.search(["youtube:test", "facebook:test"]).errors))
