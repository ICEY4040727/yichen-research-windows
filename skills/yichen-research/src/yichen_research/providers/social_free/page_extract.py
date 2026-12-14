"""Verify individual public pages from the existing anonymous discovery service."""
from __future__ import annotations

import json
import re
import unicodedata
from typing import Optional

from ...core.interface import NormalizedItem
from ...core.normalize import clean_text
from .discovery import EXA_FREE_MCP_URL, PublicSourceError, _query_exa_free_mcp, _rpc_texts, _term_position
from .free_state import retry_after
from .http_utils import HttpTransport, PRIVATE_TEXT
from .public_data import require
from .quality import without_links

# Reconstruct public permalinks from narrow identifiers. Never accept an arbitrary
# fetch URL, query parameters, fragments, credentials or an access-bearing share.
_PERMALINKS = {
    "douyin": re.compile(r"https://www\.douyin\.com/note/([0-9]{17,22})/?"),
    "zhihu": re.compile(r"https://zhuanlan\.zhihu\.com/p/([0-9]{1,22})/?"),
    "xiaohongshu": re.compile(r"https://www\.(?:rednote\.com/(?:(?:zh|zh-cn|en)/)?discovery/item"
                              r"|xiaohongshu\.com/(?:explore|discovery/item))/([a-f0-9]{24})/?"),
}
_GATE = re.compile(
    r"登录后|请先登录|扫码登录|验证码|安全验证|访问异常|访问受限|内容(已失效|不存在)|此内容无法|"
    r"即将进入小红书|打开小红书|请打开.*?app|拖动滑块|页面不存在|请求异常|浏览器验证|"
    r"安全检查|验证后继续|完成验证|点击.*登录|内容已下架|作品已删除|该作品不存在|页面已删除|请登录|"
    r"captcha|access denied|forbidden|sign in to|log in to|sign up with|not found|security check|just a moment", re.I)
_END = re.compile(r"^(?:发布于|编辑于|赞同\s*\d|收藏\s*\d|申请转载|相关问题|相关推荐|热门推荐|"
                  r"评论区|全部评论|更多笔记|举报|内容摘自|继续阅读|Read more|More like this|共\s*\d+\s*条评论|"
    r"你可能还喜欢|你可能感兴趣|大家都在搜|相关推荐|猜你喜欢|更多作品|其他人还看了|展开全部|"
                  r"评论\s*\d|展开更多|[0-9]+ 条评论|文章被以下专栏收录)")


_COMMENTS = re.compile(
    r"(?:(?:全部|热门|最新|精选)?评论(?:区)?(?:\s*[（(]?\s*\d+\s*[)）]?)?|(?:共\s*)?\d+\s*条评论|"
    r"(?:all |top |popular |newest )?comments?(?:\s*\(\d+\))?|\d+\s+comments?)\s*[：:]?", re.I)


def _plain(line: str) -> str:
    """Drop linked cards and URL targets before testing the body or a search term."""
    return without_links(re.sub(r"!?\[[^\]\n]*\]\([^)\n]*\)", " ", line)).strip()


def page_url(platform: str, url: str) -> Optional[str]:
    pattern = _PERMALINKS.get(platform)
    match = pattern.fullmatch(url) if pattern else None
    if not match:
        return None
    if platform != "xiaohongshu":
        return url.rstrip("/")
    return "https://www.rednote.com/discovery/item/" + match[1]


def _page(url: str, transport: HttpTransport) -> str:
    args = {"name": "web_fetch_exa", "arguments": {"urls": [url], "maxCharacters": 10000}}
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": args}).encode()
    resp = transport("POST", EXA_FREE_MCP_URL, {"Content-Type": "application/json",
                     "Accept": "application/json, text/event-stream"}, payload, 18.0, False)
    delay = retry_after(resp.headers)
    try:
        chunks = _rpc_texts(resp.status, resp.text())
    except PublicSourceError as exc:
        if delay is not None or resp.status in {402, 429}:
            raise PublicSourceError("public_search_limited", "Page read quota unavailable.", delay=delay) from None
        raise
    require(len(chunks) == 1, "public_parse_failed")
    return chunks[0]


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).casefold()


def _prose(text: str, title: str) -> str:
    """Count prose, excluding link cards, repeated headings, addresses and standalone tags."""
    value = unicodedata.normalize("NFKC", text)
    value = re.sub(r"!?\[[^\]\n]*\]\([^\)\n]*\)|(?:https?://|[#@])\S+", " ", value)
    return "".join(re.findall(r"\w", _compact(value).replace(_compact(title), "")))


def _note_caption(title: str, lines: list, term: str) -> Optional[str]:
    """A note's longer caption follows its own timestamp. Ignore tags, comments and related cards."""
    if (len(lines) < 2 or not re.fullmatch(r"发布时间[：:]\s*\d{4}-\d\d-\d\d \d\d:\d\d", lines[0])
            or not lines[1].startswith("# ")):
        return None
    caption = clean_text(_plain(lines[1][2:]))
    if not caption or _term_position(caption, term) < 0:
        return None
    prefix = _compact(title)
    body = _compact(caption)
    if len(prefix) < 8 or not body.startswith(prefix):
        return None
    # Discovery titles can be truncated. Require substantive, independent prose beyond them.
    chars = _prose(caption, title)
    if (len(chars) < 18 or len(set(chars)) < 8 or chars in prefix or _GATE.search(caption)
            or re.search(r"大家都在搜|相关推荐|你可能还喜欢|更多作品", caption)):
        return None
    return caption


def references(query: str, limit: int, transport: HttpTransport) -> list:
    """Discovery only. Share the primary index's retry window with page reads."""
    require(query and not PRIVATE_TEXT.search(query), "invalid_target")
    delay = None

    def probe(*args):
        nonlocal delay
        result = transport(*args)
        delay = retry_after(result.headers)
        if result.status in {402, 429}:
            raise PublicSourceError("public_search_limited", "Link search unavailable.", delay=delay)
        return result

    try:
        return _query_exa_free_mcp(query, limit=limit, transport=probe)
    except PublicSourceError as exc:
        if delay is not None:
            raise PublicSourceError("public_search_limited", "Link search unavailable.", delay=delay) from None
        raise


def notes(term: str, limit: int, transport: HttpTransport) -> tuple:
    """Use a second content type for the same query. Highlights only rank candidates."""
    if not term or PRIVATE_TEXT.search(term):
        return [], {}, {}
    rows = references("site:douyin.com/note " + term, limit, transport)
    ranked = {}
    for row in rows:
        url = page_url("douyin", row.get("url") or "")
        title = (row.get("title") or "").removesuffix(" - 抖音").strip()
        lines = [s.strip() for s in (row.get("description") or "").splitlines() if s.strip()]
        if not url or not lines or _compact(lines[0]) != _compact(title + " - 抖音"):
            continue
        candidate = _note_caption(title, lines[1:], term)
        if candidate:
            ranked[url] = (len(candidate), NormalizedItem(
                "social", "social_free", "douyin", "search_hit", url, title=title,
                extra={"content_scope": "snippet"}))
    return [hit for _, hit in sorted(ranked.values(), key=lambda x: -x[0])][:limit], {}, {}


def _article(platform: str, url: str, raw: str, term: str = "") -> tuple:
    """Accept the body region, never the search highlight, repeated heading or navigation."""
    lines = [x.strip() for x in raw.splitlines() if x.strip()]
    require(len(lines) >= 4 and lines[0].startswith("# ") and lines[1].startswith("URL: ")
            and sum(s.startswith("URL:") for s in lines) == 1, "public_parse_failed")
    require(page_url(platform, lines[1][5:].strip()) == url)
    require(not _GATE.search(raw) and not PRIVATE_TEXT.search(raw), "public_access_required")
    heading = lines[0][2:].strip()
    suffix = {"zhihu": "知乎", "xiaohongshu": "(?:rednote|小红书)", "douyin": "抖音"}[platform]
    title = re.sub(r"\s+-\s+" + suffix + "$", "", heading, flags=re.I).strip()
    require(title and title != heading, "public_parse_failed")
    start = 2
    while start < len(lines) and lines[start].startswith(("Published: ", "Author: ")):
        start += 1
    require(start < len(lines) and _compact(lines[start]) == _compact(heading), "public_parse_failed")
    start += 1
    if platform == "douyin":
        require(heading.endswith(" - 抖音"), "public_parse_failed")
        caption = _note_caption(title, lines[start:], term)
        require(caption, "empty_result")
        return title, caption
    if platform == "zhihu":
        require(start < len(lines) and lines[start].startswith("# ")
                and _compact(lines[start][2:]) == _compact(title), "public_parse_failed")
    else:
        require(start < len(lines) and re.fullmatch(r"©\s*\d{4}\s+rednote", lines[start], re.I),
                "public_parse_failed")
    body = []
    for line in lines[start + 1:]:
        plain = line.lstrip("# ").strip()
        if (_END.match(plain) or _COMMENTS.fullmatch(plain.strip("*_ "))
                or line.startswith(("---", "URL:", "# ", "Highlights:"))):
            break
        if (_compact(plain) in {_compact(title), _compact(heading)} or not plain
                or re.fullmatch(r"(?:https?://\S+|!\[.*\]\(.*\)|\d{4}-\d{2}-\d{2}.*)", line)):
            continue
        body.append(_plain(line))
    text = clean_text("\n".join(body), max_chars=10000)
    require(text and len(_prose(text, title)) >= 16, "empty_result")
    return title, text


def read(hit: NormalizedItem, transport: HttpTransport, term: str = "") -> tuple:
    url = page_url(hit.platform, hit.canonical_url or "")
    require(url, "invalid_target")
    key = url.rsplit("/", 1)[1]
    require(not hit.item_id or hit.item_id == key)
    title, text = _article(hit.platform, url, _page(url, transport), term)
    extra = {"content_scope": "extracted_text", "public_source": "exa-page"}
    if hit.title:
        hint = re.sub(r"\s+-\s+(?:知乎|小红书|rednote|抖音)$", "", hit.title, flags=re.I)
        require(_compact(title) == _compact(hint))
    if hit.platform == "douyin":
        extra["work_type"] = "note"
    return [NormalizedItem("social", "social_free", hit.platform, "post", url, item_id=key,
                           title=title, text=text, extra=extra)], {}, {
        "backend": "exa_page", "warnings": ["third_party_text"],
    }
