# yichen-research-skill

[English README](README.md)

面向 AI Agent（Claude Code、Codex、Cursor、Antigravity 及自研 Agent）的**可插拔多信息源研究 Skill 与零依赖 Python CLI**。

**当前状态**：已完成三层可插拔框架，**16 大闭源社媒平台（国内 8 + 海外 8，小红书与 RedNote 统一归并至 `xiaohongshu`）** 现已全面升级为 **「三层自动省钱梯子」** 架构；后续信息源（`web`、`ecommerce`、`seo`、`ad_library`、`academic` 等）可直接按接口在 `src/yichen_research/providers/` 下扩展，无需改动核心清洗、状态游标与调研 Recipe。

> 由逸尘（`@gengdaJ`）设计并维护，采用 MIT 协议。

---

## 核心特性

1. **16 平台「三层自动省钱梯子」（免费原生优先，绝不白扣费）**：
   - **第 1 层 · 零配置免费开箱（`social_free`，`$0` / 免登录 / 免 Key）**：
     - 覆盖 **国内 8 大**（B站、微博、微信公众号、知乎、抖音、小红书/RedNote、微信视频号、快手）与 **海外 8 大**（YouTube、Reddit、X、TikTok、领英、Instagram、Facebook、Threads）；
     - 含 **9 平台免登实时热榜**（`hot`：抖音 6 大官方子榜、B站热门/排行/热搜、微博热搜、知乎 30 热榜+热搜、快手 50 条含视频 ID、小红书热榜 `/en/trends` 带 `searchUv`、TikTok 地区榜、X 趋势、公众号精选）；
     - 含 **全平台免登单链深读、评论、字幕、主页与合集枚举**（如 X FxTwitter v2 全文/X Article/回复树 + Syndication List 90 帖 + Nitter 搜索 RSS；YouTube InnerTube IOS 字幕 + 隐藏分类 RSS + RYD 踩数；B站非 WBI/WBI 搜索 + 非 WBI 翻页评论；Reddit Arctic Shift 25k 评论树；小红书统一整合 `rednote.com/en/user/profile` 首屏 32 篇、`/en` 12 频道与移动端 SSR 单帖；领英 `jobs-guest` 完整 JD 与公司 JSON-LD；IG/Threads/FB 单帖 SSR 与 Threads Mastodon 跨联邦；视频号官方免登 `get_feed_info`；快手 `simple/info` 纯 JSON）。
   - **第 2 层 · 官方免费合规增强（`social_official`，`$0` / 零封号风险，可选开关）**：
     - 检测到环境变量或官方 CLI 自动启用：`THREADS_ACCESS_TOKEN`（官方 2,200 次/天全网关键词搜+热搜+≥100 粉主页）、`YOUTUBE_API_KEY`（10,000u/天）、`META_GRAPH_ACCESS_TOKEN`（IG Business Discovery + 官方广告库 API）、本机 `zhihu-cli`（5,000 次/日）、本机 `douyin-open-cli`（官方口播文本）；未配置完全静默跳过。
   - **第 3 层 · 一键批量加速层（`social_sba`，唯一 `SOCIALBATCH_API_KEY`）**：
     - 由 [SocialBatchAPI](https://socialbatchapi.com/pricing) 承接免费层触顶的强反爬站内深搜、大批量采集与全量楼中楼；默认 `--tier auto` **优先走免费原生端点，即使填了 Key 也不白扣积分**。
2. **专为 Agent 设计的干净数据与零依赖**：
   - 纯 Python 3.9+ 标准库（`dependencies = []`），干净 UTF-8 文本、确定性指标解析（严格区分 `null` 与 `0`）、统一 UTC 时间、Token 压缩率统计、本地增量游标与 Token 预算聚合。

---

## 快速开始

### 1. 直接运行或本地可编辑安装

```bash
cd yichen-research-skill

# 方式 A：可编辑安装（注册 `yichen-research` 命令）
python3 -m pip install -e .

# 方式 B：免安装直接运行
PYTHONPATH=src python3 -m yichen_research.cli --help
```

### 2. 零密钥立即体验 16 平台免费能力（`$0` 消耗）

```bash
# 查看 16 平台 × Tier-1/2/3 完整功能覆盖矩阵
yichen-research matrix --format markdown

# 查看当前已启用与规划中的信息源
yichen-research providers --offline

# 9 平台零登录实时热榜（$0）
yichen-research hot douyin --board all --limit 20 --format markdown
yichen-research hot xiaohongshu --limit 20 --format markdown
yichen-research hot bilibili --board ranking --limit 20 --format markdown
yichen-research hot zhihu --limit 20 --format markdown
yichen-research hot kuaishou --limit 20 --format markdown

# 零登录单条深读 / 字幕 / 评论 / 主页 / 合集（$0）
yichen-research preview "https://x.com/karpathy/status/2002118205729562949" --format markdown
yichen-research posts "https://www.youtube.com/watch?v=dQw4w9WgXcQ" --include-transcript --tier free --format markdown
yichen-research comments "https://www.bilibili.com/video/BV1xx411c7mD/" --limit 20 --tier free
yichen-research profiles "xiaohongshu:<uid>" --tier free --format markdown
yichen-research collection "reddit:r/MachineLearning" --limit 20 --tier free
yichen-research search --query "linkedin:AI Engineer" --limit 10 --tier free --format markdown

# 批前零成本校验与积分报价
yichen-research quote --action search --target "tiktok:ai agent" --limit 20

# 本地 Token 预算聚合
yichen-research aggregate examples/social_quote_and_clean_demo.json --token-budget 8000
```

### 3. 可选增强：第 2 层官方免费 Key & 第 3 层 `SOCIALBATCH_API_KEY`

- **第 2 层（仍 `$0`）**：见 `.env.example`，按需填入 `THREADS_ACCESS_TOKEN`、`YOUTUBE_API_KEY`、`META_GRAPH_ACCESS_TOKEN` 等官方免费凭证即可自动增强。
- **第 3 层（批量与强反爬一键加速）**：配置 `SOCIALBATCH_API_KEY`（新注册赠 `400` 积分 / `$0.20`，失败条目 `0` 扣费：https://socialbatchapi.com/pricing）。可用 `--tier auto | free | official | sba` 随时控制路由层级。

---

## 运行离线单元测试

所有单元测试均通过注入 Mock HTTP Transport 100% 离线运行，不发外网请求、不消耗任何积分：

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## 开源协议

MIT — 详见 [LICENSE](LICENSE)。由逸尘（`@gengdaJ`）维护。
