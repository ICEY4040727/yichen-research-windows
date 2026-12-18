"""Tests for the local Windows/fork compatibility patches."""

from __future__ import annotations

import unittest

from yichen_research.providers.social_official.adapter import _zhihu_rows


class ZhihuCliRowsTest(unittest.TestCase):
    def test_nnnnzs_cli_ok_data_payload_filters_cards_and_plain_text(self) -> None:
        payload = {
            "ok": True,
            "data": [
                {"type": "major", "id": None, "title": "", "excerpt": ""},
                {"type": "hot_timing", "id": None, "title": "", "excerpt": ""},
                {"type": "relevant_query", "id": "r1", "title": "", "excerpt": ""},
                {
                    "type": "question",
                    "id": "2042649810709239000",
                    "title": "为什么？",
                    "excerpt": "关于<em>人工智能</em> &amp; 大模型",
                    "url": "https://www.zhihu.com/question/2042649810709239000",
                    "voteUpCount": 12,
                },
                {
                    "type": "article",
                    "id": "2107113065523303528",
                    "title": "文章<em>标题</em>",
                    "excerpt": "摘要",
                    "author": {"name": "作者"},
                },
                {"type": "question", "id": "empty", "title": "", "excerpt": ""},
            ],
        }

        rows = _zhihu_rows(payload)

        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["ContentID"], "2042649810709239000")
        self.assertEqual(rows[0]["Title"], "为什么？")
        self.assertEqual(rows[0]["ContentText"], "关于人工智能 & 大模型")
        self.assertEqual(rows[0]["VoteUpCount"], 12)
        self.assertEqual(rows[1]["Title"], "文章标题")
        self.assertEqual(rows[1]["AuthorName"], "作者")

    def test_rest_items_payload_still_works(self) -> None:
        rows = _zhihu_rows({"Data": {"Items": [{"id": "1", "title": "旧格式"}]}})

        self.assertEqual(rows, [{"id": "1", "title": "旧格式"}])


if __name__ == "__main__":
    unittest.main()
