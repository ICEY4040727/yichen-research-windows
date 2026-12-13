"""Only explicit video transcription may read an opt-in, short, public player audio track."""
import base64
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from yichen_research.cli import _item_from_dict
from yichen_research.providers.social_free import local_speech as speech, visible, routes
from yichen_research.providers.social_free.discovery import PublicSourceError


VID = "12345678912345678"
URL = "https://www.douyin.com/video/" + VID
MODEL = Path("/opt/demo")
TITLE = "这是视频标题而不是音频"
TRACK = dict(start=0.03, end=9.95, elapsed=9.92, gap=0.18, same=True, id=VID,
             opus=base64.b64encode(b"\x1aE\xdf\xa3" + b"a" * 36000).decode())
PAGE = dict(origin="https://www.douyin.com", path="/video/" + VID, id=VID, blocked=False,
            title=TITLE, media=dict(duration=10, seconds=10, width=720, height=1280, ready=4,
                                  time="2026-12-13 18:30"), speech=TRACK)


def segment(start, end, words):
    return dict(start=start, end=end, text=words, avg_logprob=-0.22, no_speech_prob=0.03, compression_ratio=1.3)


SPOKEN = [segment(0, 4, "今天来做一个小实验"), segment(4.4, 9.84, "看看大气压会让水面发生什么变化")]


class LocalSpeech(TestCase):
    def test_audio_not_implicit_even_for_browser_read_or_single_source(self):
        for options, named, allowed in [
            ({"include_transcript": True}, "", False), ({"browser_read": True}, "", False),
            ({"include_transcript": True}, "ego", False),
            ({"browser_read": True, "include_transcript": True}, "", True),
        ]:
            with patch.object(routes.visible, "read", return_value=([], {}, {})) as fetch:
                choices = routes.routes("douyin", "post", URL, options, Mock(), Mock(), named)
                calls = [a for a in choices if a.name == "ego"]
                for route in calls:
                    route.call()
                self.assertEqual(bool(calls and fetch.call_args.kwargs.get("transcribe")), allowed)

    def test_capture_stream_is_bound_and_local(self):
        code = speech.script(1, "p1", URL, visible._VISIBLE)
        for token in ("captureStream", "MediaRecorder", "mediaKeys", "currentSrc", "currentTime", VID,
                      "detail-video-info", "Promise.race", "getAudioTracks"):
            self.assertIn(token, code)
        for token in ("getUserMedia", "getDisplayMedia", "AudioContext", "localStorage", "document.cookie",
                      "sessionStorage", "fetch(", "XMLHttpRequest", "page.goto", "eval("):
            self.assertNotIn(token, code)
        for invalid in [URL + "?token=anything", URL + "/u", "https://example.com/" + VID, URL + "#fragment"]:
            with self.assertRaises(PublicSourceError):
                speech.script(1, "p1", invalid, visible._VISIBLE)

    def test_track_substitutions_truncation_and_jumps_stop_before_decoding(self):
        for changes in ({"start": 2}, {"end": 6}, {"elapsed": 15}, {"gap": 3}, {"gap": True},
                        {"same": False}, {"elapsed": float("nan")}, {"elapsed": True},
                        {"id": VID + "1"}, {"opus": []}, {"opus": "A" * 40000}, {"opus": "!!!"}):
            with self.subTest(fields=list(changes)), patch.object(speech, "_decode") as run:
                self.assertFalse(speech.recognize({**TRACK, **changes}, MODEL, VID, TITLE, 10))
                run.assert_not_called()

    def test_bad_recognition_or_duration_cannot_become_post_text(self):
        for rows, seconds in [(SPOKEN, 4), (SPOKEN, 11.3), ([], 9.9), (["words"], 9.9),
                              ([SPOKEN[0], SPOKEN[0]], 9.9), ([SPOKEN[1], SPOKEN[0]], 9.9),
                              ([{**row, "no_speech_prob": .93} for row in SPOKEN], 9.9),
                              ([{**row, "avg_logprob": -3} for row in SPOKEN], 9.9),
                              ([{**row, "text": TITLE} for row in SPOKEN], 9.9),
                              ([{**row, "text": "请先登录后查看全部内容"} for row in SPOKEN], 9.9)]:
            with patch.object(speech, "_decode", return_value=(rows, seconds)):
                self.assertFalse(speech.recognize(TRACK, MODEL, VID, TITLE, 10))

    def visible(self, page=PAGE, *, closed=True, rows=SPOKEN, seconds=9.91):
        with patch.object(visible, "default_cmd_runner") as default, \
                patch.object(visible, "resolve_binary", return_value="ego-flow"), \
                patch.object(speech, "runtime", return_value=MODEL), \
                patch.object(speech, "capture", return_value=dict(ok=True, space_closed=closed, data=page.copy())), \
                patch.object(speech, "_decode", return_value=(rows, seconds)):
            return visible.read("douyin", URL, default, transcribe=True)

    def test_output_marks_machine_transcript_and_round_trips_without_media(self):
        items, raw, info = self.visible()
        saved = items[0].to_public_dict()
        self.assertNotIn("text", saved)
        self.assertIn("小实验", saved["transcript"])
        self.assertEqual(saved["extra"]["transcript_source"], "local_whisper")
        self.assertEqual(saved["extra"]["content_scope"], "video_local_asr")
        self.assertEqual(saved["extra"]["speech"]["segments"], 2)
        self.assertIn("machine_transcript", info["warnings"])
        self.assertFalse(raw)
        self.assertNotIn(TRACK["opus"][:48], json.dumps(saved))
        self.assertEqual(_item_from_dict(saved).to_public_dict(), saved)
        for damaged in [dict(saved, transcript="别人家的内容"), dict(saved, title="另一条"),
                        dict(saved, item_id=VID+"9"), dict(saved, canonical_url=URL+"9"),
                        dict(saved, extra={**saved["extra"], "speech": {"secret": 3}}),
                        dict(saved, extra={**saved["extra"], "transcript_source": "native"})]:
            row = _item_from_dict(damaged)
            self.assertFalse(row.transcript)
            self.assertNotIn("speech", row.to_public_dict()["extra"])
            self.assertNotEqual(row.extra["content_scope"], "video_local_asr")

    def test_insufficient_speech_keeps_metadata_and_no_second_browser_call(self):
        rows, _, info = self.visible(rows=[])
        self.assertIsNone(rows[0].transcript)
        self.assertEqual(rows[0].extra["content_scope"], "video_metadata")
        self.assertIn("metadata_only", info["warnings"])
        for case in ({"blocked": True}, {"id": VID+"9"}, {"origin": "https://example.org"}):
            with self.assertRaises(PublicSourceError):
                self.visible({**PAGE, **case})
        with self.assertRaises(PublicSourceError):
            self.visible(closed=False)

    def test_failure_still_closes_owned_space_and_ignores_other_pages(self):
        opened = dict(ok=True, space_id=1, page_label="p1", final_url=URL)
        for reply in [dict(returncode=1, stdout="", stderr=""), dict(returncode=0, stdout="", stderr="text")]:
            run = Mock(side_effect=[Mock(returncode=0, stdout=json.dumps(opened)), Mock(**reply),
                                    Mock(returncode=0, stdout=json.dumps({"ok": True}))])
            with patch.object(speech.subprocess, "run", run), patch.object(speech, "resolve_binary", side_effect=lambda n:n):
                self.assertFalse(speech.capture(URL, visible._VISIBLE).get("ok"))
            self.assertEqual(run.call_count, 3)
            self.assertEqual(run.call_args.args[0], ["ego-flow", "close", "--space", "1", "--json"])

    def test_hub_prompts_duplicate_lines_and_title_echoes_are_not_speech(self):
        for first, last in [(TITLE, TITLE + "。"), ("重复一句话足够长", "重 复 一句话！足够长。"),
                            ("请登录以继续浏览本页", "请完成安全检查后继续访问"),
                            ("滑动验证后继续", "打开抖音扫码登录"),
                            ("请验证本人身份", "请拖动滑块完成验证")]:
            with self.subTest(line=first):
                rows, _, _ = self.visible(rows=[segment(0, 4, first), segment(4, 9, last)])
                self.assertIsNone(rows[0].transcript)

    def test_verified_video_description_survives_speech_and_failed_speech(self):
        from yichen_research.providers.social_free import platforms_cn
        from yichen_research.providers.social_free.adapter import SocialFreeProvider
        original = {"title": TITLE, "id": VID, "uploader": "某个作者", "view_count": 263,
                    "description": "视频里用到的玻璃杯需要提前清洗。"}
        for success in (True, False):
            page = self.visible(rows=SPOKEN if success else [])
            with patch.object(platforms_cn, "run_ytdlp_json", return_value=original), \
                    patch.object(visible, "read", return_value=page) as browser:
                result = SocialFreeProvider(transport=Mock()).fetch(
                    "post", [URL], browser_read=True, include_transcript=True)
            browser.assert_called_once()
            row, = result.items
            self.assertEqual(row.text, original["description"])
            self.assertEqual(row.metrics["views"], 263)
            self.assertEqual(bool(row.transcript), success)
            saved = row.to_public_dict()
            if success:
                self.assertEqual(saved["extra"]["description_source"], "douyin_ytdlp")
                self.assertEqual(_item_from_dict(saved).to_public_dict(), saved)
                for changed in ["另一个视频的介绍", None]:
                    bad = _item_from_dict({**saved, "text": changed})
                    self.assertIsNone(bad.transcript)
                    self.assertIsNone(bad.text)
            else:
                self.assertIn("transcript_unavailable", result.coverage["warnings"])

    def test_import_rechecks_content_and_timing_independent_of_checksum(self):
        from yichen_research.core.interface import speech_digest
        from yichen_research.core.state import aggregate_for_agent
        original = self.visible()[0][0].to_public_dict()
        for transcript, last in [(TITLE + "\n" + TITLE + "。", 9),
                                 ("请先登录继续查看本页\n然后完成安全验证", 8),
                                 ("             \n              ", 7), (original["transcript"], .01)]:
            row = {**original, "transcript": transcript}
            proof = {**original["extra"]["speech"], "last": last}
            proof["digest"] = speech_digest(VID, TITLE, 10, transcript, proof)
            row["extra"] = {**original["extra"], "speech": proof}
            restored = _item_from_dict(row)
            summary = aggregate_for_agent([restored])["top_items"][0]
            self.assertNotIn("speech", summary)
            self.assertFalse(summary.get("transcript_excerpt"))
            self.assertNotEqual(summary.get("content_scope"), "video_local_asr")

    def test_access_challenges_are_rejected_on_screen_in_speech_and_on_import(self):
        from yichen_research.core.interface import valid_speech_lines
        from yichen_research.providers.social_free import frame_text
        for phrase in ("请完成安全验证", "请完成安 全 验 证", "請通過人機驗證", "请先验证身份",
                       "Security Verification", "请先通过滑块验证", "请进行访问验证"):
            with self.subTest(phrase=phrase):
                rows, _, _ = self.visible(rows=[segment(0, 4, phrase), segment(4, 9, "再来继续观看本条视频")])
                self.assertIsNone(rows[0].transcript)
                self.assertFalse(valid_speech_lines(TITLE, phrase + "\n再来继续观看本条视频", 10))
                data = [[dict(s=text, c=1, x=.5, y=.5, h=.16)] for text in
                        [phrase, phrase, "欢迎观看本次视频", "欢迎观看本次视频"]]
                self.assertFalse(frame_text.consensus([.4, .7, 1.2, 1.5], [str(i)*16 for i in range(4)],
                                                      data, TITLE))
        self.assertIn("securityverification", visible._VISIBLE)

    def test_full_page_gates_and_ordinary_discussion_remain_distinct(self):
        from yichen_research.core.interface import access_prompt, valid_speech_lines
        for text in ("今天给大家讲一讲机场的安全检查流程", "今天讲解密码学中身份验证的几种常用方式"):
            self.assertFalse(access_prompt(text))
            self.assertTrue(valid_speech_lines(TITLE, text + "\n接下来给大家介绍具体的步骤", 10))
        for gate in ("请完成安全验证", "請通過身 份 驗 證", "请验证身份后继续观看", "请先进行安全检查"):
            self.assertTrue(access_prompt("普通评论。" * 240 + gate))
        for blocked in ("系统正在进行安全验\n证请稍候片刻再重新尝试", "请访问这个网址https:\n//example.invalid查看原文",
                        "很抱歉当前暂无权限\n请稍候片刻再重新尝试", "当前视频已删除\n请您观看其他推荐的内容",
                        "抱歉当前页面不存在\n请您观看其他推荐的内容", "身份验证\n完成后可继续浏览"):
            self.assertFalse(valid_speech_lines(TITLE, blocked, 10))
        self.assertIn("test(compactGate(bodyText))", visible._VISIBLE)

    def test_legacy_tools_only_inherit_required_variables(self):
        from yichen_research.providers.social_free import http_utils
        with patch.dict("os.environ", {"PATH": "/bin", "HF_TOKEN": "fixture", "OTHER_API_KEY": "fixture",
                                       "NEW_SECRET": "fixture"}, clear=True), patch("subprocess.run") as run:
            http_utils.default_cmd_runner(["yt-dlp", "--version"])
            self.assertEqual(run.call_args.kwargs["env"], {"PATH": "/bin"})
