# yichen-research-skill

[English README](README.md)

面向 AI Agent（Claude Code、Codex、Cursor、Antigravity 及自研 Agent）的**可插拔多信息源研究 Skill 与零依赖 Python CLI**。

**当前状态**：已完成三层可插拔框架，**社媒信息源层**（`social` -> `social_sba`，基于 [SocialBatchAPI](https://socialbatchapi.com/pricing)）已接入可用；后续信息源（`web`、`ecommerce`、`seo`、`ad_library`、`academic` 等）可直接按接口在 `src/yichen_research/providers/` 下扩展，无需改动核心清洗、状态游标与调研 Recipe。

> 由逸尘（`@gengdaJ`）设计并维护，采用 MIT 协议。

---

## 核心特性

1. **三层可插拔架构**：
   - `core/`：统一 `ResearchProvider` 抽象接口、`ResearchEnvelope` 数据信封（`v1.0.0`）、确定性数据清洗引擎、本地增量游标和 Token 预算聚合器。
   - `providers/`：按信息源领域解耦的适配器目录（当前已接入 `providers/social_sba/`，内置 `providers/_template/` 供未来数据源快速扩展）。
   - `recipes/` 与 `skills/yichen-research/`：跨客户端通用的 Agent Skill 清单与实战调研工作流。
2. **专为 Agent 设计的干净数据**：
   - **干净 UTF-8 文本**：剥离零宽字符、双向控制符、BOM、Tag 块与多余控制字符，压缩空白噪音。
   - **确定性指标解析**：自动把 `"1.2万"`、`"3.4K+"`、`"2.1M"` 等本地化简写转为整数，并在 `approx_metrics` 中显式标记近似值。
   - **严格区分 `null` 与 `0`**：缺失或不可解析的指标保持 `null` 并写入 `missing_fields`，绝不静默伪造成 `0`。
   - **统一 UTC 时间戳**：全平台统一转为 ISO-8601 UTC 格式。
   - **上下文 Token 减负**：每个结果自带 `hygiene` 压缩率统计，支持 `--format markdown` 紧凑输出与本地 `aggregate` 按 Token 预算裁剪汇总。
3. **零密钥体验 & 零成本报价**：
   - 不填 API Key 即可查询实时平台列表（`providers` / `pricing` / `status`）、做零成本批前报价与 URL 校验（`quote`），并用 `preview` 对单条公开 X / YouTube 链接体验清洗链路。
   - 平台清单从线上 `/v1/pricing` 动态发现：后续 SocialBatchAPI 扩充平台数量与调整积分价格时，Skill 零代码自动同步。
4. **零第三方运行时依赖**：
   - 纯 Python 3.9+ 标准库实现（`dependencies = []`）。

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

### 2. 零密钥立即体验（`$0` 消耗）

```bash
# 查看当前已启用和规划中的信息源
yichen-research providers

# 查询线上平台健康状态与公开积分定价
yichen-research status
yichen-research pricing

# 单条公开链接零密钥预览（X / YouTube）
yichen-research preview "https://www.youtube.com/watch?v=dQw4w9WgXcQ" --format markdown

# 批前零成本校验与积分报价
yichen-research quote --action post --target "https://www.youtube.com/watch?v=dQw4w9WgXcQ" --include-transcript
yichen-research quote --action search --target "tiktok:ai agent" --limit 20

# 使用内置示例体验本地 Token 预算聚合
yichen-research aggregate examples/social_quote_and_clean_demo.json --token-budget 8000
```

### 3. 配置 `SOCIALBATCH_API_KEY` 开启多平台批量社媒调研

SocialBatchAPI 提供多平台公开社媒数据获取（覆盖 YouTube、TikTok、Instagram、X、Facebook、小红书、抖音、B站、微博、视频号等，并随线上 `/v1/pricing` 动态扩展），新注册赠送 `400` 积分（`$0.20`），失败条目不扣费（`failed_items_cost_credits = 0`），同时提供 REST API 与 MCP 服务：

- 定价与密钥获取：https://socialbatchapi.com/pricing

```bash
cp .env.example .env
export SOCIALBATCH_API_KEY="your_api_key_here"

# 查询账户余额
yichen-research balance

# 跨平台批量关键词搜索
yichen-research search --query "tiktok:ai agent" --query "x:ai agent" --limit 20 --format markdown

# 批量获取博主主页与近期帖子（附本地增量去重游标）
yichen-research profiles "x:@gengdaJ" --limit 20 --state-file .state.json --stream creators

# 批量获取帖子详情与字幕文本
yichen-research posts "https://www.youtube.com/watch?v=dQw4w9WgXcQ" --include-transcript --format markdown

# 批量获取评论区
yichen-research comments "https://www.youtube.com/watch?v=dQw4w9WgXcQ" --limit 20 --sort popular
```

---

## 扩展未来信息源

后续接入 `web`、`ecommerce`、`seo`、`ad_library`、`academic` 等信息源时：

1. 复制 `src/yichen_research/providers/_template/` 为 `src/yichen_research/providers/<provider_id>/`。
2. 继承 `ResearchProvider` 实现 `capabilities`、`search`、`fetch`（可选 `quote`），使用 `core.normalize` 输出统一 `ResearchEnvelope`。
3. 在 `src/yichen_research/core/registry.py` 中注册即可。

详见 [provider-contract.md](skills/yichen-research/references/provider-contract.md) 与 [agent-data-spec.md](skills/yichen-research/references/agent-data-spec.md)。

---

## 运行离线单元测试

所有单元测试均通过注入 Mock HTTP Transport 100% 离线运行，不消耗任何积分：

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## 开源协议

MIT — 详见 [LICENSE](LICENSE)。由逸尘（`@gengdaJ`）维护。
