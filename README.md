# yichen-research-skill

[中文文档](README.zh-CN.md)

Zero-dependency social media research CLI and Skill for AI Agents across 16 platforms (free-first).

Supported platforms: `bilibili`, `weibo`, `wechat`, `zhihu`, `douyin`, `xiaohongshu` (incl. RedNote), `wechat_channels`, `kuaishou`, `youtube`, `reddit`, `x`, `tiktok`, `linkedin`, `instagram`, `facebook`, `threads`.

## Install

```bash
python3 -m pip install -e .
# Skill: copy or symlink skills/yichen-research into your Agent skills directory
```

## Quickstart (`$0`, No Key Required)

```bash
yichen-research doctor --format markdown
yichen-research matrix --format markdown

yichen-research hot xiaohongshu --limit 10 --format markdown
yichen-research posts "https://www.youtube.com/watch?v=dQw4w9WgXcQ" --include-transcript --format markdown
yichen-research comments "https://www.bilibili.com/video/BV1GJ411x7h7/" --limit 10 --format markdown
yichen-research collection "reddit:r/MachineLearning" --limit 10 --format markdown
yichen-research search --query "linkedin:AI Engineer" --limit 10 --format markdown
```

## Optional Keys

1. **Official Free Keys (`$0`)**: Copy `.env.example` to `.env` (auto-loaded) or `export` `YOUTUBE_API_KEY`, `REDDIT_CLIENT_ID` / `REDDIT_CLIENT_SECRET`, `THREADS_ACCESS_TOKEN`, `META_GRAPH_ACCESS_TOKEN`, or `ZHIHU_OPEN_TOKEN`.
2. **Paid Batch Key**: Set `SOCIALBATCH_API_KEY` ([SocialBatchAPI](https://socialbatchapi.com/pricing)). Default `--tier auto` always tries free channels first; run `yichen-research quote` for zero-cost credit estimates, or pass `--tier free` to guarantee zero spend.

## Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

MIT License — `@gengdaJ`
