"""Static setup data. No provider initialization, account reads or network calls."""
from __future__ import annotations

from typing import Any, Dict, List

from .products import PRODUCTS
from .matrix import channel_markers
from ..providers.social_free.catalog import (
    ALL_SOCIAL_PLATFORMS, PLATFORM_DISPLAY_NAMES, PLATFORM_FUNCTION_MATRIX, normalize_platform,
)


# Named sources, the most important boundary, and a runnable zero-key example.
_PUBLIC = {
    "bilibili": (
        "站内视频和用户搜索、热门视频、热词、作者名片、分集、投稿与回复。热词可回退 NewsNow。",
        "查作品用 BV 号或详情链接。导入链接补读时核对 BV 或 AV 号，video_description 为视频简介。查完整合集要提供具体合集链接。仅给作者 ID 可能只得到预览。"
        "热门视频用 --board popular，排行用 ranking，热词用 hotword。热词编号不代表播放量。",
        "hot bilibili --board popular --limit 3"),
    "weibo": (
        "微博热搜、社会榜、移动检索、公开主页、照片墙、长文、评论与网页索引。综合榜可回退 NewsNow、TopHub。",
        "作者照片墙需要数字 UID。先从照片墙取去重后的编号，最多补读五条并核对作者。photo_posts 只含带图作品，缺失时可能只有索引。"
        "可用 profiles weibo:@个性域名 --no-posts 核对账号。按昵称查用户时先尝试精确匹配，核对名称和 UID，失败后再查索引。exact_user_only 仅覆盖单个账号，verified_profile 表示已核对公开主页。--read-limit 0 关闭昵称回读。"
        "社会榜用 --board social，主站需要登录时只尝试同名的 TopHub 社会榜。"
        "要看综合榜请另查 --board all。主页没有公开作品时可用 --no-posts 只取资料。",
        "hot weibo --limit 3"),
    "wechat": (
        "公众号公开文章、相册、文章索引、qnmlgb 精选和 TopHub 备用榜。",
        "详情使用 mp.weixin.qq.com/s/ 或带齐标识的 /s? 链接。相册需保留 __biz 和 album_id。公开索引受限时可匹配精选标题，或用 --within collection:相册链接 指定范围。"
        "失效、受限文章或验证码页不能算作正文。本地导出可用 --tier local 和 YICHEN_WECHAT_ARCHIVE。",
        "search --query 'wechat:人工智能' --limit 3 --read-limit 2"),
    "zhihu": (
        "站内热榜、搜索建议、用户、想法、专栏、知乎日报及网页索引。综合榜可回退 NewsNow、TopHub。",
        "--board search 查热搜。主站文章有时返回 403。免费评论限知乎日报。"
        "可用 --within collection:zhihu:daily 搜索当前日报条目。搜索建议只计入 leads。"
        "如需检索原文，检查每条 extra.content_scope 和正文，公开建议与索引均不能证明全文可读。",
        "collection zhihu:daily --limit 3"),
    "douyin": (
        "站内热榜、网页索引、yt-dlp 和公开分享页。综合榜异常时依次尝试抖音轻量总榜、NewsNow、TopHub。",
        "实时榜支持 all、ent、social、challenge、seeding、city 六种 --board，city 当前固定北京。"
        "轻量总榜要求有效更新时间且不超过 24 小时，时间见 chart_updated_at。专题榜失败不切总榜。"
        "单条用作品 ID 或公开链接。详情可能只有空页面。只有作品 ID 匹配且有内容才保留分享资料。"
        "浏览器能播放也可能无法匿名取数。未获授权时可保留搜索线索并说明缺少详情。",
        "hot douyin --board all --limit 3"),
    "xiaohongshu": (
        "小红书移动公开页、RedNote 频道、趋势与用户页、网页索引。两域名合为一个平台。",
        "详情需要最新分享链接中的有效 xsec_token。可从公开频道取链接，勿猜测或记录参数。"
        "缺少参数会提示 fresh_share_required。share_unavailable 表示本次分享不可用。"
        "编号冲突或没有可读内容时返回 public_parse_failed。只用免费来源时请指定 --tier free。"
        "用 --search-type topic 先匹配当前趋势，trend_match 只代表榜内命中。主页笔记缺编号时跳过并标明缺口。"
        "索引失效时可从公开推荐流筛选标题和文案。仅有搜索摘要不能证明正文、评论或互动量。",
        "collection xiaohongshu:homefeed_recommend --limit 3"),
    "wechat_channels": (
        "视频号分享页面索引、匿名分享预览接口和公开文章中的内嵌卡片。",
        "用 weixin.qq.com/sph/ 后接分享码，或 channels.weixin.qq.com/finder-preview/pages/sph?id=分享码。"
        "share_metadata 表示分享描述、作者和可见计数。原视频、字幕和完整评论没有保证。"
        "链接过期时需重新取得可公开访问的分享链接。用 --within article:公众号文章网址 按昵称和描述匹配嵌卡。embedded_card 仅列在 leads，链接指向文章，不能证明视频可播放或已查全站。",
        "search --query 'wechat_channels:腾讯' --read-limit 2 --limit 3"),
    "kuaishou": (
        "GraphQL 热榜、精选与发现页、快手公开短视频、作品作者卡片、公开直播页与网页索引。",
        "合集支持 kuaishou:brilliant 和 kuaishou:discover。精选不可用时可退至发现页，标记 discovery_feed_only。索引失效时只在这些公开文案里找原词。查资料可在 profiles 后放公开短视频链接并加 --no-posts，"
        "post_author 仅代表该作品署名和公开计数。作者 ID 或主页链接只查匹配的直播页或当前推荐作者。"
        "featured_author 不证明正在直播。缺卡片时不推断作者不存在。",
        "collection kuaishou:brilliant --limit 3"),
    "youtube": (
        "yt-dlp、频道与播放列表 Atom、视频页、字幕、社区、oEmbed、Return YouTube Dislike 辅助统计和网页索引。",
        "安装可在 PATH 找到的 yt-dlp 可提高搜索和详情覆盖。频道用 @名称或 UC 标识。补读会核对视频 ID，video_description 只表示简介。"
        "部分频道无短视频或直播订阅源。字幕须由平台公开。免费评论依赖可用的 yt-dlp。热榜请单独配置官方通道。",
        "profiles youtube:@3blue1brown --no-posts"),
    "reddit": (
        "Arctic Shift 帖子、社区、用户摘要、前缀搜索及评论树，另有 Redlib 公开 RSS、oEmbed 和网页索引。",
        "免费结果限非商业用途。归档可能延迟或超时。用户用 u/名称，社区用 r/名称。普通关键词可走公开 RSS 并核对标题，社区回退只保留指定版块。feed_identity 仅验证用户名，缺少档案和历史数据。"
        "查资料要求用户名精确匹配。exact_user_only 表示仅取到同名用户。oEmbed 只给摘要。商业用途需另外核实许可。",
        "collection reddit:r/MachineLearning --limit 2"),
    "x": (
        "Nitter RSS、FxTwitter、X oEmbed、VxTwitter、Trends24、列表 Syndication 与公开网页索引。",
        "部分镜像会失效或转到不受信任域名。用原始 status 链接核实。列表须用 /i/lists/ 链接。"
        "搜索镜像遇到 429 时，按该镜像返回的等待时间跨进程暂停，未指定时默认 15 分钟。可改用已知帖子链接。"
        "repost_original 的互动量属于原帖，source_post_url 保留转发链接。评论请用原帖网址查询。oEmbed 只给摘要。"
        "主页近期作品和对话可能不全。主页两个入口都返回 404 时，尝试用至少两条媒体帖核对同一公开账号。"
        "post_author 只提供多帖一致的作者资料，corroborating_posts 标注核对帖数。遇到限流、访问限制或归属冲突即停。",
        "hot x --limit 3"),
    "tiktok": (
        "公开页面和评论、TikWM 用户与话题搜索、热榜及备选详情评论、yt-dlp 作品列表、网页索引。",
        "搜人用 --search-type user，搜话题用 topic。单一标签词可按同名话题编号取作品，逐条检查文案中的完整标签。topic_posts 不覆盖未打标签的内容。合集与主页近期作品需要可用的 yt-dlp。"
        "评论用 --include-replies 时父评论和回复共用 --limit。站点可能按地区限制内容。",
        "search --query 'tiktok:tiktok' --search-type user --limit 3"),
    "linkedin": (
        "公开职位检索与详情、公司联想、动态与文章检索、职位和个人索引、动态与公司页 JSON-LD、精选评论。",
        "默认搜索职位，可加 --location。公司用 --search-type company，个人用 user。免费层搜索公开动态与文章用 --search-type posts，不能加工作地点。"
        "评论须给公开动态链接。职位不支持评论。主页返回一份资料，--limit 单独限制附带动态。"
        "搜索或补读遇到 429 时，跨进程暂停相关请求，优先遵守 Retry-After，无有效提示时默认 15 分钟。"
        "索引可能仍有结果。限定工作地点时不改查其他地区。",
        "search --query 'linkedin:OpenAI' --search-type company --limit 2"),
    "instagram": (
        "公开主页、贴文、Reels、可见评论、页面摘要和网页索引。部分媒体可用 yt-dlp 辅助。",
        "用公开主页或 /p/、/reel/ 链接。登录要求、私密账号或地区限制会影响详情与评论。"
        "普通检索只提供内容线索。广告与专业账户资料需要分别核对访问条件。",
        "profiles instagram:instagram --no-posts"),
    "facebook": (
        "公开主页、帖子、可见评论、活动、网页索引和单条公开广告链接。部分视频可用 yt-dlp 辅助。",
        "帖子和主页须使用相应公开链接。公开页面不一定包含评论数据。返回空列表不能证明没有评论。"
        "已知广告链接需包含唯一数字 id，安装 yt-dlp 后用 posts 加 --include-media 尝试读取。"
        "不可用时不返回普通帖子。免费检索不验证广告投放。"
        "查当前在投素材，可先打开能访问的广告资料库网页。",
        "profiles https://www.facebook.com/facebook/ --no-posts"),
    "threads": (
        "Mastodon 联邦资料和时间线、Threads 公开帖子和页面回复、网页索引。",
        "公开资料依赖联邦共享和页面可见性。联邦时间线并不覆盖全部历史，合集只列作品。"
        "回复取自同帖公开回复。官方关键词、主页和热榜分别检查权限。",
        "collection threads:@mosseri --limit 2"),
}


# Exact selectors and scoped public data. Kept with setup so installed clients
# can explain operational limits without any credentials or network probes.
_SUPPLEMENT = {
    "bilibili": (
        "详情可选 bili-basic 或 uapi。综合榜可选 uapi 或 apizero。--board precious 是精选。"
        "作者可用 uapi 补资料或投稿，uapi-live 查直播间资料。用 profiles bilibili:room/房间号 或 live/UID 查站内直播。"
        "合集可用 season/番剧号、season-rank/类型号、tags/BV号、related/BV号 和 favorites/公开收藏夹编号。收藏夹只取首页可用视频，作者字段属于原视频。评论加 --include-replies 可补楼中楼。"
        "显式选 bili-suggest 时返回建议列表，不能当作作品。",
        "posts bilibili:BV1GJ411x7h7 --free-source bili-basic"),
    "weibo": ("综合热搜可选 uapi、apizero。搜人可用 wikidata 找候选，再核对主页。"
              "仅命中用户名或昵称不能证明本人身份。", "hot weibo --free-source uapi --limit 3"),
    "wechat": ("仅将公开的短路径文章链接交给 apizero 提取正文。apizero-archive 会把文章提交给第三方归档，"
               "只在显式指定时运行。两者均拒绝携带查询参数的链接。", ""),
    "zhihu": ("综合榜可选 uapi、apizero。合集支持 daily/年月日（8 位数字，取该日归档）、"
              "related/问题编号（相关问题）。相关问题和热搜词入口可能返回 403，综合榜不能代替它们。"
              "公开专栏、答案和主页可选择 ego 读取可见文字。可用 profiles zhihu:zhihu --no-posts --browser-read。"
              "主页逐项核对名称、简介及指向本人关注列表的计数，缺少的字段留空。普通搜索还可按干净专栏链接补读第三方正文。",
              "collection zhihu:daily/20261212 --limit 3"),
    "douyin": ("profiles 支持公开用户链接或完整 sec_uid，apizero 返回作者资料，不含作品列表。"
               "明确允许浏览器时，可加 --browser-read 在接口不可用时核对同一主页的可见名称与计数。"
               "douyin-player 核对作品编号后返回标题和可用的播放器尺寸。指定视频只核对原作品。"
               "授权浏览器后可用 posts https://www.douyin.com/video/作品编号 --browser-read 核对已加载的视频、时长和尺寸。"
               "已装 Swift 开发工具的 macOS 还会用系统 Vision 在内存中识别可见帧的局部文字。"
               "video_frame_text 是多帧重复的取样，可能有错字，未达到门槛时仅保留可核实的参数或标题。不要作为字幕或完整转写引用。"
               "获授权后，在 posts 或 preview 里同时加 --browser-read --include-transcript，可逐条尝试连续播放 3 至 60 秒的中文公开视频。每条都需要播放时间和本机识别时间。原说明仍单独保留。Apple 芯片 Mac 需 ego-flow、ego-browser、ffmpeg，本机 ~/.local/share/yichen-research/local-whisper/ 下需 env/bin/python（装有 mlx-whisper）及 whisper-large-v3-turbo/（含 config.json、weights.safetensors）。可链接到可信的外接盘目录。不会自动下载模型。video_local_asr 是本地机器稿，有听错或漏词的可能。缺配置或受限时不调用云端转写。"
               "综合榜可选 uapi、xxapi。"
               "--board music-archive 仅为历史音乐样本，不提供当前排名。",
               "hot douyin --free-source xxapi --limit 3"),
    "xiaohongshu": ("普通搜索可由第三方补读不带参数的笔记链接。公开笔记页也可显式选 ego，按页面路径、编号和正文元素核对。"
                    "出现登录或验证要求时停止。此路径不保证任何笔记均可读取。", ""),
    "wechat_channels": ("公开分享预览和文章中的嵌卡均不能替代已失效的原分享。没有合规、免登录的任意用户全站检索保证。", ""),
    "kuaishou": ("综合榜的 uapi 备用结果按短视频链接去重，仅代表该源的榜单。", "hot kuaishou --free-source uapi --limit 3"),
    "youtube": ("频道合集先核对频道编号及订阅项的归属。订阅源暂时不可用时可读同频道的视频页，"
                "channel_videos_only 只包含该页可见视频样本，不代表完整频道或播放列表。"
                "公开评论可选 ytdlp，默认只取主评论。--include-replies 与主评论共用上限，"
                "latest 取最新，默认优先热门。最多尝试 100 条，关闭评论或地区受限时可能为空。",
                "comments youtube:dQw4w9WgXcQ --limit 5 --include-replies"),
    "reddit": ("评论可用 pullpush 或 arctic-id 逐条核对归属，作者可用 arctic-id 查可见归档身份。作者和版块资料可用 pullpush-id 从 PullPush 取得编号后由 Arctic Shift 复核。"
               "版块列表可指定 pullpush。r/版块名 后可接 /rules、/about、/wiki 查归档资料，可能缺失或过时。",
               "collection reddit:r/python/rules --limit 3"),
    "x": ("备用详情和主页用 fx。fx-zh 只在点名时尝试翻译。media/账号 查媒体合集。检索受限时，若关键词符合账号格式，可在同名账号的媒体帖及已核回的帖子中查找正文关键词。覆盖范围仅限该账号。"
          "--board global-links 只提供全球趋势链接，不能解释成指定地区排名。"
          "单条免费 X 内容检索可选 --allow-aihot 作为最后备用，或单独指定 --free-source aihot。AIHOT 仅在个人非商业、公益非商业或组织内部使用时免费。"
          "对外商业服务、客户交付或再分发须先取得书面授权，参见 [AIHOT 使用条款](https://aihot.news/terms)。"
          "它会收到公开关键词，只从最近 7 天的一页 AI 新闻提取 X 链接。逐条按剩余 --read-limit 核验原帖作者、编号和正文关键词，摘要不计入。"
          "不能配合 --no-index、导入、浏览器或历史使用。", "collection x:media/NASA --limit 3"),
    "tiktok": ("详情可用 ytdlp。话题搜索可指定 tikwm-topic 核对同名话题，不能推断视频命中量。",
               "search --query 'tiktok:OpenAI' --search-type topic --free-source tikwm-topic"),
    "linkedin": ("动态可用 linkedin-embed 读取公开嵌入页。搜人可选 wikidata 补线索，"
                 "回读公开 Person 资料时须核对姓名与主页标识，处理同名时请另查本人网站或所属机构。", "search --query 'linkedin:Andrew Ng' --search-type user --free-source wikidata --limit 2"),
    "instagram": ("当关键词也可作用户名时，可在同名公开主页补查正文命中的近期帖子。该样本不代表全站搜索。"
                  "显式选 oembed 可核对嵌卡指向的贴文。仅能验证链接时，不提供正文或互动量。", ""),
    "facebook": ("视频详情可选 ytdlp。oembed 仅检验嵌卡链接。评论必须能归属所查帖子，"
                 "推荐帖的评论会被剔除。public_comment_count_only 表示有评论总数、公开列表没有正文，用 --explain 查 reported_total。"
                 "public_comments_empty 表示该帖公开页明确显示零条且列表为空，无法断言其他访问环境也没有评论。嵌卡不能证明广告投放。", ""),
    "threads": ("索引没有可靠命中时，可把符合格式的检索词发给 Hacker News 的 Algolia 搜索，"
                "只保留回到 Threads 核对过作者、帖号与正文的帖子。用 --no-index 关闭。"
                "公开联邦帖子和回复可选 fediverse。主页、时间线或已知帖可用 carryfeed 补读。"
                "oembed 仅检验嵌卡链接。未开启联邦共享的帖子可能缺失。",
                "collection threads:@mosseri --free-source carryfeed --limit 3"),
}


def _official(operation: str, requirements: List[str], instructions: str, command: str) -> Dict[str, Any]:
    return {"operation": operation, "requirements": requirements, "instructions": instructions,
            "example": "yichen-research --tier official " + command}


def _ads(platform: str) -> Dict[str, Any]:
    return _official("ads", ["META_GRAPH_ACCESS_TOKEN"],
        "查在投广告可先用[广告资料库网页](https://www.facebook.com/ads/library/)。"
        "API 范围包括近七年全球社会议题、选举和政治广告，以及近一年英国或欧盟各类广告。美国普通商业广告可能查不全。\n\n"
        "1. 用 Facebook 账号完成[本人身份和真实所在地核验](https://www.facebook.com/ID)。"
        "如常住中国大陆且核验页没有相应选项，请暂停申请。美国手机号、双重验证或网络出口不能替代真实居住地材料。\n"
        "2. 注册 Meta 开发者账号，在[广告资料库 API](https://business-auth.facebook.com/ads/library/api)"
        "入口创建或选择已获准的应用。通过密钥管理器将该应用的有效用户访问令牌注入 META_GRAPH_ACCESS_TOKEN。\n"
        "3. 用 doctor 核对配置后，再分别测试两个平台。--region 是广告触达国家或地区，示例 DE 表示德国。\n\n"
        "10/2332002 表示权限不足，不能单凭它判断地区资格。190 表示令牌无效或已过期。"
        "没有授权就保留网页核验结论，不把帖子算作广告。",
        f"search --query '{platform}:technology' --search-type ads --region DE --limit 2")


_OFFICIAL = {
    "facebook": [_ads("facebook")],
    "instagram": [_ads("instagram"), _official("profile", ["META_GRAPH_ACCESS_TOKEN", "META_IG_USER_ID"],
        "按 [Business Discovery](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-facebook-login/business-discovery) "
        "配置有权限的专业账户和对应的 Facebook 主页。ID 填调用方 Instagram 专业账户编号，目标为可查的专业账户。"
        "单独查询广告不要求这个编号。",
        "profiles instagram:instagram --no-posts")],
    "youtube": [_official("search / profile / hot / comments", ["YOUTUBE_API_KEY"],
        "在 [Google Cloud 项目](https://developers.google.com/youtube/v3/getting-started)启用 YouTube Data API v3，"
        "限制密钥用途并核对配额。禁评、私密或无权限的视频可能查不到评论。",
        "hot youtube --region US --limit 2")],
    "reddit": [_official("search / profile / hot / comments", ["REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET"],
        "按 [Reddit Data API](https://support.reddithelp.com/hc/en-us/articles/16160319875092-Reddit-Data-API-Wiki)"
        "要求申请并取得可使用 client_credentials 的 OAuth 客户端。另设 REDDIT_USER_AGENT 标明真实应用、版本和联系人。"
        "普通网站登录不能替代客户端。无客户端或审批未通过时不启用官方查询。",
        "hot reddit --board popular --limit 2")],
    "threads": [_official("search / profile / hot", ["THREADS_ACCESS_TOKEN"],
        "为 Threads 应用授权用户令牌和 threads_basic。测试账号须具备相应应用角色。"
        "[关键词检索](https://developers.facebook.com/documentation/threads/keyword-search)需要 threads_keyword_search，"
        "审核前可能只搜到本人帖子。[资料发现](https://developers.facebook.com/documentation/threads/threads-profiles)"
        "需要 threads_profile_discovery，标准访问仅能查部分 Meta 账号。"
        "[热榜](https://developers.facebook.com/documentation/threads/trending-topics)单独检查 Threads Trending Topics 功能。"
        "本工具接受 BR、JP、TW、US、VN，建议先测 US 或 JP。各地区以当前授权实测为准。体检按三项报告，成功一项不能推断全部可用。",
        "hot threads --region US --limit 2")],
    "zhihu": [_official("search", ["ZHIHU_OPEN_TOKEN 或已授权的 zhihu-cli（可用 ZHIHU_CLI 指定路径）"],
        "在[知乎数据开放平台](https://developer.zhihu.com/docs?key=quota)开通搜索并核对每日额度。"
        "直连令牌优先，剩余额度不足或无法确认时跳过搜索。多进程共享额度可能有延迟。独立 CLI 遵循其账户配置。",
        "search --query 'zhihu:人工智能' --limit 2")],
    "douyin": [_official("post / preview", ["已授权的 douyin-open-cli（可用 DOUYIN_OPEN_CLI 指定路径）"],
        "使用[抖音开放平台](https://open.douyin.com/)授权的工具，先核对 douyin-open-cli auth status。"
        "此通道读取有权访问的作品文案。登录有效不能证明能读取任意视频。把示例编号换成获准读取的作品 ID。",
        "posts douyin:1234567890123456789 --include-transcript")],
}


def setup_guide(name: str = "all") -> Dict[str, Any]:
    """List prerequisites without checking or printing the local environment."""
    key = normalize_platform(name)
    if key == "all":
        platforms = ALL_SOCIAL_PLATFORMS
    elif key == "meta":
        platforms = ("facebook", "instagram")
    elif key in ALL_SOCIAL_PLATFORMS:
        platforms = (key,)
    else:
        raise ValueError("Unknown platform. Run yichen-research setup --format markdown for all supported platforms.")
    data: Dict[str, Any] = {}
    for p in platforms:
        sources, limits, example = _PUBLIC[p]
        data[p] = {
            "name": PLATFORM_DISPLAY_NAMES[p], "sources": sources, "limits": limits,
            "free_actions": PLATFORM_FUNCTION_MATRIX[p]["free"],
            "products": PLATFORM_FUNCTION_MATRIX[p]["products"],
            "native": PLATFORM_FUNCTION_MATRIX[p]["native"],
            "limited": PLATFORM_FUNCTION_MATRIX[p]["limited"],
            "example": "yichen-research --tier free " + example,
            "supplement": _SUPPLEMENT[p][0] + (
                " 可选 Monid CLI，登录后用 --free-source monid 查询，或用 --allow-monid 在公开搜索不足时补查。仅限标价为零的 sft 接口。"
                if p in {"youtube", "tiktok", "reddit"} else ""),
            "supplement_example": "yichen-research --tier free " + _SUPPLEMENT[p][1] if _SUPPLEMENT[p][1] else "",
            "official": _OFFICIAL.get(p, []),
        }
    return {
        "platforms": data,
        "instructions": [
            "每个平台使用相同的九类能力。公为公开，官为官方授权，本为本地，限表示受限，付? 表示待核实付费状态，— 表示没有对应路径。预览属于作品详情。",
            "付费批量支持搜作品、账号资料、账号作品、作品详情、一级评论、文字稿。热榜、搜人和指定合集暂未开放付费批量。星图、巨量算数和蒲公英后台不在范围内。用 matrix --live 和 pricing 查看状态与现价。",
            "列表按每个目标实际交付量向上取整。每 20 条一档时交付 21 条算两档。单次上限按目标算，只有提供续页游标的列表能接着取。公众号留言按篇计。",
            "账号作品已含账号资料。文字稿随作品请求，现成字幕收作品价和字幕加价，音频转写收作品价、适用的媒体费和每开始一分钟的转写费。先看报价，避免另买相同作品。",
            "本页离线生成，只列配置条件。需要 Python 3.9 或更新版本。公开层默认无需账号或 API 密钥。"
            "使用 --tier free 限定公开来源。搜索词可能发给第三方索引，请勿输入私密内容。",
            "加 --explain 查看 attempts 中各条路径的结果。anonymous_index 为免密钥直连的 AnySearch，只用于公开检索词。"
            "用 --no-index 停用 AnySearch、Wikidata 和 Hacker News 的 Algolia 搜索。站内接口、公开 RSS 和第三方平台工具仍可能接收关键词。"
            "只想在已知来源里匹配时可用 --within，私密资料请用本地层。",
            "公开搜索或微博、Reddit 合集可加 --plan 离线生成站点检索式。用可靠公开来源填好 input.results 后，将 input 对象交给 --candidates 文件名。"
            "导入不会重复检索。用 --read-limit 0 可关闭搜索的可选补读。仅在明确需要故障时的历史链接时启用 --cache-hours 1 到 168。",
            "X、Instagram、Facebook、Threads 的内容检索和微博、LinkedIn 的用户检索支持只填 url 的候选。"
            "有补读预算且核对成功后才保留。对同样六类检索，若已开启链接历史，可加 --recheck-cache 在检索故障时重新核对原链接。"
            "历史记录默认关闭。回读会访问公开来源，不更新历史时间。historical_link 只算线索，rechecked_public_links 只代表本次读到的样本。",
            "备用来源在免费层内使用。加 --free-source 来源名 可单独查一条路径。交叉核对时可能访问多个服务。"
            "缺少参数、来源不适用或限流时不会自动换成付费来源。外部服务可能收到公开链接、编号或搜索词。"
            "匿名服务有额度限制，源站拒绝、限额或时效检查未通过时会报告失败。不要提交私密或带授权信息的链接。",
            "ApiZero 匿名额度较小，按各工具公开说明使用。某个域名触发限流后，同域其他操作也可能进入冷却。"
            "用 --explain 检查 attempts 和 retry_after_seconds。公众号正文、转存、抖音作者与部分热榜可能共用该域名。",
            "搜索摘要只能作为线索。未能读到原文时，说明实际取得的是链接、标题还是摘要。",
            "浏览器补读须已安装可用的 ego-flow。仅在允许使用其浏览器上下文时用 --browser-read 或 --free-source ego，"
            "默认不调用。只读指定站点的可见元素，登录提示或验证页不算正文。"
            "可选的 yt-dlp 操作跳过下载，不从浏览器导入登录状态。",
            "用 yichen-research doctor 检查本机配置。用 yichen-research --tier free doctor --live 抽测公开层。"
            "每个平台只抽一项，失败、部分返回或只有索引时退出码为 2。官方联网体检用 yichen-research --tier official doctor --live，可能消耗配额。",
            "通过密钥管理器将下列变量注入运行进程，确认工具可在 PATH 中执行，再用 doctor 看缺项。"
            "请勿把令牌写进命令、报告或仓库。只在具备相应权限和额度时执行官方示例。"
            "没有官方配置小节的平台，当前版本只提供下列公开入口或另行配置的本地、付费能力。",
            "查本地私有数据用 --tier local。默认 --tier auto 先查公开和官方来源。只有用户同意并指定正数 "
            "--max-credits，配置 SOCIALBATCH_API_KEY 的 CLI 才能提交付费任务。请在可信工作目录运行。",
        ],
        "interpretation": [
            "网页索引的 extra.query_match 为 literal 表示返回的标题、文字或作者含检索词，仍需核对语义和身份。"
            "unverified 表示未见原词。整组均未见原词时标记 query_match_unconfirmed，仅保留为待核线索。",
            "snippet 和 indexed_links 只代表线索，share_metadata 只代表分享资料。"
            "用 --read-limit 0 关闭可选补读。partial 要查看 warnings、errors 和每条 extra.content_scope。",
            "fresh_share_required 需要新的有效分享链接。body_unavailable 表示补读未取得正文。"
            "public_read_limited 表示读取触发限流。public_access_required 表示当前入口没有可用的公开详情。",
            "public_search_limited 表示触发限额，请等待恢复或改用已知公开链接。public_parse_failed 表示响应无法解析。"
            "public_search_unavailable 表示服务不可用。empty_result 表示本轮未匹配，不能断言平台上没有内容。",
            "browser_gate 表示验证或登录提示，browser_unavailable 表示缺少可用工具或未正常完成。public_login_required 需要登录，public_timeout 表示超时，public_identity_mismatch 表示编号或作者冲突。"
            "public_quota_exhausted 表示匿名额度已用完。cooldown 表示本次跳过，retry_after_seconds 给出剩余等待秒数。"
            "state_unavailable 表示持久状态不可用，当前进程仍会按限流提示等待。",
            "leads 里的嵌卡、趋势或建议均不计入 count。feed_only、scoped_feed_only、within_only 和 exact_topic_only 只覆盖局部来源。"
            "supplied_links_only 表示候选来自导入。historical_link 仅供复查，cached_at 是上次记录时间，不能用于当前榜单或互动量。",
            "heat 是榜单热度，search_users 是搜索人数，answers 和 question_followers 是回答数和问题关注数。"
            "Reddit 的 score、upvotes 和 Facebook 的 reactions 分列。只有作品浏览或播放量进入 median_views。view_samples 是参与计算的记录数。",
        ],
    }


def render_setup(guide: Dict[str, Any]) -> str:
    rows = guide["platforms"]
    lines = ["# 社媒来源与配置指南", "",
             f"本页列出 {len(rows)} 个平台。用 `yichen-research setup 平台名 --format markdown` 单独查询。", ""]
    notes = ["- " + note for note in guide["instructions"]]
    notes += ["", "## 如何解读结果", ""]
    notes.extend("- " + note for note in guide["interpretation"])
    if len(rows) > 2:
        lines.extend(notes)
    else:
        lines.append("公开示例限定免费层。加 `--explain` 查路径和限流，`--no-index` 可关闭 AnySearch、Wikidata 和 Hacker News 的 Algolia 搜索。官方示例仅在已获授权且有额度时运行。")
    shared_ads = "facebook" in rows and "instagram" in rows
    if shared_ads:
        ads = [next(op for op in rows[p]["official"] if op["operation"] == "ads")
               for p in ("facebook", "instagram")]
        lines += ["", "## Facebook 和 Instagram 广告库", "",
                  "两者均需 `META_GRAPH_ACCESS_TOKEN`。", "", ads[0]["instructions"], "",
                  "```sh", *(op["example"] for op in ads), "```"]
    for key, row in rows.items():
        lines.extend(["", f"## {row['name']} · `{key}`", "",
                      row["sources"], "", row["limits"], ""])
        lines.extend(["| 能力 | 公开入口、受限入口及其他渠道 | 输入与限制 |", "|---|---|---|"])
        for k, spec in PRODUCTS.items():
            cell = row["products"][k]
            lines.append(f"| {spec.label} | {channel_markers(cell)} | {cell['note'] or spec.input} |")
        lines.append("")
        examples = [row["example"]]
        if row["supplement_example"]:
            examples.append(row["supplement_example"])
        lines.extend(["- **补充来源**　" + row["supplement"], "", "```sh", *examples, "```"])
        for op in row["official"]:
            if shared_ads and op["operation"] == "ads":
                continue
            reqs = "、".join(f"`{k}`" if k.isidentifier() else k for k in op["requirements"])
            lines.extend(["", f"### 官方通道 · {op['operation']}", "",
                          "需要 " + reqs + "。", "", op["instructions"], "",
                          "```sh", op["example"], "```"])
    if len(rows) <= 2:
        lines += ["", "## 配置与自检", "", *notes]
    return "\n".join(lines) + "\n"
