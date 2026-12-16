"""Verify a channel independently of recommendations, and read a bounded public videos tab."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from urllib.parse import parse_qs, quote, unquote, urlsplit

from ...core.interface import NormalizedItem
from ...core.normalize import clean_text, extract_metrics
from .discovery import PublicSourceError
from .free_state import retry_after
from .http_utils import DEFAULT_UA, HttpTransport, extract_assigned_json
from .public_data import require

_ROOT = "https://www.youtube.com"
_CHANNEL = r"UC[A-Za-z0-9_-]{22}"
_CHECK = re.compile(r"<title[^>]*>[^<]*(?:verify|sign[ -]?in|captcha|consent|unusual traffic)|"
                    r"confirm you.re not a bot|our systems have detected unusual traffic|"
                    r"<(?:form|iframe)[^>]*(?:recaptcha|consent\.youtube)|<title>登录", re.I)


def _get(node, *keys):
    for k in keys:
        if not isinstance(node, dict):
            return None
        node = node.get(k)
    return node


def _path(url: str) -> str:
    if not isinstance(url, str):
        return ""
    link = urlsplit(url)
    if link.netloc and (link.netloc not in {"www.youtube.com", "youtube.com", "m.youtube.com"}
                        or link.scheme != "https"):
        return ""
    return unquote(link.path).rstrip("/")


def _identity(url: str) -> str:
    path = _path(url)
    return path.casefold() if path.startswith("/@") else path


def _vanity(meta: dict) -> str:
    # YouTube may label the vanity URL with http. It is evidence, never a request destination.
    value = meta.get("vanityChannelUrl") or ""
    if not isinstance(value, str):
        return ""
    return _identity(value.replace("http://", "https://", 1) if value.startswith("http://") else value)


def _check_response(resp) -> None:
    if resp.status == 429:
        raise PublicSourceError("public_read_limited", "YouTube rate limited.", delay=retry_after(resp.headers))
    dest = urlsplit(resp.url or "")
    if (resp.status in (401, 403, 451) or _CHECK.search(resp.text()[:100000])
            or re.search(r"/(?:signin|login|consent|challenge)(?:/|$)", dest.path, re.I)
            or dest.hostname in {"consent.youtube.com", "accounts.google.com", "consent.google.com"}):
        raise PublicSourceError("public_access_required", "The public YouTube page is not available.")


def url_for(target: str) -> str:
    raw = target.strip().rstrip("/")
    if re.fullmatch(_CHANNEL, raw):
        return _ROOT + "/channel/" + raw
    if raw.startswith(("https://", "http://")):
        return "https://" + raw.split("://", 1)[1]
    return _ROOT + "/@" + quote(raw.removeprefix("@"), safe=".-_")


def channel(url: str, transport: HttpTransport, *, expected: str = "", videos: bool = False) -> tuple:
    """Resolve only the channel metadata. Never infer the owner from a nested channelId."""
    target = _identity(url)
    require(target and target != "/@", "invalid_target")
    page = transport("GET", url, {"User-Agent": DEFAULT_UA}, None, 15.0, True)
    _check_response(page)
    require(page.status == 200, "public_search_unavailable")
    state = extract_assigned_json(page.text(), "var ytInitialData =") or {}
    meta = _get(state, "metadata", "channelMetadataRenderer") or {}
    require(isinstance(meta, dict), "public_parse_failed")
    cid = str(meta.get("externalId") or "")
    title = meta.get("title")
    require(isinstance(title, str) and title.strip() and re.fullmatch(_CHANNEL, cid), "public_parse_failed")
    require(not expected or cid == expected)
    canonical = "/channel/" + cid
    if meta.get("channelUrl"):
        require(_path(meta["channelUrl"]) == canonical)
    if meta.get("rssUrl"):
        require(meta["rssUrl"] == _ROOT + "/feeds/videos.xml?channel_id=" + cid)
    vanity = _vanity(meta)
    if videos:
        require(target.endswith("/videos"))
        target = target[:-7]
    if target.startswith("/@"):
        require(target == vanity)
    elif target.startswith("/channel/"):
        require(target == canonical)
    else:
        require(re.fullmatch(r"/(?:c|user)/[^/]+", target), "invalid_target")
    allowed = {canonical, target}
    if vanity.startswith("/@"):
        allowed.add(vanity)
    if page.url:
        require(_identity(page.url) in {p + ("/videos" if videos else "") for p in allowed})
    return state, meta


def _videos(url: str, cid: str, limit: int, transport: HttpTransport, reason: str) -> tuple:
    state, meta = channel(url.rstrip("/") + "/videos", transport, expected=cid, videos=True)
    tabs = _get(state, "contents", "twoColumnBrowseResultsRenderer", "tabs")
    require(isinstance(tabs, list), "public_parse_failed")
    chosen = [v["tabRenderer"] for v in tabs if _get(v, "tabRenderer", "selected") is True]
    require(len(chosen) == 1)
    tab = chosen[0]
    end = tab.get("endpoint")
    vanity = _vanity(meta)
    paths = {"/channel/" + cid}
    if vanity.startswith("/@"):
        paths.add(vanity)
    require(_get(end, "browseEndpoint", "browseId") == cid)
    require(_identity(_get(end, "commandMetadata", "webCommandMetadata", "url")) in {p+"/videos" for p in paths})
    base = _get(end, "browseEndpoint", "canonicalBaseUrl")
    require(not base or _identity(base) in paths)
    grid = _get(tab, "content", "richGridRenderer", "contents")
    require(isinstance(grid, list), "public_parse_failed")
    items, seen = [], set()
    for card in grid[:80]:
        video = _get(card, "richItemRenderer", "content", "lockupViewModel")
        if _get(video, "contentType") != "LOCKUP_CONTENT_TYPE_VIDEO":
            continue
        key = video.get("contentId")
        action = _get(video, "rendererContext", "commandContext", "onTap", "innertubeCommand")
        watch = _get(action, "commandMetadata", "webCommandMetadata", "url")
        title = _get(video, "metadata", "lockupMetadataViewModel", "title", "content")
        if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{11}", key)
                or key in seen or _get(action, "watchEndpoint", "videoId") != key
                or _path(watch) != "/watch" or parse_qs(urlsplit(watch).query, keep_blank_values=True).get("v") != [key]
                or not isinstance(title, str) or not clean_text(title)):
            continue
        seen.add(key)
        metrics, approx, missing = extract_metrics({})
        items.append(NormalizedItem(
            "social", "social_free", "youtube", "post", _ROOT+"/watch?v="+key,
            item_id=key, title=clean_text(title), author_id=cid, author_name=clean_text(meta["title"]),
            metrics=metrics, approx_metrics=approx, missing_fields=missing,
            extra={"public_source": "youtube-videos", "verified_channel_id": cid,
                   "content_scope": "recent_posts_sample"}))
        if len(items) >= limit:
            break
    require(items, "empty_result")
    return items, {"count": len(items)}, {"backend": "youtube_video_tab",
                                          "warnings": [reason, "channel_videos_only"]}


def atom(transport: HttpTransport, rss: str, channel_id: str, source: str, limit: int) -> tuple:
    """Fall back only on transient failures for an unfiltered channel, never on access gates."""
    failure = "atom_unavailable"
    try:
        response = transport("GET", rss, {"Accept": "application/atom+xml, application/xml"}, None, 15.0, True)
        _check_response(response)
        if response.status == 200:
            if response.url:
                require(response.url == rss)
            require(not re.search(r"<(?:!doctype\s+html|html|form)\b", response.text()[:2000], re.I),
                    "public_access_required")
            parsed = ET.fromstring(response.text())
            if parsed.tag == "{http://www.w3.org/2005/Atom}feed":
                return parsed, None
            require("html" not in parsed.tag.lower(), "public_access_required")
            failure = "atom_parse_failed"
        else:
            require(response.status in (500, 502, 503, 504), "public_search_unavailable")
    except ET.ParseError:
        failure = "atom_parse_failed"
    except (RuntimeError, OSError) as exc:
        # The HTTP transport wraps socket errors. A policy, identity or access failure is terminal.
        if isinstance(exc, PublicSourceError) or not isinstance(exc if isinstance(exc, OSError) else exc.__cause__, OSError):
            raise
        failure = "atom_network_error"
    if channel_id:
        return None, _videos(source or url_for(channel_id), channel_id, limit, transport, failure)
    raise PublicSourceError("public_search_unavailable", "Requested YouTube feed was unavailable.")


def valid_entry(entry, vid: str, ns: dict) -> bool:
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
        return False
    if (any((node.text or "").strip() != "yt:video:" + vid for node in entry.findall("atom:id", ns))
            or len(entry.findall("yt:videoId", ns)) != 1):
        return False
    for link in entry.findall("atom:link", ns):
        if link.get("rel", "alternate") != "alternate":
            continue
        url = link.get("href", "")
        path = _path(url)
        if path == "/watch":
            if parse_qs(urlsplit(url).query, keep_blank_values=True).get("v") != [vid]:
                return False
        elif path not in {"/shorts/" + vid, "/live/" + vid}:
            return False
    return True


def verify_feed(root, channel_id: str, ns: dict, playlist_id: str = "") -> None:
    """Verify filtered channel feeds too. A standalone playlist can have multiple owners."""
    for entry in root.findall("yt:playlistId", ns):
        require(playlist_id and (entry.text or "").strip() == playlist_id)
    if not channel_id:
        return
    feed_id = (root.findtext("yt:channelId", default="", namespaces=ns) or "").strip()
    # The top-level ID sometimes omits UC. Do not infer entry ownership from the short ID alone.
    feed_uri = (root.findtext("atom:author/atom:uri", default="", namespaces=ns) or "").strip()
    require(not feed_uri or _path(feed_uri) == "/channel/" + channel_id)
    require(not feed_id or feed_id in {channel_id, channel_id[2:]})
    for entry in root.findall("atom:entry", ns):
        owner = (entry.findtext("yt:channelId", default="", namespaces=ns) or "").strip()
        uri = (entry.findtext("atom:author/atom:uri", default="", namespaces=ns) or "").strip()
        require(not owner or owner == channel_id)
        require(not uri or _path(uri) == "/channel/" + channel_id)
        require(owner == channel_id or feed_id == channel_id or bool(uri))


def search_videos(query: str, limit: int, transport: HttpTransport) -> tuple:
    """Read only primary video cards on the requested public results page."""
    url = _ROOT + "/results?search_query=" + quote(query, safe="")
    page = transport("GET", url, {"User-Agent": DEFAULT_UA}, None, 15.0, False)
    _check_response(page)
    require(page.status == 200 and page.url == url, "public_search_unavailable")
    state = extract_assigned_json(page.text(), "var ytInitialData =") or {}
    blocks = _get(state, "contents", "twoColumnSearchResultsRenderer", "primaryContents",
                  "sectionListRenderer", "contents")
    require(isinstance(blocks, list), "public_parse_failed")
    seen, items = set(), []
    for block in blocks:
        cards = _get(block, "itemSectionRenderer", "contents")
        if not isinstance(cards, list):
            continue
        for card in cards:
            video = _get(card, "videoRenderer")
            key = _get(video, "videoId")
            if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{11}", key) or key in seen:
                continue
            if _get(video, "navigationEndpoint", "watchEndpoint", "videoId") != key:
                continue
            runs = _get(video, "title", "runs")
            title = "".join(r["text"] for r in runs if isinstance(_get(r, "text"), str)) if isinstance(runs, list) else ""
            if not title.strip():
                continue
            owners = _get(video, "ownerText", "runs")
            owner = owners[0] if isinstance(owners, list) and owners else {}
            cid = _get(owner, "navigationEndpoint", "browseEndpoint", "browseId")
            name = _get(owner, "text")
            metrics, approx, missing = extract_metrics({})
            items.append(NormalizedItem(
                "social", "social_free", "youtube", "search_hit", _ROOT + "/watch?v=" + key,
                item_id=key, title=clean_text(title), author_name=clean_text(name) if isinstance(name,str) else None,
                author_id=cid if isinstance(cid, str) and re.fullmatch(_CHANNEL,cid) else None,
                metrics=metrics, approx_metrics=approx, missing_fields=missing,
                extra={"public_source":"youtube-search", "content_scope":"title"}))
            seen.add(key)
            if len(items) >= min(limit, 20):
                break
        if len(items) >= min(limit, 20):
            break
    require(items, "empty_result")
    return items, {}, {"backend": "youtube_public_search"}
