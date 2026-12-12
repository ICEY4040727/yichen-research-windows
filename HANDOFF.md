# yichen-research-skill 0.4.1 · 2026-12-12

- 先看 `README.zh-CN.md` 和 `skills/yichen-research/references/access-guide.md`。社媒覆盖 16 个平台，其他独立插件仍为预留。
- `yichen-research setup meta --format markdown` 列广告和专业账户的不同要求。换平台名可单查，省略则列全部。静态说明不读取密钥。
- 修改配置说明时编辑 `src/yichen_research/core/access.py`。按 provider-contract.md 重新生成 access-guide.md，两者需逐字一致。
- `yichen-research --tier free doctor --live` 各平台抽测一项。部分、失败或只有索引时退出码为 2。96 项声明含重复预览，不能据此宣称全量成功。
- 本轮候选版本含复测的 80 个独立操作有 79 项曾取到数据，含 13 项仅索引。抖音匿名单条仍受限，未计入已授权的官方文案。
- 关键词索引按可见文字排序。query_match_unconfirmed 表示本组均待核。没有看到原词不代表平台不存在相关内容。限流后避免反复请求。
- 0.4.1 对小红书公开分享核对目标编号与正文或媒体。仅有裸链接时提示 fresh_share_required。X 搜索镜像和 LinkedIn 搜索或补读遇 429 时，在同一进程内暂停相关请求 15 分钟。异进程不共享冷却。
- 同帖的 Facebook 公开评论复测曾从 4 条变为空，页面缺少评论数据。Reddit 社区与 LinkedIn 职位都曾回退为索引。上面的 79 项是多轮样本覆盖，不能视为单轮可用率。
- 视频号支持新旧分享响应，TikTok 支持嵌套用户。快手可从同一作者的作品链接取作者卡。Reddit 归档仅限非商业，精确回退标为部分结果。
- 修正榜单热度与播放量混算、社交计数、错配链接、评论类型和主页条数。X 转发返回原帖时单列来源。24 小时榜和同名备用榜须检查更新时间。
- Meta 广告库需核验真实身份与所在地。无真实所在地选项时暂停。10/2332002 表示权限不足。普通在投广告优先查公开网页。
- 官方层上轮曾取到 YouTube、抖音、知乎和 Threads 样本。Threads 搜索和主页需分别核实审核范围。Reddit 官方客户端已清空。无须为例行调研重新注册。
- 需要官方层时用密钥管理器注入说明列出的变量。知乎直连先检查日额度，不足或不明即跳过。授权和额度不以工具存在为准。
- 仅允许免费时显式使用 `--tier free`。配置付费密钥后 auto 可能提交任务。报价、单次上限和未结批次恢复见 README。不要为复验重投已结算任务。
- 回归用 `python3 -IB scripts/test_offline.py`，当前 214 项通过，测试解释器联网尝试为零。用 `python3 -IB scripts/package_skill.py work/build-1/yichen-research` 输出到新目录。
- 统一同步器安装四端。发布后从私有 main 回读重建，比对四端命令、文件清单和哈希。实测记录只保存在工作目录。
