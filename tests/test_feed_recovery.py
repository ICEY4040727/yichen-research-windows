"""Bind YouTube Atom feeds and public video-tab recovery to the requested channel."""
import json
import unittest
from unittest.mock import Mock

from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.http_utils import HttpResponse


BASE = "https://www.youtube.com"
REAL = "UC" + "A"*22
OTHER = "UC" + "B"*22
VID = "xyzExample1"
USER = "@channel.test"
HOME = BASE + "/" + USER
RSS = BASE + "/feeds/videos.xml?channel_id=" + REAL


def page(tab=False, **changes):
    meta = dict(title="Channel", externalId=REAL, channelUrl=BASE+"/channel/"+REAL,
                vanityChannelUrl=HOME, rssUrl=RSS)
    meta.update(changes.get("meta", {}))
    state = {"recommendation": {"channelId": OTHER}, "metadata": {"channelMetadataRenderer": meta}}
    if tab:
        def card(vid, watch=None, kind="VIDEO"):
            nav = {"commandMetadata": {"webCommandMetadata": {"url": "/watch?v="+vid}},
                   "watchEndpoint": {"videoId": watch or vid}}
            obj = {"contentType": "LOCKUP_CONTENT_TYPE_"+kind, "contentId": vid,
                   "metadata": {"lockupMetadataViewModel": {"title": {"content": "Test clip"}}},
                   "rendererContext": {"commandContext": {"onTap": {"innertubeCommand": nav}}}}
            return {"richItemRenderer": {"content": {"lockupViewModel": obj}}}
        cards = [card("xyzExample2", VID), card("xyzExample3", kind="PLAYLIST"), card(VID), card(VID)]
        endpoint = {"browseEndpoint": {"browseId": changes.get("owner", REAL), "canonicalBaseUrl": "/"+USER},
                    "commandMetadata": {"webCommandMetadata": {"url": changes.get("tab_url", "/"+USER+"/videos")}}}
        result = {"tabRenderer": {"selected": True, "endpoint": endpoint,
                  "content": {"richGridRenderer": {"contents": cards}}}}
        tabs = [result] * changes.get("tabs", 1)
        state["contents"] = {"twoColumnBrowseResultsRenderer": {"tabs": tabs}}
    return "<script>var ytInitialData = "+json.dumps(state)+";</script>"


def feed(owner=REAL, author=REAL):
    return ('<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015">'
            f'<yt:channelId>{owner}</yt:channelId><entry><yt:videoId>{VID}</yt:videoId>'
            f'<yt:channelId>{author}</yt:channelId><title>Clip</title><author><name>Channel</name>'
            f'<uri>{BASE}/channel/{author}</uri></author></entry></feed>')


class YouTubeFeed(unittest.TestCase):
    def fetch(self, status=503, body="", *, target=USER, kind="all", first=None, fallback=None, end=None):
        def send(method, url, *_):
            if url == HOME:
                return HttpResponse(200, url, {}, (first or page()).encode())
            if "/feeds/" in url:
                return HttpResponse(status, url, {}, body.encode())
            if url == HOME+"/videos":
                return HttpResponse(200, end or url, {}, (fallback or page(True)).encode())
            raise AssertionError("Disallowed request to "+url)
        wire = Mock(side_effect=send)
        result = SocialFreeProvider(wire).fetch("collection", ["youtube:"+target], feed_kind=kind, explain=True)
        return result, [c.args[1] for c in wire.call_args_list]

    def test_feed_uses_channel_identity_before_a_recommended_video_owner(self):
        result, urls = self.fetch(200, feed())
        self.assertEqual(urls, [HOME, RSS])
        self.assertEqual([x.author_id for x in result.items], [REAL])
        self.assertEqual(result.status, "completed")

    def test_legacy_vanity_label_is_never_a_request_destination(self):
        vanity = {"vanityChannelUrl": HOME.replace("https:", "http:")}
        result, urls = self.fetch(first=page(meta=vanity), fallback=page(True, meta=vanity))
        self.assertEqual(urls, [HOME, RSS, HOME+"/videos"])
        self.assertEqual([x.item_id for x in result.items], [VID])
        result, urls = self.fetch(first=page(meta={"vanityChannelUrl": "http://unrelated.example/"+USER}))
        self.assertFalse(result.items)
        self.assertEqual(urls, [HOME])

    def test_other_channel_results_are_rejected(self):
        for xml in [feed(OTHER), feed(REAL, OTHER)]:
            result, urls = self.fetch(200, xml)
            self.assertEqual(urls, [HOME, RSS])
            self.assertFalse(result.items)
            self.assertEqual(result.errors[0]["code"], "public_identity_mismatch")
        for key, val in [("vanityChannelUrl", HOME+"x"), ("channelUrl", BASE+"/channel/"+OTHER),
                         ("externalId", OTHER)]:
            result, urls = self.fetch(first=page(meta={key:val}))
            self.assertEqual(urls, [HOME])
            self.assertFalse(result.items)

    def test_503_only_accepts_selected_verified_video_tab(self):
        for status, body in [(503, ""), (502, ""), (200, "<feed>")]:
            result, urls = self.fetch(status, body)
            self.assertEqual(urls, [HOME, RSS, HOME+"/videos"])
            self.assertEqual(result.status, "partial")
            self.assertIn("channel_videos_only", result.coverage["warnings"])
            self.assertEqual([x.item_id for x in result.items], [VID])
            self.assertEqual(result.items[0].author_id, REAL)
            self.assertEqual(result.items[0].canonical_url, BASE+"/watch?v="+VID)
            self.assertEqual(result.items[0].extra["public_source"], "youtube-videos")

    def test_tab_identity_and_limits(self):
        for changes in [dict(tabs=2), dict(owner=OTHER), dict(tab_url="/"+USER+"/shorts"),
                        dict(meta={"vanityChannelUrl": HOME+"x"}), dict(meta={"externalId": OTHER})]:
            result, _ = self.fetch(fallback=page(True, **changes))
            self.assertFalse(result.items)
        result, _ = self.fetch(end=HOME+"2/videos")
        self.assertFalse(result.items)
        for status, body in [(403, ""), (429, ""), (200, "<title>Sign in to continue</title>"),
                             (503, "Our systems have detected unusual traffic")]:
            result, urls = self.fetch(status, body)
            self.assertEqual(urls, [HOME, RSS])
            self.assertFalse(result.items)
        for kind in ("long", "shorts", "live", "popular"):
            result, urls = self.fetch(kind=kind)
            self.assertFalse(result.items)
            self.assertFalse(any(url.endswith("/videos") for url in urls))
        for target in ("PLpublic", "UU"+REAL[2:]):
            result, urls = self.fetch(target=target)
            self.assertFalse(result.items)
            self.assertEqual(len(urls), 1)

    def test_public_channel_evidence_and_diagnostics(self):
        for s, xml in [(200, feed()), (503, "")]:
            result, _ = self.fetch(s, xml)
            video = result.items[0]
            self.assertEqual(video.to_public_dict().get("author_id"), REAL)
            if s == 503:
                self.assertEqual([(a["route"], a["outcome"]) for a in result.coverage["attempts"]],
                                 [("youtube-atom", "atom_unavailable"), ("youtube-videos", "ok")])
            video.author_id = OTHER
            self.assertNotIn("author_id", video.to_public_dict())
            video.author_id = REAL
            video.canonical_url = BASE + "/watch?v=xyzExample2"
            self.assertNotIn("author_id", video.to_public_dict())

    def test_feed_rejects_duplicate_empty_and_conflicting_links(self):
        xml = feed()
        entry = xml[xml.index("<entry>"):xml.index("</feed>")]
        foreign = '<link rel="alternate" href="https://www.example.com/watch?v=xyzExample2"/>'
        for invalid in [entry.replace(VID, "not-an-id"), entry.replace("Clip", " "),
                        entry.replace("<title>", foreign+"<title>"),
                        entry.replace("<title>", foreign.replace("example", "youtube")+"<title>")]:
            result, urls = self.fetch(200, xml.replace(entry, invalid))
            self.assertFalse(result.items)
            self.assertEqual(urls, [HOME, RSS])
        mixed = xml.replace(entry, entry.replace(VID, "junk")+entry+entry)
        self.assertEqual([it.item_id for it in self.fetch(200, mixed)[0].items], [VID])

    def test_condensed_feed_id_requires_matching_owner_proof(self):
        head = f"<author><uri>{BASE}/channel/{REAL}</uri></author>"
        legit = feed(REAL[2:]).replace("<entry>", head+"<entry>")
        result, _ = self.fetch(200, legit)
        self.assertEqual([v.to_public_dict()["author_id"] for v in result.items], [REAL])
        for xml in [legit.replace(head, head.replace(REAL, OTHER)), feed(OTHER[2:]),
                    feed(REAL[2:]).replace(f"<yt:channelId>{REAL}</yt:channelId>", "").replace(
                        f"<uri>{BASE}/channel/{REAL}</uri>", "")]:
            result, _ = self.fetch(200, xml)
            self.assertFalse(result.items)

    def test_filtered_channel_binding_and_conflicting_video_id(self):
        for kind in ("long", "shorts", "live", "popular"):
            for xml in [feed(OTHER), feed(REAL, OTHER),
                        feed().replace("<entry>", "<yt:playlistId>PLforeign</yt:playlistId><entry>")]:
                result, urls = self.fetch(200, xml, kind=kind)
                self.assertFalse(result.items)
                self.assertEqual(len(urls), 2)
                self.assertNotIn(HOME+"/videos", urls)
        result, urls = self.fetch(200, feed().replace("<entry>", "<entry><id>yt:video:xyzExample2</id>"))
        self.assertFalse(result.items)
        self.assertEqual(len(urls), 2)

    def test_final_login_location_and_network_error_are_distinct(self):
        from yichen_research.providers.social_free import youtube_feeds as feeds
        from yichen_research.providers.social_free.discovery import PublicSourceError
        wire = Mock(return_value=HttpResponse(200, BASE+"/signin", {}, b'<!doctype html><form action="/signin">'))
        with self.assertRaises(PublicSourceError):
            feeds.atom(wire, RSS, REAL, HOME, 3)
        wire.assert_called_once()
        wrapped = RuntimeError("Network error contacting public source")
        wrapped.__cause__ = TimeoutError()
        wire = Mock(side_effect=[wrapped, HttpResponse(200, HOME+"/videos", {}, page(True).encode())])
        alt = feeds.atom(wire, RSS, REAL, HOME, 2)[1]
        self.assertEqual([it.item_id for it in alt[0]], [VID])
        self.assertEqual(wire.call_count, 2)
