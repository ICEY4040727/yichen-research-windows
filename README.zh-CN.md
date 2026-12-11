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
     - 含 **免钥匙跨站找链接双通道 + 镜像自动熔断 + 反爬礼貌限速**：对小红书、知乎、公众号、抖音、快手、IG、FB、Threads 等封闭站内搜的平台，自动通过纯标准库免钥匙双引擎（`Exa Free MCP` + `You.com Free MCP`）定向发现真实内容深链接，并严格过滤登录页与跨站噪音；社区镜像（Nitter / NewsNow / TopHub）故障自动熔断切换；领英与知乎自带防封号限速器；
     - 含 **全平台免登单链深读、无水印媒体/实况/纯音轨、原生字幕、直播流与社区动态**（小红书无水印原图+实况 LivePhoto+视频直链+内嵌字幕；B站 CC 字幕 JSON+去 PCDN 纯音轨/视频流+空间投稿枚举；微博高清视频+九宫格原图+实况；公众号正文原图+语音条 MP3 直链+内嵌视频号卡片；知乎日报全文与长短评+联想词；快手 4 档蓝光直播流；YouTube 100 点高能进度条峰值+频道社区图文动态；TikTok 达人全集枚举；领英免登公司词库；FB 公开活动页与广告库视频；Threads 语音帖原生转写稿）。
   - **第 2 层 · 6 把官方免费合规钥匙（`social_official`，`$0` / 零封号风险，可选开关）**：
     - 检测到环境变量或官方 CLI 自动启用：`THREADS_ACCESS_TOKEN`（官方 2,200 次/天全网关键词搜+热搜+≥100 粉主页）、`YOUTUBE_API_KEY`（10,000u/天）、`REDDIT_CLIENT_ID` + `REDDIT_CLIENT_SECRET`（100 QPM 全站实时搜+热门榜+评论树，可商用）、`META_GRAPH_ACCESS_TOKEN`（IG Business Discovery + 官方广告库 API）、本机 `zhihu-cli`（5,000 次/日）、本机 `douyin-open-cli`（官方口播文本）；未配置完全静默跳过。
   - **可选自用版私有扩展桥接（`social_local`，与公开引流版共用同一底座，零私有凭证入库）**：
     - 公开分发默认静默关闭；自用开启 `YICHEN_ENABLE_LOCAL_EXT=1`（或单次传 `--tier local`）即可自动桥接本机已装的 `xreach`（X 全量搜与时间线）、`WEWE_RSS_BASE_URL`（公众号订阅源）与 `YICHEN_SPH_EXTRACTOR_CMD`（纯网页接口提取视频号 1080p 原片，绝不碰微信桌面客户端），失效自动无感退回免费层。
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
# 一键中文体检（看免登录工具、6 把官方免费钥匙、自用私有扩展与实时联网探活）
yichen-research doctor --live --format markdown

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
yichen-research collection "zhihu:daily" --limit 10 --tier free --format markdown
yichen-research collection "youtube:@3blue1brown" --feed-kind posts --limit 5 --tier free --format markdown
yichen-research search --query "xiaohongshu:东京攻略" --query "wechat:AI Agent" --limit 5 --tier free --format markdown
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
