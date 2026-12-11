# Adding a New Research Provider

`yichen-research-skill` separates **research orchestration & Agent data cleaning** (`core/`) from **source-specific adapters** (`providers/`).

Currently active:
- `providers/social_sba/` (`domain="social"`) — Social media research powered by [SocialBatchAPI](https://socialbatchapi.com).

To add a future source domain (`web`, `ecommerce`, `seo`, `ad_library`, `academic`, `finance`):

1. Copy `_template/` to `src/yichen_research/providers/<source_name>/`.
2. Subclass `ResearchProvider` from `yichen_research.core.interface`.
3. Normalize every returned item through `yichen_research.core.normalize`:
   - `clean_text()` for clean UTF-8 output
   - `extract_metrics()` so missing fields remain `null` (never coerced to `0`)
   - `normalize_timestamp()` for ISO-8601 UTC dates
   - `compute_hygiene_stats()` to record raw vs cleaned byte/token savings
4. Register the provider in `src/yichen_research/core/registry.py`.
5. Add offline contract tests under `tests/`.
