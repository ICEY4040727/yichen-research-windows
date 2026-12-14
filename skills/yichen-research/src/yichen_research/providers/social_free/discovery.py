"""Public platform search, anonymous reserve index and cross-process rate-limit handling.

The two primary indexes are tried before a keyless reserve. External candidates
do not call any index. Transient transport failures affect in-process ordering,
while a server rate limit suppresses requests until its retry time.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
import threading
import time
import urllib.parse
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, TypeVar

from ...core.interface import NormalizedItem
from ...core.normalize import clean_text, extract_metrics, normalize_timestamp
from .catalog import SITE_QUERY_TEMPLATES, detect_platform_from_url, normalize_platform
from .free_state import FreeState, free_state_path, retry_after
from .quality import literal_post_text, without_links
from .http_utils import HttpResponse, HttpTransport, default_http_transport

T = TypeVar("T")

YOU_FREE_MCP_URL = "https://api.you.com/mcp/free"
EXA_FREE_MCP_URL = "https://mcp.exa.ai/mcp"
ANYSEARCH_PUBLIC_URL = "https://api.anysearch.com/v1/search"


class PublicSourceError(RuntimeError):
    """A classified public failure whose message is safe for CLI diagnostics."""

    def __init__(self, code: str, message: str, *, delay: Optional[int] = None) -> None:
        super().__init__(message)
        self.code = code
        self.delay = delay


def record(attempts: Optional[List[dict]], route: str, outcome: str, count: int = 0,
           *, wait: int = 0) -> None:
    """Only locally assigned labels and counts belong in public diagnostics."""
    if attempts is not None:
        step = {"route": route, "outcome": outcome, "count": count}
        if wait:
            step["retry_after_seconds"] = wait
        attempts.append(step)


def classify(exc: Exception) -> PublicSourceError:
    if isinstance(exc, PublicSourceError):
        return exc
    if any(isinstance(error, TimeoutError) or isinstance(getattr(error, "reason", None), TimeoutError)
           for error in (exc, exc.__cause__)):
        return PublicSourceError("public_timeout", "Public request timed out.")
    if isinstance(exc, (ValueError, KeyError, TypeError, AttributeError, IndexError)):
        return PublicSourceError("public_parse_failed", _PARSE_ERROR)
    return PublicSourceError("public_search_unavailable", _UNAVAILABLE)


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
    """Share rate limits across CLI processes. Keep other mirror failures process-local."""

    def __init__(self, cooldown_sec: float = 900.0, clock: Optional[Callable[[], float]] = None,
                 *, state_dir: Optional[Path] = None) -> None:
        self.cooldown_sec = cooldown_sec
        self.state = FreeState(state_dir) if state_dir is not None else None
        self._clock = clock or (time.time if self.state else time.monotonic)
        self._failed_until: Dict[str, float] = {}
        self._limited_until: Dict[str, float] = {}
        self._lock = threading.Lock()

    def is_healthy(self, endpoint: str) -> bool:
        if self.limited(endpoint):
            return False
        now = self._clock()
        with self._lock:
            until = self._failed_until.get(endpoint, 0.0)
            if until and now >= until:
                self._failed_until.pop(endpoint, None)
                return True
            return until == 0.0

    def mark_limited(self, endpoint: str, delay: Optional[int] = None) -> None:
        with self._lock:
            until = self._clock() + (self.cooldown_sec if delay is None else max(0, delay))
            until = max(until, self._limited_until.get(endpoint, 0.0))
            self._limited_until[endpoint] = self._failed_until[endpoint] = until
            if self.state:
                self.state.mark(endpoint, until)

    def remaining(self, endpoint: str) -> int:
        with self._lock:
            until = self._limited_until.get(endpoint, 0.0)
            if self.state:
                until = max(until, self.state.until(endpoint))
            return math.ceil(max(0.0, until - self._clock()))

    def limited(self, endpoint: str) -> bool:
        return self.remaining(endpoint) > 0

    def mark_failed(self, endpoint: str) -> None:
        with self._lock:
            self._failed_until[endpoint] = self._clock() + self.cooldown_sec

    def mark_ok(self, endpoint: str) -> None:
        with self._lock:
            self._failed_until.pop(endpoint, None)

    def ordered(self, candidates: Sequence[str]) -> List[str]:
        """Return healthy mirrors first, keeping cooled-down mirrors at the tail as last resort."""
        return sorted(candidates, key=lambda c: not self.is_healthy(c))

    def snapshot(self) -> Dict[str, float]:
        now = self._clock()
        with self._lock:
            return {k: round(max(0.0, v - now), 1) for k, v in self._failed_until.items() if v > now}


class PlatformPacer:
    """Polite per-platform request spacing to prevent IP rate-limit bans (429 / 40352 / 999)."""

    DEFAULT_INTERVALS: Dict[str, float] = {
        "linkedin": 5.0,
        "weibo": 1.0,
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


GLOBAL_MIRROR_POOL = MirrorHealthPool(state_dir=free_state_path())
GLOBAL_PACER = PlatformPacer()


def public_transport(method: str, url: str, headers: Dict[str, str], body: Optional[bytes],
                     timeout: float, follow_redirects: bool = True) -> HttpResponse:
    """Apply server backoff to anonymous reads only. Separate public pages and guest jobs."""
    p = urllib.parse.urlsplit(url)
    host = (p.hostname or "").lower().rstrip(".")
    # Discovery understands HTTP-200 rate errors as well as HTTP status and resets.
    if host in {"mcp.exa.ai", "api.you.com", "api.anysearch.com"}:
        return default_http_transport(method, url, headers, body, timeout, follow_redirects)
    if host == "www.linkedin.com" and p.path.startswith("/jobs-guest/"):
        key = "linkedin_public"
    elif host == "arctic-shift.photon-reddit.com":
        key = "reddit_archive"
    elif host == "redlib.hbubli.cc":
        key = "reddit_feed"
    elif host == "www.tikwm.com":
        key = "tikwm"
    elif host.startswith("nitter."):
        key = "https://" + host
    else:
        key = "public_" + hashlib.sha256(host.encode()).hexdigest()
    wait = GLOBAL_MIRROR_POOL.remaining(key)
    if wait:
        raise PublicSourceError("public_read_limited", "Public source cooling down.", delay=wait)
    response = default_http_transport(method, url, headers, body, timeout, follow_redirects)
    limited = response.status == 429 or (host == "www.linkedin.com" and response.status == 999)
    if response.status == 200 and host in {"uapis.cn", "v1.apizero.cn", "api.bilibili.com"}:
        try:
            code = str(response.json().get("code"))
            limited = code == "429" or (host == "api.bilibili.com" and code in {"-412", "-352", "-509"})
        except (ValueError, AttributeError):
            pass
    if limited:
        GLOBAL_MIRROR_POOL.mark_limited(key, retry_after(response.headers))
    return response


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
        if expected_platform == "weibo" and host in {"weibo.com", "www.weibo.com"} and not p.query:
            if (re.fullmatch(r"/[A-Za-z][A-Za-z0-9_]{3,31}", path) and path.casefold()[1:] not in
                    {"home", "help", "live", "login", "ajax", "page", "user", "edit", "feed", "wiki", "shop",
                     "profile", "detail", "status", "explore", "search", "about", "signup", "index",
                     "mygroups", "register", "discover", "media", "video", "videos", "friends", "messages",
                     "share", "public", "download", "logout", "passport", "service", "topics", "trending"}):
                return True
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
    if platform == "weibo" and re.fullmatch(r"/(?:(?:2/)?detail|status|\d+)/[0-9a-zA-Z]{1,24}", path):
        from .platforms_cn import _weibo_parse_id
        try:
            return (platform, _weibo_parse_id(url))
        except PublicSourceError:
            pass
    if platform == "wechat_channels":
        return (platform, channels_share_id(url))
    if platform == "xiaohongshu" and ("/discovery/item/" in path or "/explore/" in path):
        return (platform, path.split("/")[-1])
    if platform == "instagram" and re.fullmatch(r"/(?:[\w.]+/)?(?:p|reel|tv)/[\w-]+", path):
        return (platform, path.split("/")[-1])
    if platform == "facebook":
        from .quality import facebook_id
        post_id = facebook_id(url)
        if post_id:
            return (platform, post_id)
    if platform == "threads" and "/post/" in path:
        return (platform, path.split("/post/")[1].split("/")[0])
    if platform == "x" and "/status/" in path:
        return (platform, path.split("/status/")[1].split("/")[0])
    if platform == "reddit" and "/comments/" in path:
        return (platform, path.split("/comments/")[1].split("/")[0].lower())
    params = urllib.parse.parse_qs(p.query)
    if platform == "youtube":
        return (platform, params.get("v", [path])[0] if path == "/watch" else path.split("/")[-1])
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
    if plat == "weibo" and st in {"user", "account", "profile"}:
        name = query.strip().strip('"').lstrip("@")
        return f'site:weibo.com "{name}"'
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


def _query_anonymous(full_query: str, *, limit: int, transport: HttpTransport) -> List[Dict[str, Any]]:
    """AnySearch keyless quota only. Do not use the authenticated CLI, keys or redirects."""
    payload = json.dumps({"query": full_query, "max_results": min(10, max(5, limit * 2))},
                         ensure_ascii=False).encode("utf-8")
    resp = transport("POST", ANYSEARCH_PUBLIC_URL, {"Content-Type": "application/json", "Accept": "application/json"},
                     payload, 18.0, False)
    if resp.status == 402:
        # Anonymous credits reset at 00:00 UTC. Do not switch to an account.
        delay = math.ceil(86400 - time.time() % 86400)
        raise PublicSourceError("public_quota_exhausted", "Keyless quota exhausted until the daily UTC reset.",
                                delay=delay)
    if resp.status != 200:
        raise _service_failure(resp.status)
    parsed = resp.json()
    if not isinstance(parsed, dict) or "code" not in parsed:
        raise PublicSourceError("public_parse_failed", _PARSE_ERROR)
    if parsed["code"] not in (0, "0"):
        raise _service_failure(parsed.get("message") or parsed["code"])
    data = parsed.get("data")
    rows = data.get("results") if isinstance(data, dict) else None
    if not isinstance(rows, list) or any(not isinstance(x, dict) or not isinstance(x.get("url"), str) for x in rows):
        raise PublicSourceError("public_parse_failed", _PARSE_ERROR)
    return [{"url": x["url"], "title": x.get("title"), "published": x.get("published_at"),
             "description": x.get("snippet") or x.get("content")} for x in rows[:10]]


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
        matches = [name for name in ("title", "text", "author_name", "author_handle")
                   if _term_position(without_links(getattr(item, name) or "") if name in {"title", "text"}
                                     else (getattr(item, name) or ""), term) >= 0]
        if item.platform == "x" and item.extra.get("content_scope") in {"body", "repost_original", "rss_excerpt"}:
            matches = ["text"] if literal_post_text(item.text or "", term) else []
        item.extra["query_match"] = "literal" if matches else "unverified"
        item.extra["match_fields"] = matches


def _snippet(value: Any, term: str) -> Optional[str]:
    text = clean_text(value)
    if not text or len(text) <= 500:
        return text
    pos = _term_position(text, term)
    start = min(max(0, pos - 110), len(text) - 498) if pos + len(term) > 499 else 0
    return ("…" if start else "") + text[start:start + 498] + ("…" if start + 498 < len(text) else "")


def linkedin_name_hint(item: NormalizedItem, term: str) -> bool:
    """Prefer an exact vanity slug, with optional middle initials, for a *subsequent* page read."""
    tokens = term.strip().casefold().split()
    if len(tokens) != 2 or not all(t.isalpha() for t in tokens):
        return False
    title = re.split(r" - | [|] | – ", item.title or "", 1)[0].casefold().split()
    if not (2 <= len(title) <= 4 and [title[0], title[-1]] == tokens
            and all(re.fullmatch(r"[a-z]\.?", t) for t in title[1:-1])):
        return False
    path = urllib.parse.urlsplit(item.canonical_url or "").path.rstrip("/")
    slug = path.rsplit("/", 1)[-1].casefold().replace("-", "")
    return slug == "".join(title).replace(".", "")


def discover_platform_links(
    platform: str,
    query: str,
    *,
    search_type: str = "content",
    limit: int = 10,
    transport: HttpTransport = default_http_transport,
    mirror_pool: MirrorHealthPool = GLOBAL_MIRROR_POOL,
    attempts: Optional[List[dict]] = None,
    candidates: Optional[List[Dict[str, Any]]] = None,
    disabled: bool = False,
    spare: bool = False,
) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
    """Zero-key public search fallback that discovers real deep URLs for any of the 16 platforms."""
    plat = normalize_platform(platform)
    scoped_query = build_site_discovery_query(plat, query, search_type=search_type)
    engines = [
        ("exa_free_mcp", _query_exa_free_mcp),
        ("you_free_mcp", _query_you_free_mcp),
    ]
    roles = {"exa_free_mcp": "index_a", "you_free_mcp": "index_b", "external": "supplied_links",
             "anysearch_anonymous": "anonymous_index"}
    if candidates is not None:
        engines = [("external", lambda *_args, **_kwargs: candidates)]
    elif disabled:
        record(attempts, "public_index", "public_index_disabled")
        raise PublicSourceError("public_index_disabled", "Public indexes disabled for this run.")
    elif spare:
        engines = [("anysearch_anonymous", _query_anonymous)]
    ordered_names = mirror_pool.ordered([name for name, _ in engines])
    engine_map = dict(engines)

    term = query_term(plat, query, search_type)
    by_identity: Dict[tuple, NormalizedItem] = {}
    raw_batches: List[Any] = []
    errors: List[PublicSourceError] = []

    subreddit = re.match(r"^(r/[A-Za-z0-9_]+)(?:\s|$)", query, re.I) if plat == "reddit" else None
    for eng_name in ordered_names:
        wait = mirror_pool.remaining(eng_name)
        if wait:
            record(attempts, roles[eng_name], "cooldown", wait=wait)
            errors.append(PublicSourceError("public_search_limited", _LIMITED, delay=wait))
            continue
        fn = engine_map[eng_name]
        response_delay = None

        def probe(*args: Any, **kwargs: Any) -> Any:
            nonlocal response_delay
            resp = transport(*args, **kwargs)
            response_delay = retry_after(resp.headers)
            return resp

        try:
            rows = fn(scoped_query, limit=limit, transport=probe)
            mirror_pool.mark_ok(eng_name)
            raw_batches.append({"engine": eng_name, "raw_count": len(rows)})
        except Exception as exc:
            failure = classify(exc)
            if failure.code in {"public_search_limited", "public_quota_exhausted"} or response_delay is not None:
                delay = response_delay
                if failure.delay is not None:
                    delay = max(delay or 0, failure.delay)
                mirror_pool.mark_limited(eng_name, delay)
            else:
                mirror_pool.mark_failed(eng_name)
            record(attempts, roles[eng_name], failure.code, wait=mirror_pool.remaining(eng_name))
            errors.append(failure)
            continue

        added = 0
        for row in rows:
            url = str(row.get("url") or "").strip()
            if spare:
                from .handoff import _clean_url
                url = _clean_url(url, plat, search_type)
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
                # A URL-only import is a pending read. No titles or text are inferred from its path.
                if eng_name != "external" or set(row) != {"url"}:
                    continue
                from .handoff import _clean_url, bare_link_supported
                if not bare_link_supported(plat, search_type) or _clean_url(url, plat, search_type) != url:
                    continue
                item.extra["_pending_read"] = True
            label_query_match(item, term)
            if identity not in by_identity or item.extra.get("query_match") == "literal":
                by_identity[identity] = item
                added += 1
        record(attempts, roles[eng_name], "ok" if added else "empty_result", added)
        if len(by_identity) >= limit and (not term or any(
                it.extra.get("query_match") == "literal" for it in by_identity.values())):
            break

    def rank(item: NormalizedItem) -> tuple:
        unmatched = item.extra.get("query_match") == "unverified"
        if search_type in {"user", "account", "profile"} and plat in {"weibo", "linkedin"}:
            name = re.split(r"的微博| - | [|] | – ", item.title or "", 1)[0].strip().casefold()
            generic = urllib.parse.urlsplit(item.canonical_url or "").path.startswith("/u/")
            if plat == "linkedin":
                return not linkedin_name_hint(item, term), unmatched, name != term.casefold()
            return unmatched, name != term.casefold(), generic
        return (unmatched, bool(item.extra.get("_pending_read")))

    matched_items = sorted(by_identity.values(), key=rank)
    if not matched_items and errors:
        raise next((e for e in errors if e.code == "public_search_limited"), errors[0])
    return (
        matched_items[:limit],
        {"batches": len(raw_batches)},
        {"backend": "public_discovery", "warnings": list(dict.fromkeys(e.code for e in errors))},
    )
