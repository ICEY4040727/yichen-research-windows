# yichen-research-skill

[中文文档](README.zh-CN.md)

A pluggable, multi-source research skill and zero-dependency Python CLI built for AI Agents (Claude Code, Codex, Cursor, Antigravity, and custom agent frameworks).

**Current status**: The **Social Media** source layer (`social` -> `social_tiered`) now covers **17 closed social platforms** (8 Chinese + 9 Global, keeping domestic `xiaohongshu` and international `rednote` strictly separate) behind a **3-tier cost-saving ladder**. Future information sources (`web`, `ecommerce`, `seo`, `ad_library`, `academic`) plug directly into `src/yichen_research/providers/` without modifying core normalization, state cursors, or Agent recipes.

> Built by Yichen (`@gengdaJ`). Licensed under MIT.

---

## 3-Tier Cost-Saving Architecture (`social_tiered`)

1. **Tier-1 — Zero-Config Free (`social_free`, `$0` / No Login / No API Key)**:
   - Works immediately out of the box across **17 platforms** (`bilibili`, `weibo`, `wechat`, `zhihu`, `douyin`, `xiaohongshu`, `wechat_channels`, `kuaishou`, `youtube`, `reddit`, `x`, `tiktok`, `rednote`, `linkedin`, `instagram`, `facebook`, `threads`).
   - **Free-first guarantee**: In default `--tier auto` mode, native Tier-1 free endpoints always run first at `$0` even when `SOCIALBATCH_API_KEY` is configured—never wasting paid credits.
   - Includes **8+ zero-login live trending lists** (`hot`), single-item details & native transcripts (`posts`/`preview`), comments (`comments`), profiles (`profiles`), collections/subreddits/X lists/WeChat albums/RedNote channels (`collection`), and anonymous search (`search`).
2. **Tier-2 — Official Free BYOK (`social_official`, `$0` / Zero Ban Risk / Optional)**:
   - Auto-activates only when official free credentials or CLIs are present: `THREADS_ACCESS_TOKEN` (official 2,200/day keyword search, trending, >=100-follower profiles), `YOUTUBE_API_KEY` (10,000u/day free), `META_GRAPH_ACCESS_TOKEN` (Instagram Business Discovery + Meta Ad Library API), `zhihu-cli` (5,000/day), or `douyin-open-cli` (`video text`).
3. **Tier-3 — One-Key Batch Acceleration (`social_sba`, `SOCIALBATCH_API_KEY`)**:
   - Powered by [SocialBatchAPI](https://socialbatchapi.com/pricing) (`400` free signup credits / `$0.20`, `failed_items_cost_credits = 0`) for large batches, deep pagination, and heavy anti-bot platforms. Unlaunched paid slots remain cleanly reserved with zero third-party competitor referrals.
4. **Zero Runtime Dependencies & Agent-Ready Data Hygiene**:
   - Pure Python 3.9+ standard library (`dependencies = []`), strict `null` vs `0` metrics, localized count parsing (`"1.2万"`, `"3.4K"`), ISO-8601 UTC timestamps, incremental cursor dedup, and local token-budget aggregation.

---

## Quickstart

```bash
# Install locally or run directly with zero dependencies
python3 -m pip install -e .
# or: PYTHONPATH=src python3 -m yichen_research.cli --help

# 1. Inspect the 17-platform Tier-1/2/3 capability matrix ($0)
yichen-research matrix --format markdown
yichen-research providers --offline

# 2. Zero-key live hot lists across 8+ platforms ($0)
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
yichen-research search --query "linkedin:AI Engineer" --limit 10 --tier free --format markdown

# 4. Zero-cost preflight quote before Tier-3 bulk batches
yichen-research quote --action search --target "tiktok:ai agent" --limit 20

# 5. Configure SOCIALBATCH_API_KEY for bulk / anti-bot deep research
export SOCIALBATCH_API_KEY="your_api_key_here"
yichen-research search --query "tiktok:ai agent" --query "x:ai agent" --limit 20 --format markdown
```

## Offline Unit Tests

All tests use deterministic mocked HTTP transports (zero network calls, `$0` credit spend):

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## License

MIT — see [LICENSE](LICENSE). Maintained by Yichen (`@gengdaJ`).
