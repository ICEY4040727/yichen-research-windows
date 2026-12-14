"""Tier-1 zero-config free adapters for the 8 domestic Chinese closed social platforms.

Covered platforms:
1. bilibili: WBI + buvid3 search/type, view/detail 6-in-1, non-WBI reply/main pagination,
   UP card + seasons/collection + w_webid space posts.
2. weibo: Ephemeral in-memory genvisitor2 session, first-page m.weibo search/profile,
   PC profile/info, statuses/show + longtext, PC buildComments (level 1+2), Base62 mid<->bid.
3. wechat: Public mp.weixin.qq.com/s article direct read (with chksm) + mp/appmsgalbum JSON.
4. zhihu: 12 open endpoints (v4/members, pins pagination, column latest 10 full HTML, Zhihu Daily).
5. douyin: v.douyin.com 302 expansion + optional yt-dlp probe (hot lists in hot.py).
6. xiaohongshu: Unified Xiaohongshu / RedNote — xhslink 302 + Mobile UA __INITIAL_STATE__
   (with fresh xsec_token), plus rednote.com /en/user/profile (32 notes) and /en 12 channels.
7. wechat_channels: Official anonymous finder-preview/api/feed/get_feed_info (never touches WeChat UI).
8. kuaishou: H5 ugH5App/photo/simple/info pure JSON + PC /short-video SSR + live.kuaishou.com SSR
   + GraphQL brilliantData collection.
"""

from __future__ import annotations

from contextlib import suppress
import hashlib
from html.parser import HTMLParser
import json
import re
import time
import unicodedata
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from ...core.interface import NormalizedItem
from ...core.normalize import clean_text, extract_metrics, normalize_timestamp
from .discovery import GLOBAL_PACER, PublicSourceError, channels_share_id, is_deep_platform_content_url, public_transport
from .enrichment import OPTIONAL_ERRORS, _caption_text
from .free_state import retry_after
from .http_utils import (
    DEFAULT_UA,
    MOBILE_UA,
    CmdRunner,
    HttpTransport,
    deep_find_dicts,
    default_cmd_runner,
    default_http_transport,
    extract_assigned_json,
    extract_script_by_id,
    run_ytdlp_json,
    strip_html,
)


# =====================================================================
# 1. BILIBILI
# =====================================================================

_WBI_MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]

_BILI_HEADERS = {"Referer": "https://www.bilibili.com/", "Accept": "application/json"}


def _bili_wbi_sign(params: Dict[str, Any], img_key: str, sub_key: str) -> Dict[str, str]:
    orig = img_key + sub_key
    mixin_key = "".join(orig[i] for i in _WBI_MIXIN_KEY_ENC_TAB if i < len(orig))[:32]
    signed: Dict[str, str] = {
        k: re.sub(r"[!'()*]", "", str(v))
        for k, v in params.items()
        if v is not None
    }
    signed["wts"] = str(int(time.time()))
    query = urllib.parse.urlencode(sorted(signed.items()))
    signed["w_rid"] = hashlib.md5((query + mixin_key).encode("utf-8")).hexdigest()
    return signed


def _bili_anon_ctx(transport: HttpTransport) -> Tuple[str, str, str, str]:
    """Fetch anonymous buvid3 + buvid4 + WBI img/sub keys (zero login)."""
    buvid3 = ""
    buvid4 = ""
    img_key = ""
    sub_key = ""
    spi = transport("GET", "https://api.bilibili.com/x/frontend/finger/spi", _BILI_HEADERS, None, 10.0, True)
    if spi.status == 200:
        try:
            sdata = spi.json().get("data") or {}
            buvid3 = str(sdata.get("b_3") or "")
            buvid4 = str(sdata.get("b_4") or "")
        except ValueError:
            pass
    nav = transport("GET", "https://api.bilibili.com/x/web-interface/nav", _BILI_HEADERS, None, 10.0, True)
    if nav.status == 200:
        try:
            wbi = ((nav.json().get("data") or {}).get("wbi_img")) or {}
            img_url = str(wbi.get("img_url") or "")
            sub_url = str(wbi.get("sub_url") or "")
            img_key = img_url.rsplit("/", 1)[-1].split(".")[0] if img_url else ""
            sub_key = sub_url.rsplit("/", 1)[-1].split(".")[0] if sub_url else ""
        except ValueError:
            pass
    return buvid3, buvid4, img_key, sub_key


def _bili_extract_bvid_or_aid(url_or_id: str, transport: HttpTransport) -> Tuple[Optional[str], Optional[int]]:
    raw = url_or_id.strip()
    if "b23.tv" in raw.lower():
        r = transport("GET", raw, {"User-Agent": DEFAULT_UA}, None, 10.0, False)
        loc = r.headers.get("location")
        if loc:
            raw = loc
    m_bv = re.search(r"(BV[0-9A-Za-z]{10})", raw)
    if m_bv:
        return m_bv.group(1), None
    m_av = re.search(r"(?:av|aid=)(\d+)", raw, re.IGNORECASE)
    if m_av:
        return None, int(m_av.group(1))
    return None, None


def bilibili_search(
    query: str,
    *,
    search_type: str = "video",
    limit: int = 20,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    buvid3, buvid4, img_key, sub_key = _bili_anon_ctx(transport)
    headers = {"Referer": "https://search.bilibili.com/", "Origin": "https://search.bilibili.com", "Accept": "application/json"}
    cookie_parts = [p for p in (f"buvid3={buvid3}" if buvid3 else "", f"buvid4={buvid4}" if buvid4 else "") if p]
    if cookie_parts:
        headers["Cookie"] = "; ".join(cookie_parts)

    base_params: Dict[str, Any] = {
        "search_type": search_type,
        "keyword": query,
        "page": 1,
        "page_size": min(limit, 50),
    }
    # Primary: non-WBI search/type with anonymous buvid3+buvid4 (avoids v_voucher stub on some IPs);
    # Fallback: WBI-signed wbi/search/type
    payload: Dict[str, Any] = {}
    backend = "bilibili_search_type"
    candidates = [
        ("bilibili_search_type", "https://api.bilibili.com/x/web-interface/search/type?" + urllib.parse.urlencode(base_params)),
    ]
    wbi_params = _bili_wbi_sign(base_params, img_key, sub_key) if (img_key and sub_key) else base_params
    candidates.append(
        ("bilibili_wbi_search_type", "https://api.bilibili.com/x/web-interface/wbi/search/type?" + urllib.parse.urlencode(wbi_params))
    )

    last_err = "no response"
    rows: List[Dict[str, Any]] = []
    for cand_backend, url in candidates:
        resp = transport("GET", url, headers, None, 15.0, True)
        if resp.status != 200:
            last_err = f"HTTP {resp.status}"
            continue
        try:
            cand_payload = resp.json()
        except ValueError:
            last_err = "invalid JSON"
            continue
        if cand_payload.get("code") != 0:
            last_err = f"code={cand_payload.get('code')}: {cand_payload.get('message')}"
            continue
        data = cand_payload.get("data") or {}
        if data.get("v_voucher") and not data.get("result"):
            last_err = "v_voucher soft block"
            continue
        payload = cand_payload
        backend = cand_backend
        rows = data.get("result") or []
        break
    if not payload:
        raise RuntimeError(f"Bilibili search/type failed ({last_err})")
    items: List[NormalizedItem] = []
    for row in rows[:limit]:
        if search_type == "bili_user":
            mid = row.get("mid")
            metrics, approx, missing = extract_metrics(
                {"followers": row.get("fans"), "posts": row.get("videos")}
            )
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="bilibili",
                    item_type="profile",
                    canonical_url=f"https://space.bilibili.com/{mid}" if mid else None,
                    item_id=str(mid or ""),
                    title=clean_text(row.get("uname")),
                    text=clean_text(row.get("usign")),
                    author_name=clean_text(row.get("uname")),
                    author_id=str(mid) if mid is not None else None,
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            )
            continue
        bvid = str(row.get("bvid") or "")
        metrics, approx, missing = extract_metrics(
            {
                "views": row.get("play"),
                "likes": row.get("like"),
                "comments": row.get("review"),
                "bookmarks": row.get("favorites"),
            }
        )
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="bilibili",
                item_type="search_hit",
                canonical_url=f"https://www.bilibili.com/video/{bvid}/" if bvid else clean_text(row.get("arcurl")),
                item_id=bvid or str(row.get("aid") or ""),
                title=clean_text(strip_html(row.get("title"))),
                text=clean_text(row.get("description"), max_chars=400),
                author_name=clean_text(row.get("author")),
                author_id=str(row.get("mid")) if row.get("mid") is not None else None,
                published_at=normalize_timestamp(row.get("pubdate")),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
                extra={"duration": row.get("duration"), "danmaku": row.get("video_review")},
            )
        )
    return items, payload, {"backend": backend, "search_type": search_type}


def _bili_pick_stable_media_url(streams: List[Dict[str, Any]]) -> Optional[str]:
    """Pick highest-bandwidth stream while filtering out unstable PCDN hosts when possible."""
    candidates: List[Tuple[int, int, str]] = []
    for st in streams:
        if not isinstance(st, dict):
            continue
        urls = [st.get("baseUrl") or st.get("base_url") or st.get("url")]
        bks = st.get("backupUrl") or st.get("backup_url") or []
        if isinstance(bks, list):
            urls.extend(bks)
        bw = int(st.get("bandwidth") or 0)
        for u in urls:
            if not u or not isinstance(u, str):
                continue
            is_pcdn = 1 if any(h in u for h in ("mcdn.bilivideo", "szbdyd.com", ".pcdn.")) else 0
            candidates.append((is_pcdn, -bw, u))
    if not candidates:
        return None
    candidates.sort()
    return candidates[0][2]


def bilibili_post(
    url_or_id: str,
    *,
    include_transcript: bool = False,
    include_media: bool = False,
    transport: HttpTransport = default_http_transport,
    source: str = "detail",
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    bvid, aid = _bili_extract_bvid_or_aid(url_or_id, transport)
    if not bvid and not aid:
        raise ValueError(f"Could not parse Bilibili BV/AV ID from {url_or_id!r}")
    qs = f"bvid={bvid}" if bvid else f"aid={aid}"
    if source == "uapi":
        from .public_data import load, require
        require(bvid and re.fullmatch(r"BV[A-Za-z0-9]{10}", bvid), "invalid_target")
        info = load(transport, "https://uapis.cn/api/v1/social/bilibili/videoinfo", {"bvid": bvid})
        require(info.get("bvid") == bvid and info.get("title"))
        # Ignore all third-party media, caption and redirect URLs.
        view = {k: info[k] for k in ("bvid", "aid", "title", "desc", "owner", "stat", "pubdate", "duration") if k in info}
        return _bili_view(url_or_id, {"data": {"View": view}}, bvid, aid, False, False, transport, source)
    path = "view" if source == "bili-basic" else "view/detail"
    resp = transport("GET", f"https://api.bilibili.com/x/web-interface/{path}?{qs}", _BILI_HEADERS, None, 15.0, True)
    if resp.status == 429:
        raise PublicSourceError("public_read_limited", "Bilibili detail rate limited.", delay=retry_after(resp.headers))
    if resp.status != 200:
        raise RuntimeError(f"Bilibili view/detail returned HTTP {resp.status}")
    payload = resp.json()
    if payload.get("code") in {-412, -352, -509}:
        raise PublicSourceError("public_read_limited", "Bilibili detail rate limited.")
    if payload.get("code") != 0:
        raise RuntimeError("Bilibili video details unavailable.")
    if source == "bili-basic":
        payload = {"data": {"View": payload.get("data")}}
    return _bili_view(url_or_id, payload, bvid, aid, include_transcript, include_media, transport, source)


def _bili_view(url_or_id: str, payload: dict, bvid: Optional[str], aid: Optional[int],
               include_transcript: bool, include_media: bool, transport: HttpTransport,
               source: str) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    data = payload.get("data") or {}
    view = data.get("View") or {}
    if not view or not clean_text(view.get("title") or view.get("desc")):
        raise PublicSourceError("public_parse_failed", "Bilibili provided no video metadata.")
    if ((bvid and view.get("bvid") != bvid) or (aid and str(view.get("aid")) != str(aid))):
        raise PublicSourceError("public_identity_mismatch", "Bilibili returned a different video.")
    stat = view.get("stat") or {}
    owner = view.get("owner") or {}
    tags = [t.get("tag_name") for t in (data.get("Tags") or []) if isinstance(t, dict) and t.get("tag_name")]
    metrics, approx, missing = extract_metrics(
        {
            "views": stat.get("view"),
            "likes": stat.get("like"),
            "comments": stat.get("reply"),
            "shares": stat.get("share"),
            "bookmarks": stat.get("favorite"),
        }
    )
    resolved_bv = str(view.get("bvid") or bvid or "")
    resolved_aid = view.get("aid") or aid
    cid = view.get("cid")

    transcript: Optional[str] = None
    subtitle_langs: List[str] = []
    # Inline CC subtitle metadata from View.subtitle.list or /x/player/v2
    with suppress(*OPTIONAL_ERRORS):
        sub_list = ((view.get("subtitle") or {}).get("list")) or []
        if include_transcript and resolved_aid and cid:
            if not sub_list:
                p2 = transport(
                    "GET",
                    f"https://api.bilibili.com/x/player/v2?aid={resolved_aid}&cid={cid}",
                    _BILI_HEADERS,
                    None,
                    10.0,
                    True,
                )
                if p2.status == 200:
                    try:
                        sub_list = (((p2.json().get("data") or {}).get("subtitle")) or {}).get("subtitles") or []
                    except ValueError:
                        sub_list = []
            for sub in sub_list:
                if not isinstance(sub, dict):
                    continue
                if sub.get("lan_doc") or sub.get("lan"):
                    subtitle_langs.append(str(sub.get("lan_doc") or sub.get("lan")))
                s_url = str(sub.get("subtitle_url") or "")
                if s_url and not transcript:
                    if s_url.startswith("//"):
                        s_url = "https:" + s_url
                    sr = transport("GET", s_url, _BILI_HEADERS, None, 10.0, True)
                    if sr.status == 200:
                        try:
                            body_rows = sr.json().get("body") or []
                            lines = [str(r.get("content") or "").strip() for r in body_rows if isinstance(r, dict) and r.get("content")]
                            transcript = clean_text(" ".join(lines))
                        except ValueError:
                            pass

    audio_url: Optional[str] = None
    video_url: Optional[str] = None
    with suppress(*OPTIONAL_ERRORS):
        if (include_media or include_transcript) and resolved_bv and cid:
            pu = transport(
                "GET",
                f"https://api.bilibili.com/x/player/playurl?bvid={resolved_bv}&cid={cid}&fnval=16",
                _BILI_HEADERS,
                None,
                10.0,
                True,
            )
            if pu.status == 200:
                try:
                    pdata = pu.json().get("data") or {}
                    dash = pdata.get("dash") or {}
                    audio_url = _bili_pick_stable_media_url(dash.get("audio") or [])
                    video_url = _bili_pick_stable_media_url(dash.get("video") or [])
                    if not video_url:
                        durl = pdata.get("durl") or []
                        if durl and isinstance(durl[0], dict):
                            video_url = durl[0].get("url")
                except ValueError:
                    pass

    extra_info: Dict[str, Any] = {
        "aid": resolved_aid,
        "cid": cid,
        "duration": view.get("duration"),
        "danmaku": stat.get("danmaku"),
        "coin": stat.get("coin"),
        "tags": tags[:15],
        "related_count": len(data.get("Related") or []),
    }
    if audio_url:
        extra_info["audio_url"] = audio_url
    if video_url:
        extra_info["video_url"] = video_url
    if subtitle_langs:
        extra_info["subtitle_tracks"] = subtitle_langs

    item = NormalizedItem(
        source_domain="social",
        provider_id="social_free",
        platform="bilibili",
        item_type="post",
        canonical_url=f"https://www.bilibili.com/video/{resolved_bv}/" if resolved_bv else url_or_id,
        item_id=resolved_bv or str(resolved_aid or ""),
        title=clean_text(view.get("title")),
        text=clean_text(view.get("desc")),
        transcript=transcript,
        author_name=clean_text(owner.get("name")),
        author_id=str(owner.get("mid")) if owner.get("mid") is not None else None,
        published_at=normalize_timestamp(view.get("pubdate")),
        metrics=metrics,
        approx_metrics=approx,
        missing_fields=missing,
        extra=extra_info,
    )
    return [item], payload, {"backend": "bilibili_view_detail" if source == "detail" else source}


def bilibili_comments(
    url_or_id: str,
    *,
    limit: int = 20,
    sort: str = "popular",
    include_replies: bool = False,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    bvid, aid = _bili_extract_bvid_or_aid(url_or_id, transport)
    if not aid:
        for source in ("detail", "bili-basic"):
            try:
                posts, _, _ = bilibili_post(url_or_id, transport=transport, source=source)
                aid = posts[0].extra.get("aid") if posts else None
                if aid:
                    break
            except OPTIONAL_ERRORS as exc:
                if source == "bili-basic" or (isinstance(exc, PublicSourceError)
                                               and exc.code != "public_parse_failed"):
                    raise
    if not re.fullmatch(r"[1-9][0-9]{0,19}", str(aid)):
        raise PublicSourceError("public_parse_failed", "Bilibili did not supply a video ID.")
    mode = 3 if sort == "popular" else 2
    url = f"https://api.bilibili.com/x/v2/reply/main?type=1&oid={aid}&mode={mode}&next=0&ps={min(limit, 30)}"
    resp = transport("GET", url, _BILI_HEADERS, None, 15.0, True)
    if resp.status == 429:
        raise PublicSourceError("public_read_limited", "Bilibili rate limited.", delay=retry_after(resp.headers))
    if resp.status != 200:
        raise RuntimeError(f"Bilibili reply/main returned HTTP {resp.status}")
    payload = resp.json()
    if payload.get("code") in {-352, -412, -509}:
        raise PublicSourceError("public_read_limited", "Bilibili rate limited.")
    if payload.get("code") != 0:
        raise PublicSourceError("public_search_unavailable", "Bilibili comments are unavailable.")
    replies = (payload.get("data") or {}).get("replies") or []
    from .public_data import load, require
    from .quality import visible_body
    items: List[NormalizedItem] = []
    seen = set()
    warnings: List[str] = []
    batches = 0

    def add(rep: dict, root: str = "") -> bool:
        if not isinstance(rep, dict) or len(items) >= limit:
            return False
        key = str(rep.get("rpid_str") or rep.get("rpid") or "")
        if not key or key in seen or str(rep.get("oid", "" if root else aid)) != str(aid):
            return False
        if root and (str(rep.get("root_str") or rep.get("root")) != root or not key.isdigit()):
            return False
        if not root and str(rep.get("root") or "0") != "0":
            return False
        text = visible_body((rep.get("content") or {}).get("message"))
        if not text:
            return False
        seen.add(key)
        member = rep.get("member") or {}
        metrics, approx, missing = extract_metrics({"likes": rep.get("like"), "comments": rep.get("rcount")})
        attrs: Dict[str, Any] = {}
        if root:
            attrs = {"root_id": root, "parent_id": str(rep.get("parent_str") or rep.get("parent") or root),
                     "content_scope": "reply", "public_source": "bili-replies"}
        elif rep.get("replies"):
            attrs["sub_replies"] = [
                {"author": (s.get("member") or {}).get("uname"), "text": clean_text(
                    (s.get("content") or {}).get("message"), max_chars=240), "likes": s.get("like")}
                for s in rep["replies"][:3] if isinstance(s, dict) and str(s.get("root", key)) == key
                and str(s.get("oid", aid)) == str(aid)]
        items.append(NormalizedItem(
            "social", "social_free", "bilibili", "comment", url_or_id, item_id=key, text=text,
            author_name=clean_text(member.get("uname")),
            author_id=str(member["mid"]) if member.get("mid") is not None else None,
            published_at=normalize_timestamp(rep.get("ctime")), metrics=metrics,
            approx_metrics=approx, missing_fields=missing, extra=attrs))
        return True

    for rep in replies:
        if len(items) >= limit:
            break
        if not add(rep) or not include_replies or len(items) >= limit or batches >= 3:
            continue
        key = items[-1].item_id or ""
        if not key.isdigit() or str(rep.get("oid")) != str(aid) or not rep.get("rcount"):
            continue
        batches += 1
        try:
            children = load(transport, "https://api.bilibili.com/x/v2/reply/reply",
                            {"type": 1, "oid": aid, "root": key, "pn": 1, "ps": 10}, headers=_BILI_HEADERS)
            require(children.get("code") == 0, "public_parse_failed")
            for child in (children.get("data") or {}).get("replies") or []:
                add(child, key)
        except OPTIONAL_ERRORS as exc:
            warnings.append("replies_unavailable")
            if isinstance(exc, PublicSourceError) and exc.code in {"public_read_limited", "public_access_required"}:
                warnings.append(exc.code)
                batches = 3
    if include_replies and not any(i.extra.get("root_id") for i in items):
        warnings.append("replies_unavailable")
    return items, payload, {"backend": "bilibili_non_wbi_reply_main", "aid": aid, "warnings": warnings}


def _first_not_none(*vals: Any) -> Any:
    for v in vals:
        if v is not None:
            return v
    return None


def _bili_upload(row: Dict[str, Any], mid: str, name: Optional[str] = None) -> NormalizedItem:
    bvid = str(row.get("bvid") or "")
    stats = row.get("stat") or {}
    metrics, approx, missing = extract_metrics({
        "views": row.get("play", stats.get("view")), "comments": row.get("comment", stats.get("reply")),
        "likes": stats.get("like"),
    })
    return NormalizedItem(
        "social", "social_free", "bilibili", "post",
        f"https://www.bilibili.com/video/{bvid}/" if bvid else None,
        item_id=bvid or str(row.get("aid") or ""), title=clean_text(row.get("title")),
        text=clean_text(row.get("description"), max_chars=300), author_name=name, author_id=mid,
        published_at=normalize_timestamp(row.get("created") or row.get("pubdate")),
        metrics=metrics, approx_metrics=approx, missing_fields=missing, extra={"length": row.get("length")},
    )


def _season_preview(mid: str, season_id: str, limit: int, transport: HttpTransport) -> List[NormalizedItem]:
    posts: Dict[str, NormalizedItem] = {}
    size = 15
    for page in range(1, 6):
        url = (f"https://api.bilibili.com/x/polymer/web-space/seasons_series_list?mid={mid}"
               f"&page_num={page}&page_size={size}")
        try:
            resp = transport("GET", url, {**_BILI_HEADERS, "Referer": f"https://space.bilibili.com/{mid}"}, None, 10.0, True)
            if resp.status != 200:
                break
            data = ((resp.json().get("data") or {}).get("items_lists")) or {}
            seasons = data.get("seasons_list") or []
            for season in seasons:
                if season_id and str((season.get("meta") or {}).get("season_id")) != season_id:
                    continue
                for row in season.get("archives") or []:
                    item = _bili_upload(row, mid)
                    if item.item_id:
                        item.extra["content_scope"] = "season_preview"
                        posts[item.item_id] = item
                    if len(posts) >= limit:
                        return list(posts.values())
                if season_id:
                    return list(posts.values())
            if not seasons or page * size >= int((data.get("page") or {}).get("total") or 0):
                break
        except OPTIONAL_ERRORS:
            break
    return list(posts.values())


def bilibili_collection(
    target: str, *, limit: int = 20, transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    parsed = urllib.parse.urlparse(target)
    match = re.fullmatch(r"/(\d+)/lists/(\d+)/?", parsed.path)
    if not match:
        if not re.fullmatch(r"(?:https?://space\.bilibili\.com/)?\d+/?", target):
            raise ValueError("Expected a Bilibili creator ID or a public season URL.")
        items, raw, meta = bilibili_profile(target, include_posts=True, limit=limit, transport=transport)
        return [item for item in items if item.item_type == "post"][:limit], raw, meta
    if urllib.parse.parse_qs(parsed.query).get("type", ["season"])[0] != "season":
        raise ValueError("Only Bilibili season lists are supported.")
    mid, season_id = match.groups()
    posts: Dict[str, NormalizedItem] = {}
    warnings = []
    for page in range(1, (limit + 29) // 30 + 1):
        query = urllib.parse.urlencode({"mid": mid, "season_id": season_id, "page_num": page, "page_size": 30})
        url = "https://api.bilibili.com/x/polymer/web-space/seasons_archives_list?" + query
        try:
            resp = transport("GET", url, {**_BILI_HEADERS, "Referer": target}, None, 12.0, True)
            payload = resp.json() if resp.status == 200 else {}
            if payload.get("code") != 0:
                raise RuntimeError("Bilibili season contents unavailable.")
            data = payload.get("data") or {}
            if str((data.get("meta") or {}).get("season_id", season_id)) != season_id:
                raise RuntimeError("Bilibili returned a different season.")
            start = len(posts)
            for row in data.get("archives") or []:
                item = _bili_upload(row, mid)
                if item.item_id:
                    posts[item.item_id] = item
                if len(posts) >= limit:
                    break
            total = (data.get("page") or {}).get("total")
            if len(posts) >= limit or (total is not None and len(posts) >= int(total)):
                break
            if len(posts) == start:
                if posts and total:
                    warnings.append("incomplete_collection")
                break
        except (OSError, ValueError, TypeError, RuntimeError):
            if not posts:
                preview = _season_preview(mid, season_id, limit, transport)
                if not preview:
                    raise
                return preview, {}, {"backend": "bilibili_season_preview", "warnings": ["season_preview_only"]}
            warnings.append("incomplete_collection")
            break
    return list(posts.values()), {"season_id": season_id}, {"backend": "bilibili_season", "warnings": warnings}


def bilibili_profile(
    target: str,
    *,
    include_posts: bool = True,
    limit: int = 20,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    m = re.fullmatch(r"(?:https?://space\.bilibili\.com/)?([1-9][0-9]*)/?(?:[?#].*)?", target)
    if not m:
        raise ValueError("Bilibili profile requires a positive numeric UID or a space.bilibili.com profile link.")
    mid = m.group(1)
    resp = transport(
        "GET",
        f"https://api.bilibili.com/x/web-interface/card?mid={mid}&photo=false",
        _BILI_HEADERS,
        None,
        15.0,
        True,
    )
    if resp.status != 200:
        raise RuntimeError(f"Bilibili card returned HTTP {resp.status}")
    payload = resp.json()
    if payload.get("code") != 0:
        raise RuntimeError(f"Bilibili card error code={payload.get('code')}: {payload.get('message')}")
    data = payload.get("data") or {}
    card = data.get("card") or {}
    if not card or (card.get("mid") is not None and str(card["mid"]) != mid):
        raise RuntimeError("Bilibili did not return the requested profile.")
    metrics, approx, missing = extract_metrics(
        {
            "followers": _first_not_none(data.get("follower"), card.get("fans")),
            "following": card.get("attention"),
            "posts": data.get("archive_count"),
            "likes": data.get("like_num"),
        }
    )
    items: List[NormalizedItem] = [
        NormalizedItem(
            source_domain="social",
            provider_id="social_free",
            platform="bilibili",
            item_type="profile",
            canonical_url=f"https://space.bilibili.com/{mid}",
            item_id=mid,
            title=clean_text(card.get("name")),
            text=clean_text(card.get("sign")),
            author_name=clean_text(card.get("name")),
            author_id=mid,
            metrics=metrics,
            approx_metrics=approx,
            missing_fields=missing,
            extra={"official_title": clean_text((card.get("Official") or {}).get("title"))},
        )
    ]
    # Preserve creator metadata if recent uploads are unavailable.
    if not include_posts:
        return items, payload, {"backend": "bilibili_card"}
    uploads: Dict[str, NormalizedItem] = {}
    warnings = []
    if transport in (default_http_transport, public_transport):
        try:
            buvid3, buvid4, img_key, sub_key = _bili_anon_ctx(transport)
            sp_headers = {"User-Agent": DEFAULT_UA, "Referer": f"https://space.bilibili.com/{mid}"}
            ck = "; ".join([p for p in (f"buvid3={buvid3}" if buvid3 else "", f"buvid4={buvid4}" if buvid4 else "") if p])
            if ck:
                sp_headers["Cookie"] = ck
            sp_page = transport("GET", f"https://space.bilibili.com/{mid}", sp_headers, None, 10.0, True)
            m_webid = re.search(r'"access_id"\s*:\s*"([^"]+)"', urllib.parse.unquote(sp_page.text()))
            if img_key and sub_key:
                arc_params: Dict[str, Any] = {"mid": mid, "ps": min(limit, 30), "pn": 1, "order": "pubdate"}
                if m_webid:
                    arc_params["w_webid"] = m_webid.group(1)
                for page in range(1, (limit + 29) // 30 + 1):
                    arc_params["pn"] = page
                    signed_arc = _bili_wbi_sign(arc_params, img_key, sub_key)
                    arc_url = "https://api.bilibili.com/x/space/wbi/arc/search?" + urllib.parse.urlencode(signed_arc)
                    arc_resp = transport("GET", arc_url, {**sp_headers, "Accept": "application/json"}, None, 10.0, True)
                    arc = arc_resp.json() if arc_resp.status == 200 else {}
                    if arc.get("code") != 0:
                        raise RuntimeError("Bilibili public creator uploads unavailable.")
                    part = arc.get("data") or {}
                    vlist = (part.get("list") or {}).get("vlist") or []
                    before = len(uploads)
                    for row in vlist:
                        item = _bili_upload(row, mid, clean_text(card.get("name")))
                        if item.item_id:
                            uploads[item.item_id] = item
                        if len(uploads) >= limit:
                            break
                    if len(uploads) >= limit or len(vlist) < arc_params["ps"]:
                        break
                    if len(uploads) == before:
                        warnings.append("incomplete_collection")
                        break
        except OPTIONAL_ERRORS:
            if uploads:
                warnings.append("incomplete_collection")
    if uploads:
        items.extend(uploads.values())
    else:
        try:
            preview = _season_preview(mid, "", limit, transport)
            for item in preview:
                item.author_name = clean_text(card.get("name"))
            items.extend(preview)
            if preview:
                warnings.append("season_preview_only")
        except OPTIONAL_ERRORS:
            warnings.append("recent_posts_unavailable")
    return items, payload, {"backend": "bilibili_card", "warnings": warnings}


# =====================================================================
# 2. WEIBO
# =====================================================================

_BASE62_ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"


def weibo_bid_to_mid(bid: str) -> str:
    """Offline conversion of Weibo Base62 bid (e.g. 'P1abc2def') to decimal mid."""
    chunks: List[str] = []
    i = len(bid)
    while i > 0:
        start = max(0, i - 4)
        part = bid[start:i]
        val = 0
        for ch in part:
            idx = _BASE62_ALPHABET.find(ch)
            if idx < 0:
                return bid
            val = val * 62 + idx
        s = str(val)
        chunks.append(s.zfill(7) if start > 0 else s)
        i = start
    return "".join(reversed(chunks))


def _weibo_visitor_cookie(transport: HttpTransport) -> str:
    """Obtain an ephemeral in-memory Weibo visitor SUB cookie (no user account, never persisted)."""
    body = urllib.parse.urlencode(
        {"cb": "visitor_gray_callback", "fp": '{"os":"2","browser":"Chrome131,0,0,0","fonts":"undefined","screenInfo":"1440*900*24","plugins":""}'}
    ).encode("utf-8")
    r1 = transport(
        "POST",
        "https://visitor.passport.weibo.cn/visitor/genvisitor2",
        {"Content-Type": "application/x-www-form-urlencoded", "Referer": "https://passport.weibo.com/"},
        body,
        10.0,
        True,
    )
    if r1.status != 200:
        return ""
    m = re.search(r'"tid"\s*:\s*"([^"]+)"', r1.text())
    if not m:
        return ""
    tid = m.group(1)
    inc_url = (
        "https://passport.weibo.com/visitor/visitor?a=incarnate&t="
        + urllib.parse.quote(tid)
        + "&w=2&c=095&gc=&cb=cross_domain&from=weibo&_rand=0.123456"
    )
    r2 = transport("GET", inc_url, {"Referer": "https://passport.weibo.com/"}, None, 10.0, True)
    m_sub = re.search(r'"sub"\s*:\s*"([^"]+)"', r2.text())
    m_subp = re.search(r'"subp"\s*:\s*"([^"]+)"', r2.text())
    if not m_sub:
        return ""
    parts = [f"SUB={m_sub.group(1)}"]
    if m_subp:
        parts.append(f"SUBP={m_subp.group(1)}")
    return "; ".join(parts)


def _weibo_parse_id(url_or_id: str) -> str:
    raw = url_or_id.strip()
    if raw.startswith(("http://", "https://")):
        parsed = urllib.parse.urlsplit(raw)
        match = re.fullmatch(r"/(?:(?:2/)?detail|status|\d+)/([0-9a-zA-Z]+)/?", parsed.path)
        if match:
            raw = match.group(1)
        else:
            ids = urllib.parse.parse_qs(parsed.query).get("layerid", [])
            if len(ids) == 1 and ids[0].isdigit():
                raw = ids[0]
    if re.fullmatch(r"[0-9]{1,24}", raw):
        return raw
    if re.fullmatch(r"[0-9A-Za-z]{7,14}", raw) and raw.lower() not in {"profile", "detail", "status"}:
        return weibo_bid_to_mid(raw)
    raise PublicSourceError("invalid_target", "Expected a Weibo post ID or detail link.")


def _weibo_json(resp: Any) -> Dict[str, Any]:
    if (resp.status in {401, 403} or urllib.parse.urlsplit(resp.url).hostname in
            {"passport.weibo.com", "passport.weibo.cn", "login.sina.com.cn"} or
            re.search(r"<title[^>]*>\s*(?:登录|微博登录|sign in)", resp.text()[:4096], re.I)):
        raise PublicSourceError("public_login_required", "Weibo requires sign-in for this public request.")
    if resp.status == 429:
        raise PublicSourceError("public_read_limited", "Weibo public requests are rate limited.", delay=retry_after(resp.headers))
    if resp.status != 200:
        raise PublicSourceError("public_search_unavailable", f"Weibo returned HTTP {resp.status}.")
    try:
        payload = resp.json()
    except ValueError:
        payload = None
    if not isinstance(payload, dict) or payload.get("ok") in {0, "0"}:
        raise PublicSourceError("public_parse_failed", "Weibo returned no usable data.")
    if payload.get("ok") in {-100, "-100"}:
        raise PublicSourceError("public_login_required", "Weibo requires sign-in for this public request.")
    return payload


def weibo_search(
    query: str,
    *,
    limit: int = 20,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    cookie = _weibo_visitor_cookie(transport)
    cid = urllib.parse.quote(f"100103type=1&q={query}")
    url = f"https://m.weibo.cn/api/container/getIndex?containerid={cid}&page_type=searchall&page=1"
    headers = {"User-Agent": MOBILE_UA, "Referer": "https://m.weibo.cn/", "Accept": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    resp = transport("GET", url, headers, None, 15.0, True)
    payload = _weibo_json(resp)
    if not isinstance(payload.get("data"), dict) or not isinstance(payload["data"].get("cards"), list):
        raise PublicSourceError("public_parse_failed", "Weibo returned no cards list.")
    cards = payload["data"]["cards"]
    items: List[NormalizedItem] = []
    for card in cards:
        group = card.get("card_group") if isinstance(card.get("card_group"), list) else [card]
        for entry in group:
            mblog = entry.get("mblog")
            if not isinstance(mblog, dict):
                continue
            mid = str(mblog.get("id") or mblog.get("mid") or "")
            user = mblog.get("user") or {}
            metrics, approx, missing = extract_metrics(
                {
                    "likes": mblog.get("attitudes_count"),
                    "comments": mblog.get("comments_count"),
                    "shares": mblog.get("reposts_count"),
                }
            )
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="weibo",
                    item_type="search_hit",
                    canonical_url=f"https://m.weibo.cn/detail/{mid}" if mid else None,
                    item_id=mid,
                    text=clean_text(strip_html(mblog.get("text"))),
                    author_name=clean_text(user.get("screen_name")),
                    author_id=str(user.get("id")) if user.get("id") is not None else None,
                    published_at=normalize_timestamp(mblog.get("created_at")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                    extra={"first_page_only": True},
                )
            )
            if len(items) >= limit:
                break
        if len(items) >= limit:
            break
    return items, payload, {"backend": "weibo_m_anonymous_search", "note": "Anonymous mode covers first page only"}


def weibo_post(
    url_or_id: str,
    *,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    mid = _weibo_parse_id(url_or_id)
    return _weibo_detail(url_or_id, mid, transport, _weibo_visitor_cookie(transport))


def _weibo_detail(url_or_id: str, mid: str, transport: HttpTransport, visitor: str
                  ) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    headers = {"Referer": "https://weibo.com/", "Accept": "application/json"}
    if visitor:
        headers["Cookie"] = visitor
    resp = transport("GET", f"https://weibo.com/ajax/statuses/show?id={urllib.parse.quote(mid)}", headers, None, 15.0, True)
    payload = _weibo_json(resp)
    real_mid = str(payload.get("idstr") or payload.get("id") or "")
    bid = str(payload.get("mblogid") or "")
    if not real_mid.isdigit():
        raise PublicSourceError("public_parse_failed", "No post identity in Weibo response.")
    if real_mid != mid and not (bid and bid.isalnum() and not bid.isdigit() and
                                urllib.parse.urlsplit(url_or_id).path.rstrip("/").split("/")[-1] == bid):
        raise PublicSourceError("public_identity_mismatch", "Weibo returned a different post.")
    named = re.fullmatch(r"/(\d{3,24})/[0-9A-Za-z]+/?", urllib.parse.urlsplit(url_or_id).path)
    author = payload.get("user") or {}
    returned_uid = str(author.get("idstr") or author.get("id") or "")
    if named and returned_uid and returned_uid != named[1]:
        raise PublicSourceError("public_identity_mismatch", "Weibo returned a different author.")
    text_raw = payload.get("text_raw") or strip_html(payload.get("text"))
    with suppress(*OPTIONAL_ERRORS):
        if payload.get("isLongText") and payload.get("mblogid"):
            lt = transport(
                "GET",
                f"https://weibo.com/ajax/statuses/longtext?id={urllib.parse.quote(str(payload['mblogid']))}",
                headers,
                None,
                10.0,
                True,
            )
            if lt.status == 200:
                try:
                    long_txt = ((lt.json().get("data") or {}).get("longTextContent"))
                    if long_txt:
                        text_raw = long_txt
                except ValueError:
                    pass
    user = payload.get("user") or {}
    metrics, approx, missing = extract_metrics(
        {
            "likes": payload.get("attitudes_count"),
            "comments": payload.get("comments_count"),
            "shares": payload.get("reposts_count"),
        }
    )
    # Step-2 Upgrade: extract HD watermark-free video URL, original 9-grid images, and LivePhoto .mov clips
    media_info = ((payload.get("page_info") or {}).get("media_info")) or {}
    video_url = (
        media_info.get("mp4_720p_mp4")
        or media_info.get("mp4_hd_url")
        or media_info.get("stream_url_hd")
        or media_info.get("stream_url")
    )
    pic_infos = payload.get("pic_infos") or {}
    image_urls: List[str] = []
    live_photo_urls: List[str] = []
    if isinstance(pic_infos, dict):
        for pinfo in pic_infos.values():
            if not isinstance(pinfo, dict):
                continue
            orig = ((pinfo.get("largest") or pinfo.get("original") or pinfo.get("mw2000")) or {}).get("url")
            if orig:
                image_urls.append(str(orig))
            if pinfo.get("video"):
                live_photo_urls.append(str(pinfo["video"]))

    if not clean_text(text_raw) and not (video_url or image_urls or live_photo_urls):
        raise PublicSourceError("public_parse_failed", "No visible content for this Weibo post.")
    extra_wb: Dict[str, Any] = {"region_name": payload.get("region_name"), "mblogid": payload.get("mblogid")}
    if video_url:
        extra_wb["video_url"] = video_url
    if image_urls:
        extra_wb["image_urls"] = image_urls
    if live_photo_urls:
        extra_wb["live_photo_urls"] = live_photo_urls

    item = NormalizedItem(
        source_domain="social",
        provider_id="social_free",
        platform="weibo",
        item_type="post",
        canonical_url=f"https://m.weibo.cn/detail/{real_mid}",
        item_id=real_mid,
        text=clean_text(text_raw),
        author_name=clean_text(user.get("screen_name")),
        author_id=str(user.get("id")) if user.get("id") is not None else None,
        published_at=normalize_timestamp(payload.get("created_at")),
        metrics=metrics,
        approx_metrics=approx,
        missing_fields=missing,
        extra=extra_wb,
    )
    return [item], payload, {"backend": "weibo_ajax_statuses_show"}


def weibo_comments(
    url_or_id: str,
    *,
    limit: int = 20,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    mid = _weibo_parse_id(url_or_id)
    cookie = _weibo_visitor_cookie(transport)
    headers = {"Referer": "https://weibo.com/", "Accept": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    url = f"https://weibo.com/ajax/statuses/buildComments?is_reload=1&id={urllib.parse.quote(mid)}&is_show_bulletin=2&count={min(limit, 20)}&fetch_level=0"
    resp = transport("GET", url, headers, None, 15.0, True)
    payload = _weibo_json(resp)
    rows = payload.get("data")
    if not isinstance(rows, list):
        raise PublicSourceError("public_parse_failed", "Weibo returned no comment list.")
    items: List[NormalizedItem] = []
    for row in rows[:limit]:
        user = row.get("user") or {}
        metrics, approx, missing = extract_metrics(
            {"likes": row.get("like_counts"), "comments": row.get("total_number")}
        )
        nested = [
            {
                "author": (c.get("user") or {}).get("screen_name"),
                "text": clean_text(c.get("text_raw") or strip_html(c.get("text")), max_chars=240),
            }
            for c in (row.get("comments") or [])[:3]
            if isinstance(c, dict)
        ]
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="weibo",
                item_type="comment",
                canonical_url=f"https://m.weibo.cn/detail/{mid}",
                item_id=str(row.get("idstr") or row.get("id") or ""),
                text=clean_text(row.get("text_raw") or strip_html(row.get("text"))),
                author_name=clean_text(user.get("screen_name")),
                author_id=str(user.get("id")) if user.get("id") is not None else None,
                published_at=normalize_timestamp(row.get("created_at")),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
                extra={"sub_replies": nested} if nested else {},
            )
        )
    return items, payload, {"backend": "weibo_ajax_buildComments"}


def weibo_photo_posts(uid: str, *, limit: int, transport: HttpTransport,
                       visitor: Optional[str] = None) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    """Bound the read count and verify each public post. A media wall is a subset of a timeline."""
    if not re.fullmatch(r"[0-9]{3,24}", uid):
        raise PublicSourceError("invalid_target", "Expected a numeric Weibo author.")
    if visitor is None:
        visitor = _weibo_visitor_cookie(transport)
    headers = {"Referer": "https://weibo.com/", "Accept": "application/json"}
    if visitor:
        headers["Cookie"] = visitor
    resp = transport("GET", f"https://weibo.com/ajax/profile/getImageWall?uid={uid}&sinceid=0",
                     headers, None, 12.0, False)
    entries = (_weibo_json(resp).get("data") or {}).get("list")
    if not isinstance(entries, list):
        raise PublicSourceError("public_parse_failed", "Invalid public media list.")
    mids = list(dict.fromkeys(str(row["mid"]) for row in entries if isinstance(row, dict)
                              and row.get("is_paid") in (False, 0, "0")
                              and re.fullmatch(r"[0-9]{12,24}", str(row.get("mid") or ""))))
    posts: List[NormalizedItem] = []
    warnings = ["photo_posts_only"]
    for mid in mids[:5]:
        GLOBAL_PACER.wait("weibo", enabled=transport in (default_http_transport, public_transport))
        try:
            result, _, _ = _weibo_detail(mid, mid, transport, visitor)
        except OPTIONAL_ERRORS as exc:
            if isinstance(exc, PublicSourceError) and exc.code in {"public_read_limited", "public_login_required"}:
                if not posts:
                    raise
                warnings.append(exc.code)
                break
            warnings.append("body_unavailable")
            continue
        post = result[0]
        if post.item_id != mid or post.author_id != uid:
            warnings.append("public_identity_mismatch")
            continue
        post.extra["content_scope"] = "photo_posts"
        posts.append(post)
        if len(posts) >= limit:
            break
    return posts, {"distinct_media_posts": len(mids)}, {"backend": "photo_posts", "warnings": warnings}


def weibo_nickname(value: str) -> bool:
    return not value.isdigit() and bool(re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9_·-]{2,30}", value))


def weibo_profile(
    target: str,
    *,
    by_name: bool = False,
    include_posts: bool = False,
    limit: int = 5,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    m = re.fullmatch(r"(?:https?://(?:www\.|m\.)?weibo\.(?:cn|com)/)?(?:u/)?([0-9]{3,24})/?", target)
    uid = m[1] if m else ""
    handle = ""
    if by_name:
        if not weibo_nickname(target):
            raise PublicSourceError("invalid_target", "Expected a single public Weibo nickname.")
        param = "screen_name=" + urllib.parse.quote(target, safe="")
    elif uid:
        param = "uid=" + uid
    else:
        url = target if target.startswith(("https://", "http://")) else "https://weibo.com/" + target.lstrip("@")
        if not is_deep_platform_content_url(url, "weibo", "user"):
            raise PublicSourceError("invalid_target", "Expected a public Weibo UID or custom profile link.")
        handle = urllib.parse.urlsplit(url).path.strip("/")
        param = "custom=" + urllib.parse.quote(handle)
    cookie = _weibo_visitor_cookie(transport)
    headers = {"Referer": "https://weibo.com/", "Accept": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    resp = transport("GET", f"https://weibo.com/ajax/profile/info?{param}", headers, None, 15.0, True)
    payload = _weibo_json(resp)
    data = payload.get("data")
    user = data.get("user") if isinstance(data, dict) else None
    if not isinstance(user, dict) or not user:
        raise PublicSourceError("public_parse_failed", "No public Weibo account data.")
    returned = str(user.get("idstr") or user.get("id") or "")
    ids = [user[key] for key in ("id", "idstr", "uid") if user.get(key) is not None]
    profile_url = user.get("profile_url")
    if isinstance(profile_url, str):
        url_uid = re.fullmatch(r"(?:(?:https?:)?//(?:www\.|m\.)?weibo\.(?:cn|com))?/?u/([0-9]+)/?(?:[?#].*)?",
                               profile_url.strip())
        if url_uid:
            ids.append(url_uid[1])
    name = user.get("screen_name")
    if not isinstance(name, str) or not name.strip():
        raise PublicSourceError("public_parse_failed", "No public Weibo profile name.")
    if (not re.fullmatch(r"[1-9][0-9]{2,23}", returned)
            or any(type(value) not in (str, int) or str(value) != returned for value in ids)
            or (uid and uid != returned) or (by_name and name != target)
            or (handle and str(user.get("domain") or "").casefold() != handle.casefold())):
        raise PublicSourceError("public_identity_mismatch", "Weibo name or UID does not match.")
    uid = returned
    metrics, approx, missing = extract_metrics(
        {
            "followers": user.get("followers_count"),
            "following": user.get("friends_count"),
            "posts": user.get("statuses_count"),
        }
    )
    item = NormalizedItem(
        source_domain="social",
        provider_id="social_free",
        platform="weibo",
        item_type="profile",
        canonical_url=f"https://weibo.com/u/{uid}",
        item_id=uid,
        title=clean_text(user.get("screen_name")),
        text=clean_text(user.get("description")),
        author_name=clean_text(user.get("screen_name")),
        author_id=uid,
        author_handle=clean_text(user.get("domain")),
        metrics=metrics,
        approx_metrics=approx,
        missing_fields=missing,
        extra={
            "verified": user.get("verified"),
            "verified_reason": clean_text(user.get("verified_reason")),
            "location": user.get("location"),
        },
    )
    if include_posts and returned and item.metrics.get("posts") != 0:
        try:
            posts, _, meta = weibo_photo_posts(uid, limit=limit, transport=transport, visitor=cookie)
            if posts:
                return [item] + posts, payload, meta
        except OPTIONAL_ERRORS:
            pass
    return [item], payload, {"backend": "weibo_ajax_profile_info"}


# =====================================================================
# 3. WECHAT OFFICIAL ACCOUNT (mp.weixin.qq.com)
# =====================================================================


class _ArticleAudio(HTMLParser):
    """Keep only public audio sources declared in article markup."""
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.urls: List[str] = []
        self.count = 0
        self.in_audio = False

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag in {"mpvoice", "audio", "mp-common-mpaudio"}:
            self.count += 1
            self.in_audio = tag == "audio"
        elif tag != "source" or not self.in_audio:
            return
        for name, value in attrs:
            if name in {"src", "data-src"} and value and re.fullmatch(
                r"https://(?:mp\.weixin\.qq\.com|mpaudio\.qpic\.cn)/[^\s]+", value
            ) and value not in self.urls:
                self.urls.append(value)

    def handle_endtag(self, tag: str) -> None:
        if tag == "audio":
            self.in_audio = False


def wechat_post(
    url: str,
    *,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    resp = transport(
        "GET",
        url,
        {"User-Agent": DEFAULT_UA, "Accept-Language": "zh-CN,zh;q=0.9"},
        None,
        15.0,
        True,
    )
    if resp.status != 200:
        raise RuntimeError(f"WeChat article returned HTTP {resp.status}")
    html_text = resp.text()
    if "环境异常" in html_text and "js_content" not in html_text:
        raise RuntimeError("WeChat verification wall triggered (article URL likely missing valid chksm parameter)")

    def _js_var(name: str) -> Optional[str]:
        m = re.search(rf'\bvar\s+{name}\s*=\s*(?:""\s*\|\|\s*)?["\']([^"\']+)["\']', html_text)
        return clean_text(m.group(1)) if m else None

    title = _js_var("msg_title") or _js_var("title")
    nickname = _js_var("nickname")
    ct = _js_var("ct")
    m_body = re.search(r'<div[^>]+id=["\']js_content["\'][^>]*>(.*?)</div>\s*<script', html_text, re.DOTALL | re.IGNORECASE)
    if not m_body:
        m_body = re.search(r'<div[^>]+id=["\']js_content["\'][^>]*>(.*?)</div>', html_text, re.DOTALL | re.IGNORECASE)
    body_text = clean_text(strip_html(m_body.group(1))) if m_body else None
    scope = "body" if body_text else "snippet"
    if not body_text:
        # Fallback for Xiaolvshu / picture-post (`item_show_type = 8`)
        m_desc = re.search(r'msg_desc\s*=\s*["\']([^"\']+)["\']', html_text)
        body_text = clean_text(m_desc.group(1)) if m_desc else None
    m_album = re.search(r'album_id\s*[:=]\s*["\'](\d+)["\']', html_text)
    # Extract public article images, audio sources, video IDs and Channels cards.
    img_urls = list(dict.fromkeys(re.findall(r'data-src=["\'](https?://mmbiz\.qpic\.cn/[^"\']+)["\']', html_text)))
    audio = _ArticleAudio()
    with suppress(*OPTIONAL_ERRORS):
        audio.feed(m_body.group(1) if m_body else html_text)
        audio.close()
    wxv_ids = list(dict.fromkeys(re.findall(r'\b(wxv_[A-Za-z0-9]{10,})\b', html_text)))
    channels_cards: List[Dict[str, str]] = []
    for snap_tag in re.findall(r"<mp-common-videosnap\b([^>]+)>", html_text, re.IGNORECASE):
        nick = re.search(r'data-nickname=["\']([^"\']+)["\']', snap_tag)
        desc = re.search(r'data-desc=["\']([^"\']+)["\']', snap_tag)
        nid = re.search(r'(?:data-id|data-finder-export-id)=["\']([^"\']+)["\']', snap_tag)
        if nick or desc or nid:
            channels_cards.append(
                {
                    "export_id": nid.group(1) if nid else "",
                    "author": clean_text(nick.group(1)) or "" if nick else "",
                    "description": clean_text(desc.group(1)) or "" if desc else "",
                }
            )

    if not title and not body_text and not img_urls:
        raise RuntimeError("No public article body, title or images returned.")
    wx_extra: Dict[str, Any] = {
        "content_scope": scope,
        "album_id": m_album.group(1) if m_album else None,
    }
    if img_urls:
        wx_extra["image_urls"] = img_urls[:25]
    if audio.count:
        wx_extra["embedded_audio_count"] = audio.count
    if audio.urls:
        wx_extra["audio_urls"] = audio.urls[:25]
    if wxv_ids:
        wx_extra["embedded_video_ids"] = wxv_ids
    if channels_cards:
        wx_extra["embedded_channels_cards"] = channels_cards

    metrics, approx, missing = extract_metrics({})
    item = NormalizedItem(
        source_domain="social",
        provider_id="social_free",
        platform="wechat",
        item_type="post",
        canonical_url=url,
        title=title,
        text=body_text,
        author_name=nickname,
        published_at=normalize_timestamp(ct),
        metrics=metrics,
        approx_metrics=approx,
        missing_fields=missing,
        extra=wx_extra,
    )
    return [item], {"url": url, "html_bytes": len(resp.body)}, {"backend": "wechat_public_article_direct"}


def wechat_collection(
    url: str,
    *,
    limit: int = 20,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    """Enumerate public WeChat Official Account album via mp/appmsgalbum JSON (returns URLs with chksm)."""
    parsed = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qs(parsed.query)
    biz = (qs.get("__biz") or [""])[0]
    album_id = (qs.get("album_id") or [""])[0]
    if not biz or not album_id:
        raise ValueError("WeChat collection requires an appmsgalbum URL containing __biz and album_id")
    api_url = (
        "https://mp.weixin.qq.com/mp/appmsgalbum?"
        + urllib.parse.urlencode(
            {
                "action": "getalbum",
                "__biz": biz,
                "album_id": album_id,
                "count": min(limit, 20),
                "f": "json",
            }
        )
    )
    resp = transport("GET", api_url, {"Accept": "application/json"}, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"WeChat appmsgalbum returned HTTP {resp.status}")
    payload = resp.json()
    rows = (payload.get("getalbum_resp") or {}).get("article_list") or []
    if isinstance(rows, dict):
        rows = [rows]
    items: List[NormalizedItem] = []
    for row in rows[:limit]:
        art_url = str(row.get("url") or "").replace("&amp;", "&")
        metrics, approx, missing = extract_metrics({})
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="wechat",
                item_type="post",
                canonical_url=art_url or None,
                item_id=str(row.get("msgid") or row.get("pos_num") or ""),
                title=clean_text(row.get("title")),
                published_at=normalize_timestamp(row.get("create_time")),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
                extra={"album_id": album_id, "has_chksm": "chksm=" in art_url},
            )
        )
    return items, payload, {"backend": "wechat_appmsgalbum_json", "album_id": album_id}


# =====================================================================
# 4. ZHIHU
# =====================================================================


def zhihu_profile(
    target: str,
    *,
    include_posts: bool = True,
    limit: int = 20,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    GLOBAL_PACER.wait("zhihu", enabled=(transport in (default_http_transport, public_transport)))
    m = re.fullmatch(r"(?:https?://(?:www\.)?zhihu\.com/people/|@)?([a-zA-Z0-9_-]{1,80})/?", target.strip())
    if not m:
        raise PublicSourceError("invalid_target", "Use the public Zhihu /people/ slug or profile link.")
    token = m[1]
    inc = "follower_count,following_count,answer_count,articles_count,voteup_count,thanked_count,favorited_count,pins_count,headline,description"
    url = f"https://www.zhihu.com/api/v4/members/{urllib.parse.quote(token)}?include={urllib.parse.quote(inc)}"
    resp = transport("GET", url, {"Accept": "application/json"}, None, 15.0, True)
    if resp.status == 429:
        raise PublicSourceError("public_read_limited", "Zhihu rate limited.", delay=retry_after(resp.headers))
    if resp.status in {401, 403, 451}:
        raise PublicSourceError("public_access_required", "The anonymous profile endpoint is unavailable.")
    if resp.status != 200:
        raise PublicSourceError("public_search_unavailable", "Zhihu profile unavailable.")
    member = resp.json()
    if (not isinstance(member, dict) or not member.get("name")
            or str(member.get("url_token", token)).casefold() != token.casefold()):
        raise PublicSourceError("public_identity_mismatch", "The requested public profile could not be verified.")
    metrics, approx, missing = extract_metrics(
        {
            "followers": member.get("follower_count"),
            "following": member.get("following_count"),
            "posts": member["answer_count"] + member["articles_count"]
            if all(type(member.get(k)) is int for k in ("answer_count", "articles_count"))
            else None,
            "likes": member.get("voteup_count"),
            "bookmarks": member.get("favorited_count"),
        }
    )
    items: List[NormalizedItem] = [
        NormalizedItem(
            source_domain="social",
            provider_id="social_free",
            platform="zhihu",
            item_type="profile",
            canonical_url=f"https://www.zhihu.com/people/{token}",
            item_id=str(member.get("id") or token),
            title=clean_text(member.get("name")),
            text=clean_text(member.get("headline") or strip_html(member.get("description"))),
            author_name=clean_text(member.get("name")),
            author_handle=token,
            metrics=metrics,
            approx_metrics=approx,
            missing_fields=missing,
            extra={
                "answer_count": member.get("answer_count"),
                "articles_count": member.get("articles_count"),
                "pins_count": member.get("pins_count"),
            },
        )
    ]
    if not include_posts:
        return items, member, {"backend": "zhihu_v4_members"}
    # Fetch recent pins (open pagination endpoint verified HTTP 200)
    with suppress(*OPTIONAL_ERRORS):
        pins_url = f"https://www.zhihu.com/api/v4/members/{urllib.parse.quote(token)}/pins?limit={min(limit, 20)}&offset=0"
        p_resp = transport("GET", pins_url, {"Accept": "application/json"}, None, 10.0, True)
        if p_resp.status == 200:
            try:
                for pin in (p_resp.json().get("data") or [])[:limit]:
                    pid = str(pin.get("id") or "")
                    who = pin.get("author") or {}
                    if not pid or not isinstance(who, dict) or str(who.get("url_token", token)).casefold() != token.casefold():
                        continue
                    if who.get("id") and member.get("id") and str(who["id"]) != str(member["id"]):
                        continue
                    pm, pa, pmiss = extract_metrics(
                        {
                            "likes": pin.get("like_count"),
                            "comments": pin.get("comment_count"),
                            "shares": pin.get("repin_count"),
                        }
                    )
                    items.append(
                        NormalizedItem(
                            source_domain="social",
                            provider_id="social_free",
                            platform="zhihu",
                            item_type="post",
                            canonical_url=f"https://www.zhihu.com/pin/{pid}" if pid else None,
                            item_id=pid,
                            text=clean_text(strip_html(pin.get("content_html")) or pin.get("excerpt_title")),
                            author_name=clean_text(member.get("name")),
                            author_handle=token,
                            published_at=normalize_timestamp(pin.get("created")),
                            metrics=pm,
                            approx_metrics=pa,
                            missing_fields=pmiss,
                        )
                    )
            except ValueError:
                pass
    return items, member, {"backend": "zhihu_v4_members_and_pins"}


def zhihu_suggest(
    query: str,
    *,
    limit: int = 15,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    """Zero-login Zhihu autocomplete topic/question suggestions for topic research."""
    GLOBAL_PACER.wait("zhihu", enabled=(transport in (default_http_transport, public_transport)))
    url = f"https://api.zhihu.com/search/suggest?q={urllib.parse.quote(query)}"
    resp = transport("GET", url, {"Accept": "application/json"}, None, 10.0, True)
    if resp.status != 200:
        raise RuntimeError(f"Zhihu search/suggest returned HTTP {resp.status}")
    payload = resp.json()
    rows = payload.get("suggest") or []
    items: List[NormalizedItem] = []
    for idx, row in enumerate(rows[:limit], 1):
        kw = clean_text(row.get("query")) if isinstance(row, dict) else clean_text(str(row))
        if not kw:
            continue
        metrics, approx, missing = extract_metrics({})
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="zhihu",
                item_type="topic",
                canonical_url=f"https://www.zhihu.com/search?type=content&q={urllib.parse.quote(kw)}",
                item_id=str(idx),
                title=kw,
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
            )
        )
    return items, payload, {"backend": "zhihu_open_search_suggest"}


def zhihu_daily_comments(
    url_or_id: str,
    *,
    limit: int = 30,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    """Zero-login Zhihu Daily long + short comments (main site comments return 40353 without login)."""
    m = re.search(r"daily\.zhihu\.com/story/(\d+)", url_or_id)
    sid = m.group(1) if m else (url_or_id.strip() if url_or_id.strip().isdigit() else "")
    if not sid:
        raise RuntimeError("Zhihu main-site comments require login (40353); Tier-1 supports Zhihu Daily story comments (daily.zhihu.com/story/<id>).")
    items: List[NormalizedItem] = []
    raw_all: Dict[str, Any] = {}
    for kind in ("long-comments", "short-comments"):
        resp = transport("GET", f"https://daily.zhihu.com/api/4/story/{sid}/{kind}", {"Accept": "application/json"}, None, 10.0, True)
        if resp.status != 200:
            continue
        payload = resp.json()
        raw_all[kind] = payload
        for cm in payload.get("comments") or []:
            if len(items) >= limit:
                break
            metrics, approx, missing = extract_metrics({"likes": cm.get("likes")})
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="zhihu",
                    item_type="comment",
                    canonical_url=f"https://daily.zhihu.com/story/{sid}",
                    item_id=str(cm.get("id") or ""),
                    text=clean_text(cm.get("content")),
                    author_name=clean_text(cm.get("author")),
                    published_at=normalize_timestamp(cm.get("time")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                    extra={"comment_kind": kind},
                )
            )
    return items, raw_all, {"backend": "zhihu_daily_open_comments"}


def zhihu_collection_or_post(
    url_or_slug: str,
    *,
    limit: int = 10,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    GLOBAL_PACER.wait("zhihu", enabled=(transport in (default_http_transport, public_transport)))
    raw = url_or_slug.strip()

    # Match the requested entity, never the first unrelated recommendation on the page.
    match = re.search(r"zhihu\.com/(p|question/\d+/answer|question)/(\d+)(?:[/?#]|$)", raw)
    if match:
        resp = transport("GET", raw, {"User-Agent": DEFAULT_UA}, None, 12.0, True)
        if resp.status == 429:
            raise PublicSourceError("public_read_limited", "Zhihu rate limited.", delay=retry_after(resp.headers))
        if resp.status != 200:
            raise RuntimeError(f"Zhihu content returned HTTP {resp.status}")
        root = extract_script_by_id(resp.text(), "js-initialData") or {}
        entities = (root.get("initialState") or {}).get("entities") or {}
        kind = {"p": "articles", "question": "questions"}.get(match.group(1), "answers")
        ident = match.group(2)
        entry = (entities.get(kind) or {}).get(ident) or {}
        text = clean_text(strip_html(entry.get("content") or entry.get("detail")))
        title = clean_text(entry.get("title") or (entry.get("question") or {}).get("title"))
        if not text and not (title and kind == "questions"):
            raise RuntimeError("No public full text for this Zhihu item.")
        author = entry.get("author") or {}
        metrics, approx, missing = extract_metrics({"likes": entry.get("voteupCount"),
                                                   "comments": entry.get("commentCount")})
        return [NormalizedItem(
            "social", "social_free", "zhihu", "post", raw, item_id=ident, title=title, text=text,
            author_name=clean_text(author.get("name")), published_at=normalize_timestamp(entry.get("createdTime")),
            metrics=metrics, approx_metrics=approx, missing_fields=missing,
            extra={"content_scope": "body" if text else "title"},
        )], entry, {"backend": "zhihu_public_article"}

    # Zhihu Daily latest feed or single story.
    if raw.lower() in {"daily", "zhihu_daily"} or "daily.zhihu.com" in raw.lower():
        m_story = re.search(r"daily\.zhihu\.com/story/(\d+)", raw)
        if m_story:
            sid = m_story.group(1)
            resp = transport("GET", f"https://daily.zhihu.com/api/4/news/{sid}", {"Accept": "application/json"}, None, 12.0, True)
            if resp.status != 200:
                raise RuntimeError(f"Zhihu Daily story returned HTTP {resp.status}")
            st = resp.json()
            ex: Dict[str, Any] = {}
            with suppress(*OPTIONAL_ERRORS):
                ex_resp = transport("GET", f"https://daily.zhihu.com/api/4/story-extra/{sid}", {"Accept": "application/json"}, None, 8.0, True)
                ex = dict(ex_resp.json()) if ex_resp.status == 200 else {}
            metrics, approx, missing = extract_metrics({"likes": ex.get("popularity"), "comments": ex.get("comments")})
            return (
                [
                    NormalizedItem(
                        source_domain="social",
                        provider_id="social_free",
                        platform="zhihu",
                        item_type="post",
                        canonical_url=clean_text(st.get("share_url")) or f"https://daily.zhihu.com/story/{sid}",
                        item_id=sid,
                        title=clean_text(st.get("title")),
                        text=clean_text(strip_html(st.get("body"))),
                        metrics=metrics,
                        approx_metrics=approx,
                        missing_fields=missing,
                        extra={"image": st.get("image")},
                    )
                ],
                st,
                {"backend": "zhihu_daily_story_full"},
            )
        resp = transport("GET", "https://daily.zhihu.com/api/4/news/latest", {"Accept": "application/json"}, None, 12.0, True)
        if resp.status != 200:
            raise RuntimeError(f"Zhihu Daily latest returned HTTP {resp.status}")
        payload = resp.json()
        stories = (payload.get("stories") or []) + (payload.get("top_stories") or [])
        d_items: List[NormalizedItem] = []
        seen_ids = set()
        for s in stories:
            sid = str(s.get("id") or "")
            if not sid or sid in seen_ids:
                continue
            seen_ids.add(sid)
            metrics, approx, missing = extract_metrics({})
            d_items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="zhihu",
                    item_type="post",
                    canonical_url=clean_text(s.get("url")) or f"https://daily.zhihu.com/story/{sid}",
                    item_id=sid,
                    title=clean_text(s.get("title")),
                    author_name=clean_text(s.get("hint")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            )
            if len(d_items) >= limit:
                break
        return d_items, payload, {"backend": "zhihu_daily_latest"}
    # Pin detail
    m_pin = re.search(r"zhihu\.com/pin/(\d+)", raw)
    if m_pin:
        pid = m_pin.group(1)
        resp = transport("GET", f"https://api.zhihu.com/pins/{pid}", {"Accept": "application/json"}, None, 15.0, True)
        if resp.status != 200:
            raise RuntimeError(f"Zhihu pin returned HTTP {resp.status}")
        pin = resp.json()
        author = pin.get("author") or {}
        metrics, approx, missing = extract_metrics(
            {"likes": pin.get("like_count"), "comments": pin.get("comment_count"), "shares": pin.get("repin_count")}
        )
        return (
            [
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="zhihu",
                    item_type="post",
                    canonical_url=f"https://www.zhihu.com/pin/{pid}",
                    item_id=pid,
                    text=clean_text(strip_html(pin.get("content_html")) or pin.get("excerpt_title")),
                    author_name=clean_text(author.get("name")),
                    author_handle=clean_text(author.get("url_token")),
                    published_at=normalize_timestamp(pin.get("created")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            ],
            pin,
            {"backend": "zhihu_open_pin_detail"},
        )

    # Column latest 10 full HTML articles
    m_col = re.search(r"(?:zhihu\.com/column/|zhuanlan\.zhihu\.com/)([A-Za-z0-9_-]+)", raw)
    slug = m_col.group(1) if m_col and m_col.group(1) != "p" else (raw if not raw.startswith("http") else "")
    if slug:
        cap = min(limit, 10)  # Open endpoint strictly caps at offset+limit <= 10
        api_url = f"https://zhuanlan.zhihu.com/api/columns/{urllib.parse.quote(slug)}/items?limit={cap}&offset=0"
        resp = transport("GET", api_url, {"Accept": "application/json"}, None, 15.0, True)
        if resp.status != 200:
            raise RuntimeError(f"Zhihu column items returned HTTP {resp.status}")
        payload = resp.json()
        items: List[NormalizedItem] = []
        for art in (payload.get("data") or [])[:cap]:
            author = art.get("author") or {}
            metrics, approx, missing = extract_metrics(
                {"likes": art.get("voteup_count"), "comments": art.get("comment_count")}
            )
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="zhihu",
                    item_type="post",
                    canonical_url=clean_text(art.get("url")),
                    item_id=str(art.get("id") or ""),
                    title=clean_text(art.get("title")),
                    text=clean_text(strip_html(art.get("content"))),
                    author_name=clean_text(author.get("name")),
                    author_handle=clean_text(author.get("url_token")),
                    published_at=normalize_timestamp(art.get("created")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            )
        return items, payload, {"backend": "zhihu_column_latest_10_full_html", "max_anonymous_items": 10}

    raise RuntimeError(
        "Zhihu question and answer pages require authentication in the free tier."
    )


# =====================================================================
# 5. DOUYIN
# =====================================================================


def douyin_video_id(url: str, *, transport: HttpTransport = default_http_transport) -> str:
    """Resolve a numeric ID or Douyin video/note URL for either public or official reads."""
    from .catalog import detect_platform_from_url
    from .http_utils import validate_public_url

    resolved = url.strip()
    if re.fullmatch(r"[0-9]{1,24}", resolved):
        return resolved
    # A canonical URL is parsed to digits only. Real short-link requests validate
    # the hostname and its DNS answer in the transport on every network hop.
    validate_public_url(resolved, enforce_allowlist=True)
    if detect_platform_from_url(resolved) != "douyin":
        raise ValueError("Target URL is not a Douyin domain.")

    # Resolve Douyin shortlinks hop-by-hop with strict domain & SSRF checks before invoking yt-dlp.
    for _ in range(3):
        parsed = urllib.parse.urlparse(resolved)
        match = re.search(r"/(?:video|note)/([0-9]{1,24})(?:/|$)", parsed.path)
        video_id = match.group(1) if match else urllib.parse.parse_qs(parsed.query).get("modal_id", [""])[0]
        if re.fullmatch(r"[0-9]{1,24}", video_id):
            return video_id
        if parsed.hostname != "v.douyin.com":
            break
        r = transport("GET", resolved, {"User-Agent": MOBILE_UA}, None, 10.0, False)
        loc = r.headers.get("location")
        if not loc:
            break
        cand = urllib.parse.urljoin(resolved, loc)
        validate_public_url(cand, enforce_allowlist=True)
        if detect_platform_from_url(cand) != "douyin":
            raise ValueError("Short link redirected outside Douyin domain.")
        resolved = cand

    raise ValueError("Douyin requires a numeric video ID or a video/note link.")


def _description(title: Optional[str], desc: Optional[str]) -> Optional[str]:
    from .quality import without_links
    def compact(v: str) -> str:
        return "".join(c for c in unicodedata.normalize("NFKC", v).casefold() if c.isalnum())

    value = unicodedata.normalize("NFKC", desc or "")
    value = re.sub(r"\s*[-_|–—]\s*抖音\s*$", "", value)
    content = re.sub(r"[#@]\S+", " ", without_links(value))
    headline, body = compact(title or ""), compact(content)
    return desc if (body.replace(headline, "") if headline else body) else None


def douyin_post(
    url: str,
    *,
    transport: HttpTransport = default_http_transport,
    cmd_runner: CmdRunner = default_cmd_runner,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    video_id = douyin_video_id(url, transport=transport)
    resolved = "https://www.douyin.com/video/" + video_id
    data = None
    with suppress(*OPTIONAL_ERRORS):
        data = run_ytdlp_json(resolved, cmd_runner=cmd_runner)
    if (data and str(data.get("id")) == video_id
            and clean_text(data.get("title") or data.get("description"))):
        title = clean_text(data.get("title"))
        desc = _description(title, clean_text(data.get("description")))
        metrics, approx, missing = extract_metrics(
            {
                "views": data.get("view_count"),
                "likes": data.get("like_count"),
                "comments": data.get("comment_count"),
                "shares": data.get("repost_count"),
            }
        )
        return (
            [
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform="douyin",
                    item_type="post",
                    canonical_url=resolved,
                    item_id=video_id,
                    title=title,
                    text=desc,
                    extra={} if desc else {"content_scope": "title"},
                    author_name=clean_text(data.get("uploader")),
                    author_id=str(data.get("uploader_id")) if data.get("uploader_id") else None,
                    published_at=normalize_timestamp(data.get("timestamp")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            ],
            data,
            {"backend": "douyin_ytdlp", "warnings": [] if desc else [
                "metadata_only" if data.get("uploader") or any(v is not None for v in metrics.values()) else "title_only"]},
        )
    # Some share pages contain only route configuration. Match the actual
    # work, never the generic description or a recommendation on the page.
    try:
        response = transport("GET", f"https://www.iesdouyin.com/share/video/{video_id}/",
                             {"User-Agent": MOBILE_UA}, None, 12.0, True)
        if response.status in {401, 403, 429, 999}:
            raise PublicSourceError("public_read_limited" if response.status in {429, 999} else "public_login_required",
                                    "Douyin share page blocked anonymous access.", delay=retry_after(response.headers))
        if response.status == 200:
            html = response.text()
            state = (extract_assigned_json(html, "window._ROUTER_DATA = ")
                     or extract_assigned_json(html, "window._ROUTER_DATA=") or {})
            for page in (state.get("loaderData") or {}).values():
                if not isinstance(page, dict) or str(page.get("itemId", video_id)) != video_id:
                    continue
                detail = page.get("videoInfoRes") or {}
                if detail.get("status_code", 0) != 0:
                    continue
                for video in detail.get("item_list") or []:
                    if not isinstance(video, dict) or str(video.get("aweme_id")) != video_id:
                        continue
                    desc = clean_text(video.get("desc"))
                    if not desc:
                        continue
                    stats, author = video.get("statistics") or {}, video.get("author") or {}
                    metrics, approx, missing = extract_metrics({
                        "likes": stats.get("digg_count"), "comments": stats.get("comment_count"),
                        "shares": stats.get("share_count"), "bookmarks": stats.get("collect_count"),
                    })
                    item = NormalizedItem(
                        "social", "social_free", "douyin", "post", resolved, item_id=video_id, text=desc,
                        author_name=clean_text(author.get("nickname")), published_at=normalize_timestamp(video.get("create_time")),
                        metrics=metrics, approx_metrics=approx, missing_fields=missing,
                        extra={"content_scope": "share_metadata"},
                    )
                    return [item], video, {"backend": "douyin_public_share"}
    except PublicSourceError:
        raise
    except OPTIONAL_ERRORS:
        pass
    raise PublicSourceError(
        "public_access_required",
        "未取得与作品 ID 匹配的公开详情。可用公开索引找线索。授权文案配置见 yichen-research setup douyin --format markdown。",
    )


# =====================================================================
# 6. XIAOHONGSHU / REDNOTE (UNIFIED xiaohongshu.com + rednote.com)
# =====================================================================


def xiaohongshu_post(
    url: str,
    *,
    include_transcript: bool = False,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    resolved = url.strip()
    short_host = urllib.parse.urlsplit(resolved).hostname or ""
    retry = "Use a current public note share. See yichen-research setup xiaohongshu --format markdown."
    if re.search(r"(?:^|\.)xhslink\.(?:com|cn)$", short_host):
        r = transport("GET", resolved, {"User-Agent": MOBILE_UA}, None, 10.0, False)
        if r.status == 429:
            raise PublicSourceError("public_read_limited", "Xiaohongshu limited public reads. Wait before retrying.")
        if not r.headers.get("location"):
            raise PublicSourceError("share_unavailable", retry)
        resolved = urllib.parse.urljoin(resolved, r.headers["location"])

    parsed = urllib.parse.urlparse(resolved)
    if (parsed.scheme not in {"https", "http"} or parsed.username is not None
            or not re.search(r"(?:^|\.)(?:xiaohongshu|rednote)\.com$", parsed.hostname or "")):
        raise PublicSourceError("invalid_target", retry)
    match = re.fullmatch(r"/(?:(?:zh|en|zh-cn)/)?(?:explore|discovery/item)/([0-9a-f]{24})/?", parsed.path, re.I)
    if not match:
        raise PublicSourceError("invalid_target", retry)
    note_id = match.group(1).lower()
    qs = urllib.parse.parse_qs(parsed.query)
    if not qs.get("xsec_token"):
        raise PublicSourceError("fresh_share_required", "Missing xsec_token. " + retry)
    if len(qs["xsec_token"]) != 1:
        raise PublicSourceError("invalid_target", retry)
    # Forward only note access parameters to the mobile reader, including for RedNote links.
    share_query = urllib.parse.urlencode({k: qs[k][0] for k in ("xsec_token", "xsec_source") if k in qs})
    target_url = f"https://www.xiaohongshu.com/discovery/item/{note_id}?{share_query}"
    resp = transport(
        "GET",
        target_url,
        {"User-Agent": MOBILE_UA, "Accept-Language": "zh-CN,zh;q=0.9"},
        None,
        15.0,
        True,
    )
    if resp.status == 429:
        raise PublicSourceError("public_read_limited", "Xiaohongshu limited public reads. Wait before retrying.")
    if resp.status in (401, 403):
        raise PublicSourceError("public_access_required", "Xiaohongshu did not allow public access. " + retry)
    if resp.status != 200 or "/404/" in resp.url:
        raise PublicSourceError("share_unavailable", f"Xiaohongshu share unavailable (HTTP {resp.status}). " + retry)
    state = extract_assigned_json(resp.text(), "window.__INITIAL_STATE__=") or {}
    # Only the keyed detail map can establish the identity of a card with an omitted ID.
    keyed = (((state.get("note") or {}).get("noteDetailMap") or {}).get(note_id) or {}).get("note")
    note = keyed or ((state.get("noteData") or {}).get("data") or {}).get("noteData")
    if not note or not isinstance(note, dict):
        raise PublicSourceError("share_unavailable", "No public note data. " + retry)
    if str(note.get("noteId") or note.get("id") or (note_id if keyed else "")).lower() != note_id:
        raise PublicSourceError("public_parse_failed", "The returned note does not match the requested ID. " + retry)
    interact = note.get("interactInfo") or {}
    user = note.get("user") or {}
    metrics, approx, missing = extract_metrics(
        {
            "likes": interact.get("likedCount"),
            "comments": interact.get("commentCount"),
            "bookmarks": interact.get("collectedCount"),
            "shares": interact.get("shareCount"),
        }
    )
    tags = [t.get("name") for t in (note.get("tagList") or []) if isinstance(t, dict) and t.get("name")]
    images: List[str] = []
    live_photo_urls: List[str] = []
    for img in note.get("imageList") or []:
        if not isinstance(img, dict):
            continue
        u = img.get("urlDefault") or img.get("url")
        if u:
            images.append(str(u))
        # Extract LivePhoto dynamic video stream when present
        lp_streams = ((img.get("stream") or {}).get("h264")) or []
        if isinstance(lp_streams, list) and lp_streams and isinstance(lp_streams[0], dict):
            mu = lp_streams[0].get("masterUrl")
            if mu:
                live_photo_urls.append(str(mu))

    # Extract watermark-free video stream and embedded SRT/captions when present
    video_obj = note.get("video") or {}
    v_streams = (((video_obj.get("media") or {}).get("stream")) or {}).get("h264") or []
    video_url = v_streams[0].get("masterUrl") if (isinstance(v_streams, list) and v_streams and isinstance(v_streams[0], dict)) else None
    if not (clean_text(note.get("title")) or clean_text(note.get("desc")) or images or live_photo_urls or video_url):
        raise PublicSourceError("public_parse_failed", "No usable note text or media. " + retry)

    subtitle_url: Optional[str] = None
    transcript: Optional[str] = None
    cap_hits = deep_find_dicts(video_obj, lambda d: any(k in d for k in ("srtUrl", "subtitleUrl", "captionUrl")), max_hits=2)
    if cap_hits:
        subtitle_url = str(cap_hits[0].get("srtUrl") or cap_hits[0].get("subtitleUrl") or cap_hits[0].get("captionUrl") or "") or None
    if include_transcript and subtitle_url:
        with suppress(*OPTIONAL_ERRORS):
            sr = transport("GET", subtitle_url, {"User-Agent": MOBILE_UA}, None, 10.0, True)
            if sr.status == 200 and sr.body:
                transcript = _caption_text(sr.text(), "vtt")

    xhs_extra: Dict[str, Any] = {
        "type": note.get("type"),
        "ip_location": note.get("ipLocation"),
        "tags": tags[:15],
        "image_count": len(images),
    }
    if images:
        xhs_extra["image_urls"] = images
    if live_photo_urls:
        xhs_extra["live_photo_urls"] = live_photo_urls
    if video_url:
        xhs_extra["video_url"] = video_url
    if subtitle_url:
        xhs_extra["subtitle_url"] = subtitle_url

    item = NormalizedItem(
        source_domain="social",
        provider_id="social_free",
        platform="xiaohongshu",
        item_type="post",
        canonical_url=f"https://www.xiaohongshu.com/explore/{note_id}",
        item_id=note_id,
        title=clean_text(note.get("title")),
        text=clean_text(note.get("desc")),
        transcript=transcript,
        author_name=clean_text(user.get("nickname") or user.get("nickName")),
        author_id=str(user.get("userId")) if user.get("userId") else None,
        published_at=normalize_timestamp(note.get("time")),
        metrics=metrics,
        approx_metrics=approx,
        missing_fields=missing,
        extra=xhs_extra,
    )
    return [item], note, {"backend": "xiaohongshu_mobile_ssr"}


def xiaohongshu_profile(
    target: str,
    *,
    include_posts: bool = True,
    limit: int = 32,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    """Fetch Xiaohongshu/RedNote profile + first 32 notes with fresh xsecToken via rednote.com/en/user/profile/<uid>."""
    uid = target.strip().rstrip("/")
    m = re.search(r"/user/profile/([0-9a-fA-F]+)", uid)
    if m:
        uid = m.group(1)
    url = f"https://www.rednote.com/en/user/profile/{urllib.parse.quote(uid)}"
    resp = transport("GET", url, {"User-Agent": DEFAULT_UA, "Accept-Language": "en-US,en;q=0.9"}, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"Xiaohongshu profile returned HTTP {resp.status}")
    state = extract_assigned_json(resp.text(), "window.__INITIAL_STATE__=") or {}
    user_mod = state.get("user") or {}
    page_data = user_mod.get("userPageData") or {}
    basic = page_data.get("basicInfo") or {}
    interactions = {
        str(x.get("type") or ""): x.get("count")
        for x in (page_data.get("interactions") or [])
        if isinstance(x, dict)
    }
    metrics, approx, missing = extract_metrics(
        {
            "followers": interactions.get("fans"),
            "following": interactions.get("follows"),
            "likes": interactions.get("interaction"),
        }
    )
    items: List[NormalizedItem] = [
        NormalizedItem(
            source_domain="social",
            provider_id="social_free",
            platform="xiaohongshu",
            item_type="profile",
            canonical_url=f"https://www.xiaohongshu.com/user/profile/{uid}",
            item_id=uid,
            title=clean_text(basic.get("nickname")),
            text=clean_text(basic.get("desc")),
            author_name=clean_text(basic.get("nickname")),
            author_id=uid,
            metrics=metrics,
            approx_metrics=approx,
            missing_fields=missing,
            extra={"red_id": basic.get("redId"), "ip_location": basic.get("ipLocation")},
        )
    ]
    raw_notes = user_mod.get("notes") or []
    if not include_posts:
        return items, user_mod, {"backend": "xiaohongshu_profile"}
    flat_notes: List[Dict[str, Any]] = []
    for entry in raw_notes:
        if isinstance(entry, list):
            flat_notes.extend([x for x in entry if isinstance(x, dict)])
        elif isinstance(entry, dict):
            flat_notes.append(entry)
    skipped = 0
    seen = set()
    for note in flat_notes:
        if len(items) - 1 >= limit:
            break
        card = note.get("noteCard") if isinstance(note.get("noteCard"), dict) else note
        nid = str(note.get("id") or note.get("noteId") or card.get("noteId") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", nid):
            skipped += 1
            continue
        if nid in seen:
            continue
        seen.add(nid)
        xsec = str(note.get("xsecToken") or card.get("xsecToken") or "")
        interact = card.get("interactInfo") or {}
        nm, na, nmiss = extract_metrics({"likes": interact.get("likedCount")})
        note_url = (
            f"https://www.xiaohongshu.com/discovery/item/{nid}?xsec_token={urllib.parse.quote(xsec)}&xsec_source=pc_user"
            if nid and xsec
            else (f"https://www.xiaohongshu.com/explore/{nid}" if nid else None)
        )
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="xiaohongshu",
                item_type="post",
                canonical_url=note_url,
                item_id=nid or None,
                title=clean_text(card.get("displayTitle") or card.get("title")),
                author_name=clean_text(basic.get("nickname")),
                author_id=uid,
                metrics=nm,
                approx_metrics=na,
                missing_fields=nmiss,
                extra={"type": card.get("type")} if card.get("type") else {},
            )
        )
    return items, user_mod, {"backend": "xiaohongshu_rednote_en_profile_ssr",
                             "warnings": ["unlinked_posts_skipped"] if skipped else []}


def xiaohongshu_collection(
    channel: str = "homefeed_recommend",
    *,
    limit: int = 35,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    """Fetch Xiaohongshu/RedNote public channel feed (35 items w/ fresh xsecToken) via rednote.com/en."""
    url = "https://www.rednote.com/en"
    if channel and channel != "homefeed_recommend":
        url += f"?channel_id={urllib.parse.quote(channel)}"
    resp = transport("GET", url, {"User-Agent": DEFAULT_UA, "Accept-Language": "en-US,en;q=0.9"}, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"Xiaohongshu channel feed returned HTTP {resp.status}")
    state = extract_assigned_json(resp.text(), "window.__INITIAL_STATE__=") or {}
    feeds = ((state.get("feed") or {}).get("feeds")) or []
    items: List[NormalizedItem] = []
    for entry in feeds[:limit]:
        if not isinstance(entry, dict):
            continue
        card = entry.get("noteCard") or {}
        user = card.get("user") or {}
        interact = card.get("interactInfo") or {}
        nid = str(entry.get("id") or "")
        xsec = str(entry.get("xsecToken") or "")
        metrics, approx, missing = extract_metrics({"likes": interact.get("likedCount")})
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="xiaohongshu",
                item_type="post",
                canonical_url=(
                    f"https://www.xiaohongshu.com/discovery/item/{nid}?xsec_token={urllib.parse.quote(xsec)}"
                    if nid and xsec
                    else (f"https://www.xiaohongshu.com/explore/{nid}" if nid else None)
                ),
                item_id=nid or None,
                title=clean_text(card.get("displayTitle")),
                author_name=clean_text(user.get("nickname") or user.get("nickName")),
                author_id=str(user.get("userId")) if user.get("userId") else None,
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
            )
        )
    return items, {"channel": channel, "count": len(items)}, {"backend": "xiaohongshu_rednote_en_channel_ssr"}


# =====================================================================
# 7. WECHAT CHANNELS (微信视频号 — strictly anonymous preview API, zero WeChat UI)
# =====================================================================


def wechat_channels_post(
    url: str,
    *,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    raw = url.strip()
    short_uri = channels_share_id(raw)
    if not short_uri:
        raise PublicSourceError("unsupported_filter", "Use a public weixin.qq.com/sph/ share link or a finder-preview share URL.")
    body = json.dumps({"baseReq": {"generalToken": ""}, "shortUri": short_uri}).encode("utf-8")
    resp = transport(
        "POST",
        "https://channels.weixin.qq.com/finder-preview/api/feed/get_feed_info",
        {
            "Content-Type": "application/json",
            "Origin": "https://channels.weixin.qq.com",
            "Referer": f"https://channels.weixin.qq.com/finder-preview/pages/sph?id={short_uri}",
        },
        body,
        15.0,
        True,
    )
    if resp.status not in (200, 201):
        raise RuntimeError(f"WeChat Channels get_feed_info returned HTTP {resp.status}")
    payload = resp.json()
    if not isinstance(payload, dict) or payload.get("errCode", None if resp.status == 201 else 0) not in (0, "0"):
        raise PublicSourceError("share_unavailable", "The public share could not be verified. Check the original share link.")
    data = payload.get("data", payload)
    if not isinstance(data, dict):
        raise PublicSourceError("public_parse_failed", "No Channels share metadata returned.")
    error = data.get("errMsg")
    if isinstance(error, dict) and error.get("type", 0) not in (0, "0"):
        raise PublicSourceError("share_unavailable", "Channels did not expose this share.")
    feed = data.get("feedInfo", data)
    if not isinstance(feed, dict):
        raise PublicSourceError("public_parse_failed", "Unrecognized Channels feed.")
    contact = data.get("authorInfo") or data.get("contact") or {}
    contact = contact if isinstance(contact, dict) else {}
    obj_desc = feed.get("objectDesc") or {}
    description = feed.get("description") or (obj_desc.get("description") if isinstance(obj_desc, dict) else None)
    text = clean_text(description) if isinstance(description, str) else None
    if not text:
        raise PublicSourceError("share_unavailable", "No public description. Check visibility or obtain a fresh share link.")
    metrics, approx, missing = extract_metrics({
        key: _first_not_none(feed.get(raw_key), feed.get(raw_key + "Fmt"))
        for key, raw_key in (("likes", "likeCount"), ("bookmarks", "favCount"),
                             ("shares", "forwardCount"), ("comments", "commentCount"))
    })
    item = NormalizedItem(
        source_domain="social",
        provider_id="social_free",
        platform="wechat_channels",
        item_type="post",
        canonical_url=f"https://weixin.qq.com/sph/{short_uri}",
        item_id=str(data.get("dynamicExportId") or data.get("exportId") or short_uri),
        text=text,
        author_name=clean_text(contact.get("nickname") or data.get("nickname")),
        author_id=str(contact.get("username") or "") or None,
        published_at=normalize_timestamp(feed.get("createtime") or feed.get("createTime")),
        metrics=metrics,
        approx_metrics=approx,
        missing_fields=missing,
        extra={"content_scope": "share_metadata"},
    )
    return [item], payload, {"backend": "wechat_channels_finder_preview_api"}


# =====================================================================
# 8. KUAISHOU
# =====================================================================


def _room_streams(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    reps = deep_find_dicts(state, lambda d: "url" in d and ("qualityType" in d or "bitrate" in d), max_hits=8)
    return [
        {"quality": r.get("name") or r.get("qualityType"), "bitrate": r.get("bitrate"), "url": r.get("url")}
        for r in reps if r.get("url")
    ]


def kuaishou_profile(
    target: str, *, transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    """Personal cards only from the exact public room or an explicitly supplied work."""
    raw = target.strip()
    p = urllib.parse.urlsplit(raw)
    if p.hostname == "v.kuaishou.com" or re.fullmatch(r"/(?:short-video|fw/(?:photo|long-video))/[\w-]+/?", p.path):
        posts, payload, _ = kuaishou_post(raw, transport=transport)
        post = posts[0]
        uid = str((payload.get("photo") or {}).get("userEid") or "")
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", uid) or not post.author_name:
            raise PublicSourceError("public_access_required", "The public video did not identify its creator.")
        counts = payload.get("counts") or {}
        metrics, approx, missing = extract_metrics({"followers": counts.get("fanCount"), "posts": counts.get("photoCount")})
        card = NormalizedItem(
            "social", "social_free", "kuaishou", "profile", f"https://www.kuaishou.com/profile/{uid}",
            item_id=uid, author_id=uid, author_name=post.author_name, title=post.author_name,
            metrics=metrics, approx_metrics=approx, missing_fields=missing,
            extra={"content_scope": "post_author", "source_post_url": post.canonical_url},
        )
        return [card], counts, {"backend": "kuaishou_post_author"}
    if p.hostname:
        match = re.fullmatch(r"/(?:u|profile)/([a-zA-Z0-9_-]+)/?", p.path)
        uid = match.group(1) if match else ""
    else:
        uid = raw.lstrip("@")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", uid):
        raise PublicSourceError("unsupported_filter", "Use a Kuaishou creator ID, public room, profile or short-video link.")
    room = f"https://live.kuaishou.com/u/{uid}"
    for link, scope in ((room, "live_room"), ("https://live.kuaishou.com/", "featured_author")):
        r = transport("GET", link, {"User-Agent": DEFAULT_UA, "Accept-Language": "zh-CN,zh;q=0.9"}, None, 12.0, True)
        if r.status in (401, 403, 429):
            break
        if r.status != 200:
            continue
        state = extract_assigned_json(r.text(), "window.__INITIAL_STATE__=") or {}
        if scope == "live_room":
            rows = [state.get("liveroom") or {}]
        else:
            rows = (state.get("home") or {}).get("homeLiveStream") or []
        for row in rows:
            if not isinstance(row, dict):
                continue
            live = row.get("liveStream") if isinstance(row.get("liveStream"), dict) else {}
            author = row.get("author") or live.get("user")
            if not isinstance(author, dict) or author.get("privacy"):
                continue
            identifiers = {str(author[k]) for k in ("id", "user_id", "originUserId") if author.get(k)}
            streams = _room_streams(live) if scope == "live_room" else []
            # A legacy room can bind its broadcaster via the actual stream on
            # the requested room page. Never use this exception on a list.
            if uid not in identifiers and (identifiers or not streams or author is not live.get("user")):
                continue
            name = clean_text(author.get("name") or author.get("user_name"))
            if not name:
                continue
            counts = author.get("counts") if isinstance(author.get("counts"), dict) else {}
            metrics, approx, missing = extract_metrics({
                "followers": _first_not_none(author.get("fansCount"), counts.get("fan")),
                "posts": counts.get("photo"), "following": counts.get("follow"),
            })
            card = NormalizedItem(
                "social", "social_free", "kuaishou", "profile", room, item_id=uid, author_id=uid,
                title=name, author_name=name, text=clean_text(author.get("description")),
                metrics=metrics, approx_metrics=approx, missing_fields=missing, extra={"content_scope": scope},
            )
            if streams:
                card.extra["live_streams"] = streams
            return [card], {"scope": scope}, {"backend": "kuaishou_" + scope}
    raise PublicSourceError("public_access_required", "未找到该 ID 的公开作者卡片。可用 profiles 加快手公开作品链接和 --no-posts 查看作品作者。")


def kuaishou_live(
    url_or_uid: str,
    *,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    """Zero-login Kuaishou live room SSR extraction yielding up to 4 Blu-ray FLV/HLS stream tiers."""
    raw = url_or_uid.strip()
    m_u = re.search(r"live\.kuaishou\.com/u/([^/?#]+)", raw)
    uid = m_u.group(1) if m_u else raw.lstrip("@")
    live_url = raw if raw.startswith("http") else f"https://live.kuaishou.com/u/{urllib.parse.quote(uid)}"
    resp = transport("GET", live_url, {"User-Agent": DEFAULT_UA, "Accept-Language": "zh-CN,zh;q=0.9"}, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"Kuaishou live room returned HTTP {resp.status}")
    state = extract_assigned_json(resp.text(), "window.__INITIAL_STATE__=") or {}
    streams = _room_streams(state)
    user_hits = deep_find_dicts(state, lambda d: "user_name" in d or ("name" in d and "fansCount" in d), max_hits=2)
    u = user_hits[0] if user_hits else {}
    caption_hits = deep_find_dicts(state, lambda d: "caption" in d and isinstance(d.get("caption"), str), max_hits=1)
    if not (streams or u.get("name") or u.get("user_name") or caption_hits):
        raise RuntimeError("Kuaishou did not return a public room or creator.")
    title = clean_text((caption_hits[0].get("caption") if caption_hits else None) or u.get("user_name") or u.get("name") or uid)
    metrics, approx, missing = extract_metrics({"followers": u.get("fansCount")})
    item = NormalizedItem(
        source_domain="social",
        provider_id="social_free",
        platform="kuaishou",
        item_type="post",
        canonical_url=live_url,
        item_id=uid,
        title=title,
        author_name=clean_text(u.get("user_name") or u.get("name")),
        author_id=uid,
        metrics=metrics,
        approx_metrics=approx,
        missing_fields=missing,
        extra={"is_live": bool(streams), "live_streams": streams},
    )
    return [item], {"uid": uid, "stream_count": len(streams)}, {"backend": "kuaishou_live_ssr_streams"}


def kuaishou_post(
    url: str,
    *,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    resolved = url.strip()
    if "live.kuaishou.com" in resolved.lower():
        return kuaishou_live(resolved, transport=transport)
    if "v.kuaishou.com" in resolved.lower():
        r = transport("GET", resolved, {"User-Agent": MOBILE_UA}, None, 10.0, False)
        if r.headers.get("location"):
            resolved = r.headers["location"]
    m_id = re.search(r"/(?:short-video|fw/(?:photo|long-video))/([0-9A-Za-z_-]+)", resolved)
    if not m_id:
        m_id = re.search(r"photoId=([0-9A-Za-z_-]+)", resolved)
    if not m_id:
        raise ValueError(f"Could not extract Kuaishou photoId from {resolved!r}")
    photo_id = m_id.group(1)

    body = json.dumps({"photoId": photo_id, "isLongVideo": False}).encode("utf-8")
    resp = transport(
        "POST",
        "https://v.m.chenzhongtech.com/rest/wd/ugH5App/photo/simple/info",
        {
            "User-Agent": MOBILE_UA,
            "Content-Type": "application/json",
            "Origin": "https://v.m.chenzhongtech.com",
            "Referer": f"https://v.m.chenzhongtech.com/fw/photo/{photo_id}",
        },
        body,
        15.0,
        True,
    )
    if resp.status != 200:
        raise RuntimeError(f"Kuaishou simple/info returned HTTP {resp.status}")
    payload = resp.json()
    photo = payload.get("photo") or {}
    if (payload.get("result", 1) != 1 or not isinstance(photo, dict)
            or not (clean_text(photo.get("caption")) or photo.get("mainMvUrls") or
                    (payload.get("atlas") or {}).get("list"))):
        raise PublicSourceError("public_access_required", "No accessible Kuaishou work was returned for this link.")
    counts = payload.get("counts") or {}
    metrics, approx, missing = extract_metrics(
        {
            "views": photo.get("viewCount"),
            "likes": photo.get("likeCount"),
            "comments": photo.get("commentCount"),
            "shares": photo.get("forwardCount"),
            "followers": counts.get("fanCount"),
        }
    )
    mp4_list = photo.get("mainMvUrls") or []
    mp4_url = mp4_list[0].get("url") if mp4_list and isinstance(mp4_list[0], dict) else None
    atlas_list = ((payload.get("atlas") or {}).get("list")) or []
    atlas_cdn_list = ((payload.get("atlas") or {}).get("cdn")) or []
    atlas_host = atlas_cdn_list[0] if atlas_cdn_list and isinstance(atlas_cdn_list[0], str) else "tx2.a.kwimgs.com"
    image_urls = [
        (u if str(u).startswith("http") else f"https://{atlas_host}{u}")
        for u in atlas_list
        if isinstance(u, str) and u
    ]
    ks_extra: Dict[str, Any] = {
        "duration_ms": photo.get("duration"),
        "mp4_url": mp4_url,
        "video_url": mp4_url,
        "author_photo_count": counts.get("photoCount"),
    }
    if image_urls:
        ks_extra["image_urls"] = image_urls

    item = NormalizedItem(
        source_domain="social",
        provider_id="social_free",
        platform="kuaishou",
        item_type="post",
        canonical_url=f"https://www.kuaishou.com/short-video/{photo_id}",
        item_id=photo_id,
        title=clean_text(photo.get("caption"), max_chars=120),
        text=clean_text(photo.get("caption")),
        author_name=clean_text(photo.get("userName")),
        author_id=str(photo.get("userEid") or photo.get("userId") or "") or None,
        published_at=normalize_timestamp(photo.get("timestamp")),
        metrics=metrics,
        approx_metrics=approx,
        missing_fields=missing,
        extra=ks_extra,
    )
    return [item], payload, {"backend": "kuaishou_h5_simple_info_json"}


def kuaishou_collection(
    *,
    discovery: bool = False,
    limit: int = 20,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    gql = json.dumps(
        {
            "operationName": "brilliantData",
            "variables": {"semKeyword": "", "semCrowd": "", "utmSource": "", "utmMedium": "", "page": "brilliant"},
            "query": (
                "query brilliantData($page: String) {"
                "  brilliantData(page: $page) {"
                "    feeds { photo { ... on PhotoEntity { id caption timestamp viewCount likeCount photoUrl } } author { id name } }"
                "  }"
                "}"
            ),
        }
    ).encode("utf-8")
    if discovery:
        gql = json.dumps({
            "operationName": "brilliantTypeDataQuery",
            "variables": {"hotChannelId": "00", "page": "brilliant", "pcursor": ""},
            "query": ("query brilliantTypeDataQuery($pcursor: String, $hotChannelId: String, $page: String) { "
                      "brilliantTypeData(pcursor: $pcursor, hotChannelId: $hotChannelId, page: $page) { "
                      "result pcursor feeds { type author { id name } photo { "
                      "... on PhotoEntity { id caption likeCount viewCount } } } } }"),
        }).encode("utf-8")
    resp = transport(
        "POST",
        "https://www.kuaishou.com/graphql",
        {"Content-Type": "application/json", "Referer": "https://www.kuaishou.com/brilliant"},
        gql,
        15.0,
        True,
    )
    if resp.status != 200:
        raise RuntimeError(f"Kuaishou brilliantData returned HTTP {resp.status}")
    payload = resp.json()
    operation = "brilliantTypeData" if discovery else "brilliantData"
    data = (payload.get("data") or {}).get(operation) or {}
    if discovery and (data.get("result") != 1 or not isinstance(data.get("feeds"), list)):
        raise PublicSourceError("public_parse_failed", "Discovery feed unavailable.")
    feeds = data.get("feeds") or []
    seen = set()
    items: List[NormalizedItem] = []
    if payload.get("errors") and not feeds:
        raise RuntimeError("Kuaishou rejected the public collection query.")
    for feed in feeds:
        if len(items) >= limit:
            break
        photo = feed.get("photo") or {}
        if not photo.get("id"):
            continue
        author = feed.get("author") or {}
        pid = str(photo.get("id") or "")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", pid) or pid in seen:
            continue
        seen.add(pid)
        metrics, approx, missing = extract_metrics(
            {"views": photo.get("viewCount"), "likes": photo.get("likeCount")}
        )
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="kuaishou",
                item_type="post",
                canonical_url=f"https://www.kuaishou.com/short-video/{pid}" if pid else None,
                item_id=pid,
                text=clean_text(photo.get("caption")),
                author_name=clean_text(author.get("name")),
                author_id=str(author.get("id")) if author.get("id") else None,
                published_at=normalize_timestamp(photo.get("timestamp")),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
            )
        )
    if discovery:
        for item in items:
            item.extra["content_scope"] = "discovery_feed"
    return items, payload, {"backend": "kuaishou_graphql_" + operation}
