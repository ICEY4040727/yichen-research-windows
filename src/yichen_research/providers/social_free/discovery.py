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


class MirrorHealthPool:
    """Thread-safe in-memory circuit breaker for community mirrors and backup endpoints."""

    def __init__(self, cooldown_sec: float = 900.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.cooldown_sec = cooldown_sec
        self._clock = clock
        self._failed_until: Dict[str, float] = {}
        self._lock = threading.Lock()

    def is_healthy(self, endpoint: str) -> bool:
        now = self._clock()
        with self._lock:
            until = self._failed_until.get(endpoint, 0.0)
            if until and now >= until:
                self._failed_until.pop(endpoint, None)
                return True
            return until == 0.0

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


_STUB_PATH_PATTERNS = re.compile(
    r"^/?(?:login|signin|signup|register|explore/?$|search/?$|en/?$|about|privacy|terms|help)?$",
    re.IGNORECASE,
)


def is_deep_platform_content_url(url: str, expected_platform: str) -> bool:
    """Verify ``url`` belongs to ``expected_platform`` AND points to actual content/profile rather than a login/home stub."""
    if not url or not url.startswith(("http://", "https://")):
        return False
    detected = detect_platform_from_url(url)
    if detected != expected_platform:
        return False
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if host.startswith(("creator.", "business.", "ads.", "developer.", "open.")):
        return False
    path = (parsed.path or "").strip()
    if _STUB_PATH_PATTERNS.match(path) and not parsed.query:
        return False
    return True


def build_site_discovery_query(platform: str, query: str, search_type: str = "content") -> str:
    """Build a targeted site-scoped search query leveraging platform SEO whitelist paths."""
    plat = normalize_platform(platform)
    templates = SITE_QUERY_TEMPLATES.get(plat) or {}
    st = (search_type or "content").lower()
    if plat == "reddit" and st == "collection" and re.fullmatch(r"r/[A-Za-z0-9_]+", query):
        return f"site:reddit.com/{query}/comments/"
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
    if resp.status != 200:
        raise RuntimeError(f"Exa free search returned HTTP {resp.status}")
    frames = _extract_mcp_json_objects(resp.text())
    text_chunks: List[str] = []
    for frame in frames:
        res = frame.get("result")
        if isinstance(res, dict) and not res.get("isError"):
            for item in res.get("content") or []:
                if isinstance(item, dict) and item.get("type") == "text":
                    text_chunks.append(str(item.get("text") or ""))
    joined = "\n".join(text_chunks)
    matches = list(_EXA_HEADER_RE.finditer(joined))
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
        resp = transport(
            "POST",
            next_url,
            {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
            body,
            18.0,
            False,
        )
    if resp.status != 200:
        raise RuntimeError(f"You.com free search returned HTTP {resp.status}")
    frames = _extract_mcp_json_objects(resp.text())
    rows: List[Dict[str, Any]] = []
    for frame in frames:
        res = frame.get("result")
        if not isinstance(res, dict) or res.get("isError"):
            continue
        for item in res.get("content") or []:
            if not isinstance(item, dict) or item.get("type") != "text":
                continue
            raw_txt = str(item.get("text") or "").strip()
            if not raw_txt.startswith("{"):
                continue
            try:
                inner = json.loads(raw_txt)
            except ValueError:
                continue
            web_rows = ((inner.get("results") or {}).get("web")) or inner.get("web") or []
            for w in web_rows:
                if not isinstance(w, dict):
                    continue
                snippets = w.get("snippets")
                desc = w.get("description") or (" ".join(str(s) for s in snippets if s) if isinstance(snippets, list) else "")
                rows.append(
                    {
                        "url": str(w.get("url") or "").strip(),
                        "title": str(w.get("title") or "").strip(),
                        "description": str(desc or "").strip(),
                        "published": w.get("page_age") or w.get("published_date"),
                        "author": None,
                    }
                )
    return rows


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

    seen_urls = set()
    matched_items: List[NormalizedItem] = []
    used_backends: List[str] = []
    raw_batches: List[Any] = []
    errors: List[str] = []

    for eng_name in ordered_names:
        fn = engine_map[eng_name]
        try:
            rows = fn(scoped_query, limit=limit, transport=transport)
            mirror_pool.mark_ok(eng_name)
            used_backends.append(eng_name)
            raw_batches.append({"engine": eng_name, "raw_count": len(rows)})
        except Exception as exc:
            mirror_pool.mark_failed(eng_name)
            errors.append(f"{eng_name}: {exc}")
            continue

        for row in rows:
            url = str(row.get("url") or "").strip()
            if not url or url in seen_urls:
                continue
            if not is_deep_platform_content_url(url, plat):
                continue
            path = urllib.parse.urlparse(url).path
            if plat == "threads" and search_type == "content" and "/post/" not in path:
                continue
            if plat == "linkedin":
                kind = {"company": "/company/", "jobs": "/jobs/view/", "user": "/in/",
                        "account": "/in/", "profile": "/in/"}.get(search_type)
                if kind and not path.startswith(kind):
                    continue
            if plat == "weibo" and search_type in {"user", "account", "profile"} and not re.match(r"^/u/\d+", path):
                continue
            if plat == "weibo" and search_type == "collection" and not path.startswith(f"/{query}/"):
                continue
            if plat == "reddit" and search_type == "collection" and not path.lower().startswith(f"/{query.lower()}/comments/"):
                continue
            seen_urls.add(url)
            metrics, approx, missing = extract_metrics({})
            matched_items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id="social_free",
                    platform=plat,
                    item_type="search_hit",
                    canonical_url=url,
                    title=clean_text(row.get("title")),
                    text=clean_text(row.get("description"), max_chars=500),
                    extra={"content_scope": "snippet"},
                    author_name=clean_text(row.get("author")),
                    published_at=normalize_timestamp(row.get("published")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            )
            if len(matched_items) >= limit:
                break
        if len(matched_items) >= limit:
            break

    if not matched_items and errors and not used_backends:
        raise RuntimeError("Public search discovery unavailable")

    return (
        matched_items[:limit],
        {"batches": len(raw_batches)},
        {"backend": "public_discovery"},
    )
