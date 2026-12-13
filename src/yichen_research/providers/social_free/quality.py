"""Content identity checks shared by the anonymous transports."""
from __future__ import annotations

import re
from typing import Any, Iterator, Optional
from urllib.parse import parse_qs, urlsplit

from ...core.normalize import clean_text


def visible_body(value: Any) -> Optional[str]:
    text = clean_text(value) if isinstance(value, str) else None
    if not text or re.fullmatch(r"\[(?:deleted|removed)(?: by (?:reddit|moderator[s]?))?\]", text, re.I):
        return None
    return text


def facebook_id(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    try:
        u = urlsplit(value)
        if u.scheme != "https" or u.netloc.lower() not in {"www.facebook.com", "m.facebook.com", "facebook.com"}:
            return None
    except ValueError:
        return None
    m = re.fullmatch(r"/(?:[^/]+/(?:videos|posts)/(?:[^/]+/)?|reel/)([a-zA-Z0-9]+)/?", u.path)
    if m:
        return m[1]
    if u.path.rstrip("/") in {"/permalink.php", "/story.php", "/watch", "/photo.php"}:
        key = {"/watch": "v", "/photo.php": "fbid"}.get(u.path.rstrip("/"), "story_fbid")
        ids = parse_qs(u.query, keep_blank_values=True).get(key, [])
        if len(ids) == 1 and re.fullmatch(r"[A-Za-z0-9]+", ids[0]):
            return ids[0]
    return None


def facebook_nodes(data: Any, target: Optional[str]) -> Iterator[dict]:
    """Follow the closest story. Never bind sibling suggestions to the requested post."""
    if not target:
        return
    stack = [(data, False, frozenset({target}))]
    while stack:
        node, bound, accepted = stack.pop()
        if isinstance(node, list):
            stack.extend((child, bound, accepted) for child in reversed(node))
            continue
        if not isinstance(node, dict):
            continue
        ids = {str(node[k]) for k in ("post_id", "story_fbid") if node.get(k) is not None}
        for part in (node, node.get("feedback")):
            if isinstance(part, dict):
                ids.update(filter(None, (facebook_id(part.get(k)) for k in
                                         ("url", "permalink_url", "wwwURL", "shareable_url", "canonical_url"))))
        if node.get("__typename") == "Story":
            # Facebook can publish two encodings of one post ID on the Story
            # itself. Keep that alias strictly inside this story's subtree.
            accepted = frozenset({target})
            number = str(node.get("post_id") or "")
            alias = facebook_id(node.get("permalink_url")) or ""
            if (target in {number, alias} and number.isdigit() and re.fullmatch(r"pfbid[A-Za-z0-9]{12,120}", alias)
                    and ids == {number, alias}):
                accepted = frozenset(ids)
            bound = bool(ids) and ids <= accepted
        elif ids:
            bound = ids <= accepted and (bound or target in ids)
        if bound:
            yield node
        stack.extend((child, bound, accepted) for child in reversed(list(node.values()))
                     if isinstance(child, (list, dict)))


def instagram_comments(data: Any, code: str, media_ids: set) -> Iterator[dict]:
    """Only accept a matching media_id or a comment container of this exact media."""
    stack = [(data, False, False)]
    containers = {"comments", "comments_connection", "preview_comments", "edge_media_to_parent_comment",
                  "edge_media_to_comment", "edge_media_preview_comment"}
    while stack:
        node, bound, in_comments = stack.pop()
        if isinstance(node, list):
            stack.extend((child, bound, in_comments) for child in reversed(node))
            continue
        if not isinstance(node, dict):
            continue
        if "shortcode" in node or ("code" in node and any(k in node for k in (*containers, "caption", "like_count"))):
            bound = (node.get("shortcode") or node.get("code")) == code
            in_comments = False
        sibling = node.get("media")
        if isinstance(sibling, dict):
            bound = (sibling.get("shortcode") or sibling.get("code")) == code
        if node.get("media_id") is not None:
            bound = str(node["media_id"]) in media_ids
            in_comments = bound
        if (bound and in_comments and visible_body(node.get("text")) and ("user" in node or "owner" in node)
                and ("comment_like_count" in node or ("created_at" in node and ("pk" in node or "id" in node)))):
            yield node
        for key, child in reversed(list(node.items())):
            if isinstance(child, (list, dict)) and key != "caption":
                stack.append((child, bound, in_comments or key in containers))


def threads_replies(blocks: Any, posts: list, root: dict) -> Iterator[dict]:
    """Prefer an explicit reply_to_post_id over any apparent ordering on the page."""
    from .http_utils import deep_find_dicts

    ids = {str(root[k]).split("_", 1)[0] for k in ("id", "pk") if root.get(k)}
    ids.add(root["code"])
    unambiguous = set()
    # Older pages disclose only an ordered thread_items group. Never join groups.
    for group in deep_find_dicts(blocks, lambda d: isinstance(d.get("thread_items"), list), max_hits=100):
        group_posts = [r["post"] for r in group["thread_items"]
                       if isinstance(r, dict) and isinstance(r.get("post"), dict)]
        if group_posts and group_posts[0].get("code") == root["code"]:
            unambiguous.update(id(p) for p in group_posts[1:])
    for post in posts:
        info = post.get("text_post_app_info") or {}
        parent = info.get("reply_to_post_id")
        if (str(parent) in ids if parent is not None else id(post) in unambiguous):
            caption = post.get("caption")
            if visible_body(caption.get("text") if isinstance(caption, dict) else caption):
                yield post
