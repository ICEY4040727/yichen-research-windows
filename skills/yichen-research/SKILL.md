---
name: yichen-research
description: Pluggable multi-source research skill for AI Agents. Active for 16 closed social platforms with a 3-tier cost-saving ladder (Tier-1 zero-config free across 16 platforms -> Tier-2 optional official free BYOK -> Tier-3 SocialBatchAPI one-key batch acceleration), Agent-ready data cleaning, zero-cost quoting, and local token-budget aggregation.
---

# Yichen Research Skill

Run structured, token-efficient research across pluggable data sources and return Agent-ready normalized envelopes (`ResearchEnvelope`).

- **Active domain**: `social` -> `social_tiered` (free-first ladder across **16 closed social platforms**, unifying Xiaohongshu & RedNote under `xiaohongshu`, plus `threads`)
  - **Tier-1 (`social_free`)**: `$0`, zero login, zero API key — 9 live hot lists (`hot` with automatic mirror failover), keyless dual-engine deep link discovery (`Exa Free MCP` + `You.com Free MCP`) across all 16 platforms (`search`), single-item full reads, watermark-free media/LivePhoto/audio (`--include-media`) & native transcripts (`posts`/`preview`), YouTube Most Replayed peaks & Community Posts (`--feed-kind posts`), Zhihu Daily (`zhihu:daily`), comments (`comments`), profiles (`profiles`), and collections (`collection`).
  - **Tier-2 (`social_official`)**: `$0`, 6 optional official free BYOK channels (`THREADS_ACCESS_TOKEN`, `YOUTUBE_API_KEY`, `REDDIT_CLIENT_ID`+`REDDIT_CLIENT_SECRET`, `META_GRAPH_ACCESS_TOKEN`, `zhihu-cli`, `douyin-open-cli`).
  - **Optional Local Bridge (`social_local`)**: Silent in public builds; when `YICHEN_ENABLE_LOCAL_EXT=1` or `--tier local` is passed, bridges local `xreach`, `WEWE_RSS_BASE_URL`, and `YICHEN_SPH_EXTRACTOR_CMD` (pure web channel, never touches WeChat desktop UI) with graceful fallback to Tier-1.
  - **Tier-3 (`social_sba`)**: One key (`SOCIALBATCH_API_KEY`, [SocialBatchAPI](https://socialbatchapi.com/pricing)) for bulk batches, heavy anti-bot platforms, and deep pagination.
- **Planned domains**: `web`, `ecommerce`, `seo`, `ad_library`, `academic` (pluggable via `providers/`)

## Core Rules

1. **Inspect capabilities & health first**: Run `yichen-research doctor --format markdown` or `yichen-research matrix --format markdown` to check exact Tier-1/2/Local/3 readiness across all 16 platforms.
2. **Free-first by default (`--tier auto`)**: Native Tier-1 free endpoints always run first at `$0` even when `SOCIALBATCH_API_KEY` is configured, never wasting credits on free-capable requests. Pass `--tier free` to strictly disallow credit spend, or `--tier sba` to force batch acceleration.
3. **Quote before spending**: Before running any paid batch via Tier-3 (`--tier sba` or large batches > 5 targets), run zero-cost `yichen-research quote` to validate targets and inspect exact credit cost.
4. **Platform normalization & safety**:
   - `xiaohongshu` unifies both `xiaohongshu.com` / `xhslink.com` and `rednote.com` (`rednote` is accepted as an alias for `xiaohongshu`).
   - Never touch WeChat desktop/mobile UI; WeChat Channels uses only the anonymous official `finder-preview` API in Tier-1.
   - Reddit Arctic Shift results in Tier-1 are marked `non_commercial_only: true`.
5. **Stay inside context budgets**:
   - Prefer `--format markdown` when injecting results directly into LLM context.
   - Save large JSON outputs to disk and run `yichen-research aggregate <file.json> --token-budget 8000` before synthesizing.
   - Pass `--state-file <path> --stream <name>` on recurring monitoring runs for local incremental dedup.
   - Never coerce `null` metrics to `0`; always check `missing_fields` and `approx_metrics`.

## Standard Workflow

```bash
# 1. Inspect 16-platform Tier-1/2/3 capability matrix (no key needed)
yichen-research matrix --format markdown
yichen-research providers --offline

# 2. Zero-key live trending / hot lists ($0, 9 platforms)
yichen-research hot douyin --board all --limit 20 --format markdown
yichen-research hot xiaohongshu --limit 20 --format markdown
yichen-research hot bilibili --board ranking --limit 20 --format markdown
yichen-research hot zhihu --limit 20 --format markdown

# 3. Zero-key posts, transcripts, comments, profiles & collections ($0)
yichen-research preview "https://x.com/karpathy/status/2002118205729562949" --format markdown
yichen-research posts "https://www.youtube.com/watch?v=dQw4w9WgXcQ" --include-transcript --tier free --format markdown
yichen-research comments "https://www.bilibili.com/video/BV1xx411c7mD/" --limit 20 --tier free
yichen-research profiles "xiaohongshu:<uid>" --tier free --format markdown
yichen-research collection "reddit:r/MachineLearning" --limit 20 --tier free

# 4. Zero-cost preflight quote before bulk paid batches (Tier-3)
yichen-research quote --action search --target "tiktok:ai agent" --limit 20

# 5. Bulk / anti-bot deep research (auto-escalates when SOCIALBATCH_API_KEY is set)
yichen-research search --query "tiktok:ai agent" --query "x:ai agent" --limit 20 --format markdown

# 6. Compress large saved batches into an Agent token budget
yichen-research aggregate ./batch.json --token-budget 8000 --top-n 15
```

## Recipes & References

- Competitor teardown workflow: `recipes/competitor-teardown.md`
- Creator health & outlier audit: `recipes/creator-audit.md`
- Agent data cleaning contract: `skills/yichen-research/references/agent-data-spec.md`
- Adding future source providers: `skills/yichen-research/references/provider-contract.md`
