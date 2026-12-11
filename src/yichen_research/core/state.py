"""Local incremental cursors and L3 statistical aggregation for Agent budgets."""

from __future__ import annotations

import json
import statistics
from pathlib import Path
from typing import Any, Dict, Iterable, List, Set, Tuple

from .interface import NormalizedItem, utc_now_iso
from .normalize import clean_text, estimate_tokens


class IncrementalCursorStore:
    """Persist seen item keys per named research stream to avoid re-processing."""

    def __init__(self, state_path: Path) -> None:
        self.state_path = Path(state_path)

    def _load(self) -> Dict[str, Any]:
        if not self.state_path.exists():
            return {"streams": {}}
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"streams": {}}

    def _save(self, data: Dict[str, Any]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    @staticmethod
    def item_key(item: NormalizedItem) -> str:
        if item.canonical_url:
            return f"{item.platform}:{item.canonical_url}"
        if item.item_id:
            return f"{item.platform}:{item.item_type}:{item.item_id}"
        snippet = (item.title or item.text or "")[:80]
        return f"{item.platform}:{item.item_type}:{snippet}"

    def filter_new(
        self,
        stream_name: str,
        items: Iterable[NormalizedItem],
        commit: bool = True,
    ) -> Tuple[List[NormalizedItem], int]:
        """Return ``(new_items, skipped_seen_count)`` for ``stream_name``."""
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
            stream["seen_keys"] = sorted(seen)
            stream["updated_at"] = utc_now_iso()
            self._save(data)

        return new_items, skipped


def aggregate_for_agent(
    items: List[NormalizedItem],
    token_budget: int = 8000,
    top_n: int = 15,
) -> Dict[str, Any]:
    """Compress a large batch of items into a high-signal statistical header + top outliers.

    Prevents blowing LLM context windows when researching hundreds of posts or comments.
    """
    deduped: List[NormalizedItem] = []
    seen_keys: Set[str] = set()
    for item in items:
        key = IncrementalCursorStore.item_key(item)
        if key not in seen_keys:
            seen_keys.add(key)
            deduped.append(item)

    platforms: Dict[str, int] = {}
    authors: Set[str] = set()
    views_vals: List[int] = []
    likes_vals: List[int] = []

    for item in deduped:
        platforms[item.platform] = platforms.get(item.platform, 0) + 1
        author = item.author_handle or item.author_id or item.author_name
        if author:
            authors.add(f"{item.platform}:{author}")
        v = item.metrics.get("views")
        lk = item.metrics.get("likes")
        if isinstance(v, int):
            views_vals.append(v)
        if isinstance(lk, int):
            likes_vals.append(lk)

    median_views = int(statistics.median(views_vals)) if views_vals else None
    median_likes = int(statistics.median(likes_vals)) if likes_vals else None

    def score(it: NormalizedItem) -> Tuple[int, int]:
        v = it.metrics.get("views")
        lk = it.metrics.get("likes")
        return (lk if isinstance(lk, int) else -1, v if isinstance(v, int) else -1)

    ranked = sorted(deduped, key=score, reverse=True)

    selected: List[Dict[str, Any]] = []
    used_tokens = 0
    for it in ranked[:top_n]:
        views = it.metrics.get("views")
        outlier_ratio = (
            round(views / median_views, 2)
            if isinstance(views, int) and median_views and median_views > 0
            else None
        )
        entry = {
            "platform": it.platform,
            "item_type": it.item_type,
            "url": it.canonical_url,
            "author": it.author_handle or it.author_name,
            "published_at": it.published_at,
            "title": clean_text(it.title, max_chars=140),
            "text": clean_text(it.text, max_chars=280),
            "transcript_excerpt": clean_text(it.transcript, max_chars=360),
            "metrics": {k: v for k, v in it.metrics.items() if v is not None},
            "views_vs_median": outlier_ratio,
        }
        tok = estimate_tokens(entry)
        if selected and used_tokens + tok > token_budget:
            break
        selected.append(entry)
        used_tokens += tok

    return {
        "total_input_items": len(items),
        "unique_items": len(deduped),
        "unique_authors": len(authors),
        "platform_counts": platforms,
        "median_views": median_views,
        "median_likes": median_likes,
        "selected_count": len(selected),
        "estimated_tokens": used_tokens,
        "token_budget": token_budget,
        "top_items": selected,
    }
