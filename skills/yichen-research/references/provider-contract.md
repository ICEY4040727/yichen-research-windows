# Provider Contract (Pluggable Multi-Source Architecture)

`yichen-research-skill` separates **Agent research orchestration and data hygiene** (`src/yichen_research/core/`) from **information source providers** (`src/yichen_research/providers/`).

## Active vs Planned Domains

| Domain | Status | Provider ID | Notes |
| --- | --- | --- | --- |
| `social` | **Active** | `social_tiered` | 16-platform free-first social media research (`social_free` -> `social_official` -> `social_sba`) |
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

## Routing and live status

`setup` lists public sources and official prerequisites offline. When adding an operation, keep the catalog, examples and access instructions in sync. Regenerate the bundled [access guide](access-guide.md) from the repository root and run the offline tests.

```sh
python3 -IB skills/yichen-research/scripts/run.py setup --format markdown > skills/yichen-research/references/access-guide.md
python3 -IB scripts/test_offline.py
```

`matrix` uses the local adapter catalog. Live paid actions and pauses come from `GET /v1/status`. An omitted platform is unknown. `GET /v1/pricing` reports rates. Use the quote endpoint for the requested operation and options. New targets need catalog entries, parsers and tests before they should be advertised.

Private adapters can run first when explicitly enabled. `--tier local` confines a request to those adapters. The default path tries matching public and official routes. Paid fallback is possible only with a configured paid key. Never silently replace an ad, company, user or filtered query with a paid keyword search. Empty public results and missing optional fields must not initiate paid retries.

`doctor` distinguishes configuration, authorization and successful data retrieval. Live public probes sample one action for each platform. Compare `declared_actions`, `sampled_actions`, `passed`, `partial` and `index_only`. The last two may overlap. Even a positive `ready` only describes the sampled operations. Official checks require their own permissions. The Douyin CLI status check does not enumerate a person's videos. A separate user-authorized sample is required for transcript verification.

For [public recovery](agent-data-spec.md#public-recovery), preserve the original filter and zero-charge boundary. Only public work may use the keyless reserve. Treat index summaries, RSS, known-source matches and historical links as distinct evidence. Normalize candidates through the same platform and identity checks as search. Never attach raw responses, request headers or query strings to an attempt record. Test primary failure, complete index isolation, malformed inputs and cross-process cooldowns. An injected test transport must not touch production state.

The CLI enables preflight and a local SQLite receipt journal by default. Direct Python provider calls should set `receipt_dir` and request `preflight=True` or pass a per-call `max_credits` when using paid methods. Test failure paths with controlled transports before using real quotas.

## Supplemental public routes

`providers/social_free/routes.py` enumerates bounded routes for direct reads. Search and charts also validate the operation, target shape and filters. A forced `--free-source` executes a single route within the free tier. Cross-service verification, such as matching an archived author ID to the requested name, may still require multiple reads. The free tier never falls through to a billable adapter. Browser rendering and archival are opt-in.

Keep third-party endpoints on the HTTPS allowlist. Build requests from validated public identifiers, reject credentials, do not follow arbitrary redirects, check response codes inside HTTP 200, and verify identity before merging results. Stop the affected path on a login prompt or rate limit. Preserve zero metrics. Separate a historical list from a current ranking and a suggestion or card from a body. Never map a deleted comment, another post's reply or an unmatched owner into the target. In particular, Threads checks reply parent IDs or the same root group, Instagram checks the requested media, and Facebook confines numeric and opaque aliases to the same story.

The [generated guide](access-guide.md) lists the source selectors and prerequisites. Generate it with `python3 -IB skills/yichen-research/scripts/run.py setup --format markdown`. Run `python3 -IB scripts/test_offline.py` before separate live tests. Offline fixtures must make zero network requests.
