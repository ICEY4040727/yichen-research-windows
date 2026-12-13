"""Secondary FxTwitter representations. These share one provider and its cooldown."""
from __future__ import annotations

import re

from ...core.interface import NormalizedItem
from ...core.normalize import clean_text, extract_metrics
from .http_utils import HttpTransport
from .platforms_global import _fx_tweet_to_item
from .public_data import load, require
from .quality import visible_body
from .recovery import Result


_BASE = "https://api.fxtwitter.com/"
_PROFILE = r"(?:https://(?:www\.)?(?:twitter|x)\.com/)?@?([a-zA-Z0-9_]{1,15})/?"
POST = r"https://(?:www\.)?(?:twitter|x)\.com/([A-Za-z0-9_]{1,15})/status/([0-9]{1,24})/?"


def _matches(row: dict, handle: str, key: str) -> bool:
    link = re.fullmatch(POST, str(row.get("url") or ""))
    return bool(link and link[1].casefold() == handle.casefold() and link[2] == key and
                str(row.get("id")) == key and (row.get("author") or {}).get("screen_name", "").casefold() == handle.casefold())


def media(target: str, limit: int, transport: HttpTransport) -> Result:
    match = re.fullmatch(r"media/([A-Za-z0-9_]{1,15})", target)
    require(match, "invalid_target")
    name = match[1]
    data = load(transport, _BASE + "2/profile/" + name + "/media")
    require(data.get("code") == 200, "public_parse_failed")
    items, seen = [], set()
    for post in data.get("results") or []:
        if not isinstance(post, dict) or not post.get("media"):
            continue
        key = str(post.get("id") or "")
        if key in seen or not _matches(post, name, key):
            continue
        item = _fx_tweet_to_item(post)
        if not (item.text or item.title or item.extra.get("image_urls") or item.extra.get("video_url")):
            continue
        seen.add(key)
        item.extra["content_scope"] = "author_media"
        items.append(item)
    require(items, "empty_result")
    return items[:limit], {}, {"backend": "fx_media", "warnings": ["author_media_only"]}


def read(target: str, action: str, transport: HttpTransport, *, chinese: bool = False) -> Result:
    if action == "profile":
        match = re.fullmatch(_PROFILE, target)
        require(match, "invalid_target")
        name = match[1]
        data = load(transport, _BASE + name)
        row = data.get("user") or {}
        require(data.get("code") == 200 and str(row.get("screen_name")).casefold() == name.casefold()
                and str(row.get("id") or "").isdigit())
        metrics, approx, missing = extract_metrics({"posts": row.get("tweets"), "followers": row.get("followers"),
                                                    "following": row.get("following")})
        item = NormalizedItem("social", "social_free", "x", "profile", "https://x.com/" + name,
                              item_id=str(row["id"]), author_handle=name, author_name=clean_text(row.get("name")),
                              title=clean_text(row.get("name")), text=visible_body(row.get("description")),
                              metrics=metrics, approx_metrics=approx, missing_fields=missing)
        return [item], {}, {"backend": "fx_user"}
    match = re.fullmatch(POST, target)
    require(match, "invalid_target")
    name, key = match.groups()
    data = load(transport, _BASE + name + "/status/" + key + ("/zh" if chinese else ""))
    row = data.get("tweet") or {}
    require(data.get("code") == 200 and _matches(row, name, key))
    item = _fx_tweet_to_item(row)
    require(item.title or item.text or item.extra.get("image_urls") or item.extra.get("video_url"), "empty_result")
    if chinese:
        translation = row.get("translation") or {}
        require(translation.get("target_lang") in {"zh", "zh-cn", "zh-tw"} and visible_body(translation.get("text")),
                "empty_result")
        # Never overwrite the original with a machine-generated translation.
        item.extra["machine_translation_zh"] = clean_text(translation["text"])
    return [item], {}, {"backend": "fx_status", "warnings": ["machine_translation"] if chinese else []}
