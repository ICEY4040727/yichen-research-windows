# Yichen Research（Windows 本地化分支）

## 分支补丁（2026-12-18，基于上游 0.16.0）

- 独立复制自 `mcncarl/yichen-research-skill` 0.16.0（`e50619e`），不再跟踪上游远程。
- Windows：`trusted_tool_path` 跳过 POSIX 权限位检查；`resolve_binary` / `configured_tool` 支持 npm 生成的 `.cmd` / `.bat` 包装；`default_cmd_runner` 使用 UTF-8 解码输出并传递 `USERPROFILE` / `HOMEDRIVE` / `HOMEPATH`。
- 知乎官方通道：兼容 NNNNzs/zhihu-cli 的 `search -q <query> --limit N` 与 `{"ok": true, "data": [...]}` 返回格式，过滤模块卡、去除 `<em>` 并保留原契约回退。
- 新增 `tests/test_local_patches.py`。

---

# Yichen Research 0.16.0

## What changed

- Start with a local CSV or a live, keyless TikTok comment sample. When X keyword search is restricted, use an offline search plan or provide a public post link.
- Account search, collections and trends now have consistent guidance across the Skill and CLI. Use `matrix --live --rates` for current availability and pricing. A listed route can still return an incomplete result.
- Open-ended transcript quotes stop at `needs_transcript_budget`. Enter the per-video total explicitly and reuse the original free review for a fresh quote. Confirm the entire order separately. Existing prices are unchanged.
- **TinyFish callers must opt in again.** A key alone cannot authorize wallet charges. Explicitly select the source and add `--accept-tinyfish-charges` only with approval. URL fetching remains separate. Unknown external costs are labeled.
- Spell out long options in the `search` subcommand. Abbreviations are disabled to prevent accidental consent.
- Release checks now compare the standalone bundle against anonymous live quotes and the nine product categories. See the [security notes and pending external review](SECURITY.md).

## 中文说明

新增免密钥的真实评论示例和 X 搜索受限指引。搜账号、合集、热榜先按平台核实可用性。文字稿可以复用原缺口清单补填单条预算，重新询价并单独确认整单。TinyFish 可能单独扣费，使用前须明确同意，读取链接还要另行授权。`search` 子命令须使用完整的长参数名。官网价格保持不变。

## Installation

```sh
npx skills add mcncarl/yichen-research-skill
```

After installation, ask your agent to run the bundled `scripts/run.py --version` and verify 0.16.0. See the [English](README.md) and [Chinese](README.zh-CN.md) guides.
