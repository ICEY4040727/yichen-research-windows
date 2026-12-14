"""Content identity checks shared by the anonymous transports."""
from __future__ import annotations

import re
from typing import Any, Iterator, Optional
from urllib.parse import parse_qs, urlsplit

from ...core.normalize import clean_text


# Keep addresses out of literal evidence, including t.co/name and bare status links.
_TAIL = r"[^ \t\r\n\f\v，。！？；、：“”《》【】（）…]"
_ADDRESS = re.compile(
    r"(?:https?://|www\.)" + _TAIL + r"+|(?<![a-z0-9_-])(?:[a-z0-9][a-z0-9-]{0,62}\.)+"
    r"(?!js\b)[a-z]{2,63}(?![a-z0-9_-])(?::[0-9]{1,5})?(?:[/?#]" + _TAIL + r"*)?", re.I | re.ASCII)


_EMAIL = re.compile(r"(?<![\w.+-])[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,63}\b", re.I | re.ASCII)


def without_links(text: str) -> str:
    return _ADDRESS.sub(" ", _EMAIL.sub(" ", text))


def literal_post_text(text: str, term: str) -> bool:
    """A bare mention, URL or contact address does not qualify as post content."""
    words = re.sub(r"(?<!\w)@[a-zA-Z0-9_.]+", " ", without_links(text))
    return bool(term and re.search(r"(?<![@A-Za-z0-9_])" + re.escape(term) + r"(?![A-Za-z0-9_])", words, re.I))


def visible_body(value: Any) -> Optional[str]:
    text = clean_text(value) if isinstance(value, str) else None
    if not text or re.fullmatch(r"\[(?:deleted|removed)(?: by (?:reddit|moderator[s]?))?\]", text, re.I):
        return None
    return text


def linkedin_profile_url(value: Any) -> Optional[str]:
    """Country hosts share an /in/ slug. Never request a host supplied by an index."""
    if not isinstance(value, str):
        return None
    token = re.fullmatch(r"https://(?:(?:www|[a-z]{2})\.)?linkedin\.com/in/([\w-]+)/?(?:#[\w.-]+)?", value)
    return "https://www.linkedin.com/in/" + token[1] if token else None


def _person_links(node: dict) -> list:
    links = []
    for key in ("url", "@id", "mainEntityOfPage"):
        val = node.get(key)
        if isinstance(val, dict):
            links.extend(val[k] for k in ("url", "@id") if val.get(k))
        elif val:
            links.append(val)
    return links


def linkedin_people(nodes: list, url: str, destination: str, og: Optional[str]) -> list:
    """Only one name, supported by an independent Person link and no conflicting page IDs."""
    target = linkedin_profile_url(url)
    if not target or any(linkedin_profile_url(u) != target for u in (destination, og) if u):
        return []
    matches = []
    for page in nodes:
        typ = page.get("@type")
        is_page = typ == "ProfilePage" or (isinstance(typ, list) and "ProfilePage" in typ)
        if is_page and any(linkedin_profile_url(u) != target for u in _person_links(page)):
            continue
        entity = page.get("mainEntity") if is_page else page
        for person in entity if isinstance(entity, list) else [entity]:
            if is_page:
                refs = _person_links(person) if isinstance(person, dict) else [person]
                if any(isinstance(link, str) and link.startswith("https://")
                       and linkedin_profile_url(link) != target for link in refs):
                    return []
            if not isinstance(person, dict):
                continue
            kind = person.get("@type")
            if kind != "Person" and not (isinstance(kind, list) and "Person" in kind):
                continue
            refs = _person_links(person)
            name = clean_text(person.get("name"))
            if name and refs and all(linkedin_profile_url(ref) == target for ref in refs):
                matches.append({**person, "@type": "Person", "url": linkedin_profile_url(refs[0]), "name": name})
    if len({node["name"].casefold() for node in matches}) != 1:
        return []
    return [max(matches, key=lambda n: len(str(n.get("description") or "")))]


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


def facebook_nodes(data: Any, target: Optional[str], *, comments: bool = False,
                   own_messages: bool = False) -> Iterator[dict]:
    """None is unbound. An unknown or conflicting ancestor invalidates its whole subtree."""
    if not target:
        return
    stack = [(data, None, frozenset({target}), False)]
    while stack:
        node, bound, accepted, in_comments = stack.pop()
        if isinstance(node, list):
            stack.extend((child, bound, accepted, in_comments) for child in reversed(node))
            continue
        if not isinstance(node, dict):
            continue
        ids = set()
        feedback = node.get("feedback")
        nested = feedback.get("target") if isinstance(feedback, dict) else None
        for part in (node, feedback, node.get("parent_story"), nested, node.get("target")):
            if isinstance(part, dict):
                ids.update(str(part[k]) for k in ("post_id", "story_fbid") if part.get(k) is not None)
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
            bound = bound is not False and bool(ids) and ids <= accepted
            in_comments = False
        elif ids:
            bound = bound is not False and ids <= accepted and (bound is True or target in ids)
        if bound is False:
            continue
        # Untyped body/author pairs are also used for notices and recommendations.
        if bound and (not comments or in_comments or node.get("__typename") == "Comment"):
            if own_messages:
                # A related story, quote, caption, banner or comment can carry a message of its own.
                # Only an ID-bound post or its explicit content.story may supply the post body.
                if (node.get("__typename") in (None, "Story") and isinstance(node.get("message"), dict)
                        and (str(node.get("post_id")) in accepted or facebook_id(node.get("permalink_url")) in accepted)
                        and visible_body(node["message"].get("text"))):
                    yield node
                sections = node.get("comet_sections")
                content = sections.get("content") if isinstance(sections, dict) else None
                story = content.get("story") if isinstance(content, dict) else None
                if (isinstance(story, dict) and (not node.get("id") or not story.get("id")
                                                or node["id"] == story["id"])):
                    stack.append((story, True, accepted, False))
                continue
            yield node
        for key, child in reversed(list(node.items())):
            if isinstance(child, (list, dict)):
                field = key.split("(", 1)[0]
                if own_messages and field in {"comment", "comments", "top_level_comments", "replies", "feedback",
                                               "quoted_post", "attached_story", "attachments", "related_posts"}:
                    continue
                if bound and field in {"attachment", "attachments", "recommendations", "suggested",
                                       "related_stories", "related_posts", "suggestion", "page_notice", "suggested_posts"}:
                    continue
                context = field in {"comment", "comments", "top_level_comments", "replies"} or (
                    in_comments and field in {"edges", "node", "nodes"})
                stack.append((child, bound, accepted, context))


def facebook_comment_total_if_empty(data: Any, target: str) -> Optional[int]:
    """Inspect only a verified Story's own feedback frames, never a reply count or attachment."""
    scoped = list(facebook_nodes(data, target))
    valid = {id(n) for n in scoped}
    stack = [n for n in scoped if n.get("__typename") == "Story"]
    totals, other_counts = set(), set()
    containers = {"feedback", "comet_sections", "story", "story_ufi_container", "feedback_context",
                  "feedback_target_with_context", "comment_list_renderer", "comment_rendering_instance",
                  "comment_rendering_instance_for_feed_location", "comments_count_summary_renderer",
                  "comet_ufi_summary_and_actions_renderer"}
    while stack:
        node = stack.pop()
        if id(node) not in valid or node.get("__typename") == "Comment":
            continue
        for key, obj in node.items():
            field = key.split("(", 1)[0]
            if field in containers and isinstance(obj, dict):
                stack.append(obj)
            elif field in {"comment_count", "comments_count"}:
                count = (obj.get("total_count") or obj.get("count")) if isinstance(obj, dict) else obj
                if count:
                    if type(count) is not int or count < 0:
                        return None
                    other_counts.add(count)
            elif field in {"comments", "top_level_comments"}:
                if isinstance(obj, dict):
                    if id(obj) not in valid:
                        continue
                    paging = obj.get("page_info")
                    if (obj.get("count") or obj.get("edges") or obj.get("nodes")
                            or (isinstance(paging, dict) and (paging.get("has_next_page") or paging.get("has_previous_page")))):
                        return None
                    total = obj.get("total_count", 0)
                    if type(total) is not int or total < 0:
                        return None
                    if type(obj.get("count")) is int and obj["count"] == 0 and obj.get("edges") == []:
                        totals.add(total)
                    elif total:
                        other_counts.add(total)
                elif obj:
                    return None
    if len(totals) != 1 or not other_counts.issubset(totals):
        return None
    return totals.pop()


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
