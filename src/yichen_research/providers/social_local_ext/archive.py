"""Read public article exports locally. No app, account, keychain or network access."""
from __future__ import annotations

from heapq import nlargest
import json
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import parse_qs, urlencode, urlparse

from ...core.interface import NormalizedItem
from ...core.normalize import clean_text, normalize_timestamp


def _public_link(url: str) -> Optional[str]:
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    if parsed.hostname != "mp.weixin.qq.com" or parsed.scheme not in {"http", "https"}:
        return None
    if parsed.path.startswith("/s/"):
        return "https://mp.weixin.qq.com" + parsed.path
    params = parse_qs(parsed.query)
    if parsed.path == "/mp/appmsg/show":
        # Legacy exports use appmsgid/itemidx. Keep the article identity, not scene or signatures.
        legacy = {k: params[k][0] for k in ("__biz", "appmsgid", "itemidx") if params.get(k)}
        if len(legacy) == 3 and legacy["appmsgid"].isdigit() and legacy["itemidx"].isdigit():
            return "https://mp.weixin.qq.com/mp/appmsg/show?" + urlencode(legacy)
        return None
    if parsed.path != "/s":
        return None
    allowed = {k: params[k][0] for k in ("__biz", "mid", "idx", "sn") if params.get(k)}
    if "__biz" in allowed and "mid" in allowed:
        return "https://mp.weixin.qq.com/s?" + urlencode(allowed)
    return None


def _manifest_rows(path: Path) -> Iterator[Dict[str, Any]]:
    if path.suffix.lower() == ".jsonl":
        with path.open(encoding="utf-8-sig") as src:
            for line in src:
                if line.strip():
                    row = json.loads(line)
                    if isinstance(row, dict):
                        yield row
        return
    if path.suffix.lower() != ".json":
        raise ValueError("Expected an article manifest, batch index or JSONL file.")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(data, dict) and isinstance(data.get("article"), dict):
        row = dict(data["article"])
        # Only read adjacent known article exports. Never follow absolute paths in the manifest.
        for name in ("article.txt", "article.md"):
            body_file = path.parent / name
            if body_file.is_file() and not body_file.is_symlink():
                body = body_file.read_text(encoding="utf-8-sig")
                parts = body.split("\n\n", 2 if name.endswith(".md") else 1)
                row["content_text"] = parts[-1] if len(parts) > 1 else body
                break
        yield row
    elif isinstance(data, dict):
        for entry in (data.get("downloads") or data.get("catalog") or data.get("entries") or []):
            if isinstance(entry, dict):
                yield entry.get("article") or entry
    elif isinstance(data, list):
        yield from data


def read_archive(root: Path, *, query: str = "", account: str = "", limit: int = 20) -> List[NormalizedItem]:
    """Return newest unique matches only; a partial export never implies complete account history."""
    needle = query.casefold().strip()
    account = account.casefold().strip()
    if account in {"archive", "all"}:
        account = ""
    if account.startswith("archive/"):
        account = account[len("archive/"):]
    paths = root.glob("*/*/manifest.json") if root.is_dir() else [root]

    def matches() -> Iterator[NormalizedItem]:
        seen = set()
        for path in paths:
            if root.is_dir() and (path.is_symlink() or path.parent.is_symlink() or
                                  path.parent.parent.is_symlink() or path.parent.parent.name.startswith("_")):
                continue
            for row in _manifest_rows(path):
                if not isinstance(row, dict):
                    continue
                link = _public_link(str(row.get("url") or row.get("source_url") or ""))
                if not link or link in seen:
                    continue
                creator = str(row.get("account_name") or row.get("author") or "")
                if account and account != creator.casefold():
                    continue
                title = str(row.get("title") or "")
                body = row.get("content_text") or row.get("content_md")
                text = str(body or row.get("digest") or "")
                if not (title or text) or needle not in "\n".join([creator, title, text]).casefold():
                    continue
                seen.add(link)
                yield NormalizedItem(
                    "social", "social_local", "wechat", "search_hit" if query else "post", link,
                    title=clean_text(title), text=clean_text(text), author_name=clean_text(creator),
                    published_at=normalize_timestamp(row.get("published_at") or row.get("published_ts")),
                    extra={"content_scope": "archive_body" if body else "archive_summary"},
                )
    return nlargest(limit, matches(), key=lambda item: item.published_at or "")
