# Agent-Ready Data Specification (`Schema v1.0.0`)

Raw upstream responses across platforms suffer from inconsistent field names, localized count strings, nested UI bloat, invisible Unicode control characters, and mixed timestamps. `yichen-research-skill` enforces five deterministic cleaning invariants in `src/yichen_research/core/normalize.py` and `state.py`.

## 1. Clean UTF-8 Text

`clean_text(value, max_chars=None)`:
- Strips zero-width characters (`\u200b`–`\u200f`), Unicode bidi isolation/override controls (`\u202a`–`\u202e`, `\u2060`–`\u2069`), BOM (`\ufeff`), Unicode tag block characters (`\U000e0000`–`\U000e007f`), and non-whitespace control chars (`Cc` except `\n` and `\t`).
- Normalizes line endings to `\n`, collapses repeated spaces/tabs and excessive blank lines, and trims outer whitespace.
- Converts blank-only strings to `None`.

## 2. Deterministic Metric Parsing & Strict `null` vs `0`

`parse_metric_count(value)` returns `(Optional[int], bool)`:
- Missing, blank, `NaN`, `bool`, or sentinel values (`"null"`, `"none"`, `"N/A"`, `"-"`, `"--"`) return `(None, False)` — **never coerced to `0`**.
- Exact zero (`0`, `"0"`) returns `(0, False)`.
- Exact formatted integers (`"12,345"`) return `(12345, False)`.
- Localized shorthands (`"1.2万"`, `"3.4K+"`, `"2.1M"`, `"1.5亿"`, `"2.3B"`) parse to integer approximations and flag `is_approx=True`, surfaced in `NormalizedItem.approx_metrics`.
- Every missing canonical metric (`views`, `likes`, `comments`, `shares`, `bookmarks`, `followers`, `following`, `posts`) is explicitly listed in `NormalizedItem.missing_fields`.

## 3. ISO-8601 UTC Timestamps

`normalize_timestamp(value)`:
- Accepts Unix seconds (`1700000000`), Unix milliseconds (`1700000000000`), numeric strings, or ISO-8601 strings (with `Z` or timezone offsets).
- Emits UTC ISO-8601 strings without microseconds (e.g. `2026-12-11T04:00:00+00:00`), or `None` when absent/unparseable.

## 4. Token Pruning & Hygiene Telemetry

Every `ResearchEnvelope` includes:
- `coverage`: requested targets, completed targets, failed targets, queued/processing counts, and normalized item count.
- `billing`: charged credits, charged USD, and `failed_items_cost_credits: 0`.
- `hygiene`: `raw_bytes`, `cleaned_bytes`, `raw_tokens_est`, `cleaned_tokens_est`, and `byte_reduction_pct`.
- `errors`: failed target records isolated from `items` so downstream aggregation never mixes error payloads with content records.
- `--format markdown` renders compact, high-signal Markdown via `render_envelope_markdown()` to minimize LLM context consumption.

## 5. Local Incremental State & L3 Budgeted Aggregation

- `IncrementalCursorStore` (`--state-file` + `--stream`): persists stable per-item keys (`platform:canonical_url` fallback `platform:item_type:item_id`) so recurring monitoring skips already-seen items locally.
- `aggregate_for_agent(items, token_budget=8000, top_n=15)`: deduplicates items, computes platform counts, unique authors, median views/likes, and per-item `views_vs_median` outlier ratios, then packs top-ranked items strictly within `token_budget`.
