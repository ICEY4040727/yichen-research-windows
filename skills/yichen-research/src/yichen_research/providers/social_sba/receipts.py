"""A small local journal of unresolved CLI submissions.

Stores fingerprints, operation and batch IDs, gap action and selected positions.
Settled gap bindings persist separately from unresolved submissions. Each purchase
also keeps the time it was delivered. An approval issued before that time, or while
the purchase is still undelivered, reads the batch back, whichever process delivered
it and in whatever order they ran. Fresh data needs an approval issued afterwards.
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
import time
from typing import Any, Dict, Iterator, List, Optional, Tuple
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


class Unrecorded(Exception):
    """The journal cannot vouch that this request was not delivered already. Nothing may be bought on this approval."""

    def __init__(self, message: str, code: str = "quote_expired"):
        super().__init__(message)
        self.code = code


KEPT = 30 * 86400     # deliveries stay on record long after any approval that could be served by them
UNREAD = 2 * 86400    # an unread order of an earlier release stops other purchases for this long at most
IN_FLIGHT = 900       # a submission without a batch after this long is no longer being answered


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
            earlier = {name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            conn.execute("""CREATE TABLE IF NOT EXISTS pending (
                account TEXT, fingerprint TEXT, operation TEXT, batch_id TEXT,
                PRIMARY KEY (account, fingerprint))""")
            conn.execute("""CREATE TABLE IF NOT EXISTS gap_history (
                account TEXT, replay TEXT, batch TEXT, details TEXT,
                PRIMARY KEY(account,replay), UNIQUE(account,batch))""")
            # One batch has one first approval above. Another approval that recovers it by ID points here.
            conn.execute("""CREATE TABLE IF NOT EXISTS gap_alias (
                account TEXT, replay TEXT, batch TEXT, details TEXT,
                PRIMARY KEY(account,replay))""")
            # What was actually bought, by its request and without the idempotency key. ``origin`` is "order" for a
            # submission of this release, "legacy" for a receipt an earlier release left, "named" for a batch a
            # caller pointed at. ``approval`` is the confirmation that made an order.
            conn.execute("""CREATE TABLE IF NOT EXISTS purchases (
                account TEXT, operation TEXT, fingerprint TEXT, batch TEXT, delivered REAL,
                origin TEXT, approval TEXT, created REAL,
                PRIMARY KEY(account,operation,fingerprint))""")
            conn.execute("CREATE TABLE IF NOT EXISTS journal (name TEXT PRIMARY KEY, value REAL)")
            now = time.time()
            if "purchases" not in earlier:
                # Deliveries are recorded from this moment. A journal that already held receipts may have
                # delivered a purchase nobody wrote down, so it cannot vouch for an approval issued before now.
                conn.execute("INSERT OR IGNORE INTO journal VALUES ('recording_since', ?)",
                             (now if "pending" in earlier else 0.0,))
            # A receipt without a purchase was written by an earlier release, before or after this one first ran.
            # Take it on record at once: that release may answer or deliver it without telling this journal.
            for row in conn.execute(
                    "SELECT account, operation, fingerprint, batch_id FROM pending p WHERE NOT EXISTS "
                    "(SELECT 1 FROM purchases q WHERE q.account=p.account AND q.operation=p.operation)").fetchall():
                conn.execute("INSERT OR IGNORE INTO purchases VALUES (?,?,?,?,NULL,'legacy',NULL,?)", (*row, now))
            theirs = ("FROM pending p WHERE p.account=purchases.account AND p.operation=purchases.operation "
                      "AND p.batch_id IS NOT NULL")
            conn.execute(f"UPDATE purchases SET batch=(SELECT batch_id {theirs}) WHERE origin='legacy' AND batch IS NULL "
                         f"AND EXISTS (SELECT 1 {theirs})")
            # One that never got its batch, and whose receipt is gone, has nothing left to tell.
            conn.execute("DELETE FROM purchases WHERE origin='legacy' AND batch IS NULL AND created<? AND NOT EXISTS (SELECT 1 "
                         "FROM pending p WHERE p.account=purchases.account AND p.operation=purchases.operation)",
                         (now - 2 * IN_FLIGHT,))
            yield conn

    def _bound(self, db: sqlite3.Connection, replay: str):
        for table in ("gap_history", "gap_alias"):
            row = db.execute(f"SELECT batch,details FROM {table} WHERE account=? AND replay=?",
                             (self.account, replay)).fetchone()
            if row:
                return row
        return None

    def gap(self, *, batch=None, replay=None):
        with self._transaction() as db:
            row = db.execute("SELECT batch,details FROM gap_history WHERE account=? AND (batch=? OR replay=?)",
                             (self.account, batch, replay)).fetchone()
            if not row and replay is not None:
                row = self._bound(db, replay)
            return (row[0], json.loads(row[1])) if row else None

    @staticmethod
    def fingerprint(action: str, targets: list, params: Dict[str, Any]) -> str:
        # Keep the original wire fingerprint compatible with existing pending rows.
        data = [action, targets, {k: v for k, v in params.items() if k not in {"wait", "timeout"}}]
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

    @classmethod
    def names(cls, action: str, targets: list, params: Dict[str, Any], expected: Optional[str] = None) -> List[str]:
        """Every name one purchase goes by, whatever key it is ordered under.

        First its targets in any order: two reviews can list the same ones differently. Then the targets as
        they were sent, which is how an earlier release wrote it down. Last what the service resolved them
        to when it quoted them: two spellings of one target are one purchase. The options that change the
        delivery are part of every name.
        """
        plain = dict(params, idempotency_key=None)
        ordered = sorted(targets, key=lambda target: json.dumps(target, sort_keys=True))
        found = [cls.fingerprint(action, ordered, plain), cls.fingerprint(action, targets, plain)]
        if expected:
            found.append("quoted:" + cls.fingerprint(action, [expected], plain))
        return list(dict.fromkeys(found))

    @staticmethod
    def _recorded(names: List[str]) -> List[str]:
        """What a purchase is written under: the order-free name and the resolved one. The name as sent is only read."""
        return list(dict.fromkeys((names[0], names[-1] if names[-1].startswith("quoted:") else names[0])))

    def _find(self, db: sqlite3.Connection, fingerprint: str):
        return db.execute("SELECT operation, batch_id FROM pending WHERE account=? AND fingerprint=?",
                          (self.account, fingerprint)).fetchone()

    def lookup(self, fingerprint: str) -> Optional[Tuple[str, Optional[str]]]:
        if not (self.directory / "paid-batches.sqlite3").exists():
            return None
        with self._transaction() as db:
            return self._find(db, fingerprint)

    def may_settle(self, operation: str, approval: str, earlier_key: str) -> bool:
        """Whether naming a batch may close this submission that has none yet.

        The confirmation that made it may. Anyone else may only once it can no longer be in flight.
        An earlier release wrote nothing but the receipt, under the key of its plan.
        """
        with self._transaction() as db:
            made = db.execute("SELECT approval, created FROM purchases WHERE account=? AND operation=? AND origin='order'",
                              (self.account, operation)).fetchall()
            if made:
                return any(maker == approval or created < time.time() - IN_FLIGHT for maker, created in made)
            mine = self._find(db, earlier_key)
            return bool(mine and mine[0] == operation)

    def made(self, operation: str, approval: str) -> bool:
        """Whether this confirmation made the submission."""
        with self._transaction() as db:
            return bool(db.execute("SELECT 1 FROM purchases WHERE account=? AND operation=? AND origin='order' AND approval=?",
                                   (self.account, operation, approval)).fetchone())

    def bought_elsewhere(self, batch_id: str, operation: str) -> bool:
        """Whether the journal already holds this batch as the outcome of another submission.

        A purchase or a receipt of another operation says so. So does a plan bound to the batch
        when nothing shows that a caller merely pointed at it.
        """
        with self._transaction() as db:
            def any_row(sql, *values):
                return db.execute(sql, (self.account, batch_id, *values)).fetchone()
            return bool(
                any_row("SELECT 1 FROM purchases WHERE account=? AND batch=? AND origin!='named' AND operation!=?", operation)
                or any_row("SELECT 1 FROM pending WHERE account=? AND batch_id=? AND operation!=?", operation)
                or (any_row("SELECT 1 FROM gap_history WHERE account=? AND batch=?")
                    and not any_row("SELECT 1 FROM purchases WHERE account=? AND batch=? AND origin='named'")))

    def serving(self, names: List[str], issued: float) -> bool:
        """Whether a purchase on record serves an approval issued at that time. Only a hint: reserve decides."""
        if not (self.directory / "paid-batches.sqlite3").exists():
            return False
        with self._transaction() as db:
            return bool(db.execute(
                f"SELECT 1 FROM purchases WHERE account=? AND fingerprint IN ({','.join('?' * len(names))}) "
                "AND batch IS NOT NULL AND (delivered IS NULL OR delivered>=?)", (self.account, *names, issued)).fetchone())

    def reserve(self, action: str, targets: list, params: Dict[str, Any], *, original: Optional[str] = None, gap=None,
                issued: Optional[float] = None, approval: Optional[str] = None) -> Tuple[str, Optional[str], bool]:
        """Atomically bind the original auto request and the actual paid subset to one operation.

        ``issued`` is when the approval behind this request was issued, in whole seconds. A purchase
        of the same request that is still undelivered, or was delivered at or after that second,
        already serves it: the approval existed while that purchase was under way. A submission of
        the same request whose batch is not written down yet stops it as unconfirmed.
        The check shares this transaction with the reservation.
        """
        fingerprint = self.fingerprint(action, targets, params)
        names = self.names(action, targets, params, (gap or {}).get("expected"))
        marks = ",".join("?" * len(names))
        now = time.time()
        with self._transaction() as db:
            if gap:
                saved = self._bound(db, gap["key"])
                if saved:
                    return "", saved[0], False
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
            if issued is not None:
                under_way = db.execute(
                    f"SELECT operation, batch, delivered FROM purchases WHERE account=? AND fingerprint IN ({marks}) "
                    "AND (delivered IS NULL OR delivered>=?)", (self.account, *names, issued)).fetchall()
                # Still undelivered first, then the latest delivery.
                served = sorted((row for row in under_way if row[1]), key=lambda row: (row[2] is not None, -(row[2] or 0)))
                if served:
                    return served[0][0], served[0][1], False
                if under_way:  # accepted under another key, its batch not written down yet
                    return under_way[0][0], None, False
                # A receipt of an earlier release names its request only if it was a supplement: those are bound
                # to their plan. An order under the caller's own key, placed directly or by the auto tier, left
                # receipts nobody can read the request from. While one is unread, or was read after this approval,
                # nothing can be vouched for.
                earlier = "SELECT batch FROM purchases p WHERE account=? AND origin='legacy' AND "
                single = (earlier + "batch IS NOT NULL AND batch NOT IN "
                          "(SELECT batch FROM gap_history h WHERE h.account=p.account) AND ")
                unread = sorted({row[0] for row in db.execute(
                    single + "delivered IS NULL AND created>?", (self.account, now - UNREAD))})
                if unread:
                    raise Unrecorded("Orders placed with an earlier release are not delivered yet and cannot be matched "
                                     "to this request: " + ", ".join(unread[:5]) + ". Read each with `batch ID --wait`, "
                                     "then obtain a fresh quote.", code="reconcile_required")
                # One without a batch may still be answered for a while. Nobody can read it yet.
                if db.execute(earlier + "batch IS NULL AND created>?", (self.account, now - IN_FLIGHT)).fetchone():
                    raise Unrecorded("An order placed with an earlier release has not been answered yet. Check the account, "
                                     "wait a quarter of an hour, then obtain a fresh quote.", code="reconcile_required")
                began = db.execute("SELECT value FROM journal WHERE name='recording_since'").fetchone()
                if ((began and issued < began[0]) or db.execute(single + "delivered>=?", (self.account, issued)).fetchone()
                        or db.execute(earlier + "batch IS NULL AND created>?", (self.account, issued - IN_FLIGHT)).fetchone()):
                    # Nothing on record serves this approval, and it is older than what the records can tell.
                    raise Unrecorded("This journal cannot tell what was delivered before the quote was issued. "
                                     "Obtain a fresh quote before approval.")
            operation = "yrs-" + uuid.uuid4().hex
            for identity in {fingerprint, original or fingerprint}:
                db.execute("INSERT INTO pending VALUES (?,?,?,NULL)", (self.account, identity, operation))
            for written in self._recorded(names):
                db.execute("INSERT INTO purchases VALUES (?,?,?,NULL,NULL,'order',?,?)",
                           (self.account, operation, written, approval, now))
            return operation, None, True

    def acknowledge(self, operation: str, batch_id: str, gap=None) -> None:
        """Write down the batch of a submission. The purchase is recorded whatever happens to the plan's binding."""
        with self._transaction() as db:
            db.execute("UPDATE pending SET batch_id=? WHERE account=? AND operation=?",
                       (batch_id, self.account, operation))
            db.execute("UPDATE purchases SET batch=? WHERE account=? AND operation=? AND batch IS NULL",
                       (batch_id, self.account, operation))
            if gap and not self._bound(db, gap["key"]):
                # A batch has one first approval. Another approval that names the same batch is kept beside it.
                taken = db.execute("SELECT 1 FROM gap_history WHERE account=? AND batch=?",
                                   (self.account, batch_id)).fetchone()
                db.execute(f"INSERT INTO {'gap_alias' if taken else 'gap_history'} VALUES (?,?,?,?)",
                           (self.account, gap["key"], batch_id, json.dumps(gap, sort_keys=True)))

    def name(self, batch_id: str, names: List[str]) -> None:
        """A caller points at a batch for a request. Put it on record before it is read, so nobody buys it meanwhile."""
        with self._transaction() as db:
            rows = db.execute("SELECT fingerprint, origin FROM purchases WHERE account=? AND batch=?",
                              (self.account, batch_id)).fetchall()
            bought = {fingerprint for fingerprint, origin in rows if origin != "named"}
            if bought and not bought.intersection(names):
                # The journal remembers what this batch was bought for. It was not this request.
                # What another caller only claimed about it settles nothing either way.
                raise sqlite3.IntegrityError("Conflicting supplement receipt")
            if not {fingerprint for fingerprint, _ in rows}.intersection(names):
                # A batch some plan is bound to was a real supplement, whatever release bought it. Only one that
                # nothing here knows is a mere claim, to be dropped if it does not hold.
                bound = db.execute("SELECT 1 FROM gap_history WHERE account=? AND batch=?", (self.account, batch_id)).fetchone()
                # Under the same names as an order, so another spelling of the same target finds it too.
                for claimed in self._recorded(names):
                    db.execute("INSERT OR REPLACE INTO purchases VALUES (?,?,?,?,NULL,?,NULL,?)",
                               (self.account, batch_id, claimed, batch_id, "legacy" if bound else "named", time.time()))

    def forget(self, batch_id: str, names: List[str]) -> None:
        """Drop a batch that a caller only named for this request and that did not hold. A delivered one is evidence."""
        with self._transaction() as db:
            db.execute(f"DELETE FROM purchases WHERE account=? AND batch=? AND fingerprint IN ({','.join('?' * len(names))}) "
                       "AND origin='named' AND delivered IS NULL", (self.account, batch_id, *names))

    def on_delivery(self, *, operation: Optional[str] = None, batch_id: Optional[str] = None) -> None:
        pending = _delivery.get()
        if pending is None:
            self.resolve(operation=operation, batch_id=batch_id)
        else:
            pending.append((self, operation, batch_id))

    def resolve(self, *, operation: Optional[str] = None, batch_id: Optional[str] = None) -> None:
        now = time.time()
        with self._transaction() as db:
            if batch_id:
                db.execute("UPDATE purchases SET delivered=? WHERE account=? AND batch=? AND delivered IS NULL",
                           (now, self.account, batch_id))
            elif operation:
                # Refused before the service accepted it: nothing was bought.
                db.execute("DELETE FROM purchases WHERE account=? AND operation=? AND batch IS NULL",
                           (self.account, operation))
            db.execute("DELETE FROM pending WHERE account=? AND (operation=? OR batch_id=?)",
                       (self.account, operation, batch_id))
            db.execute("DELETE FROM purchases WHERE account=? AND delivered<?", (self.account, now - KEPT))
