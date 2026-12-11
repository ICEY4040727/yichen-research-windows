# yichen-research-skill

[中文文档](README.zh-CN.md)

A pluggable, multi-source research skill and zero-dependency Python CLI built for AI Agents (Claude Code, Codex, Cursor, Antigravity, and custom agent frameworks).

**Current status**: The **Social Media** source layer (`social` -> `social_sba`, powered by [SocialBatchAPI](https://socialbatchapi.com/pricing)) is active today. Future information sources (`web`, `ecommerce`, `seo`, `ad_library`, `academic`) plug directly into `src/yichen_research/providers/` without modifying core normalization, state cursors, or Agent recipes.

> Built by Yichen (`@gengdaJ`). Licensed under MIT.

---

## Why This Exists

Most data APIs return raw, deeply nested platform JSON built for frontend apps—wasting LLM context tokens, mixing `"1.2万"` / `"3.4K"` display strings with integers, turning missing metrics into `0`, and providing no preflight cost check before a batch run.

`yichen-research-skill` wraps pluggable data providers behind one **Agent-ready research contract**:

1. **Three-Layer Pluggable Architecture**:
   - `core/`: standard `ResearchProvider` interface, `ResearchEnvelope` schema (`v1.0.0`), deterministic data cleaning, incremental cursor store, and token-budgeted L3 aggregation.
   - `providers/`: drop-in adapters per source domain (`providers/social_sba/` active today; `providers/_template/` ready for future sources).
   - `recipes/` & `skills/yichen-research/`: concise, cross-client Agent playbooks and workflows.
2. **Agent-Ready Data Hygiene**:
   - Clean UTF-8 text normalization (strips zero-width, bidi control, BOM, tag, and non-whitespace control characters).
   - Deterministic count parsing (`"1.2万"` -> `12000`, `"3.4K+"` -> `3400`) with explicit `approx_metrics` flags.
   - Strict `null` vs `0` semantics plus explicit `missing_fields` (missing counters are never silently coerced to `0`).
   - Unified ISO-8601 UTC timestamps across platforms.
   - Raw-vs-cleaned byte/token reduction telemetry (`hygiene`) and compact `--format markdown` output.
3. **Zero-Key Onboarding & Zero-Cost Preflight**:
   - Inspect live platforms (`providers`, `pricing`, `status`) and estimate exact batch credits (`quote`) at `$0` with no API key.
   - Test the cleaning pipeline on a single public X or YouTube URL via `preview` with no API key.
   - Dynamic platform discovery from live `/v1/pricing`—as SocialBatchAPI expands platform coverage and pricing, this skill inherits new platforms automatically.
4. **Zero Runtime Dependencies**:
   - Pure Python 3.9+ standard library (`dependencies = []`).

---

## Architecture

```text
yichen-research-skill/
├── skills/yichen-research/
│   ├── SKILL.md                      # Agent skill manifest (<4KB, cross-client)
│   └── references/
│       ├── agent-data-spec.md        # Cleaning & normalization invariants
│       └── provider-contract.md      # How to add future source providers
├── src/yichen_research/
│   ├── cli.py                        # Unified CLI (`yichen-research`)
│   ├── core/
│   │   ├── interface.py              # ResearchProvider, NormalizedItem, ResearchEnvelope
│   │   ├── normalize.py              # Clean UTF-8, count parser, UTC time, Markdown view
│   │   ├── state.py                  # IncrementalCursorStore & L3 token-budget aggregator
│   │   └── registry.py               # Active & planned domain registry
│   └── providers/
│       ├── social_sba/               # Active: SocialBatchAPI multi-platform adapter + free preview
│       └── _template/                # Scaffold for future domains (web, ecommerce, seo, ...)
├── recipes/
│   ├── competitor-teardown.md        # Cross-platform competitor analysis workflow
│   └── creator-audit.md              # Creator baseline & outlier audit workflow
├── examples/
│   └── social_quote_and_clean_demo.json
└── tests/                            # Offline unit tests (mocked transport, zero credit spend)
```

### Active & Planned Source Domains

| Domain | Status | Provider | Capabilities |
| --- | --- | --- | --- |
| `social` | **Active** | `social_sba` ([SocialBatchAPI](https://socialbatchapi.com/pricing)) | Multi-platform public posts/videos, transcripts, profiles, comments, cross-platform search, zero-cost quote, zero-key single preview |
| `web` | Planned | — | Public web search and clean document extraction |
| `ecommerce` | Planned | — | Marketplace products, pricing, and review signals |
| `seo` | Planned | — | SERP rankings, keyword volumes, domain intelligence |
| `ad_library` | Planned | — | Public ad creatives and sponsorship disclosures |
| `academic` | Planned | — | Papers, preprints, and citations |

---

## Quickstart

### 1. Install (Editable Local Install or Direct Module Run)

```bash
git clone <your-repo-url>
cd yichen-research-skill

# Option A: editable install (exposes `yichen-research` CLI)
python3 -m pip install -e .

# Option B: run directly with zero installation
PYTHONPATH=src python3 -m yichen_research.cli --help
```

### 2. Try Immediately Without an API Key (`$0`)

```bash
# Discover active providers, live platforms, and planned domains
yichen-research providers

# Live platform health status and credit pricing table
yichen-research status
yichen-research pricing

# Zero-key single public URL preview (X or YouTube)
yichen-research preview "https://www.youtube.com/watch?v=dQw4w9WgXcQ" --format markdown

# Zero-cost preflight validation & credit quote before running any batch
yichen-research quote --action post --target "https://www.youtube.com/watch?v=dQw4w9WgXcQ" --include-transcript
yichen-research quote --action search --target "tiktok:ai agent" --limit 20

# Try local L3 token-budget aggregation on the bundled sample envelope
yichen-research aggregate examples/social_quote_and_clean_demo.json --token-budget 8000
```

### 3. Configure `SOCIALBATCH_API_KEY` for Multi-Platform Batch Research

SocialBatchAPI provides public social media data across major platforms (YouTube, TikTok, Instagram, X, Facebook, Xiaohongshu, Douyin, Bilibili, Weibo, WeChat Channels, and more as live `/v1/pricing` expands), with a `400`-credit (`$0.20`) signup bonus, `failed_items_cost_credits = 0`, and an MCP server option alongside REST:

- Pricing & API key signup: https://socialbatchapi.com/pricing

```bash
cp .env.example .env
export SOCIALBATCH_API_KEY="your_api_key_here"

# Verify credit balance
yichen-research balance

# Batch cross-platform search
yichen-research search --query "tiktok:ai agent" --query "x:ai agent" --limit 20 --format markdown

# Batch profiles + recent posts (with local incremental dedup cursor)
yichen-research profiles "x:@gengdaJ" --limit 20 --state-file .state.json --stream creators

# Batch posts + transcripts
yichen-research posts "https://www.youtube.com/watch?v=dQw4w9WgXcQ" --include-transcript --format markdown

# Batch comments
yichen-research comments "https://www.youtube.com/watch?v=dQw4w9WgXcQ" --limit 20 --sort popular
```

---

## Adding Future Information Sources

To add `web`, `ecommerce`, `seo`, `ad_library`, `academic`, or an internal data source:

1. Copy `src/yichen_research/providers/_template/` to `src/yichen_research/providers/<provider_id>/`.
2. Implement `ResearchProvider` (`capabilities`, `search`, `fetch`, and optional `quote`) returning `ResearchEnvelope` built with `core.normalize`.
3. Register the provider in `src/yichen_research/core/registry.py`.

See [provider-contract.md](skills/yichen-research/references/provider-contract.md) and [agent-data-spec.md](skills/yichen-research/references/agent-data-spec.md) for full details.

---

## Running Tests

All unit tests run 100% offline with injected mock HTTP transports (no network calls, no credits spent):

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## License

MIT — see [LICENSE](LICENSE). Built by Yichen (`@gengdaJ`).
