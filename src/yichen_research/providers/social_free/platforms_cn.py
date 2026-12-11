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

import hashlib
import json
import re
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from ...core.interface import NormalizedItem
from ...core.normalize import clean_text, extract_metrics, normalize_timestamp
from .http_utils import (
    DEFAULT_UA,
    MOBILE_UA,
    CmdRunner,
    HttpTransport,
    default_cmd_runner,
    default_http_transport,
    extract_assigned_json,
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


def bilibili_post(
    url_or_id: str,
    *,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    bvid, aid = _bili_extract_bvid_or_aid(url_or_id, transport)
    if not bvid and not aid:
        raise ValueError(f"Could not parse Bilibili BV/AV ID from {url_or_id!r}")
    qs = f"bvid={bvid}" if bvid else f"aid={aid}"
    resp = transport("GET", f"https://api.bilibili.com/x/web-interface/view/detail?{qs}", _BILI_HEADERS, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"Bilibili view/detail returned HTTP {resp.status}")
    payload = resp.json()
    if payload.get("code") != 0:
        raise RuntimeError(f"Bilibili view/detail error code={payload.get('code')}: {payload.get('message')}")
    data = payload.get("data") or {}
    view = data.get("View") or {}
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
    item = NormalizedItem(
        source_domain="social",
        provider_id="social_free",
        platform="bilibili",
        item_type="post",
        canonical_url=f"https://www.bilibili.com/video/{resolved_bv}/" if resolved_bv else url_or_id,
        item_id=resolved_bv or str(view.get("aid") or ""),
        title=clean_text(view.get("title")),
        text=clean_text(view.get("desc")),
        author_name=clean_text(owner.get("name")),
        author_id=str(owner.get("mid")) if owner.get("mid") is not None else None,
        published_at=normalize_timestamp(view.get("pubdate")),
        metrics=metrics,
        approx_metrics=approx,
        missing_fields=missing,
        extra={
            "aid": view.get("aid"),
            "cid": view.get("cid"),
            "duration": view.get("duration"),
            "danmaku": stat.get("danmaku"),
            "coin": stat.get("coin"),
            "tags": tags[:15],
            "related_count": len(data.get("Related") or []),
        },
    )
    return [item], payload, {"backend": "bilibili_view_detail"}


def bilibili_comments(
    url_or_id: str,
    *,
    limit: int = 20,
    sort: str = "popular",
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    bvid, aid = _bili_extract_bvid_or_aid(url_or_id, transport)
    if not aid:
        posts, _, _ = bilibili_post(url_or_id, transport=transport)
        aid = posts[0].extra.get("aid") if posts else None
    if not aid:
        raise ValueError(f"Could not resolve Bilibili aid from {url_or_id!r}")
    mode = 3 if sort == "popular" else 2
    url = f"https://api.bilibili.com/x/v2/reply/main?type=1&oid={aid}&mode={mode}&next=0&ps={min(limit, 30)}"
    resp = transport("GET", url, _BILI_HEADERS, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"Bilibili reply/main returned HTTP {resp.status}")
    payload = resp.json()
    if payload.get("code") != 0:
        raise RuntimeError(f"Bilibili reply/main error code={payload.get('code')}: {payload.get('message')}")
    replies = (payload.get("data") or {}).get("replies") or []
    items: List[NormalizedItem] = []
    for rep in replies[:limit]:
        member = rep.get("member") or {}
        content = rep.get("content") or {}
        metrics, approx, missing = extract_metrics({"likes": rep.get("like"), "comments": rep.get("rcount")})
        sub_replies = [
            {
                "author": (sr.get("member") or {}).get("uname"),
                "text": clean_text((sr.get("content") or {}).get("message"), max_chars=240),
                "likes": sr.get("like"),
            }
            for sr in (rep.get("replies") or [])[:3]
            if isinstance(sr, dict)
        ]
        items.append(
            NormalizedItem(
                source_domain="social",
                provider_id="social_free",
                platform="bilibili",
                item_type="comment",
                canonical_url=url_or_id,
                item_id=str(rep.get("rpid") or ""),
                text=clean_text(content.get("message")),
                author_name=clean_text(member.get("uname")),
                author_id=str(member.get("mid")) if member.get("mid") is not None else None,
                published_at=normalize_timestamp(rep.get("ctime")),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
                extra={"sub_replies": sub_replies} if sub_replies else {},
            )
        )
    return items, payload, {"backend": "bilibili_non_wbi_reply_main", "aid": aid}


def bilibili_profile(
    target: str,
    *,
    limit: int = 20,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    m = re.search(r"(\d{3,})", target)
    if not m:
        raise ValueError(f"Bilibili profile requires numeric mid or space URL, got {target!r}")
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
    metrics, approx, missing = extract_metrics(
        {
            "followers": data.get("follower") or card.get("fans"),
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
    # Also try anonymous seasons/series list (0 risk, no -352)
    s_url = f"https://api.bilibili.com/x/polymer/web-space/seasons_series_list?mid={mid}&page_num=1&page_size=5"
    s_resp = transport("GET", s_url, _BILI_HEADERS, None, 10.0, True)
    if s_resp.status == 200:
        try:
            s_data = ((s_resp.json().get("data") or {}).get("items_lists")) or {}
            for season in (s_data.get("seasons_list") or [])[:3]:
                for arc in (season.get("archives") or [])[:limit]:
                    bvid = str(arc.get("bvid") or "")
                    st = arc.get("stat") or {}
                    am, aa, amiss = extract_metrics({"views": st.get("view")})
                    items.append(
                        NormalizedItem(
                            source_domain="social",
                            provider_id="social_free",
                            platform="bilibili",
                            item_type="post",
                            canonical_url=f"https://www.bilibili.com/video/{bvid}/" if bvid else None,
                            item_id=bvid or str(arc.get("aid") or ""),
                            title=clean_text(arc.get("title")),
                            author_name=clean_text(card.get("name")),
                            author_id=mid,
                            published_at=normalize_timestamp(arc.get("pubdate")),
                            metrics=am,
                            approx_metrics=aa,
                            missing_fields=amiss,
                        )
                    )
        except ValueError:
            pass
    return items, payload, {"backend": "bilibili_card_and_seasons"}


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
    m_layer = re.search(r"layerid=(\d+)", raw)
    if m_layer:
        return m_layer.group(1)
    m_path = re.search(r"(?:weibo\.com/\d+/|m\.weibo\.cn/(?:detail|status)/)([0-9A-Za-z]+)", raw)
    if m_path:
        token = m_path.group(1)
        return token if token.isdigit() else weibo_bid_to_mid(token)
    if raw.isdigit():
        return raw
    return weibo_bid_to_mid(raw) if re.fullmatch(r"[0-9A-Za-z]{8,12}", raw) else raw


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
    if resp.status != 200:
        raise RuntimeError(f"Weibo m.weibo search returned HTTP {resp.status}")
    payload = resp.json()
    if payload.get("ok") == -100:
        raise RuntimeError("Weibo anonymous visitor gate hit (ok=-100)")
    cards = (payload.get("data") or {}).get("cards") or []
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
    cookie = _weibo_visitor_cookie(transport)
    headers = {"Referer": "https://weibo.com/", "Accept": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    resp = transport("GET", f"https://weibo.com/ajax/statuses/show?id={urllib.parse.quote(mid)}", headers, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"Weibo statuses/show returned HTTP {resp.status}")
    payload = resp.json()
    if payload.get("ok") == -100:
        raise RuntimeError("Weibo anonymous gate hit (ok=-100)")
    text_raw = payload.get("text_raw") or strip_html(payload.get("text"))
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
    real_mid = str(payload.get("idstr") or payload.get("id") or mid)
    metrics, approx, missing = extract_metrics(
        {
            "likes": payload.get("attitudes_count"),
            "comments": payload.get("comments_count"),
            "shares": payload.get("reposts_count"),
        }
    )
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
        extra={"region_name": payload.get("region_name"), "mblogid": payload.get("mblogid")},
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
    if resp.status != 200:
        raise RuntimeError(f"Weibo buildComments returned HTTP {resp.status}")
    payload = resp.json()
    if payload.get("ok") == -100:
        raise RuntimeError("Weibo anonymous gate hit (ok=-100)")
    rows = payload.get("data") or []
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


def weibo_profile(
    target: str,
    *,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    m = re.search(r"(\d{6,})", target)
    if not m:
        raise ValueError(f"Weibo profile requires numeric uid or /u/<uid> URL, got {target!r}")
    uid = m.group(1)
    cookie = _weibo_visitor_cookie(transport)
    headers = {"Referer": "https://weibo.com/", "Accept": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    resp = transport("GET", f"https://weibo.com/ajax/profile/info?uid={uid}", headers, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"Weibo profile/info returned HTTP {resp.status}")
    payload = resp.json()
    user = (payload.get("data") or {}).get("user") or {}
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
        metrics=metrics,
        approx_metrics=approx,
        missing_fields=missing,
        extra={
            "verified": user.get("verified"),
            "verified_reason": clean_text(user.get("verified_reason")),
            "location": user.get("location"),
        },
    )
    return [item], payload, {"backend": "weibo_ajax_profile_info"}


# =====================================================================
# 3. WECHAT OFFICIAL ACCOUNT (mp.weixin.qq.com)
# =====================================================================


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
    if not body_text:
        # Fallback for Xiaolvshu / picture-post (`item_show_type = 8`)
        m_desc = re.search(r'msg_desc\s*=\s*["\']([^"\']+)["\']', html_text)
        body_text = clean_text(m_desc.group(1)) if m_desc else None
    m_album = re.search(r'album_id\s*[:=]\s*["\'](\d+)["\']', html_text)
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
        extra={
            "album_id": m_album.group(1) if m_album else None,
            "has_chksm": "chksm=" in url,
        },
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
    limit: int = 20,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    token = target.strip().rstrip("/")
    m = re.search(r"zhihu\.com/people/([^/?#]+)", token)
    if m:
        token = m.group(1)
    token = token.lstrip("@")
    inc = "follower_count,following_count,answer_count,articles_count,voteup_count,thanked_count,favorited_count,pins_count,headline,description,ip_info"
    url = f"https://www.zhihu.com/api/v4/members/{urllib.parse.quote(token)}?include={urllib.parse.quote(inc)}"
    resp = transport("GET", url, {"Accept": "application/json"}, None, 15.0, True)
    if resp.status != 200:
        raise RuntimeError(f"Zhihu v4/members returned HTTP {resp.status}")
    member = resp.json()
    metrics, approx, missing = extract_metrics(
        {
            "followers": member.get("follower_count"),
            "following": member.get("following_count"),
            "posts": (member.get("answer_count") or 0) + (member.get("articles_count") or 0)
            if member.get("answer_count") is not None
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
                "ip_info": member.get("ip_info"),
            },
        )
    ]
    # Fetch recent pins (open pagination endpoint verified HTTP 200)
    pins_url = f"https://www.zhihu.com/api/v4/members/{urllib.parse.quote(token)}/pins?limit={min(limit, 20)}&offset=0"
    p_resp = transport("GET", pins_url, {"Accept": "application/json"}, None, 10.0, True)
    if p_resp.status == 200:
        try:
            for pin in (p_resp.json().get("data") or [])[:limit]:
                pid = str(pin.get("id") or "")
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


def zhihu_collection_or_post(
    url_or_slug: str,
    *,
    limit: int = 10,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    raw = url_or_slug.strip()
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
        "Zhihu question/answer pages require x-zse-96/login in 2026 (HTTP 403/40353). "
        "Tier-1 supports Zhihu hot-list, member profiles/pins, and column latest 10 articles."
    )


# =====================================================================
# 5. DOUYIN
# =====================================================================


def douyin_post(
    url: str,
    *,
    transport: HttpTransport = default_http_transport,
    cmd_runner: CmdRunner = default_cmd_runner,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    resolved = url.strip()
    if "v.douyin.com" in resolved.lower():
        r = transport("GET", resolved, {"User-Agent": MOBILE_UA}, None, 10.0, False)
        if r.headers.get("location"):
            resolved = r.headers["location"]
    data = run_ytdlp_json(resolved, cmd_runner=cmd_runner)
    if data:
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
                    canonical_url=clean_text(data.get("webpage_url") or resolved),
                    item_id=str(data.get("id") or ""),
                    title=clean_text(data.get("title")),
                    text=clean_text(data.get("description")),
                    author_name=clean_text(data.get("uploader")),
                    author_id=str(data.get("uploader_id")) if data.get("uploader_id") else None,
                    published_at=normalize_timestamp(data.get("timestamp")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            ],
            data,
            {"backend": "douyin_ytdlp"},
        )
    raise RuntimeError(
        f"Douyin single-video bare HTTP extraction is blocked by _$jsvmprt in 2026 (expanded URL: {resolved}). "
        "Use Tier-2 douyin-open-cli for transcript or Tier-3 SOCIALBATCH_API_KEY for full Douyin data."
    )


# =====================================================================
# 6. XIAOHONGSHU / REDNOTE (UNIFIED xiaohongshu.com + rednote.com)
# =====================================================================


def xiaohongshu_post(
    url: str,
    *,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    resolved = url.strip()
    if "xhslink.com" in resolved.lower() or "xhslink.cn" in resolved.lower():
        r = transport("GET", resolved, {"User-Agent": MOBILE_UA}, None, 10.0, False)
        if r.headers.get("location"):
            resolved = r.headers["location"]

    # Both xiaohongshu.com and rednote.com note links resolve via mobile SSR when xsec_token is present
    parsed = urllib.parse.urlparse(resolved)
    qs = urllib.parse.parse_qs(parsed.query)
    if "xsec_token" not in qs:
        raise RuntimeError(
            "Xiaohongshu anonymous read requires a fresh xsec_token query parameter "
            "(bare note IDs redirect to /404/sec_* in 2026)."
        )
    m_id = re.search(r"/(?:explore|discovery/item)/([0-9a-fA-F]{24})", parsed.path)
    note_id = m_id.group(1) if m_id else ""
    target_url = (
        f"https://www.xiaohongshu.com/discovery/item/{note_id}?{parsed.query}"
        if note_id
        else resolved
    )
    resp = transport(
        "GET",
        target_url,
        {"User-Agent": MOBILE_UA, "Accept-Language": "zh-CN,zh;q=0.9"},
        None,
        15.0,
        True,
    )
    if resp.status != 200 or "/404/" in resp.url:
        raise RuntimeError(f"Xiaohongshu note returned HTTP {resp.status} (url={resp.url})")
    state = extract_assigned_json(resp.text(), "window.__INITIAL_STATE__=") or {}
    note = (
        ((state.get("noteData") or {}).get("data") or {}).get("noteData")
        or (((state.get("note") or {}).get("noteDetailMap") or {}).get(note_id) or {}).get("note")
        or {}
    )
    if not note:
        raise RuntimeError("Xiaohongshu __INITIAL_STATE__ contained empty noteData (token expired or rate-limited)")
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
    images = [
        img.get("urlDefault") or img.get("url")
        for img in (note.get("imageList") or [])
        if isinstance(img, dict) and (img.get("urlDefault") or img.get("url"))
    ]
    item = NormalizedItem(
        source_domain="social",
        provider_id="social_free",
        platform="xiaohongshu",
        item_type="post",
        canonical_url=f"https://www.xiaohongshu.com/explore/{note.get('noteId') or note_id}",
        item_id=str(note.get("noteId") or note_id),
        title=clean_text(note.get("title")),
        text=clean_text(note.get("desc")),
        author_name=clean_text(user.get("nickname") or user.get("nickName")),
        author_id=str(user.get("userId")) if user.get("userId") else None,
        published_at=normalize_timestamp(note.get("time")),
        metrics=metrics,
        approx_metrics=approx,
        missing_fields=missing,
        extra={
            "type": note.get("type"),
            "ip_location": note.get("ipLocation"),
            "tags": tags[:15],
            "image_count": len(images),
        },
    )
    return [item], note, {"backend": "xiaohongshu_mobile_ssr"}


def xiaohongshu_profile(
    target: str,
    *,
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
        raise RuntimeError(f"Xiaohongshu/RedNote /en/user/profile returned HTTP {resp.status}")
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
    flat_notes: List[Dict[str, Any]] = []
    for entry in raw_notes:
        if isinstance(entry, list):
            flat_notes.extend([x for x in entry if isinstance(x, dict)])
        elif isinstance(entry, dict):
            flat_notes.append(entry)
    for note in flat_notes[:limit]:
        card = note.get("noteCard") if isinstance(note.get("noteCard"), dict) else note
        nid = str(note.get("id") or card.get("noteId") or "")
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
                extra={"xsec_token": xsec or None, "type": card.get("type")},
            )
        )
    return items, user_mod, {"backend": "xiaohongshu_rednote_en_profile_ssr"}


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
        raise RuntimeError(f"Xiaohongshu/RedNote /en channel returned HTTP {resp.status}")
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
                extra={"xsec_token": xsec or None, "channel": channel},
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
    m_short = re.search(r"(?:weixin\.qq\.com/sph/|[?&]id=)([A-Za-z0-9_-]+)", raw)
    if not m_short:
        raise ValueError(f"Expected WeChat Channels share URL (weixin.qq.com/sph/<short>), got {url!r}")
    short_uri = m_short.group(1)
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
    if resp.status != 200:
        raise RuntimeError(f"WeChat Channels get_feed_info returned HTTP {resp.status}")
    payload = resp.json()
    if payload.get("errCode") not in (0, None):
        raise RuntimeError(f"WeChat Channels error errCode={payload.get('errCode')}: {payload.get('errMsg')}")
    data = payload.get("data") or payload
    contact = data.get("contact") or {}
    obj_desc = data.get("objectDesc") or {}
    metrics, approx, missing = extract_metrics(
        {
            "likes": data.get("likeCount") or data.get("likeCountFmt"),
            "bookmarks": data.get("favCount") or data.get("favCountFmt"),
            "shares": data.get("forwardCount") or data.get("forwardCountFmt"),
            "comments": data.get("commentCount") or data.get("commentCountFmt"),
        }
    )
    item = NormalizedItem(
        source_domain="social",
        provider_id="social_free",
        platform="wechat_channels",
        item_type="post",
        canonical_url=f"https://weixin.qq.com/sph/{short_uri}",
        item_id=str(data.get("dynamicExportId") or data.get("exportId") or short_uri),
        text=clean_text(obj_desc.get("description") or data.get("description")),
        author_name=clean_text(contact.get("nickname") or data.get("nickname")),
        author_id=str(contact.get("username") or "") or None,
        published_at=normalize_timestamp(data.get("createTime")),
        metrics=metrics,
        approx_metrics=approx,
        missing_fields=missing,
        extra={"note": "Official anonymous preview API returns metadata and engagement counts only (no MP4 stream)."},
    )
    return [item], payload, {"backend": "wechat_channels_finder_preview_api"}


# =====================================================================
# 8. KUAISHOU
# =====================================================================


def kuaishou_post(
    url: str,
    *,
    transport: HttpTransport = default_http_transport,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    resolved = url.strip()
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
        author_id=str(photo.get("userId")) if photo.get("userId") else None,
        published_at=normalize_timestamp(photo.get("timestamp")),
        metrics=metrics,
        approx_metrics=approx,
        missing_fields=missing,
        extra={
            "duration_ms": photo.get("duration"),
            "mp4_url": mp4_url,
            "author_photo_count": counts.get("photoCount"),
        },
    )
    return [item], payload, {"backend": "kuaishou_h5_simple_info_json"}


def kuaishou_collection(
    *,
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
                "    feeds { photo { id caption timestamp viewCount likeCount photoUrl } author { id name } }"
                "  }"
                "}"
            ),
        }
    ).encode("utf-8")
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
    feeds = (((payload.get("data") or {}).get("brilliantData") or {}).get("feeds")) or []
    items: List[NormalizedItem] = []
    for feed in feeds[:limit]:
        photo = feed.get("photo") or {}
        author = feed.get("author") or {}
        pid = str(photo.get("id") or "")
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
    return items, payload, {"backend": "kuaishou_graphql_brilliantData"}
