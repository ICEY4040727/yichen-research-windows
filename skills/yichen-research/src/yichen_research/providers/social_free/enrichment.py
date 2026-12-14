"""Bounded, optional public metadata reads. Never start speech recognition or download media."""
from __future__ import annotations

from contextlib import suppress
from http.client import HTTPException
import json
import re
import subprocess
from xml.etree.ElementTree import ParseError
from typing import Any, Dict, Optional

from ...core.normalize import clean_text
from .http_utils import CmdRunner, HttpTransport, run_ytdlp_json, strip_html

OPTIONAL_ERRORS = (OSError, HTTPException, RuntimeError, ValueError, TypeError, AttributeError,
                   KeyError, IndexError, ParseError, subprocess.SubprocessError)


def _caption_text(data: str, ext: str) -> Optional[str]:
    if ext == "json3":
        events = json.loads(data).get("events") or []
        return clean_text(" ".join("".join(seg.get("utf8", "") for seg in event.get("segs", []))
                                   for event in events))
    if "-->" not in data or data.lstrip().lower().startswith(("<html", "<!doctype")):
        return None
    lines = []
    for block in re.split(r"\n\s*\n", data.replace("\r", "")):
        if "-->" not in block:
            continue
        raw = block.split("-->", 1)[1].partition("\n")[2]
        line = clean_text(strip_html(raw))
        if line and (not lines or lines[-1] != line):
            lines.append(line)
    return clean_text(" ".join(lines))


def native_caption(url: str, *, transport: HttpTransport, cmd_runner: CmdRunner,
                   metadata: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Read at most two existing caption tracks, preferring creator captions and Chinese/English."""
    if not url.startswith(("https://", "http://")):
        return None
    with suppress(*OPTIONAL_ERRORS):
        data = metadata if metadata is not None else run_ytdlp_json(url, cmd_runner=cmd_runner)
        attempts = 0
        for field in ("subtitles", "automatic_captions"):
            tracks = (data or {}).get(field) or {}
            for lang in sorted(tracks, key=lambda code: (not code.startswith(("zh", "en")), code)):
                for track in tracks[lang] or []:
                    ext = track.get("ext")
                    if ext not in ("srt", "vtt", "json3") or not (track.get("url") or track.get("data")):
                        continue
                    if attempts >= 2:
                        return None
                    attempts += 1
                    with suppress(*OPTIONAL_ERRORS):
                        body = track.get("data")
                        if not body:
                            res = transport("GET", track["url"], {}, None, 8.0, True)
                            if res.status != 200:
                                continue
                            body = res.text()
                        text = _caption_text(body, ext)
                        if text:
                            return text
    return None
