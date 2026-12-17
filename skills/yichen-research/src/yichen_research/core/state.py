"""Local incremental cursors and L3 statistical aggregation for Agent budgets."""

from __future__ import annotations

import hashlib
import json
import os
import statistics
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

from .interface import NormalizedItem, utc_now_iso
from .normalize import clean_text, estimate_tokens


class IncrementalCursorStore:
    """Persist seen item keys per named research stream to avoid re-processing."""

    def __init__(self, state_path: Path) -> None:
        self.state_path = Path(state_path)

    def validate(self) -> None:
        """Reject a corrupt existing cursor before any network or billing work."""
        self._load()

    def _load(self) -> Dict[str, Any]:
        if not self.state_path.exists():
            return {"streams": {}}
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Corrupt or unreadable cursor file: {self.state_path}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("streams", {}), dict):
            raise ValueError(f"Invalid cursor structure in {self.state_path}")
        for s_name, s_val in data.get("streams", {}).items():
            if not isinstance(s_name, str) or not isinstance(s_val, dict):
                raise ValueError(f"Invalid cursor stream entry in {self.state_path}")
            sk = s_val.get("seen_keys", [])
            if not isinstance(sk, list) or any(not isinstance(k, str) for k in sk):
                raise ValueError(f"Invalid cursor seen_keys list in {self.state_path}")
        return data

    def _save(self, data: Dict[str, Any]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=".cursor-", suffix=".tmp", dir=str(self.state_path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self.state_path)
        finally:
            if os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

    @staticmethod
    def item_key(item: NormalizedItem) -> str:
        if item.item_type == "comment":
            if item.item_id:
                return f"{item.platform}:comment:{item.canonical_url or ''}:{item.item_id}"
            who = item.author_handle or item.author_id or item.author_name or ""
            full_text = clean_text(item.text or item.title or "", max_chars=None) or ""
            digest = hashlib.sha256(full_text.encode("utf-8")).hexdigest()
            return f"{item.platform}:comment:{item.canonical_url or ''}:{who}:{item.published_at or ''}:sha256:{digest}"
        if item.canonical_url:
            return f"{item.platform}:{item.canonical_url}"
        if item.item_id:
            return f"{item.platform}:{item.item_type}:{item.item_id}"
        full_body = clean_text(item.title or item.text or "", max_chars=None) or ""
        digest = hashlib.sha256(full_body.encode("utf-8")).hexdigest()
        return f"{item.platform}:{item.item_type}:sha256:{digest}"

    def filter_new(
        self,
        stream_name: str,
        items: Iterable[NormalizedItem],
        commit: bool = True,
        *,
        before_commit: Optional[Callable[[List[NormalizedItem], int], None]] = None,
    ) -> Tuple[List[NormalizedItem], int]:
        """Return ``(new_items, skipped_seen_count)`` for ``stream_name``."""
        lock_file = None
        if commit and fcntl is not None:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            lock_file = open(str(self.state_path) + ".lock", "a+", encoding="utf-8")
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            data = self._load()
            streams = data.setdefault("streams", {})
            stream = streams.setdefault(stream_name, {"seen_keys": [], "updated_at": None})
            seen: Set[str] = set(stream.get("seen_keys") or [])

            new_items: List[NormalizedItem] = []
            skipped = 0
            for item in items:
                key = self.item_key(item)
                if key in seen:
                    skipped += 1
                    continue
                seen.add(key)
                new_items.append(item)

            if commit:
                if before_commit is not None:
                    before_commit(new_items, skipped)
                stream["seen_keys"] = sorted(seen)
                stream["updated_at"] = utc_now_iso()
                self._save(data)

            return new_items, skipped
        finally:
            if lock_file is not None:
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                finally:
                    lock_file.close()


def _report_metrics(item: NormalizedItem) -> Dict[str, int]:
    """Exclude ambiguous legacy topic counters without mutating imported JSON."""
    blocked = set()
    if item.item_type == "hot_topic":
        blocked.update(("views", "comments", "bookmarks", "likes"))
    return {k: v for k, v in item.metrics.items() if k not in blocked and type(v) is int}


def _engagement(item: NormalizedItem) -> Tuple[int, int]:
    # Give profiles, hashtags and channels no place in the post-view baseline.
    if item.extra.get("query_match") == "unverified" or item.extra.get("cached_at"):
        return -1, -1
    metrics = _report_metrics(item)
    post = item.item_type in {"post", "video", "article", "search_hit"}
    views = metrics.get("views", -1) if post else -1
    likes = metrics.get("likes", -1) if post or item.item_type == "comment" else -1
    return likes, views


def aggregate_for_agent(
    items: List[NormalizedItem],
    token_budget: int = 8000,
    top_n: int = 15,
) -> Dict[str, Any]:
    """Compress a large batch of items into a high-signal statistical header + top outliers.

    Prevents blowing LLM context windows when researching hundreds of posts or comments.
    """
    from .provenance import inherit
    from dataclasses import replace
    deduped: List[NormalizedItem] = []
    seen = {}
    for item in items:
        key = IncrementalCursorStore.item_key(item)
        if key in seen:
            inherit(seen[key].extra, item.extra)
        else:
            seen[key] = replace(item, extra=dict(item.extra))
            deduped.append(seen[key])

    platforms: Dict[str, int] = {}
    authors: Set[str] = set()
    views_vals: List[int] = []
    likes_vals: List[int] = []

    for item in deduped:
        platforms[item.platform] = platforms.get(item.platform, 0) + 1
        author = item.author_handle or item.author_id or item.author_name
        if author:
            authors.add(f"{item.platform}:{author}")
        lk, v = _engagement(item)
        if v >= 0:
            views_vals.append(v)
        if lk >= 0:
            likes_vals.append(lk)

    median_views = int(statistics.median(views_vals)) if views_vals else None
    median_likes = int(statistics.median(likes_vals)) if likes_vals else None

    ranked = sorted(deduped, key=_engagement, reverse=True)

    selected: List[Dict[str, Any]] = []
    used_tokens = 0
    for it in ranked[:top_n]:
        metrics = _report_metrics(it)
        _, views = _engagement(it)
        outlier_ratio = (
            round(views / median_views, 2)
            if views >= 0 and median_views and median_views > 0
            else None
        )
        entry: Dict[str, Any] = {
            "platform": it.platform,
            "item_type": it.item_type,
            "url": it.canonical_url,
            "author": it.author_handle or it.author_name,
            "published_at": it.published_at,
            "title": clean_text(it.title, max_chars=140),
            "text": clean_text(it.text, max_chars=280),
            "transcript_excerpt": clean_text(it.transcript, max_chars=360),
            "metrics": metrics,
            "views_vs_median": outlier_ratio,
        }
        entry = {k: v for k, v in entry.items() if v is not None and v != {}}
        flags = {k: v for k, v in it.approx_metrics.items() if k in metrics and v}
        if flags:
            entry["approx_metrics"] = flags
        for field in ("content_scope", "query_match", "match_fields", "public_source", "search_scope", "cached_at",
                      "root_id", "chart_label", "chart_updated_at", "source_post_url", "transcript_source", "parent_id",
                      "non_commercial_only", "usage_restricted", "source_chain", "evidence_providers",
                      "source_credit", "retrieved_at"):
            if it.extra.get(field):
                entry[field] = it.extra[field]
        entry.update(it.public_evidence())
        tok = estimate_tokens(entry)
        if used_tokens + tok > token_budget:
            if not selected and token_budget >= 35:
                slim = {k: entry[k] for k in (
                    "platform", "item_type", "url", "title", "metrics", "approx_metrics", "views_vs_median",
                    "content_scope", "query_match", "match_fields", "public_source", "search_scope", "cached_at",
                      "root_id", "chart_label", "chart_updated_at", "source_post_url", "non_commercial_only", "parent_id",
                    "source_chain", "source_credit", "retrieved_at", "evidence_providers",
                    "corroborating_posts", "reference_source", "reference_home", "usage_restricted",
                ) if k in entry}
                slim_tok = estimate_tokens(slim)
                if slim_tok <= token_budget:
                    selected.append(slim)
                    used_tokens += slim_tok
            break
        selected.append(entry)
        used_tokens += tok

    return {
        "total_input_items": len(items),
        "unique_items": len(deduped),
        "unique_authors": len(authors),
        "platform_counts": platforms,
        "median_views": median_views,
        "view_samples": len(views_vals),
        "like_samples": len(likes_vals),
        "median_likes": median_likes,
        "selected_count": len(selected),
        "estimated_tokens": used_tokens,
        "token_budget": token_budget,
        "top_items": selected,
    }
