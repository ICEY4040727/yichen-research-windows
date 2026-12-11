"""Minimal, zero-leak diagnostic & capability check (`yichen-research doctor`)."""

from __future__ import annotations

import time
from typing import Any, Dict, List

from ..providers.social_free.catalog import ALL_SOCIAL_PLATFORMS
from ..providers.social_free.discovery import discover_platform_links
from ..providers.social_free.http_utils import HttpTransport, default_http_transport, has_binary, redact_secrets
from .registry import ProviderRegistry

_OFFICIAL_LABELS: List[tuple[str, str]] = [
    ("threads_api", "Threads 官方免费钥匙"),
    ("youtube_data_api_v3", "YouTube 官方免费钥匙"),
    ("reddit_official_oauth", "Reddit 官方免费钥匙"),
    ("meta_graph_and_ads", "Meta 官方广告库与商业号钥匙"),
    ("zhihu_open_cli", "知乎官方开放接口"),
    ("douyin_open_cli", "抖音官方开放工具"),
]


def run_doctor(
    reg: ProviderRegistry,
    *,
    live: bool = False,
    transport: HttpTransport = default_http_transport,
) -> Dict[str, Any]:
    """Return a concise, zero-leak health report across Free, Official, and Paid tiers."""
    tiered = reg.get("social_tiered")
    free_p = getattr(tiered, "free", reg.get("social_free"))
    off_p = getattr(tiered, "official", reg.get("social_official"))
    sba_p = getattr(tiered, "sba", reg.get("social_sba"))

    off_ch = off_p.configured_channels()
    official_status = {key: bool(off_ch.get(key)) for key, _ in _OFFICIAL_LABELS}

    report: Dict[str, Any] = {
        "ok": True,
        "free_tier": {
            "ready": True,
            "platforms": len(ALL_SOCIAL_PLATFORMS),
            "yt_dlp": has_binary("yt-dlp"),
        },
        "official_keys": {
            "configured": sum(1 for v in official_status.values() if v),
            "total": len(official_status),
            "channels": official_status,
        },
        "paid_api": {
            "configured": bool(sba_p.client.has_api_key),
        },
    }

    if live:
        probes: List[Dict[str, Any]] = []

        def _probe(target: str, fn: Any) -> None:
            t0 = time.monotonic()
            try:
                count = int(fn())
                probes.append(
                    {
                        "target": target,
                        "ok": count > 0,
                        "items": count,
                        "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                    }
                )
            except Exception as exc:
                probes.append(
                    {
                        "target": target,
                        "ok": False,
                        "items": 0,
                        "error": redact_secrets(exc),
                        "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                    }
                )

        _probe("zhihu_search", lambda: len(discover_platform_links("zhihu", "AI Agent", limit=2, transport=transport)[0]))
        _probe("xiaohongshu_hot", lambda: len(free_p.fetch("hot", ["xiaohongshu"], limit=3).items))
        _probe("bilibili_hot", lambda: len(free_p.fetch("hot", ["bilibili"], limit=3).items))
        report["live_probes"] = probes
        report["ok"] = all(p["ok"] for p in probes)

    return report


def render_doctor_markdown(report: Dict[str, Any]) -> str:
    """Render a minimal plain-Chinese health summary (<16 lines, zero local paths or internal plumbing)."""
    ft = report["free_tier"]
    ok_keys = report["official_keys"]
    paid = report["paid_api"]

    active_names = [label for key, label in _OFFICIAL_LABELS if ok_keys["channels"].get(key)]
    active_str = "、".join(active_names) if active_names else "未配置（按需可选）"

    lines = [
        "# yichen-research 状态自检",
        "",
        f"- **免费层**：{ft['platforms']} 个平台就绪 | 视频组件 `yt-dlp`：{'已就绪' if ft['yt_dlp'] else '未安装'}",
        f"- **官方免费钥匙**（{ok_keys['configured']}/{ok_keys['total']}）：{active_str}",
        f"- **批量加速 Key**（`SOCIALBATCH_API_KEY`）：{'已配置' if paid['configured'] else '未配置（免费层照常可用）'}",
    ]

    if "live_probes" in report:
        lines.append("")
        for p in report["live_probes"]:
            mark = "✅" if p["ok"] else "⚠️"
            detail = f"{p['items']} 条，{p['latency_ms']} ms" if p["ok"] else p.get("error", "失败")
            lines.append(f"- {mark} `{p['target']}`：{detail}")

    lines.append("")
    return "\n".join(lines)
