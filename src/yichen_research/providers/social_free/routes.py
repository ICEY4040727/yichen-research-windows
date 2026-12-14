"""Explicit supplemental source selection and bounded, target-specific failover."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Callable, List
from urllib.parse import unquote

from . import bili_lists, china_sources as cn, discussion, references, video_sources, visible, x_sources
from .discovery import PublicSourceError
from .http_utils import CmdRunner, HttpTransport, PRIVATE_TEXT
from .platforms_cn import bilibili_post
from .public_data import require
from .recovery import Result


SOURCES = (
    "aihot", "apizero", "apizero-archive", "arctic-id", "bili-basic", "bili-suggest", "carryfeed",
    "douyin-player", "ego", "fediverse", "fx", "fx-zh", "linkedin-embed", "monid", "oembed", "pullpush", "pullpush-id",
    "tikwm-topic", "uapi", "uapi-live", "wikidata", "xxapi", "ytdlp",
)


@dataclass(frozen=True)
class Route:
    name: str
    read: Callable[[], Result]
    key: str = ""

    def call(self) -> Result:
        result = self.read()
        for item in result[0]:
            item.extra["public_source"] = self.name
        return result


def archive_author(name: str, target: str, transport: HttpTransport) -> Route:
    via_posts = name == "pullpush-id"
    return Route(name, lambda: discussion.reddit_author(target, transport, via_posts=via_posts),
                 "pullpush" if via_posts else "reddit_archive")


def routes(platform: str, action: str, target: str, options: dict, transport: HttpTransport,
           runner: CmdRunner, source: str) -> List[Route]:
    limit = max(1, int(options.get("limit", 20)))
    include = bool(options.get("include_posts", True))
    paths = []
    if PRIVATE_TEXT.search(unquote(target)):
        require(not source, "invalid_target")
        return []
    if action == "post":
        if platform == "douyin" and video_sources.douyin_player_target(target):
            paths.append(Route("douyin-player", lambda: video_sources.douyin_title(target, transport)))
        elif platform == "bilibili" and re.fullmatch(cn.BILI_VIDEO, target):
            paths.append(Route("bili-basic", lambda: bilibili_post(
                target, source="bili-basic", transport=transport, include_media=bool(options.get("include_media")),
                include_transcript=bool(options.get("include_transcript")))))
            if "BV" in target:
                paths.append(Route("uapi", lambda: bilibili_post(target, source="uapi", transport=transport)))
        elif platform == "wechat" and re.fullmatch(cn.ARTICLE, target):
            paths.append(Route("apizero", lambda: cn.public_article(target, transport)))
            # Archival processing is an explicit operation, never an automatic side effect.
            if source == "apizero-archive":
                paths.append(Route(source, lambda: cn.public_article(target, transport, archive=True)))
        elif platform == "threads" and re.fullmatch(discussion.THREAD_LINK, target):
            paths += [Route("fediverse", lambda: discussion.federated(target, action, limit, transport)),
                      Route("carryfeed", lambda: discussion.carryfeed(target, action, limit, include, transport))]
        elif platform == "x" and re.fullmatch(x_sources.POST, target):
            paths.append(Route("fx", lambda: x_sources.read(target, action, transport)))
            if source == "fx-zh":
                paths.append(Route(source, lambda: x_sources.read(target, action, transport, chinese=True), "fx"))
        elif platform == "linkedin" and re.search(r"(?:activity-|activity:)\d{10,23}", target):
            paths.append(Route("linkedin-embed", lambda: references.linkedin_embed(target, transport), "linkedin_pages"))
        elif ((platform == "tiktok" and "/video/" in target) or
              (platform == "facebook" and re.search(r"/(?:videos|reel)/", target))):
            paths.append(Route("ytdlp", lambda: video_sources.video_metadata(platform, target, runner),
                               platform + "_ytdlp"))
        if platform in {"threads", "facebook", "instagram"} and source == "oembed":
            paths.append(Route(source, lambda: references.embed_card(platform, target, transport)))
    elif action in {"profile", "collection"}:
        if platform == "douyin" and action == "profile":
            paths.append(Route("apizero", lambda: cn.douyin_author(target, transport)))
        elif platform == "bilibili" and action == "profile" and target.startswith(("room/", "live/")):
            paths.append(Route("bili-room", lambda: bili_lists.room(target, transport)))
        elif platform == "bilibili" and action == "collection" and target.startswith(("season/", "season-rank/")):
            paths.append(Route("bili-series", lambda: bili_lists.series(target, limit, transport)))
        elif platform == "bilibili" and action == "collection" and target.startswith("favorites/"):
            paths.append(Route("bili-favorites", lambda: bili_lists.favorites(target, limit, transport)))
        elif platform == "bilibili" and action == "collection" and target.startswith(("tags/", "related/")):
            paths.append(Route("bili-video-list", lambda: bili_lists.video_list(target, limit, transport)))
        elif platform == "bilibili" and re.fullmatch(cn.BILI_CREATOR, target):
            paths.append(Route("uapi", lambda: cn.bilibili_author(
                target, transport, include_posts=include, limit=limit, collection=action == "collection")))
            if source == "uapi-live" and action == "profile":
                paths.append(Route(source, lambda: cn.bilibili_author(
                    target, transport, include_posts=False, limit=limit, live=True), "uapi"))
        elif platform == "zhihu" and action == "collection" and target.startswith(("daily/", "related/")):
            paths.append(Route("zhihu-list", lambda: cn.zhihu_list(target, limit, transport)))
        elif platform == "threads":
            paths.append(Route("carryfeed", lambda: discussion.carryfeed(target, action, limit, include, transport)))
        elif platform == "x" and action == "profile":
            paths.append(Route("fx", lambda: x_sources.read(target, action, transport)))
            if not source:
                paths.append(Route("fx-media", lambda: x_sources.media_author(target, transport), "fx"))
        elif platform == "x" and action == "collection" and target.startswith("media/"):
            paths.append(Route("fx-media", lambda: x_sources.media(target, limit, transport), "fx"))
        elif platform == "reddit" and action == "collection":
            if source == "pullpush-id" and re.fullmatch(r"r/[a-zA-Z0-9_]{1,32}/about", target):
                paths.append(Route(source, lambda: discussion.community(target, limit, transport, via_posts=True),
                                   "pullpush"))
            elif re.fullmatch(r"r/[a-zA-Z0-9_]{1,32}/(rules|wiki|about)", target):
                paths.append(Route("arctic-community", lambda: discussion.community(target, limit, transport), "reddit_archive"))
            elif source == "pullpush":
                paths.append(Route("pullpush", lambda: discussion.reddit_submissions(target, limit, transport)))
        elif platform == "reddit" and action == "profile" and source in {"arctic-id", "pullpush-id"}:
            paths.append(archive_author(source, target, transport))
    elif action == "comments":
        if platform == "youtube":
            paths.append(Route("ytdlp", lambda: video_sources.youtube_comments(
                target, limit, bool(options.get("include_replies")), options.get("sort", "popular"), runner),
                "youtube_ytdlp"))
        elif platform == "reddit":
            if source == "arctic-id":
                paths.append(Route(source, lambda: discussion.reddit_verified(target, limit, transport), "reddit_archive"))
            paths.append(Route("pullpush", lambda: discussion.reddit_verified(target, limit, transport, pullpush=True)))
        elif platform == "threads" and re.fullmatch(discussion.THREAD_LINK, target):
            paths.append(Route("fediverse", lambda: discussion.federated(target, action, limit, transport)))
    if source == "ego" or options.get("browser_read"):
        if action == "post" and visible.supported(platform, target):
            speech = bool(platform == "douyin" and options.get("browser_read") and options.get("include_transcript")
                          and not source)
            paths.append(Route("ego", lambda: visible.read(platform, target, runner, transcribe=speech),
                               platform + "_visible"))
        if action == "profile" and platform in {"zhihu", "douyin"}:
            url = visible.profile_url(target, platform)
            if url:
                paths.append(Route("ego", lambda: visible.read(platform, url, runner, profile=True), platform + "_visible"))
    if source:
        paths = [r for r in paths if r.name == source]
        if not paths:
            raise PublicSourceError("unsupported_filter", "Source does not support this target. See setup for examples.")
    return paths
