"""Tier-1 zero-config free adapters for the 8 global closed social platforms.

Covered platforms:
1. youtube: InnerTube IOS+?key= transcripts, hidden UULF/UUSH/UULV/UULP Atom RSS,
   Return YouTube Dislike, oEmbed, optional yt-dlp (search/post/comments/channel/heatmap).
2. reddit: Arctic Shift API (posts/comments tree <=25k/subreddit/user/url lookup, strictly
   tagged non_commercial_only=True) + oEmbed.
3. x: FxTwitter v2 (status + full X Article DraftJS, thread, conversation replies, profile,
   statuses timeline), VxTwitter fallback, Syndication timeline-list (90 tweets), surviving
   Nitter Fork search RSS (nitter.mie.foundation / nitter.mizuki.st).
4. tiktok: Unsigned official /api/comment/list & /api-live/user/room, web SSR itemStruct
   (with native WebVTT subtitles & imagePost), TikWM 10 open endpoints, optional yt-dlp.
5. linkedin: jobs-guest search + typeaheadHits + jobPosting JD, /company JSON-LD (employees +
   4 latest posts), /posts & 31KB /embed/feed/update JSON-LD (body + featured comments), /pulse.
6. instagram: HTML SSR data-sjs (39 post fields + top 12 comments + exact profile followers),
   optional yt-dlp cookie-free Reels.
7. facebook: Sec-Fetch-* navigation headers SSR (page followers, post + top comments, public
   events), plugins/post.php, optional yt-dlp (incl. facebook:ads).
8. threads: Mastodon Fediverse cross-protocol JSON API + threads.com HTML SSR data-sjs
   (110+ fields incl. voice transcript and top replies).
"""

from __future__ import annotations

import email.utils
import json
import re
from contextlib import suppress
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import timezone
from typing import Any, Dict, List, Optional, Tuple

from ...core.interface import NormalizedItem
from ...core.normalize import clean_text, extract_metrics, normalize_timestamp
from .discovery import GLOBAL_MIRROR_POOL, GLOBAL_PACER, MirrorHealthPool
from .enrichment import OPTIONAL_ERRORS, _caption_text
from .http_utils import (
    DEFAULT_UA,
    CmdRunner,
    HttpTransport,
    deep_find_dicts,
    default_cmd_runner,
    default_http_transport,
    extract_assigned_json,
    extract_data_sjs_blocks,
    extract_json_ld,
    extract_meta_tags,
    extract_script_by_id,
    run_ytdlp_json,
    strip_html,
)


def _parse_rfc2822_iso(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()
    except Exception:
        return normalize_timestamp(raw)


# =====================================================================
# 1. YOUTUBE
# =====================================================================

_YT_ID_RE = re.compile(r"(?:youtube\.com/(?:watch\?v=|shorts/|live/|embed/)|youtu\.be/)([A-Za-z0-9_-]{11})")


def _yt_extract_id(url_or_id: str) -> Optional[str]:
    m = _YT_ID_RE.search(url_or_id)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", url_or_id.strip()):
        return url_or_id.strip()
    return None


def _yt_fetch_ios_transcript(video_id: str, html_text: str, transport: HttpTransport) -> Optional[str]:
    """Use InnerTube IOS+?key= to bypass 2026 static timedtext 0-byte empty responses."""
    m_key = re.search(r'"INNERTUBE_API_KEY"\s*:\s*"([^"]+)"', html_text)
    if not m_key:
        return None
    api_key = m_key.group(1)
    ios_ua = "com.google.ios.youtube/20.10.4 (iPhone16,2; U; CPU iOS 18_3_2 like Mac OS X;)"
    body = json.dumps(
        {
            "videoId": video_id,
            "context": {
                "client": {
                    "clientName": "IOS",
                    "clientVersion": "20.10.4",
                    "hl": "en",
                    "gl": "US",
                }
            },
        }
    ).encode("utf-8")
    p_resp = transport(
        "POST",
        f"https://www.youtube.com/youtubei/v1/player?key={urllib.parse.quote(api_key)}",
        {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": ios_ua},
        body,
        15.0,
        True,
    )
    if p_resp.status != 200:
        return None
    try:
        pdata = p_resp.json()
    except ValueError:
        return None
    tracks = ((((pdata.get("captions") or {}).get("playerCaptionsTracklistRenderer")) or {}).get("captionTracks")) or []
    if not tracks:
        return None
    # Prefer non-ASR English/Chinese, fallback first track
    chosen = tracks[0]
    for tr in tracks:
        if tr.get("kind") != "asr" and str(tr.get("languageCode") or "").startswith(("en", "zh")):
            chosen = tr
            break
    base_url = str(chosen.get("baseUrl") or "")
    if not base_url:
        return None
    t_url = base_url + ("&fmt=json3" if "fmt=" not in base_url else "")
    t_resp = transport("GET", t_url, {"Accept": "application/json", "User-Agent": ios_ua}, None, 15.0, True)
    if t_resp.status != 200 or not t_resp.body:
        return None
    try:
        j3 = t_resp.json()
        lines: List[str] = []
        for ev in j3.get("events") or []:
            segs = ev.get("segs") or []
            chunk = "".join(str(s.get("utf8") or "") for s in segs if isinstance(s, dict)).strip()
            if chunk and chunk != "\n":
                lines.append(chunk)
        return clean_text(" ".join(lines))
    except ValueError:
        return clean_text(strip_html(t_resp.text()))


def _yt_extract_heatmap_peaks(html_text: str, top_k: int = 3) -> List[Dict[str, Any]]:
    """Extract top most-replayed segments (100-point heatmap) from ytInitialData when available."""
    init_data = extract_assigned_json(html_text, "var ytInitialData =")
    if not isinstance(init_data, dict):
        return []
    markers = deep_find_dicts(
        init_data,
        lambda d: "heatMarkerRenderer" in d and isinstance(d["heatMarkerRenderer"], dict),
        max_hits=120,
    )
    parsed: List[Tuple[float, int, int]] = []
    for m in markers:
        hm = m["heatMarkerRenderer"]
        score = float(hm.get("heatMarkerIntensityScoreNormalized") or 0.0)
        start_ms = int(hm.get("timeRangeStartMillis") or 0)
        dur_ms = int(hm.get("markerDurationMillis") or 0)
        if score > 0:
            parsed.append((score, start_ms, dur_ms))
    if not parsed:
        return []
    parsed.sort(key=lambda x: x[0], reverse=True)
    return [
        {
            "start_sec": round(st / 1000.0, 1),
            "end_sec": round((st + dur) / 1000.0, 1),
            "intensity": round(sc, 3),
        }
        for sc, st, dur in parsed[:top_k]
    ]


def youtube_post(
    url_or_id: str,
    *,
    include_transcript: bool = False,
    transport: HttpTransport = default_http_transport,
    cmd_runner: CmdRunner = default_cmd_runner,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    vid = _yt_extract_id(url_or_id)
    if not vid:
        raise ValueError(f"Could not extract YouTube 11-char video ID from {url_or_id!r}")
    canonical = f"https://www.youtube.com/watch?v={vid}"

    # Pure HTTP watch page + InnerTube IOS transcript (zero external binary needed)
    watch_resp = transport(
        "GET",
        canonical,
        {"User-Agent": DEFAULT_UA, "Accept-Language": "en-US,en;q=0.9"},
        None,
        15.0,
        True,
    )
    transcript: Optional[str] = None
    if watch_resp.status == 200 and watch_resp.body:
        html_text = watch_resp.text()
        player = extract_assigned_json(html_text, "var ytInitialPlayerResponse =") or {}
        vd = player.get("videoDetails") or {}
        micro = ((player.get("microformat") or {}).get("playerMicroformatRenderer")) or {}
        if vd.get("title") or vd.get("videoId"):
            if include_transcript:
                with suppress(*OPTIONAL_ERRORS):
                    transcript = _yt_fetch_ios_transcript(vid, html_text, transport)
            dislikes = ryd_likes = None
            with suppress(*OPTIONAL_ERRORS):
                ryd = transport("GET", f"https://returnyoutubedislikeapi.com/votes?videoId={vid}",
                                {"Accept": "application/json"}, None, 6.0, True)
                if ryd.status == 200:
                    rdata = ryd.json()
                    dislikes = rdata.get("dislikes")
                    ryd_likes = rdata.get("likes")
            metrics, approx, missing = extract_metrics(
                {"views": vd.get("viewCount"), "likes": ryd_likes}
            )
            heatmap_peaks = []
            with suppress(*OPTIONAL_ERRORS):
                heatmap_peaks = _yt_extract_heatmap_peaks(html_text)
            yt_extra: Dict[str, Any] = {
                "length_seconds": vd.get("lengthSeconds"),
                "estimated_dislikes": dislikes,
                "is_live": vd.get("isLiveContent"),
            }
            if heatmap_peaks:
                yt_extra["most_replayed_peaks"] = heatmap_peaks
            item = NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="youtube",
                item_type="post",
                canonical_url=canonical,
                item_id=vid,
                title=clean_text(vd.get("title")),
                text=clean_text(vd.get("shortDescription")),
                transcript=transcript,
                author_name=clean_text(vd.get("author")),
                author_id=str(vd.get("channelId")) if vd.get("channelId") else None,
                published_at=normalize_timestamp(micro.get("publishDate") or micro.get("uploadDate")),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
                extra=yt_extra,
            )
            return [item], vd, {"backend": "youtube_watch_and_innertube_ios"}

    # Fallback: optional local yt-dlp, then oEmbed
    ytd = run_ytdlp_json(canonical, cmd_runner=cmd_runner)
    if ytd:
        metrics, approx, missing = extract_metrics(
            {
                "views": ytd.get("view_count"),
                "likes": ytd.get("like_count"),
                "comments": ytd.get("comment_count"),
            }
        )
        return (
            [
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="youtube",
                    item_type="post",
                    canonical_url=canonical,
                    item_id=vid,
                    title=clean_text(ytd.get("title")),
                    text=clean_text(ytd.get("description")),
                    author_name=clean_text(ytd.get("uploader") or ytd.get("channel")),
                    author_id=str(ytd.get("channel_id")) if ytd.get("channel_id") else None,
                    published_at=normalize_timestamp(ytd.get("timestamp")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                    extra={"duration": ytd.get("duration"), "has_heatmap": bool(ytd.get("heatmap"))},
                )
            ],
            ytd,
            {"backend": "youtube_ytdlp"},
        )

    oe = transport("GET", f"https://www.youtube.com/oembed?url={urllib.parse.quote(canonical, safe='')}&format=json", {}, None, 10.0, True)
    if oe.status != 200:
        raise RuntimeError(f"YouTube oEmbed returned HTTP {oe.status}")
    od = oe.json()
    metrics, approx, missing = extract_metrics({})
    return (
        [
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="youtube",
                item_type="post",
                canonical_url=canonical,
                item_id=vid,
                title=clean_text(od.get("title")),
                author_name=clean_text(od.get("author_name")),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
            )
        ],
        od,
        {"backend": "youtube_oembed"},
    )


def youtube_profile(
    target: str, *, include_posts: bool = True, limit: int = 15, feed_kind: str = "all",
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    """Read the channel itself, optionally supplement it with the requested feed."""
    raw = target.strip().rstrip("/")
    if raw.startswith(("https://", "http://")):
        url = raw
    elif re.fullmatch(r"UC[A-Za-z0-9_-]{22}", raw):
        url = "https://www.youtube.com/channel/" + raw
    else:
        url = "https://www.youtube.com/@" + urllib.parse.quote(raw.lstrip("@"), safe=".-_")
    page = transport("GET", url, {"User-Agent": DEFAULT_UA}, None, 15.0, True)
    if page.status != 200:
        raise RuntimeError(f"YouTube channel returned HTTP {page.status}")
    state = extract_assigned_json(page.text(), "var ytInitialData =") or {}
    meta = (state.get("metadata") or {}).get("channelMetadataRenderer") or {}
    cid, title = str(meta.get("externalId") or ""), clean_text(meta.get("title"))
    if not title or not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", cid):
        raise RuntimeError("YouTube returned no channel metadata.")
    vanity = str(meta.get("vanityChannelUrl") or "").rstrip("/")
    handle = vanity.rsplit("/", 1)[-1] if "/@" in vanity else None
    metrics, approx, missing = extract_metrics({})
    profile = NormalizedItem(
        "social", "social_free", "youtube", "profile", f"https://www.youtube.com/channel/{cid}",
        item_id=cid, title=title, text=clean_text(meta.get("description")), author_id=cid,
        author_name=title, author_handle=handle, metrics=metrics, approx_metrics=approx,
        missing_fields=missing,
    )
    items = [profile]
    if include_posts:
        with suppress(*OPTIONAL_ERRORS):
            posts, _, _ = youtube_profile_or_collection(cid, limit=limit, feed_kind=feed_kind, transport=transport)
            items.extend(posts[:limit])
    return items, meta, {"backend": "youtube_channel_metadata"}


def youtube_profile_or_collection(
    target: str,
    *,
    limit: int = 15,
    feed_kind: str = "all",
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    """Fetch channel or playlist via official zero-block Atom RSS (supports UULF/UUSH/UULV/UULP)."""
    raw = target.strip()
    channel_id = ""
    playlist_id = ""
    m_pl = re.search(r"[?&]list=([A-Za-z0-9_-]+)", raw)
    if m_pl:
        playlist_id = m_pl.group(1)
    elif raw.startswith(("PL", "UU", "OLAK")):
        playlist_id = raw
    else:
        m_uc = re.search(r"(UC[A-Za-z0-9_-]{22})", raw)
        if m_uc:
            channel_id = m_uc.group(1)
        else:
            # Resolve @handle page to UC channel ID
            handle_url = raw if raw.startswith("http") else f"https://www.youtube.com/{raw if raw.startswith('@') else '@' + raw}"
            page = transport("GET", handle_url, {"User-Agent": DEFAULT_UA}, None, 15.0, True)
            m_uc2 = re.search(r'"(?:channelId|externalId)"\s*:\s*"(UC[A-Za-z0-9_-]{22})"', page.text())
            if m_uc2:
                channel_id = m_uc2.group(1)

    if channel_id and feed_kind in {"posts", "community"}:
        # Step-2 Upgrade: Zero-login InnerTube /browse for Channel Community Posts tab
        browse_body = json.dumps(
            {
                "browseId": channel_id,
                "params": "EgVwb3N0c_IGBAoCSgA%3D",
                "context": {
                    "client": {
                        "clientName": "WEB",
                        "clientVersion": "2.20261206.00.00",
                        "hl": "en",
                        "gl": "US",
                    }
                },
            }
        ).encode("utf-8")
        b_resp = transport(
            "POST",
            "https://www.youtube.com/youtubei/v1/browse?prettyPrint=false",
            {"Content-Type": "application/json", "User-Agent": DEFAULT_UA},
            browse_body,
            15.0,
            True,
        )
        if b_resp.status != 200:
            raise RuntimeError(f"YouTube community posts browse returned HTTP {b_resp.status}")
        b_data = b_resp.json()
        post_nodes = deep_find_dicts(
            b_data,
            lambda d: "backstagePostRenderer" in d and isinstance(d["backstagePostRenderer"], dict),
            max_hits=max(limit, 20),
        )
        c_items: List[NormalizedItem] = []
        for node in post_nodes[:limit]:
            bp = node["backstagePostRenderer"]
            pid = str(bp.get("postId") or "")
            runs = ((bp.get("contentText") or {}).get("runs")) or []
            txt = clean_text("".join(str(r.get("text") or "") for r in runs if isinstance(r, dict)))
            author_runs = ((bp.get("authorText") or {}).get("runs")) or []
            author_n = clean_text(author_runs[0].get("text")) if author_runs and isinstance(author_runs[0], dict) else None
            vote_txt = ((bp.get("voteCount") or {}).get("simpleText"))
            cm, ca, cmiss = extract_metrics({"likes": vote_txt})
            c_items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="youtube",
                    item_type="post",
                    canonical_url=f"https://www.youtube.com/post/{pid}" if pid else None,
                    item_id=pid or None,
                    text=txt,
                    author_name=author_n,
                    author_id=channel_id,
                    metrics=cm,
                    approx_metrics=ca,
                    missing_fields=cmiss,
                    extra={"feed_kind": "community_posts"},
                )
            )
        return c_items, {"channel_id": channel_id, "count": len(c_items)}, {"backend": "youtube_innertube_community_posts"}

    if channel_id and not playlist_id:
        prefix_map = {"long": "UULF", "shorts": "UUSH", "live": "UULV", "popular": "UULP"}
        if feed_kind in prefix_map:
            playlist_id = prefix_map[feed_kind] + channel_id[2:]

    if playlist_id:
        rss_url = f"https://www.youtube.com/feeds/videos.xml?playlist_id={urllib.parse.quote(playlist_id)}"
    elif channel_id:
        rss_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={urllib.parse.quote(channel_id)}"
    else:
        raise ValueError(f"Could not resolve YouTube channel/playlist ID from {target!r}")

    resp = transport("GET", rss_url, {"Accept": "application/atom+xml, application/xml"}, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"YouTube Atom RSS returned HTTP {resp.status}")
    root = ET.fromstring(resp.text())
    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "yt": "http://www.youtube.com/xml/schemas/2015",
        "media": "http://search.yahoo.com/mrss/",
    }
    items: List[NormalizedItem] = []
    for entry in root.findall("atom:entry", ns)[:limit]:
        vid = (entry.findtext("yt:videoId", default="", namespaces=ns) or "").strip()
        title = clean_text(entry.findtext("atom:title", default="", namespaces=ns))
        author = clean_text(entry.findtext("atom:author/atom:name", default="", namespaces=ns))
        published = normalize_timestamp(entry.findtext("atom:published", default="", namespaces=ns))
        desc = clean_text(entry.findtext("media:group/media:description", default="", namespaces=ns), max_chars=400)
        stat_el = entry.find("media:group/media:community/media:statistics", ns)
        views = stat_el.attrib.get("views") if stat_el is not None else None
        metrics, approx, missing = extract_metrics({"views": views})
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="youtube",
                item_type="post",
                canonical_url=f"https://www.youtube.com/watch?v={vid}" if vid else None,
                item_id=vid or None,
                title=title,
                text=desc,
                author_name=author,
                author_id=channel_id or None,
                published_at=published,
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
            )
        )
    return items, {"rss_url": rss_url, "count": len(items)}, {"backend": "youtube_atom_rss", "feed_kind": feed_kind}


def youtube_search(
    query: str,
    *,
    limit: int = 10,
    cmd_runner: CmdRunner = default_cmd_runner,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    data = run_ytdlp_json(f"ytsearch{min(limit, 20)}:{query}", cmd_runner=cmd_runner, extra_args=["--flat-playlist"])
    if not data:
        raise RuntimeError("YouTube zero-key search requires local yt-dlp binary (or configure YOUTUBE_API_KEY in Tier-2).")
    items: List[NormalizedItem] = []
    for entry in (data.get("entries") or [])[:limit]:
        if not isinstance(entry, dict):
            continue
        vid = str(entry.get("id") or "")
        metrics, approx, missing = extract_metrics({"views": entry.get("view_count")})
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="youtube",
                item_type="search_hit",
                canonical_url=f"https://www.youtube.com/watch?v={vid}" if vid else clean_text(entry.get("url")),
                item_id=vid or None,
                title=clean_text(entry.get("title")),
                author_name=clean_text(entry.get("channel") or entry.get("uploader")),
                author_id=str(entry.get("channel_id")) if entry.get("channel_id") else None,
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
                extra={"duration": entry.get("duration")},
            )
        )
    return items, data, {"backend": "youtube_ytdlp_search"}


# =====================================================================
# 2. REDDIT (Arctic Shift 20 endpoints — strictly non-commercial + Redlib)
# =====================================================================

_ARCTIC_BASE = "https://arctic-shift.photon-reddit.com/api"


def _reddit_norm_post(row: Dict[str, Any], backend: str) -> NormalizedItem:
    pid = str(row.get("id") or "")
    permalink = str(row.get("permalink") or "")
    canonical = f"https://www.reddit.com{permalink}" if permalink.startswith("/") else (row.get("url") or f"https://redd.it/{pid}")
    metrics, approx, missing = extract_metrics(
        {"likes": row.get("score") or row.get("ups"), "comments": row.get("num_comments")}
    )
    # Step-2 Upgrade: extract direct Reddit image / gallery / video URLs
    rd_extra: Dict[str, Any] = {
        "subreddit": row.get("subreddit"),
        "external_url": row.get("url") if row.get("url") != canonical else None,
        "non_commercial_only": True,
        "score_note": "Arctic Shift backfills final scores ~36h after posting" if "arctic" in backend else None,
    }
    ext_u = str(row.get("url") or "")
    if "i.redd.it/" in ext_u:
        rd_extra["image_urls"] = [ext_u]
    rv = (((row.get("secure_media") or row.get("media") or {}).get("reddit_video")) or {})
    if isinstance(rv, dict) and rv.get("fallback_url"):
        rd_extra["video_url"] = rv["fallback_url"]
    meta_media = row.get("media_metadata")
    if isinstance(meta_media, dict):
        gal_urls = []
        for mval in meta_media.values():
            if isinstance(mval, dict):
                su = ((mval.get("s") or {}).get("u"))
                if su:
                    gal_urls.append(str(su).replace("&amp;", "&"))
        if gal_urls:
            rd_extra["image_urls"] = gal_urls

    return NormalizedItem(
        source_domain="social",
        provider_id="social_free",
        platform="reddit",
        item_type="post",
        canonical_url=clean_text(canonical),
        item_id=pid or None,
        title=clean_text(row.get("title")),
        text=clean_text(row.get("selftext")),
        author_handle=clean_text(row.get("author")),
        published_at=normalize_timestamp(row.get("created_utc")),
        metrics=metrics,
        approx_metrics=approx,
        missing_fields=missing,
        extra=rd_extra,
    )


def reddit_users(
    target: str, *, exact: bool = True, include_posts: bool = False, limit: int = 20,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    raw = target.strip()
    if raw.startswith(("https://", "http://")):
        raw = urllib.parse.urlparse(raw).path
    author = re.sub(r"^/?(?:u|user)/", "", raw.strip("/"), flags=re.I).lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", author):
        raise ValueError("Expected a Reddit username or profile link.")
    params = {"author" if exact else "author_prefix": author, "limit": 1 if exact else min(limit, 100)}
    url = f"{_ARCTIC_BASE}/users/search?" + urllib.parse.urlencode(params)
    resp = transport("GET", url, {"Accept": "application/json"}, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"Reddit public user summary returned HTTP {resp.status}")
    payload = resp.json()
    items: List[NormalizedItem] = []
    for row in (payload.get("data") or [])[:limit]:
        name = str(row.get("author") or "")
        if not name.lower().startswith(author.lower()) or (exact and name.lower() != author.lower()):
            continue
        meta = row.get("_meta") or {}
        metrics, approx, missing = extract_metrics({"posts": meta.get("num_posts"), "comments": meta.get("num_comments")})
        items.append(NormalizedItem(
            "social", "social_free", "reddit", "profile", f"https://www.reddit.com/user/{name}/",
            item_id=str(row.get("id") or name), title=name, author_handle=name, metrics=metrics,
            approx_metrics=approx, missing_fields=missing, extra={"non_commercial_only": True, "content_scope": "archive_summary"},
        ))
        if exact:
            if include_posts:
                with suppress(*OPTIONAL_ERRORS):
                    posts, _, _ = reddit_search_or_collection("", author=name, limit=limit, transport=transport)
                    items.extend(posts[:limit])
            break
    return items, payload, {"backend": "reddit_public_users"}


def reddit_search_or_collection(
    query: str,
    *,
    subreddit: Optional[str] = None,
    author: Optional[str] = None,
    limit: int = 20,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    raw = query.strip()
    m_sub = re.match(r"^r/([A-Za-z0-9_]+)(?:\s+(.*))?$", raw, re.IGNORECASE)
    if m_sub:
        subreddit = m_sub.group(1)
        raw = (m_sub.group(2) or "").strip()
    m_sub_url = re.search(r"reddit\.com/r/([A-Za-z0-9_]+)/?(?:\?|$)", raw)
    if m_sub_url:
        subreddit = m_sub_url.group(1)
        raw = ""

    params: Dict[str, Any] = {"limit": min(limit, 100), "sort": "desc"}
    if subreddit:
        params["subreddit"] = subreddit
    if author:
        params["author"] = author
    if raw.startswith(("http://", "https://")):
        params["url"] = raw
    elif raw:
        params["title"] = raw

    if not any(k in params for k in ("subreddit", "author", "url")):
        raise RuntimeError(
            "Reddit free search requires a subreddit (e.g. 'r/MachineLearning keyword'), author, or post URL."
        )

    url = f"{_ARCTIC_BASE}/posts/search?" + urllib.parse.urlencode(params)
    resp = transport("GET", url, {"Accept": "application/json"}, None, 20.0, True)
    if resp.status != 200:
        raise RuntimeError(f"Reddit public search returned HTTP {resp.status}")
    payload = resp.json()
    rows = payload.get("data") or []
    items = [_reddit_norm_post(r, "arctic_shift") for r in rows[:limit] if isinstance(r, dict)]
    return items, payload, {"backend": "reddit_arctic_shift", "non_commercial_only": True, "subreddit": subreddit}


def reddit_post(
    url_or_id: str,
    *,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    m = re.search(r"/comments/([a-z0-9]+)", url_or_id, re.IGNORECASE)
    pid = m.group(1) if m else url_or_id.strip()
    resp = transport("GET", f"{_ARCTIC_BASE}/posts/ids?ids={urllib.parse.quote(pid)}", {"Accept": "application/json"}, None, 15.0, True)
    if resp.status == 200:
        payload = resp.json()
        rows = payload.get("data") or []
        if rows:
            return [_reddit_norm_post(rows[0], "arctic_shift")], payload, {"backend": "reddit_arctic_shift_ids", "non_commercial_only": True}
    # Fallback: official zero-login oEmbed
    oe = transport("GET", f"https://www.reddit.com/oembed?url={urllib.parse.quote(url_or_id, safe='')}", {"Accept": "application/json"}, None, 10.0, True)
    if oe.status != 200:
        raise RuntimeError(f"Reddit post lookup failed (oEmbed HTTP {oe.status})")
    od = oe.json()
    metrics, approx, missing = extract_metrics({})
    return (
        [
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="reddit",
                item_type="post",
                canonical_url=url_or_id,
                item_id=pid,
                title=clean_text(od.get("title")),
                author_handle=clean_text(od.get("author_name")),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
            )
        ],
        od,
        {"backend": "reddit_oembed"},
    )


def reddit_comments(
    url_or_id: str,
    *,
    limit: int = 30,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    m = re.search(r"/comments/([a-z0-9]+)", url_or_id, re.IGNORECASE)
    pid = m.group(1) if m else url_or_id.strip()
    url = f"{_ARCTIC_BASE}/comments/tree?link_id={urllib.parse.quote(pid)}&limit={min(limit, 500)}"
    resp = transport("GET", url, {"Accept": "application/json"}, None, 20.0, True)
    if resp.status != 200:
        raise RuntimeError(f"Reddit comments lookup returned HTTP {resp.status}")
    payload = resp.json()
    items: List[NormalizedItem] = []

    def _walk(nodes: Any, depth: int = 0) -> None:
        if not isinstance(nodes, list) or len(items) >= limit:
            return
        for node in nodes:
            if len(items) >= limit:
                return
            if not isinstance(node, dict):
                continue
            data = node.get("data") if isinstance(node.get("data"), dict) else node
            body = clean_text(data.get("body"))
            if body:
                metrics, approx, missing = extract_metrics({"likes": data.get("score")})
                items.append(
                    NormalizedItem(
                        source_domain="social",
                        provider_id="social_free",
                        platform="reddit",
                        item_type="comment",
                        canonical_url=url_or_id,
                        item_id=str(data.get("id") or ""),
                        text=body,
                        author_handle=clean_text(data.get("author")),
                        published_at=normalize_timestamp(data.get("created_utc")),
                        metrics=metrics,
                        approx_metrics=approx,
                        missing_fields=missing,
                        extra={"depth": depth, "non_commercial_only": True},
                    )
                )
            replies = data.get("replies")
            if isinstance(replies, dict):
                children = (replies.get("data") or {}).get("children") or []
                _walk(children, depth + 1)
            elif isinstance(replies, list):
                _walk(replies, depth + 1)

    _walk(payload.get("data") or [])
    return items, payload, {"backend": "reddit_arctic_shift_comment_tree", "non_commercial_only": True}


# =====================================================================
# 3. X (TWITTER) — FxTwitter v2 + Syndication List + Surviving Nitter RSS
# =====================================================================

_NITTER_SEARCH_INSTANCES: Tuple[str, ...] = (
    "https://nitter.mie.foundation",
    "https://nitter.mizuki.st",
)


def _fx_tweet_to_item(tweet: Dict[str, Any], fallback_url: Optional[str] = None) -> NormalizedItem:
    author = tweet.get("author") or {}
    handle = clean_text(author.get("screen_name"))
    tid = str(tweet.get("id") or "")
    text = clean_text(tweet.get("text"))
    title: Optional[str] = None
    article = tweet.get("article")
    if isinstance(article, dict):
        title = clean_text(article.get("title"))
        blocks = ((article.get("content") or {}).get("blocks")) or []
        if isinstance(blocks, list) and blocks:
            art_text = "\n\n".join(str(b.get("text") or "").strip() for b in blocks if isinstance(b, dict) and b.get("text"))
            if art_text:
                text = clean_text(art_text)
    metrics, approx, missing = extract_metrics(
        {
            "views": tweet.get("views"),
            "likes": tweet.get("likes"),
            "comments": tweet.get("replies"),
            "shares": tweet.get("retweets"),
            "bookmarks": tweet.get("bookmarks"),
        }
    )
    fx_extra: Dict[str, Any] = {
        "quotes": tweet.get("quotes"),
        "is_article": isinstance(article, dict),
    }
    media = tweet.get("media") or {}
    if isinstance(media, dict):
        photos = [p.get("url") for p in (media.get("photos") or []) if isinstance(p, dict) and p.get("url")]
        videos = [v.get("url") for v in (media.get("videos") or []) if isinstance(v, dict) and v.get("url")]
        if photos:
            fx_extra["image_urls"] = photos
        if videos:
            fx_extra["video_url"] = videos[0]
    return NormalizedItem(
        source_domain="social",
        provider_id="social_free",
        platform="x",
        item_type="post",
        canonical_url=clean_text(tweet.get("url")) or fallback_url or (f"https://x.com/{handle or 'i'}/status/{tid}" if tid else None),
        item_id=tid or None,
        title=title,
        text=text,
        author_name=clean_text(author.get("name")),
        author_handle=handle,
        author_id=str(author.get("id")) if author.get("id") else None,
        published_at=_parse_rfc2822_iso(tweet.get("created_at")) or normalize_timestamp(tweet.get("created_timestamp")),
        metrics=metrics,
        approx_metrics=approx,
        missing_fields=missing,
        extra=fx_extra,
    )


def x_post(
    url_or_id: str,
    *,
    expand_thread: bool = False,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    m = re.search(r"/status/(\d+)", url_or_id)
    tid = m.group(1) if m else url_or_id.strip()
    if not tid.isdigit():
        raise ValueError(f"Could not extract numeric X status ID from {url_or_id!r}")
    endpoint = f"https://api.fxtwitter.com/2/thread/{tid}" if expand_thread else f"https://api.fxtwitter.com/2/status/{tid}"
    resp = transport("GET", endpoint, {"Accept": "application/json"}, None, 15.0, True)
    if resp.status == 200:
        payload = resp.json()
        if expand_thread and isinstance(payload.get("thread"), list) and payload["thread"]:
            items = [_fx_tweet_to_item(t) for t in payload["thread"] if isinstance(t, dict)]
            return items, payload, {"backend": "fxtwitter_v2_thread"}
        tweet = payload.get("tweet") or payload.get("status")
        if isinstance(tweet, dict):
            return [_fx_tweet_to_item(tweet, fallback_url=url_or_id)], payload, {"backend": "fxtwitter_v2_status"}
    # Hot fallback: VxTwitter
    vx = transport("GET", f"https://api.vxtwitter.com/i/status/{tid}", {"Accept": "application/json"}, None, 10.0, True)
    if vx.status != 200:
        raise RuntimeError(f"X post lookup failed (HTTP {resp.status})")
    vp = vx.json()
    metrics, approx, missing = extract_metrics(
        {"likes": vp.get("likes"), "comments": vp.get("replies"), "shares": vp.get("retweets")}
    )
    return (
        [
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="x",
                item_type="post",
                canonical_url=clean_text(vp.get("tweetURL")) or url_or_id,
                item_id=tid,
                text=clean_text(vp.get("text")),
                author_name=clean_text(vp.get("user_name")),
                author_handle=clean_text(vp.get("user_screen_name")),
                published_at=normalize_timestamp(vp.get("date_epoch")),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
            )
        ],
        vp,
        {"backend": "vxtwitter_fallback"},
    )


def x_comments(
    url_or_id: str,
    *,
    limit: int = 30,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    m = re.search(r"/status/(\d+)", url_or_id)
    tid = m.group(1) if m else url_or_id.strip()
    resp = transport("GET", f"https://api.fxtwitter.com/2/conversation/{tid}", {"Accept": "application/json"}, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"X replies lookup returned HTTP {resp.status}")
    payload = resp.json()
    raw_replies = payload.get("replies") or payload.get("tweets") or (payload.get("data") or {}).get("replies") or []
    items: List[NormalizedItem] = []
    for rep in raw_replies[:limit]:
        if isinstance(rep, dict):
            it = _fx_tweet_to_item(rep)
            it.item_type = "comment"
            items.append(it)
    return items, payload, {"backend": "fxtwitter_v2_conversation"}


def x_profile(
    target: str,
    *,
    include_posts: bool = True,
    limit: int = 20,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    handle = target.strip().rstrip("/")
    m = re.search(r"(?:x\.com|twitter\.com)/([^/?#]+)", handle)
    if m:
        handle = m.group(1)
    handle = handle.lstrip("@")
    resp = transport("GET", f"https://api.fxtwitter.com/2/profile/{urllib.parse.quote(handle)}", {"Accept": "application/json"}, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"X profile lookup returned HTTP {resp.status}")
    payload = resp.json()
    user = payload.get("user") or payload
    metrics, approx, missing = extract_metrics(
        {
            "followers": user.get("followers"),
            "following": user.get("following"),
            "posts": user.get("tweets"),
            "likes": user.get("likes"),
        }
    )
    items: List[NormalizedItem] = [
        NormalizedItem(
            source_domain="social",
            provider_id="social_free",
            platform="x",
            item_type="profile",
            canonical_url=f"https://x.com/{handle}",
            item_id=str(user.get("id") or ""),
            title=clean_text(user.get("name")),
            text=clean_text(user.get("description")),
            author_name=clean_text(user.get("name")),
            author_handle=clean_text(user.get("screen_name") or handle),
            author_id=str(user.get("id")) if user.get("id") else None,
            published_at=_parse_rfc2822_iso(user.get("joined")),
            metrics=metrics,
            approx_metrics=approx,
            missing_fields=missing,
            extra={"location": user.get("location"), "verified": user.get("verification")},
        )
    ]
    if include_posts:
        with suppress(*OPTIONAL_ERRORS):
            st_resp = transport(
                "GET",
                f"https://api.fxtwitter.com/2/profile/{urllib.parse.quote(handle)}/statuses?count={min(limit, 40)}",
                {"Accept": "application/json"},
                None,
                15.0,
                True,
            )
            if st_resp.status == 200:
                try:
                    sp = st_resp.json()
                    statuses = sp.get("tweets") or sp.get("statuses") or []
                    for tw in statuses[:limit]:
                        if isinstance(tw, dict):
                            items.append(_fx_tweet_to_item(tw))
                except ValueError:
                    pass
    return items, payload, {"backend": "fxtwitter_v2_profile_and_statuses"}


def x_list_collection(
    list_id_or_url: str,
    *,
    limit: int = 50,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    """Fetch up to 90 live tweets from a public X List via Syndication __NEXT_DATA__."""
    m = re.search(r"(\d{6,})", list_id_or_url)
    if not m:
        raise ValueError(f"Could not extract numeric X list ID from {list_id_or_url!r}")
    list_id = m.group(1)
    url = f"https://syndication.twitter.com/srv/timeline-list/list-id/{list_id}"
    resp = transport("GET", url, {"User-Agent": DEFAULT_UA}, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"X Syndication timeline-list returned HTTP {resp.status}")
    next_data = extract_script_by_id(resp.text(), "__NEXT_DATA__") or {}
    entries = ((((next_data.get("props") or {}).get("pageProps") or {}).get("timeline") or {}).get("entries")) or []
    items: List[NormalizedItem] = []
    for entry in entries[:limit]:
        tw = ((entry.get("content") or {}).get("tweet")) if isinstance(entry, dict) else None
        if not isinstance(tw, dict):
            continue
        user = tw.get("user") or {}
        handle = clean_text(user.get("screen_name"))
        tid = str(tw.get("id_str") or tw.get("id") or "")
        metrics, approx, missing = extract_metrics(
            {
                "likes": tw.get("favorite_count"),
                "comments": tw.get("reply_count"),
                "shares": tw.get("retweet_count"),
            }
        )
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="x",
                item_type="post",
                canonical_url=f"https://x.com/{handle or 'i'}/status/{tid}" if tid else None,
                item_id=tid or None,
                text=clean_text(tw.get("full_text") or tw.get("text")),
                author_name=clean_text(user.get("name")),
                author_handle=handle,
                published_at=_parse_rfc2822_iso(tw.get("created_at")),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
            )
        )
    return items, {"list_id": list_id, "count": len(items)}, {"backend": "x_syndication_timeline_list"}


def x_search_nitter_rss(
    query: str,
    *,
    limit: int = 20,
    transport: HttpTransport = default_http_transport,
    mirror_pool: MirrorHealthPool = GLOBAL_MIRROR_POOL,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    last_err = "no nitter instance responded"
    for base in mirror_pool.ordered(_NITTER_SEARCH_INSTANCES):
        url = f"{base}/search/rss?f=tweets&q={urllib.parse.quote(query)}"
        try:
            resp = transport("GET", url, {"Accept": "application/rss+xml, application/xml"}, None, 15.0, True)
            if resp.status != 200 or "<rss" not in resp.text()[:500].lower():
                mirror_pool.mark_failed(base)
                last_err = f"{base} HTTP {resp.status}"
                continue
            root = ET.fromstring(resp.text())
            mirror_pool.mark_ok(base)
            items: List[NormalizedItem] = []
            for node in root.findall("./channel/item")[:limit]:
                link = (node.findtext("link") or "").strip()
                # Canonicalize nitter host back to x.com
                canonical = re.sub(r"^https?://[^/]+", "https://x.com", link).split("#")[0] if link else None
                m_id = re.search(r"/status/(\d+)", canonical or "")
                creator = clean_text(node.findtext("{http://purl.org/dc/elements/1.1/}creator") or "")
                handle = creator.lstrip("@") if creator else None
                desc = clean_text(strip_html(node.findtext("description") or node.findtext("title")))
                metrics, approx, missing = extract_metrics({})
                items.append(
                    NormalizedItem(
                        source_domain="social",
                        provider_id="social_free",
                        platform="x",
                        item_type="search_hit",
                        canonical_url=canonical,
                        item_id=m_id.group(1) if m_id else None,
                        text=desc,
                        author_handle=handle,
                        published_at=_parse_rfc2822_iso(node.findtext("pubDate")),
                        metrics=metrics,
                        approx_metrics=approx,
                        missing_fields=missing,
                    )
                )
            return items, {"instance": base, "count": len(items)}, {"backend": "x_nitter_search_rss", "instance": base}
        except Exception as exc:
            mirror_pool.mark_failed(base)
            last_err = f"{base}: {exc}"
            continue
    raise RuntimeError("X public search temporarily unavailable in free tier.")


# =====================================================================
# 4. TIKTOK — Unsigned Official Comments + SSR WebVTT/ImagePost + TikWM
# =====================================================================


def tiktok_post(
    url: str,
    *,
    include_transcript: bool = False,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    # Primary: web SSR itemStruct (works for both videos + imagePost + native WebVTT subtitles)
    resp = transport("GET", url, {"User-Agent": DEFAULT_UA, "Accept-Language": "en-US,en;q=0.9"}, None, 15.0, True)
    if resp.status == 200 and "__UNIVERSAL_DATA_FOR_REHYDRATION__" in resp.text():
        data = extract_script_by_id(resp.text(), "__UNIVERSAL_DATA_FOR_REHYDRATION__") or {}
        item_struct = ((((data.get("__DEFAULT_SCOPE__") or {}).get("webapp.video-detail") or {}).get("itemInfo")) or {}).get("itemStruct")
        if isinstance(item_struct, dict) and item_struct.get("id"):
            author = item_struct.get("author") or {}
            stats = item_struct.get("statsV2") or item_struct.get("stats") or {}
            video = item_struct.get("video") or {}
            transcript: Optional[str] = None
            if include_transcript:
                for sub in (video.get("subtitleInfos") or [])[:2]:
                    with suppress(*OPTIONAL_ERRORS):
                        sub_url = sub.get("Url") or sub.get("url")
                        if sub_url:
                            sr = transport("GET", str(sub_url), {}, None, 10.0, True)
                            if sr.status == 200 and sr.body:
                                transcript = _caption_text(sr.text(), "vtt")
                                if transcript:
                                    break
            metrics, approx, missing = extract_metrics(
                {
                    "views": stats.get("playCount"),
                    "likes": stats.get("diggCount"),
                    "comments": stats.get("commentCount"),
                    "shares": stats.get("shareCount"),
                    "bookmarks": stats.get("collectCount"),
                }
            )
            images = [
                (im.get("imageURL") or {}).get("urlList", [None])[0]
                for im in ((item_struct.get("imagePost") or {}).get("images") or [])
                if isinstance(im, dict)
            ]
            handle = clean_text(author.get("uniqueId"))
            vid = str(item_struct["id"])
            tk_extra: Dict[str, Any] = {
                "duration": video.get("duration"),
                "is_aigc": item_struct.get("isAigc"),
                "image_urls": [u for u in images if u],
            }
            play_addr = video.get("playAddr") or video.get("downloadAddr")
            if isinstance(play_addr, str) and play_addr:
                tk_extra["video_url"] = play_addr
            return (
                [
                    NormalizedItem(
                        source_domain="social",
                        provider_id="social_free",
                        platform="tiktok",
                        item_type="post",
                        canonical_url=f"https://www.tiktok.com/@{handle}/video/{vid}" if handle else url,
                        item_id=vid,
                        text=clean_text(item_struct.get("desc")),
                        transcript=transcript,
                        author_name=clean_text(author.get("nickname")),
                        author_handle=handle,
                        author_id=str(author.get("id")) if author.get("id") else None,
                        published_at=normalize_timestamp(item_struct.get("createTime")),
                        metrics=metrics,
                        approx_metrics=approx,
                        missing_fields=missing,
                        extra=tk_extra,
                    )
                ],
                item_struct,
                {"backend": "tiktok_web_ssr_itemStruct"},
            )

    # Fallback: TikWM free open endpoint
    tw = transport("GET", f"https://www.tikwm.com/api/?url={urllib.parse.quote(url, safe='')}&hd=1", {"Accept": "application/json"}, None, 15.0, True)
    if tw.status != 200:
        raise RuntimeError(f"TikTok post lookup failed (HTTP {tw.status})")
    payload = tw.json()
    d = payload.get("data") or {}
    if not isinstance(d, dict) or not d.get("id"):
        raise RuntimeError("TikTok post unavailable in free tier.")
    author = d.get("author") or {}
    metrics, approx, missing = extract_metrics(
        {
            "views": d.get("play_count"),
            "likes": d.get("digg_count"),
            "comments": d.get("comment_count"),
            "shares": d.get("share_count"),
            "bookmarks": d.get("collect_count"),
        }
    )
    return (
        [
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="tiktok",
                item_type="post",
                canonical_url=url,
                item_id=str(d.get("id")),
                text=clean_text(d.get("title")),
                author_name=clean_text(author.get("nickname")),
                author_handle=clean_text(author.get("unique_id")),
                published_at=normalize_timestamp(d.get("create_time")),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
                extra={"hdplay": d.get("hdplay"), "images": d.get("images")},
            )
        ],
        payload,
        {"backend": "tikwm_single_post"},
    )


def tiktok_comments(
    url_or_id: str, *, limit: int = 20, include_replies: bool = False,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    """Read a bounded thread, with a single shared limit for roots and replies."""
    match = re.search(r"/video/(\d+)", url_or_id)
    vid = match.group(1) if match else url_or_id.strip()
    headers = {"Referer": "https://www.tiktok.com/", "Accept": "application/json"}
    items: List[NormalizedItem] = []
    seen = set()
    warnings: List[str] = []
    source = "public"
    calls = 0
    # Bound sparse pagination and reply lookups even on inconsistent upstream cursors.
    call_limit = min(60, max(4, (limit + 9) // 10 + (min(limit, 12) if include_replies else 2)))

    def add(row: Dict[str, Any], parent: str = "") -> bool:
        cid = str(row.get("cid") or row.get("id") or "")
        if not cid or cid in seen or len(items) >= limit:
            return False
        seen.add(cid)
        user = row.get("user") or {}
        metrics, approx, missing = extract_metrics({
            "likes": row.get("digg_count"), "comments": row.get("reply_comment_total", row.get("reply_total")),
        })
        items.append(NormalizedItem(
            "social", "social_free", "tiktok", "comment", url_or_id, item_id=cid,
            text=clean_text(row.get("text")), author_name=clean_text(user.get("nickname")),
            author_handle=clean_text(user.get("unique_id")), published_at=normalize_timestamp(row.get("create_time")),
            metrics=metrics, approx_metrics=approx, missing_fields=missing,
            extra={"parent_id": parent} if parent else {},
        ))
        return True

    def page(cursor: int, parent: str = "") -> Dict[str, Any]:
        nonlocal calls
        count = min(max(10, limit), 50)
        if source == "alternate" and not parent:
            params = {"url": url_or_id, "count": count, "cursor": cursor}
            base = "https://www.tikwm.com/api/comment/list?"
        elif parent:
            params = {"aid": 1988, "item_id": vid, "comment_id": parent, "count": min(count, 20), "cursor": cursor}
            base = "https://www.tiktok.com/api/comment/list/reply/?"
        else:
            params = {"aid": 1988, "aweme_id": vid, "count": count, "cursor": cursor}
            base = "https://www.tiktok.com/api/comment/list/?"
        calls += 1
        response = transport("GET", base + urllib.parse.urlencode(params), headers, None, 12.0, True)
        if response.status != 200 or not response.body:
            raise RuntimeError(f"TikTok comment page returned HTTP {response.status}")
        payload = response.json()
        data = payload.get("data", payload) or {}
        if data.get("status_code") not in (0, "0", None) or "comments" not in data:
            raise RuntimeError("TikTok public comment data missing.")
        return data

    def read(parent: str = "") -> None:
        nonlocal source
        cursor = 0
        stale = 0
        while len(items) < limit and calls < call_limit:
            try:
                data = page(cursor, parent)
            except OPTIONAL_ERRORS:
                if not items and not parent and source == "public":
                    source = "alternate"
                    continue
                if not items:
                    raise
                warnings.append("replies_unavailable" if parent else "incomplete_comments")
                return
            previous = len(items)
            for row in data.get("comments") or []:
                if len(items) >= limit:
                    return
                if not add(row, parent) or parent or not include_replies:
                    continue
                cid = items[-1].item_id
                if not cid:
                    continue
                for child in row.get("reply_comment") or []:
                    if isinstance(child, dict):
                        add(child, cid)
                if len(items) < limit and row.get("reply_comment_total", row.get("reply_total")) not in (None, 0, "0"):
                    read(cid)
            if not data.get("has_more", data.get("hasMore")) or len(items) >= limit:
                return
            try:
                following = int(data.get("cursor"))
            except (ValueError, TypeError):
                following = cursor
            stale = stale + 1 if len(items) == previous else 0
            if following <= cursor or stale > 1:
                warnings.append("incomplete_comments")
                return
            cursor = following
        if len(items) < limit:
            warnings.append("incomplete_comments")

    read()
    return items, {"page_requests": calls}, {"backend": "tiktok_" + source, "warnings": warnings}


def tiktok_profile(
    target: str,
    *,
    include_posts: bool = True,
    limit: int = 20,
    transport: HttpTransport = default_http_transport,
    cmd_runner: CmdRunner = default_cmd_runner,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    handle = target.strip().rstrip("/")
    m = re.search(r"tiktok\.com/@([^/?#]+)", handle)
    if m:
        handle = m.group(1)
    handle = handle.lstrip("@")
    url = f"https://www.tiktok.com/api-live/user/room/?aid=1988&sourceType=54&uniqueId={urllib.parse.quote(handle)}"
    resp = transport("GET", url, {"Referer": f"https://www.tiktok.com/@{handle}", "Accept": "application/json"}, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"TikTok api-live/user/room returned HTTP {resp.status}")
    payload = resp.json()
    data = payload.get("data") or {}
    user = data.get("user") or {}
    stats = data.get("stats") or {}
    if not (user.get("id") or user.get("nickname") or user.get("uniqueId")):
        raise RuntimeError("TikTok did not return creator metadata.")
    metrics, approx, missing = extract_metrics(
        {
            "followers": stats.get("followerCount"),
            "following": stats.get("followingCount"),
            "likes": stats.get("heartCount") or stats.get("heart"),
            "posts": stats.get("videoCount"),
        }
    )
    items: List[NormalizedItem] = [
        NormalizedItem(
            source_domain="social",
            provider_id="social_free",
            platform="tiktok",
            item_type="profile",
            canonical_url=f"https://www.tiktok.com/@{handle}",
            item_id=str(user.get("id") or ""),
            title=clean_text(user.get("nickname")),
            text=clean_text(user.get("signature")),
            author_name=clean_text(user.get("nickname")),
            author_handle=clean_text(user.get("uniqueId") or handle),
            author_id=str(user.get("id")) if user.get("id") else None,
            metrics=metrics,
            approx_metrics=approx,
            missing_fields=missing,
            extra={"is_live": bool((data.get("liveRoom") or {}).get("status") == 2)},
        )
    ]
    if include_posts:
        with suppress(*OPTIONAL_ERRORS):
            posts, _, _ = tiktok_collection(handle, limit=limit, cmd_runner=cmd_runner)
            items.extend(posts)
    return items, payload, {"backend": "tiktok_creator_profile"}


def tiktok_collection(
    target: str, *, limit: int = 20, cmd_runner: CmdRunner = default_cmd_runner,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    handle = target.strip().rstrip("/").lstrip("@")
    if handle.startswith(("https://", "http://")):
        handle = urllib.parse.urlparse(handle).path.strip("/").lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_.]+", handle):
        raise ValueError("TikTok public collection requires a creator handle or profile URL.")
    ytd = run_ytdlp_json(
        f"https://www.tiktok.com/@{handle}", cmd_runner=cmd_runner,
        extra_args=["--flat-playlist", "--playlist-end", str(limit)], timeout=min(180.0, 45.0 + limit),
    )
    if not ytd or not isinstance(ytd.get("entries"), list):
        raise RuntimeError("A public TikTok creator page and yt-dlp are required for this collection.")
    items: List[NormalizedItem] = []
    seen = set()
    for entry in ytd["entries"]:
        if len(items) >= limit:
            break
        if not isinstance(entry, dict):
            continue
        vid = str(entry.get("id") or "")
        if not vid or vid in seen:
            continue
        seen.add(vid)
        metrics, approx, missing = extract_metrics({
            "views": entry.get("view_count"), "likes": entry.get("like_count"),
            "comments": entry.get("comment_count"), "shares": entry.get("repost_count"),
        })
        items.append(NormalizedItem(
            "social", "social_free", "tiktok", "post", f"https://www.tiktok.com/@{handle}/video/{vid}",
            item_id=vid, title=clean_text(entry.get("title"), max_chars=140),
            text=clean_text(entry.get("description") or entry.get("title")), author_handle=handle,
            published_at=normalize_timestamp(entry.get("timestamp")), metrics=metrics, approx_metrics=approx,
            missing_fields=missing, extra={"duration": entry.get("duration")},
        ))
    return items, {"count": len(items)}, {"backend": "tiktok_public_uploads"}


def tiktok_search_user_or_topic(
    query: str,
    *,
    mode: str = "user",
    limit: int = 20,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    if mode == "topic":
        url = f"https://www.tikwm.com/api/challenge/search?keywords={urllib.parse.quote(query)}&count={min(limit, 30)}"
        resp = transport("GET", url, {"Accept": "application/json"}, None, 15.0, True)
        payload = resp.json()
        rows = ((payload.get("data") or {}).get("challenge_list")) or []
        items: List[NormalizedItem] = []
        for row in rows[:limit]:
            ch = row.get("challenge_info") if isinstance(row.get("challenge_info"), dict) else row
            name = clean_text(ch.get("cha_name"))
            metrics, approx, missing = extract_metrics({"views": ch.get("view_count"), "posts": ch.get("user_count")})
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="tiktok",
                    item_type="topic",
                    canonical_url=f"https://www.tiktok.com/tag/{urllib.parse.quote(name or '')}",
                    item_id=str(ch.get("cid") or ""),
                    title=name,
                    text=clean_text(ch.get("desc")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            )
        return items, payload, {"backend": "tikwm_challenge_search"}

    url = f"https://www.tikwm.com/api/user/search?keywords={urllib.parse.quote(query)}&count={min(limit, 30)}"
    resp = transport("GET", url, {"Accept": "application/json"}, None, 15.0, True)
    payload = resp.json()
    rows = ((payload.get("data") or {}).get("user_list")) or []
    items = []
    for row in rows[:limit]:
        u = row.get("user_info") if isinstance(row.get("user_info"), dict) else row
        handle = clean_text(u.get("unique_id"))
        metrics, approx, missing = extract_metrics({"followers": u.get("follower_count")})
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="tiktok",
                item_type="profile",
                canonical_url=f"https://www.tiktok.com/@{handle}" if handle else None,
                item_id=str(u.get("uid") or ""),
                title=clean_text(u.get("nickname")),
                text=clean_text(u.get("signature")),
                author_name=clean_text(u.get("nickname")),
                author_handle=handle,
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
            )
        )
    return items, payload, {"backend": "tikwm_user_search"}


# =====================================================================
# 5. LINKEDIN — jobs-guest + JSON-LD (/company, /posts, /embed, /pulse)
# =====================================================================


def linkedin_typeahead_companies(
    query: str,
    *,
    limit: int = 10,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    """Zero-login LinkedIn official company name -> standard numeric ID lookup via jobs-guest typeaheadHits."""
    GLOBAL_PACER.wait("linkedin", enabled=(transport is default_http_transport))
    url = (
        "https://www.linkedin.com/jobs-guest/api/typeaheadHits?"
        + urllib.parse.urlencode({"typeaheadType": "COMPANY", "query": query})
    )
    resp = transport("GET", url, {"User-Agent": DEFAULT_UA, "Accept": "application/json"}, None, 12.0, True)
    if resp.status != 200:
        raise RuntimeError(f"LinkedIn typeaheadHits returned HTTP {resp.status}")
    rows = resp.json()
    items: List[NormalizedItem] = []
    for row in (rows if isinstance(rows, list) else [])[:limit]:
        if not isinstance(row, dict):
            continue
        cid = str(row.get("id") or "")
        name = clean_text(row.get("displayName"))
        metrics, approx, missing = extract_metrics({})
        canonical = clean_text(row.get("url")) or (f"https://www.linkedin.com/company/{cid}/" if cid else None)
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="linkedin",
                item_type="profile",
                canonical_url=canonical,
                item_id=cid or None,
                title=name,
                author_name=name,
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
                extra={"company_numeric_id": cid, "subtext": clean_text(row.get("subtext") or row.get("subline"))},
            )
        )
    return items, rows, {"backend": "linkedin_jobs_guest_typeahead"}


def linkedin_search_jobs(
    query: str,
    *,
    location: str = "",
    limit: int = 10,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    GLOBAL_PACER.wait("linkedin", enabled=(transport is default_http_transport))
    params = {"keywords": query, "start": "0"}
    if location:
        params["location"] = location
    url = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?" + urllib.parse.urlencode(params)
    resp = transport("GET", url, {"User-Agent": DEFAULT_UA, "Accept-Language": "en-US,en;q=0.9"}, None, 15.0, True)
    if resp.status == 429:
        raise RuntimeError("LinkedIn jobs-guest rate limited (HTTP 429); space requests >=5s apart.")
    if resp.status != 200:
        raise RuntimeError(f"LinkedIn jobs-guest returned HTTP {resp.status}")
    html_text = resp.text()
    cards = re.findall(r"<li[^>]*>(.*?)</li>", html_text, re.DOTALL | re.IGNORECASE)
    items: List[NormalizedItem] = []
    for card in cards[:limit]:
        m_link = re.search(r'href=["\'](https?://[^"\']*linkedin\.com/jobs/view/[^"\']+)["\']', card)
        m_title = re.search(r'class="[^"]*base-search-card__title[^"]*"[^>]*>(.*?)</h', card, re.DOTALL | re.IGNORECASE)
        m_comp = re.search(r'class="[^"]*base-search-card__subtitle[^"]*"[^>]*>(.*?)</h', card, re.DOTALL | re.IGNORECASE)
        m_loc = re.search(r'class="[^"]*job-search-card__location[^"]*"[^>]*>(.*?)</span', card, re.DOTALL | re.IGNORECASE)
        m_time = re.search(r'datetime=["\']([^"\']+)["\']', card)
        job_url = m_link.group(1).split("?")[0] if m_link else None
        m_id = re.search(r"(\d{7,})", job_url or "")
        title = clean_text(strip_html(m_title.group(1))) if m_title else None
        if not title and not job_url:
            continue
        metrics, approx, missing = extract_metrics({})
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="linkedin",
                item_type="search_hit",
                canonical_url=job_url,
                item_id=m_id.group(1) if m_id else None,
                title=title,
                text=clean_text(strip_html(m_loc.group(1))) if m_loc else None,
                author_name=clean_text(strip_html(m_comp.group(1))) if m_comp else None,
                published_at=normalize_timestamp(m_time.group(1)) if m_time else None,
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
            )
        )
    return items, {"count": len(items)}, {"backend": "linkedin_jobs_guest_search"}


def linkedin_post_or_profile(
    url: str,
    *,
    action: str = "post",
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    GLOBAL_PACER.wait("linkedin", enabled=(transport is default_http_transport))
    raw = url.strip()
    # Job posting detail via jobs-guest
    m_job = re.search(r"linkedin\.com/jobs/view/[^/?#]*?(\d{7,})", raw)
    if m_job:
        jid = m_job.group(1)
        resp = transport("GET", f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{jid}", {"User-Agent": DEFAULT_UA}, None, 15.0, True)
        if resp.status != 200:
            raise RuntimeError(f"LinkedIn jobPosting/{jid} returned HTTP {resp.status}")
        h = resp.text()
        m_t = re.search(r'top-card-layout__title[^>]*>(.*?)</h', h, re.DOTALL | re.IGNORECASE)
        m_c = re.search(r'topcard__org-name-link[^>]*>(.*?)</a', h, re.DOTALL | re.IGNORECASE)
        m_d = re.search(r'show-more-less-html__markup[^>]*>(.*?)</div>', h, re.DOTALL | re.IGNORECASE)
        job_title = clean_text(strip_html(m_t.group(1))) if m_t else None
        job_desc = clean_text(strip_html(m_d.group(1))) if m_d else None
        if _is_generic_login_or_empty("linkedin", job_title, job_desc):
            raise RuntimeError("LinkedIn job posting unavailable without authentication.")
        metrics, approx, missing = extract_metrics({})
        return (
            [
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="linkedin",
                    item_type="post",
                    canonical_url=f"https://www.linkedin.com/jobs/view/{jid}/",
                    item_id=jid,
                    title=job_title,
                    text=job_desc,
                    author_name=clean_text(strip_html(m_c.group(1))) if m_c else None,
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            ],
            {"job_id": jid, "html_bytes": len(resp.body)},
            {"backend": "linkedin_jobs_guest_detail"},
        )

    # Company page, /posts/, /pulse/, or /in/ via JSON-LD
    resp = transport("GET", raw, {"User-Agent": DEFAULT_UA, "Accept-Language": "en-US,en;q=0.9"}, None, 15.0, True)
    if resp.status == 999:
        raise RuntimeError("LinkedIn returned HTTP 999 (IP/frequency block on public profile page)")
    if resp.status != 200:
        raise RuntimeError(f"LinkedIn page returned HTTP {resp.status}")
    html_text = resp.text()
    ld_blocks = extract_json_ld(html_text)
    metas = extract_meta_tags(html_text)
    nodes: List[Dict[str, Any]] = []
    for blk in ld_blocks:
        if isinstance(blk, dict):
            if isinstance(blk.get("@graph"), list):
                nodes.extend([n for n in blk["@graph"] if isinstance(n, dict)])
            else:
                nodes.append(blk)

    items: List[NormalizedItem] = []
    if action == "comments":
        for node in nodes:
            for cm in node.get("comment") or []:
                if not isinstance(cm, dict):
                    continue
                author = cm.get("author") if isinstance(cm.get("author"), dict) else {}
                cm_m, cm_a, cm_miss = extract_metrics({"likes": ((cm.get("interactionStatistic") or {}).get("userInteractionCount"))})
                items.append(
                    NormalizedItem(
                        source_domain="social",
                        provider_id="social_free",
                        platform="linkedin",
                        item_type="comment",
                        canonical_url=raw,
                        text=clean_text(cm.get("text")),
                        author_name=clean_text(author.get("name")),
                        published_at=normalize_timestamp(cm.get("datePublished")),
                        metrics=cm_m,
                        approx_metrics=cm_a,
                        missing_fields=cm_miss,
                    )
                )
        return items, ld_blocks, {"backend": "linkedin_jsonld_featured_comments"}

    for node in nodes:
        ntype = str(node.get("@type") or "")
        if ntype in {"Organization", "Person"}:
            emp = (node.get("numberOfEmployees") or {}).get("value") if isinstance(node.get("numberOfEmployees"), dict) else None
            m_f = re.search(r"([\d,]+)\s+followers", metas.get("description", ""), re.IGNORECASE)
            metrics, approx, missing = extract_metrics({"followers": m_f.group(1) if m_f else None})
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="linkedin",
                    item_type="profile",
                    canonical_url=clean_text(node.get("url") or raw),
                    title=clean_text(node.get("name")),
                    text=clean_text(node.get("description") or metas.get("description")),
                    author_name=clean_text(node.get("name")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                    extra={"employees": emp, "type": ntype},
                )
            )
        elif ntype in {"SocialMediaPosting", "Article", "DiscussionForumPosting"}:
            author = node.get("author") if isinstance(node.get("author"), dict) else {}
            likes = None
            stats = node.get("interactionStatistic")
            if isinstance(stats, dict):
                stats = [stats]
            if isinstance(stats, list):
                for st in stats:
                    if isinstance(st, dict) and "Like" in str(st.get("interactionType") or ""):
                        likes = st.get("userInteractionCount")
            metrics, approx, missing = extract_metrics({"likes": likes})
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="linkedin",
                    item_type="post",
                    canonical_url=clean_text(node.get("url") or raw),
                    title=clean_text(node.get("headline")),
                    text=clean_text(node.get("articleBody") or node.get("text") or metas.get("og:description")),
                    extra={"content_scope": "body" if node.get("articleBody") or node.get("text") else "snippet"},
                    author_name=clean_text(author.get("name")),
                    published_at=normalize_timestamp(node.get("datePublished")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            )

    if not items:
        li_title = clean_text(metas.get("og:title"))
        li_text = clean_text(metas.get("og:description") or metas.get("description"))
        if _is_generic_login_or_empty("linkedin", li_title, li_text):
            raise RuntimeError("LinkedIn page unavailable without authentication.")
        metrics, approx, missing = extract_metrics({})
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="linkedin",
                item_type="profile" if action == "profile" else "post",
                canonical_url=raw,
                title=li_title,
                text=li_text,
                extra={"content_scope": "snippet"},
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
            )
        )
    return items, ld_blocks or metas, {"backend": "linkedin_public_jsonld_ssr"}


# =====================================================================
# 6, 7, 8. META FAMILY — Instagram, Facebook, Threads (SSR + Fediverse)
# =====================================================================

_META_NAV_HEADERS = {
    "User-Agent": DEFAULT_UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
}

_GENERIC_SHELL_TITLES = {
    "instagram",
    "facebook",
    "facebook - log in or sign up",
    "log into facebook",
    "log in or sign up to view",
    "threads",
    "threads • log in",
    "linkedin",
    "linkedin: log in or sign up",
    "linkedin login, sign in | linkedin",
    "sign in | linkedin",
    "sign up | linkedin",
    "security verification | linkedin",
}
_GENERIC_LOGIN_TITLE_RE = re.compile(
    r"(?:^(?:log\s*in|sign\s*(?:in|up)|security\s+verification|authwall)\b|\b(?:log\s*in|sign\s*(?:in|up))\s*(?:to|\||•|-)\s*(?:instagram|facebook|threads|linkedin)\b|\b(?:instagram|facebook|threads|linkedin)\s*(?:\||•|-)\s*(?:log\s*in|sign\s*(?:in|up))\b)",
    re.IGNORECASE,
)
_GENERIC_LOGIN_DESC_SNIPPETS = (
    "create an account or log in",
    "log in to see photos and videos",
    "log into facebook to start sharing",
    "join threads to share ideas",
    "manage your professional identity",
    "sign in to linkedin",
    "500 million+ members",
)


def _first_not_none(*vals: Any) -> Any:
    for v in vals:
        if v is not None:
            return v
    return None


def _is_generic_login_or_empty(platform: str, title: Optional[str], desc: Optional[str]) -> bool:
    t = (title or "").strip()
    d = (desc or "").strip()
    if not t and not d:
        return True
    tl = t.lower()
    dl = d.lower()
    desc_is_login = (not dl) or any(sn in dl for sn in _GENERIC_LOGIN_DESC_SNIPPETS)
    if (tl in _GENERIC_SHELL_TITLES or tl == platform.lower() or _GENERIC_LOGIN_TITLE_RE.search(tl)) and desc_is_login:
        return True
    if not tl and desc_is_login:
        return True
    return False


def instagram_ssr(
    url_or_handle: str,
    *,
    action: str = "post",
    limit: int = 12,
    include_media: bool = False,
    transport: HttpTransport = default_http_transport,
    cmd_runner: CmdRunner = default_cmd_runner,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    raw = url_or_handle.strip()
    if action == "profile" and not raw.startswith("http"):
        raw = f"https://www.instagram.com/{raw.lstrip('@')}/"
    resp = transport("GET", raw, _META_NAV_HEADERS, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"Instagram SSR returned HTTP {resp.status}")
    html_text = resp.text()
    blocks = extract_data_sjs_blocks(html_text)
    metas = extract_meta_tags(html_text)

    if action == "profile":
        users = deep_find_dicts(blocks, lambda d: "follower_count" in d and "username" in d, max_hits=3)
        if users:
            u = users[0]
            metrics, approx, missing = extract_metrics(
                {
                    "followers": u.get("follower_count"),
                    "following": u.get("following_count"),
                    "posts": u.get("media_count"),
                }
            )
            return (
                [
                    NormalizedItem(
                        source_domain="social",
                        provider_id="social_free",
                        platform="instagram",
                        item_type="profile",
                        canonical_url=f"https://www.instagram.com/{u.get('username')}/",
                        item_id=str(u.get("pk") or u.get("id") or ""),
                        title=clean_text(u.get("full_name") or u.get("username")),
                        text=clean_text(u.get("biography")),
                        author_name=clean_text(u.get("full_name")),
                        author_handle=clean_text(u.get("username")),
                        metrics=metrics,
                        approx_metrics=approx,
                        missing_fields=missing,
                    )
                ],
                u,
                {"backend": "instagram_profile_ssr_data_sjs"},
            )
        og_title = clean_text(metas.get("og:title"))
        og_desc = clean_text(metas.get("og:description"))
        if _is_generic_login_or_empty("instagram", og_title, og_desc):
            raise RuntimeError("Instagram profile unavailable without authentication.")
        metrics, approx, missing = extract_metrics({})
        return (
            [
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="instagram",
                    item_type="profile",
                    canonical_url=raw,
                    title=og_title,
                    text=og_desc,
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            ],
            metas,
            {"backend": "instagram_profile_og_meta"},
        )

    # Post or top comments from SSR data-sjs
    media_hits = deep_find_dicts(
        blocks,
        lambda d: ("shortcode" in d or "code" in d) and ("like_count" in d or "caption" in d),
        max_hits=3,
    )
    if action == "comments":
        comment_hits = deep_find_dicts(
            blocks,
            lambda d: isinstance(d.get("text"), str) and ("user" in d or "owner" in d) and ("created_at" in d or "comment_like_count" in d),
            max_hits=limit,
        )
        items: List[NormalizedItem] = []
        for cm in comment_hits[:limit]:
            user = cm.get("user") or cm.get("owner") or {}
            cm_m, cm_a, cm_miss = extract_metrics({"likes": _first_not_none(cm.get("comment_like_count"), cm.get("like_count"))})
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="instagram",
                    item_type="comment",
                    canonical_url=raw,
                    item_id=str(cm.get("pk") or cm.get("id") or ""),
                    text=clean_text(cm.get("text")),
                    author_handle=clean_text(user.get("username")),
                    published_at=normalize_timestamp(cm.get("created_at")),
                    metrics=cm_m,
                    approx_metrics=cm_a,
                    missing_fields=cm_miss,
                )
            )
        return items, {"count": len(items)}, {"backend": "instagram_post_ssr_top_comments"}

    if media_hits:
        m = media_hits[0]
        cap = m.get("caption")
        caption_text = cap.get("text") if isinstance(cap, dict) else (cap if isinstance(cap, str) else metas.get("og:description"))
        user = m.get("user") or m.get("owner") or {}
        metrics, approx, missing = extract_metrics(
            {
                "likes": m.get("like_count"),
                "comments": m.get("comment_count"),
                "views": _first_not_none(m.get("play_count"), m.get("view_count")),
            }
        )
        ig_extra: Dict[str, Any] = {}
        v_vers = m.get("video_versions") or []
        if isinstance(v_vers, list) and v_vers and isinstance(v_vers[0], dict) and v_vers[0].get("url"):
            ig_extra["video_url"] = v_vers[0]["url"]
        elif m.get("video_url"):
            ig_extra["video_url"] = m["video_url"]
        elif include_media and ("/reel/" in raw or "/p/" in raw):
            ytd = run_ytdlp_json(raw, cmd_runner=cmd_runner)
            if ytd and ytd.get("url"):
                ig_extra["video_url"] = ytd["url"]
        disp = m.get("display_url") or (((m.get("image_versions2") or {}).get("candidates") or [{}])[0].get("url") if isinstance((m.get("image_versions2") or {}).get("candidates"), list) and (m.get("image_versions2") or {}).get("candidates") else None)
        if disp:
            ig_extra["image_urls"] = [disp]
        return (
            [
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="instagram",
                    item_type="post",
                    canonical_url=raw,
                    item_id=str(m.get("code") or m.get("shortcode") or m.get("pk") or ""),
                    text=clean_text(caption_text),
                    author_name=clean_text(user.get("full_name")),
                    author_handle=clean_text(user.get("username")),
                    published_at=normalize_timestamp(m.get("taken_at")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                    extra=ig_extra,
                )
            ],
            m,
            {"backend": "instagram_post_ssr_data_sjs"},
        )
    og_title = clean_text(metas.get("og:title"))
    og_desc = clean_text(metas.get("og:description"))
    if _is_generic_login_or_empty("instagram", og_title, og_desc):
        raise RuntimeError("Instagram post unavailable without authentication.")
    metrics, approx, missing = extract_metrics({})
    return (
        [
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="instagram",
                item_type="post",
                canonical_url=raw,
                title=og_title,
                text=og_desc,
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
            )
        ],
        metas,
        {"backend": "instagram_og_fallback"},
    )


def facebook_ssr(
    url: str,
    *,
    action: str = "post",
    limit: int = 20,
    include_media: bool = False,
    transport: HttpTransport = default_http_transport,
    cmd_runner: CmdRunner = default_cmd_runner,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    raw = url.strip()
    # Step-2 Upgrade: Cookie-free extraction of Meta Ad Library video creatives (`facebook:ads`) via yt-dlp
    if "facebook.com/ads/library" in raw.lower() and (include_media or cmd_runner is not default_cmd_runner):
        ytd = run_ytdlp_json(raw, cmd_runner=cmd_runner)
        if ytd:
            metrics, approx, missing = extract_metrics({"views": ytd.get("view_count"), "likes": ytd.get("like_count")})
            return (
                [
                    NormalizedItem(
                        source_domain="social",
                        provider_id="social_free",
                        platform="facebook",
                        item_type="ad_creative",
                        canonical_url=raw,
                        item_id=str(ytd.get("id") or ""),
                        title=clean_text(ytd.get("title")),
                        text=clean_text(ytd.get("description")),
                        author_name=clean_text(ytd.get("uploader")),
                        published_at=normalize_timestamp(ytd.get("timestamp")),
                        metrics=metrics,
                        approx_metrics=approx,
                        missing_fields=missing,
                        extra={"video_url": ytd.get("url"), "duration": ytd.get("duration")},
                    )
                ],
                ytd,
                {"backend": "facebook_ads_ytdlp"},
            )
    if action == "profile" and not raw.startswith("http"):
        raw = f"https://www.facebook.com/{raw.lstrip('@')}"
    resp = transport("GET", raw, _META_NAV_HEADERS, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"Facebook SSR returned HTTP {resp.status}")
    html_text = resp.text()
    metas = extract_meta_tags(html_text)
    blocks = extract_data_sjs_blocks(html_text)

    if action == "comments":
        cm_dicts = deep_find_dicts(
            blocks,
            lambda d: isinstance(d.get("body"), dict) and isinstance((d.get("body") or {}).get("text"), str) and "author" in d,
            max_hits=limit,
        )
        items: List[NormalizedItem] = []
        for cm in cm_dicts[:limit]:
            author = cm.get("author") if isinstance(cm.get("author"), dict) else {}
            metrics, approx, missing = extract_metrics({"likes": ((cm.get("feedback") or {}).get("reactors") or {}).get("count")})
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="facebook",
                    item_type="comment",
                    canonical_url=raw,
                    item_id=str(cm.get("id") or ""),
                    text=clean_text((cm.get("body") or {}).get("text")),
                    author_name=clean_text(author.get("name")),
                    published_at=normalize_timestamp(cm.get("created_time")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            )
        return items, {"count": len(items)}, {"backend": "facebook_ssr_top_comments"}

    if action == "profile":
        m_f = re.search(r"([\d,]+)\s+likes|([\d,]+)\s+followers", metas.get("og:description", "") + " " + metas.get("description", ""), re.IGNORECASE)
        cnt = (m_f.group(1) or m_f.group(2)) if m_f else None
        fb_prof_title = clean_text(metas.get("og:title"))
        fb_prof_desc = clean_text(metas.get("og:description") or metas.get("description"))
        if cnt is None and _is_generic_login_or_empty("facebook", fb_prof_title, fb_prof_desc):
            raise RuntimeError("Facebook profile unavailable without authentication.")
        metrics, approx, missing = extract_metrics({"followers": cnt})
        return (
            [
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="facebook",
                    item_type="profile",
                    canonical_url=clean_text(metas.get("og:url") or raw),
                    title=fb_prof_title,
                    text=fb_prof_desc,
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            ],
            metas,
            {"backend": "facebook_page_ssr"},
        )

    # Step-2 Upgrade: Public Facebook Event page SSR (`/events/<id>`)
    if "/events/" in raw.lower():
        ev_ld: Dict[str, Any] = {}
        for ld in extract_json_ld(html_text):
            if isinstance(ld, dict) and ld.get("@type") == "Event":
                ev_ld = ld
                break
        ev_hits = deep_find_dicts(
            blocks,
            lambda d: ("day_time_sentence" in d or "start_timestamp" in d) and ("name" in d or "event_place" in d),
            max_hits=2,
        )
        ev = ev_hits[0] if ev_hits else {}
        place = (
            (ev.get("event_place") or {}).get("name")
            if isinstance(ev.get("event_place"), dict)
            else ((ev_ld.get("location") or {}).get("name") if isinstance(ev_ld.get("location"), dict) else None)
        )
        organizer = (ev_ld.get("organizer") or {}).get("name") if isinstance(ev_ld.get("organizer"), dict) else None
        ev_title = clean_text(ev.get("name") or ev_ld.get("name") or metas.get("og:title"))
        ev_desc = clean_text(ev_ld.get("description") or metas.get("og:description") or metas.get("description"))
        if not ev and not ev_ld and _is_generic_login_or_empty("facebook", ev_title, ev_desc):
            raise RuntimeError("Facebook event unavailable without authentication.")
        metrics, approx, missing = extract_metrics({})
        return (
            [
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="facebook",
                    item_type="event",
                    canonical_url=clean_text(metas.get("og:url") or raw),
                    title=ev_title,
                    text=ev_desc,
                    author_name=clean_text(organizer),
                    published_at=normalize_timestamp(ev.get("start_timestamp") or ev_ld.get("startDate")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                    extra={"event_time_text": ev.get("day_time_sentence") or ev_ld.get("startDate"), "event_place": clean_text(place)},
                )
            ],
            ev or ev_ld or metas,
            {"backend": "facebook_event_ssr"},
        )

    # Single post via SSR + optional plugins/post.php clean text fallback & yt-dlp HD video
    msg_dicts = deep_find_dicts(blocks, lambda d: isinstance(d.get("message"), dict) and isinstance((d.get("message") or {}).get("text"), str), max_hits=3)
    text = clean_text((msg_dicts[0].get("message") or {}).get("text")) if msg_dicts else clean_text(metas.get("og:description"))
    react_dicts = deep_find_dicts(blocks, lambda d: "reaction_count" in d and isinstance(d["reaction_count"], dict), max_hits=1)
    likes = (react_dicts[0].get("reaction_count") or {}).get("count") if react_dicts else None
    fb_extra: Dict[str, Any] = {}
    if include_media:
        ytd = run_ytdlp_json(raw, cmd_runner=cmd_runner)
        if ytd and ytd.get("url"):
            fb_extra["video_url"] = ytd["url"]
    fb_title = clean_text(metas.get("og:title"))
    if not msg_dicts and likes is None and not fb_extra and _is_generic_login_or_empty("facebook", fb_title, text):
        raise RuntimeError("Facebook post unavailable without authentication.")
    metrics, approx, missing = extract_metrics({"likes": likes})
    return (
        [
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="facebook",
                item_type="post",
                canonical_url=clean_text(metas.get("og:url") or raw),
                title=fb_title,
                text=text,
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
                extra=fb_extra,
            )
        ],
        metas,
        {"backend": "facebook_post_ssr"},
    )


def threads_free(
    target: str,
    *,
    action: str = "post",
    include_posts: bool = True,
    limit: int = 20,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    raw = target.strip()
    if action in {"profile", "collection"}:
        handle = raw
        m = re.search(r"threads\.(?:com|net)/@([^/?#]+)", handle)
        if m:
            handle = m.group(1)
        handle = handle.lstrip("@")
        # Try Fediverse Mastodon public API first (zero anti-bot, pure REST JSON!)
        acct = f"{handle}@threads.net"
        lk = transport(
            "GET",
            f"https://mastodon.social/api/v1/accounts/lookup?acct={urllib.parse.quote(acct)}",
            {"Accept": "application/json"},
            None,
            10.0,
            True,
        )
        if lk.status == 200:
            try:
                acc = lk.json()
                aid = str(acc.get("id") or "")
                if aid:
                    metrics, approx, missing = extract_metrics(
                        {
                            "followers": acc.get("followers_count"),
                            "following": acc.get("following_count"),
                            "posts": acc.get("statuses_count"),
                        }
                    )
                    items: List[NormalizedItem] = [
                        NormalizedItem(
                            source_domain="social",
                            provider_id="social_free",
                            platform="threads",
                            item_type="profile",
                            canonical_url=f"https://www.threads.com/@{handle}",
                            item_id=aid,
                            title=clean_text(acc.get("display_name") or handle),
                            text=clean_text(strip_html(acc.get("note"))),
                            author_name=clean_text(acc.get("display_name")),
                            author_handle=handle,
                            metrics=metrics,
                            approx_metrics=approx,
                            missing_fields=missing,
                            extra={"fediverse_bridged": True},
                        )
                    ]
                    if action == "profile" and not include_posts:
                        return items, acc, {"backend": "threads_mastodon_fediverse_api"}
                    st = transport(
                        "GET",
                        f"https://mastodon.social/api/v1/accounts/{aid}/statuses?limit={min(limit, 40)}",
                        {"Accept": "application/json"},
                        None,
                        10.0,
                        True,
                    )
                    if st.status == 200:
                        for post in st.json()[:limit]:
                            pm, pa, pmiss = extract_metrics(
                                {
                                    "likes": post.get("favourites_count"),
                                    "comments": post.get("replies_count"),
                                    "shares": post.get("reblogs_count"),
                                }
                            )
                            items.append(
                                NormalizedItem(
                                    source_domain="social",
                                    provider_id="social_free",
                                    platform="threads",
                                    item_type="post",
                                    canonical_url=clean_text(post.get("url")),
                                    item_id=str(post.get("id") or ""),
                                    text=clean_text(strip_html(post.get("content"))),
                                    author_name=clean_text(acc.get("display_name")),
                                    author_handle=handle,
                                    published_at=normalize_timestamp(post.get("created_at")),
                                    metrics=pm,
                                    approx_metrics=pa,
                                    missing_fields=pmiss,
                                )
                            )
                    return items, acc, {"backend": "threads_mastodon_fediverse_api"}
            except ValueError:
                pass
        raw = f"https://www.threads.com/@{handle}"

    # Fallback / single post: threads.com HTML SSR data-sjs
    resp = transport("GET", raw, _META_NAV_HEADERS, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"Threads SSR returned HTTP {resp.status}")
    html_text = resp.text()
    blocks = extract_data_sjs_blocks(html_text)
    metas = extract_meta_tags(html_text)
    posts = deep_find_dicts(
        blocks,
        lambda d: "code" in d and isinstance(d.get("user"), dict) and ("text_post_app_info" in d or "caption" in d or "audio" in d),
        max_hits=max(limit, 10),
    )
    if action == "comments":
        # Subsequent items after root post in thread_items represent top replies
        reply_items: List[NormalizedItem] = []
        for p in posts[1 : limit + 1]:
            user = p.get("user") or {}
            cap = p.get("caption")
            tpa = p.get("text_post_app_info") or {}
            rm, ra, rmiss = extract_metrics(
                {"likes": p.get("like_count"), "comments": tpa.get("direct_reply_count"), "shares": tpa.get("repost_count")}
            )
            reply_items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="threads",
                    item_type="comment",
                    canonical_url=raw,
                    item_id=str(p.get("code") or p.get("pk") or ""),
                    text=clean_text(cap.get("text") if isinstance(cap, dict) else cap),
                    author_handle=clean_text(user.get("username")),
                    published_at=normalize_timestamp(p.get("taken_at")),
                    metrics=rm,
                    approx_metrics=ra,
                    missing_fields=rmiss,
                )
            )
        return reply_items, {"count": len(reply_items)}, {"backend": "threads_ssr_top_replies"}

    if posts:
        items = []
        for p in posts[: (1 if action == "post" else limit)]:
            user = p.get("user") or {}
            cap = p.get("caption")
            tpa = p.get("text_post_app_info") or {}
            metrics, approx, missing = extract_metrics(
                {
                    "likes": p.get("like_count"),
                    "comments": tpa.get("direct_reply_count"),
                    "shares": tpa.get("repost_count"),
                }
            )
            handle = clean_text(user.get("username"))
            code = str(p.get("code") or "")
            # Step-2 Upgrade: extract native Threads voice-post transcript & media direct URLs
            audio = p.get("audio") if isinstance(p.get("audio"), dict) else {}
            voice_tx = None
            if isinstance(audio.get("transcription"), dict):
                voice_tx = clean_text(audio["transcription"].get("text"))
            elif isinstance(audio.get("transcription_text"), str):
                voice_tx = clean_text(audio.get("transcription_text"))
            th_extra: Dict[str, Any] = {"quote_count": tpa.get("quote_count")}
            if audio.get("audio_src"):
                th_extra["audio_url"] = audio["audio_src"]
            v_vers = p.get("video_versions") or []
            if isinstance(v_vers, list) and v_vers and isinstance(v_vers[0], dict) and v_vers[0].get("url"):
                th_extra["video_url"] = v_vers[0]["url"]
            cands = ((p.get("image_versions2") or {}).get("candidates")) or []
            if isinstance(cands, list) and cands and isinstance(cands[0], dict) and cands[0].get("url"):
                th_extra["image_urls"] = [cands[0]["url"]]
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="threads",
                    item_type="post",
                    canonical_url=f"https://www.threads.com/@{handle}/post/{code}" if handle and code else raw,
                    item_id=code or str(p.get("pk") or ""),
                    text=clean_text(cap.get("text") if isinstance(cap, dict) else cap),
                    transcript=voice_tx,
                    author_handle=handle,
                    published_at=normalize_timestamp(p.get("taken_at")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                    extra=th_extra,
                )
            )
        return items, posts[0], {"backend": "threads_ssr_data_sjs"}

    th_title = clean_text(metas.get("og:title"))
    th_desc = clean_text(metas.get("og:description"))
    if _is_generic_login_or_empty("threads", th_title, th_desc):
        raise RuntimeError("Threads content unavailable without authentication.")
    metrics, approx, missing = extract_metrics({})
    return (
        [
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="threads",
                item_type="profile" if action == "profile" else "post",
                canonical_url=raw,
                title=th_title,
                text=th_desc,
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
            )
        ],
        metas,
        {"backend": "threads_og_fallback"},
    )
