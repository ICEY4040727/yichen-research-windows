"""Opt-in social post discovery and same-search page reads. No SDK, browser or agent."""
from __future__ import annotations

import json
import os
import re
from urllib.parse import unquote, urlencode, urlsplit

from ...core.interface import access_prompt
from ...core.normalize import clean_text
from . import source_policy
from .discovery import PublicSourceError, _term_position, classify, record, retry_after
from .handoff import _clean_url
from .http_utils import PRIVATE_TEXT
from .quality import without_links

# Restrict both the upstream index and the results we accept. No arbitrary
# subdomains, redirectors, ads, login pages, private feeds or URL seeds.
_DOMAINS = {
    "bilibili": "bilibili.com", "weibo": "weibo.com,weibo.cn", "wechat": "mp.weixin.qq.com",
    "zhihu": "zhihu.com,zhuanlan.zhihu.com", "douyin": "douyin.com",
    "xiaohongshu": "xiaohongshu.com,rednote.com", "wechat_channels": "channels.weixin.qq.com",
    "kuaishou": "kuaishou.com", "youtube": "youtube.com,youtu.be", "reddit": "reddit.com",
    "x": "x.com,twitter.com", "tiktok": "tiktok.com", "linkedin": "linkedin.com",
    "instagram": "instagram.com", "facebook": "facebook.com", "threads": "threads.com,threads.net",
}
_SEARCH = "https://api.search.tinyfish.ai"
_FETCH = "https://api.fetch.tinyfish.ai"
_WWW_ALIASES = {"bilibili.com", "youtube.com", "instagram.com", "tiktok.com", "facebook.com", "threads.com"}
_GATE = re.compile(r"(?i)verify (?:that )?you are human|access denied|sign in to (?:continue|view)|"
                   r"contact your administrator with the error code|无法连接网络，请稍后再试|"
                   r"log in to (?:see|view|continue)|just a moment\W*$|请登录|登录后(?:可|查看)|访问异常|环境异常")


def _candidate(url: str, platform: str) -> str:
    mode = "posts" if platform == "linkedin" else "content"
    if not isinstance(url, str) or platform not in _DOMAINS:
        return ""
    clean = _clean_url(url, platform, mode)
    if not clean:
        return ""
    parsed = urlsplit(clean)
    if re.search(r"%|\\|(?:^|/)\.{1,2}(?:/|$)", parsed.path):
        return ""
    hosts = set(_DOMAINS[platform].split(","))
    if parsed.hostname not in hosts | {"www." + domain for domain in hosts if domain.count(".") == 1}:
        return ""
    return clean


def _call(transport, *, params=None, urls=None):
    scope = source_policy.current()
    if (not scope or scope.explicit != "tinyfish" or not scope.wallet_consent or scope.strict or scope.no_index
            or (urls is not None and "tinyfish-fetch" not in scope.allowed)):
        raise PublicSourceError("source_restricted", "TinyFish requires explicit sharing permission.")
    key = os.environ.get("TINYFISH_API_KEY", "")
    if not re.fullmatch(r"[\x21-\x7e]{8,512}", key):
        raise PublicSourceError("missing_credentials", "Configure your own TINYFISH_API_KEY in the environment.")
    headers = {"X-API-Key": key, "Accept": "application/json"}
    try:
        if urls is None:
            if scope.search_calls:
                raise PublicSourceError("source_restricted", "A new search requires fresh consent.")
            scope.search_calls += 1
            response = transport("GET", _SEARCH + "?" + urlencode(params), headers, None, 20, False)
        else:
            headers["Content-Type"] = "application/json"
            # Give slow pages more of the existing 30s envelope. Do not retry or
            # send additional URLs when a page fails.
            payload = dict(urls=urls, format="markdown", links=False, image_links=False,
                           ttl=0, per_url_timeout_ms=20000)
            if scope.search_calls != 1 or scope.fetch_urls or not 1 <= len(urls) <= 10:
                raise PublicSourceError("source_restricted", "Only one matching batch is allowed.")
            scope.fetch_urls += len(urls)
            response = transport("POST", _FETCH, headers, json.dumps(payload).encode(), 30, False)
        if response.status in (401, 403):
            raise PublicSourceError("access_denied", "Check your TinyFish key and access.")
        if response.status in (402, 429):
            raise PublicSourceError("public_quota_exhausted" if response.status == 402 else "public_search_limited",
                                    "TinyFish quota unavailable.", delay=retry_after(response.headers))
        if response.status != 200:
            raise PublicSourceError("public_search_unavailable", "TinyFish request failed.")
        data = response.json()
        if (not isinstance(data, dict) or not isinstance(data.get("results"), list)
                or key in json.dumps(data, ensure_ascii=False)):
            raise ValueError
        return data
    except PublicSourceError:
        raise
    except Exception as exc:
        # Do not surface request headers, remote error text or the query URL.
        raise classify(exc) from None


def search_rows(platform, term, scoped_query, transport):
    if (platform not in _DOMAINS or len(term) > 200 or not term.strip()
            or PRIVATE_TEXT.search(unquote(term))
            or re.search(r"(?i)[\x00-\x1f]|(?:site|inurl|url|domain|filetype|https?)\s*:", unquote(term))):
        raise PublicSourceError("invalid_query", "Supply public keywords without URLs or search operators.")
    data = _call(transport, params={"query": scoped_query, "include_domains": _DOMAINS[platform]})
    if data.get("query", scoped_query) != scoped_query:
        raise PublicSourceError("public_parse_failed", "Search response did not match the query.")
    rows = []
    for row in data["results"][:50]:
        if not isinstance(row, dict):
            continue
        url = _candidate(row.get("url"), platform)
        title, snippet = row.get("title"), row.get("snippet") or ""
        if (url and isinstance(title, str) and title.strip() and isinstance(snippet, str)
                and not PRIVATE_TEXT.search(title + " " + snippet) and not access_prompt(title)):
            rows.append({"url": url, "title": title[:500], "description": snippet[:2000]})
    return rows


def _same_page(url: str, destination: str) -> bool:
    """Check a returned URL against an already validated candidate. Never follow it."""
    if (not isinstance(destination, str) or not destination.startswith("https://")
            or len(destination) > 2048 or re.search(r"[\s\\#\x00-\x1f]", destination)):
        return False
    if destination == url:
        return True
    try:
        initial, final = urlsplit(url), urlsplit(destination)
    except ValueError:
        return False
    if (initial.scheme != "https" or initial.query != final.query or destination.endswith("?")
            or initial.path.removesuffix("/") != final.path.removesuffix("/")
            or final.path.endswith("//")):
        return False
    # Compare authorities, not just hostname: no credentials or port changes.
    if initial.netloc in {"www.linkedin.com", "linkedin.com"}:
        return bool(not final.query and re.fullmatch(r"(?:www\.|[a-z]{2}\.)?linkedin\.com", final.netloc))
    base = initial.netloc.removeprefix("www.")
    return base in _WWW_ALIASES and final.netloc in {base, "www." + base}


def _machine_response(text: str) -> bool:
    """Reject JSON envelopes, even in a quoted or fenced Markdown block."""
    return bool(re.search(r'(?m)^[ \t>#*\ufeff]*[\[{]\s*(?:[{\[]|"[^"\n]{1,120}"\s*[:,\]])', text)
                or re.search(r'(?i)"(?:request_id|error_msg|error_code)"\s*:', text))


def _supported_by_hit(text, item, term):
    if not term or _term_position(text, term) >= 0:
        return True
    # If only the title matches (e.g. an account name), the page must also
    # corroborate the original hit. Never discard the sole matching snippet.
    if "title" not in item.extra.get("match_fields", []):
        return False

    def anchors(value):
        words = re.findall(r"[a-z0-9]{5,}|[\u3400-\u9fff]{5}", without_links(value or "").casefold())
        return set(words) - {"about", "their", "there", "these", "other", "which", "would", "video",
                             "reels", "instagram", "tiktok", "threads", "facebook", "reddit", "linkedin",
                             "report", "today", "posts", "follow", "share", "comments"}

    title, snippet = anchors(item.title), anchors(item.text)
    shared = anchors(text) & (title | snippet)
    return len(shared) >= 2 or bool(shared & title & snippet)


def _excerpt(row, url, title):
    # The service can return navigation, challenge pages and login prompts
    # with a 200. Never promote these to a post body or transcript.
    if (not _same_page(url, row.get("final_url", url)) or row.get("format", "markdown") != "markdown"
            or row.get("status_code", 200) != 200 or row.get("error")):
        return None
    text = row.get("text")
    if (not isinstance(text, str) or access_prompt(text) or _GATE.search(text)
            or PRIVATE_TEXT.search(unquote(text)) or _machine_response(text)):
        return None
    text = re.sub(r"!?\[([^\]\n]{0,500})\]\([^)\n]+\)", r"\1", text)
    # TikTok can append an unlabelled recommendation feed to the caption.
    caption_only = urlsplit(url).hostname in {"tiktok.com", "www.tiktok.com"}
    paragraphs = []
    seen = set()
    for raw in without_links(text).splitlines():
        line = raw.strip(" #\t>*-")
        if re.fullmatch(r"(?i)comments?|reply|more posts(?: from .+)?|no comments yet\.?|more relevant posts|related posts|recommended|"
                        r"similar posts|more from .{1,128}|相关推荐|更多动态|评论区", line):
            break
        if caption_only and line == title:
            break
        if (line == title or len(re.findall(r"\w", line)) < 24
                or re.match(r"(?i)law enforcement guidelines$|never miss a post from |"
                            r"sorry, we['’]re having trouble playing this video", line)
                or re.search(r"(?i)privacy policy|terms of (?:service|use)|how youtube works|"
                             r"sign up (?:for|to)|join now|cookie policy|使用条款|隐私政策", line)):
            continue
        # Some pages repeat the entire caption immediately before viewer replies.
        if line in seen:
            break
        seen.add(line)
        paragraphs.append(line)
        if caption_only:
            break
    text = clean_text("\n".join(paragraphs))
    return text[:8000] if text and len(text) >= 60 else None


def enrich(items, limit, transport, attempts, pool, *, term):
    name = "tinyfish-fetch"
    targets = {}
    for item in items:
        if len(targets) >= limit:
            break
        url = item.canonical_url
        if (item.extra.get("public_source") == "tinyfish" and url and _candidate(url, item.platform) == url):
            targets[url] = item
    if not targets:
        return []
    wait = pool.remaining(name)
    if wait:
        record(attempts, name, "cooldown", wait=wait)
        return ["body_unavailable"]
    try:
        data = _call(transport, urls=list(targets))
        if not isinstance(data.get("errors"), list):
            raise ValueError
        results = {}
        for group in ("results", "errors"):
            for row in data[group]:
                if not isinstance(row, dict) or not isinstance(row.get("url"), str) or row["url"] not in targets:
                    raise ValueError
                url = row["url"]
                results[url] = None if group == "errors" or url in results else _excerpt(row, url, targets[url].title)
        pool.mark_ok(name)
    except Exception as exc:
        failure = classify(exc)
        if failure.code in {"public_quota_exhausted", "public_search_limited"}:
            pool.mark_limited(name, failure.delay)
        record(attempts, name, failure.code, wait=pool.remaining(name))
        return ["body_unavailable"]
    count = 0
    for url, text in results.items():
        item = targets[url]
        if text and _supported_by_hit(text, item, term):
            item.text = text
            item.extra.update(public_source=name, content_scope="extracted_text", usage_restricted=True)
            count += 1
    record(attempts, name, "ok" if count else "body_unavailable", count)
    return (["third_party_text"] if count else []) + (["body_unavailable"] if count < len(targets) else [])
