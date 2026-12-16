# Yichen Research 0.12.0

- [中文使用说明](README.zh-CN.md)和[英文说明](README.md)提供安装方法、查询示例和费用边界。
- 本版统一 16 个平台与 9 类需求。[社媒层架构约定](docs/architecture.md)定义产品、来源、预算、恢复与逐项交付的边界。
- 搜账号、合集、热榜分别用 `search --search-type accounts`、`collection`、`hot`。旧计划接口未确认交付类型时停止。
- 免费结果先交付，缺失项经授权后依次使用 `--review-gaps`、`--quote-gaps`、`--fill-gaps`。视频转写以显式单条预算和整单上限为准。
- 通过 `matrix` 查看候选路径。平台开放状态与实测交付需分开核对，参考[验证说明](docs/verification.md)。
- 付费查询先核价、确认范围并设置预算。响应中断后沿用原密钥与状态目录查原单，参阅[订单恢复](skills/yichen-research/references/agent-data-spec.md#order-recovery)。
- 修改源码后先运行 `python3 -IB scripts/package_skill.py --sync-skill`，然后运行 `python3 -IB scripts/package_skill.py --check` 和 `python3 -IB scripts/test_offline.py`。
- 本版支持 Python 3.9 及以上。通过 `python3 -IB skills/yichen-research/scripts/run.py --version` 复核内置命令行版本。
