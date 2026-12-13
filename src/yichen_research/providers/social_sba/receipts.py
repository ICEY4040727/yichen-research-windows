"""A small local journal of unresolved CLI submissions.

Only fingerprints, random operation IDs and server-issued batch IDs are stored.
The transaction ends before any network I/O. A second worker can resume a
known batch but cannot submit the same unresolved request again.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from contextvars import ContextVar
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any, Dict, Iterator, Optional, Tuple
import uuid


# Only the CLI has an additional delivery boundary after the provider returns.
# Keep the durable receipt until the output is flushed AND the cursor is saved.
# This queue is invocation-local. Never defer a rejected preflight or hold a DB
# transaction during network I/O, parsing or output.
_delivery = ContextVar("research_delivery", default=None)


@contextmanager
def cli_delivery():
    token = _delivery.set([])
    try:
        yield
    finally:
        _delivery.reset(token)


def confirm_delivery() -> bool:
    pending = _delivery.get()
    ok = True
    while pending:
        store, operation, batch_id = pending.pop()
        try:
            store.resolve(operation=operation, batch_id=batch_id)
        except (OSError, sqlite3.Error):
            ok = False
    return ok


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

    @staticmethod
    def fingerprint(action: str, targets: list, params: Dict[str, Any]) -> str:
        # Keep the original wire fingerprint compatible with existing pending rows.
        data = [action, targets, {k: v for k, v in params.items() if k not in {"wait", "timeout"}}]
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

    def _find(self, db: sqlite3.Connection, fingerprint: str):
        return db.execute("SELECT operation, batch_id FROM pending WHERE account=? AND fingerprint=?",
                          (self.account, fingerprint)).fetchone()

    def lookup(self, fingerprint: str) -> Optional[Tuple[str, Optional[str]]]:
        if not (self.directory / "paid-batches.sqlite3").exists():
            return None
        with self._transaction() as db:
            return self._find(db, fingerprint)

    def reserve(self, action: str, targets: list, params: Dict[str, Any], *,
                original: Optional[str] = None) -> Tuple[str, Optional[str], bool]:
        """Atomically bind the original auto request and the actual paid subset to one operation."""
        fingerprint = self.fingerprint(action, targets, params)
        with self._transaction() as db:
            # Another worker may have submitted while we were trying free routes.
            if original and original != fingerprint:
                active = self._find(db, original)
                if active:
                    return active[0], active[1], False
            old = self._find(db, fingerprint)
            if old:
                if original and original != fingerprint:
                    db.execute("INSERT INTO pending VALUES (?,?,?,?)", (self.account, original, *old))
                return old[0], old[1], False
            operation = "yrs-" + uuid.uuid4().hex
            for identity in {fingerprint, original or fingerprint}:
                db.execute("INSERT INTO pending VALUES (?,?,?,NULL)", (self.account, identity, operation))
            return operation, None, True

    def acknowledge(self, operation: str, batch_id: str) -> None:
        with self._transaction() as db:
            db.execute("UPDATE pending SET batch_id=? WHERE account=? AND operation=?",
                       (batch_id, self.account, operation))

    def on_delivery(self, *, operation: Optional[str] = None, batch_id: Optional[str] = None) -> None:
        pending = _delivery.get()
        if pending is None:
            self.resolve(operation=operation, batch_id=batch_id)
        else:
            pending.append((self, operation, batch_id))

    def resolve(self, *, operation: Optional[str] = None, batch_id: Optional[str] = None) -> None:
        with self._transaction() as db:
            db.execute("DELETE FROM pending WHERE account=? AND (operation=? OR batch_id=?)",
                       (self.account, operation, batch_id))
