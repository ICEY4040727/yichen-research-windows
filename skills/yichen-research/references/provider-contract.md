# Provider Contract (Pluggable Multi-Source Architecture)

`yichen-research-skill` separates **Agent research orchestration and data hygiene** (`src/yichen_research/core/`) from **information source providers** (`src/yichen_research/providers/`).

Development paths such as `_template/` and `scripts/test_offline.py` refer to the source checkout. The distributed Skill runs through `scripts/run.py` and does not include the development test suite.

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

Use `core/products.py` for the nine product IDs, order, requested scopes and wire actions. Declare each source in `providers/social_free/product_sources.py` only when its output can satisfy that product. Leave unsupported cells empty in the source map. `catalog.py` derives the 16 × 9 matrix and the compatibility action lists. Keep the base transport and scope separate. Add data checks in `core/delivery.py`, exercise the public CLI, and verify the difference between missing evidence and eligibility to offer an optional supplement. Never include private supplier prices, credentials or local archive details in the public catalog.

`setup` lists public sources and official prerequisites offline. When adding an operation, keep the catalog, examples and access instructions in sync. Regenerate the bundled [access guide](access-guide.md) from the repository root and run the offline tests.

```sh
python3 -IB skills/yichen-research/scripts/run.py setup --format markdown > skills/yichen-research/references/access-guide.md
python3 -IB scripts/test_offline.py
```

`matrix` uses the local adapter catalog. Live paid actions and pauses come from `GET /v1/status`. An omitted platform is unknown. `GET /v1/pricing` reports rates. Use the quote endpoint for the requested operation and options. New targets need catalog entries, parsers and tests before they should be advertised.

Private adapters can run first when explicitly enabled. `--tier local` confines a request to those adapters. The default path tries matching public and official routes. The CLI needs both a configured paid key and an approved positive `--max-credits` for paid fallback. Never silently replace an ad, company, user or filtered query with a paid keyword search. Empty public results and missing optional fields must not initiate paid retries.

`doctor` distinguishes configuration, authorization and successful data retrieval. Live public probes sample one action for each platform. Compare `declared_actions`, `sampled_actions`, `passed`, `partial` and `index_only`. The last two may overlap. Even a positive `ready` only describes the sampled operations. Official checks require their own permissions. The Douyin CLI status check does not enumerate a person's videos. A separate user-authorized sample is required for transcript verification.

For [public recovery](agent-data-spec.md#public-recovery), preserve the original filter and zero-charge boundary. Only public work may use the keyless reserve. Treat index summaries, RSS, known-source matches and historical links as distinct evidence. Normalize candidates through the same platform and identity checks as search. Never attach raw responses, request headers or query strings to an attempt record. Test anonymous search failure, complete index isolation, malformed inputs and cross-process cooldowns. An injected test transport must not touch production state.

## Paid requests from Python and the CLI

Use the provider for paid reads. A custom HTTP transport supplies I/O only. It never conveys consent. Direct paid reads require a positive integer `max_credits`, a credential and an explicit scope. For a profile specify `include_posts=False` for the profile alone or `include_posts=True` to include works. Select a directory, article products or cursor explicitly when requesting those scopes. Obtain permission to share targets before quoting and confirm the budget before submitting. A quote alone does not authorize a purchase.

The CLI and Python providers use the same SQLite receipt journal. Pass a stable directory to `default_registry(receipt_dir=...)`, `TieredSocialProvider(receipt_dir=...)` or `SocialBatchProvider(receipt_dir=...)`. Without an explicit directory the provider uses `YICHEN_RESEARCH_STATE_DIR` or the working directory's `.research-state`. If injecting an existing paid provider, configure the journal on that provider. Never register the raw REST client as an agent tool.

```python
from pathlib import Path
from yichen_research.core import default_registry

# Configure this directory once for all processes serving the same request.
registry = default_registry(receipt_dir=Path(".research-state").resolve())
social = registry.get("social")
```

Retain the original account, API key, directory, targets, options and any caller-provided idempotency key after a timeout. The local account identifier is the API key digest. Reconcile open purchases before rotating it. The provider orders article products and field projections deterministically and resolves null sorts before fingerprinting. Old unconfirmed receipts with unverifiable scope block a new purchase until reconciled. An unresolved receipt is a reason to recover or reconcile. Do not silently switch accounts, reset the directory or submit a new key. A new request after successful delivery can incur a new charge. See [order recovery](agent-data-spec.md#order-recovery) for supported recovery operations.

Bind a budgeted auto request and its paid subset to one pending operation in the same transaction. Check the original fingerprint before re-routing. If known, read only the existing batch. If unconfirmed, stop for reconciliation. Preserve the first free results separately. A `202` with a batch ID and null items can be polled. Never accept a null item list as a completed page.

A free sample comes from the public tier. A batch goes through `plan` and `run-plan`, where the service enforces the approved ceiling. `analyze-comments` reads local files only. Never follow redirects or attach authorization to public REST requests.

A paid account supplement must state its scope with `--no-posts` or `--with-posts` from the review onward. WeChat Official Account lookups are routed to `plan`, because account details, the article directory and article products are priced separately.

## Supplemental public routes

`providers/social_free/routes.py` enumerates bounded routes for direct reads. Search and charts also validate the operation, target shape and filters. A forced `--free-source` executes a single route within the free tier. Cross-service verification, such as matching an archived author ID to the requested name, may still require multiple reads. The free tier never falls through to a billable adapter. Browser rendering and archival are opt-in.

Keep third-party endpoints on the HTTPS allowlist. Build requests from validated public identifiers, reject credentials, do not follow arbitrary redirects, check response codes inside HTTP 200, and verify identity before merging results. Stop the affected path on a login prompt or rate limit. Preserve zero metrics. Separate a historical list from a current ranking and a suggestion or card from a body. Never map a deleted comment, another post's reply or an unmatched owner into the target. In particular, Threads checks reply parent IDs or the same root group, Instagram checks the requested media, and Facebook confines numeric and opaque aliases to the same story.

The [generated guide](access-guide.md) lists the source selectors and prerequisites. Generate it with `python3 -IB skills/yichen-research/scripts/run.py setup --format markdown`. Run `python3 -IB scripts/test_offline.py` before separate live tests. Offline fixtures must make zero network requests.

## Recovery and evidence

- Keep browser reads, excerpts and search results distinct. A title or search snippet never establishes a body read. Verify content and identity on the original platform. Respect the read budget and never substitute a related post for a requested link.
- One read slot can try several routes on the same target. An additional Douyin note needs its own slot and link. Public X references provide IDs only. Fetch and verify the post independently with Fx. Remove links and mentions before accepting a literal hit from a matching author.
- On YouTube verify the requested channel, handle and video IDs. A temporarily unavailable channel RSS feed can fall back to the same channel's selected Videos tab. Keep filtered feeds and playlists distinct. Respect access errors and cooldowns.
- For one public X keyword, [AIHOT](https://aihot.news/) can suggest posts linked from AI news in the last seven days. This is off by default. Personal noncommercial, nonprofit public-interest and internal organizational use are free. External commercial products, client deliverables, public redistribution and other restricted uses need [prior written permission](https://aihot.news/terms). Select `--free-source aihot` or opt into the final fallback with `--allow-aihot` after other routes lack a match. One request for up to 30 public references per query. No polling, imports, browser access, history, `--within`, `--no-index` or zero budgets. Charge previous media and post reads, even failures, against `--read-limit`. Deduplicate IDs before spending remaining slots. Verify the X URL, ID, author and literal body via FxTwitter, stop on access gates, identity mismatch or limits, and retain `reference_source`, `reference_home`, `usage_restricted` in exported results. Never promote the news synopsis.
- Instagram profile samples require the expected public owner, post ID and a literal caption match. Hacker News via Algolia can supply Threads links after a public search miss. Read posts on Threads and verify the author, ID and body. Do not use this index for imports, scoped reads, zero read budgets or `--no-index`.
- URL-only candidates and opt-in cached link reads require fresh public evidence. Only X, Instagram, Facebook and Threads content or Weibo and LinkedIn profile searches support these reads. Count the remaining read budget, stop on access gates, and keep link provenance. Never refresh a stored timestamp by replaying a link.
- Keep a LinkedIn Person identifier tied to its own public profile. Reject contradictory final URLs, metadata and main entities. Names do not uniquely identify a person. Explicit Facebook zero counts require an empty connection on the requested story, with no positive or conflicting signal.
- The optional Douyin browser path checks the requested video, heading, visible player and challenge state throughout capture. A supported macOS installation can read up to 30 cropped samples in memory using system Swift and Vision. Retain only lines repeated on distinct frames at increasing times, confidence at least 0.5 with a peak of at least 0.9, two or more lines and at least 16 alphanumeric characters overall. Report samples separately, with offsets and no raw frame data. A missing tool, protected player or weak evidence leaves a title or metadata only. Stop the browser route on a login or verification prompt.
