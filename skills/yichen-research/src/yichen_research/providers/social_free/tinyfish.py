"""Opt-in social post discovery and same-search page reads. No SDK, browser or agent."""
from __future__ import annotations

import json
import os
import re
from urllib.parse import unquote, urlencode, urlsplit

from ...core.interface import access_prompt
from ...core.normalize import clean_text
from . import source_policy
from .discovery import PublicSourceError, classify, record, retry_after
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
_GATE = re.compile(r"(?i)verify (?:that )?you are human|access denied|sign in to (?:continue|view)|"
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
    if (not scope or scope.explicit != "tinyfish" or scope.strict or scope.no_index
            or (urls is not None and "tinyfish-fetch" not in scope.allowed)):
        raise PublicSourceError("source_restricted", "TinyFish requires explicit sharing permission.")
    key = os.environ.get("TINYFISH_API_KEY", "")
    if not re.fullmatch(r"[\x21-\x7e]{8,512}", key):
        raise PublicSourceError("missing_credentials", "Configure your own TINYFISH_API_KEY in the environment.")
    headers = {"X-API-Key": key, "Accept": "application/json"}
    try:
        if urls is None:
            response = transport("GET", _SEARCH + "?" + urlencode(params), headers, None, 20, False)
        else:
            headers["Content-Type"] = "application/json"
            payload = dict(urls=urls, format="markdown", links=False, image_links=False,
                           ttl=0, per_url_timeout_ms=12000)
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
    if destination == url:
        return True
    if not isinstance(destination, str) or re.search(r"[\s\\\x00-\x1f]", destination):
        return False
    # LinkedIn may serve the same post from a regional host. Only accept
    # unchanged public post paths, never a redirected login, new ID or query.
    initial, final = urlsplit(url), urlsplit(destination)
    return bool(initial.hostname in {"www.linkedin.com", "linkedin.com"} and final.scheme == "https"
                and re.fullmatch(r"(?:www\.|[a-z]{2}\.)?linkedin\.com", final.netloc)
                and final.path.rstrip("/") == initial.path.rstrip("/") and not final.query and not final.fragment)


def _excerpt(row, url, title):
    # The service can return navigation, challenge pages and login prompts
    # with a 200. Never promote these to a post body or transcript.
    if (not _same_page(url, row.get("final_url", url)) or row.get("format", "markdown") != "markdown"
            or row.get("status_code", 200) != 200 or row.get("error")):
        return None
    text = row.get("text")
    if not isinstance(text, str) or access_prompt(text) or _GATE.search(text) or PRIVATE_TEXT.search(unquote(text)):
        return None
    text = re.sub(r"!?\[([^\]\n]{0,500})\]\([^)\n]+\)", r"\1", text)
    paragraphs = []
    for raw in without_links(text).splitlines():
        line = raw.strip(" #\t>*-")
        if re.fullmatch(r"(?i)comments?|more posts|more relevant posts|related posts|recommended|"
                        r"similar posts|more from .{1,128}|相关推荐|更多动态|评论区", line):
            break
        if (line == title or len(re.findall(r"\w", line)) < 24
                or re.search(r"(?i)privacy policy|terms of (?:service|use)|how youtube works|"
                             r"sign up (?:for|to)|join now|cookie policy|使用条款|隐私政策", line)):
            continue
        paragraphs.append(line)
    text = clean_text("\n".join(paragraphs))
    return text[:8000] if text and len(text) >= 60 else None


def enrich(items, limit, transport, attempts, pool):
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
        if text:
            item = targets[url]
            item.text = text
            item.extra.update(public_source=name, content_scope="extracted_text", usage_restricted=True)
            count += 1
    record(attempts, name, "ok" if count else "body_unavailable", count)
    return (["third_party_text"] if count else []) + (["body_unavailable"] if count < len(targets) else [])
