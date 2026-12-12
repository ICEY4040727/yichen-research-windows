"""A small local journal of unresolved CLI submissions.

Only fingerprints, random operation IDs and server-issued batch IDs are stored.
The transaction ends before any network I/O. A second worker can resume a
known batch but cannot submit the same unresolved request again.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any, Dict, Iterator, Optional, Tuple
import uuid


class ReceiptStore:
    def __init__(self, directory: Path, api_key: str):
        self.directory = directory
        self.account = hashlib.sha256(api_key.encode()).hexdigest()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        db = self.directory / "paid-batches.sqlite3"
        with closing(sqlite3.connect(str(db), timeout=5)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("""CREATE TABLE IF NOT EXISTS pending (
                account TEXT, fingerprint TEXT, operation TEXT, batch_id TEXT,
                PRIMARY KEY (account, fingerprint))""")
            yield conn

    def reserve(self, action: str, targets: list, params: Dict[str, Any]) -> Tuple[str, Optional[str], bool]:
        # Poll and wait choices do not change the work requested.
        data = [action, targets, {k: v for k, v in params.items() if k not in {"wait", "timeout"}}]
        fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        with self._transaction() as db:
            old = db.execute("SELECT operation, batch_id FROM pending WHERE account=? AND fingerprint=?",
                             (self.account, fingerprint)).fetchone()
            if old:
                return old[0], old[1], False
            operation = "yrs-" + uuid.uuid4().hex
            db.execute("INSERT INTO pending VALUES (?,?,?,NULL)", (self.account, fingerprint, operation))
            return operation, None, True

    def acknowledge(self, operation: str, batch_id: str) -> None:
        with self._transaction() as db:
            db.execute("UPDATE pending SET batch_id=? WHERE account=? AND operation=?",
                       (batch_id, self.account, operation))

    def resolve(self, *, operation: Optional[str] = None, batch_id: Optional[str] = None) -> None:
        with self._transaction() as db:
            db.execute("DELETE FROM pending WHERE account=? AND (operation=? OR batch_id=?)",
                       (self.account, operation, batch_id))
