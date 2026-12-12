"""Static setup data. No provider initialization, account reads or network calls."""
from __future__ import annotations

from typing import Any, Dict, List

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
        "作者合集需要数字 UID。先从照片墙取去重后的编号，最多补读五条并核对作者。photo_posts 只含带图作品，缺失时可能只有索引。"
        "可用 profiles weibo:@个性域名 --no-posts 核对账号，verified_profile 表示索引中的账号已回读。"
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
        "支持 all、ent、social、challenge、seeding、city 六种 --board，city 当前固定北京。"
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
        "部分频道无短视频或直播订阅源。字幕须由平台公开。公开层缺少热榜和评论，可单独配置官方通道。",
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
        "主页近期作品和对话可能不全。",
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
        "回复取自公开页可见条目。官方关键词、主页和热榜分别检查权限。",
        "collection threads:@mosseri --limit 2"),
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
            "native": PLATFORM_FUNCTION_MATRIX[p]["native"],
            "limited": PLATFORM_FUNCTION_MATRIX[p]["limited"],
            "example": "yichen-research --tier free " + example,
            "official": _OFFICIAL.get(p, []),
        }
    return {
        "platforms": data,
        "instructions": [
            "本页离线生成，只列配置条件。需要 Python 3.9 或更新版本。公开层无需账号或 API 密钥。"
            "使用 --tier free 限定公开来源。搜索词可能发给第三方索引，请勿输入私密内容。",
            "加 --explain 查看 attempts 中各条路径的结果。index_a 为 Exa，index_b 为 You.com，anonymous_index 为免密钥 AnySearch。"
            "用 --no-primary-index 跳过前两家，用 --no-index 停用三家。站内接口、公开 RSS 和第三方平台工具仍可能接收关键词。"
            "只想在已知来源里匹配时可用 --within，私密资料请用本地层。",
            "公开搜索或微博、Reddit 合集可加 --plan 离线生成站点检索式。用可靠公开来源填好 input.results 后，将 input 对象交给 --candidates 文件名。"
            "导入不会重复检索。用 --read-limit 0 可关闭搜索的可选补读。仅在明确需要故障时的历史链接时启用 --cache-hours 1 到 168。",
            "用 yichen-research doctor 检查本机配置。用 yichen-research --tier free doctor --live 抽测公开层。"
            "每个平台只抽一项，失败、部分返回或只有索引时退出码为 2。官方联网体检用 yichen-research --tier official doctor --live，可能消耗配额。",
            "通过密钥管理器将下列变量注入运行进程，确认工具可在 PATH 中执行，再用 doctor 看缺项。"
            "请勿把令牌写进命令、报告或仓库。只在具备相应权限和额度时执行官方示例。"
            "没有官方配置小节的平台，当前版本只提供下列公开入口或另行配置的本地、付费能力。",
            "需要本地私有数据时用 --tier local。设置 SOCIALBATCH_API_KEY 后，默认 --tier auto 可能提交付费任务。"
            "禁止付费时只用明确指定的单层命令。请在可信工作目录运行。",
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
            "public_login_required 需要登录，public_timeout 表示超时，public_identity_mismatch 表示编号或作者冲突。"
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
        lines.append("公开示例限定免费层。加 `--explain` 查路径和限流，`--no-index` 可关闭三个网页索引。官方示例仅在已获授权且有额度时运行。")
    shared_ads = "facebook" in rows and "instagram" in rows
    if shared_ads:
        ads = [next(op for op in rows[p]["official"] if op["operation"] == "ads")
               for p in ("facebook", "instagram")]
        lines += ["", "## Facebook 和 Instagram 广告库", "",
                  "两者均需 `META_GRAPH_ACCESS_TOKEN`。", "", ads[0]["instructions"], "",
                  "```sh", *(op["example"] for op in ads), "```"]
    operations = {"search": "搜索", "search_user": "搜人", "hot": "热榜", "profile": "主页",
                  "collection": "合集", "comments": "评论", "post": "单条详情", "preview": "预览"}
    for key, row in rows.items():
        lines.extend(["", f"## {row['name']} · `{key}`", "",
                      row["sources"], "", row["limits"], ""])
        for group, label in (("native", "公开入口"), ("limited", "受限入口")):
            if row[group]:
                lines.append(f"- **{label}**　" + "、".join(operations[a] for a in row[group]))
        lines.extend(["", "```sh", row["example"], "```"])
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
