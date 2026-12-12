# yichen-research-skill 0.3.4 · 2026-12-12

- 目标为 16 个社媒平台的公开、官方、本地和付费查询。网页、电商、SEO、独立广告库和学术插件仍是预留项。
- 修复了免费能力表、主页和广告类型、可选字段失败、抖音文案参数、快手合集、TikTok 分页与回复，以及公众号导出桥接。
- 付费 CLI 先查状态与报价，支持单次预算和本地未结批次恢复。已识别批次用 `batch <id> --wait` 或 `batch <id> --offset <next_offset>` 续读。
- 运行 `python3 -IB scripts/test_offline.py` 复验离线回归。0.3.1 新增知乎原始响应、旧格式、限额和路由测试。
- 构建可用 `python3 -IB scripts/package_skill.py work/build-1/yichen-research`，输出目录须为新目录，安装通过统一 Skill 同步器完成。
- 本轮四端入口、公开层 16 平台样本、YouTube 和抖音官方数据、本地 X 与文章归档、64 组付费报价和 5 个付费批次均有验收记录。回执与密钥不入库。
- `yichen-research --tier free doctor --live` 每个平台只抽一项。Reddit 归档偶发超时，索引回退记为部分结果。B 站合集预览不代表完整投稿。
- 知乎 REST 已实取 2 条，按 `Data.Items` 解析。注入 `ZHIHU_OPEN_TOKEN` 后用 `yichen-research --tier official search --query 'zhihu:人工智能' --limit 2` 复验。额度不足或不明时跳过查询，不自动转付费。共享额度存在计数延迟。
- 0.3.2 的广告链接只用数字广告编号。欧盟估计触达单列为 `eu_total_reach`。用官方示例做了离线测试，仍需真实授权后执行 `yichen-research --tier official search --query 'facebook:technology' --search-type ads --region DE --limit 2`。
- Meta 创建向导实测 Threads API 与 Facebook 登录互斥，需分开配置。0.3.3 用真实响应区分广告库拒绝访问（10/2332002）和用户口令失效（190）。只对明确的权限错误判定授权失败，普通接口异常仍保留未知状态。
- 0.3.4 修复 Threads 热榜的 country_code、trends、trend_id 和描述。注入 THREADS_ACCESS_TOKEN 后运行 `yichen-research --tier official hot threads --region TW --limit 2`，BR、JP、TW、US、VN 已有真样本。
- `yichen-research --tier official doctor --live` 分列 Threads 三项。已读到本人帖子和 @threads 主页，未证明全站权限。Reddit 官方客户端已清空。Meta 广告库仍须完成身份与所在地验证。
- 使用 `yichen-research matrix --live` 比较付费可用操作。不要为了回归重投已结算任务。详见 `README.zh-CN.md`、`skills/yichen-research/SKILL.md`。
