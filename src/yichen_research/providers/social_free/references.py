"""Discovery references are strictly scoped. No scripts or HTML are returned to users."""
from __future__ import annotations

from html.parser import HTMLParser
import re
from urllib.parse import quote, urlencode, urlsplit

from ... import __version__
from ...core.interface import NormalizedItem
from ...core.normalize import clean_text, extract_metrics
from .discovery import GLOBAL_PACER, PublicSourceError, public_transport
from .free_state import retry_after
from .discussion import THREAD_LINK
from .http_utils import HttpTransport, PRIVATE_TEXT, default_http_transport, extract_meta_tags
from .public_data import fresh, load, require, response
from .quality import visible_body
from .recovery import Result


def aihot_query(term: str) -> bool:
    """Finite public terms only. Never forward a handle, contact, URL or opaque parameter."""
    return bool(isinstance(term, str) and re.fullmatch(r"[A-Za-z0-9\u3400-\u9fff][A-Za-z0-9\u3400-\u9fff _-]{1,63}", term)
                and not re.search(r"\d{7}|[A-Za-z0-9_-]{33}|(?:api[_-]?key|bearer|token|cookie|session|password)\b|"
                                  r"^(?:sk-|ghp_|github_pat_)", term, re.I)
                and not PRIVATE_TEXT.search(term))


def aihot_references(term: str, transport: HttpTransport) -> Result:
    """Only candidate URLs leave this reader. AIHOT titles, summaries and scores never become evidence."""
    from .x_sources import POST
    require(aihot_query(term), "invalid_target")
    params = {"mode": "all", "limit": 30, "window": "7d", "by": "published", "q": term}
    url = "https://aihot.news/api/v1/items?" + urlencode(params)
    headers = {"Accept": "application/json", "Accept-Encoding": "gzip",
               "User-Agent": "YichenResearch/" + __version__ + " (public AI research)"}
    r = transport("GET", url, headers, None, 18.0, False)
    if r.status in (429, 503, 566, 567):
        delay = max(3600 if r.status in (566, 567) else 60, retry_after(r.headers) or 0)
        raise PublicSourceError("public_read_limited", "AIHOT is cooling down.", delay=delay)
    require(r.status not in (401, 403, 451), "public_access_required")
    require(r.status == 200 and (not r.url or r.url == url), "public_search_unavailable")
    data = r.json()
    require(isinstance(data, dict) and type(data.get("schemaVersion")) is int and data["schemaVersion"] == 1,
            "public_parse_failed")
    query, page, items = data.get("query"), data.get("page"), data.get("items")
    require(isinstance(query, dict) and query.get("q") == term and query.get("category") is None and
            (query.get("mode"), query.get("window"), query.get("by"), query.get("ordering")) ==
            ("all", "7d", "published", "publishedAtDesc"), "public_parse_failed")
    require(isinstance(items, list) and len(items) <= 30 and isinstance(page, dict)
            and type(page.get("count")) is int and page["count"] == len(items)
            and type(page.get("hasMore")) is bool, "public_parse_failed")
    refs, owners, conflicts = {}, {}, set()
    for candidate in items:
        if not isinstance(candidate, dict) or not isinstance(candidate.get("links"), dict):
            continue
        url = candidate["links"].get("original")
        match = re.fullmatch(POST, url) if isinstance(url, str) else None
        if not match:
            continue
        name, key = match.groups()
        if name.lower() in {"i", "home", "intent", "search", "share", "explore", "settings"} or key.startswith("0"):
            continue
        if owners.setdefault(key, name.lower()) != name.lower():
            conflicts.add(key)
            continue
        try:
            fresh(candidate.get("publishedAt"), hours=7 * 24)
        except PublicSourceError:
            continue
        rank = tuple(term.casefold() in value.casefold() if isinstance(value, str) else False
                     for value in (candidate.get("title"), candidate.get("summary")))
        if key not in refs or rank > refs[key][0]:
            refs[key] = (rank, "https://x.com/" + name + "/status/" + key)
    ordered = sorted((key for key in refs if key not in conflicts), key=lambda k: refs[k][0], reverse=True)
    return [refs[k][1] for k in ordered], {}, {}


class _Card(HTMLParser):
    def __init__(self, attribute: str) -> None:
        super().__init__()
        self.attribute = attribute
        self.links: list = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in {"div", "blockquote"}:
            self.links.extend(value for key, value in attrs if key == self.attribute)


_CARD_SOURCES = {
    "facebook": ("graph.facebook.com/v27.0/oembed_post", "data-href",
                 r"https://(?:www\.)?facebook\.com/([A-Za-z0-9._-]+)/posts/(?:[^/?#]+/)?([A-Za-z0-9]+)/?"),
    "instagram": ("graph.facebook.com/v27.0/instagram_oembed", "data-instgrm-permalink",
                  r"https://(?:www\.)?instagram\.com/(?:[\w.]+/)?(p|reel|tv)/([A-Za-z0-9_-]+)/?"),
    "threads": ("graph.threads.net/v1.0/oembed", "data-text-post-permalink", THREAD_LINK),
}


def embed_card(platform: str, target: str, transport: HttpTransport) -> Result:
    path, attribute, pattern = _CARD_SOURCES[platform]
    match = re.fullmatch(pattern, target)
    require(match, "invalid_target")
    if platform == "facebook":
        target = f"https://www.facebook.com/{match[1]}/posts/{match[2]}/"
    data = load(transport, "https://" + path, {"url": target, "omitscript": "true"})
    parser = _Card(attribute)
    parser.feed(data.get("html") or "")
    parser.close()
    require(len(parser.links) == 1 and isinstance(parser.links[0], str))
    check = re.fullmatch(pattern, parser.links[0].split("?")[0])
    short = re.fullmatch(r"https://(?:www\.)?threads\.(?:com|net)/t/([a-zA-Z0-9_-]+)/?",
                         parser.links[0].split("?")[0]) if platform == "threads" else None
    require((check and check.groups() == match.groups()) or (short and short[1] == match[2]))
    item = NormalizedItem("social", "social_free", platform, "search_hit", target, item_id=match[2],
                          extra={"content_scope": "embed_link"})
    return [item], {}, {"backend": platform + "_oembed", "warnings": ["embed_link_only"]}


def linkedin_embed(target: str, transport: HttpTransport) -> Result:
    activity = re.fullmatch(r"https://www\.linkedin\.com/(?:posts/[^/?#]*?activity-|(?:embed/)?feed/update/urn:li:activity:)"
                            r"([0-9]{10,23})(?:-[a-zA-Z0-9_-]+)?/?", target)
    require(activity, "invalid_target")
    num = activity[1]
    GLOBAL_PACER.wait("linkedin", enabled=transport in (public_transport, default_http_transport))
    url = "https://www.linkedin.com/embed/feed/update/urn:li:activity:" + num
    html = response(transport, url, headers={"Accept": "text/html"}).text()
    meta = extract_meta_tags(html)
    p = urlsplit(meta.get("og:url") or "")
    require(p.scheme == "https" and p.netloc in {"linkedin.com", "www.linkedin.com"}
            and re.search(r"(?:activity-|activity:)" + num + r"(?:/|-|$)", p.path))
    text = visible_body(meta.get("og:description"))
    require(text and "sign in to linkedin" not in text.casefold(), "empty_result")
    item = NormalizedItem("social", "social_free", "linkedin", "post", target, item_id=num,
                          title=visible_body(meta.get("og:title")), text=text, extra={"content_scope": "snippet"})
    return [item], {}, {"backend": "linkedin_embed", "warnings": ["metadata_only"]}


def tiktok_topic(query: str, transport: HttpTransport) -> Result:
    name = query.removeprefix("#")
    require(re.fullmatch(r"[\w]{1,70}", name), "invalid_target")
    data = load(transport, "https://www.tikwm.com/api/challenge/info", {"challenge_name": name})
    tag = data.get("data") or {}
    require(str(data.get("code")) == "0" and str(tag.get("cha_name")).casefold() == name.casefold()
            and str(tag.get("id") or "").isdigit())
    metrics, approx, missing = extract_metrics({"views": tag.get("view_count")})
    item = NormalizedItem("social", "social_free", "tiktok", "topic", "https://www.tiktok.com/tag/" + quote(name),
                          item_id=str(tag["id"]), title="#" + tag["cha_name"], text=clean_text(tag.get("desc")),
                          metrics=metrics, approx_metrics=approx, missing_fields=missing,
                          extra={"content_scope": "topic_metadata", "query_match": "literal"})
    return [item], {}, {"backend": "tikwm_topic", "warnings": ["topic_only"]}


def wikidata(query: str, platform: str, limit: int, transport: HttpTransport) -> Result:
    """Exact label plus property. A public profile read is still needed to verify the person."""
    require(re.fullmatch(r"[\w .'-]{2,90}", query), "invalid_target")
    prop, lang, prefix, pattern = (
        ("P6634", "en", "https://www.linkedin.com/in/", r"[a-zA-Z0-9-]{2,65}") if platform == "linkedin"
        else ("P3579", "zh", "https://weibo.com/u/", r"[0-9]{4,14}"))
    url = "https://www.wikidata.org/w/api.php"
    headers = {"User-Agent": "YichenResearch/" + __version__ + " (public account verification)"}
    data = load(transport, url, {"action": "wbsearchentities", "search": query, "language": lang,
                                 "uselang": lang, "limit": 4, "format": "json"}, headers=headers)
    ids = [r["id"] for r in data.get("search") or [] if isinstance(r, dict) and re.fullmatch(r"Q[1-9][0-9]{0,14}", str(r.get("id")))
           and str(r.get("label") or "").casefold() == query.casefold()]
    require(ids, "empty_result")
    claims = load(transport, url, {"action": "wbgetentities", "ids": "|".join(ids), "props": "claims",
                                   "format": "json"}, headers=headers).get("entities") or {}
    handles = set()
    for key in ids:
        for entry in ((claims.get(key) or {}).get("claims") or {}).get(prop) or []:
            snak = entry.get("mainsnak") or {}
            if entry.get("rank") == "deprecated" or snak.get("property") != prop:
                continue
            handle = (snak.get("datavalue") or {}).get("value")
            if isinstance(handle, str) and re.fullmatch(pattern, handle):
                handles.add(handle)
    require(handles, "empty_result")
    items = [NormalizedItem("social", "social_free", platform, "search_hit", prefix + h, title=query,
                            extra={"content_scope": "indexed_links", "query_match": "unverified"})
             for h in sorted(handles)[:limit]]
    return items, {}, {"backend": "wikidata", "warnings": ["identity_candidates_only"]}
