# Reading research results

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

- For [Meta ads](https://developers.facebook.com/docs/marketing-api/reference/archived-ad/), `metrics.eu_total_reach` estimates reach across the EU. Keep it separate from views and country-specific counts. Only cite the public Ad Library link generated from the numeric ad ID.

## 3. ISO-8601 UTC Timestamps

`normalize_timestamp(value)`:
- Accepts Unix seconds (`1700000000`), Unix milliseconds (`1700000000000`), numeric strings, or ISO-8601 strings (with `Z` or timezone offsets).
- Emits UTC ISO-8601 strings without microseconds (e.g. `2026-12-11T04:00:00+00:00`), or `None` when absent/unparseable.

## 4. Public CLI results

The CLI emits a compact object from `to_public_dict()`. It includes `status`, `action`, `count`, and `items`. Keep optional `warnings` and `errors`. The Python object can also have internal provider, coverage, hygiene, and missing-field metadata. Public output omits unknown counters and internal backend details.

- `completed` describes this request. An item limit is a maximum. A successful query can still return excerpts. Inspect each item's `extra.content_scope` before classifying evidence.
- `body` marks parsed public text. `snippet` and `indexed_links` are discovery results. `season_preview` represents a selection of videos. `archive_body` and `archive_summary` are historical data. Respect `non_commercial_only` regardless of format. `parent_id` links a reply to a top-level comment.
- `partial` may hold usable records with missing fields, failed targets, interrupted pages or pending work. `transcript_unavailable` says that no requested transcript was obtained. `recent_posts_unavailable` means that the returned creator record has no verified recent works. A missing metric cannot be interpreted as zero.
- `queued`, `processing` and `billing.settlement` values `pending` or `unknown` require further checks. Preserve the original `batch_id` and free records. A finished batch may need another read at `next_offset`. An offset read returns only that range with batch-level charges. Sum charges once per batch ID. If the original submission has no ID and may have been accepted, check the account before submitting again.
- A quote may include `invalid_details`, `estimate_is_minimum`, `estimate_may_be_lower`, alternative bounds and transcription terms. The upstream free-account bound belongs to that billing plan. CLI public-only mode never submits to that service. `--max-credits` uses a conservative local calculation when speech recognition might apply.

### Meta Ad Library

The [web library](https://www.facebook.com/ads/library/) allows searches for currently active ads where the site is accessible. [Meta documents](https://www.facebook.com/ads/library/api/) two API datasets. The first covers social issues, elections and politics worldwide over the last seven years. The second covers all ad types delivered in the UK or EU in the past year. Treat coverage as subject to current Meta rules. An empty US search cannot rule out US commercial campaigns.

- `--region` maps to `ad_reached_countries`. It describes the audience. It cannot change eligibility for [identity and location confirmation](https://www.facebook.com/ID). Check the current form for the applicant's real residence. The mainland China option was absent in one flow checked on 2026-12-12. If absent, stop that enrollment and offer the public library. A foreign number, login, 2FA or developer account alone does not prove eligibility.
- When configured, `--tier official doctor --live` probes one Facebook ad query in Germany. Verify Instagram separately. A web view or an accepted profile request cannot establish API access. A denial such as `10/2332002` yields `meta_ad_library_permission_denied` and guidance in `official_keys.checks.meta_graph_and_ads.guidance`. Check the app and enrollment. The error alone does not identify a geographic cause.
- For `meta_graph_token_invalid` (190), renew the token for that app. Empty results, timeouts and rate limits leave authorization unknown unless the service explicitly denies access. Keep ordinary Facebook and Instagram public reads and Threads permissions separate. Do not retry an ad search as an ordinary or paid keyword search.

## 5. Incremental reads and summaries

Use both `--state-file` and `--stream` for local deduplication. Comments prefer the parent URL and comment ID. Without an ID they include author, timestamp and a full-text fingerprint. Other records prefer a canonical URL, then an ID or content hash. A cursor and the pending-payment journal serve different purposes.

`aggregate` accepts saved result JSON. It reports platform counts, author count, medians, selected items and views relative to the median. Its budget estimates the selected items. The outer summary adds overhead. When present, `source` retains input status, warning and error counts, billing and recovery fields. Markdown is a reading view and truncates long bodies. Keep the original JSON as evidence.
