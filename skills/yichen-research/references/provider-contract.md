# Provider Contract (Pluggable Multi-Source Architecture)

`yichen-research-skill` separates **Agent research orchestration and data hygiene** (`src/yichen_research/core/`) from **information source providers** (`src/yichen_research/providers/`).

## Active vs Planned Domains

| Domain | Status | Provider ID | Notes |
| --- | --- | --- | --- |
| `social` | **Active** | `social_sba` | Public social media posts, profiles, comments, transcripts, and cross-platform search via SocialBatchAPI |
| `web` | Planned | — | Public web search and clean document extraction |
| `ecommerce` | Planned | — | Marketplace product, price, and review signals |
| `seo` | Planned | — | SERP rankings, keyword volumes, and domain intel |
| `ad_library` | Planned | — | Public ad creatives and sponsorship disclosures |
| `academic` | Planned | — | Preprints, papers, and citation graphs |

## Implementing a New Provider

1. Copy `src/yichen_research/providers/_template/` to `src/yichen_research/providers/<provider_id>/`.
2. Subclass `ResearchProvider` from `yichen_research.core.interface`:
   - Set class attributes `provider_id`, `domain`, and `display_name`.
   - Implement `capabilities(refresh: bool = False) -> ProviderCapabilities`.
     - When `refresh=False`, avoid network I/O so `--offline` discovery and unit tests run deterministically.
     - When `refresh=True`, fetch live platform/endpoint metadata if supported and gracefully fall back offline.
   - Optionally override `quote(action, targets, **options) -> QuoteResult` if the backend supports zero-cost preflight cost estimates.
   - Implement `search(queries, **options) -> ResearchEnvelope`.
   - Implement `fetch(action, targets, **options) -> ResearchEnvelope`.
3. Normalize every upstream record with `yichen_research.core.normalize`:
   - `clean_text()` for titles, bodies, bios, and transcripts.
   - `extract_metrics()` or `parse_metric_count()` for numeric counters (strict `None` vs `0` + `approx_metrics`).
   - `normalize_timestamp()` for ISO-8601 UTC timestamps.
   - `compute_hygiene_stats()` so every `ResearchEnvelope` reports raw-vs-cleaned byte and token savings.
4. Register the provider inside `default_registry()` in `src/yichen_research/core/registry.py`.
5. Keep external runtime dependencies at zero (Python 3.9+ stdlib) whenever possible, and inject a callable HTTP `transport` into the client constructor so unit tests run 100% offline.

## Dynamic Platform Expansion

Providers should never hardcode platform lists when the upstream service exposes a live catalog. For example, `SocialBatchProvider` dynamically reads platforms and `paused_actions` from `GET /v1/pricing`, so adding new platforms upstream takes effect immediately with zero client edits.
