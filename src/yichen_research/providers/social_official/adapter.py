"""Optional official APIs for Threads, YouTube, Reddit, Meta ads and business
profiles, Zhihu search and Douyin video text. Access depends on each account's
permissions, quota and platform approval.
"""

from __future__ import annotations

import base64
from contextlib import suppress
import html
import json
import os
import re
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from ... import __version__
from ...core.interface import (
    NormalizedItem,
    ProviderCapabilities,
    ResearchEnvelope,
    ResearchProvider,
)
from ...core.normalize import clean_text, compute_hygiene_stats, extract_metrics, normalize_timestamp, parse_metric_count
from ..social_free.catalog import detect_platform_from_url, normalize_platform, parse_target_with_platform
from ..social_free.enrichment import OPTIONAL_ERRORS
from ..social_free.platforms_cn import douyin_video_id
from ..social_free.http_utils import (
    CmdRunner,
    HttpResponse,
    HttpTransport,
    default_cmd_runner,
    default_http_transport,
    configured_tool,
    redact_secrets,
    sensitive_argument,
)


class _QuotaUnavailable(RuntimeError):
    """Do not turn a failed free-quota check into a billable fallback."""


class _MetaAccessError(RuntimeError):
    """Only surface known Graph errors. Never forward the raw account response."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _plain_zhihu_text(value: Any) -> Optional[str]:
    if not isinstance(value, str) or not value.strip():
        return None
    return clean_text(html.unescape(re.sub(r"<[^>]+>", "", value)))


def _zhihu_rows(payload: Any) -> List[Any]:
    # REST uses Data.Items. Some CLI versions unwrap the list or use lower case.
    if isinstance(payload, dict) and payload.get("Code", payload.get("code", 0)) not in (0, "0"):
        raise RuntimeError("Zhihu search returned a service error")
    if isinstance(payload, dict) and payload.get("ok") is True and isinstance(payload.get("data"), list):
        # NNNNzs/zhihu-cli web-session CLI returns {"ok": true, "data": [...]} with module cards mixed in.
        rows = []
        for raw in payload["data"]:
            if not isinstance(raw, dict) or raw.get("type") not in {"question", "article", "answer", "video", "zvideo"}:
                continue
            title = _plain_zhihu_text(raw.get("title"))
            text = _plain_zhihu_text(raw.get("excerpt") or raw.get("content"))
            if not title and not text:
                continue
            author = raw.get("author")
            rows.append({
                "ContentID": raw.get("id"),
                "Url": raw.get("url") or "",
                "Title": title,
                "ContentText": text,
                "AuthorName": author.get("name") if isinstance(author, dict) else author,
                "VoteUpCount": raw.get("voteUpCount", raw.get("voteupCount", raw.get("upvoteCount"))),
                "CommentCount": raw.get("commentCount"),
                "CreateTime": raw.get("createdTime", raw.get("created_time")),
            })
        return rows
    data = payload.get("Data", payload.get("data", payload)) if isinstance(payload, dict) else payload
    rows = data.get("Items", data.get("items")) if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise RuntimeError("Unrecognized Zhihu search response")
    return rows


class SocialOfficialProvider(ResearchProvider):
    """Use configured official credentials and CLIs for supported actions."""

    provider_id = "social_official"
    domain = "social"
    display_name = "Official Free BYOK Layer (Threads / YouTube / Reddit / Meta / Zhihu / Douyin)"

    def __init__(
        self,
        *,
        threads_token: Optional[str] = None,
        youtube_api_key: Optional[str] = None,
        reddit_client_id: Optional[str] = None,
        reddit_client_secret: Optional[str] = None,
        reddit_user_agent: Optional[str] = None,
        meta_graph_token: Optional[str] = None,
        meta_ig_user_id: Optional[str] = None,
        zhihu_open_token: Optional[str] = None,
        zhihu_cli_bin: Optional[str] = None,
        douyin_cli_bin: Optional[str] = None,
        transport: HttpTransport = default_http_transport,
        cmd_runner: CmdRunner = default_cmd_runner,
    ) -> None:
        self._threads_token = (threads_token if threads_token is not None else os.environ.get("THREADS_ACCESS_TOKEN", "")).strip()
        self._youtube_key = (youtube_api_key if youtube_api_key is not None else os.environ.get("YOUTUBE_API_KEY", "")).strip()
        self._reddit_cid = (reddit_client_id if reddit_client_id is not None else os.environ.get("REDDIT_CLIENT_ID", "")).strip()
        self._reddit_secret = (reddit_client_secret if reddit_client_secret is not None else os.environ.get("REDDIT_CLIENT_SECRET", "")).strip()
        self._reddit_ua = (
            reddit_user_agent
            if reddit_user_agent is not None
            else os.environ.get("REDDIT_USER_AGENT", "")
        ).strip() or f"python:yichen-research-skill:v{__version__}"
        self._reddit_token_cache: Tuple[str, float] = ("", 0.0)
        self._meta_token = (meta_graph_token if meta_graph_token is not None else os.environ.get("META_GRAPH_ACCESS_TOKEN", "")).strip()
        self._meta_ig_uid = (meta_ig_user_id if meta_ig_user_id is not None else os.environ.get("META_IG_USER_ID", "")).strip()
        self._zhihu_token = (zhihu_open_token if zhihu_open_token is not None else os.environ.get("ZHIHU_OPEN_TOKEN", "")).strip()
        self._zhihu_bin = (zhihu_cli_bin if zhihu_cli_bin is not None else os.environ.get("ZHIHU_CLI", "")).strip()
        self._douyin_bin = (douyin_cli_bin if douyin_cli_bin is not None else os.environ.get("DOUYIN_OPEN_CLI", "")).strip()
        self.transport = transport
        self.cmd_runner = cmd_runner

    def _safe_error(self, error: Exception) -> str:
        message = redact_secrets(error)
        for secret in (self._youtube_key, self._meta_token, self._threads_token, self._zhihu_token,
                       self._reddit_secret, self._reddit_token_cache[0]):
            if secret and (secret in message or secret in urllib.parse.unquote_plus(message)):
                return "Official request failed."
        return message

    def _has_reddit_oauth(self) -> bool:
        return bool(self._reddit_cid and self._reddit_secret)

    def _has_zhihu_official(self) -> bool:
        return bool(self._zhihu_token or configured_tool(self._zhihu_bin, "zhihu-cli", self.cmd_runner))

    def _has_douyin_cli(self) -> bool:
        return bool(configured_tool(self._douyin_bin, "douyin-open-cli", self.cmd_runner))

    def douyin_authorized(self) -> bool:
        """Check only local official CLI status. Do not enumerate personal videos."""
        binary = configured_tool(self._douyin_bin, "douyin-open-cli", self.cmd_runner)
        if not binary:
            return False
        rc, stdout, _ = self.cmd_runner([binary, "auth", "status"], 12.0)
        result = json.loads(stdout)
        data = result.get("data") or {}
        return (rc == 0 and result.get("ok") is True and data.get("logged_in") is True
                and data.get("credential_status") == "valid" and not data.get("reauthorization_required"))

    def setup_status(self) -> Dict[str, Dict[str, Any]]:
        """Return only missing field names and supported operations. Never expose field values."""
        def missing(*pairs: Tuple[str, Any]) -> List[str]:
            return [label for label, configured in pairs if not configured]

        return {
            "threads_api": {"setup": "threads", "missing": missing(("THREADS_ACCESS_TOKEN", self._threads_token))},
            "youtube_data_api_v3": {"setup": "youtube", "missing": missing(("YOUTUBE_API_KEY", self._youtube_key))},
            "reddit_official_oauth": {"setup": "reddit", "missing": missing(
                ("REDDIT_CLIENT_ID", self._reddit_cid), ("REDDIT_CLIENT_SECRET", self._reddit_secret))},
            "meta_graph_and_ads": {
                "setup": "meta", "missing": missing(("META_GRAPH_ACCESS_TOKEN", self._meta_token)),
                "instagram_profile_configured": bool(self._meta_token and self._meta_ig_uid),
                "instagram_profile_missing": missing(("META_GRAPH_ACCESS_TOKEN", self._meta_token),
                                                     ("META_IG_USER_ID", self._meta_ig_uid)),
            },
            "zhihu_open_cli": {"setup": "zhihu", "missing": missing(
                ("ZHIHU_OPEN_TOKEN 或 zhihu-cli", self._has_zhihu_official()))},
            "douyin_open_cli": {"setup": "douyin", "missing": missing(
                ("douyin-open-cli 或 DOUYIN_OPEN_CLI", self._has_douyin_cli()))},
        }

    def configured_channels(self) -> Dict[str, bool]:
        return {
            "threads_api": bool(self._threads_token),
            "youtube_data_api_v3": bool(self._youtube_key),
            "reddit_official_oauth": self._has_reddit_oauth(),
            "meta_graph_and_ads": bool(self._meta_token),
            "zhihu_open_cli": self._has_zhihu_official(),
            "douyin_open_cli": self._has_douyin_cli(),
        }

    def can_handle(self, platform: str, action: str, *, search_type: Optional[str] = None) -> bool:
        plat = normalize_platform(platform)
        act = action.strip().lower()
        if act in {"posts", "preview"}:
            act = "post"
        elif act == "profiles":
            act = "profile"
        elif act == "comment":
            act = "comments"

        if act == "search" and search_type not in {None, "content"}:
            return bool(search_type == "ads" and plat in {"facebook", "instagram"} and self._meta_token)

        if plat == "threads" and self._threads_token and act in {"search", "hot", "profile"}:
            return True
        if plat == "youtube" and self._youtube_key and act in {"search", "hot", "profile", "comments"}:
            return True
        if plat == "reddit" and self._has_reddit_oauth() and act in {"search", "hot", "profile", "comments"}:
            return True
        if plat == "instagram" and self._meta_token:
            if act == "search" and (search_type is None or search_type == "ads"):
                return True
            if act == "profile" and self._meta_ig_uid:
                return True
        if plat == "facebook" and self._meta_token and act == "search" and (search_type is None or search_type == "ads"):
            return True
        if plat == "zhihu" and self._has_zhihu_official() and act == "search":
            return True
        if plat == "douyin" and self._has_douyin_cli() and act == "post":
            return True
        return False

    def capabilities(self, refresh: bool = False) -> ProviderCapabilities:
        ch = self.configured_channels()
        active_platforms: List[str] = []
        if ch["threads_api"]:
            active_platforms.append("threads")
        if ch["youtube_data_api_v3"]:
            active_platforms.append("youtube")
        if ch["reddit_official_oauth"]:
            active_platforms.append("reddit")
        if ch["meta_graph_and_ads"]:
            active_platforms.extend(["instagram", "facebook"])
        if ch["zhihu_open_cli"]:
            active_platforms.append("zhihu")
        if ch["douyin_open_cli"]:
            active_platforms.append("douyin")
        return ProviderCapabilities(
            provider_id=self.provider_id,
            domain=self.domain,
            display_name=self.display_name,
            actions=["search", "hot", "profile", "comments", "post"],
            supports_quote=False,
            supports_batch=False,
            supports_zero_key_preview=False,
            requires_api_key=False,
            configured=any(ch.values()),
            platforms=active_platforms,
            paused_actions=[],
        )

    def search(self, queries: List[Any], **options: Any) -> ResearchEnvelope:
        default_platform = normalize_platform(options.get("platform"))
        limit = int(options.get("limit", 20))
        all_items: List[NormalizedItem] = []
        raw_blobs: List[Any] = []
        errors: List[Dict[str, Any]] = []
        backends: List[str] = []
        zhihu_budget: Optional[int] = None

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
            if not qtext:
                errors.append({"platform": plat, "query": qtext, "code": "invalid_query",
                               "message": "Provide a nonempty search query."})
                continue
            if options.get("location") or (options.get("region") and options.get("search_type") != "ads"):
                errors.append({"platform": plat, "query": qtext, "code": "unsupported_filter",
                               "message": "Only ad search accepts an official country filter."})
                continue
            try:
                if not self.can_handle(plat, "search", search_type=options.get("search_type")):
                    if plat in {"facebook", "instagram"}:
                        raise RuntimeError("广告检索需 --search-type ads 和已授权的 META_GRAPH_ACCESS_TOKEN。"
                                           "运行 yichen-research setup meta --format markdown 查看核验步骤。")
                    raise RuntimeError(f"No configured official channel for this search. See yichen-research setup {plat} --format markdown.")
                if plat == "threads" and self._threads_token:
                    items, raw, meta = self._threads_search(qtext, limit=limit)
                elif plat == "youtube" and self._youtube_key:
                    items, raw, meta = self._youtube_search(qtext, limit=limit)
                elif plat == "reddit" and self._has_reddit_oauth():
                    items, raw, meta = self._reddit_oauth_search(qtext, limit=limit, sort=str(options.get("sort", "relevance")))
                elif plat in {"facebook", "instagram"} and self._meta_token:
                    items, raw, meta = self._meta_ads_search(plat, qtext, limit=limit, country=str(options.get("region") or "US"))
                elif plat == "zhihu" and self._has_zhihu_official():
                    if self._zhihu_token:
                        zhihu_budget = self._reserve_zhihu_search(zhihu_budget)
                    items, raw, meta = self._zhihu_official_search(qtext, limit=limit)
                else:
                    raise RuntimeError(f"No configured official free search channel for platform '{plat}'.")
                if not items:
                    errors.append({"platform": plat, "query": qtext, "code": "empty_result", "message": "Official search returned no matching items."})
                    continue
                if plat in {"zhihu", "douyin"} and any(
                        sensitive_argument(json.dumps(item.to_public_dict(), ensure_ascii=False)) for item in items):
                    raise ValueError("Official tool returned private data.")
                all_items.extend(items)
                raw_blobs.append(raw)
                backends.append(f"{plat}:official")
            except _QuotaUnavailable as exc:
                errors.append({"platform": plat, "query": qtext, "code": "official_quota_unavailable", "message": str(exc)})
            except _MetaAccessError as exc:
                errors.append({"platform": plat, "query": qtext, "code": exc.code, "message": str(exc)})
            except Exception as exc:
                errors.append({"platform": plat, "query": qtext, "code": "official_channel_failed", "message": self._safe_error(exc)})
            finally:
                self.record_input(plat, qtext, all_items[first_item:])

        status = "completed" if all_items and not errors else ("partial" if all_items else "failed")
        return ResearchEnvelope(
            provider_id=self.provider_id,
            domain=self.domain,
            action="search",
            status=status,
            items=all_items,
            coverage={"tier": "tier2_official_free", "returned_items": len(all_items), "backends": backends},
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
        elif act == "comment":
            act = "comments"

        default_platform = normalize_platform(options.get("platform"))
        limit = int(options.get("limit", 20))
        include_posts = bool(options.get("include_posts", True))
        sort = str(options.get("sort", "popular")).lower()
        region = str(options.get("region", "US")).upper()
        all_items: List[NormalizedItem] = []
        raw_blobs: List[Any] = []
        errors: List[Dict[str, Any]] = []
        warnings: List[str] = []
        backends: List[str] = []

        for target in targets:
            first_item, first_warning = len(all_items), len(warnings)
            if act == "hot":
                plat = normalize_platform(target)
                val = target
            else:
                plat, val = parse_target_with_platform(target, default_platform=default_platform)
                if not plat and val.startswith(("http://", "https://")):
                    plat = detect_platform_from_url(val)
            if sensitive_argument(val):
                errors.append({"platform": plat, "code": "invalid_target", "message": "Private target rejected."})
                continue
            if (options.get("include_replies") or options.get("feed_kind", "all") != "all"
                    or options.get("include_media") or options.get("expand_thread")):
                errors.append({"platform": plat, "target": target, "code": "unsupported_filter",
                               "message": "This option is unavailable on the official channel."})
                continue
            try:
                if act == "hot" and plat == "threads" and self._threads_token:
                    if region not in {"BR", "JP", "TW", "US", "VN"}:
                        errors.append({"platform": plat, "target": target, "code": "unsupported_filter",
                                       "message": "Threads trends support BR, JP, TW, US and VN."})
                        continue
                    items, raw, meta = self._threads_trending(region=region, limit=limit)
                elif act == "hot" and plat == "youtube" and self._youtube_key:
                    items, raw, meta = self._youtube_most_popular(region=region, limit=limit)
                elif act == "hot" and plat == "reddit" and self._has_reddit_oauth():
                    items, raw, meta = self._reddit_oauth_hot(board=str(options.get("board", "popular")), limit=limit)
                elif act == "profile" and plat == "threads" and self._threads_token:
                    items, raw, meta = self._threads_profile_lookup(val, limit=limit)
                elif act == "profile" and plat == "youtube" and self._youtube_key:
                    items, raw, meta = self._youtube_profile_efficient(val, limit=limit, include_posts=include_posts)
                elif act == "profile" and plat == "reddit" and self._has_reddit_oauth():
                    items, raw, meta = self._reddit_oauth_profile(val, limit=limit, include_posts=include_posts)
                elif act == "profile" and plat == "instagram" and self._meta_token and self._meta_ig_uid:
                    items, raw, meta = self._ig_business_discovery(val, limit=limit, include_posts=include_posts)
                elif act == "comments" and plat == "youtube" and self._youtube_key:
                    items, raw, meta = self._youtube_comments(val, limit=limit, sort=sort)
                elif act == "comments" and plat == "reddit" and self._has_reddit_oauth():
                    items, raw, meta = self._reddit_oauth_comments(val, limit=limit)
                elif act == "post" and plat == "douyin" and self._has_douyin_cli():
                    items, raw, meta = self._douyin_open_cli_text(val)
                else:
                    if plat == "instagram" and act == "profile":
                        raise RuntimeError("Instagram 专业账户资料需 META_GRAPH_ACCESS_TOKEN 和 META_IG_USER_ID。"
                                           "见 yichen-research setup instagram --format markdown。")
                    raise RuntimeError(f"No configured official channel for ({plat}, {act}). See yichen-research setup {plat} --format markdown.")
                if act == "profile":
                    if not include_posts:
                        items = [item for item in items if item.item_type == "profile"]
                    if not any(item.item_type == "profile" for item in items):
                        raise RuntimeError("Official data did not contain a profile.")
                if not items:
                    errors.append({"platform": plat, "target": target, "code": "empty_result", "message": "Official lookup returned no matching items."})
                    continue
                if (act == "profile" and options.get("include_posts", True)
                        and not any(item.item_type == "post" for item in items)
                        and items[0].metrics.get("posts") != 0):
                    warnings.append("recent_posts_unavailable")
                if act == "post" and options.get("include_transcript") and not any(it.transcript for it in items):
                    warnings.append("transcript_unavailable")
                if plat in {"zhihu", "douyin"} and any(
                        sensitive_argument(json.dumps(item.to_public_dict(), ensure_ascii=False)) for item in items):
                    raise ValueError("Official tool returned private data.")
                all_items.extend(items)
                raw_blobs.append(raw)
                backends.append(f"{plat}:official")
            except _MetaAccessError as exc:
                errors.append({"platform": plat, "target": target, "code": exc.code, "message": str(exc)})
            except Exception as exc:
                errors.append({"platform": plat, "target": target, "code": "official_channel_failed", "message": self._safe_error(exc)})
            finally:
                self.record_input(plat, val, all_items[first_item:], warnings[first_warning:])

        status = "completed" if all_items and not errors and not warnings else ("partial" if all_items else "failed")
        return ResearchEnvelope(
            provider_id=self.provider_id,
            domain=self.domain,
            action=act,
            status=status,
            items=all_items,
            coverage={"tier": "tier2_official_free", "returned_items": len(all_items), "backends": backends,
                      "warnings": list(dict.fromkeys(warnings))},
            billing={"charged_credits": 0, "charged_usd": 0.0},
            hygiene=compute_hygiene_stats(raw_blobs, all_items),
            errors=errors,
        )

    # ---------- Official Channel Implementations ----------

    def _threads_get(self, endpoint: str, params: Dict[str, Any]) -> Dict[str, Any]:
        url = f"https://graph.threads.com/v1.0/{endpoint}?{urllib.parse.urlencode(params)}"
        headers = {"Accept": "application/json", "Authorization": f"Bearer {self._threads_token}"}
        resp = self.transport("GET", url, headers, None, 15.0, False)
        if resp.status in (400, 401, 403):
            with suppress(ValueError):
                denied = resp.json()
                error = denied.get("error") if isinstance(denied, dict) else None
                if isinstance(error, dict) and error.get("code") == 10:
                    scope = "profile_discovery" if endpoint == "profile_lookup" else endpoint
                    raise _MetaAccessError(f"threads_{scope}_permission_denied",
                                           f"Threads denied {endpoint} (10). Check threads_{scope} access.")
                if isinstance(error, dict) and error.get("code") == 190:
                    raise _MetaAccessError("threads_token_invalid", "Threads token is invalid or expired (190).")
        if resp.status != 200:
            raise RuntimeError(f"Threads {endpoint} returned HTTP {resp.status}")
        payload = resp.json()
        if not isinstance(payload, dict):
            raise RuntimeError(f"Unrecognized Threads {endpoint} response.")
        return payload

    def _threads_search(self, query: str, *, limit: int) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        payload = self._threads_get("keyword_search", {
            "q": query, "search_type": "TOP", "fields": "id,text,username,permalink,timestamp,media_type",
            "limit": min(limit, 100),
        })
        if not isinstance(payload.get("data"), list):
            raise RuntimeError("Unrecognized Threads search response.")
        items: List[NormalizedItem] = []
        for row in payload["data"][:limit]:
            metrics, approx, missing = extract_metrics({})
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id=self.provider_id,
                    platform="threads",
                    item_type="search_hit",
                    canonical_url=clean_text(row.get("permalink")),
                    item_id=str(row.get("id") or ""),
                    text=clean_text(row.get("text")),
                    author_handle=clean_text(row.get("username")),
                    published_at=normalize_timestamp(row.get("timestamp")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            )
        return items, payload, {"backend": "threads_official_keyword_search"}

    def _threads_trending(self, *, region: str, limit: int) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        payload = self._threads_get("trending_topics", {"country_code": region})
        rows = payload.get("trends", payload.get("data"))
        if not isinstance(rows, list):
            raise RuntimeError("Unrecognized Threads trends response.")
        items: List[NormalizedItem] = []
        for idx, row in enumerate(rows, 1):
            if len(items) >= limit:
                break
            if not isinstance(row, dict):
                continue
            title = row.get("title") or row.get("name") or row.get("topic")
            topic = clean_text(title) if isinstance(title, str) else None
            if not topic:
                continue
            metrics, approx, missing = extract_metrics({})
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id=self.provider_id,
                    platform="threads",
                    item_type="hot_topic",
                    canonical_url=f"https://www.threads.com/search?q={urllib.parse.quote(topic, safe='')}",
                    item_id=str(row.get("trend_id") or row.get("id") or idx),
                    title=topic,
                    text=clean_text(row.get("description")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                    extra={"hot_rank": idx, "country_code": region},
                )
            )
        return items, payload, {"backend": "threads_official_trending"}

    def _threads_profile_lookup(self, target: str, *, limit: int) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        handle = re.sub(r"^https?://(?:www\.)?threads\.(?:com|net)/@", "", target.strip()).strip("/").lstrip("@")
        prof = self._threads_get("profile_lookup", {
            "username": handle, "fields": "username,name,biography,follower_count,is_verified",
        })
        if not (prof.get("username") or prof.get("name")):
            raise RuntimeError("Threads response has no profile.")
        metrics, approx, missing = extract_metrics({"followers": prof.get("follower_count")})
        return (
            [
                NormalizedItem(
                    source_domain="social",
                    provider_id=self.provider_id,
                    platform="threads",
                    item_type="profile",
                    canonical_url=f"https://www.threads.com/@{handle}",
                    title=clean_text(prof.get("name") or handle),
                    text=clean_text(prof.get("biography")),
                    author_name=clean_text(prof.get("name")),
                    author_handle=clean_text(prof.get("username") or handle),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                    extra={"verified": prof.get("is_verified")},
                )
            ],
            prof,
            {"backend": "threads_official_profile_lookup"},
        )

    def _youtube_get(self, endpoint: str, params: str) -> HttpResponse:
        headers = {"Accept": "application/json", "X-Goog-Api-Key": self._youtube_key}
        return self.transport("GET", f"https://www.googleapis.com/youtube/v3/{endpoint}?{params}",
                              headers, None, 15.0, False)

    def _youtube_most_popular(self, *, region: str, limit: int) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        params = urllib.parse.urlencode(
            {
                "part": "snippet,statistics",
                "chart": "mostPopular",
                "regionCode": region,
                "maxResults": min(limit, 50),
            }
        )
        resp = self._youtube_get("videos", params)
        if resp.status != 200:
            raise RuntimeError(f"YouTube Data API mostPopular returned HTTP {resp.status}")
        payload = resp.json()
        items: List[NormalizedItem] = []
        for idx, row in enumerate((payload.get("items") or [])[:limit], 1):
            sn = row.get("snippet") or {}
            st = row.get("statistics") or {}
            vid = str(row.get("id") or "")
            metrics, approx, missing = extract_metrics(
                {"views": st.get("viewCount"), "likes": st.get("likeCount"), "comments": st.get("commentCount")}
            )
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id=self.provider_id,
                    platform="youtube",
                    item_type="post",
                    canonical_url=f"https://www.youtube.com/watch?v={vid}" if vid else None,
                    item_id=vid or str(idx),
                    title=clean_text(sn.get("title")),
                    text=clean_text(sn.get("description"), max_chars=400),
                    author_name=clean_text(sn.get("channelTitle")),
                    author_id=sn.get("channelId"),
                    published_at=normalize_timestamp(sn.get("publishedAt")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                    extra={"hot_rank": idx, "region": region, "quota_units": 1},
                )
            )
        return items, payload, {"backend": "youtube_data_api_v3_mostPopular"}

    def _youtube_search(self, query: str, *, limit: int) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        params = urllib.parse.urlencode(
            {"part": "snippet", "type": "video", "q": query, "maxResults": min(limit, 50)}
        )
        resp = self._youtube_get("search", params)
        if resp.status != 200:
            raise RuntimeError(f"YouTube Data API search returned HTTP {resp.status}")
        payload = resp.json()
        items: List[NormalizedItem] = []
        for row in (payload.get("items") or [])[:limit]:
            vid = str(((row.get("id") or {}).get("videoId")) or "")
            sn = row.get("snippet") or {}
            metrics, approx, missing = extract_metrics({})
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id=self.provider_id,
                    platform="youtube",
                    item_type="search_hit",
                    canonical_url=f"https://www.youtube.com/watch?v={vid}" if vid else None,
                    item_id=vid or None,
                    title=clean_text(sn.get("title")),
                    text=clean_text(sn.get("description")),
                    author_name=clean_text(sn.get("channelTitle")),
                    author_id=sn.get("channelId"),
                    published_at=normalize_timestamp(sn.get("publishedAt")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            )
        return items, payload, {"backend": "youtube_data_api_v3_search"}

    def _youtube_profile_efficient(self, target: str, *, limit: int, include_posts: bool = True) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        """Quota-optimized channel fetch: channels.list (1u) + uploads playlistItems (1u) = 2 units for 50 items."""
        raw = target.strip().rstrip("/")
        m_uc = re.search(r"(UC[A-Za-z0-9_-]{22})", raw)
        qs: Dict[str, Any] = {"part": "snippet,statistics,contentDetails"}
        if m_uc:
            qs["id"] = m_uc.group(1)
        else:
            handle = re.sub(r"^https?://(?:www\.)?youtube\.com/", "", raw).lstrip("@")
            qs["forHandle"] = f"@{handle}"
        ch_resp = self._youtube_get("channels", urllib.parse.urlencode(qs))
        if ch_resp.status != 200:
            raise RuntimeError(f"YouTube channels.list returned HTTP {ch_resp.status}")
        ch_data = ch_resp.json()
        ch_items = ch_data.get("items") or []
        if not ch_items:
            raise RuntimeError(f"YouTube channel not found for {target!r}")
        ch = ch_items[0]
        sn = ch.get("snippet") or {}
        st = ch.get("statistics") or {}
        cid = str(ch.get("id") or "")
        uploads_pl = (((ch.get("contentDetails") or {}).get("relatedPlaylists")) or {}).get("uploads") or (f"UU{cid[2:]}" if cid.startswith("UC") else "")
        metrics, approx, missing = extract_metrics(
            {"followers": st.get("subscriberCount"), "views": st.get("viewCount"), "posts": st.get("videoCount")}
        )
        out: List[NormalizedItem] = [
            NormalizedItem(
                source_domain="social",
                provider_id=self.provider_id,
                platform="youtube",
                item_type="profile",
                canonical_url=f"https://www.youtube.com/channel/{cid}" if cid else target,
                item_id=cid or None,
                title=clean_text(sn.get("title")),
                text=clean_text(sn.get("description")),
                author_name=clean_text(sn.get("title")),
                author_handle=clean_text(sn.get("customUrl")),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
            )
        ]
        if uploads_pl and include_posts:
            with suppress(*OPTIONAL_ERRORS):
                pl_qs = urllib.parse.urlencode(
                    {"part": "snippet", "playlistId": uploads_pl, "maxResults": min(limit, 50)}
                )
                pl_resp = self._youtube_get("playlistItems", pl_qs)
                if pl_resp.status == 200:
                    for row in (pl_resp.json().get("items") or [])[:limit]:
                        psn = row.get("snippet") or {}
                        vid = ((psn.get("resourceId") or {}).get("videoId")) or ""
                        pm, pa, pmiss = extract_metrics({})
                        out.append(
                            NormalizedItem(
                                source_domain="social",
                                provider_id=self.provider_id,
                                platform="youtube",
                                item_type="post",
                                canonical_url=f"https://www.youtube.com/watch?v={vid}" if vid else None,
                                item_id=vid or None,
                                title=clean_text(psn.get("title")),
                                text=clean_text(psn.get("description"), max_chars=300),
                                author_name=clean_text(sn.get("title")),
                                author_id=cid or None,
                                published_at=normalize_timestamp(psn.get("publishedAt")),
                                metrics=pm,
                                approx_metrics=pa,
                                missing_fields=pmiss,
                            )
                        )
        return out, ch_data, {"backend": "youtube_data_api_v3_efficient_channel", "quota_units": 2 if uploads_pl and include_posts else 1}

    def _youtube_comments(self, url_or_id: str, *, limit: int, sort: str = "popular") -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        m = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})", url_or_id)
        vid = m.group(1) if m else url_or_id.strip()
        order = "time" if sort == "latest" else "relevance"
        qs = urllib.parse.urlencode(
            {"part": "snippet", "videoId": vid, "maxResults": min(limit, 100), "order": order}
        )
        resp = self._youtube_get("commentThreads", qs)
        if resp.status != 200:
            raise RuntimeError(f"YouTube commentThreads returned HTTP {resp.status}")
        payload = resp.json()
        items: List[NormalizedItem] = []
        for row in (payload.get("items") or [])[:limit]:
            top = (((row.get("snippet") or {}).get("topLevelComment")) or {}).get("snippet") or {}
            metrics, approx, missing = extract_metrics(
                {"likes": top.get("likeCount"), "comments": (row.get("snippet") or {}).get("totalReplyCount")}
            )
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id=self.provider_id,
                    platform="youtube",
                    item_type="comment",
                    canonical_url=f"https://www.youtube.com/watch?v={vid}",
                    item_id=str(row.get("id") or ""),
                    text=clean_text(top.get("textOriginal") or top.get("textDisplay")),
                    author_name=clean_text(top.get("authorDisplayName")),
                    published_at=normalize_timestamp(top.get("publishedAt")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            )
        return items, payload, {"backend": "youtube_data_api_v3_comments", "quota_units": 1}

    # Both Business Discovery and Ads Archive document access_token in the query.
    # Keep it on the original HTTPS request only, never in diagnostics or redirects.
    def _meta_get(self, endpoint: str, params: str) -> HttpResponse:
        url = f"https://graph.facebook.com/v25.0/{endpoint}?{params}"
        return self.transport("GET", url, {"Accept": "application/json"}, None, 15.0, False)

    def _ig_business_discovery(self, target: str, *, limit: int, include_posts: bool = True) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        handle = re.sub(r"^https?://(?:www\.)?instagram\.com/", "", target.strip()).strip("/").lstrip("@")
        fields = (
            f"business_discovery.username({handle})"
            f"{{id,username,name,biography,followers_count,follows_count,media_count,"
            f"media.limit({min(limit, 25)}){{id,caption,like_count,comments_count,timestamp,permalink,media_type}}}}"
        )
        qs = urllib.parse.urlencode({"fields": fields, "access_token": self._meta_token})
        resp = self._meta_get(urllib.parse.quote(self._meta_ig_uid, safe=""), qs)
        if resp.status != 200:
            raise RuntimeError(f"Instagram Business Discovery returned HTTP {resp.status}")
        payload = resp.json()
        bd = payload.get("business_discovery") or {}
        metrics, approx, missing = extract_metrics(
            {
                "followers": bd.get("followers_count"),
                "following": bd.get("follows_count"),
                "posts": bd.get("media_count"),
            }
        )
        items: List[NormalizedItem] = [
            NormalizedItem(
                source_domain="social",
                provider_id=self.provider_id,
                platform="instagram",
                item_type="profile",
                canonical_url=f"https://www.instagram.com/{handle}/",
                item_id=str(bd.get("id") or ""),
                title=clean_text(bd.get("name") or handle),
                text=clean_text(bd.get("biography")),
                author_name=clean_text(bd.get("name")),
                author_handle=clean_text(bd.get("username") or handle),
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
            )
        ]
        for media in (((bd.get("media") or {}).get("data") or [])[:limit] if include_posts else []):
            mm, ma, mmiss = extract_metrics({"likes": media.get("like_count"), "comments": media.get("comments_count")})
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id=self.provider_id,
                    platform="instagram",
                    item_type="post",
                    canonical_url=clean_text(media.get("permalink")),
                    item_id=str(media.get("id") or ""),
                    text=clean_text(media.get("caption")),
                    author_handle=handle,
                    published_at=normalize_timestamp(media.get("timestamp")),
                    metrics=mm,
                    approx_metrics=ma,
                    missing_fields=mmiss,
                )
            )
        return items, payload, {"backend": "meta_ig_business_discovery"}

    def _meta_ads_search(self, platform: str, query: str, *, limit: int, country: str) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        if not re.fullmatch("[a-zA-Z]{2}", country):
            raise ValueError("Ad searches require a two-letter country code.")
        qs = urllib.parse.urlencode(
            {
                "ad_reached_countries": json.dumps([country.upper()]),
                "publisher_platforms": json.dumps([platform]),
                "search_terms": query,
                "ad_active_status": "ALL",
                "fields": "id,page_name,ad_creative_bodies,ad_delivery_start_time,eu_total_reach",
                "limit": min(limit, 50),
                "access_token": self._meta_token,
            }
        )
        resp = self._meta_get("ads_archive", qs)
        if resp.status in (400, 401, 403):
            try:
                denied = resp.json()
            except ValueError:
                denied = None
            error = denied.get("error") if isinstance(denied, dict) else None
            if isinstance(error, dict) and error.get("code") == 10:
                detail = "10/2332002" if error.get("error_subcode") == 2332002 else "10"
                raise _MetaAccessError(
                    "meta_ad_library_permission_denied",
                    f"Meta Ad Library permission denied ({detail}). Check identity, residence and app access "
                    "(https://www.facebook.com/ads/library/api/). The --region filter selects ad delivery "
                    "only. If your residence is unavailable, pause enrollment. For active ads see "
                    "https://www.facebook.com/ads/library/",
                )
            if isinstance(error, dict) and error.get("code") == 190:
                raise _MetaAccessError(
                    "meta_graph_token_invalid",
                    "The Meta user token is invalid or expired (190). Renew it for the Ad Library app.",
                )
        if resp.status != 200:
            raise RuntimeError(f"Meta Ad Library API returned HTTP {resp.status}")
        payload = resp.json()
        items: List[NormalizedItem] = []
        for row in (payload.get("data") or [])[:limit]:
            bodies = row.get("ad_creative_bodies") or []
            # Snapshot links can carry a user token. Cite the public library ID only.
            ad_id = str(row.get("id") or "")
            public_url = f"https://www.facebook.com/ads/library/?id={ad_id}" if re.fullmatch("[0-9]+", ad_id) else None
            metrics, approx, missing = extract_metrics({})
            reach, _ = parse_metric_count(row.get("eu_total_reach"))
            if reach is not None and reach >= 0:
                metrics["eu_total_reach"] = reach
                approx["eu_total_reach"] = True
            else:
                metrics["eu_total_reach"] = None
                missing.append("metrics.eu_total_reach")
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id=self.provider_id,
                    platform=platform,
                    item_type="ad_creative",
                    canonical_url=public_url,
                    item_id=ad_id,
                    text=clean_text(bodies[0] if bodies else None),
                    author_name=clean_text(row.get("page_name")),
                    published_at=normalize_timestamp(row.get("ad_delivery_start_time")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            )
        return items, payload, {"backend": "meta_ad_library_api"}

    def _zhihu_get(self, path: str, params: Dict[str, Any]) -> Any:
        resp = self.transport(
            "GET", f"https://developer.zhihu.com/api/v1/{path}?{urllib.parse.urlencode(params)}",
            {"Authorization": f"Bearer {self._zhihu_token}", "X-Request-Timestamp": str(int(time.time())),
             "Content-Type": "application/json", "Accept": "application/json"},
            None, 15.0, False,
        )
        if resp.status != 200:
            raise RuntimeError(f"Zhihu Open API returned HTTP {resp.status}")
        return resp.json()

    def _reserve_zhihu_search(self, budget: Optional[int]) -> int:
        """Bound this batch locally too, because the shared quota counter can lag."""
        exhausted = "Zhihu free search quota exhausted. Search skipped."
        if budget == 0:
            raise _QuotaUnavailable(exhausted)
        try:
            payload = self._zhihu_get("quota", {"APIIDs": "zhihu_search"})
        except Exception as exc:
            raise _QuotaUnavailable("Could not verify Zhihu free search quota. Search skipped.") from exc
        unknown = "No reliable Zhihu free search quota. Search skipped."
        if not isinstance(payload, dict) or str(payload.get("Code")) != "0" or not isinstance(payload.get("Data"), list):
            raise _QuotaUnavailable(unknown)
        remaining = [
            row.get("RemainingQuota") for row in payload["Data"]
            if isinstance(row, dict) and row.get("APIID") == "zhihu_search"
        ]
        if len(remaining) != 1 or type(remaining[0]) is not int or remaining[0] < 0:
            raise _QuotaUnavailable(unknown)
        if remaining[0] == 0:
            raise _QuotaUnavailable(exhausted)
        verified = remaining[0] if budget is None else min(budget, remaining[0])
        return verified - 1

    def _zhihu_official_search(self, query: str, *, limit: int) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        if self._zhihu_token:
            payload = self._zhihu_get("content/zhihu_search", {"Query": query.strip(), "Count": min(limit, 10)})
        else:
            if query.strip().startswith("-"):
                raise ValueError("Invalid search query starting with '-'.")
            binary = configured_tool(self._zhihu_bin, "zhihu-cli", self.cmd_runner)
            count = str(min(limit, 10))
            # NNNNzs/zhihu-cli takes `search -q <text>`; the original contract used `search zhihu <text> --json`.
            # It also mixes module cards (major, hot_timing, relevant_query) into results, so over-fetch.
            rc, stdout, _stderr = self.cmd_runner([binary, "search", "-q", query, "--limit", str(min(max(limit * 3, 10), 30))], 20.0)
            if rc != 0 or not stdout.strip():
                rc, stdout, _stderr = self.cmd_runner([binary, "search", "zhihu", query, "--limit", count, "--json"], 20.0)
            if rc != 0 or not stdout.strip():
                raise RuntimeError("zhihu-cli search returned non-zero status")
            payload = json.loads(stdout)
        rows = _zhihu_rows(payload)
        items: List[NormalizedItem] = []
        for row in rows[:limit]:
            if not isinstance(row, dict):
                continue
            url = clean_text(row.get("Url") or row.get("url"))
            title = clean_text(row.get("Title") or row.get("title"))
            text = clean_text(row.get("ContentText") or row.get("snippet") or row.get("excerpt"))
            if not (url or title or text):
                continue
            metrics, approx, missing = extract_metrics(
                {"likes": row.get("VoteUpCount", row.get("voteup_count")),
                 "comments": row.get("CommentCount", row.get("comment_count"))}
            )
            items.append(
                NormalizedItem(
                    source_domain="social",
                    provider_id=self.provider_id,
                    platform="zhihu",
                    item_type="search_hit",
                    canonical_url=url,
                    item_id=clean_text(row.get("ContentID") or row.get("content_id") or row.get("id")),
                    title=title,
                    text=text,
                    author_name=clean_text(row.get("AuthorName") or row.get("author_name") or row.get("author")),
                    published_at=normalize_timestamp(row.get("CreateTime") or row.get("create_time")),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            )
        if rows and not items:
            raise RuntimeError("Unrecognized Zhihu search items")
        return items, payload, {"backend": "zhihu_open_api" if self._zhihu_token else "zhihu_open_platform_cli"}

    def _douyin_open_cli_text(self, target: str) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        video_id = douyin_video_id(target, transport=self.transport)
        binary = configured_tool(self._douyin_bin, "douyin-open-cli", self.cmd_runner)
        rc, stdout, _stderr = self.cmd_runner([binary, "video", "text", "--video-id", video_id], 25.0)
        if rc != 0 or not stdout.strip():
            raise RuntimeError("douyin-open-cli video text failed or requires authorization")
        payload = json.loads(stdout)
        data = payload
        for _ in range(3):
            if data.get("ok") is False or data.get("err_no") not in (None, 0, "0"):
                raise RuntimeError("Douyin could not return text for this video. Verify account and video access.")
            if not isinstance(data.get("data"), dict):
                break
            data = data["data"]
        text = data.get("high_quality_text") or data.get("text")
        if not isinstance(text, str) or not text.strip():
            raise RuntimeError("Douyin returned no transcript for this video.")
        metrics, approx, missing = extract_metrics({})
        return (
            [
                NormalizedItem(
                    source_domain="social",
                    provider_id=self.provider_id,
                    platform="douyin",
                    item_type="post",
                    canonical_url=f"https://www.douyin.com/video/{video_id}",
                    item_id=video_id,
                    title=clean_text(data.get("title")),
                    transcript=clean_text(text),
                    metrics=metrics,
                    approx_metrics=approx,
                    missing_fields=missing,
                )
            ],
            payload,
            {"backend": "douyin_open_cli_video_text"},
        )

    def _reddit_access_token(self) -> str:
        tok, exp = self._reddit_token_cache
        now = time.monotonic()
        if tok and now < exp:
            return tok
        basic = base64.b64encode(f"{self._reddit_cid}:{self._reddit_secret}".encode("utf-8")).decode("ascii")
        body = urllib.parse.urlencode({"grant_type": "client_credentials"}).encode("utf-8")
        resp = self.transport(
            "POST",
            "https://www.reddit.com/api/v1/access_token",
            {
                "Authorization": f"Basic {basic}",
                "User-Agent": self._reddit_ua,
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            body,
            15.0,
            True,
        )
        if resp.status != 200:
            raise RuntimeError(f"Reddit OAuth2 access_token returned HTTP {resp.status}")
        payload = resp.json()
        access_token = str(payload.get("access_token") or "").strip()
        if not access_token:
            raise RuntimeError("Reddit OAuth2 response did not contain access_token")
        expires_in = float(payload.get("expires_in") or 3600)
        self._reddit_token_cache = (access_token, now + max(60.0, expires_in - 60.0))
        return access_token

    def _reddit_oauth_headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self._reddit_access_token()}",
            "User-Agent": self._reddit_ua,
            "Accept": "application/json",
        }

    def _reddit_child_to_item(self, d: Dict[str, Any], *, item_type: str = "post", rank: Optional[int] = None) -> NormalizedItem:
        permalink = str(d.get("permalink") or "")
        url = f"https://www.reddit.com{permalink}" if permalink.startswith("/") else (permalink or clean_text(d.get("url")))
        metrics, approx, missing = extract_metrics(
            {"score": d.get("score"), "upvotes": d.get("ups"), "comments": d.get("num_comments")}
        )
        extra: Dict[str, Any] = {"subreddit": d.get("subreddit")}
        if rank is not None:
            extra["hot_rank"] = rank
        dest = str(d.get("url_overridden_by_dest") or d.get("url") or "")
        if dest and re.search(r"\.(?:jpg|jpeg|png|webp|gif)(?:\?|$)", dest, re.IGNORECASE):
            extra["image_urls"] = [dest]
        media = (d.get("secure_media") or d.get("media") or {})
        rv = media.get("reddit_video") if isinstance(media, dict) else None
        if isinstance(rv, dict) and rv.get("fallback_url"):
            extra["video_url"] = rv.get("fallback_url")
        return NormalizedItem(
            source_domain="social",
            provider_id=self.provider_id,
            platform="reddit",
            item_type=item_type,
            canonical_url=url,
            item_id=str(d.get("id") or ""),
            title=clean_text(d.get("title")),
            text=clean_text(d.get("selftext")),
            author_name=clean_text(d.get("author")),
            author_handle=clean_text(d.get("author")),
            published_at=normalize_timestamp(d.get("created_utc")),
            metrics=metrics,
            approx_metrics=approx,
            missing_fields=missing,
            extra=extra,
        )

    def _reddit_oauth_search(self, query: str, *, limit: int, sort: str = "relevance") -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        sort_map = {"relevance": "relevance", "latest": "new", "popular": "top"}
        r_sort = sort_map.get(sort, "relevance")
        m_sub = re.match(r"^r/([A-Za-z0-9_]+)\s+(.+)$", query.strip())
        if m_sub:
            sub_slug, q_rest = m_sub.group(1), m_sub.group(2)
            qs = urllib.parse.urlencode({"q": q_rest, "restrict_sr": "on", "sort": r_sort, "limit": min(limit, 100), "raw_json": 1})
            endpoint = f"https://oauth.reddit.com/r/{urllib.parse.quote(sub_slug)}/search.json?{qs}"
        else:
            qs = urllib.parse.urlencode({"q": query, "sort": r_sort, "limit": min(limit, 100), "raw_json": 1})
            endpoint = f"https://oauth.reddit.com/search.json?{qs}"
        resp = self.transport("GET", endpoint, self._reddit_oauth_headers(), None, 15.0, True)
        if resp.status != 200:
            raise RuntimeError(f"Reddit OAuth2 search returned HTTP {resp.status}")
        payload = resp.json()
        children = ((payload.get("data") or {}).get("children")) or []
        items = [
            self._reddit_child_to_item(ch.get("data") or {}, item_type="search_hit")
            for ch in children[:limit]
            if isinstance(ch, dict) and isinstance(ch.get("data"), dict)
        ]
        return items, payload, {"backend": "reddit_official_oauth_search"}

    def _reddit_oauth_hot(self, *, board: str, limit: int) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        sub_slug = "popular" if board in {"", "all", "popular"} else board.lstrip("r/").strip("/")
        qs = urllib.parse.urlencode({"limit": min(limit, 100), "raw_json": 1})
        resp = self.transport("GET", f"https://oauth.reddit.com/r/{urllib.parse.quote(sub_slug)}/hot.json?{qs}", self._reddit_oauth_headers(), None, 15.0, True)
        if resp.status != 200:
            raise RuntimeError(f"Reddit OAuth2 hot returned HTTP {resp.status}")
        payload = resp.json()
        children = ((payload.get("data") or {}).get("children")) or []
        items = [
            self._reddit_child_to_item(ch.get("data") or {}, item_type="post", rank=idx)
            for idx, ch in enumerate(children[:limit], 1)
            if isinstance(ch, dict) and isinstance(ch.get("data"), dict)
        ]
        return items, payload, {"backend": f"reddit_official_oauth_hot({sub_slug})"}

    def _reddit_oauth_profile(self, target: str, *, limit: int, include_posts: bool = True) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        username = re.sub(r"^(?:https?://(?:www\.)?reddit\.com/)?(?:user|u)/", "", target.strip().strip("/"), flags=re.I).strip("/").lstrip("@")
        hdrs = self._reddit_oauth_headers()
        about_resp = self.transport("GET", f"https://oauth.reddit.com/user/{urllib.parse.quote(username)}/about.json?raw_json=1", hdrs, None, 15.0, True)
        if about_resp.status != 200:
            raise RuntimeError(f"Reddit OAuth2 user about returned HTTP {about_resp.status}")
        about = (about_resp.json().get("data")) or {}
        if not (about.get("name") or about.get("id")):
            raise RuntimeError("Reddit response has no profile.")
        sub_Info = about.get("subreddit") or {}
        metrics, approx, missing = extract_metrics(
            {"followers": sub_Info.get("subscribers")}
        )
        out: List[NormalizedItem] = [
            NormalizedItem(
                source_domain="social",
                provider_id=self.provider_id,
                platform="reddit",
                item_type="profile",
                canonical_url=f"https://www.reddit.com/user/{username}/",
                item_id=str(about.get("id") or username),
                title=clean_text(sub_Info.get("title") or username),
                text=clean_text(sub_Info.get("public_description")),
                author_name=username,
                author_handle=username,
                published_at=normalize_timestamp(about.get("created_utc")),
                extra={key: about[key] for key in ("link_karma", "comment_karma") if key in about},
                metrics=metrics,
                approx_metrics=approx,
                missing_fields=missing,
            )
        ]
        if include_posts:
            with suppress(*OPTIONAL_ERRORS):
                posts_qs = urllib.parse.urlencode({"limit": min(limit, 100), "raw_json": 1})
                posts_resp = self.transport("GET", f"https://oauth.reddit.com/user/{urllib.parse.quote(username)}/submitted.json?{posts_qs}", hdrs, None, 15.0, True)
                if posts_resp.status == 200:
                    for ch in (((posts_resp.json().get("data") or {}).get("children")) or [])[:limit]:
                        if isinstance(ch, dict) and isinstance(ch.get("data"), dict):
                            out.append(self._reddit_child_to_item(ch["data"], item_type="post"))
        return out, about, {"backend": "reddit_official_oauth_profile"}

    def _reddit_oauth_comments(self, url_or_id: str, *, limit: int) -> Tuple[List[NormalizedItem], Any, Dict[str, Any]]:
        m = re.search(r"/comments/([a-z0-9]+)/", url_or_id, re.IGNORECASE)
        pid = m.group(1) if m else url_or_id.strip()
        qs = urllib.parse.urlencode({"limit": min(limit, 100), "raw_json": 1})
        resp = self.transport("GET", f"https://oauth.reddit.com/comments/{urllib.parse.quote(pid)}.json?{qs}", self._reddit_oauth_headers(), None, 15.0, True)
        if resp.status != 200:
            raise RuntimeError(f"Reddit OAuth2 comments returned HTTP {resp.status}")
        payload = resp.json()
        tree = payload[1] if isinstance(payload, list) and len(payload) > 1 and isinstance(payload[1], dict) else {}
        items: List[NormalizedItem] = []

        def _walk(children: List[Any], depth: int) -> None:
            for ch in children:
                if len(items) >= limit or not isinstance(ch, dict) or ch.get("kind") != "t1":
                    continue
                d = ch.get("data") or {}
                cm, ca, cmiss = extract_metrics({"score": d.get("score"), "upvotes": d.get("ups")})
                items.append(
                    NormalizedItem(
                        source_domain="social",
                        provider_id=self.provider_id,
                        platform="reddit",
                        item_type="comment",
                        canonical_url=f"https://www.reddit.com{d.get('permalink')}" if d.get("permalink") else f"https://www.reddit.com/comments/{pid}",
                        item_id=str(d.get("id") or ""),
                        text=clean_text(d.get("body")),
                        author_name=clean_text(d.get("author")),
                        author_handle=clean_text(d.get("author")),
                        published_at=normalize_timestamp(d.get("created_utc")),
                        metrics=cm,
                        approx_metrics=ca,
                        missing_fields=cmiss,
                        extra={"depth": depth},
                    )
                )
                replies = d.get("replies")
                if isinstance(replies, dict):
                    _walk(((replies.get("data") or {}).get("children")) or [], depth + 1)

        _walk(((tree.get("data") or {}).get("children")) or [], 0)
        return items, payload, {"backend": "reddit_official_oauth_comments"}
