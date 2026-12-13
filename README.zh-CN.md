# yichen-research-skill

[English](README.md) · [Skill 使用说明](skills/yichen-research/SKILL.md) · [输出字段](skills/yichen-research/references/agent-data-spec.md)

面向社媒调研的 Python 3.9+ 命令行工具。核心只使用标准库。部分采集方式需要本地 `yt-dlp`、平台 API 或已授权的官方 CLI。平台包括 `bilibili`、`weibo`、`wechat`、`zhihu`、`douyin`、`xiaohongshu`（含 RedNote）、`wechat_channels`、`kuaishou`、`youtube`、`reddit`、`x`、`tiktok`、`linkedin`、`instagram`、`facebook`、`threads`。

## 构建和验证

在仓库根目录运行。构建脚本要求使用一个尚不存在的输出目录，打包范围只含运行代码、Skill、参考文档和许可。可把构建目录交给统一的 Skill 同步工具。单独使用命令行时，可用 `python3 -m pip install -e .`，也可以始终通过 `scripts/run.py` 启动。

```sh
python3 -IB skills/yichen-research/scripts/run.py matrix
python3 -IB scripts/test_offline.py
python3 -IB scripts/package_skill.py work/build-1/yichen-research
python3 -IB work/build-1/yichen-research/scripts/run.py --version
```

## 先查所需配置

打开[16 个社媒平台的来源和配置指南](skills/yichen-research/references/access-guide.md)，或按平台查入口。每个平台都有公开来源、受限操作、示例和缺少授权时的处理方式。具备官方通道的平台另列账号条件、变量名、权限和复验命令。

```sh
yichen-research setup --format markdown
yichen-research setup meta --format markdown
yichen-research setup 视频号 --format markdown
yichen-research doctor --format markdown
```

`setup` 只生成静态说明，不联网或加载本地凭据。`doctor` 检查本机是否已配置，缺项只显示名字。需要联网复验时指定层级。公开层抽测共 16 项。失败、部分返回或只有索引时，体检退出码为 2。请查看每个平台的操作、可用条数和限制。详细规则见[输出字段](skills/yichen-research/references/agent-data-spec.md)。

## 不使用付费服务的查询

```sh
yichen-research --version
yichen-research matrix --format markdown
yichen-research --tier free doctor --live --format markdown
yichen-research --tier free hot bilibili --limit 10
yichen-research --tier free profiles youtube:@3blue1brown --no-posts
yichen-research --tier free posts 'https://youtu.be/dQw4w9WgXcQ' --include-transcript
yichen-research --tier free collection zhihu:daily --limit 5
yichen-research --tier free search --query 'xiaohongshu:旅行攻略' --read-limit 2 --limit 5
yichen-research --tier free search --query 'wechat_channels:腾讯' --read-limit 2 --limit 3
```

视频号 `share_metadata` 是分享资料。快手可在 `profiles` 后使用公开短视频链接并加 `--no-posts` 读取该作品的作者卡片。遇到小红书 `fresh_share_required` 时需新的公开分享链接。抖音分享页不可用时，播放器可能只返回标题。公开作者资料需要完整主页网址或 sec_uid。热度与播放量、反应与点赞、主页总量与单篇指标分别统计。

`matrix` 区分公开原生、公开受限、官方授权和付费操作。`doctor` 默认只看配置，`doctor --live` 逐平台抽查一项，并按配置读取官方接口和付费账户。抖音只核实登录状态，需另用有权访问的视频验证文案。免费样本通过仅代表本次操作成功。

- `--tier free` 只走公开渠道。部分搜索会向第三方检索服务发送关键词。每个查询默认尝试补读前两条公开内容，`--read-limit 0` 关闭补读，上限 10。B 站合集预览、微博索引、Reddit 归档及网页摘要不能代表完整历史。B 站、YouTube 和 TikTok 的 `--include-replies` 与顶层评论共用条数上限。
- `--tier official` 只走已授权的平台通道。密钥名见 [.env.example](.env.example)，也可使用已授权的抖音或知乎工具。权限、审核和额度由平台决定。Meta 广告搜索要指定 `--search-type ads` 和适用的 `--region`，普通内容不会被算作广告。
- Threads [热榜](https://developers.facebook.com/documentation/threads/trending-topics)的命令行接受 BR、JP、TW、US（默认）和 VN，实际地区以当前授权为准。例如 `yichen-research --tier official hot threads --region US --limit 2`。联网体检在 `threads_api.operations` 分列热榜、关键词搜索与 @threads 主页。若 technology 查询为空，仅在体检中补测 AI，并保留首个结果。未经相应审核，[关键词搜索](https://developers.facebook.com/documentation/threads/keyword-search)仅限授权者本人帖子，[主页查询](https://developers.facebook.com/documentation/threads/threads-profiles)只支持部分官方账号。
- 通过密钥管理器注入 `ZHIHU_OPEN_TOKEN` 后，可用 `yichen-research --tier official search --query 'zhihu:人工智能' --limit 2` 验证。直连知乎搜索前会查询[每日限免额度](https://developer.zhihu.com/docs?key=quota)。额度不足或无法确认时跳过该次搜索，并阻止该查询自动转付费。同一批次会在本地扣减可用次数。额度在账户内共享，其他进程可能同时消费，平台计数可能延迟。使用独立的知乎 CLI 时，按该工具的规则检查额度。
- `--tier local` 可读取已配置的本地工具或公众号导出。用 `collection wechat:archive` 读文章归档，可用 `YICHEN_WECHAT_ARCHIVE` 指定目录、索引或 JSONL。默认不把本地扩展加入自动模式。私有检索请明确选择本地层，防止失败后把查询发送到外部。

## 0.6.0 的免费入口

16 个社媒平台共声明 82 项独立操作，另有 16 项复用详情的预览。适用范围、来源名、配置与示例见[接入指南](skills/yichen-research/references/access-guide.md)，也可用 `setup 平台名 --format markdown` 离线查询。接口能否取到资料取决于样本、地区和实时额度。

```sh
yichen-research --tier free comments youtube:dQw4w9WgXcQ --include-replies --limit 5
yichen-research --tier free hot weibo --free-source uapi --explain --limit 5
yichen-research --tier free collection bilibili:tags/BV1GJ411x7h7 --limit 3
yichen-research --tier free collection reddit:r/python/rules --explain
```

- `--free-source 来源名` 指定一条路径，便于确认究竟是哪条路径在工作。核对作者、评论或视频时可能访问多个服务。第三方可能收到公开链接、编号或关键词。
- `apizero-archive` 会向第三方提交公开文章链接，只有明确点名才会归档。自动回退只允许对干净的公众号文章短路径做正文提取，拒绝转交查询参数。
- `--browser-read` 和 `--free-source ego` 需要可用的 ego-flow，会使用浏览器上下文。只在允许的公开链接上启用。默认关闭。遇到登录提示或验证页立即停用该路径。
- `extra.public_source` 说明补充来源。`title` 只有标题，`embed_link` 只验证嵌卡指向，`archive_only` 是历史样本提示。关键词核实要按条查看 `query_match` 与 `match_fields`。

## 搜索中断时怎样补查

显式指定 `--tier free`。加 `--explain` 可见本次尝试、结果条数和剩余等待时间。公开搜索先尝试适用的原生来源和索引。Reddit 可用社区或关键词 RSS，微博可核对照片墙原帖，快手可筛选精选和发现页，TikTok 可匹配完整标签。查看每条 `extra.content_scope`，区分局部样本、标题、正文和作者资料。趋势、建议和视频号内嵌卡片只列在 `leads`，不计入结果条数。

```sh
yichen-research --tier free search --query 'tiktok:OpenAI' --no-primary-index --explain
yichen-research --tier free collection reddit:r/MachineLearning --no-index --explain
yichen-research --tier free search --query 'zhihu:人工智能' --within collection:zhihu:daily
yichen-research --tier free search --query 'weibo:央视新闻' --search-type user --plan
printf '%s\n' '{"platform":"weibo","mode":"user","query":"央视新闻","results":[{"url":"https://weibo.com/cctvxinwen","title":"央视新闻"}]}' | yichen-research --tier free search --query 'weibo:央视新闻' --search-type user --candidates - --read-limit 0
```

- `--no-primary-index` 停用 Exa 和 You.com，保留 [AnySearch 免密钥入口](https://www.anysearch.com/docs/usage-and-rate-limits)。仅用匿名额度，不发送账户密钥。遇到 402 等待每日重置。要关闭三家索引，用 `--no-index`。平台和公开 RSS 仍可能接收关键词。需要限定检索词只在本地匹配时，提供一至三个 `--within` 目标。支持 `post:`、`profile:`、`collection:`。视频号用 `article:` 加公开文章链接。
- LinkedIn 默认检索职位。查公开动态和文章用 `yichen-research --tier free search --query 'linkedin:OpenAI' --search-type posts --read-limit 1 --explain`。生成检索计划和导入候选时都要保留 `--search-type posts`。只有职位能限定工作地点。
- B 站和 YouTube 从候选链接补读视频简介时校验视频编号。结果中的 `video_description` 是简介。需要字幕时直接查作品并加 `--include-transcript`。X 的转发若只读到原帖，互动指标归原帖，另保留 `source_post_url`。
- `--plan` 离线生成检索式。可把独立工具查到的公开网址、标题和摘要填进 `input.results`。仅传 `input` 对象，用 `--candidates 文件名` 或 `--candidates -` 导入，保持平台、模式和关键词一致。上例只在本地筛选。把补读上限改为 1 即可尝试核对主页。工具不会自动调用需要密钥的导出服务。
- 限流按来源跨进程生效。有 `Retry-After` 时遵守该时间，缺省 15 分钟。免费读取跳过工作目录的 `.env`。默认状态文件在 `~/.cache/yichen-research/free-v1/recovery.sqlite3`，可在进程环境设置 `YICHEN_RESEARCH_STATE_DIR` 指定上级目录。
- 历史链接默认关闭。成功和故障两次查询都要加 `--cache-hours 6` 才能使用过去六小时的合格链接。可设 1 至 168 小时。仅存查询摘要值、时间和公开链接。链接本身可能透露兴趣。标有 `historical_link` 的结果只供复核，不能当作实时数据。详见[输入和返回字段](skills/yichen-research/references/agent-data-spec.md#public-recovery)。

## Meta 广告资料库

查美国等市场当前在投的商业广告，网络可达时优先用[广告资料库网页版](https://www.facebook.com/ads/library/)。[官方 API](https://www.facebook.com/ads/library/api/)覆盖近七年全球社会议题、选举与政治广告，以及近一年在英国或欧盟投放的各类广告。美国普通商业广告可能查不全。免费层的普通帖子搜索不能当作广告检索。

API 要求核实身份和所在地。2026 年 12 月 12 日实测的一个注册流程没有中国大陆选项。若本人常住中国大陆且当前页面无法如实选择，请暂停申请。美国手机号和双重验证不能代替住址核实。`--region` 只筛选广告触达地。错误 `10/2332002` 表示权限不足，单凭它无法判断是否与地区有关。详见[核验与错误说明](skills/yichen-research/references/agent-data-spec.md#meta-ad-library)。

## 费用和断点恢复

默认 `--tier auto` 会按能力尝试公开与官方渠道。设置 `SOCIALBATCH_API_KEY` 后，部分失败或不支持的目标可能自动提交到付费服务。需要禁止付费时指定上面的单一层级。请在可信目录运行，优先通过密钥管理器注入变量，当前目录的 `.env` 可补充缺失项。

以下命令会向 [SocialBatchAPI](https://socialbatchapi.com/pricing) 查询状态或发送目标询价，不会提交作业。

```sh
yichen-research matrix --live
yichen-research quote --action search --target 'youtube:3blue1brown' --limit 2
yichen-research quote --action post --target 'https://youtu.be/dQw4w9WgXcQ' --include-transcript
```

- 先检查无效项、估算下限、预留和字幕附加费用。无原生字幕时，识别语音可能按分钟计费。免费账户的上限仅适用于该服务对应账户档位。分页以实际报价为准。
- 明确同意消费后，才执行类似 `yichen-research --tier sba search --query 'youtube:3blue1brown' --limit 2 --max-credits 5 --no-wait` 的命令。提交前会再检查服务状态与报价。`--max-credits` 是每次调用的本地预算检查，无法估算上限时拒绝提交。最终费用以服务端结算为准。
- 收到批次号后，用 `batch <id> --wait` 查询。翻页中断时保留已有数据，按 `batch <id> --offset <next_offset>` 续读。重查同一批的总费用只计算一次。混合请求需同时保存首次返回的免费结果。
- 命令行在 `.research-state/` 记录未完成请求的指纹、操作编号和批次号。可设 `YICHEN_RESEARCH_STATE_DIR` 跨目录共用。保持相同账户、请求内容和幂等键，未结批次会复用原编号。提交状态不明且缺批次号时请先对账。已结算的同参数调用可以开启新任务。
- 结果请检查 `status`、`warnings`、`errors` 和 `extra.content_scope`。`pending` 与 `unknown` 均不能按零费用处理。长结果保存为 JSON 后可用 `aggregate` 汇总。

[MIT License](LICENSE)
