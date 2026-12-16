"""Views of the shared product catalog. Never submit a query or read credentials here."""
from __future__ import annotations

from collections import Counter

from .products import PRODUCTS


def matrix_view(matrix, platform="", product=""):
    keys = (product,) if product else tuple(PRODUCTS)
    rows = {}
    for slug, row in matrix.items():
        if platform and slug != platform:
            continue
        if product:
            rows[slug] = {"name": row["name"], "products": {product: row["products"][product]},
                          "paid_products": {product: row["paid_products"][product]}}
        else:
            rows[slug] = row
    if not rows:
        raise ValueError("Unknown platform. Run matrix without --platform to list platforms.")
    return {"products": {k: PRODUCTS[k]._asdict() for k in keys}, "platforms": rows}


def matrix_summary(matrix):
    cells = [c for row in matrix.values() for c in row["products"].values()]
    return {"platforms": len(matrix), "products": len(PRODUCTS), "cells": len(cells),
            **{channel: dict(Counter(c[channel] for c in cells)) for channel in ("free", "official", "local", "paid")}}


def channel_markers(cell):
    tokens = []
    for tier, marker in (("free", "公"), ("official", "官"), ("local", "本")):
        if cell[tier] != "unsupported":
            tokens.append(marker + ("限" if cell[tier] == "limited" else ""))
    tokens.append({"unknown": "付?", "available": "付", "paused": "暂停", "unavailable": ""}[cell["paid"]])
    return " ".join(t for t in tokens if t) or "—"


def _rate_text(rate):
    if "post_credits" in rate:
        terms = [("post_credits", "作品"), ("subtitle_addon_credits", "字幕附加"),
                 ("stt_media_credits", "转写媒体"), ("stt_per_minute_credits", "转写每分钟")]
        return "、".join(f"{label} {rate[k]} 积分" for k, label in terms if k in rate)
    if rate.get("credits") is None:
        return "待询价"
    unit = {"post": "条作品", "account": "个账号", "article": "篇文章",
            "block": f'{rate.get("items_per_block", "?")} 条'}[rate["unit"]]
    rate_text = f'{rate["credits"]} 积分 / {unit}'
    if rate.get("max_items") is not None:
        rate_text += f'，常规上限 {rate["max_items"]} 条 / 目标'
    if "member_max_items" in rate:
        rate_text += f'，个人账号最多 {rate["member_max_items"]} 条'
    if "question_max_items" in rate:
        rate_text += f'，问题页最多 {rate["question_max_items"]} 条'
    if "directory_credits" in rate:
        rate_text += f'，仅目录 {rate["directory_credits"]} 积分 / {rate.get("directory_unit_items", "?")} 条'
    if "article_min_items" in rate and "article_max_items" in rate:
        rate_text += f'，按篇选购 {rate["article_min_items"]}–{rate["article_max_items"]} 篇'
    if "metrics_credits" in rate:
        rate_text += f'，仅互动 {rate["metrics_credits"]} 积分 / 篇'
    return rate_text


def render_matrix(view, *, live=False):
    rows, keys = view["platforms"], view["products"]
    label = "Paid (live)" if live else "Paid (catalog only)"
    lines = [f"# 社媒能力矩阵 {len(rows)} × {len(keys)}", "",
             f"{label} · 公 公开，官 官方授权，本 本地，限 受限，付 可请求，付? 待核，— 无对应路径。",
             "付费状态只说明接口可请求。实际取数、数量和费用请分别核对结果、限制和报价。", "",
             "| 平台 | " + " | ".join(PRODUCTS[k].label for k in keys) + " |",
             "|---|" + "---|" * len(keys)]
    for p, row in rows.items():
        lines.append(f'| {row["name"]} `{p}` | ' +
                     " | ".join(channel_markers(row["products"][k]) for k in keys) + " |")
    if len(rows) == 1 or len(keys) == 1:
        lines.extend(["", "## 输入与范围", ""])
        for p, row in rows.items():
            for k in keys:
                spec, cell = PRODUCTS[k], row["products"][k]
                command = cell.get("free_command", spec.command) if cell["free"] != "unsupported" else spec.command
                entry = f"`{command}` · {spec.input} → {spec.evidence}。" if channel_markers(cell) != "—" else "暂无对应路径。"
                lines.append(f"- {p} · {spec.label}　{entry}{cell['note']}")
    rates = [f"- {p} · {PRODUCTS[k].label}　{_rate_text(cell['rate'])}"
             for p, row in rows.items() for k, cell in row["products"].items() if cell.get("rate")]
    if rates:
        lines += ["", "## 公开价目（积分）", "", "字幕和音频转写分开计价。实际预留以上限报价为准。", "", *rates]
    if "ledger" in view:
        lines += _verification_lines(view)
    if not live:
        lines.extend(["", "Catalog only. Run `matrix --live` to check current paid availability."])
    return "\n".join(lines) + "\n"


def _verification_lines(view):
    ledger = view["ledger"]
    labels = {"observed": "有样本", "limited": "受限", "failed": "失败", "pending": "待完成",
              "empty": "确认为空", "missing": "未取得", "stale": "已过期", "historical": "旧版",
              "unverified": "未验", "no_route": "无路径", "route_changed": "路径已变"}
    lines = ["", "## 实测记录", "",
             f'版本 {ledger["skill_version"]}，样本有效期 {ledger["fresh_days"]} 天。'
             '有样本仅表示当次取得有效记录，字段内容、整页完整性及其他路径仍需单独核验。',
             "、".join(f"{labels[k]} {v}" for k, v in ledger["summary"].items()), "",
             "| 平台 | 能力 | 当前 | 最近样本时间 UTC | 最新发布日 UTC | 版本及来源 | 有效 / 返回 | 翻页 | 正文 | 字段 | 限制 | 回执 SHA-256 前缀 |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for p, row in view["platforms"].items():
        for k, cell in row["products"].items():
            info = cell["verification"]
            last = info["last"]
            parts = [p, PRODUCTS[k].label, labels[info["state"]]]
            if last:
                parts += [last["captured_at"][:19], last["latest_publication_day"] or "—",
                          f'{last["source_version"]} {last["route"]} {labels[last["state"]]}',
                          f'{last["evidence_items"]} / {last["returned_items"]}',
                          {"more": "有后页", "end": "末页", "unknown": "待核"}[last["pagination"]],
                          {"body_marked": "标记正文", "partial": "部分", "unknown": "待核",
                           "not_applicable": "—"}[last["full_text"]], ", ".join(last["fields"]) or "—",
                          ", ".join(last.get("reasons", ())) or "—", last["receipt_sha256"][:12]]
            else:
                parts += ["—"] * 9
            lines.append("| " + " | ".join(parts) + " |")
    return lines
