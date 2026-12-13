"""Only timed, repeated observations may be returned as sampled on-screen text."""
import base64
import json
import unittest
from unittest.mock import patch

from yichen_research.providers.social_free import frame_text as frames


def obs(s, quality=1, **kw):
    return dict({"s": s, "c": quality, "x": .50, "y": .5, "h": .16}, **kw)


class OnScreenText(unittest.TestCase):
    def setUp(self):
        self.rows = [[obs("第一条说明需要跨帧核验", quality=.5)], [obs("第一条说明需要跨帧核验")],
                     [obs("第二条画面文字也来自本片")], [obs("第二条画面文字也来自本片")]]
        self.times = [.4, .7, 1.2, 1.5]
        self.hashes = [str(i)*16 for i in range(4)]

    def sample(self, title="作品标题"):
        return frames.consensus(self.times, self.hashes, self.rows, title)

    def test_distinct_frames_and_lines_required(self):
        data = self.sample()
        self.assertEqual([x['text'] for x in data], [self.rows[i][0]['s'] for i in (0, 2)])
        self.assertEqual([x["at"] for x in data[0]["reads"]], [.4, .7])
        self.assertFalse(self.sample(self.rows[0][0]["s"] + "，" + self.rows[2][0]["s"]))
        self.hashes[1] = self.hashes[0]
        self.assertFalse(self.sample())
        self.hashes[1] = "1"*16
        self.times[1] = .4
        self.assertFalse(self.sample())

    def test_bad_signals_are_not_content(self):
        s = self.rows[0][0]["s"]
        for row in [obs(s, .5), obs(s, x=.9), obs(s, y=.01), obs(s, h=.01), obs(s, quality=1.5),
                    obs(s, quality=True), obs(s + "噪声"), None, 13, {"s": []}]:
            self.rows[1] = [row]
            self.assertFalse(self.sample())
        for line in ["请先登录后继续观看", "访问 https://example.com", "13912345678",
                     "点个赞", "作品标题", self.rows[3][0]['s']+"。"]:
            self.rows[1] = self.rows[0] = [obs(line)]
            self.assertFalse(self.sample())

    def test_do_not_send_bad_frame_or_metadata_to_vision(self):
        jpeg = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xffabc\xff\xd9").decode()
        samples = [{"at": t, "pixels": jpeg} for t in self.times]
        with patch.object(frames.subprocess, "run") as run:
            for entries in [None, [], [{}], samples*20, samples, [{}]*4, [dict(at=2,pixels='data:text/html,hi')]*4]:
                self.assertFalse(frames.read(entries, "作品标题", 1))
            run.assert_not_called()

    def test_swift_is_fixed_and_no_frames_or_credentials_are_returned(self):
        entries = [{"at": t, "pixels": "data:image/jpeg;base64," +
                    base64.b64encode(b"\xff\xd8\xff" + bytes([n])*30 + b"\xff\xd9").decode()}
                   for n,t in enumerate(self.times)]
        with patch.dict(frames.os.environ, {"SOCIALBATCH_API_KEY":"fake_test_value"}), \
             patch.object(frames.subprocess, "run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = json.dumps(self.rows)
            out = frames.read(entries, "作品标题", 10)
            self.assertEqual(len(out), 2)
            self.assertNotIn("base64", str(out))
            self.assertNotIn("fake_test_value", repr(run.call_args))
            self.assertEqual(run.call_args.args[0], ["/usr/bin/swift", "-e", frames.VISION])
            run.side_effect = OSError()
            self.assertFalse(frames.read(entries, "作品标题", 10))

    def test_specific_public_video_never_sets_body_and_supports_metadata_fallback(self):
        from yichen_research.providers.social_free import visible
        from yichen_research.core.interface import ResearchEnvelope
        from yichen_research.core.normalize import render_envelope_markdown
        vid = "12345678912345678"
        video = {"origin":"https://www.douyin.com", "path":"/video/"+vid, "id":vid, "title":"Test video",
                 "blocked":False, "samples":["untrusted"], "media":dict(duration=13.8, seconds=14, width=720,
                    height=1280, ready=3, time="2026-12-12 13:20")}
        url = video["origin"]+video["path"]
        for valid in [False, True]:
            video["same_video"] = valid
            payload = json.dumps(dict(space_closed=True, ok=True, data=video))
            with patch.object(visible, "resolve_binary", return_value="/local/ego-flow"), \
                 patch.object(visible, "default_cmd_runner", return_value=(0, payload, "")) as runner, \
                 patch.object(frames, "supported", return_value=True), \
                 patch.object(frames, "read", return_value=self.sample()) as read:
                items, _, detail = visible.read("douyin", url, runner)
            item = items[0]
            self.assertIsNone(item.text)
            self.assertFalse(item.transcript)
            proof = item.to_public_dict()["extra"]
            self.assertEqual(proof["duration"], 13.8)
            self.assertNotIn("samples", str(proof))
            if valid:
                read.assert_called_once()
                self.assertIn("frame_text_sample", detail["warnings"])
                self.assertEqual(proof["content_scope"], "video_frame_text")
                self.assertEqual(proof["frame_text"], self.sample())
                self.assertIs(proof["frame_same_video"], True)
                env = ResearchEnvelope("social_free", "social", "post", "partial", items)
                md = render_envelope_markdown(env)
                self.assertIn("画面文字取样", md)
                self.assertIn(self.sample()[0]["text"], md)
                self.assertNotIn(self.hashes[0], md)
            else:
                read.assert_not_called()
                self.assertNotIn("frame_text", proof)
                self.assertEqual(proof["content_scope"], "video_metadata")

    def test_sample_binds_requested_numeric_id_before_canvas(self):
        from yichen_research.providers.social_free.visible import _VISIBLE
        for invalid in ('', '12345678912345678?bad', '0' * 23, '1234" + injected'):
            with self.assertRaises(ValueError):
                frames.expression(_VISIBLE, invalid)
        expr = frames.expression(_VISIBLE, "12345678909876543")
        self.assertLess(expr.index("/video/12345678909876543"), expr.index("document.createElement"))

    def test_synthetic_dom_rechecks_target_and_login_per_frame(self):
        from pathlib import Path
        import shutil
        from yichen_research.providers.social_free.visible import _VISIBLE
        node = shutil.which("node")
        if not node:
            self.skipTest("Optional JavaScript fixture needs Node.js")
        video = "12345678909876543"
        data = {"url": "https://www.douyin.com/video/"+video, "expr": frames.expression(_VISIBLE, video)}
        stdout = frames.subprocess.check_output(
            [node, str(Path(__file__).with_name("frame_dom.js"))], env={}, input=json.dumps(data),
            timeout=8, text=True)
        results = json.loads(stdout)
        self.assertEqual(results.pop("good")["samples"], 30)
        self.assertEqual(results["wrongId"]["requests"], 0)
        self.assertEqual(results["protected"]["draws"], 0)
        for key, record in results.items():
            self.assertLessEqual(record["draws"], 2, key)
            self.assertFalse(record["sameVideo"] or record["samples"], key)
