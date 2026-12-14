"""Public player title and cookie-free video metadata and comment reads."""
from __future__ import annotations

from html.parser import HTMLParser
import re
from typing import Optional
from urllib.parse import parse_qs, urlsplit

from ...core.interface import NormalizedItem
from ...core.normalize import clean_text, extract_metrics, normalize_timestamp
from .http_utils import CmdRunner, HttpTransport, run_ytdlp_json
from .public_data import load, require
from .quality import visible_body
from .recovery import Result


class _Frame(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.sources: list = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag == "iframe":
            self.sources.append([v for k, v in attrs if k == "src"])


def douyin_player_target(target: str) -> Optional[tuple]:
    """Accept only an unambiguous public work ID. No redirects or query forwarding."""
    if re.fullmatch(r"[0-9]{17,22}/?", target):
        return "video", target.rstrip("/")
    match = re.fullmatch(
        r"https://(?:(?:(?:www|m)\.)?douyin\.com|(?:www\.)?iesdouyin\.com)/"
        r"(?:share/)?(video|note)/([0-9]{17,22})/?"
        r"(?:\?(?:from_tab_name|from|utm_source|utm_medium)=[a-zA-Z0-9_.-]{1,80})?", target)
    return match.groups() if match else None


def douyin_title(target: str, transport: HttpTransport) -> Result:
    resolved = douyin_player_target(target)
    require(resolved, "invalid_target")
    kind, vid = resolved
    data = load(transport, "https://open.douyin.com/api/douyin/v1/video/get_iframe_by_video",
                {"video_id": vid})
    require(type(data.get("err_no")) is int and data["err_no"] == 0, "public_parse_failed")
    detail = data.get("data") or {}
    title = visible_body(detail.get("video_title"))
    require(title, "empty_result")
    parser = _Frame()
    parser.feed(detail.get("iframe_code") or "")
    parser.close()
    require(len(parser.sources) == 1 and len(parser.sources[0]) == 1)
    p = urlsplit(parser.sources[0][0] or "")
    require((p.scheme, p.netloc, p.path) == ("https", "open.douyin.com", "/player/video")
            and parse_qs(p.query, keep_blank_values=True).get("vid") == [vid])
    # The player label contains no evidence of a full post, transcript or metrics.
    extra = {"content_scope": "title", "player_url": "https://open.douyin.com/player/video?vid=" + vid}
    if all(type(detail.get(k)) is int and 0 < detail[k] < 20000 for k in ("video_width", "video_height")):
        extra.update(player_width=detail["video_width"], player_height=detail["video_height"])
    item = NormalizedItem("social", "social_free", "douyin", "post", f"https://www.douyin.com/{kind}/{vid}",
                          item_id=vid, title=title, extra=extra)
    return [item], {"verified": True}, {"backend": "douyin_player", "warnings": ["title_only"]}


def youtube_id(target: str) -> Optional[str]:
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", target):
        return target
    p = urlsplit(target)
    if p.scheme != "https":
        return None
    if p.netloc == "youtu.be":
        value = p.path.removeprefix("/").removesuffix("/")
    elif p.netloc in {"www.youtube.com", "m.youtube.com", "youtube.com"}:
        ids = parse_qs(p.query, keep_blank_values=True).get("v", [])
        if p.path == "/watch" and len(ids) == 1:
            value = ids[0]
        else:
            m = re.fullmatch(r"/(?:shorts|live|embed)/([\w-]{11})/?", p.path)
            value = m[1] if m and not ids else ""
    else:
        return None
    return value if re.fullmatch(r"[A-Za-z0-9_-]{11}", value) else None


_FLAGS = ["--no-playlist", "--simulate", "--no-cache-dir", "--retries", "0"]


def youtube_comments(target: str, limit: int, include_replies: bool, sort: str, runner: CmdRunner) -> Result:
    vid = youtube_id(target)
    require(vid, "invalid_target")
    url = "https://www.youtube.com/watch?v=" + vid
    budget = min(100, max(1, limit))
    order = "new" if sort == "latest" else "top"
    # Bound downloaded comment pages and the returned parent + child budget independently.
    children = budget if include_replies else 0
    args = f"youtube:comment_sort={order};max_comments={budget+children},{budget},{children},5,{2 if include_replies else 1}"
    data = run_ytdlp_json(url, cmd_runner=runner, extra_args=_FLAGS + [
        "--write-comments", "--extractor-args", args], timeout=55)
    require(data, "public_access_required")
    require(data.get("id") == vid)
    rows = [row for row in data.get("comments") or [] if isinstance(row, dict)
            and visible_body(row.get("text")) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,180}", str(row.get("id") or ""))]
    items = []
    seen = set()
    by_parent: dict = {}
    for row in rows:
        by_parent.setdefault(row.get("parent"), []).append(row)

    def add(row: dict, parent: str = "") -> None:
        key = str(row["id"])
        if key in seen or len(items) >= budget:
            return
        seen.add(key)
        metrics, approx, missing = extract_metrics({"likes": row.get("like_count")})
        items.append(NormalizedItem(
            "social", "social_free", "youtube", "comment", url + "&lc=" + key,
            item_id=key, text=visible_body(row["text"]), author_name=clean_text(row.get("author")),
            published_at=normalize_timestamp(row.get("timestamp")), metrics=metrics,
            approx_metrics=approx, missing_fields=missing,
            extra={"content_scope": "reply" if parent else "top_level", "parent_id": parent}))
        if not parent and include_replies:
            for child in by_parent.get(key, []):
                add(child, key)

    for root in by_parent.get("root", []):
        add(root)
    require(items, "empty_result")
    warnings = ["public_comment_sample"]
    if include_replies and not any(i.extra.get("parent_id") for i in items):
        warnings.append("replies_unavailable")
    return items, {"count": len(items)}, {"backend": "youtube_ytdlp_comments", "warnings": warnings}


def video_metadata(platform: str, target: str, runner: CmdRunner) -> Result:
    pattern = (r"https://(?:www\.)?tiktok\.com/@[a-zA-Z0-9._-]+/video/([0-9]{8,23})/?"
               if platform == "tiktok" else
               r"https://(?:www\.)?facebook\.com/(?:[a-zA-Z0-9._-]+/videos/(?:[^/?#]+/)?|reel/)([0-9]{5,24})/?")
    match = re.fullmatch(pattern, target)
    require(match, "invalid_target")
    data = run_ytdlp_json(target, cmd_runner=runner, extra_args=_FLAGS)
    require(data, "public_access_required")
    require(str(data.get("id")) == match[1])
    title, desc = visible_body(data.get("title")), visible_body(data.get("description"))
    require(title or desc, "empty_result")
    metrics, approx, missing = extract_metrics({"views": data.get("view_count"), "likes": data.get("like_count"),
                                                 "comments": data.get("comment_count")})
    item = NormalizedItem("social", "social_free", platform, "post", target, item_id=match[1],
                          title=title, text=desc, author_name=clean_text(data.get("uploader")),
                          published_at=normalize_timestamp(data.get("timestamp")), metrics=metrics,
                          approx_metrics=approx, missing_fields=missing,
                          extra={"content_scope": "video_description" if desc else "title"})
    return [item], {"id": match[1]}, {"backend": "ytdlp_metadata", "warnings": ["metadata_only"]}
