"""Private free-tier backoff and opt-in *link-only* history. No queries, snippets or credentials."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from ...core.interface import NormalizedItem
from ...core.provenance import restrictions


def free_state_path() -> Path:
    root = os.environ.get("YICHEN_RESEARCH_STATE_DIR")
    return (Path(root).expanduser() if root else Path.home() / ".cache" / "yichen-research") / "free-v1"


def retry_after(headers: Dict[str, str], *, now: Optional[float] = None) -> Optional[int]:
    """HTTP date and delay-seconds. Only fall back to the default for an unusable header."""
    value = next((str(v).strip() for k, v in headers.items() if k.lower() == "retry-after"), "")
    if value.isascii() and value.isdecimal() and len(value) <= 10:
        return int(value)
    if value and len(value) <= 128:
        try:
            dt = parsedate_to_datetime(value)
            if dt.tzinfo is not None:
                return max(0, math.ceil(dt.timestamp() - (time.time() if now is None else now)))
        except (TypeError, ValueError, OverflowError, OSError):
            pass
    return None


_STATE_ERRORS = (OSError, sqlite3.Error, ValueError, OverflowError)


class FreeState:
    def __init__(self, directory: Path) -> None:
        self.path = directory / "recovery.sqlite3"
        self.degraded = False

    def _open(self) -> sqlite3.Connection:
        home = self.path.parent
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        for p in (home, self.path):
            if p.is_symlink():
                raise ValueError("Symlinked recovery state disabled.")
            if p.exists():
                st = p.stat()
                if os.name == "posix" and (st.st_uid != os.getuid() or st.st_mode & 0o077):
                    raise ValueError("Recovery state requires a private directory.")
                if p == self.path and (not p.is_file() or st.st_nlink != 1):
                    raise ValueError("Invalid recovery state file.")
        fd = os.open(str(self.path), os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        os.close(fd)
        return sqlite3.connect(str(self.path), timeout=2.0)

    def until(self, key: str) -> float:
        try:
            if not self.path.exists():
                return 0.0
            with closing(self._open()) as db:
                db.execute("CREATE TABLE IF NOT EXISTS limits (source TEXT PRIMARY KEY, until REAL NOT NULL)")
                row = db.execute("SELECT until FROM limits WHERE source=?", (key,)).fetchone()
                until = float(row[0]) if row else 0.0
                if not math.isfinite(until):
                    raise ValueError("Invalid retry deadline.")
                return until
        except _STATE_ERRORS + (TypeError,):
            self.degraded = True
            return 0.0

    def mark(self, key: str, until: float) -> None:
        try:
            with closing(self._open()) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS limits (source TEXT PRIMARY KEY, until REAL NOT NULL)")
                db.execute("INSERT INTO limits VALUES (?,?) ON CONFLICT(source) DO UPDATE SET "
                           "until=max(limits.until, excluded.until)", (key, until))
        except _STATE_ERRORS:
            self.degraded = True

    @staticmethod
    def _key(platform: str, query: str, mode: str) -> str:
        return hashlib.sha256(json.dumps([platform, query, mode], ensure_ascii=False).encode()).hexdigest()

    @staticmethod
    def _cacheable(url: Any, platform: str, mode: str) -> bool:
        from .handoff import _clean_url
        if not isinstance(url, str) or len(url) > 512 or not url or "#" in url:
            return False
        # Even a valid share can carry session parameters. Only retain a bare video ID.
        if "?" in url and not (platform == "youtube" and re.fullmatch(
                r"https://(?:www\.|m\.)?youtube\.com/watch\?v=[a-zA-Z0-9_-]{11}", url)):
            return False
        return _clean_url(url, platform, mode) == url

    def remember(self, platform: str, query: str, mode: str, items: List[NormalizedItem], hours: int) -> None:
        urls: List[str] = []
        try:
            for it in items[:50]:
                # History stores URLs only and therefore cannot preserve a usage restriction.
                if restrictions(it.extra) or not it.canonical_url or it.extra.get("query_match") == "unverified":
                    continue
                if self._cacheable(it.canonical_url, platform, mode) and it.canonical_url not in urls:
                    urls.append(it.canonical_url)
            if not urls or not 1 <= hours <= 168:
                return
            now = time.time()
            with closing(self._open()) as db, db:
                self._history_table(db)
                db.execute("DELETE FROM history WHERE expires<=?", (now,))
                db.execute("INSERT OR REPLACE INTO history VALUES (?,?,?,?)",
                           (self._key(platform, query, mode), now, now + hours * 3600, json.dumps(urls)))
                db.execute("DELETE FROM history WHERE key IN "
                           "(SELECT key FROM history ORDER BY stamp DESC LIMIT -1 OFFSET 128)")
        except _STATE_ERRORS:
            self.degraded = True

    @staticmethod
    def _history_table(db: sqlite3.Connection) -> None:
        db.execute("CREATE TABLE IF NOT EXISTS history "
                   "(key TEXT PRIMARY KEY, stamp REAL NOT NULL, expires REAL NOT NULL, urls TEXT NOT NULL)")

    def recover(self, platform: str, query: str, mode: str, limit: int, hours: int) -> List[NormalizedItem]:
        try:
            if not self.path.exists() or not 1 <= hours <= 168:
                return []
            now = time.time()
            with closing(self._open()) as db, db:
                self._history_table(db)
                db.execute("DELETE FROM history WHERE expires<=?", (now,))
                row = db.execute("SELECT stamp,urls FROM history WHERE key=? AND stamp<=? AND stamp>?",
                                 (self._key(platform, query, mode), now, now - hours * 3600)).fetchone()
            if not row:
                return []
            stamp = datetime.fromtimestamp(row[0], timezone.utc).isoformat(timespec="seconds")
            urls = json.loads(row[1])
            if not isinstance(urls, list):
                return []
            links = []
            seen = set()
            for u in urls[:50]:
                if len(links) >= limit:
                    break
                if not self._cacheable(u, platform, mode):
                    continue
                from .discovery import _content_identity
                identity = _content_identity(u, platform)
                if identity in seen:
                    continue
                seen.add(identity)
                extra: Dict[str, Any] = {"content_scope": "historical_link", "cached_at": stamp,
                                         "query_match": "unverified"}
                if platform == "reddit":
                    extra["non_commercial_only"] = True
                links.append(NormalizedItem("social", "social_free", platform, "search_hit", u,
                                            fetched_at=stamp, extra=extra))
            return links
        except _STATE_ERRORS + (TypeError,):
            self.degraded = True
            return []
