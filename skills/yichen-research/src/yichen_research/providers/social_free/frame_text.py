"""Opt-in local reading of repeated text on visible, unprotected video frames.

Only a small band of the public player is sampled. No session data, file writes,
audio, interaction, external OCR services or content downloads.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata

from ...core.interface import access_prompt
from .http_utils import PRIVATE_TEXT

# Fixed browser code. Require the original single video and visible title throughout.
_SAMPLE = r"""
        const result = {origin, path, id, title:title.slice(0,600), media, blocked:false};
        if (path !== "/video/__REQUESTED_ID__") return {blocked:true};
        const here = location.href, source = v.currentSrc;
        if (!source || !/^\/video\/\d{17,22}$/.test(path) || v.mediaKeys || v.readyState < 2 ||
            media.width < 280 || media.height < 200 || Math.abs(media.seconds-media.duration) > 1.5 ||
            !/^https:\/\/www\.douyin\.com$/.test(origin)) return result;
        const board = document.createElement("canvas");
        const scale = Math.min(720/media.width,1280/media.height,1);
        board.width = Math.round(media.width*scale);
        board.height = Math.round(media.height*scale*.26);
        const ctx = board.getContext("2d"), samples = [];
        if (!ctx) return result;
        let last = -1;
        for (let n=0; n<30; n++) {
          if (n) await new Promise(done => setTimeout(done,340));
          if (location.href!==here || !v.isConnected || v.currentSrc!==source || v.mediaKeys ||
              !visible(v) || v.duration!==media.duration || v.videoHeight!==media.height ||
              v.videoWidth!==media.width || text(only('h1',info))!==title ||
              only('[data-e2e="video-detail"]')!==detail || only('video',player)!==v ||
              only('[data-e2e="detail-video-info"]',detail)!==info ||
              only('[data-e2e="player-container"]',detail)!==player ||
              compact(document.title.replace(/\s*-\s*抖音$/, ''))!==compact(title) ||
              all('[role="dialog"], input[type="password"], .SignFlow').length ||
              gated()) return {blocked:true};
          const box = v.getBoundingClientRect();
          if (box.bottom<=0 || box.top>=innerHeight || box.right<=0 || box.left>=innerWidth ||
              v.readyState<2 || v.ended || v.paused || v.seeking || v.currentTime<last) break;
          const at = v.currentTime;
          if (at-last<.16 || at>18) continue;
          try {
            ctx.drawImage(v,0,media.height*.47,media.width,media.height*.26,0,0,board.width,board.height);
            const pixels = board.toDataURL('image/jpeg',.89);
            if (!pixels.startsWith('data:image/jpeg;base64,') || pixels.length>180000) break;
            samples.push({at,pixels});
            last=at;
          } catch (_) {break;}
        }
        return {...result, samples, same_video:true};"""


def supported() -> bool:
    # Never prompt for a developer-tools installation.
    return (sys.platform == "darwin" and os.access("/usr/bin/swift", os.X_OK)
            and any(os.access(p + "/usr/bin/swift", os.X_OK) for p in
                    ("/Library/Developer/CommandLineTools", "/Applications/Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain")))


def expression(standard: str, video_id: str) -> str:
    if not re.fullmatch(r"[0-9]{17,22}", video_id):
        raise ValueError("Invalid public video identifier.")
    code = _SAMPLE.replace("__REQUESTED_ID__", video_id)
    marker = "return {origin, path, id, title:title.slice(0, 600), media, blocked:false};"
    return standard.replace("(() => {", "(async () => {", 1).replace(marker, code, 1)


# Swift receives only bounded base64 JPEGs via stdin. Check dimensions before decoding.
VISION = r"""
import Foundation
import ImageIO
import Vision
let data = FileHandle.standardInput.readDataToEndOfFile()
let frames = try JSONDecoder().decode([String].self, from: data)
var observations = [[[String: Any]]]()
for src in frames.prefix(30) {
  var lines = [[String: Any]]()
  if let pixels = Data(base64Encoded: src), pixels.count <= 135000,
     let source = CGImageSourceCreateWithData(pixels as CFData, nil),
     CGImageSourceGetCount(source) == 1,
     let prop = CGImageSourceCopyPropertiesAtIndex(source,0,nil) as? [CFString: Any],
     let w = prop[kCGImagePropertyPixelWidth] as? Int, w > 0, w <= 720,
     let h = prop[kCGImagePropertyPixelHeight] as? Int, h > 0, h <= 333 {
    let request = VNRecognizeTextRequest()
    request.recognitionLanguages = ["zh-Hans","en-US"]
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = false
    request.minimumTextHeight = 0.020
    try VNImageRequestHandler(data:pixels,options:[:]).perform([request])
    for result in (request.results ?? []).prefix(24) {
      if let match = result.topCandidates(1).first {
        lines.append(["s":match.string,"c":match.confidence,"y":result.boundingBox.midY,
                      "h":result.boundingBox.height,"x":result.boundingBox.midX])
      }
    }
  }
  observations.append(lines)
}
FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject: observations))
"""


_LINE = re.compile(r"[\u3400-\u9fffA-Za-z0-9，。、？！：；“”《》‘’?!,.:·\-]{4,32}")


def _key(line: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", line).casefold() if c.isalnum())


def consensus(times: list, hashes: list, observations: list, title: str) -> list:
    """Reject frozen, single-pass, low confidence, off-centre or repeated title text."""
    if not isinstance(observations, list) or not (len(times) == len(hashes) == len(observations)):
        return []
    grouped = {}
    known = set()
    last = -1
    for at, digest, batch in zip(times, hashes, observations):
        if at - last < .15 or digest in known or not isinstance(batch, list):
            continue
        last = at
        known.add(digest)
        for row in batch[:24]:
            if not isinstance(row, dict) or not isinstance(row.get("s"), str):
                continue
            if not all(type(row.get(k)) in (float, int) for k in ("x", "y", "h", "c")):
                continue
            if not (.41 <= row["x"] <= .59 and .15 <= row["y"] <= .85 and
                    .08 <= row["h"] <= .32 and .5 <= row["c"] <= 1):
                continue
            line = re.sub(r"\s+", "", row["s"])
            if (not _LINE.fullmatch(line) or len(re.findall(r"[\u3400-\u9fff]", line)) < 4
                    or access_prompt(line) or PRIVATE_TEXT.search(line) or _key(line) in _key(title)
                    or re.search(r"登录|验证码|请先|打开抖音|访问受限|扫码|验证身份|下载应用|验证后继续|人机验证|相关推荐|更多作品|\d{7,}", line)):
                continue
            # Require exact text at a stable position. Punctuation alone never creates a second line.
            group = grouped.setdefault(line, (row["x"], row["y"], []))
            hits = group[2]
            if (abs(group[0] - row["x"]) <= .045 and abs(group[1] - row["y"]) <= .045
                    and (not hits or hits[-1]["at"] < at)):
                hits.append({"at": at, "sha": digest, "confidence": row["c"]})
    accepted = {}
    for line, (_, _, hits) in grouped.items():
        if len(hits) >= 2 and max(h["confidence"] for h in hits) >= .9:
            accepted.setdefault(_key(line), {"text": line, "reads": hits})
    result = list(accepted.values())[:8]
    return result if len(result) >= 2 and sum(len(_key(x["text"])) for x in result) >= 16 else []


def read(samples: list, title: str, duration: float) -> list:
    if not isinstance(samples, list) or not 2 <= len(samples) <= 30:
        return []
    times, hashes, frames = [], [], []
    prefix = "data:image/jpeg;base64,"
    try:
        for obs in samples:
            if not isinstance(obs, dict):
                return []
            at, raw = obs.get("at"), obs.get("pixels")
            if (type(at) not in (int, float) or not 0 <= at <= min(18, duration)
                    or (times and at <= times[-1]) or not isinstance(raw, str)
                    or not raw.startswith(prefix) or len(raw) > 180000):
                return []
            pixels = base64.b64decode(raw[len(prefix):], validate=True)
            if not (pixels.startswith(b"\xff\xd8\xff") and pixels.endswith(b"\xff\xd9")):
                return []
            digest = hashlib.sha256(pixels).hexdigest()[:16]
            if digest in hashes:
                continue
            times.append(round(at, 2))
            hashes.append(digest)
            frames.append(raw[len(prefix):])
        if len(frames) < 2:
            return []
        env = {k: os.environ[k] for k in ("HOME", "TMPDIR", "LANG") if k in os.environ}
        env["PATH"] = "/usr/bin:/bin"
        proc = subprocess.run(["/usr/bin/swift", "-e", VISION], input=json.dumps(frames),
                              capture_output=True, text=True, env=env, cwd="/", timeout=48, check=False)
        if proc.returncode or len(proc.stdout) > 500000:
            return []
        return consensus(times, hashes, json.loads(proc.stdout), title)
    except (OSError, ValueError, subprocess.TimeoutExpired, RecursionError):
        return []
