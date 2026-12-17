"""Discovery references are strictly scoped. No scripts or HTML are returned to users."""
from __future__ import annotations

from html.parser import HTMLParser
import re
from urllib.parse import quote, urlsplit

from ... import __version__
from ...core.interface import NormalizedItem
from ...core.normalize import clean_text, extract_metrics
from .discovery import GLOBAL_PACER, public_transport
from .discussion import THREAD_LINK
from .http_utils import HttpTransport, default_http_transport, extract_meta_tags
from .public_data import load, require, response
from .quality import visible_body
from .recovery import Result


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
