# yichen-research-skill

[中文文档](README.zh-CN.md)

A pluggable, multi-source research skill and zero-dependency Python CLI built for AI Agents (Claude Code, Codex, Cursor, Antigravity, and custom agent frameworks).

**Current status**: The **Social Media** source layer (`social` -> `social_tiered`) now covers **16 closed social platforms** (8 Chinese + 8 Global, unifying Xiaohongshu & RedNote under `xiaohongshu`) behind a **3-tier cost-saving ladder**. Future information sources (`web`, `ecommerce`, `seo`, `ad_library`, `academic`) plug directly into `src/yichen_research/providers/` without modifying core normalization, state cursors, or Agent recipes.

> Built by Yichen (`@gengdaJ`). Licensed under MIT.

---

## 3-Tier Cost-Saving Architecture (`social_tiered`)

1. **Tier-1 — Zero-Config Free (`social_free`, `$0` / No Login / No API Key)**:
   - Works immediately out of the box across **16 platforms** (`bilibili`, `weibo`, `wechat`, `zhihu`, `douyin`, `xiaohongshu`, `wechat_channels`, `kuaishou`, `youtube`, `reddit`, `x`, `tiktok`, `linkedin`, `instagram`, `facebook`, `threads`).
   - **Free-first guarantee**: In default `--tier auto` mode, native Tier-1 free endpoints always run first at `$0` even when `SOCIALBATCH_API_KEY` is configured—never wasting paid credits.
   - Includes **9 zero-login live trending lists** (`hot` with NewsNow/TopHub mirror failover), **keyless dual-engine cross-platform deep link discovery** (`Exa Free MCP` + `You.com Free MCP` over pure stdlib HTTP with strict deep-URL validation), single-item details, watermark-free media/LivePhoto/pure audio streams (`--include-media`), native transcripts (`--include-transcript`), YouTube 100-point Most Replayed peaks & Community Posts (`--feed-kind posts`), Zhihu Daily stories & comments (`zhihu:daily`), Kuaishou 4-tier live streams, comments (`comments`), profiles (`profiles`), and collections (`collection`).
2. **Tier-2 — 6 Official Free BYOK Keys (`social_official`, `$0` / Zero Ban Risk / Optional)**:
   - Auto-activates only when official free credentials or CLIs are present: `THREADS_ACCESS_TOKEN` (official 2,200/day keyword search, trending, >=100-follower profiles), `YOUTUBE_API_KEY` (10,000u/day free), `REDDIT_CLIENT_ID` + `REDDIT_CLIENT_SECRET` (100 QPM real-time global search, `r/popular`, profiles & comments), `META_GRAPH_ACCESS_TOKEN` (Instagram Business Discovery + Meta Ad Library API), `zhihu-cli` (5,000/day), or `douyin-open-cli` (`video text`).
   - Optional personal local bridge (`social_local`, off by default in public builds; zero personal secrets in repo): set `YICHEN_ENABLE_LOCAL_EXT=1` or pass `--tier local` to bridge local `xreach`, `WEWE_RSS_BASE_URL`, or `YICHEN_SPH_EXTRACTOR_CMD` with automatic zero-crash fallback to Tier-1.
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

# 1. Run plain-language health & capability check or inspect the 16-platform matrix ($0)
yichen-research doctor --live --format markdown
yichen-research matrix --format markdown
yichen-research providers --offline

# 2. Zero-key live hot lists across 9 platforms ($0)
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
