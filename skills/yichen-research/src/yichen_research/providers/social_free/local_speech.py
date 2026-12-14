"""Optional short speech reads from one visible, unprotected Douyin player.

The feature requires two explicit CLI options and a provisioned local runtime.
Never read a microphone, replay a media URL, write recordings or try a cloud ASR.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys

from ...core.interface import speech_digest, valid_speech_lines
from .http_utils import PRIVATE_TEXT, resolve_binary
from .public_data import require

# The public reader already verifies the URL, visible title, unique player and date.
# Run in the routed Space. Short polls let the page finish playing without a long evaluation.
_CAPTURE = r"""
const task = await taskSpace(cfg.space);
const page = task.page(cfg.label);
if ((await page.url()).replace(/\/$/, '') !== cfg.url) throw Error("wrong page");
await page.evaluate(({key, url, id}) => {
  const token = Symbol.for(key);
  if (token in globalThis) throw Error("duplicate");
  const read = () => __VISIBLE__;
  globalThis[token] = (async () => {
    const base = read();
    const right = () => location.href.replace(/\/$/, "") === url;
    const blocked = {blocked:true};
    if (!right() || base.blocked !== false || base.id !== id) return blocked;
    const duration = base.media?.duration;
    if (!Number.isFinite(duration) || duration < 3 || duration > 60) return base;
    const videos = () => Array.from(document.querySelectorAll(
      '[data-e2e="video-detail"] [data-e2e="player-container"] video')).filter(n => {
        const box = n.getBoundingClientRect(), style = getComputedStyle(n);
        return box.width > 0 && box.height > 0 && box.bottom > 0 && box.top < innerHeight &&
          box.right > 0 && box.left < innerWidth && style.visibility === 'visible' && style.opacity !== '0';
      });
    const nodes = videos(), v = nodes[0];
    if (nodes.length !== 1 || !v.currentSrc || v.duration !== duration || v.mediaKeys || v.paused ||
        v.readyState < 2 || v.playbackRate !== 1 || !v.captureStream ||
        !window.MediaRecorder?.isTypeSupported('audio/webm;codecs=opus')) return base;
    const src = v.currentSrc, wait = ms => new Promise(r => setTimeout(r, ms));
    const same = () => right() && !v.mediaKeys && v.isConnected && v.currentSrc === src &&
       v.duration === duration && v.playbackRate === 1 && !v.seeking;
    const matched = () => {
       const now = read(), current = videos();
       return same() && now.blocked === false && now.id === id && now.title === base.title &&
         now.media?.time === base.media.time && current.length === 1 && current[0] === v;
    };
    let stream, recorder;
    try {
      v.currentTime = 0;
      for (let n=0; n<30 && (v.seeking || v.readyState<3); n++) await wait(100);
      if (!matched()) return blocked;
      if (v.currentTime > .45 || v.paused || v.readyState < 2) return base;
      stream = v.captureStream();
      const audio = stream.getAudioTracks();
      if (audio.length !== 1) return base;
      const track = audio[0], feed = new MediaStream([track]), chunks = [];
      recorder = new MediaRecorder(feed, {mimeType:'audio/webm;codecs=opus', audioBitsPerSecond:32000});
      const done = new Promise(resolve => {
        recorder.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
        recorder.onstop = () => resolve(true);
        recorder.onerror = () => resolve(false);
      });
      const t0 = performance.now(), start = v.currentTime;
      let end = start, gap = 0, next = t0 + 1000;
      recorder.start(1000);
      while (end < duration - .12 && !v.ended) {
        await wait(65);
        const delta = v.currentTime - end, now = performance.now();
        if (!same() || (now >= next && !matched())) return blocked;
        if (now >= next) next = now + 1000;
        if (delta < -.001 || delta > 1.2 || now-t0 > (duration+3)*1000 ||
            !track.enabled || track.readyState !== 'live' || track.muted) return base;
        end = v.currentTime;
        gap = Math.max(delta, gap);
      }
      const elapsed = (performance.now()-t0)/1000;
      recorder.stop();
      if (!await Promise.race([done,wait(1500).then(()=>false)]) || !matched()) return blocked;
      const blob = new Blob(chunks);
      if (end < duration-.35 || Math.abs(elapsed-(end-start))>1.3 ||
          blob.size>600000 || blob.size<5000) return base;
      const bytes = new Uint8Array(await blob.arrayBuffer());
      let binary = '';
      for(let i=0; i<bytes.length; i+=16384) binary+=String.fromCharCode(...bytes.subarray(i,i+16384));
      return {...base,speech:{id,start,end,gap,elapsed,same:true,opus:btoa(binary)}};
    } catch (_) { return matched() ? base : blocked; }
    finally {
      if (recorder?.state === 'recording') recorder.stop();
      stream?.getTracks().forEach(t=>t.stop());
    }
  })().catch(()=>({blocked:true}));
  return true;
}, cfg);
let output;
for (let n=0; n<30; n++) {
  output = await page.evaluate(async key => {
    const token = Symbol.for(key);
    if (!(token in globalThis)) return {blocked:true};
    const result = await Promise.race([globalThis[token], new Promise(r=>setTimeout(()=>r(null),2345))]);
    if (result) globalThis[token] = null;
    return result;
  },cfg.key);
  if (output) break;
}
console.log('YRAUDIO'+JSON.stringify(output||{blocked:true}));
"""


def script(space: int, label: str, url: str, visible: str) -> str:
    match = re.fullmatch(r"https://www\.douyin\.com/video/([0-9]{17,22})/?", url)
    require(match and type(space) is int and space > 0 and isinstance(label, str)
            and re.fullmatch(r"p[0-9]+", label), "invalid_target")
    cfg = dict(space=space, label=label, id=match[1], url=url.rstrip("/"), key=secrets.token_hex(16))
    return "const cfg = " + json.dumps(cfg) + ";\n" + _CAPTURE.replace("__VISIBLE__", visible)


def _env() -> dict:
    # No account secrets, alternate inference endpoints or cloud configuration.
    return {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TMPDIR", "LC_ALL") if k in os.environ}


def runtime():
    """Local installation by explicit, per-user opt-in. No discovery under the current project."""
    root = Path.home() / ".local/share/yichen-research/local-whisper"
    model = root / "whisper-large-v3-turbo"
    if (sys.platform == "darwin" and (root / "env/bin/python").is_file()
            and os.access(root / "env/bin/python", os.X_OK)
            and (model / "config.json").is_file() and (model / "weights.safetensors").is_file()
            and resolve_binary("ffmpeg") and resolve_binary("ego-browser")):
        return root.resolve()
    return None


def capture(url: str, visible: str) -> dict:
    """Use only a new, routed task returned by ego-flow and close that exact task."""
    flow, browser = resolve_binary("ego-flow"), resolve_binary("ego-browser")
    require(re.fullmatch(r"https://www\.douyin\.com/video/[0-9]{17,22}/?", url), "invalid_target")
    if not flow or not browser:
        return {}
    kw = dict(capture_output=True, text=True, env=_env(), check=False)
    opened = subprocess.run([flow, "open", "--url", url, "--mode", "links", "--name", "research-local-speech",
                             "--wait-ms", "4300", "--json"], timeout=78, **kw)
    info = json.loads(opened.stdout) if opened.returncode == 0 else {}
    if not isinstance(info, dict) or info.get("ok") is not True:
        return {}
    space = info.get("space_id")
    if type(space) is not int or space < 1:
        return {}
    try:
        if str(info.get("final_url", "")).rstrip("/") != url.rstrip("/"):
            return {"ok": True, "space_closed": True, "data": {"blocked": True}}
        code = script(space, info.get("page_label"), url, visible)
        run = subprocess.run([browser, "nodejs"], input=code, timeout=94, **kw)
    finally:
        closed = subprocess.run([flow, "close", "--space", str(space), "--json"], timeout=42, **kw)
        result = json.loads(closed.stdout) if closed.returncode == 0 else {}
        require(isinstance(result, dict) and result.get("ok") is True, "browser_unavailable")
    if run.returncode or len(run.stdout) + len(run.stderr) > 1000000:
        return {}
    rows = [line[7:] for s in (run.stdout, run.stderr) for line in s.splitlines() if line.startswith("YRAUDIO")]
    if len(rows) != 1:
        return {}
    return {"ok": True, "space_closed": True, "data": json.loads(rows[0])}



_INFERENCE = r"""
import json, sys
def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.gethostbyname"):
        raise RuntimeError("The local speech recognizer does not use the network.")
sys.addaudithook(offline)
import numpy as np
import mlx_whisper

samples = np.frombuffer(sys.stdin.buffer.read(1929601), dtype="<i2").astype(np.float32) / 32768
result = mlx_whisper.transcribe(samples, path_or_hf_repo=sys.argv[1], language="zh",
                                verbose=None, temperature=0.0, task="transcribe", condition_on_previous_text=False)
keys = ("start", "end", "text", "no_speech_prob", "avg_logprob", "compression_ratio")
print(json.dumps([{k: row[k] for k in keys} for row in result["segments"]], ensure_ascii=False, allow_nan=False))
"""


def _decode(opus: bytes, root: Path) -> tuple:
    env = _env()
    env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
               HF_HUB_DISABLE_IMPLICIT_TOKEN="1", DO_NOT_TRACK="1")
    audio = subprocess.run([resolve_binary("ffmpeg"), "-nostdin", "-v", "error", "-protocol_whitelist", "pipe",
                            "-f", "matroska", "-i", "pipe:0", "-t", "60.3", "-map", "0:a:0", "-vn",
                            "-ac", "1", "-ar", "16000", "-f", "s16le", "-c:a", "pcm_s16le", "pipe:1"],
                           env=env, input=opus, capture_output=True, timeout=15)
    if audio.returncode or not 80000 <= len(audio.stdout) <= 1929600 or len(audio.stdout) % 2:
        return [], 0
    # Suppress inference on silence. Count active 100 ms windows across the clip.
    pcm = memoryview(audio.stdout).cast("h")
    active = sum(any(abs(v) >= 330 for v in pcm[i:i+1600]) for i in range(0, len(pcm), 1600))
    if active < 15:
        return [], 0
    result = subprocess.run([str(root / "env/bin/python"), "-IB", "-c", _INFERENCE,
                             str(root / "whisper-large-v3-turbo")], env=env, input=audio.stdout,
                            capture_output=True, timeout=120)
    if result.returncode or len(result.stdout) > 100000:
        return [], 0
    return json.loads(result.stdout), len(pcm) / 16000


def _number(value) -> bool:
    return type(value) in (float, int) and -1e6 < value < 1e6


def _summary(rows, seconds, title, key, start, end, duration) -> tuple:
    """Require multiple distinct, ordered speech spans. Never promote silence or repeated prompts."""
    if not isinstance(rows, list) or not 2 <= len(rows) <= 140:
        return ()
    lines = []
    last, total = 0, 0
    for row in rows:
        if not isinstance(row, dict) or not all(_number(row.get(k)) for k in
                ("start", "end", "avg_logprob", "no_speech_prob", "compression_ratio")):
            return ()
        a, b = row["start"], row["end"]
        if (not 0 <= a < b <= seconds+.45 or a < last-.05 or not -.99 <= row["avg_logprob"] <= 0 or
                not 0 <= row["no_speech_prob"] <= .55 or not 0 < row["compression_ratio"] <= 2.4):
            return ()
        text = row.get("text")
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 300:
            return ()
        text = " ".join(text.split())
        if PRIVATE_TEXT.search(text):
            return ()
        lines.append(text)
        total += b-a
        last = b
    transcript = "\n".join(lines)
    if (total < 1.8 or last - rows[0]["start"] < 1.8
            or not valid_speech_lines(title, transcript, seconds)):
        return ()
    proof = dict(start=round(start, 3), end=round(end, 3), seconds=round(seconds, 3),
                 first=round(rows[0]["start"], 3), last=round(last, 3), segments=len(lines))
    proof["digest"] = speech_digest(key, title, duration, transcript, proof)
    return transcript, proof


def recognize(track, root: Path, key: str, title: str, duration: float) -> tuple:
    """A failed supplemental read leaves only the independently verified player details."""
    if (not isinstance(track, dict) or track.get("same") is not True or track.get("id") != key
            or not _number(duration) or not 3 <= duration <= 60
            or not all(_number(track.get(k)) for k in ("start", "end", "elapsed", "gap"))):
        return ()
    start, end = track["start"], track["end"]
    if (not 0 <= start <= .45 or not duration-.35 <= end <= duration+.01 or not 0 < track["gap"] <= 1.2
            or abs(track["elapsed"] - (end-start)) > 1.3):
        return ()
    data = track.get("opus")
    if not isinstance(data, str) or not 6000 <= len(data) <= 800000:
        return ()
    try:
        opus = base64.b64decode(data, validate=True)
        if not opus.startswith(b"\x1aE\xdf\xa3"):
            return ()
        rows, seconds = _decode(opus, root)
        if not _number(seconds) or abs(seconds-(end-start)) > .45 or abs(duration-seconds) > .85:
            return ()
        return _summary(rows, seconds, title, key, start, end, duration)
    except (binascii.Error, OSError, ValueError, subprocess.TimeoutExpired):
        return ()
