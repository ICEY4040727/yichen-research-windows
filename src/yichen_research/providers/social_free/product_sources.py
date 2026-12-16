"""Declared sources for the requested data, independent of transport commands.

Only routes returning the product itself belong here. A profile count, search
result author or feed cannot establish a second product. Missing entries have
no route. Permissions, configuration and individual results are checked later.
"""
from typing import Dict


def _cell(free="unsupported", note="", *, official="unsupported", local="unsupported"):
    return dict(free=free, official=official, local=local, note=note)


_SOURCES = {
    "search_accounts": {
        "bilibili": _cell("native", "按关键词查找 UP 主。"),
        "weibo": _cell("limited", "优先按昵称或 UID 精确查找，索引候选需回读。"),
        "reddit": _cell("limited", "按用户名或前缀查归档，归档限非商业用途。"),
        "tiktok": _cell("native", "按关键词搜用户，话题另查。"),
        "linkedin": _cell("limited", "搜人使用 user，同名候选需核实身份，公司另查。"),
    },
    "search_posts": {
        "bilibili": _cell("native", "搜视频，搜索建议只作线索。"),
        "weibo": _cell("limited", "公开搜索可能仅返回索引链接。"),
        "wechat": _cell("limited", "公开索引可能只有标题。本地搜索限已导出的文章。", local="limited"),
        "zhihu": _cell("limited", "公开索引与搜索建议分开。官方搜索受配额限制。", official="supported"),
        "douyin": _cell("limited", "公开索引按链接核实作品。"),
        "xiaohongshu": _cell("limited", "索引笔记需核实原文，热词匹配只代表话题。"),
        "wechat_channels": _cell("limited", "索引或文章内的视频卡片只作线索。"),
        "kuaishou": _cell("limited", "公开索引按链接核实作品。"),
        "youtube": _cell("native", "公开搜索可用 yt-dlp，官方搜索消耗配额。", official="supported"),
        "reddit": _cell("limited", "可指定 r/版块 和关键词，归档限非商业用途。", official="supported"),
        "x": _cell("limited", "公开索引和同名账号媒体样本覆盖有限。本地可用 xreach。", local="supported"),
        "tiktok": _cell("limited", "单一标签只覆盖带该标签的作品。"),
        "linkedin": _cell("limited", "公开作品搜索需 --search-type posts，默认搜索返回职位。"),
        "instagram": _cell("limited", "同名账号样本需核实。官方广告库只查广告。"),
        "facebook": _cell("limited", "公开索引需核实原帖。官方广告库只查广告。"),
        "threads": _cell("limited", "公开索引覆盖有限，官方搜索范围取决于授权。", official="limited"),
    },
    "profile": {
        "bilibili": _cell("native", "用 UID 或主页链接，直播间只返回房间卡片。"),
        "weibo": _cell("limited", "用 UID 或主页链接。"),
        "wechat": _cell(note="本地 RSS 仅识别订阅名称。", local="limited"),
        "zhihu": _cell("native"),
        "douyin": _cell("limited", "用 sec_uid 或公开主页，返回可见资料。"),
        "xiaohongshu": _cell("native"),
        "kuaishou": _cell("limited", "可用公开作品链接或直播间核实作者卡片。"),
        "youtube": _cell("native", "用频道 ID、链接或 @账号。", official="supported"),
        "reddit": _cell("limited", "按用户名查找，归档摘要限非商业用途。", official="supported"),
        "x": _cell("native", local="supported"),
        "tiktok": _cell("native"),
        "linkedin": _cell("native", "用个人或公司主页链接。"),
        "instagram": _cell("native", "官方查询限已授权的专业账号范围。", official="limited"),
        "facebook": _cell("native", "公开主页可能只提供页面摘要和计数。"),
        "threads": _cell("native", "官方路径仅查询授权范围内的资料。", official="limited"),
    },
    "account_posts": {
        "bilibili": _cell("native", "用 UP 主 UID 或主页。仅返回合集预览时，投稿列表仍有缺口。"),
        "weibo": _cell("limited", "公开路径仅取该作者的图片微博样本。"),
        "wechat": _cell(note="本地仅能读已订阅的 RSS 或已归档文章。", local="limited"),
        "zhihu": _cell("limited", "公开主页最多取 20 条最近想法，未覆盖全部回答和文章。"),
        "douyin": _cell(note="公开主页仅提供资料及计数。"),
        "xiaohongshu": _cell("limited", "公开主页只提供可见笔记卡片。"),
        "kuaishou": _cell(note="公开作者卡片只提供资料。"),
        "youtube": _cell("native", "按频道获取，视频页样本可能缺少其他类型的动态。", official="supported"),
        "reddit": _cell("limited", "按用户名查投稿，归档限非商业用途。", official="supported"),
        "x": _cell("native", "公开路径最多取 40 条近期动态，本地 xreach 最多 50 条。", local="supported"),
        "tiktok": _cell("limited", "公开作者页需 yt-dlp，也可显式授权 Monid。"),
        "linkedin": _cell("limited", "只返回主页内嵌的公开动态，需核对作者。"),
        "instagram": _cell(note="官方仅可查授权范围内的专业账号，最多 25 条。", official="limited"),
        "facebook": _cell(note="公开主页仅提供页面资料。"),
        "threads": _cell("limited", "公开页可返回近期动态样本，官方仅支持账号资料。"),
    },
    "collection": {
        "bilibili": _cell("limited", "用带 lists 的公开合集链接、season/编号 或 favorites/编号。预览需单列。"),
        "weibo": _cell(note="按 UID 返回的是图片微博样本。"),
        "wechat": _cell("native", "相册链接需含 __biz 和 album_id，一次最多取 20 条。"),
        "zhihu": _cell("limited", "指定专栏最多取最近 10 篇。日报按日期另查。"),
        "xiaohongshu": _cell(note="公开频道只返回推荐流。"),
        "kuaishou": _cell(note="brilliant 和 discover 只返回精选或发现流。"),
        "youtube": _cell("limited", "用播放列表 ID 或带 list 的链接，只读公开订阅源可见条目。"),
        "reddit": _cell(note="r/版块 只返回社区流，规则等单独读取。"),
        "x": _cell("limited", "用公开 List 的数字 ID 或链接，结果是该列表成员的动态。"),
        "tiktok": _cell(note="按用户名只返回作者近期作品。"),
        "threads": _cell(note="按用户名只返回作者近期动态。"),
    },
    "post": {
        "bilibili": _cell("native", "用 BV 号或视频链接，简介与字幕分开。"),
        "weibo": _cell("native"),
        "wechat": _cell("native", "用公开文章链接，只有标题时仍需补读正文。"),
        "zhihu": _cell("limited", "用文章、回答、问题、想法或日报链接，正文可能受限。"),
        "douyin": _cell("limited", "公开链接可能只有标题，官方视频文本接口仅补文字稿和标题。", official="limited"),
        "xiaohongshu": _cell("native", "使用有效的公开分享链接。"),
        "wechat_channels": _cell("native", "分享链接可能只有分享卡片。本地需配置提取器。", local="limited"),
        "kuaishou": _cell("native"),
        "youtube": _cell("native", "用视频 ID 或链接，简介与字幕分开。"),
        "reddit": _cell("native", "归档限非商业用途，嵌卡可能只含标题。"),
        "x": _cell("native", local="supported"),
        "tiktok": _cell("native"),
        "linkedin": _cell("native", "公开页可能只有摘要。"),
        "instagram": _cell("native"),
        "facebook": _cell("native"),
        "threads": _cell("native"),
    },
    "comments": {
        "bilibili": _cell("native", "可含回复，一级评论和回复共用条数上限。"),
        "weibo": _cell("native"),
        "zhihu": _cell("limited", "公开路径仅支持知乎日报评论。"),
        "youtube": _cell("limited", "公开路径可用 yt-dlp，官方只取一级评论。", official="supported"),
        "reddit": _cell("native", "归档评论限非商业用途。", official="supported"),
        "x": _cell("native", "公开回复仅代表可见样本。"),
        "tiktok": _cell("native", "可含回复，一级评论和回复共用条数上限。"),
        "linkedin": _cell("limited", "只含公开页面内嵌的评论。"),
        "instagram": _cell("limited", "只含指定作品公开可见的评论。"),
        "facebook": _cell("limited", "评论计数不能替代评论正文。"),
        "threads": _cell("limited", "仅公开可读的回复样本。"),
    },
    "transcript": {
        "bilibili": _cell("limited", "仅在该视频有可读字幕轨时返回。"),
        "weibo": _cell("limited", "用完整视频链接和 yt-dlp 读取已有字幕。"),
        "douyin": _cell("limited", "官方视频文本需授权。免费本地识别需允许浏览器并配置 Whisper，限 3–60 秒中文短片。",
                        official="supported"),
        "xiaohongshu": _cell("limited", "仅在视频笔记含公开字幕链接时返回。"),
        "wechat_channels": _cell(note="本地提取器需实际返回 transcript。", local="limited"),
        "youtube": _cell("limited", "仅在该视频有可读字幕时返回。"),
        "tiktok": _cell("limited", "仅在该视频有可读字幕时返回。"),
        "linkedin": _cell("limited", "用完整视频链接和 yt-dlp 读取已有字幕。"),
        "facebook": _cell("limited", "用完整视频链接和 yt-dlp 读取已有字幕。"),
        "threads": _cell("limited", "仅支持带原生转写的语音帖。"),
    },
    "trending": {
        "bilibili": _cell("native"),
        "weibo": _cell("native"),
        "wechat": _cell("limited", "公开精选文章样本，不能代表全站排名。"),
        "zhihu": _cell("native"),
        "douyin": _cell("native"),
        "xiaohongshu": _cell("native", "读取 RedNote 公开趋势。"),
        "kuaishou": _cell("native"),
        "youtube": _cell(note="按地区查热门视频。", official="supported"),
        "reddit": _cell(note="官方热门帖子按所选版块返回。", official="supported"),
        "x": _cell("native", "公开趋势可能取自第三方榜单。"),
        "tiktok": _cell("native", "按地区取热门视频样本，最多 30 条。"),
        "threads": _cell(note="仅支持 BR、JP、TW、US、VN，需核实权限。", official="limited"),
    },
}


def source_info(platform: str, product: str) -> Dict[str, str]:
    """Return an independent copy. Unknown names never enable a route."""
    row = _SOURCES.get(product, {}).get(platform)
    return row.copy() if row else _cell()
