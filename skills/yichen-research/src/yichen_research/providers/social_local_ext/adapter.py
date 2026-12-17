"""Optional, opt-in bridge to local X tools, public article archives, feeds
and a separately configured web video extractor. Uses no desktop application.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ...core.interface import (
    NormalizedItem,
    ProviderCapabilities,
    ResearchEnvelope,
    ResearchProvider,
)
from ...core.normalize import clean_text, compute_hygiene_stats, extract_metrics, normalize_timestamp
from ..social_free.catalog import detect_platform_from_url, normalize_platform, parse_target_with_platform
from ..social_free.http_utils import (
    CmdRunner, HttpResponse, _NoRedirectHandler, configured_tool, default_cmd_runner,
    resolve_binary, sensitive_argument, trusted_tool_path,
)
from ..social_free.enrichment import OPTIONAL_ERRORS
from .archive import read_archive

LocalHttpFetcher = Callable[[str, float], HttpResponse]


def _default_local_http_fetcher(url: str, timeout: float = 12.0) -> HttpResponse:
    req = urllib.request.Request(url, headers={"Accept": "application/json, application/rss+xml, text/xml, */*"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read(4 * 1024 * 1024)
        hdrs = {k.lower(): v for k, v in resp.headers.items()}
        return HttpResponse(status=int(resp.status), headers=hdrs, body=raw, url=resp.geturl())


def _feed_base(value: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(value)
        if (parsed.scheme in {"http", "https"} and parsed.hostname and parsed.username is None
                and not parsed.query and not parsed.fragment and not sensitive_argument(value)):
            return value
    except ValueError:
        pass
    return ""


def _extractor_args(command: str, runner: CmdRunner) -> List[str]:
    """Allow a standalone extractor or a fixed, absolute script, never an inline command."""
    try:
        args = shlex.split(command)
    except ValueError:
        return []
    if not args or any(sensitive_argument(arg) or re.search(r"[|;&<>\x60$]", arg) for arg in args):
        return []
    tool = Path(args[0])
    if not tool.is_absolute() and not re.fullmatch(r"[a-zA-Z0-9_][\w.-]*", args[0]):
        return []
    if runner is default_cmd_runner:
        args[0] = resolve_binary(args[0])
        if not args[0]:
            return []
        tool = Path(args[0]).resolve()
    name = tool.name.lower().removesuffix(".exe")
    if name in {"sh", "bash", "zsh", "dash", "csh", "tcsh", "fish", "env", "sudo", "xargs", "osascript",
                "cmd", "powershell", "pwsh", "busybox", "open", "curl", "wget", "ssh", "npx", "npm", "uv"}:
        return []
    if re.fullmatch(r"python[\d.]*|node(?:js)?|ruby|perl|php", name):
        if (len(args) < 2 or not Path(args[1]).is_absolute()
                or Path(args[1]).suffix not in {".py", ".js", ".mjs", ".cjs", ".rb", ".pl", ".php"}):
            return []
        if runner is default_cmd_runner and not trusted_tool_path(Path(args[1])):
            return []
    elif tool.parent in {Path("/bin"), Path("/usr/bin"), Path("/sbin"), Path("/usr/sbin")}:
        return []
    if any(a in {"-c", "-e", "-m", "-H", "-p", "-u", "-b", "-x", "-K"}
           or a.split("=")[0] in {"--eval", "--exec", "--command", "--config", "--config-location"}
           for a in args[1:]):
        return []
    return args


def _safe_results(items: List[NormalizedItem]) -> None:
    for item in items:
        for key in ("video_url", "audio_url"):
            url = item.extra.get(key)
            if url is not None and (not isinstance(url, str) or not url.startswith(("http://", "https://"))
                                    or sensitive_argument(url)):
                item.extra.pop(key)
        if sensitive_argument(json.dumps(item.to_public_dict(), ensure_ascii=False)):
            raise ValueError("Private output from local extension.")


class SocialLocalExtProvider(ResearchProvider):
    """Optional bridge to local private CLI/services on the user's machine."""

    provider_id = "social_local"
    domain = "social"
    display_name = "Local Private Extensions Bridge (Personal Full-Power Add-on)"

    def __init__(
        self,
        *,
        auto_enabled: Optional[bool] = None,
        disabled: Optional[bool] = None,
        xreach_bin: Optional[str] = None,
        wewe_rss_base_url: Optional[str] = None,
        archive_path: Optional[str] = None,
        sph_extractor_cmd: Optional[str] = None,
        cmd_runner: CmdRunner = default_cmd_runner,
        local_fetcher: LocalHttpFetcher = _default_local_http_fetcher,
    ) -> None:
        env_disabled = os.environ.get("YICHEN_DISABLE_LOCAL_EXT", "").strip() == "1"
        self.disabled = env_disabled if disabled is None else bool(disabled)

        env_auto = os.environ.get("YICHEN_ENABLE_LOCAL_EXT", "").strip() == "1"
        self.auto_enabled = (env_auto if auto_enabled is None else bool(auto_enabled)) and not self.disabled

        raw_xreach = (xreach_bin if xreach_bin is not None else os.environ.get("XREACH_BIN", "")).strip()
        self._xreach_explicit = xreach_bin is not None
        self._xreach_raw = raw_xreach
        archive = archive_path if archive_path is not None else os.environ.get("YICHEN_WECHAT_ARCHIVE")
        self._archive = Path(archive).expanduser() if archive else Path.home() / "Downloads" / "WeChatArticles"
        self._wewe_base = _feed_base((
            wewe_rss_base_url if wewe_rss_base_url is not None else os.environ.get("WEWE_RSS_BASE_URL", "")
        ).strip().rstrip("/"))
        self._sph_cmd = (
            sph_extractor_cmd if sph_extractor_cmd is not None else os.environ.get("YICHEN_SPH_EXTRACTOR_CMD", "")
        ).strip()
        self.cmd_runner = cmd_runner
        self.local_fetcher = local_fetcher

    def resolve_xreach_bin(self) -> str:
        if self.disabled:
            return ""
        if self._xreach_explicit and not self._xreach_raw:
            return ""
        return configured_tool(self._xreach_raw, "xreach", self.cmd_runner)

    def detected_extensions(self) -> Dict[str, Dict[str, Any]]:
        xreach_path = self.resolve_xreach_bin()
        return {
            "xreach_cli": {
                "detected": bool(xreach_path),
                "platform": "x",
                "actions": ["search", "profile", "post"],
            },
            "article_archive": {
                "detected": not self.disabled and self._archive.exists(),
                "platform": "wechat",
                "actions": ["search", "collection"],
            },
            "wewe_rss": {
                "detected": bool(self._wewe_base) and not self.disabled,
                "platform": "wechat",
                "actions": ["collection", "profile"],
            },
            "sph_yuanbao_extractor": {
                "detected": not self.disabled and bool(_extractor_args(self._sph_cmd, self.cmd_runner)),
                "platform": "wechat_channels",
                "actions": ["post"],
            },
        }

    def can_handle(self, platform: str, action: str, *, require_auto: bool = False) -> bool:
        if self.disabled:
            return False
        if require_auto and not self.auto_enabled:
            return False
        plat = normalize_platform(platform)
        act = action.strip().lower()
        if act in {"posts", "preview"}:
            act = "post"
        elif act == "profiles":
            act = "profile"
        elif act == "collections":
            act = "collection"

        ext = self.detected_extensions()
        if plat == "x" and ext["xreach_cli"]["detected"] and act in {"search", "profile", "post"}:
            return True
        if plat == "wechat" and ext["article_archive"]["detected"] and act in {"collection", "search"}:
            return True
        if plat == "wechat" and ext["wewe_rss"]["detected"] and act in {"collection", "profile"}:
            return True
        if plat == "wechat_channels" and ext["sph_yuanbao_extractor"]["detected"] and act == "post":
            return True
        return False

    def capabilities(self, refresh: bool = False) -> ProviderCapabilities:
        ext = self.detected_extensions()
        platforms: List[str] = []
        if ext["xreach_cli"]["detected"]:
            platforms.append("x")
        if ext["wewe_rss"]["detected"] or ext["article_archive"]["detected"]:
            platforms.append("wechat")
        if ext["sph_yuanbao_extractor"]["detected"]:
            platforms.append("wechat_channels")
        return ProviderCapabilities(
            provider_id=self.provider_id,
            domain=self.domain,
            display_name=self.display_name,
            actions=["search", "profile", "collection", "post"],
            supports_quote=False,
            supports_batch=False,
            supports_zero_key_preview=False,
            requires_api_key=False,
            configured=bool(platforms) and not self.disabled,
            platforms=platforms,
            paused_actions=[],
        )

    def search(self, queries: List[Any], **options: Any) -> ResearchEnvelope:
        default_platform = normalize_platform(options.get("platform"))
        limit = int(options.get("limit", 20))
        all_items: List[NormalizedItem] = []
        raw_blobs: List[Any] = []
        errors: List[Dict[str, Any]] = []
        backends: List[str] = []

        for raw_q in queries:
            first_item = len(all_items)
            if isinstance(raw_q, dict):
                plat = normalize_platform(raw_q.get("platform") or default_platform)
                qtext = str(raw_q.get("query") or "").strip()
            else:
                plat, qtext = parse_target_with_platform(str(raw_q), default_platform=default_platform)
            if sensitive_argument(qtext):
                errors.append({"platform": plat, "code": "invalid_query", "message": "Private query rejected."})
                continue
            try:
                if self.disabled:
                    raise RuntimeError("Local extensions are disabled via YICHEN_DISABLE_LOCAL_EXT=1.")
                if options.get("search_type", "content") != "content" or options.get("location") or options.get("region"):
                    raise ValueError("Local content search does not support this filter.")
                if not qtext:
                    raise ValueError("Local search requires a query.")
                if plat == "x" and self.resolve_xreach_bin():
                    items, raw, meta = self._xreach_search(qtext, limit=limit)
                elif plat == "wechat" and self._archive.exists():
                    items = read_archive(self._archive, query=qtext, limit=limit)
                    raw, meta = {}, {"backend": "local_article_archive"}
                else:
                    raise RuntimeError(f"No local extension configured for search on platform '{plat}'.")
                if not items:
                    raise RuntimeError("No matching local results.")
                _safe_results(items)
                all_items.extend(items)
                raw_blobs.append(raw)
                backends.append(f"{plat}:{meta['backend']}")
            except Exception:
                errors.append({"platform": plat, "query": qtext, "code": "local_ext_failed", "message": "Local extension failed. Check the tool and target."})
            finally:
                self.record_input(plat, qtext, all_items[first_item:])

        status = "completed" if all_items and not errors else ("partial" if all_items else "failed")
        return ResearchEnvelope(
            provider_id=self.provider_id,
            domain=self.domain,
            action="search",
            status=status,
            items=all_items,
            coverage={"tier": "tier2_5_local_ext", "returned_items": len(all_items), "backends": backends},
            billing={"charged_credits": 0, "charged_usd": 0.0},
            hygiene=compute_hygiene_stats(raw_blobs, all_items),
            errors=errors,
        )

    def fetch(self, action: str, targets: List[str], **options: Any) -> ResearchEnvelope:
        act = action.strip().lower()
        if act in {"posts", "preview"}:
            act = "post"
        elif act == "profiles":
            act = "profile"
        elif act == "collections":
            act = "collection"

        default_platform = normalize_platform(options.get("platform"))
        limit = int(options.get("limit", 20))
        all_items: List[NormalizedItem] = []
        raw_blobs: List[Any] = []
        errors: List[Dict[str, Any]] = []
        warnings: List[str] = []
        backends: List[str] = []

        for tgt in targets:
            first_item, first_warning = len(all_items), len(warnings)
            plat, val = parse_target_with_platform(tgt, default_platform=default_platform)
            if not plat and val.startswith(("http://", "https://")):
                plat = detect_platform_from_url(val)
            if sensitive_argument(val):
                errors.append({"platform": plat, "code": "invalid_target", "message": "Private target rejected."})
                continue
            try:
                if self.disabled:
                    raise RuntimeError("Local extensions are disabled via YICHEN_DISABLE_LOCAL_EXT=1.")
                if plat == "x" and self.resolve_xreach_bin() and act in {"profile", "post"}:
                    items, raw, meta = (
                        self._xreach_profile(val, limit=limit, include_posts=options.get("include_posts", True))
                        if act == "profile" else self._xreach_tweet(val)
                    )
                elif (plat == "wechat" and act == "collection" and self._archive.exists()
                      and (not self._wewe_base or val == "archive" or val.startswith("archive/"))):
                    items = read_archive(self._archive, account=val, limit=limit)
                    raw, meta = {}, {"backend": "local_article_archive"}
                elif plat == "wechat" and (val == "archive" or val.startswith("archive/")):
                    raise RuntimeError("This local article archive is unavailable.")
                elif plat == "wechat" and self._wewe_base and act in {"collection", "profile"}:
                    items, raw, meta = self._wewe_rss_feed(val, limit=limit)
                    if act == "profile":
                        title = clean_text((raw or {}).get("title")) or (items[0].author_name if items else None)
                        if not title:
                            raise RuntimeError("The subscription returned no account information.")
                        profile = NormalizedItem("social", self.provider_id, plat, "profile", None,
                                                 title=title, author_name=title, extra={"content_scope": "feed_title"})
                        items = [profile] + (items if options.get("include_posts", True) else [])
                elif plat == "wechat_channels" and self._sph_cmd and act == "post":
                    items, raw, meta = self._sph_extract(val)
                else:
                    raise RuntimeError(f"No local extension configured for ({plat}, {act}).")
                if not items:
                    raise RuntimeError("No local records for this target.")
                if (act == "profile" and options.get("include_posts", True)
                        and not any(item.item_type == "post" for item in items)
                        and items[0].metrics.get("posts") != 0):
                    warnings.append("recent_posts_unavailable")
                if act == "post" and options.get("include_transcript") and not any(it.transcript for it in items):
                    warnings.append("transcript_unavailable")
                _safe_results(items)
                all_items.extend(items)
                raw_blobs.append(raw)
                backends.append(f"{plat}:{meta['backend']}")
            except Exception:
                errors.append({"platform": plat, "target": tgt, "code": "local_ext_failed", "message": "Local extension failed. Check the tool and target."})
            finally:
                self.record_input(plat, val, all_items[first_item:], warnings[first_warning:])

        status = "completed" if all_items and not errors and not warnings else ("partial" if all_items else "failed")
        return ResearchEnvelope(
            provider_id=self.provider_id,
            domain=self.domain,
            action=act,
            status=status,
            items=all_items,
            coverage={"tier": "tier2_5_local_ext", "returned_items": len(all_items), "backends": backends,
                      "warnings": list(dict.fromkeys(warnings))},
            billing={"charged_credits": 0, "charged_usd": 0.0},
            hygiene=compute_hygiene_stats(raw_blobs, all_items),
            errors=errors,
        )

    # ---------- Concrete Local Bridges ----------

    def _parse_xreach_tweet(self, row: Dict[str, Any], *, item_type: str = "post") -> NormalizedItem:
        tid = str(row.get("id") or row.get("rest_id") or row.get("tweetId") or "")
        user = row.get("user") or row.get("author") or {}
        author_id: Optional[str] = None
        if isinstance(user, str):
            handle, name = user.lstrip("@"), user
        else:
            core = user.get("core") if isinstance(user.get("core"), dict) else {}
            handle = str(
                user.get("username")
                or user.get("screen_name")
                or user.get("screenName")
                or user.get("handle")
                or core.get("screen_name")
                or row.get("username")
                or ""
            ).lstrip("@")
            name = str(user.get("name") or core.get("name") or handle)
            author_id = str(user.get("restId") or user.get("rest_id") or user.get("id") or "") or None
        url = clean_text(row.get("url")) or (f"https://x.com/{handle or 'i'}/status/{tid}" if tid else None)
        stats = row.get("metrics") or row.get("stats") or row
        metrics, approx, missing = extract_metrics(
            {
                "likes": stats.get("likeCount") if stats.get("likeCount") is not None else stats.get("likes"),
                "comments": stats.get("replyCount") if stats.get("replyCount") is not None else stats.get("replies"),
                "shares": stats.get("retweetCount") if stats.get("retweetCount") is not None else stats.get("retweets"),
                "views": stats.get("viewCount") if stats.get("viewCount") is not None else stats.get("views"),
                "bookmarks": stats.get("bookmarkCount") if stats.get("bookmarkCount") is not None else stats.get("bookmarks"),
            }
        )
        return NormalizedItem(
            source_domain="social",
            provider_id=self.provider_id,
            platform="x",
            item_type=item_type,
            canonical_url=url,
            item_id=tid or None,
            text=clean_text(row.get("text") or row.get("full_text")),
            author_name=clean_text(name) or None,
            author_handle=clean_text(handle) or None,
            author_id=author_id,
            published_at=normalize_timestamp(row.get("createdAt") or row.get("created_at")),
            metrics=metrics,
            approx_metrics=approx,
            missing_fields=missing,
        )

    def _xreach_rows(self, payload: Any) -> List[Dict[str, Any]]:
        if isinstance(payload, list):
            return [r for r in payload if isinstance(r, dict)]
        if isinstance(payload, dict):
            for key in ("items", "tweets", "data", "results"):
                val = payload.get(key)
                if isinstance(val, list):
                    return [r for r in val if isinstance(r, dict)]
            if payload.get("id") or payload.get("text"):
                return [payload]
        return []

    def _xreach_search(self, query: str, *, limit: int) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        if query.strip().startswith("-"):
            raise ValueError("Invalid search query starting with '-'.")
        binary = self.resolve_xreach_bin()
        rc, stdout, _stderr = self.cmd_runner([binary, "search", "-n", str(min(limit, 50)), "--json", "--", query], 25.0)
        if rc != 0 or not stdout.strip():
            raise RuntimeError("xreach search failed")
        payload = json.loads(stdout)
        items = [self._parse_xreach_tweet(r, item_type="search_hit") for r in self._xreach_rows(payload)[:limit]]
        return items, payload, {"backend": "local_xreach_search"}

    def _xreach_profile(self, target: str, *, limit: int, include_posts: bool) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        handle = re.sub(r"^https?://(?:www\.)?(?:x|twitter)\.com/", "", target.strip()).strip("/").lstrip("@")
        if not re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle):
            raise ValueError("Invalid X handle.")
        binary = self.resolve_xreach_bin()
        rc, stdout, _ = self.cmd_runner([binary, "user", "--json", "--", handle], 20.0)
        if rc != 0 or not stdout.strip():
            raise RuntimeError("X creator lookup failed.")
        user = json.loads(stdout)
        if not isinstance(user, dict) or not (user.get("name") or user.get("screenName")):
            raise RuntimeError("Missing X creator information.")
        metrics, approx, missing = extract_metrics({"followers": user.get("followersCount"),
                                                   "following": user.get("followingCount"), "posts": user.get("tweetCount")})
        items = [NormalizedItem(
            "social", self.provider_id, "x", "profile", f"https://x.com/{handle}",
            item_id=str(user.get("restId") or user.get("id") or handle), title=clean_text(user.get("name")),
            author_handle=clean_text(user.get("screenName") or handle), text=clean_text(user.get("description")),
            metrics=metrics, approx_metrics=approx, missing_fields=missing,
        )]
        if include_posts:
            try:
                rc, stdout, _ = self.cmd_runner([binary, "tweets", "-n", str(min(limit, 50)), "--json", "--", handle], 25.0)
                if rc == 0:
                    items.extend(self._parse_xreach_tweet(row) for row in self._xreach_rows(json.loads(stdout))[:limit])
            except OPTIONAL_ERRORS:
                pass
        return items, user, {"backend": "local_xreach_profile"}


    def _xreach_tweet(self, target: str) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        clean_t = target.strip()
        if not re.fullmatch(r"[0-9]{1,24}", clean_t):
            from ...comment_evidence import public_post
            clean_t = public_post(clean_t, "x")[2]
        binary = self.resolve_xreach_bin()
        rc, stdout, _stderr = self.cmd_runner([binary, "tweet", "--json", "--", clean_t], 20.0)
        if rc != 0 or not stdout.strip():
            raise RuntimeError("xreach tweet failed")
        payload = json.loads(stdout)
        items = [self._parse_xreach_tweet(r, item_type="post") for r in self._xreach_rows(payload)[:1]]
        return items, payload, {"backend": "local_xreach_tweet"}

    def _wewe_rss_feed(self, target: str, *, limit: int) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        feed_id = re.sub(r"[^A-Za-z0-9_.-]", "", (target or "all").strip()) or "all"
        if not feed_id.endswith((".json", ".rss", ".atom")):
            json_url = f"{self._wewe_base}/feeds/{feed_id}.json"
        else:
            json_url = f"{self._wewe_base}/feeds/{feed_id}"
        resp = self.local_fetcher(json_url, 12.0)
        if resp.status != 200:
            raise RuntimeError(f"WeWe-RSS returned HTTP {resp.status}")
        raw_txt = resp.text().strip()
        items: List[NormalizedItem] = []
        if raw_txt.startswith("{"):
            payload = json.loads(raw_txt)
            feed_title = clean_text(payload.get("title"))
            for row in (payload.get("items") or [])[:limit]:
                if not isinstance(row, dict):
                    continue
                metrics, approx, missing = extract_metrics({})
                body = re.sub(r"<[^>]+>", " ", str(row.get("content_html") or row.get("content_text") or row.get("summary") or ""))
                items.append(
                    NormalizedItem(
                        source_domain="social",
                        provider_id=self.provider_id,
                        platform="wechat",
                        item_type="post",
                        canonical_url=clean_text(row.get("url")),
                        item_id=str(row.get("id") or ""),
                        title=clean_text(row.get("title")),
                        text=clean_text(body, max_chars=2000),
                        author_name=clean_text(((row.get("author") or {}).get("name")) if isinstance(row.get("author"), dict) else feed_title),
                        published_at=normalize_timestamp(row.get("date_published")),
                        metrics=metrics,
                        approx_metrics=approx,
                        missing_fields=missing,
                    )
                )
            return items, payload, {"backend": "local_wewe_rss_json"}

        root = ET.fromstring(raw_txt)
        channel_title = clean_text(root.findtext("./channel/title"))
        for entry in root.findall(".//item")[:limit]:
            metrics, approx, missing = extract_metrics({})
            desc = re.sub(r"<[^>]+>", " ", entry.findtext("description") or "")
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id=self.provider_id,
                    platform="wechat",
                    item_type="post",
                    canonical_url=clean_text(entry.findtext("link")),
                    item_id=clean_text(entry.findtext("guid")),
                    title=clean_text(entry.findtext("title")),
                    text=clean_text(desc, max_chars=2000),
                    author_name=channel_title,
                    published_at=normalize_timestamp(entry.findtext("pubDate")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            )
        return items, {"rss_items": len(items)}, {"backend": "local_wewe_rss_xml"}

    def _sph_extract(self, target: str) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        from ...comment_evidence import public_post
        argv = _extractor_args(self._sph_cmd, self.cmd_runner)
        if not argv:
            raise ValueError("Invalid WeChat Channels extractor.")
        clean_t = public_post(target.strip(), "wechat_channels")[2]
        argv.append(clean_t)
        rc, stdout, _stderr = self.cmd_runner(argv, 30.0)
        if rc != 0 or not stdout.strip():
            raise RuntimeError("WeChat Channels extractor failed")
        payload = json.loads(stdout)
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        metrics, approx, missing = extract_metrics(
            {
                "likes": data.get("likes") or data.get("likeCount"),
                "comments": data.get("comments") or data.get("commentCount"),
                "shares": data.get("shares") or data.get("forwardCount"),
                "bookmarks": data.get("bookmarks") or data.get("favCount"),
            }
        )
        extra: Dict[str, Any] = {}
        if data.get("video_url") or data.get("mp4_url"):
            extra["video_url"] = data.get("video_url") or data.get("mp4_url")
        if data.get("audio_url"):
            extra["audio_url"] = data.get("audio_url")
        return (
            [
                NormalizedItem(
                    source_domain="social",
                    provider_id=self.provider_id,
                    platform="wechat_channels",
                    item_type="post",
                    canonical_url=clean_t,
                    item_id=str(data.get("id") or data.get("export_id") or ""),
                    title=clean_text(data.get("title")),
                    text=clean_text(data.get("text") or data.get("description")),
                    author_name=clean_text(data.get("author") or data.get("nickname")),
                    transcript=clean_text(data.get("transcript")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                    extra=extra,
                )
            ],
            payload,
            {"backend": "local_sph_yuanbao_web_extractor"},
        )
