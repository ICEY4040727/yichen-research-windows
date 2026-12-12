"""Step-1 Upgrade: Keyless public web site-discovery engine, mirror failover pool,
and per-platform anti-ban rate pacer (100% Python stdlib, zero API keys).

Key capabilities:
1. Keyless dual-active discovery (`You.com Free MCP` + `Exa Free MCP` over pure stdlib HTTP):
   discovers real deep content URLs on closed platforms that block anonymous in-app search
   (Xiaohongshu/RedNote, Zhihu, WeChat OA, Douyin, Instagram, Facebook, Threads, global Reddit, LinkedIn),
   strictly filtering results via ``detect_platform_from_url`` and rejecting login/home stubs.
2. ``MirrorHealthPool``: remembers transient mirror failures (Nitter, NewsNow, TopHub) and
   automatically fails over to healthy backup endpoints during a 15-minute cooldown window.
3. ``PlatformPacer``: spaces consecutive requests to sensitive hosts (e.g. LinkedIn >=5s, Zhihu >=1.8s).
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, TypeVar

from ...core.interface import NormalizedItem
from ...core.normalize import clean_text, extract_metrics, normalize_timestamp
from .catalog import SITE_QUERY_TEMPLATES, detect_platform_from_url, normalize_platform
from .http_utils import HttpTransport, default_http_transport

T = TypeVar("T")

YOU_FREE_MCP_URL = "https://api.you.com/mcp/free"
EXA_FREE_MCP_URL = "https://mcp.exa.ai/mcp"


class PublicSourceError(RuntimeError):
    """A classified public failure whose message is safe for CLI diagnostics."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def channels_share_id(url: str) -> Optional[str]:
    """Only a share URL identifies a feed. Generic id parameters also occur on login pages."""
    try:
        p = urllib.parse.urlsplit(url.strip())
        if p.scheme not in {"https", "http"} or p.username is not None or p.port is not None:
            return None
    except ValueError:
        return None
    if p.hostname == "weixin.qq.com":
        match = re.fullmatch(r"/sph/([A-Za-z0-9_-]{1,128})/?", p.path)
        return match.group(1) if match else None
    if p.hostname == "channels.weixin.qq.com" and p.path.rstrip("/") == "/finder-preview/pages/sph":
        ids = urllib.parse.parse_qs(p.query, keep_blank_values=True).get("id", [])
        if len(ids) == 1 and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", ids[0]):
            return ids[0]
    return None


class MirrorHealthPool:
    """Thread-safe in-memory circuit breaker for community mirrors and backup endpoints."""

    def __init__(self, cooldown_sec: float = 900.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.cooldown_sec = cooldown_sec
        self._clock = clock
        self._failed_until: Dict[str, float] = {}
        self._limited_until: Dict[str, float] = {}
        self._lock = threading.Lock()

    def is_healthy(self, endpoint: str) -> bool:
        now = self._clock()
        with self._lock:
            until = self._failed_until.get(endpoint, 0.0)
            if until and now >= until:
                self._failed_until.pop(endpoint, None)
                return True
            return until == 0.0

    def mark_limited(self, endpoint: str) -> None:
        with self._lock:
            until = self._clock() + self.cooldown_sec
            self._limited_until[endpoint] = self._failed_until[endpoint] = until

    def limited(self, endpoint: str) -> bool:
        with self._lock:
            return self._limited_until.get(endpoint, 0.0) > self._clock()

    def mark_failed(self, endpoint: str) -> None:
        with self._lock:
            self._failed_until[endpoint] = self._clock() + self.cooldown_sec

    def mark_ok(self, endpoint: str) -> None:
        with self._lock:
            self._failed_until.pop(endpoint, None)

    def ordered(self, candidates: Sequence[str]) -> List[str]:
        """Return healthy mirrors first, keeping cooled-down mirrors at the tail as last resort."""
        healthy = [c for c in candidates if self.is_healthy(c)]
        cooled = [c for c in candidates if not self.is_healthy(c)]
        return healthy + cooled

    def snapshot(self) -> Dict[str, float]:
        now = self._clock()
        with self._lock:
            return {k: round(max(0.0, v - now), 1) for k, v in self._failed_until.items() if v > now}


class PlatformPacer:
    """Polite per-platform request spacing to prevent IP rate-limit bans (429 / 40352 / 999)."""

    DEFAULT_INTERVALS: Dict[str, float] = {
        "linkedin": 5.0,
        "zhihu": 1.8,
    }

    def __init__(
        self,
        intervals: Optional[Dict[str, float]] = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.intervals = dict(self.DEFAULT_INTERVALS if intervals is None else intervals)
        self._clock = clock
        self._sleep = sleeper
        self._last_call: Dict[str, float] = {}
        self._lock = threading.Lock()

    def wait(self, platform: str, *, enabled: bool = True) -> float:
        """Sleep if needed so consecutive calls to ``platform`` respect its minimum spacing."""
        if not enabled:
            return 0.0
        min_gap = self.intervals.get(platform, 0.0)
        if min_gap <= 0:
            return 0.0
        with self._lock:
            now = self._clock()
            prev = self._last_call.get(platform)
            wait_sec = 0.0
            if prev is not None and (now - prev) < min_gap:
                wait_sec = min_gap - (now - prev)
            if wait_sec > 0:
                self._sleep(wait_sec)
                now = self._clock()
            self._last_call[platform] = now
            return wait_sec


GLOBAL_MIRROR_POOL = MirrorHealthPool()
GLOBAL_PACER = PlatformPacer()


_CONTENT_PATHS = {
    "bilibili": r"/video/(?:BV[\w-]+|av\d+)",
    "weibo": r"/(?:\d{3,}/[a-z0-9]{7,14}|(?:2/)?detail/\d+|status/[a-z0-9]+)",
    "wechat": r"/s/[\w-]+",
    "zhihu": r"/(?:question/\d+(?:/answer/\d+)?|p/\d+|story/\d+|pin/\d+)",
    "douyin": r"/(?:share/)?(?:video|note)/\d+",
    "xiaohongshu": r"/(?:(?:en|zh|zh-cn)/)?(?:explore|discovery/item)/[a-f0-9]+",
    "kuaishou": r"/(?:short-video|fw/photo|fw/long-video)/[\w-]+",
    "youtube": r"/(?:shorts|live|embed)/[\w-]{11}",
    "reddit": r"/(?:r/[\w-]+/)?comments/[a-z0-9]+(?:/[^?#]*)?",
    "x": r"/(?:[\w]+|i/web)/status/\d+(?:/(?:photo|video)/\d+)?",
    "tiktok": r"/(?:@[\w.-]+/)?(?:video|photo)/\d+",
    "linkedin": r"/(?:(?:posts|pulse)/[^/]+|(?:embed/)?feed/update/urn:li:[^/]+)",
    "instagram": r"/(?:[\w.]+/)?(?:p|reel|tv)/[\w-]+",
    "facebook": (r"/(?:(?:groups/)?[^/]+/)?(?:posts|videos|reel|permalink)/"
                 r"(?:[^/]+/)?(?:\d+|pfbid[a-z0-9]+)"),
    "threads": r"/(?:@[\w.]+/post|t)/[\w-]+(?:/[^/]+)?",
}
_PROFILE_PATHS = {
    "weibo": r"/u/\d+", "linkedin": r"/in/[^/]+", "reddit": r"/(?:user|u)/[\w-]+",
    "bilibili": r"/\d+", "tiktok": r"/@[\w.-]+", "threads": r"/@[\w.]+",
}
_QUERY_ID_KEYS = {
    "wechat": ("__biz", "mid", "idx", "sn"), "facebook": ("v", "story_fbid", "fbid"),
    "youtube": ("v",), "xiaohongshu": ("topic",),
}


def is_deep_platform_content_url(url: str, expected_platform: str, search_type: str = "content") -> bool:
    """Match the requested kind of public object, not just its parent domain."""
    if not url or re.search(r"[\s\\\x00-\x1f]", url):
        return False
    try:
        p = urllib.parse.urlsplit(url)
        if p.scheme not in ("http", "https") or not p.hostname or p.username is not None or p.port is not None:
            return False
        if detect_platform_from_url(url) != expected_platform:
            return False
    except ValueError:
        return False
    host = p.hostname
    if host.startswith(("creator.", "business.", "ads.", "developer.", "open.", "app.", "passport.", "login.")):
        return False
    path = p.path.rstrip("/")
    if not path or re.search(r"/(?:login|signup|auth|accounts|help|privacy|settings|\.{1,2})(?:[./]|$)", path, re.I):
        return False
    params = urllib.parse.parse_qs(p.query, keep_blank_values=True)

    def param(key: str, pattern: str = r"[\w=-]+") -> bool:
        values = params.get(key, [])
        return len(values) == 1 and re.fullmatch(pattern, values[0]) is not None

    if search_type in {"user", "account", "profile"}:
        if expected_platform == "bilibili" and host != "space.bilibili.com":
            return False
        pattern = _PROFILE_PATHS.get(expected_platform)
        return bool(pattern and re.fullmatch(pattern, path, re.I))
    if expected_platform == "wechat_channels":
        return bool(channels_share_id(url))
    if expected_platform == "wechat" and path == "/s":
        return all(param(k) for k in _QUERY_ID_KEYS["wechat"])
    if expected_platform == "weibo" and path.lower().endswith(("/profile", "/home")):
        return False
    if expected_platform == "facebook" and path in ("/watch", "/permalink.php", "/story.php", "/photo", "/photo.php"):
        key = "v" if path == "/watch" else "fbid" if path.startswith("/photo") else "story_fbid"
        return param(key, r"(?:\d+|pfbid[\w-]+)")
    if expected_platform == "youtube":
        if path == "/watch":
            return param("v", r"[\w-]{11}")
        if host == "youtu.be":
            return bool(re.fullmatch(r"/[\w-]{11}", path))
    if expected_platform == "linkedin":
        if search_type == "company":
            return bool(re.fullmatch(r"/company/[^/]+", path))
        if search_type == "jobs":
            return bool(re.fullmatch(r"/jobs/view/[^/]*\d{7,}", path))
    if expected_platform == "xiaohongshu" and search_type == "topic":
        return bool(re.fullmatch(r"/(?:(?:zh|en)/)?(?:trends|topic)", path) and param("topic")
                    or re.fullmatch(r"/(?:(?:zh|en)/)?(?:topic|beauty|travel|foodie|kpop|drama)/[^/]+", path))
    pattern = _CONTENT_PATHS.get(expected_platform)
    return bool(pattern and re.fullmatch(pattern, path, re.I))


def _content_identity(url: str, platform: str) -> tuple:
    """Track resource identifiers separately from the working URL and its access parameters."""
    p = urllib.parse.urlsplit(url)
    path = p.path.rstrip("/")
    if platform == "wechat_channels":
        return (platform, channels_share_id(url))
    if platform == "xiaohongshu" and ("/discovery/item/" in path or "/explore/" in path):
        return (platform, path.split("/")[-1])
    if platform == "threads" and "/post/" in path:
        return (platform, path.split("/post/")[1].split("/")[0])
    if platform == "x" and "/status/" in path:
        return (platform, path.split("/status/")[1].split("/")[0])
    if platform == "reddit" and "/comments/" in path:
        return (platform, path.split("/comments/")[1].split("/")[0].lower())
    params = urllib.parse.parse_qs(p.query)
    if platform == "youtube":
        return (platform, params["v"][0] if path == "/watch" else path.split("/")[-1])
    return (platform, path, tuple((k, params[k][0]) for k in _QUERY_ID_KEYS.get(platform, ()) if k in params))


def build_site_discovery_query(platform: str, query: str, search_type: str = "content") -> str:
    """Build a targeted site-scoped search query leveraging platform SEO whitelist paths."""
    plat = normalize_platform(platform)
    templates = SITE_QUERY_TEMPLATES.get(plat) or {}
    st = (search_type or "content").lower()
    if plat == "reddit":
        sub = re.fullmatch(r"(r/[A-Za-z0-9_]+)(?:\s+(.*))?", query, re.I)
        if sub:
            return f"site:reddit.com/{sub.group(1)}/comments/ {sub.group(2) or ''}".strip()
    if plat == "weibo" and st == "collection" and query.isdecimal():
        return f"site:weibo.com/{query}/"
    if st in {"user", "account", "profile"} and "profile" in templates:
        prefix = templates["profile"]
    elif st == "company" and "company" in templates:
        prefix = templates["company"]
    elif st == "jobs" and "jobs" in templates:
        prefix = templates["jobs"]
    elif st == "topic" and "topic" in templates:
        prefix = templates["topic"]
    elif plat == "xiaohongshu":
        # Prefer rednote.com/discovery/item first because rednote.com robots.txt welcomes search engines!
        prefix = "(site:rednote.com/discovery/item OR site:xiaohongshu.com/explore)"
    else:
        prefix = templates.get("default", "")
    return f"{prefix} {query}".strip()


def _extract_mcp_json_objects(raw_text: str) -> List[Dict[str, Any]]:
    """Parse either plain JSON or SSE `data: {...}` frames returned by Streamable HTTP MCP servers."""
    stripped = raw_text.strip()
    if not stripped:
        return []
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
            return [obj] if isinstance(obj, dict) else []
        except ValueError:
            pass
    objs: List[Dict[str, Any]] = []
    for line in stripped.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            chunk = line[5:].strip()
            if not chunk or not chunk.startswith("{"):
                continue
            try:
                obj = json.loads(chunk)
                if isinstance(obj, dict):
                    objs.append(obj)
            except ValueError:
                continue
    return objs


_RATE_MESSAGE = re.compile(
    r"(?:rate[ _-]?limit|quota|too many requests|usage limit|limit (?:reached|exceeded)|resource.exhausted|\b429\b|限额|频率过高)",
    re.I,
)
_EMPTY_MESSAGE = re.compile(r"(?:no (?:search |relevant )?results?(?: (?:were )?found)?|0 results?)[.!\s]*", re.I)
_PARSE_ERROR = "The public search response could not be parsed. Try again after checking the service."
_UNAVAILABLE = "Public search is unavailable. Check access or use a public link directly."
_LIMITED = "The public search service is rate limited. Wait for its limit to reset or use a public link directly."


def _service_failure(detail: Any) -> PublicSourceError:
    if _RATE_MESSAGE.search(str(detail)[:3000]):
        return PublicSourceError("public_search_limited", _LIMITED)
    return PublicSourceError("public_search_unavailable", _UNAVAILABLE)


def _rpc_texts(status: int, text: str) -> List[str]:
    """SSE notifications are not results. Discard provider errors after classifying them."""
    if status != 200:
        raise _service_failure(status)
    chunks: List[str] = []
    for frame in _extract_mcp_json_objects(text):
        if frame.get("id") not in (None, 1, "1"):
            continue
        if frame.get("error") is not None:
            raise _service_failure(frame["error"])
        result = frame.get("result")
        if not isinstance(result, dict) or frame.get("method") or ("id" in frame and frame["id"] is None):
            continue
        if result.get("isError") or result.get("error"):
            raise _service_failure(result)
        content = result.get("content")
        if not isinstance(content, list):
            continue
        for item in content:
            if not isinstance(item, dict) or item.get("type") != "text":
                continue
            raw = item.get("text")
            if not isinstance(raw, str) or not raw.strip():
                continue
            raw = raw.strip()
            if not raw.startswith(("Title:", "{")) and _RATE_MESSAGE.search(raw[:300]):
                raise _service_failure(raw)
            chunks.append(raw)
    if not chunks:
        raise PublicSourceError("public_parse_failed", _PARSE_ERROR)
    return chunks


def _structured_results(text: str) -> List[Dict[str, Any]]:
    try:
        parsed = json.loads(text)
    except ValueError:
        raise PublicSourceError("public_parse_failed", _PARSE_ERROR) from None
    if not isinstance(parsed, dict):
        raise PublicSourceError("public_parse_failed", _PARSE_ERROR)
    if parsed.get("error") or parsed.get("errors") or parsed.get("isError"):
        raise _service_failure(parsed)
    results = parsed.get("results", parsed)
    web = results.get("web") if isinstance(results, dict) else results
    if not isinstance(web, list) or any(not isinstance(w, dict) or not w.get("url") for w in web):
        if _RATE_MESSAGE.search(str(parsed.get("message", ""))):
            raise _service_failure(parsed["message"])
        raise PublicSourceError("public_parse_failed", _PARSE_ERROR)
    rows = []
    for entry in web:
        snippets = entry.get("snippets")
        desc = entry.get("description") or entry.get("text") or (
            " ".join(str(s) for s in snippets if s) if isinstance(snippets, list) else "")
        rows.append({
            "url": str(entry["url"]).strip(),
            "title": str(entry.get("title") or "").strip(),
            "description": str(desc).strip(),
            "published": entry.get("page_age") or entry.get("published_date") or entry.get("publishedDate"),
            "author": None,
        })
    return rows


_EXA_HEADER_RE = re.compile(
    r"(?m)^Title:\s*(?P<title>[^\n]*)\n"
    r"URL:\s*(?P<url>[^\n]*)\n"
    r"(?:Published:\s*(?P<published>[^\n]*)\n)?"
    r"(?:Author:\s*(?P<author>[^\n]*)\n)?"
    r"Highlights:\n"
)


def _query_exa_free_mcp(
    full_query: str,
    *,
    limit: int,
    transport: HttpTransport,
) -> List[Dict[str, Any]]:
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "web_search_exa",
                "arguments": {
                    "query": full_query,
                    "numResults": min(max(limit * 2, 6), 15),
                },
            },
        },
        ensure_ascii=False,
    ).encode("utf-8")
    resp = transport(
        "POST",
        EXA_FREE_MCP_URL,
        {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
        body,
        18.0,
        True,
    )
    chunks = _rpc_texts(resp.status, resp.text())
    if all(c.startswith("{") for c in chunks):
        return [item for c in chunks for item in _structured_results(c)]
    joined = "\n".join(chunks).replace("\r\n", "\n")
    if _EMPTY_MESSAGE.fullmatch(joined):
        return []
    matches = list(_EXA_HEADER_RE.finditer(joined))
    if not matches:
        raise PublicSourceError("public_parse_failed", _PARSE_ERROR)
    rows: List[Dict[str, Any]] = []
    for idx, m in enumerate(matches):
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(joined)
        snippet = re.sub(r"\n\s*---\s*$", "", joined[m.end() : end].strip()).strip()
        pub = (m.group("published") or "").strip()
        auth = (m.group("author") or "").strip()
        rows.append(
            {
                "url": m.group("url").strip(),
                "title": m.group("title").strip(),
                "description": snippet,
                "published": None if pub in {"", "N/A"} else pub,
                "author": None if auth in {"", "N/A"} else auth,
            }
        )
    return rows


def _query_you_free_mcp(
    full_query: str,
    *,
    limit: int,
    transport: HttpTransport,
) -> List[Dict[str, Any]]:
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "you-search",
                "arguments": {
                    "query": full_query,
                    "count": min(max(limit * 2, 6), 15),
                    "extraction": "none",
                },
            },
        },
        ensure_ascii=False,
    ).encode("utf-8")
    resp = transport(
        "POST",
        YOU_FREE_MCP_URL,
        {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
        body,
        18.0,
        False,
    )
    if resp.status in {301, 302, 307, 308} and resp.headers.get("location"):
        next_url = urllib.parse.urljoin(YOU_FREE_MCP_URL, resp.headers["location"])
        location = urllib.parse.urlsplit(next_url)
        if location.scheme != "https" or location.netloc != "api.you.com":
            raise PublicSourceError("public_search_unavailable", _UNAVAILABLE)
        resp = transport(
            "POST",
            next_url,
            {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
            body,
            18.0,
            False,
        )
    rows = []
    for chunk in _rpc_texts(resp.status, resp.text()):
        if not _EMPTY_MESSAGE.fullmatch(chunk):
            rows.extend(_structured_results(chunk))
    return rows


def query_term(platform: str, query: str, search_type: str) -> str:
    """Exclude the structural part of an author or subreddit query."""
    if search_type == "collection":
        return ""
    if platform == "reddit":
        query = re.sub(r"^r/[A-Za-z0-9_]+(?:\s+|$)", "", query, flags=re.I)
    return query.strip().strip('"').lstrip("@#").strip()


def _term_position(text: str, term: str) -> int:
    if not term:
        return -1
    if len(term) <= 3 and term.isascii() and term.isalnum():
        match = re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", text, re.I)
        return match.start() if match else -1
    return text.casefold().find(term.casefold())


def label_query_match(item: NormalizedItem, term: str) -> None:
    if term:
        found = any(_term_position(field or "", term) >= 0 for field in (item.title, item.text, item.author_name))
        item.extra["query_match"] = "literal" if found else "unverified"


def _snippet(value: Any, term: str) -> Optional[str]:
    text = clean_text(value)
    if not text or len(text) <= 500:
        return text
    pos = _term_position(text, term)
    start = min(max(0, pos - 110), len(text) - 498) if pos + len(term) > 499 else 0
    return ("…" if start else "") + text[start:start + 498] + ("…" if start + 498 < len(text) else "")


def discover_platform_links(
    platform: str,
    query: str,
    *,
    search_type: str = "content",
    limit: int = 10,
    transport: HttpTransport = default_http_transport,
    mirror_pool: MirrorHealthPool = GLOBAL_MIRROR_POOL,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    """Zero-key public search fallback that discovers real deep URLs for any of the 16 platforms."""
    plat = normalize_platform(platform)
    scoped_query = build_site_discovery_query(plat, query, search_type=search_type)
    engines = [
        ("exa_free_mcp", _query_exa_free_mcp),
        ("you_free_mcp", _query_you_free_mcp),
    ]
    ordered_names = mirror_pool.ordered([name for name, _ in engines])
    engine_map = dict(engines)

    term = query_term(plat, query, search_type)
    by_identity: Dict[tuple, NormalizedItem] = {}
    raw_batches: List[Any] = []
    errors: List[PublicSourceError] = []

    subreddit = re.match(r"^(r/[A-Za-z0-9_]+)(?:\s|$)", query, re.I) if plat == "reddit" else None
    for eng_name in ordered_names:
        if mirror_pool.limited(eng_name):
            errors.append(PublicSourceError("public_search_limited", _LIMITED))
            continue
        fn = engine_map[eng_name]
        try:
            rows = fn(scoped_query, limit=limit, transport=transport)
            mirror_pool.mark_ok(eng_name)
            raw_batches.append({"engine": eng_name, "raw_count": len(rows)})
        except Exception as exc:
            failure = exc if isinstance(exc, PublicSourceError) else PublicSourceError(
                "public_search_unavailable", _UNAVAILABLE)
            if failure.code == "public_search_limited":
                mirror_pool.mark_limited(eng_name)
            else:
                mirror_pool.mark_failed(eng_name)
            errors.append(failure)
            continue

        for row in rows:
            url = str(row.get("url") or "").strip()
            if not is_deep_platform_content_url(url, plat, search_type):
                continue
            identity = _content_identity(url, plat)
            if identity in by_identity and by_identity[identity].extra.get("query_match") != "unverified":
                continue
            path = urllib.parse.urlsplit(url).path
            if plat == "weibo" and search_type == "collection" and not path.startswith(f"/{query}/"):
                continue
            if subreddit and not path.lower().startswith(f"/{subreddit.group(1).lower()}/comments/"):
                continue
            metrics, approx, missing = extract_metrics({})
            item = NormalizedItem(
                source_domain="social", provider_id="social_free", platform=plat, item_type="search_hit",
                canonical_url=url, title=clean_text(row.get("title")), text=_snippet(row.get("description"), term),
                extra={"content_scope": "snippet"}, author_name=clean_text(row.get("author")),
                published_at=normalize_timestamp(row.get("published")),
                metrics=metrics, approx_metrics=approx, missing_fields=missing,
            )
            if not (item.title or item.text or item.author_name):
                continue
            label_query_match(item, term)
            if identity not in by_identity or item.extra.get("query_match") == "literal":
                by_identity[identity] = item
        if len(by_identity) >= limit and (not term or any(
                it.extra.get("query_match") == "literal" for it in by_identity.values())):
            break

    matched_items = sorted(by_identity.values(), key=lambda item: item.extra.get("query_match") == "unverified")
    if not matched_items and errors:
        raise next((e for e in errors if e.code == "public_search_limited"), errors[0])
    return (
        matched_items[:limit],
        {"batches": len(raw_batches)},
        {"backend": "public_discovery", "warnings": list(dict.fromkeys(e.code for e in errors))},
    )
