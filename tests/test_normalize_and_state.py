"""Unit tests for Agent-ready normalization, incremental cursors, and L3 aggregation."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from yichen_research.core.interface import NormalizedItem, ResearchEnvelope
from yichen_research.core.normalize import (
    clean_text,
    compute_hygiene_stats,
    extract_metrics,
    normalize_timestamp,
    parse_metric_count,
    render_envelope_markdown,
)
from yichen_research.core.state import IncrementalCursorStore, aggregate_for_agent


class TestNormalize(unittest.TestCase):
    def test_clean_text_strips_invisible_bidi_and_tag_chars(self) -> None:
        dirty = "Hello\u200b \u2066World\u2069\ufeff\U000e0001\x07!\r\n\r\n\r\nNext   line\tkept"
        cleaned = clean_text(dirty)
        self.assertEqual(cleaned, "Hello World!\n\nNext line\tkept")
        self.assertIsNone(clean_text("   \u200b\u200f  "))
        self.assertIsNone(clean_text(None))
        self.assertEqual(clean_text("abcdefghij", max_chars=5), "abcd…")

    def test_parse_metric_count_strict_null_vs_zero_and_localized_shorthands(self) -> None:
        self.assertEqual(parse_metric_count(None), (None, False))
        self.assertEqual(parse_metric_count(""), (None, False))
        self.assertEqual(parse_metric_count("N/A"), (None, False))
        self.assertEqual(parse_metric_count("--"), (None, False))
        self.assertEqual(parse_metric_count(True), (None, False))
        self.assertEqual(parse_metric_count(float("nan")), (None, False))

        self.assertEqual(parse_metric_count(0), (0, False))
        self.assertEqual(parse_metric_count("0"), (0, False))
        self.assertEqual(parse_metric_count("12,345"), (12345, False))

        self.assertEqual(parse_metric_count("1.2万"), (12000, True))
        self.assertEqual(parse_metric_count("3.4K+"), (3400, True))
        self.assertEqual(parse_metric_count("2.1M"), (2100000, True))
        self.assertEqual(parse_metric_count("1.5亿"), (150000000, True))

    def test_normalize_timestamp_variants(self) -> None:
        self.assertEqual(normalize_timestamp(1700000000), "2023-11-14T22:13:20+00:00")
        self.assertEqual(normalize_timestamp(1700000000000), "2023-11-14T22:13:20+00:00")
        self.assertEqual(normalize_timestamp("1700000000"), "2023-11-14T22:13:20+00:00")
        self.assertEqual(normalize_timestamp("2026-12-11T12:00:00+08:00"), "2026-12-11T04:00:00+00:00")
        self.assertEqual(normalize_timestamp("2026-12-11T04:00:00Z"), "2026-12-11T04:00:00+00:00")
        self.assertIsNone(normalize_timestamp(0))
        self.assertIsNone(normalize_timestamp("not-a-date"))
        self.assertIsNone(normalize_timestamp(None))

    def test_extract_metrics_preserves_zero_and_marks_missing(self) -> None:
        metrics, approx, missing = extract_metrics(
            {
                "play_count": 0,
                "digg_count": "1.2万",
                "comment_count": None,
                "collect_count": "3.4K+",
            }
        )
        self.assertEqual(metrics["views"], 0)
        self.assertEqual(metrics["likes"], 12000)
        self.assertIsNone(metrics["comments"])
        self.assertEqual(metrics["bookmarks"], 3400)
        self.assertIsNone(metrics["shares"])
        self.assertEqual(approx, {"likes": True, "bookmarks": True})
        self.assertIn("metrics.comments", missing)
        self.assertIn("metrics.shares", missing)
        self.assertNotIn("metrics.views", missing)

    def test_hygiene_stats_and_markdown_rendering(self) -> None:
        raw = {"noise": "x" * 2000, "items": [{"id": "1"}]}
        item = NormalizedItem(
            source_domain="social",
            provider_id="social_sba",
            platform="xiaohongshu",
            item_type="post",
            canonical_url="https://www.xiaohongshu.com/explore/abc",
            title="Test Note",
            text="Cleaned body text",
            author_name="Tester",
            author_handle="tester",
            metrics={"views": None, "likes": 12000},
            approx_metrics={"likes": True},
        )
        hygiene = compute_hygiene_stats(raw, [item])
        self.assertGreater(hygiene["raw_bytes"], hygiene["cleaned_bytes"])
        self.assertGreater(hygiene["byte_reduction_pct"], 50.0)

        env = ResearchEnvelope(
            provider_id="social_sba",
            domain="social",
            action="post",
            status="completed",
            items=[item],
            billing={"charged_credits": 10, "charged_usd": 0.005},
            hygiene=hygiene,
        )
        md = render_envelope_markdown(env)
        self.assertIn("Test Note", md)
        self.assertIn("likes=12000*", md)
        self.assertNotIn("views=0", md)


class TestStateAndAggregation(unittest.TestCase):
    def _make_item(self, idx: int, views: int, likes: int, platform: str = "youtube") -> NormalizedItem:
        return NormalizedItem(
            source_domain="social",
            provider_id="social_sba",
            platform=platform,
            item_type="post",
            canonical_url=f"https://example.com/{platform}/{idx}",
            item_id=str(idx),
            title=f"Item {idx}",
            text=f"Summary body for item {idx} " + ("word " * 20),
            author_handle=f"creator_{idx % 3}",
            metrics={"views": views, "likes": likes},
        )

    def test_incremental_cursor_store_persists_and_deduplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / "cursor.json"
            store = IncrementalCursorStore(state_path)

            batch1 = [self._make_item(1, 1000, 100), self._make_item(2, 2000, 200)]
            new1, skipped1 = store.filter_new("competitor_feed", batch1, commit=True)
            self.assertEqual(len(new1), 2)
            self.assertEqual(skipped1, 0)
            self.assertTrue(state_path.exists())

            # Dry run without commit does not persist item 3
            batch2 = [self._make_item(2, 2000, 200), self._make_item(3, 3000, 300)]
            new_dry, skipped_dry = store.filter_new("competitor_feed", batch2, commit=False)
            self.assertEqual([i.item_id for i in new_dry], ["3"])
            self.assertEqual(skipped_dry, 1)

            # Real commit picks up item 3 and skips item 2
            new2, skipped2 = store.filter_new("competitor_feed", batch2, commit=True)
            self.assertEqual([i.item_id for i in new2], ["3"])
            self.assertEqual(skipped2, 1)

            # Separate stream sees all items as new
            new_other, skipped_other = store.filter_new("other_stream", batch2, commit=True)
            self.assertEqual(len(new_other), 2)
            self.assertEqual(skipped_other, 0)

    def test_aggregate_for_agent_outlier_ratio_and_token_budget(self) -> None:
        items = [
            self._make_item(1, 1000, 50, "youtube"),
            self._make_item(2, 2000, 100, "youtube"),
            self._make_item(3, 20000, 1500, "tiktok"),
            self._make_item(3, 20000, 1500, "tiktok"),  # duplicate URL
        ]
        summary = aggregate_for_agent(items, token_budget=8000, top_n=10)
        self.assertEqual(summary["total_input_items"], 4)
        self.assertEqual(summary["unique_items"], 3)
        self.assertEqual(summary["median_views"], 2000)
        self.assertEqual(summary["median_likes"], 100)
        self.assertEqual(summary["top_items"][0]["platform"], "tiktok")
        self.assertEqual(summary["top_items"][0]["views_vs_median"], 10.0)

        # Tight token budget stops packing after first item
        tight = aggregate_for_agent(items, token_budget=120, top_n=10)
        self.assertEqual(tight["selected_count"], 1)


if __name__ == "__main__":
    unittest.main()
