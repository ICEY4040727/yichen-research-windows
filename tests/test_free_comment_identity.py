"""Public TikTok threads must stay attached to the requested video and root."""
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from yichen_research.cli import main
from yichen_research.providers.social_free.adapter import SocialFreeProvider
from yichen_research.providers.social_free.http_utils import HttpResponse

VIDEO = "7200000000000000001"
OTHER = "7200000000000000002"
LINK = f"https://www.tiktok.com/@example/video/{VIDEO}"


def comment(cid="10", text="right", **keys):
    return {"cid": cid, "text": text, **keys}


def response(payload):
    return HttpResponse(status=200, url="", headers={}, body=json.dumps(payload).encode())


def read(*pages, limit=3, replies=False, target=LINK):
    http = Mock(side_effect=[response(p) for p in pages])
    result = SocialFreeProvider(transport=http).fetch(
        "comments", [target], limit=limit, include_replies=replies,
    )
    return result.to_public_dict(), http.call_count


class TikTokBindingTests(unittest.TestCase):
    def test_rejects_mismatched_video_aliases_even_if_another_field_matches(self):
        for key in ("aweme_id", "item_id", "video_id", "awemeId", "itemId", "videoId"):
            with self.subTest(key=key):
                row = comment(aweme_id=VIDEO)
                row[key] = int(OTHER)
                out, calls = read({"comments": [row]})
                self.assertEqual((calls, out["status"], out.get("items", [])), (1, "failed", []))
                self.assertIn("public_identity_mismatch", json.dumps(out))

    def test_rejects_conflicting_envelopes_before_using_the_comments(self):
        data = {"comments": [comment()]}
        for payload in (dict(data, aweme_id=OTHER), {"data": data, "item_id": OTHER},
                        {"data": dict(data, videoId=OTHER)}):
            with self.subTest(keys=tuple(payload)):
                out, calls = read(payload)
                self.assertEqual((calls, out["status"]), (1, "failed"))
                self.assertIn("public_identity_mismatch", json.dumps(out))

    def test_bad_alias_cannot_take_first_slot_or_reserve_id(self):
        bad = comment(text="wrong", aweme_id=OTHER)
        out, _ = read({"comments": [bad, bad, comment(item_id=int(VIDEO))]}, limit=1)
        self.assertEqual([r["text"] for r in out["items"]], ["right"])
        self.assertEqual(out["status"], "partial")
        self.assertEqual(out["warnings"].count("public_identity_mismatch"), 1)

    def test_unlabelled_and_matching_comments_still_work(self):
        rows = [comment(aweme_id=int(VIDEO), reply_id="0"), comment("11"), comment("12", video_id=VIDEO)]
        for target in (LINK, "tiktok:" + VIDEO, LINK + "?ref=/video/" + OTHER, LINK.replace("video", "photo")):
            with self.subTest(target=target):
                out, _ = read({"comments": rows}, target=target)
                self.assertEqual(out["status"], "completed")
                self.assertEqual(len(out["items"]), 3)

    def test_reply_labels_must_match_video_and_root_inline_or_paginated(self):
        children = [comment("11", "wrong", reply_id="99"), comment("12", "wrong", aweme_id=OTHER),
                    comment("13", "right", reply_id=10, reply_to_reply_id="109")]
        for inline in (True, False):
            with self.subTest(inline=inline):
                pages = [{"comments": [comment(reply_comment=children if inline else [],
                                                reply_comment_total=0 if inline else 3)]}]
                if not inline:
                    pages.append({"comments": children})
                out, _ = read(*pages, replies=True)
                self.assertEqual([r["item_id"] for r in out["items"]], ["10", "13"])
                self.assertEqual(out["items"][1]["extra"]["parent_id"], "10")
                self.assertIn("public_identity_mismatch", out["warnings"])

    def test_rejects_wrong_reply_page_and_preserves_previous_root(self):
        out, calls = read({"comments": [comment(reply_comment_total=1)]},
                          {"item_id": OTHER, "comments": [comment("11")]}, replies=True)
        self.assertEqual((out["status"], len(out["items"]), calls), ("partial", 1, 2))
        self.assertIn("public_identity_mismatch", out["warnings"])

    def test_cross_video_alternate_endpoint_is_also_rejected(self):
        out, calls = read({}, {"data": {"comments": [comment(video_id=OTHER)]}})
        self.assertEqual((calls, out["status"]), (2, "failed"))
        self.assertIn("public_identity_mismatch", json.dumps(out))

    def test_empty_comments_do_not_claim_the_budget(self):
        out, _ = read({"comments": [comment(text=" "), comment()]}, limit=1)
        self.assertEqual([r["text"] for r in out["items"]], ["right"])

    def test_structured_values_and_booleans_are_not_real_comments(self):
        for invalid in ({"text": True}, {"text": 1}, {"text": ["line"]}, {"text": {"value": "line"}},
                        {"cid": True}, {"cid": ["10"]}, {"cid": {}}, {"cid": 0},
                        {"cid": "-1"}, {"cid": "000"}, {"cid": "1.5"}, {"cid": "ab cd"}):
            with self.subTest(invalid=invalid):
                bad = {"cid": "10", "text": "wrong", **invalid}
                out, _ = read({"comments": [bad, comment()]}, limit=1)
                self.assertEqual([r["text"] for r in out["items"]], ["right"])

    def test_query_id_or_unresolved_short_link_cannot_identify_a_video(self):
        for link in ("https://www.tiktok.com/@example?next=/video/" + VIDEO,
                     "https://vm.tiktok.com/no_id/"):
            with self.subTest(link=link):
                out, calls = read({"comments": [comment()]}, target=link)
                self.assertEqual((out["status"], calls), ("failed", 0))

    def test_reply_page_must_belong_to_the_requested_root(self):
        out, calls = read({"comments": [comment(reply_comment_total=1)]},
                          {"comment_id": "99", "comments": [comment("11")]}, replies=True)
        self.assertEqual((calls, out["status"], len(out["items"])), (2, "partial", 1))
        self.assertIn("public_identity_mismatch", out["warnings"])

    def test_free_commands_never_read_dotenv_even_when_rejected(self):
        for args in (["matrix"], ["matrix", "--live"], ["quote", "--action", "comments", "--target", LINK], ["status"]):
            with self.subTest(command=args), redirect_stdout(io.StringIO()), \
                    patch("yichen_research.cli._autoload_dotenv", return_value={}) as env:
                code = main(["--tier", "free", *args])
                self.assertEqual(code == 0, args == ["matrix"])
                env.assert_not_called()
