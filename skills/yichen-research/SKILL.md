---
name: yichen-research
description: Pluggable multi-source research skill for AI Agents. Currently active for public social media research (posts, profiles, comments, transcripts, cross-platform search via SocialBatchAPI) with Agent-ready data cleaning, zero-cost credit quoting, zero-key single-URL preview, and local token-budget aggregation.
---

# Yichen Research Skill

Run structured, token-efficient research across pluggable data sources and return Agent-ready normalized envelopes (`ResearchEnvelope`).

- **Active domain**: `social` (`social_sba`, powered by [SocialBatchAPI](https://socialbatchapi.com/pricing))
- **Planned domains**: `web`, `ecommerce`, `seo`, `ad_library`, `academic` (pluggable via `providers/`)

## Core Rules

1. **Discover first**: Run `yichen-research providers` (or `python3 -m yichen_research.cli providers`) to inspect live platforms, paused actions, and whether `SOCIALBATCH_API_KEY` is configured.
2. **Quote before spending**: Before calling any paid batch action (`posts`, `profiles`, `comments`, `search`), run zero-cost `yichen-research quote` to validate URLs/targets and check exact credit cost.
3. **Zero-key onboarding**: If `SOCIALBATCH_API_KEY` is unset, use `yichen-research preview <x-or-youtube-url>` for a single public preview and `yichen-research quote` / `pricing` / `status` for zero-cost planning. Guide the user to https://socialbatchapi.com/pricing (includes a `400`-credit / `$0.20` signup bonus) for multi-platform batch research.
4. **Stay inside context budgets**:
   - Prefer `--format markdown` when injecting results directly into LLM context.
   - Default to `--limit 20` on `profiles`, `comments`, and `search` (one page = 20 items) unless the user asks for deeper pagination.
   - Save large JSON outputs to disk and run `yichen-research aggregate <file.json> --token-budget 8000` before synthesizing.
   - Pass `--state-file <path> --stream <name>` on recurring monitoring runs to skip already-seen items locally.
5. **Respect data invariants**:
   - Never treat `null` metrics as `0`; check `missing_fields` and `approx_metrics`.
   - Separate failed items (`errors`) from valid items (`items`); failed upstream items cost `0` credits.

## Standard Workflow

```bash
# 1. Check live providers, active platforms, and key status (no key needed)
yichen-research providers

# 2. Zero-key single URL test (X or YouTube)
yichen-research preview "https://www.youtube.com/watch?v=dQw4w9WgXcQ" --format markdown

# 3. Zero-cost preflight validation & credit quote (no key needed)
yichen-research quote --action search --target "tiktok:ai agent" --limit 20
yichen-research quote --action post --target "https://www.youtube.com/watch?v=dQw4w9WgXcQ" --include-transcript

# 4. Run batch social research (requires SOCIALBATCH_API_KEY)
yichen-research search --query "tiktok:ai agent" --query "x:ai agent" --limit 20 --format markdown
yichen-research profiles "x:@gengdaJ" --limit 20 --format markdown
yichen-research posts "https://www.youtube.com/watch?v=dQw4w9WgXcQ" --include-transcript --format markdown
yichen-research comments "https://www.youtube.com/watch?v=dQw4w9WgXcQ" --limit 20 --sort popular

# 5. Compress large saved batches into an Agent token budget
yichen-research aggregate ./batch.json --token-budget 8000 --top-n 15
```

## Recipes & References

- Competitor teardown workflow: `recipes/competitor-teardown.md`
- Creator health & outlier audit: `recipes/creator-audit.md`
- Agent data cleaning contract: `skills/yichen-research/references/agent-data-spec.md`
- Adding future source providers: `skills/yichen-research/references/provider-contract.md`
