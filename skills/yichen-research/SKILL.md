---
name: yichen-research
description: Free-first social media research CLI & Skill across 16 platforms (Bilibili, Weibo, WeChat, Zhihu, Douyin, Xiaohongshu/RedNote, WeChat Channels, Kuaishou, YouTube, Reddit, X, TikTok, LinkedIn, Instagram, Facebook, Threads) with clean Agent-ready outputs, zero-cost quoting, and token-budget aggregation.
---

# Yichen Research Skill

Fetch cleaned, token-efficient public social media data across 16 platforms via `yichen-research`.

## Rules

1. **Free-first (`--tier auto`)**: Free channels always run first at `$0`. Pass `--tier free` to forbid any paid call, or `--tier sba` when `SOCIALBATCH_API_KEY` is set and direct bulk execution is needed.
2. **Quote before paid batches**: Run `yichen-research quote` ($0) before `--tier sba` runs to validate targets and preview credit cost.
3. **Context & metric hygiene**:
   - Prefer `--format markdown` for direct reading; save large JSON outputs to disk and run `yichen-research aggregate <file.json> --token-budget 8000`.
   - Missing metrics are omitted or `null` (never treat missing counters as `0`); `*` marks rounded display counts (`approx_metrics`).
   - Items marked `non_commercial_only: true` come from non-commercial public archives.

## Commands

```bash
# Readiness & capability check ($0)
yichen-research doctor --format markdown
yichen-research matrix --format markdown

# Live trending lists ($0)
yichen-research hot xiaohongshu --limit 15 --format markdown

# Posts, transcripts, media, comments, profiles & collections
yichen-research posts "<url>" --include-transcript --format markdown
yichen-research comments "<url>" --limit 20 --format markdown
yichen-research profiles "youtube:@3blue1brown" --limit 10 --format markdown
yichen-research collection "reddit:r/MachineLearning" --limit 15 --format markdown
yichen-research search --query "xiaohongshu:AI工具" --limit 10 --format markdown

# Preflight quote & local token-budget compression
yichen-research quote --action search --target "tiktok:ai agent" --limit 20
yichen-research aggregate ./results.json --token-budget 8000 --top-n 15
```

See [references/agent-data-spec.md](references/agent-data-spec.md) for output field semantics.
