"""Public Instagram profile captions and first-party verification of cited Threads posts."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from ...core.interface import NormalizedItem
from ...core.normalize import extract_metrics, normalize_timestamp
from .discussion import THREAD_LINK
from .http_utils import HttpTransport, deep_find_dicts, extract_data_sjs_blocks, extract_meta_tags
from .platforms_global import _META_NAV_HEADERS
from .public_data import load, require, response
from .quality import facebook_id, facebook_nodes, literal_post_text, visible_body
from .recovery import Result

_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
_IG_LINK = re.compile(r"https://(?:www\.)?instagram\.com/(?:([a-zA-Z0-9_.]+)/)?(?:p|reel|tv)/"
                      r"([A-Za-z0-9_-]{8,13})/?")
_GATE = re.compile(r"<title[^>]*>[^<]*(?:log[ -]?in|sign[ -]?in|checkpoint|captcha|unavailable|登录|验证身份)|"
                   r"<form[^>]+action=['\"](?:https://[^/]+)?/(?:accounts/login|challenge|checkpoint)", re.I)
_RESERVED = {"accounts", "api", "challenge", "checkpoint", "direct", "explore", "stories", "reels", "reel",
             "tv", "p", "about", "privacy", "login", "legal", "directory", "static", "developer"}


def username(query: str) -> str:
    name = query.removeprefix("@").lower()
    if (re.fullmatch(r"[a-z0-9_](?:[a-z0-9_.]{0,28}[a-z0-9_])?", name)
            and name not in _RESERVED and ".." not in name and not name.isdigit()):
        return name
    return ""


def _caption(v: dict, owner: dict, *, threads: bool = False) -> str:
    cap = v.get("caption")
    code = v.get("code")
    if (not isinstance(cap, dict) or not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,14}", code)
            or v.get("is_paid_partnership") or v.get("is_ad") or v.get("is_private") or owner.get("is_private")
            or cap.get("is_caption") is False or cap.get("type") == "comment"
            or (v.get("pk") is not None and str(v["pk"]) != str(_number(code)))
            or (cap.get("user_id") and str(cap["user_id"]) != str(owner.get("pk")))
            or (cap.get("media_id") and str(cap["media_id"]) != str(v.get("pk")))):
        return ""
    account = str(owner.get("username") or "").casefold()
    if v.get("permalink"):
        path = str(v["permalink"])
        link = re.fullmatch(THREAD_LINK, path) if threads else _IG_LINK.fullmatch(path)
        if not link or link[2] != code or (link[1] and link[1].casefold() != account):
            return ""
    if cap.get("user") is not None:
        author = cap["user"]
        if (not isinstance(author, dict) or author.get("is_private")
                or str(author.get("username") or account).casefold() != account
                or any(str(author[k]) != str(owner.get(k)) for k in ("id", "pk") if author.get(k))):
            return ""
    return visible_body(cap.get("text")) or ""


def _unique_text(rows: list, term: str, *, threads: bool = False) -> str:
    for key in ("id", "pk"):
        require(len({str(v["user"][key]) for v in rows if v["user"].get(key)}) <= 1)
    versions = {_caption(v, v["user"], threads=threads) for v in rows}
    require(len(versions) <= 1)
    text = next(iter(versions), "")
    return text if literal_post_text(text, term) else ""


def _matches_page(url: str, expected: str) -> bool:
    p, target = urlsplit(url), urlsplit(expected)
    if p.scheme != "https" or p.netloc not in {target.netloc, target.netloc.removeprefix("www.")}:
        return False
    if target.netloc in {"www.facebook.com", "facebook.com"}:
        return bool(facebook_id(expected) and facebook_id(expected) == facebook_id(url))
    if target.netloc in {"www.threads.com", "threads.com"} or _IG_LINK.fullmatch(expected):
        return p.path.rstrip("/") == target.path.rstrip("/")
    return p.path.lower().rstrip("/") == target.path.lower().rstrip("/")


def _public_page(url: str, transport: HttpTransport) -> list:
    r = response(transport, url, headers=_META_NAV_HEADERS)
    text = r.text()
    require(not _GATE.search(text[:160000]), "public_access_required")
    require(_matches_page(r.url, url))
    og = extract_meta_tags(text).get("og:url")
    data = extract_data_sjs_blocks(text)
    requested = _IG_LINK.fullmatch(url)
    if requested and og:
        public = _IG_LINK.fullmatch(og)
        require(public and public[2] == requested[2])
        if public[1]:
            rows = deep_find_dicts(data, lambda v: v.get("code") == public[2] and isinstance(v.get("user"), dict))
            require(rows and all(str(v["user"].get("username")).casefold() == public[1].casefold() for v in rows))
    else:
        require(not og or _matches_page(og, url))
    return data


def _number(code: str) -> int:
    n = 0
    for ch in code:
        n = n * 64 + _ALPHABET.index(ch)
    return n


def _post(platform, url, post, user, text, scope):
    metrics, approx, missing = extract_metrics({})
    source = "instagram-profile" if scope == "recent_posts_sample" else platform + "-post"
    return NormalizedItem(
        "social", "social_free", platform, "search_hit", url, item_id=post["code"], text=text,
        author_handle=user["username"], published_at=normalize_timestamp(post.get("taken_at")),
        metrics=metrics, approx_metrics=approx, missing_fields=missing,
        extra={"content_scope": scope, "public_source": source})


def instagram(name: str, limit: int, transport: HttpTransport) -> Result:
    """Only captions on a matching public profile. Reject co-author, ID and shortcode conflicts."""
    require(name and name == username(name), "invalid_target")
    data = _public_page("https://www.instagram.com/" + name + "/", transport)
    users = deep_find_dicts(data, lambda v: "follower_count" in v and
                            str(v.get("username")).casefold() == name)
    require(users and all(v.get("is_private") is False for v in users), "public_access_required")
    owner = users[0]
    uid = str(owner.get("id") or "")
    require(uid.isdigit() and all(str(u.get("id")) == uid and u.get("pk") == owner.get("pk") for u in users))
    rows = deep_find_dicts(data, lambda v: "code" in v and "caption" in v and isinstance(v.get("user"), dict),
                           max_hits=40)
    items, seen = [], set()
    for v in rows:
        user, code = v["user"], v.get("code")
        if (not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,13}", code) or code in seen
                or v.get("media_type") not in (1, 2, 8) or v.get("is_paid_partnership") or v.get("is_ad")
                or str(v.get("pk")) != str(_number(code)) or user.get("is_private")
                or str(user.get("username")).casefold() != name or str(user.get("id")) != uid
                or (user.get("pk") and str(user["pk"]) != str(owner.get("pk")))):
            continue
        copies = [r for r in rows if r.get("code") == code]
        if any(r["user"].get("is_private") or str(r["user"].get("username")).casefold() != name
               or str(r["user"].get("id")) != uid or str(r.get("pk")) != str(v["pk"])
               or (r["user"].get("pk") and str(r["user"]["pk"]) != str(owner.get("pk"))) for r in copies):
            continue
        versions = {_caption(r, owner) for r in copies}
        if len(versions) != 1:
            continue
        text = next(iter(versions))
        if not text or not literal_post_text(text, name):
            continue
        seen.add(code)
        items.append(_post("instagram", "https://www.instagram.com/p/"+code+"/", v, user, text, "recent_posts_sample"))
        if len(items) >= limit:
            break
    return items, {"examined": len(rows)}, {"backend": "scoped_feed", "warnings": ["scoped_feed_only",
                                                                                     "public_feed_sample"]}


def threads_references(term: str, transport: HttpTransport) -> Result:
    """Look only at public HN story destinations. Discard discussion, headline and snippets."""
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{1,63}", term), "invalid_target")
    data = load(transport, "https://hn.algolia.com/api/v1/search", {
        "query": "threads.net " + term, "hitsPerPage": 20, "tags": "story", "typoTolerance": "false",
        "attributesToRetrieve": "title,url,created_at_i", "attributesToHighlight": ""})
    require(isinstance(data.get("hits"), list), "public_parse_failed")
    links = {}
    for row in data["hits"][:20]:
        if not isinstance(row, dict):
            continue
        match = re.fullmatch(THREAD_LINK, str(row.get("url") or ""))
        if match and username(match[1]) and re.fullmatch(r"[a-zA-Z0-9_-]{8,14}", match[2]):
            links.setdefault(match[2], "https://www.threads.com/@" + match[1] + "/post/" + match[2])
    return list(links.values()), {}, {}


def threads_post(url: str, term: str, transport: HttpTransport) -> Result:
    link = re.fullmatch(THREAD_LINK, url)
    require(link and username(link[1]), "invalid_target")
    data = _public_page(url, transport)
    rows = deep_find_dicts(data, lambda v: v.get("code") == link[2] and isinstance(v.get("user"), dict)
                           and isinstance(v.get("caption"), dict), max_hits=12)
    for v in rows:
        user = v["user"]
        require(str(user.get("username")).casefold() == link[1].casefold())
        require(not user.get("is_private"), "public_access_required")
    text = _unique_text(rows, term, threads=True)
    return ([_post("threads", url, rows[0], rows[0]["user"], text, "body")] if text else []), {}, {}


def supplied_post(platform: str, url: str, term: str, transport: HttpTransport) -> Result:
    """Accept a bare URL only after verifying the exact post and a literal hit in its body."""
    from . import x_sources
    if platform == "x":
        rows, _, _ = x_sources.read(url, "post", transport)
        hits = [row for row in rows if literal_post_text(row.text or "", term)]
        for row in hits:
            row.item_type = "search_hit"
            row.extra.update(content_scope="body", public_source="fx")
        return hits, {}, {}
    if platform == "threads":
        link = re.fullmatch(THREAD_LINK, url)
        require(link and username(link[1]), "invalid_target")
        return threads_post("https://www.threads.com/@"+link[1]+"/post/"+link[2], term, transport)
    if platform == "instagram":
        match = _IG_LINK.fullmatch(url)
        require(match, "invalid_target")
        data = _public_page(url, transport)
        rows = deep_find_dicts(data, lambda v: v.get("code") == match[2] and isinstance(v.get("user"), dict)
                               and isinstance(v.get("caption"), dict), max_hits=12)
        authors = set()
        for v in rows:
            user = v["user"]
            name = username(str(user.get("username") or ""))
            require(name and (not match[1] or match[1].casefold() == name)
                    and str(v.get("pk")) == str(_number(match[2])))
            require(not user.get("is_private"), "public_access_required")
            authors.add(name)
        require(len(authors) <= 1)
        text = _unique_text(rows, term)
        return ([_post(platform, url, rows[0], rows[0]["user"], text, "body")] if text else []), {}, {}
    require(platform == "facebook", "unsupported_filter")
    key = facebook_id(url)
    require(key and urlsplit(url).netloc in {"www.facebook.com", "facebook.com"}, "invalid_target")
    blocks = _public_page(url, transport)
    messages = {visible_body(v["message"]["text"]) for v in facebook_nodes(blocks, key, own_messages=True)}
    require(len(messages) <= 1)
    messages = {txt for txt in messages if txt and literal_post_text(txt, term)}
    items = [NormalizedItem("social", "social_free", "facebook", "search_hit", url, item_id=key, text=txt,
                            extra={"content_scope": "body", "public_source": "facebook-post"}) for txt in messages]
    return items, {}, {}
