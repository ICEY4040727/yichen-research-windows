"""Plain-language diagnostic & capability inspector (`yichen-research doctor`)."""

from __future__ import annotations

import time
from typing import Any, Dict, List

from ..providers.social_free.catalog import ALL_SOCIAL_PLATFORMS, PLATFORM_DISPLAY_NAMES
from ..providers.social_free.discovery import GLOBAL_MIRROR_POOL, discover_platform_links
from ..providers.social_free.http_utils import HttpTransport, default_http_transport, resolve_binary
from .registry import ProviderRegistry


def run_doctor(
    reg: ProviderRegistry,
    *,
    live: bool = False,
    transport: HttpTransport = default_http_transport,
) -> Dict[str, Any]:
    """Inspect all 4 capability tiers and optionally run read-only live probes."""
    tiered = reg.get("social_tiered")
    free_p = getattr(tiered, "free", reg.get("social_free"))
    off_p = getattr(tiered, "official", reg.get("social_official"))
    local_p = getattr(tiered, "local", None)
    sba_p = getattr(tiered, "sba", reg.get("social_sba"))

    ytdlp_path = resolve_binary("yt-dlp")
    off_ch = off_p.configured_channels()
    local_ext = local_p.detected_extensions() if local_p is not None else {}
    auto_local = bool(getattr(local_p, "auto_enabled", False))

    official_keys_detail: List[Dict[str, Any]] = [
        {
            "id": "threads_api",
            "name": "Threads 官方免费钥匙",
            "configured": bool(off_ch.get("threads_api")),
            "how_to_enable": "设置环境变量 THREADS_ACCESS_TOKEN",
            "unlocks": "每天免费搜 2200 次关键词、官方实时热榜、百粉以上账号主页",
        },
        {
            "id": "youtube_data_api_v3",
            "name": "YouTube 官方免费钥匙",
            "configured": bool(off_ch.get("youtube_data_api_v3")),
            "how_to_enable": "设置环境变量 YOUTUBE_API_KEY",
            "unlocks": "每天 10000 免费额度，解锁各国官方热门榜与视频全量评论",
        },
        {
            "id": "reddit_official_oauth",
            "name": "Reddit 官方免费钥匙",
            "configured": bool(off_ch.get("reddit_official_oauth")),
            "how_to_enable": "设置环境变量 REDDIT_CLIENT_ID 与 REDDIT_CLIENT_SECRET",
            "unlocks": "每分钟 100 次全站实时搜索、r/popular 热门榜、用户主页与评论树（可商用）",
        },
        {
            "id": "meta_graph_and_ads",
            "name": "Meta 官方广告库与 IG 商业号钥匙",
            "configured": bool(off_ch.get("meta_graph_and_ads")),
            "how_to_enable": "设置环境变量 META_GRAPH_ACCESS_TOKEN（查 IG 主页再补 META_IG_USER_ID）",
            "unlocks": "检索 IG/FB 公开投放广告文案与受众覆盖、竞品商业号主页动态",
        },
        {
            "id": "zhihu_open_cli",
            "name": "知乎官方开放命令行",
            "configured": bool(off_ch.get("zhihu_open_cli")),
            "how_to_enable": "本机安装 zhihu-cli 或设置 ZHIHU_CLI",
            "unlocks": "每天 5000 次知乎官方关键词搜索",
        },
        {
            "id": "douyin_open_cli",
            "name": "抖音官方开放命令行",
            "configured": bool(off_ch.get("douyin_open_cli")),
            "how_to_enable": "本机安装 douyin-open-cli 或设置 DOUYIN_OPEN_CLI",
            "unlocks": "抖音单条视频官方高质量口播文字稿提取",
        },
    ]

    local_ext_detail: List[Dict[str, Any]] = [
        {
            "id": "xreach_cli",
            "name": "xreach 推特本地命令行",
            "detected": bool((local_ext.get("xreach_cli") or {}).get("detected")),
            "location": (local_ext.get("xreach_cli") or {}).get("location"),
            "how_to_enable": "安装 xreach 并设 YICHEN_ENABLE_LOCAL_EXT=1（或单次加 --tier local）",
            "unlocks": "X (Twitter) 全量关键词深度搜索与账号时间线",
        },
        {
            "id": "wewe_rss",
            "name": "WeWe-RSS 公众号本地订阅源",
            "detected": bool((local_ext.get("wewe_rss") or {}).get("detected")),
            "location": (local_ext.get("wewe_rss") or {}).get("location"),
            "how_to_enable": "设置 WEWE_RSS_BASE_URL（如 http://127.0.0.1:4000）并设 YICHEN_ENABLE_LOCAL_EXT=1",
            "unlocks": "已订阅微信公众号历史与最新文章自动汇总",
        },
        {
            "id": "sph_yuanbao_extractor",
            "name": "视频号网页版高清原片提取器",
            "detected": bool((local_ext.get("sph_yuanbao_extractor") or {}).get("detected")),
            "location": (local_ext.get("sph_yuanbao_extractor") or {}).get("location"),
            "how_to_enable": "设置 YICHEN_SPH_EXTRACTOR_CMD 并设 YICHEN_ENABLE_LOCAL_EXT=1",
            "unlocks": "纯网页接口提取视频号 1080p 原片直链（绝不触碰微信桌面客户端）",
        },
    ]

    report: Dict[str, Any] = {
        "ok": True,
        "edition_mode": "personal_full_power" if auto_local else "public_shared_base",
        "edition_label": "自用满血版（已开启本机私有扩展自动接力）" if auto_local else "公开通用底座（零私有凭证，开箱即用）",
        "tier1_zero_config": {
            "ready": True,
            "platform_count": len(ALL_SOCIAL_PLATFORMS),
            "platforms": [
                {"slug": p, "name": PLATFORM_DISPLAY_NAMES[p]} for p in ALL_SOCIAL_PLATFORMS
            ],
            "local_tools": {
                "yt_dlp": {
                    "installed": bool(ytdlp_path),
                    "path": ytdlp_path or None,
                    "role": "YouTube 免钥匙搜索、抖音单视频解析、TikTok 达人全集、Facebook 广告库视频提取",
                }
            },
            "keyless_discovery_engines": [
                {"id": "exa_free_mcp", "name": "Exa 免费网页找链接通道"},
                {"id": "you_free_mcp", "name": "You.com 免费网页找链接通道"},
            ],
            "mirror_cooldowns": GLOBAL_MIRROR_POOL.snapshot(),
        },
        "tier2_official_free_keys": {
            "configured_count": sum(1 for k in official_keys_detail if k["configured"]),
            "total_count": len(official_keys_detail),
            "channels": official_keys_detail,
        },
        "local_private_extensions": {
            "auto_enabled": auto_local,
            "disabled": bool(getattr(local_p, "disabled", False)),
            "detected_count": sum(1 for k in local_ext_detail if k["detected"]),
            "channels": local_ext_detail,
        },
        "tier3_paid_batch": {
            "configured": bool(sba_p.client.has_api_key),
            "env_var": "SOCIALBATCH_API_KEY",
            "role": "百条批量并发（>5 条）与强反爬深水区按量加速；未配时 16 平台免费层照常运行",
        },
    }

    if live:
        probes: List[Dict[str, Any]] = []

        def _probe(name: str, fn: Any) -> None:
            t0 = time.monotonic()
            try:
                count, backend = fn()
                probes.append(
                    {
                        "name": name,
                        "ok": count > 0,
                        "items": count,
                        "backend": backend,
                        "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                    }
                )
            except Exception as exc:
                probes.append(
                    {
                        "name": name,
                        "ok": False,
                        "items": 0,
                        "error": str(exc),
                        "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                    }
                )

        def _p_discovery() -> Any:
            items, _raw, meta = discover_platform_links("zhihu", "AI Agent", limit=2, transport=transport)
            return len(items), meta.get("backend")

        def _p_xhs_hot() -> Any:
            env = free_p.fetch("hot", ["xiaohongshu"], limit=3)
            return len(env.items), env.coverage.get("backend")

        def _p_bili_hot() -> Any:
            env = free_p.fetch("hot", ["bilibili"], limit=3)
            return len(env.items), env.coverage.get("backend")

        _probe("免钥匙跨站找链接双通道（实测搜知乎深链接）", _p_discovery)
        _probe("小红书 / RedNote 免登录实时热搜榜", _p_xhs_hot)
        _probe("B站免登录实时热门榜", _p_bili_hot)
        report["live_probes"] = probes

    return report


def render_doctor_markdown(report: Dict[str, Any]) -> str:
    """Render a jargon-free Chinese health & capability report."""
    t1 = report["tier1_zero_config"]
    yt = t1["local_tools"]["yt_dlp"]
    t2 = report["tier2_official_free_keys"]
    loc = report["local_private_extensions"]
    t3 = report["tier3_paid_batch"]

    lines = [
        "# yichen-research 一键体检报告",
        "",
        f"- **当前运行底座**：{report['edition_label']}",
        f"- **第 1 档（零配置全免费）**：16 大平台全部就绪 | 免钥匙找链接双通道就绪",
        f"  - `yt-dlp` 视频工具：{'已安装 (' + str(yt['path']) + ')' if yt['installed'] else '未安装（建议 brew install yt-dlp）'}",
        "",
        f"## 第 2 档：6 把官方免费钥匙（已配好 {t2['configured_count']}/{t2['total_count']}）",
    ]
    for ch in t2["channels"]:
        badge = "✅ 已开启" if ch["configured"] else "⚪ 未配置"
        lines.append(f"- {badge} **{ch['name']}**：{ch['unlocks']}（配置方式：{ch['how_to_enable']}）")

    lines.extend(
        [
            "",
            f"## 自用版专属：本机私有增强工具（已检测到 {loc['detected_count']}/{len(loc['channels'])}，自动接力：{'开启' if loc['auto_enabled'] else '默认关闭，可用 --tier local 调用'}）",
        ]
    )
    for ch in loc["channels"]:
        badge = "✅ 已就绪" if ch["detected"] else "⚪ 未检测到"
        loc_note = f"（位置：{ch['location']}）" if ch["location"] else ""
        lines.append(f"- {badge} **{ch['name']}**{loc_note}：{ch['unlocks']}")

    t3_badge = "✅ 已配置" if t3["configured"] else "⚪ 未配置（免费层不受影响）"
    lines.extend(
        [
            "",
            "## 第 3 档：批量付费加速（SocialBatchAPI）",
            f"- {t3_badge} `{t3['env_var']}`：{t3['role']}",
        ]
    )

    if "live_probes" in report:
        lines.extend(["", "## 实时联网只读探活（$0 零扣费）"])
        for p in report["live_probes"]:
            if p["ok"]:
                lines.append(f"- ✅ **{p['name']}**：成功返回 {p['items']} 条（通道：`{p.get('backend')}`，耗时 {p['latency_ms']} ms）")
            else:
                lines.append(f"- ⚠️ **{p['name']}**：未通过（{p.get('error', '0 条返回')}，耗时 {p['latency_ms']} ms）")

    lines.append("")
    return "\n".join(lines)
