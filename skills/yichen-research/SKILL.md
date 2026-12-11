---
name: yichen-research
description: Pluggable multi-source research skill for AI Agents. Active for 17 closed social platforms with a 3-tier cost-saving ladder (Tier-1 zero-config free across 17 platforms -> Tier-2 optional official free BYOK -> Tier-3 SocialBatchAPI one-key batch acceleration), Agent-ready data cleaning, zero-cost quoting, and local token-budget aggregation.
---

# Yichen Research Skill

Run structured, token-efficient research across pluggable data sources and return Agent-ready normalized envelopes (`ResearchEnvelope`).

- **Active domain**: `social` -> `social_tiered` (free-first ladder across **17 closed social platforms**, keeping domestic `xiaohongshu` and international `rednote` strictly separate, plus `threads`)
  - **Tier-1 (`social_free`)**: `$0`, zero login, zero API key — 8+ live hot lists (`hot`), single-item full reads & transcripts (`posts`/`preview`), comments (`comments`), profiles (`profiles`), collections/lists/albums (`collection`), and anonymous search (`search`).
  - **Tier-2 (`social_official`)**: `$0`, optional official free BYOK (auto-enabled when `THREADS_ACCESS_TOKEN`, `YOUTUBE_API_KEY`, `META_GRAPH_ACCESS_TOKEN`, `zhihu-cli`, or `douyin-open-cli` is present).
  - **Tier-3 (`social_sba`)**: One key (`SOCIALBATCH_API_KEY`, [SocialBatchAPI](https://socialbatchapi.com/pricing)) for bulk batches, heavy anti-bot platforms, and deep pagination.
- **Planned domains**: `web`, `ecommerce`, `seo`, `ad_library`, `academic` (pluggable via `providers/`)

## Core Rules

1. **Inspect capabilities first**: Run `yichen-research matrix --format markdown` or `yichen-research providers --offline` to check exact Tier-1/2/3 coverage across all 17 platforms.
2. **Free-first by default (`--tier auto`)**: Native Tier-1 free endpoints always run first at `$0` even when `SOCIALBATCH_API_KEY` is configured, never wasting credits on free-capable requests. Pass `--tier free` to strictly disallow credit spend, or `--tier sba` to force batch acceleration.
3. **Quote before spending**: Before running any paid batch via Tier-3 (`--tier sba` or large batches > 5 targets), run zero-cost `yichen-research quote` to validate targets and inspect exact credit cost.
4. **Strict platform separation & safety**:
   - Domestic `xiaohongshu` (`xiaohongshu.com`) and international `rednote` (`rednote.com`) are distinct platforms — never merge or alias them.
   - Never touch WeChat desktop/mobile UI; WeChat Channels uses only the anonymous official `finder-preview` API in Tier-1.
   - Reddit Arctic Shift results in Tier-1 are marked `non_commercial_only: true`.
5. **Stay inside context budgets**:
   - Prefer `--format markdown` when injecting results directly into LLM context.
   - Save large JSON outputs to disk and run `yichen-research aggregate <file.json> --token-budget 8000` before synthesizing.
   - Pass `--state-file <path> --stream <name>` on recurring monitoring runs for local incremental dedup.
   - Never coerce `null` metrics to `0`; always check `missing_fields` and `approx_metrics`.

## Standard Workflow

```bash
# 1. Inspect 17-platform Tier-1/2/3 capability matrix (no key needed)
yichen-research matrix --format markdown
yichen-research providers --offline

# 2. Zero-key live trending / hot lists ($0, 8+ platforms)
yichen-research hot douyin --board all --limit 20 --format markdown
yichen-research hot rednote --limit 20 --format markdown
yichen-research hot bilibili --board ranking --limit 20 --format markdown
yichen-research hot zhihu --limit 20 --format markdown

# 3. Zero-key posts, transcripts, comments, profiles & collections ($0)
yichen-research preview "https://x.com/karpathy/status/2002118205729562949" --format markdown
yichen-research posts "https://www.youtube.com/watch?v=dQw4w9WgXcQ" --include-transcript --tier free --format markdown
yichen-research comments "https://www.bilibili.com/video/BV1xx411c7mD/" --limit 20 --tier free
yichen-research profiles "rednote:<uid>" --tier free --format markdown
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
