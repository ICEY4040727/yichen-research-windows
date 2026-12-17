# Yichen Research 0.16.0

- 文字稿提示 `needs_transcript_budget` 时沿用原清单补填单条预算，重新询价后再确认整单。TinyFish 单次搜索必须另行接受潜在扣费。
- 发布前用 `python3 -IB scripts/check_public_contract.py` 联网核价，只做匿名询价。复审状态见 [安全说明](SECURITY.md)。
- TinySearch 统一支持 16 平台 posts，先筛关键词。TinyFetch 校验同一作品的域名及路径，过滤状态、重复文案和无关页面。回归样本在 tests/golden/tinyfish.json。
- 抖音资料不再提供免费直查。保留匿名 AnySearch。自备密钥的 TinySearch 只查社媒作品，TinyFetch 另须授权，只读本次候选。禁止在商业模式、平台直连或关闭索引时使用。
- 仅发布社媒 Skill 和内置 CLI。免费层不启动浏览器，不提供本地视频帧识别或语音转写。抖音文字稿走已授权的官方来源或经用户确认的付费补查。
- [中文使用说明](README.zh-CN.md)和[英文说明](README.md)提供安装方法、查询示例和费用边界。
- 免费层辅助服务、发送字段与授权方式可运行 `sources` 检查。`--tier free --platform-only` 限定平台直连，客户交付加 `--commercial` 并单独核实使用权。
- 证据导出和补查合并保留用途限制。新增来源时核对目标主机、重定向和贡献归因，运行 `python3 -IB scripts/test_offline.py`。
- 本版统一 16 个平台与 9 类需求。[社媒层架构约定](docs/architecture.md)定义产品、来源、预算、恢复与逐项交付的边界。
- 搜账号、合集、热榜分别用 `search --search-type accounts`、`collection`、`hot`。旧计划接口未确认交付类型时停止。
- 免费结果先交付，缺失项经授权后依次使用 `--review-gaps`、`--quote-gaps`、`--fill-gaps`。视频转写以显式单条预算和整单上限为准。
- 通过 `matrix` 查看候选路径。平台开放状态与实测交付需分开核对，参考[验证说明](docs/verification.md)。
- 付费查询先核价、确认范围并设置预算。响应中断后沿用原密钥与状态目录查原单，参阅[订单恢复](skills/yichen-research/references/agent-data-spec.md#order-recovery)。
- 修改源码后先运行 `python3 -IB scripts/package_skill.py --sync-skill`，然后运行 `python3 -IB scripts/package_skill.py --check` 和 `python3 -IB scripts/test_offline.py`。
- 本版支持 Python 3.9 及以上。通过 `python3 -IB skills/yichen-research/scripts/run.py --version` 复核内置命令行版本。
