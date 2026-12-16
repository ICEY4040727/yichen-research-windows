import json
import unittest
from unittest.mock import patch

from yichen_research.providers.social_free.platforms_global import youtube_search
from yichen_research.providers.social_free.discovery import PublicSourceError
from yichen_research.providers.social_free.http_utils import HttpResponse

class NativeYouTube(unittest.TestCase):
    @patch("yichen_research.providers.social_free.http_utils.resolve_binary", return_value="")
    def test_missing_binary_search_results_not_suggestions(self, _):
        def video(key, actual=None):
            return {"videoRenderer":{"videoId":key, "title":{"runs":[{"text":"Some coffee"}]},
                                     "navigationEndpoint":{"watchEndpoint":{"videoId":actual or key}}}}
        sample = video("abcdefghijk")
        rows = [sample, sample, video("bad"), video("aaaaaaaaaaa","bbbbbbbbbbb"),
                {"adSlotRenderer":video("eeeeeeeeeee")},{"shelfRenderer":video("fffffffffff")}]
        content = {"sectionListRenderer":{"contents":[{"itemSectionRenderer":{"contents":rows}}]}}
        data = {"contents":{"twoColumnSearchResultsRenderer":{"primaryContents":content,
                                                               "secondaryContents":video("xxxxxxxxxxx")}}}
        def transport(method, url, headers, body, timeout, redirects):
            self.assertEqual(url,"https://www.youtube.com/results?search_query=coffee%20%26%20tea")
            self.assertFalse(redirects)
            return HttpResponse(200, url, {}, ("var ytInitialData = "+json.dumps(data)+";").encode())
        items, _, info = youtube_search("coffee & tea",transport=transport)
        self.assertEqual([x.item_id for x in items],["abcdefghijk"])
        self.assertEqual(info["backend"],"youtube_public_search")
        for code in [200, 403, 429]:
            with self.assertRaises(PublicSourceError):
                youtube_search("coffee",transport=lambda *a:HttpResponse(code,a[1],{},b'<title>Sign in</title>'))
