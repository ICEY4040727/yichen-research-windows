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
from . import youtube_feeds
from .public_data import load as load_public, require
from .quality import (facebook_comment_total_if_empty, facebook_id, facebook_nodes, instagram_comments,
                      linkedin_people, threads_replies, visible_body)
from ...core.normalize import clean_text, extract_metrics, normalize_timestamp
from .free_state import retry_after
from .discovery import (
    GLOBAL_MIRROR_POOL, GLOBAL_PACER, MirrorHealthPool, PublicSourceError, is_deep_platform_content_url, public_transport,
)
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
    if watch_resp.status == 429:
        raise PublicSourceError("public_read_limited", "YouTube watch page rate limited.",
                                delay=retry_after(watch_resp.headers))
    if watch_resp.status == 200 and watch_resp.body:
        html_text = watch_resp.text()
        player = extract_assigned_json(html_text, "var ytInitialPlayerResponse =") or {}
        vd = player.get("videoDetails") or {}
        micro = ((player.get("microformat") or {}).get("playerMicroformatRenderer")) or {}
        if vd.get("videoId") and vd["videoId"] != vid:
            raise PublicSourceError("public_identity_mismatch", "YouTube returned a different video.")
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
        if ytd.get("id") and ytd["id"] != vid:
            raise PublicSourceError("public_identity_mismatch", "YouTube metadata belongs to a different video.")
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
    if not isinstance(od, dict) or not clean_text(od.get("title")):
        raise PublicSourceError("public_parse_failed", "No usable public preview was returned.")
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
                extra={"content_scope": "snippet"},
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
            )
        ],
        od,
        {"backend": "youtube_oembed", "warnings": ["metadata_only"]},
    )


def youtube_profile(
    target: str, *, include_posts: bool = True, limit: int = 15, feed_kind: str = "all",
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    """Read the channel itself, optionally supplement it with the requested feed."""
    url = youtube_feeds.url_for(target)
    _, meta = youtube_feeds.channel(url, transport)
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
    info = {"backend": "youtube_channel_metadata"}
    if include_posts:
        with suppress(*OPTIONAL_ERRORS):
            posts, _, result = youtube_profile_or_collection(cid, limit=limit, feed_kind=feed_kind, transport=transport)
            items.extend(posts[:limit])
            if result.get("warnings"):
                info["warnings"] = result["warnings"]
    return items, meta, info


def youtube_profile_or_collection(
    target: str,
    *,
    limit: int = 15,
    feed_kind: str = "all",
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    """Read the requested feed. Only the unfiltered channel can use a public videos-tab sample."""
    handle_url = ""
    raw = target.strip()
    channel_id = ""
    playlist_id = ""
    m_pl = re.search(r"[?&]list=([A-Za-z0-9_-]+)", raw)
    if m_pl:
        playlist_id = m_pl.group(1)
    elif raw.startswith(("PL", "UU", "OLAK")):
        playlist_id = raw
    else:
        m_uc = re.fullmatch(r"(?:https?://(?:www\.)?youtube\.com/channel/)?(UC[A-Za-z0-9_-]{22})/?", raw)
        if m_uc:
            channel_id = m_uc.group(1)
        else:
            handle_url = youtube_feeds.url_for(raw)
            _, meta = youtube_feeds.channel(handle_url, transport)
            channel_id = meta["externalId"]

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

    unfiltered = channel_id if not playlist_id and feed_kind == "all" else ""
    root, alternate = youtube_feeds.atom(transport, rss_url, unfiltered, handle_url, limit)
    if alternate:
        return alternate
    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "yt": "http://www.youtube.com/xml/schemas/2015",
        "media": "http://search.yahoo.com/mrss/",
    }
    youtube_feeds.verify_feed(root, channel_id, ns, playlist_id)
    items: List[NormalizedItem] = []
    seen = set()
    for entry in root.findall("atom:entry", ns):
        if len(items) >= limit:
            break
        vid = (entry.findtext("yt:videoId", default="", namespaces=ns) or "").strip()
        title = clean_text(entry.findtext("atom:title", default="", namespaces=ns))
        if not title or vid in seen or not youtube_feeds.valid_entry(entry, vid, ns):
            continue
        seen.add(vid)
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
                extra={"verified_channel_id": channel_id} if channel_id else {},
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
        from .http_utils import resolve_binary
        if cmd_runner is default_cmd_runner and not resolve_binary("yt-dlp"):
            raise PublicSourceError("yt_dlp_missing", "Install yt-dlp for public YouTube search or use an authorized source.")
        raise PublicSourceError("search_unavailable", "YouTube search returned no readable response.")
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
        {"score": row.get("score"), "upvotes": row.get("ups"), "comments": row.get("num_comments")}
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
        text=visible_body(row.get("selftext")),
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
    warnings = []
    if resp.status == 422 and "timeout" in resp.text().lower():
        # One alternate read, bounded to the same username. A narrowed
        # search is explicitly partial and never repeated on rate limits.
        if exact:
            params = {"author_prefix": author, "limit": 3}
        else:
            params = {"author": author, "limit": 1}
            exact = True
            warnings.append("exact_user_only")
        url = f"{_ARCTIC_BASE}/users/search?" + urllib.parse.urlencode(params)
        resp = transport("GET", url, {"Accept": "application/json"}, None, 15.0, True)
    if resp.status != 200:
        if resp.status == 422 and "timeout" in resp.text().lower():
            raise PublicSourceError("public_timeout", "Reddit user summary timed out.")
        if resp.status == 429:
            raise PublicSourceError("public_search_limited", "Reddit archive rate limited.", delay=retry_after(resp.headers))
        raise RuntimeError(f"Reddit public user summary returned HTTP {resp.status}")
    payload = resp.json()
    items: List[NormalizedItem] = []
    for row in payload.get("data") or []:
        if len(items) >= limit:
            break
        if not isinstance(row, dict):
            continue
        name = str(row.get("author") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", name):
            continue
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
    return items, payload, {"backend": "reddit_public_users", "warnings": warnings}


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
        if resp.status == 429:
            raise PublicSourceError("public_search_limited", "Reddit archive rate limited.", delay=retry_after(resp.headers))
        if resp.status == 422 and "timeout" in resp.text().lower():
            raise PublicSourceError("public_timeout", "Reddit archive query timed out.")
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
            if str(rows[0].get("id") or "").lower() != pid.lower():
                raise PublicSourceError("public_identity_mismatch", "Reddit returned a different post.")
            return [_reddit_norm_post(rows[0], "arctic_shift")], payload, {"backend": "reddit_arctic_shift_ids", "non_commercial_only": True}
    # Fallback: official zero-login oEmbed
    oe = transport("GET", f"https://www.reddit.com/oembed?url={urllib.parse.quote(url_or_id, safe='')}", {"Accept": "application/json"}, None, 10.0, True)
    if oe.status != 200:
        raise RuntimeError(f"Reddit post lookup failed (oEmbed HTTP {oe.status})")
    od = oe.json()
    if not isinstance(od, dict) or not clean_text(od.get("title")):
        raise PublicSourceError("public_parse_failed", "No usable public preview was returned.")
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
                extra={"content_scope": "snippet"},
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
            )
        ],
        od,
        {"backend": "reddit_oembed", "warnings": ["metadata_only"]},
    )


def reddit_comments(
    url_or_id: str,
    *,
    limit: int = 30,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    m = re.search(r"/comments/([a-z0-9]+)", url_or_id, re.IGNORECASE)
    pid = m.group(1) if m else url_or_id.strip()
    if not re.fullmatch(r"[a-zA-Z0-9]{1,20}", pid):
        raise PublicSourceError("invalid_target", "Reddit needs a post ID or a comment thread URL.")
    url = f"{_ARCTIC_BASE}/comments/tree?link_id={urllib.parse.quote(pid)}&limit={min(limit * 3, 500)}"
    resp = transport("GET", url, {"Accept": "application/json"}, None, 20.0, True)
    if resp.status != 200:
        raise RuntimeError(f"Reddit comments lookup returned HTTP {resp.status}")
    payload = resp.json()
    items: List[NormalizedItem] = []

    seen = set()

    def _walk(nodes: Any, depth: int = 0) -> None:
        if not isinstance(nodes, list) or len(items) >= limit:
            return
        for node in nodes:
            if len(items) >= limit:
                return
            if not isinstance(node, dict):
                continue
            data = node.get("data") if isinstance(node.get("data"), dict) else node
            if data.get("link_id") and str(data["link_id"]).removeprefix("t3_").lower() != pid.lower():
                continue
            body = visible_body(data.get("body"))
            key = data.get("id") or (data.get("author"), body, data.get("created_utc"))
            if body and key not in seen:
                seen.add(key)
                metrics, approx, missing = extract_metrics({"score": data.get("score"), "upvotes": data.get("ups")})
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
    return items, payload, {"backend": "reddit_arctic_shift_comment_tree", "non_commercial_only": True,
                            "warnings": ["short_comment_sample"] if 0 < len(items) < limit else []}


# =====================================================================
# 3. X (TWITTER) — FxTwitter v2 + Syndication List + Surviving Nitter RSS
# =====================================================================

_NITTER_SEARCH_INSTANCES: Tuple[str, ...] = (
    "https://nitter.mie.foundation",
    "https://nitter.mizuki.st",
)


_FX_HIDDEN = ("protected", "suspended", "deleted", "private", "is_private",
              "is_protected", "is_suspended", "is_deleted")


def _fx_hidden(row: dict) -> bool:
    return any(row.get(k) for k in _FX_HIDDEN)


def _fx_asset(value: Any) -> bool:
    # A scheme alone, credentials, lookalike domains and empty paths are not media.
    return isinstance(value, str) and bool(re.fullmatch(
        r"https://(?:pbs|video)\.twimg\.com/[^/?#\s\\][^\s\\]*", value, re.ASCII | re.I))


def _fx_matches(row: Any, handle: str, key: str, *, owner_id: str = "") -> bool:
    """Bind the public post URL, account and any available IDs before counting the post."""
    if not isinstance(row, dict) or _fx_hidden(row) or not re.fullmatch(r"[1-9][0-9]{0,23}", key):
        return False
    author = row.get("author")
    if not isinstance(author, dict) or _fx_hidden(author):
        return False
    if str(row.get("id")) != key or not isinstance(author.get("screen_name"), str):
        return False
    if owner_id and str(author.get("id")) != owner_id:
        return False
    if author.get("id") is not None and not re.fullmatch(r"[1-9][0-9]{0,23}", str(author["id"])):
        return False
    prefix = r"https://(?:www\.)?(?:twitter|x)\.com/" + re.escape(handle)
    flags = re.I | re.ASCII
    return bool(re.fullmatch(re.escape(handle), author["screen_name"], flags)
                and re.fullmatch(prefix + r"/status/" + key + r"/?", str(row.get("url") or ""), flags)
                and (not author.get("url") or re.fullmatch(prefix + r"/?", str(author["url"]), flags)))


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
            "shares": _first_not_none(tweet.get("reposts"), tweet.get("retweets")),
            "bookmarks": tweet.get("bookmarks"),
        }
    )
    fx_extra: Dict[str, Any] = {
        "quotes": tweet.get("quotes"),
        "is_article": isinstance(article, dict),
    }
    media = tweet.get("media") or {}
    if isinstance(media, dict):
        def assets(field: str) -> list:
            values = media.get(field)
            return [p["url"] for p in values if isinstance(p, dict) and _fx_asset(p.get("url"))] if isinstance(values, list) else []
        photos, videos = assets("photos"), assets("videos")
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


def _x_status_id(target: str) -> str:
    match = re.search(r"/status/([0-9]+)(?:[/?#]|$)", target)
    tid = match.group(1) if match else target.strip()
    if not re.fullmatch(r"[0-9]+", tid):
        raise PublicSourceError("invalid_target", "Use an X status URL or a numeric post ID.")
    return tid


def _x_requested_author(target: str) -> str:
    m = re.search(r"/([A-Za-z0-9_]{1,15})/status/", target)
    return m[1] if m and m[1].casefold() not in {"i", "web"} else ""


def _x_post_url(link: str, owner: str, key: str) -> bool:
    if not re.fullmatch(r"[1-9][0-9]{0,23}", key):
        return False
    who = re.escape(owner) if owner else r"[A-Za-z0-9_]{1,15}"
    return bool(re.fullmatch(r"https://(?:www\.)?(?:x|twitter)\.com/" + who + "/status/" + key + "/?",
                             link, re.I | re.ASCII))


def _x_checked(row: Any, owner: str, key: str, *, require_url: bool = False) -> bool:
    """Bind the v2 representation. Some direct responses omit the URL but include both author and ID."""
    if not isinstance(row, dict) or not isinstance(row.get("author"), dict):
        return False
    name = row["author"].get("screen_name")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,15}", name):
        return False
    if "url" not in row and not require_url:
        row = dict(row, url="https://x.com/" + name + "/status/" + key)
    return _fx_matches(row, owner or name, key)


def _x_consistent(*records: Any) -> None:
    """An alternative wrapper or copy of the root cannot silently override conflicting fields."""
    ids, names, accounts = set(), set(), set()
    for row in records:
        if row is None:
            continue
        require(isinstance(row, dict) and bool(row.get("id")) and not _fx_hidden(row))
        ids.add(str(row["id"]))
        who = row.get("author")
        if who is not None:
            require(isinstance(who, dict) and not _fx_hidden(who))
            if who.get("screen_name") is not None:
                names.add(str(who["screen_name"]).casefold())
            if who.get("id") is not None:
                accounts.add(str(who["id"]))
        if "url" in row:
            require(_x_post_url(str(row["url"]), "", str(row["id"])))
            names.add(_x_requested_author(str(row["url"])).casefold())
    require(len(ids) <= 1 and len(names) <= 1 and len(accounts) <= 1)


def _x_v2_check(payload: dict) -> None:
    code = str(payload.get("code", 200))
    require(code not in {"429", "999"}, "public_read_limited")
    require(code not in {"401", "403", "451"} and not _fx_hidden(payload), "public_access_required")
    require(code == "200", "public_parse_failed")
    _x_consistent(payload.get("status"), payload.get("tweet"))


def _x_post_fallback(tid: str, transport: HttpTransport, owner: str, *,
                     embed_only: bool = False) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    # The first-party embed is an excerpt. Never treat its HTML as a full post or a video.
    params = {"url": f"https://x.com/i/status/{tid}", "omit_script": "true", "dnt": "true"}
    try:
        payload = load_public(transport, "https://publish.x.com/oembed", params)
    except OPTIONAL_ERRORS:
        payload = {}
    if payload:
        require(str(payload.get("code", 200)) == "200", "public_access_required")
        link = str(payload.get("url") or "")
        require(_x_post_url(link, owner, tid))
        if payload.get("author_url") is not None:
            require(re.fullmatch(r"https://(?:www\.)?(?:twitter|x)\.com/" + re.escape(_x_requested_author(link)) + "/?",
                                 str(payload["author_url"]), re.I | re.ASCII))
        para = re.search(r"<p\b[^>]*>(.*?)</p>", str(payload.get("html") or ""), re.I | re.S)
        text = clean_text(strip_html(para.group(1))) if para else None
        if text:
            metrics, approx, missing = extract_metrics({})
            item = NormalizedItem("social", "social_free", "x", "post", link, item_id=tid, text=text,
                                  author_name=clean_text(payload.get("author_name")), metrics=metrics,
                                  approx_metrics=approx, missing_fields=missing, extra={"content_scope": "snippet"})
            return [item], payload, {"backend": "x_oembed", "warnings": ["metadata_only"]}

    if embed_only:
        raise PublicSourceError("public_access_required", "No matching public embed was available.")
    vx = transport("GET", f"https://api.vxtwitter.com/i/status/{tid}", {"Accept": "application/json"}, None, 10.0, False)
    if vx.status >= 500:
        raise RuntimeError("X post services are unavailable.")
    vp = vx.json() if vx.status == 200 else {}
    link = str(vp.get("tweetURL") or "")
    handle = vp.get("user_screen_name")
    if (not isinstance(handle, str) or not re.fullmatch(r"[a-zA-Z0-9_]{1,15}", handle)
            or (owner and owner.casefold() != handle.casefold()) or not _x_post_url(link, handle, tid)
            or str(vp.get("tweetID", tid)) != tid or str(vp.get("code", 200)) != "200"
            or _fx_hidden(vp) or not clean_text(vp.get("text"))):
        raise PublicSourceError("public_access_required", "No matching public X post. See yichen-research setup x.")
    metrics, approx, missing = extract_metrics(
        {"likes": vp.get("likes"), "comments": vp.get("replies"), "shares": vp.get("retweets")}
    )
    item = NormalizedItem("social", "social_free", "x", "post", link, item_id=tid, text=clean_text(vp["text"]),
                          author_name=clean_text(vp.get("user_name")), author_handle=clean_text(vp.get("user_screen_name")),
                          published_at=normalize_timestamp(vp.get("date_epoch")), metrics=metrics,
                          approx_metrics=approx, missing_fields=missing)
    return [item], vp, {"backend": "vxtwitter_fallback"}


def x_post(
    url_or_id: str,
    *,
    expand_thread: bool = False,
    transport: HttpTransport = default_http_transport,
    single_read: bool = False,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    tid, owner = _x_status_id(url_or_id), _x_requested_author(url_or_id)
    try:
        path = "thread" if expand_thread else "status"
        payload = load_public(transport, f"https://api.fxtwitter.com/2/{path}/{tid}")
    except OPTIONAL_ERRORS as exc:
        if single_read or isinstance(exc, PublicSourceError) and exc.code in {"public_read_limited", "invalid_target"}:
            raise
        # A first-party public embed is a separate, excerpt-only source.
        gate = isinstance(exc, PublicSourceError) and exc.code == "public_access_required"
        return _x_post_fallback(tid, transport, owner, embed_only=gate)
    _x_v2_check(payload)
    root = payload.get("tweet") or payload.get("status")
    rows = payload.get("thread") if expand_thread else None
    thread = [row for row in rows if isinstance(row, dict) and row.get("id")] if isinstance(rows, list) else []
    match = next((row for row in thread if str(row["id"]) == tid), None)
    if match:
        _x_consistent(root, match)
        root = match
    if not isinstance(root, dict) or not root.get("id"):
        require(not single_read, "empty_result")
        return _x_post_fallback(tid, transport, owner)
    resolved = str(root["id"])
    if resolved != tid:
        # A repost link can resolve to its original, with the reposting account named separately.
        via = root.get("reposted_by")
        handle = str(via.get("screen_name") or "") if isinstance(via, dict) else ""
        require(owner and re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle)
                and owner.casefold() == handle.casefold() and not _fx_hidden(via)
                and str(via.get("status_id", tid)) == tid and _x_checked(root, "", resolved))
        item = _fx_tweet_to_item(root)
        item.extra.update(content_scope="repost_original", source_post_url=f"https://x.com/{handle}/status/{tid}")
        return [item], payload, {"backend": "fxtwitter_v2_status", "warnings": ["original_post_only"]}
    require(_x_checked(root, owner, tid, require_url=single_read))
    if match:
        require(all(_x_checked(row, owner or root["author"]["screen_name"], str(row["id"])) for row in thread))
        authors = {str(row["author"]["id"]) for row in thread if row["author"].get("id") is not None}
        require(len(authors) <= 1 and len({str(row["id"]) for row in thread}) == len(thread))
        return [_fx_tweet_to_item(row) for row in thread], payload, {"backend": "fxtwitter_v2_thread"}
    return [_fx_tweet_to_item(root)], payload, {"backend": "fxtwitter_v2_status"}


def x_comments(
    url_or_id: str,
    *,
    limit: int = 30,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    tid, owner = _x_status_id(url_or_id), _x_requested_author(url_or_id)
    payload = load_public(transport, f"https://api.fxtwitter.com/2/conversation/{tid}")
    _x_v2_check(payload)
    root = payload.get("status") or payload.get("tweet")
    if root is not None:
        require(isinstance(root, dict) and str(root.get("id")) == tid and not _fx_hidden(root))
        if "author" in root:
            require(_x_checked(root, owner, tid))
        if "url" in root:
            require(_x_post_url(str(root["url"]), owner, tid))
    raw_replies = payload.get("replies") or payload.get("tweets") or (payload.get("data") or {}).get("replies") or []
    items: List[NormalizedItem] = []
    seen = {tid}
    for rep in raw_replies:
        if not isinstance(rep, dict) or not rep.get("id") or str(rep["id"]) in seen:
            continue
        parent = rep.get("replying_to")
        if (not isinstance(parent, dict) or str(parent.get("status")) != tid or _fx_hidden(rep)
                or (owner and not root and not (parent.get("screen_name") or parent.get("url")))
                or not re.fullmatch(r"[1-9][0-9]{0,23}", str(rep["id"]))
                or (owner and "screen_name" in parent and str(parent["screen_name"]).casefold() != owner.casefold())
                or ("url" in parent and not _x_post_url(str(parent["url"]), owner, tid))
                or ("author" in rep and not _x_checked(rep, "", str(rep["id"])))
                or ("url" in rep and not _x_post_url(str(rep["url"]), "", str(rep["id"])))):
            continue
        it = _fx_tweet_to_item(rep)
        if not (it.text or it.title or it.extra.get("image_urls")):
            continue
        it.item_type = "comment"
        it.extra["parent_id"] = tid
        seen.add(str(rep["id"]))
        items.append(it)
        if len(items) >= limit:
            break
    return items, payload, {"backend": "fxtwitter_v2_conversation"}


def _fx_profile_page(transport: HttpTransport, handle: str, kind: str) -> dict:
    require(re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle), "invalid_target")
    path = {"direct": f"2/profile/{handle}", "member": handle, "media": f"2/profile/{handle}/media"}[kind]
    data = load_public(transport, "https://api.fxtwitter.com/" + path, distinguish_missing=True)
    code = str(data.get("code", 200))
    require(code not in {"401", "403", "451"}, "public_access_required")
    require(code not in {"429", "999"}, "public_read_limited")
    user = data.get("user")
    for obj in (data, user):
        if isinstance(obj, dict) and _fx_hidden(obj):
            raise PublicSourceError("public_access_required", "The account is not public.")
    if code == "404":
        raise PublicSourceError("public_profile_not_found", "No public profile was returned.")
    require(code == "200", "public_search_unavailable")
    return data


def _fx_check_author(author: Any, handle: str, *, linked: bool = False) -> None:
    require(isinstance(author, dict) and isinstance(author.get("screen_name"), str)
            and re.fullmatch(re.escape(handle), author["screen_name"], re.I | re.ASCII)
            and re.fullmatch(r"[1-9][0-9]{0,23}", str(author.get("id") or ""))
            and isinstance(author.get("name"), str) and author["name"].strip())
    require(not _fx_hidden(author), "public_access_required")
    if linked or author.get("url"):
        link = str(author.get("url") or "")
        require(re.fullmatch(r"https://(?:www\.)?(?:x|twitter)\.com/" + re.escape(handle) + r"/?", link, re.I | re.ASCII))


def _fx_counts(user: dict) -> tuple:
    values = {"followers": user.get("followers"), "following": user.get("following"),
              "posts": user.get("tweets", user.get("statuses")), "likes": user.get("likes")}
    return extract_metrics({key: value for key, value in values.items()
                            if type(value) in (str, int) and re.fullmatch(r"[0-9]{1,20}", str(value))})


def x_profile(
    target: str,
    *,
    include_posts: bool = True,
    limit: int = 20,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    match = re.fullmatch(r"(?:https://(?:www\.)?(?:x|twitter)\.com/)?@?([A-Za-z0-9_]{1,15})/?", target.strip())
    require(match, "invalid_target")
    handle = match[1]
    payload = _fx_profile_page(transport, handle, "direct")
    user = payload.get("user", payload)
    _fx_check_author(user, handle)
    metrics, approx, missing = _fx_counts(user)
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
    meta = {"backend": "fxtwitter_v2_profile_and_statuses", "warnings": []}
    if include_posts:
        try:
            sp = load_public(transport, f"https://api.fxtwitter.com/2/profile/{handle}/statuses",
                             {"count": min(limit, 40)})
            code = str(sp.get("code", 200))
            require(code not in {"429", "999"}, "public_read_limited")
            require(code not in {"401", "403", "451"} and not _fx_hidden(sp), "public_access_required")
            require(code == "200", "public_search_unavailable")
            statuses = sp.get("tweets") if "tweets" in sp else sp.get("statuses")
            require(isinstance(statuses, list), "public_parse_failed")
            seen = set()
            for tw in statuses[:40]:
                key = str(tw.get("id") or "") if isinstance(tw, dict) else ""
                if key in seen or not _fx_matches(tw, handle, key, owner_id=str(user["id"])):
                    continue
                item = _fx_tweet_to_item(tw)
                if not (item.title or item.text or item.extra.get("image_urls") or item.extra.get("video_url")):
                    continue
                seen.add(key)
                items.append(item)
                if len(seen) >= limit:
                    break
            if statuses and not seen:
                meta["warnings"].append("posts_unverified")
        except OPTIONAL_ERRORS as exc:
            meta["warnings"].append(exc.code if isinstance(exc, PublicSourceError) else "posts_unavailable")
            if isinstance(exc, PublicSourceError) and exc.delay:
                meta["retry_after"] = exc.delay
    return items, payload, meta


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
    limited = any(mirror_pool.limited(base) for base in _NITTER_SEARCH_INSTANCES)
    for base in mirror_pool.ordered(_NITTER_SEARCH_INSTANCES):
        if mirror_pool.limited(base):
            continue
        url = f"{base}/search/rss?f=tweets&q={urllib.parse.quote(query)}"
        try:
            resp = transport("GET", url, {"Accept": "application/rss+xml, application/xml"}, None, 15.0, True)
            if resp.status == 429:
                mirror_pool.mark_limited(base, retry_after(resp.headers))
                limited = True
                continue
            if resp.status != 200 or "<rss" not in resp.text()[:500].lower():
                mirror_pool.mark_failed(base)
                continue
            root = ET.fromstring(resp.text())
            items: List[NormalizedItem] = []
            seen = set()
            nodes = root.findall("./channel/item")
            for node in nodes:
                if len(items) >= limit:
                    break
                link = (node.findtext("link") or "").strip()
                try:
                    parsed = urllib.parse.urlsplit(urllib.parse.urljoin(base + "/", link))
                except ValueError:
                    continue
                if parsed.scheme not in {"http", "https"} or (
                    parsed.netloc.lower() not in {"x.com", "www.x.com", "twitter.com", "www.twitter.com"}
                    and "https://" + parsed.netloc.lower() not in _NITTER_SEARCH_INSTANCES
                ):
                    continue
                canonical = "https://x.com" + parsed.path
                m_id = re.search(r"/status/(\d+)", parsed.path)
                if not m_id or m_id[1] in seen or not is_deep_platform_content_url(canonical, "x"):
                    continue
                creator = clean_text(node.findtext("{http://purl.org/dc/elements/1.1/}creator") or "")
                handle = creator.lstrip("@") if creator else None
                desc = clean_text(strip_html(node.findtext("description") or node.findtext("title")))
                if not desc and not handle:
                    continue
                seen.add(m_id[1])
                metrics, approx, missing = extract_metrics({})
                items.append(
                    NormalizedItem(
                        source_domain="social",
                        provider_id="social_free",
                        platform="x",
                        item_type="search_hit",
                        canonical_url=canonical,
                        item_id=m_id[1],
                        text=desc,
                        author_handle=handle,
                        extra={"content_scope": "rss_excerpt"},
                        published_at=_parse_rfc2822_iso(node.findtext("pubDate")),
                        metrics=metrics,
                        approx_metrics=approx,
                        missing_fields=missing,
                    )
                )
            if not items and (nodes or limited):
                continue
            mirror_pool.mark_ok(base)
            meta: Dict[str, Any] = {"backend": "x_nitter_search_rss", "instance": base}
            if limited:
                meta["warnings"] = ["public_search_limited"]
            return items, {"instance": base, "count": len(items)}, meta
        except OPTIONAL_ERRORS:
            mirror_pool.mark_failed(base)
    if limited:
        raise PublicSourceError("public_search_limited", "X public search is rate limited. Wait before retrying.")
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
    target = re.search(r"/(?:video|photo)/(\d+)/?$", urllib.parse.urlsplit(url).path)
    # Primary: web SSR itemStruct (works for both videos + imagePost + native WebVTT subtitles)
    resp = transport("GET", url, {"User-Agent": DEFAULT_UA, "Accept-Language": "en-US,en;q=0.9"}, None, 15.0, True)
    if resp.status == 200 and "__UNIVERSAL_DATA_FOR_REHYDRATION__" in resp.text():
        data = extract_script_by_id(resp.text(), "__UNIVERSAL_DATA_FOR_REHYDRATION__") or {}
        item_struct = ((((data.get("__DEFAULT_SCOPE__") or {}).get("webapp.video-detail") or {}).get("itemInfo")) or {}).get("itemStruct")
        if isinstance(item_struct, dict) and item_struct.get("id"):
            if target and str(item_struct["id"]) != target[1]:
                raise PublicSourceError("public_identity_mismatch", "TikTok returned a different post.")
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
    if target and str(d["id"]) != target[1]:
        raise PublicSourceError("public_identity_mismatch", "Public feed returned a different TikTok post.")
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
    match = re.search(r"/(?:video|photo)/([0-9]+)/?$", urllib.parse.urlsplit(url_or_id).path)
    vid = match.group(1) if match else url_or_id.strip()
    if not re.fullmatch(r"[0-9]+", vid):
        raise PublicSourceError("invalid_target", "Use a TikTok video ID or the full video or photo link.")
    headers = {"Referer": "https://www.tiktok.com/", "Accept": "application/json"}
    items: List[NormalizedItem] = []
    seen = set()
    warnings: List[str] = []
    source = "public"
    calls = 0
    # Bound sparse pagination and reply lookups even on inconsistent upstream cursors.
    call_limit = min(60, max(4, (limit + 9) // 10 + (min(limit, 12) if include_replies else 2)))

    def belongs(row: Dict[str, Any], parent: str, *, envelope: bool = False) -> bool:
        # A response may omit owner fields. Every explicit assertion must agree,
        # including on the alternate source and before deduplication or limits.
        for name in ("aweme_id", "item_id", "video_id", "awemeId", "itemId", "videoId"):
            value = row.get(name)
            if value not in (None, "") and str(value).strip() != vid:
                return False
        # reply_to_reply_id identifies a nested recipient, not the thread root.
        fields = ("reply_id", "replyId", "parent_id", "parentId")
        if envelope and parent:
            fields += ("comment_id", "commentId")
        return all(str(row[name]).strip() in ("", "0", parent) for name in fields if row.get(name) is not None)

    def mismatch() -> None:
        if "public_identity_mismatch" not in warnings:
            warnings.append("public_identity_mismatch")

    def add(row: Dict[str, Any], parent: str = "") -> bool:
        if not isinstance(row, dict) or len(items) >= limit:
            return False
        if not belongs(row, parent):
            mismatch()
            return False
        raw_id = row.get("cid") if row.get("cid") is not None else row.get("id")
        if type(raw_id) not in (str, int) or not isinstance(row.get("text"), str):
            return False
        cid = str(raw_id).strip()
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", cid) or not cid.strip("0"):
            return False
        text = clean_text(row["text"])
        if not cid or cid in seen or not text:
            return False
        seen.add(cid)
        user = row.get("user") if isinstance(row.get("user"), dict) else {}
        metrics, approx, missing = extract_metrics({
            "likes": row.get("digg_count"), "comments": row.get("reply_comment_total", row.get("reply_total")),
        })
        items.append(NormalizedItem(
            "social", "social_free", "tiktok", "comment", url_or_id, item_id=cid,
            text=text, author_name=clean_text(user.get("nickname")),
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
        if not belongs(payload, parent, envelope=True) or not belongs(data, parent, envelope=True):
            mismatch()
            return {}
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
    if not items and "public_identity_mismatch" in warnings:
        raise PublicSourceError("public_identity_mismatch", "TikTok comments did not match this post or thread.")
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
    topic = mode == "topic"
    endpoint = "challenge" if topic else "user"
    url = f"https://www.tikwm.com/api/{endpoint}/search?" + urllib.parse.urlencode(
        {"keywords": query, "count": min(limit, 30)})
    resp = transport("GET", url, {"Accept": "application/json"}, None, 15.0, True)
    if resp.status != 200:
        code = "public_search_limited" if resp.status == 429 else "public_search_unavailable"
        raise PublicSourceError(code, f"Public TikTok search returned HTTP {resp.status}.", delay=retry_after(resp.headers))
    payload = resp.json()
    if not isinstance(payload, dict) or payload.get("code", 0) not in (0, "0"):
        raise PublicSourceError("public_search_unavailable", "TikTok public search rejected this request.")
    data = payload.get("data")
    rows = data.get(endpoint + "_list") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise PublicSourceError("public_parse_failed", "TikTok public search response format changed.")
    items: List[NormalizedItem] = []
    seen = set()
    for row in rows:
        if len(items) >= limit:
            break
        if not isinstance(row, dict):
            continue
        if topic:
            ch = row.get("challenge_info") if isinstance(row.get("challenge_info"), dict) else row
            name = clean_text(ch.get("cha_name") or ch.get("title"))
            if not name or name.casefold() in seen or re.search(r"[\s/?#]", name):
                continue
            seen.add(name.casefold())
            metrics, approx, missing = extract_metrics({
                "views": _first_not_none(ch.get("view_count"), ch.get("viewCount")),
                "participants": ch.get("user_count"),
                "posts": _first_not_none(ch.get("video_count"), ch.get("videoCount")),
            })
            items.append(NormalizedItem(
                "social", "social_free", "tiktok", "topic", f"https://www.tiktok.com/tag/{urllib.parse.quote(name)}",
                item_id=str(ch.get("cid") or ch.get("id") or name), title=name, text=clean_text(ch.get("desc")),
                metrics=metrics, approx_metrics=approx, missing_fields=missing,
            ))
            continue
        user = row.get("user") or row.get("user_info") or row
        if not isinstance(user, dict):
            continue
        handle = clean_text(user.get("uniqueId") or user.get("unique_id"))
        if not handle or not re.fullmatch(r"[\w.-]{1,64}", handle) or handle.endswith(".") or handle.casefold() in seen:
            continue
        seen.add(handle.casefold())
        stats = row.get("stats") if isinstance(row.get("stats"), dict) else {}
        uid = str(user.get("id") or user.get("uid") or "") or None
        metrics, approx, missing = extract_metrics({
            key: _first_not_none(stats.get(new), stats.get(old), user.get(new), user.get(old))
            for key, new, old in (("followers", "followerCount", "follower_count"),
                                  ("following", "followingCount", "following_count"),
                                  ("posts", "videoCount", "aweme_count"))
        })
        items.append(NormalizedItem(
            "social", "social_free", "tiktok", "profile", f"https://www.tiktok.com/@{handle}",
            item_id=uid, author_id=uid, title=clean_text(user.get("nickname") or handle),
            text=clean_text(user.get("signature")), author_name=clean_text(user.get("nickname")),
            author_handle=handle, metrics=metrics, approx_metrics=approx, missing_fields=missing,
        ))
    if rows and not items:
        raise PublicSourceError("public_parse_failed", "TikTok returned rows without a usable handle or tag.")
    return items, payload, {"backend": f"tikwm_{endpoint}_search"}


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
    GLOBAL_PACER.wait("linkedin", enabled=(transport in (default_http_transport, public_transport)))
    url = (
        "https://www.linkedin.com/jobs-guest/api/typeaheadHits?"
        + urllib.parse.urlencode({"typeaheadType": "COMPANY", "query": query})
    )
    resp = transport("GET", url, {"User-Agent": DEFAULT_UA, "Accept": "application/json"}, None, 12.0, True)
    if resp.status == 429:
        raise PublicSourceError("public_read_limited", "LinkedIn limited company search. Wait before retrying.", delay=retry_after(resp.headers))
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
    GLOBAL_PACER.wait("linkedin", enabled=(transport in (default_http_transport, public_transport)))
    params = {"keywords": query, "start": "0"}
    if location:
        params["location"] = location
    url = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?" + urllib.parse.urlencode(params)
    resp = transport("GET", url, {"User-Agent": DEFAULT_UA, "Accept-Language": "en-US,en;q=0.9"}, None, 15.0, True)
    if resp.status == 429:
        raise PublicSourceError("public_read_limited", "LinkedIn limited job search. Wait before retrying.", delay=retry_after(resp.headers))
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
    limit: int = 20,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    raw = url.strip()
    path = urllib.parse.urlsplit(raw).path.rstrip("/")
    is_profile = path.startswith(("/company/", "/in/", "/school/", "/showcase/"))
    if (action == "profile") != is_profile or (action == "comments" and path.startswith("/jobs/")):
        raise PublicSourceError("unsupported_filter", "Use a LinkedIn post URL for comments, a company or person URL for profiles, and posts for job details.")
    GLOBAL_PACER.wait("linkedin", enabled=(transport in (default_http_transport, public_transport)))
    # Job posting detail via jobs-guest
    m_job = re.search(r"linkedin\.com/jobs/view/[^/?#]*?(\d{7,})", raw)
    if m_job:
        jid = m_job.group(1)
        resp = transport("GET", f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{jid}", {"User-Agent": DEFAULT_UA}, None, 15.0, True)
        if resp.status in (429, 999):
            raise PublicSourceError("public_read_limited", "LinkedIn limited job detail requests. Retry after the limit resets.", delay=retry_after(resp.headers))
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
    if resp.status in (429, 999):
        raise PublicSourceError("public_read_limited", "LinkedIn limited public reads. Retry after the limit resets.", delay=retry_after(resp.headers))
    if resp.status != 200:
        raise RuntimeError(f"LinkedIn page returned HTTP {resp.status}")
    html_text = resp.text()
    ld_blocks = extract_json_ld(html_text)
    metas = extract_meta_tags(html_text)
    nodes: List[Dict[str, Any]] = []
    for blk in ld_blocks:
        if isinstance(blk, list):
            nodes.extend(n for n in blk if isinstance(n, dict))
        if isinstance(blk, dict):
            if isinstance(blk.get("@graph"), list):
                nodes.extend([n for n in blk["@graph"] if isinstance(n, dict)])
            else:
                nodes.append(blk)

    # JSON-LD often mixes the company, its recent posts and related posts.
    # Match the requested path before extracting any text or comments.
    def linked_to_target(node: Dict[str, Any]) -> bool:
        link = node.get("url")
        if not link:
            return True
        ref = urllib.parse.urlsplit(str(link))
        if ref.hostname and not re.fullmatch(r"(?:[a-z0-9-]+\.)*linkedin\.com", ref.hostname):
            return False
        other = ref.path.rstrip("/")
        if other == path:
            return True
        activity = re.search(r"(?:activity-|activity:)(\d+)", path)
        return bool(activity and re.search(rf"(?:activity-|activity:){activity.group(1)}(?!\d)", other))

    def profile_link(node: Dict[str, Any]) -> Optional[str]:
        # Do not authenticate a name by echoing the requested URL. JSON-LD
        # sometimes identifies a Person with @id or mainEntityOfPage alone.
        page = node.get("mainEntityOfPage")
        if isinstance(page, dict):
            page = page.get("@id")
        for candidate in (node.get("url"), node.get("@id"), page):
            if not isinstance(candidate, str) or not candidate.startswith("https://"):
                continue
            parsed = urllib.parse.urlsplit(candidate)
            if parsed.netloc != "www.linkedin.com" or parsed.path.rstrip("/") != path:
                return None
            return "https://www.linkedin.com" + parsed.path
        return None

    if action == "profile" and path.startswith("/in/"):
        people = linkedin_people(nodes, raw, resp.url, metas.get("og:url"))
        if not people:
            raise PublicSourceError("public_identity_mismatch", "No unambiguous Person for this LinkedIn profile.")
        posts = [n for n in nodes if n.get("@type") in ("SocialMediaPosting", "Article", "DiscussionForumPosting")]
        nodes = people + posts

    nodes = [n for n in nodes if linked_to_target(n) or (
        action == "profile" and n.get("@type") in ("SocialMediaPosting", "Article", "DiscussionForumPosting")
        and re.match(r"https?://(?:[a-z0-9-]+\.)*linkedin\.com/(?:posts|pulse|feed/update)/", str(n.get("url") or ""))
    )]
    items: List[NormalizedItem] = []
    if action == "comments":
        for node in nodes:
            for cm in node.get("comment") or []:
                if not isinstance(cm, dict):
                    continue
                author = cm.get("author") if isinstance(cm.get("author"), dict) else {}
                if not clean_text(cm.get("text")):
                    continue
                stats = cm.get("interactionStatistic") or {}
                if isinstance(stats, list):
                    stats = next((s for s in stats if isinstance(s, dict) and "Like" in str(s.get("interactionType"))), {})
                cm_m, cm_a, cm_miss = extract_metrics({"likes": stats.get("userInteractionCount") if isinstance(stats, dict) else None})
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
        return items[:limit], ld_blocks, {"backend": "linkedin_jsonld_featured_comments"}

    for node in nodes:
        ntype = str(node.get("@type") or "")
        if ntype in {"Organization", "Person"}:
            if action != "profile" or (ntype == "Person") != path.startswith("/in/"):
                continue
            identity_url = profile_link(node)
            emp = (node.get("numberOfEmployees") or {}).get("value") if isinstance(node.get("numberOfEmployees"), dict) else None
            m_f = re.search(r"([\d,]+)\s+followers", metas.get("description", ""), re.IGNORECASE)
            metrics, approx, missing = extract_metrics({"followers": m_f.group(1) if m_f else None})
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="linkedin",
                    item_type="profile",
                    canonical_url=identity_url or clean_text(node.get("url") or raw),
                    title=clean_text(node.get("name")),
                    text=clean_text(node.get("description") or (metas.get("description") if ntype != "Person" else None)),
                    author_name=clean_text(node.get("name")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                    extra={"employees": emp, "type": ntype, "profile_url_present": bool(identity_url),
                           **({"profile_identity": identity_url} if ntype == "Person" and identity_url else {})},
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

    items = [it for it in items if it.title or it.text or it.author_name]
    if action == "profile":
        profiles = [it for it in items if it.item_type == "profile"]
        posts = [it for it in items if it.item_type == "post" and it.canonical_url != raw]
        items = profiles[:1] + posts[:limit] if profiles else []
    else:
        items = items[:1]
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
        handle = urllib.parse.urlsplit(raw).path.strip("/").lower()
        if not re.fullmatch(r"[\w.]+", handle):
            raise PublicSourceError("invalid_target", "Supply an Instagram username or a public profile URL.")
        users = deep_find_dicts(blocks, lambda d: "follower_count" in d and
                                str(d.get("username") or "").lower() == handle, max_hits=1)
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

    # Related posts and small previews may precede the requested media object.
    path = urllib.parse.urlsplit(raw).path
    requested = re.fullmatch(r"/(?:[\w.]+/)?(?:p|reel|tv)/([\w-]+)/?", path)
    if not requested:
        raise PublicSourceError("invalid_target", "Supply a public Instagram post or Reel URL.")
    code = requested[1]
    media_hits = deep_find_dicts(blocks, lambda d: (d.get("shortcode") or d.get("code")) == code
                                 and ("like_count" in d or "caption" in d or "comment_count" in d), max_hits=16)
    fields = ("caption", "like_count", "comment_count", "play_count", "view_count", "user", "owner",
              "taken_at", "video_versions", "image_versions2", "display_url", "video_url")
    media_hits.sort(key=lambda hit: sum(hit.get(k) is not None for k in fields), reverse=True)
    if not media_hits and deep_find_dicts(blocks, lambda d: ("shortcode" in d or "code" in d) and
                                          ("like_count" in d or "caption" in d), max_hits=1):
        raise PublicSourceError("public_parse_failed", "The page returned other media instead of the requested Instagram post.")
    if action == "comments":
        if not media_hits:
            return [], {}, {"backend": "instagram_post_ssr_top_comments"}
        media_ids = {str(m[k]) for m in media_hits for k in ("pk", "id") if m.get(k) is not None}
        captions = {id(m.get("caption")) for m in media_hits}
        comment_hits = (d for d in instagram_comments(blocks, code, media_ids) if id(d) not in captions)
        items: List[NormalizedItem] = []
        seen = set()
        for cm in comment_hits:
            if len(items) >= limit:
                break
            key = cm.get("pk") or cm.get("id") or (cm.get("text"), cm.get("created_at"))
            if key in seen or not clean_text(cm.get("text")):
                continue
            seen.add(key)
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
                extra={"content_scope": "snippet"},
            )
        ],
        metas,
        {"backend": "instagram_og_fallback", "warnings": ["metadata_only"]},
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
    parsed = urllib.parse.urlsplit(raw)
    if parsed.path.rstrip("/").lower() == "/ads/library":
        ids = urllib.parse.parse_qs(parsed.query, keep_blank_values=True).get("id", [])
        if action != "post" or len(ids) != 1 or not re.fullmatch(r"[0-9]+", ids[0]):
            raise PublicSourceError("unsupported_filter", "Use a single numeric ad ID. See yichen-research setup meta.")
        raw = f"https://www.facebook.com/ads/library/?id={ids[0]}"
        ytd = run_ytdlp_json(raw, cmd_runner=cmd_runner) if include_media else None
        if ytd and (ytd.get("title") or ytd.get("description") or ytd.get("url")):
            metrics, approx, missing = extract_metrics({"views": ytd.get("view_count"), "likes": ytd.get("like_count")})
            return (
                [
                    NormalizedItem(
                        source_domain="social",
                        provider_id="social_free",
                        platform="facebook",
                        item_type="ad_creative",
                        canonical_url=raw,
                        item_id=ids[0],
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
        raise PublicSourceError("public_access_required", "Use --include-media with yt-dlp for a public ad video. "
                                "For access requirements see yichen-research setup meta --format markdown.")
    if action == "profile" and not raw.startswith("http"):
        raw = f"https://www.facebook.com/{raw.lstrip('@')}"
    resp = transport("GET", raw, _META_NAV_HEADERS, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"Facebook SSR returned HTTP {resp.status}")
    html_text = resp.text()
    metas = extract_meta_tags(html_text)
    blocks = extract_data_sjs_blocks(html_text)

    target = facebook_id(raw)
    if action == "comments":
        for page_id in {facebook_id(metas.get("og:url")), facebook_id(resp.url)} - {None, target}:
            if not any(n.get("__typename") == "Story" and
                       {str(n.get("post_id")), facebook_id(n.get("permalink_url"))} == {target, page_id}
                       for n in facebook_nodes(blocks, target)):
                raise PublicSourceError("public_identity_mismatch", "Facebook returned a different post.")
        cm_dicts = (d for d in facebook_nodes(blocks, target, comments=True) if isinstance(d.get("body"), dict)
                    and visible_body(d["body"].get("text")) and "author" in d)
        items: List[NormalizedItem] = []
        seen = set()
        for cm in cm_dicts:
            if len(items) >= limit:
                break
            author = cm.get("author") if isinstance(cm.get("author"), dict) else {}
            key = cm.get("legacy_fbid") or cm.get("id") or (author.get("name"), cm["body"]["text"], cm.get("created_time"))
            if key in seen or not clean_text(cm["body"]["text"]) or cm.get("__typename") not in {None, "Comment"}:
                continue
            seen.add(key)
            metrics, approx, missing = extract_metrics({"reactions": ((cm.get("feedback") or {}).get("reactors") or {}).get("count")})
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="facebook",
                    item_type="comment",
                    canonical_url=raw,
                    item_id=str(cm.get("id") or ""),
                    text=clean_text((cm.get("body") or {}).get("text")),
                    extra={"parent_id": target, "content_scope": "target_comments"},
                    author_name=clean_text(author.get("name")),
                    published_at=normalize_timestamp(cm.get("created_time")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            )
        meta = {"backend": "facebook_ssr_top_comments"}
        if not items and target:
            total = facebook_comment_total_if_empty(blocks, target)
            if total == 0:
                meta["public_comments_empty"] = True
            elif total:
                meta["public_comment_total"] = total
        return items, {"count": len(items)}, meta

    if action == "profile":
        description = (metas.get("og:description") or "") + " " + (metas.get("description") or "")
        counts = {label.lower(): count for count, label in re.findall(
            r"\b([0-9][0-9,.]*[kKmMbB]?\+?)\s+(likes|followers)\b", description, re.I)}
        fb_prof_title = clean_text(metas.get("og:title"))
        fb_prof_desc = clean_text(metas.get("og:description") or metas.get("description"))
        if not counts and _is_generic_login_or_empty("facebook", fb_prof_title, fb_prof_desc):
            raise RuntimeError("Facebook profile unavailable without authentication.")
        metrics, approx, missing = extract_metrics(counts)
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
    if target and facebook_id(metas.get("og:url")) not in {None, target}:
        raise PublicSourceError("public_identity_mismatch", "Facebook returned a different post.")
    msg_dicts = list(facebook_nodes(blocks, target, own_messages=True))
    if len({clean_text(d["message"]["text"]) for d in msg_dicts}) > 1:
        raise PublicSourceError("public_identity_mismatch", "Conflicting messages for the same Facebook post.")
    text = clean_text(msg_dicts[0]["message"]["text"]) if msg_dicts else clean_text(metas.get("og:description"))
    story = msg_dicts[0] if msg_dicts else {}
    reactions = (story.get("reaction_count") or {}).get("count")
    fb_extra: Dict[str, Any] = {}
    if include_media:
        ytd = run_ytdlp_json(raw, cmd_runner=cmd_runner)
        if ytd and ytd.get("url"):
            fb_extra["video_url"] = ytd["url"]
    fb_title = clean_text(metas.get("og:title"))
    if not msg_dicts and reactions is None and not fb_extra and _is_generic_login_or_empty("facebook", fb_title, text):
        raise RuntimeError("Facebook post unavailable without authentication.")
    metrics, approx, missing = extract_metrics({"reactions": reactions})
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
        if not re.fullmatch(r"[A-Za-z0-9_.]+", handle):
            raise PublicSourceError("unsupported_filter", "Use a Threads handle or profile URL.")
        # Federated timelines only expose a subset of Threads public posts.
        acct = f"{handle}@threads.net"
        lk = None
        with suppress(*OPTIONAL_ERRORS):
            lk = transport(
                "GET", f"https://mastodon.social/api/v1/accounts/lookup?acct={urllib.parse.quote(acct)}",
                {"Accept": "application/json"}, None, 10.0, True,
            )
        if lk and lk.status == 200:
            try:
                acc = lk.json()
                aid = str(acc.get("id") or "")
                account = str(acc.get("acct") or acct).lower()
                if aid and account in {acct.lower(), f"{handle.lower()}@threads.com"}:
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
                            extra={"fediverse_bridged": True, "content_scope": "federated_profile"},
                        )
                    ]
                    if action == "profile" and not include_posts:
                        return items, acc, {"backend": "threads_mastodon_fediverse_api"}
                    timeline = []
                    with suppress(*OPTIONAL_ERRORS):
                        st = transport(
                            "GET", f"https://mastodon.social/api/v1/accounts/{urllib.parse.quote(aid, safe='')}/statuses?limit={min(limit, 40)}",
                            {"Accept": "application/json"}, None, 10.0, True,
                        )
                        if st.status == 200:
                            timeline = st.json()
                    if isinstance(timeline, list):
                        seen = set()
                        for post in timeline:
                            if len(items) > limit:
                                break
                            if not isinstance(post, dict):
                                continue
                            link = str(post.get("url") or "")
                            if not re.match(rf"https://(?:www\.)?threads\.(?:net|com)/@{re.escape(handle)}/post/[\w-]+", link, re.I):
                                continue
                            if link in seen or not clean_text(strip_html(post.get("content"))):
                                continue
                            seen.add(link)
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
                                    extra={"content_scope": "federated_posts"},
                                    metrics=pm,
                                    approx_metrics=pa,
                                    missing_fields=pmiss,
                                )
                            )
                    if action == "collection":
                        items = items[1:]
                    if items:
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
        max_hits=max(limit, 120) if action in {"comments", "post"} else max(limit, 10),
    )
    all_posts = posts
    if action in {"profile", "collection"}:
        posts = [p for p in posts if str(p["user"].get("username", "")).casefold() == handle.casefold()]
        if action == "profile":
            # A list of posts is insufficient evidence for a creator profile.
            posts = []
        elif not posts:
            return [], {}, {"backend": "threads_no_timeline"}
    else:
        m_code = re.search(r"/(?:post|t)/([\w-]+)", urllib.parse.urlsplit(raw).path)
        if m_code and posts:
            root = next((i for i, p in enumerate(posts) if p.get("code") == m_code.group(1)), None)
            if root is None:
                raise PublicSourceError("public_parse_failed", "Threads page did not identify the requested post.")
            posts = posts[root:]
    if action == "comments":
        if not posts or not m_code:
            return [], {}, {"backend": "threads_ssr_top_replies"}
        seen_codes = {posts[0]["code"]}
        reply_items: List[NormalizedItem] = []
        for p in threads_replies(blocks, all_posts, posts[0]):
            if len(reply_items) >= limit:
                break
            if not p.get("code") or p["code"] in seen_codes:
                continue
            seen_codes.add(p["code"])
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
                    extra={"parent_id": posts[0]["code"], "content_scope": "target_comments"},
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
                extra={"content_scope": "snippet"},
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
            )
        ],
        metas,
        {"backend": "threads_og_fallback"},
    )
