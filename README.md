# yichen-research-skill

[中文文档](README.zh-CN.md) · [Skill guide](skills/yichen-research/SKILL.md) · [Output fields](skills/yichen-research/references/agent-data-spec.md)

Research public social content across 16 platforms. The core runs on Python 3.9+ with the standard library. Some adapters use an existing `yt-dlp` installation, authorized platform APIs or local tools.

`bilibili`, `weibo`, `wechat`, `zhihu`, `douyin`, `xiaohongshu` (including RedNote), `wechat_channels`, `kuaishou`, `youtube`, `reddit`, `x`, `tiktok`, `linkedin`, `instagram`, `facebook`, `threads`.

## Build and test

Run from the checkout. The packager creates a new self-contained directory for your Skill manager and refuses to overwrite an existing one. The runner works in the checkout and in the bundle. A standalone CLI is also available via `python3 -m pip install -e .`.

```sh
python3 -IB skills/yichen-research/scripts/run.py matrix
python3 -IB scripts/test_offline.py
python3 -IB scripts/package_skill.py work/build-1/yichen-research
python3 -IB work/build-1/yichen-research/scripts/run.py --version
```

## Check access

The [16-platform guide](skills/yichen-research/references/access-guide.md) lists public sources, limited operations, required tools, official credentials and sample queries for each platform. The guide is in Chinese. The same data is available in JSON.

```sh
yichen-research setup
yichen-research setup meta --format markdown
yichen-research setup douyin --format markdown
yichen-research doctor --format markdown
```

`setup` runs offline without reading credentials. `doctor` lists missing configuration names. A live public check returns exit code 2 for a failed, partial or index-only sample. Check the operation and scopes on each row. The 16 samples cannot establish coverage of all actions.

## Public reads

```sh
yichen-research --version
yichen-research matrix --format markdown
yichen-research --tier free doctor --live --format markdown
yichen-research --tier free hot bilibili --limit 10
yichen-research --tier free profiles youtube:@3blue1brown --no-posts
yichen-research --tier free posts 'https://youtu.be/dQw4w9WgXcQ' --include-transcript
yichen-research --tier free collection zhihu:daily --limit 5
yichen-research --tier free search --query 'xiaohongshu:旅行攻略' --read-limit 2 --limit 5
yichen-research --tier free search --query 'wechat_channels:腾讯' --read-limit 2 --limit 3
```

WeChat Channels exposes share metadata. To retrieve a Kuaishou author card, use a public short-video link with `profiles` and `--no-posts`. A Xiaohongshu detail read can require a fresh share link. Douyin anonymous detail pages can be empty even for a playable video. Preserve the search leads and identify the missing details.

`matrix` separates native, limited, official and paid coverage. `doctor` inspects configuration offline. A live check tests one public operation per platform, configured official channels and paid account access, restricted to the selected tier. Douyin's check reads login status only.

- Choose `--tier free` to use public sources. Keyword discovery can send queries to external search providers. Public body reads default to two candidates per query, configurable via `--read-limit 0` through `10`. Label snippets, previews and archived summaries. `comments --include-replies` shares the TikTok item limit between replies and top-level comments.
- Choose `--tier official` for permitted API or CLI access. See [.env.example](.env.example). Platform approvals and quotas apply. Meta ad search uses `--search-type ads` and an appropriate `--region`.
- Try `yichen-research --tier official hot threads --region US --limit 2` for Threads trends. The CLI accepts BR, JP, TW, US (default) and VN. Verify regional availability with the current token. Live diagnostics report trends, keyword search and @threads profile lookup separately under `threads_api.operations`. Only the diagnostic tries AI if technology returns no matches. Until approved, search can be limited to the user's posts and profile lookup to selected Meta accounts.
- With `ZHIHU_OPEN_TOKEN` injected, test the direct API with `yichen-research --tier official search --query 'zhihu:人工智能' --limit 2`. It checks the [daily free allowance](https://developer.zhihu.com/docs?key=quota) before each search and counts requests within the batch. Missing or exhausted allowance blocks that search and its automatic paid fallback. Other clients share this allowance and counters may lag. A separate Zhihu CLI manages its own usage.
- Choose `--tier local` to keep a query with the configured local adapters. Use `collection wechat:archive` for exported articles. `YICHEN_WECHAT_ARCHIVE` accepts an export directory, batch index or JSONL file. Local bridges are excluded from automatic routing by default. Use explicit local mode for private queries.

## Meta Ad Library

Use the [web library](https://www.facebook.com/ads/library/) where accessible for current commercial ads, including US campaigns. The [API](https://www.facebook.com/ads/library/api/) covers social issue, election and political ads worldwide over seven years and all ad types delivered in the UK or EU over the past year. A US commercial campaign may be absent. Public post search cannot verify ads.

The API requires identity and location confirmation. One enrollment flow checked on 2026-12-12 lacked a mainland China option. If the applicant's real residence is missing, pause enrollment. A US number and two-factor login cannot replace residence verification. `--region` filters ad delivery. A permission error such as `10/2332002` alone cannot establish a geographic restriction. See [diagnostic details](skills/yichen-research/references/agent-data-spec.md#meta-ad-library).

## Billing and recovery

Default `--tier auto` tries matching public and official providers. When `SOCIALBATCH_API_KEY` is present, unresolved targets can incur charges. Run in a trusted directory. Prefer injecting secrets through a credential manager. A working-directory `.env` fills missing variables.

The following checks read [SocialBatchAPI](https://socialbatchapi.com/pricing) status or send the targets for pricing without submitting work.

```sh
yichen-research matrix --live
yichen-research quote --action search --target 'youtube:3blue1brown' --limit 2
yichen-research quote --action post --target 'https://youtu.be/dQw4w9WgXcQ' --include-transcript
```

1. Check invalid inputs, estimates, reservations and transcription terms. Speech recognition may be charged by the minute. A free-account upper bound applies only to that provider account class. Use the returned quote for the requested page size.
2. Only with approval for five credits, for example, run `yichen-research --tier sba search --query 'youtube:3blue1brown' --limit 2 --max-credits 5 --no-wait`. Before submission the CLI checks availability and price. The optional per-call ceiling rejects an unbounded estimate. The service settles actual charges.
3. Save partial results, including any free items in a mixed request. Resume with `batch <id> --wait` or `batch <id> --offset <next_offset>` for a completed batch. Count batch-level charges once across reads.
4. The CLI journals unresolved fingerprints, operation IDs and batch IDs under `.research-state/` or `YICHEN_RESEARCH_STATE_DIR`. Use the same directory, account and arguments including the idempotency key to resume known pending work. Reconcile unconfirmed submissions without a batch ID before retrying. A fresh request after settlement can start another billable job.
5. Inspect `status`, `warnings`, `errors` and `extra.content_scope`. Treat `pending` and `unknown` as unsettled. Save JSON when using `aggregate` for analysis.

[MIT License](LICENSE)
