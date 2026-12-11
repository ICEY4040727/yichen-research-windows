# yichen-research-skill

[English](README.md)

面向 AI Agent 的 16 大社媒研究 CLI 与 Skill（零第三方 Python 依赖，免费优先）。

覆盖平台：`bilibili`、`weibo`、`wechat`、`zhihu`、`douyin`、`xiaohongshu`（含 RedNote）、`wechat_channels`、`kuaishou`、`youtube`、`reddit`、`x`、`tiktok`、`linkedin`、`instagram`、`facebook`、`threads`。

## 安装

```bash
python3 -m pip install -e .
# Skill 目录：将 skills/yichen-research 复制或软链至 Agent 的 skills 目录
```

## 常用命令（开箱即用，`$0` 免 Key）

```bash
# 1. 状态自检与 16 平台能力表
yichen-research doctor --format markdown
yichen-research matrix --format markdown

# 2. 实时热榜
yichen-research hot xiaohongshu --limit 10 --format markdown
yichen-research hot bilibili --limit 10 --format markdown

# 3. 帖子详情、字幕、媒体直链、评论、主页与合集
yichen-research posts "https://www.youtube.com/watch?v=dQw4w9WgXcQ" --include-transcript --format markdown
yichen-research comments "https://www.bilibili.com/video/BV1GJ411x7h7/" --limit 10 --format markdown
yichen-research collection "zhihu:daily" --limit 5 --format markdown
yichen-research search --query "xiaohongshu:东京攻略" --limit 5 --format markdown
```

## 可选密钥（按需接入）

1. **官方免费钥匙（`$0`）**：复制 `.env.example` 为 `.env`（或 `export` 环境变量），按需填入 `YOUTUBE_API_KEY`、`REDDIT_CLIENT_ID` / `REDDIT_CLIENT_SECRET`、`THREADS_ACCESS_TOKEN`、`META_GRAPH_ACCESS_TOKEN`、`ZHIHU_OPEN_TOKEN` 即可自动解锁对应官方免费额度。
2. **批量加速 Key**：配置 `SOCIALBATCH_API_KEY`（[SocialBatchAPI](https://socialbatchapi.com/pricing)）。默认 `--tier auto` 始终免费层优先；调用批量付费层前可用 `yichen-research quote` 零成本预估积分，用 `--tier free` 可强制零扣费。

## 测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

MIT License — `@gengdaJ`
