"""An insert-only importer of complete order snapshots. One source per database."""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import uuid4


class Conflict(ValueError):
    """The same identity has two incompatible states."""


@dataclass(frozen=True)
class Line:
    key: str
    amount: int  # signed minor units, including any allocated taxes


@dataclass(frozen=True)
class Order:
    key: str
    currency: str
    total: int
    lines: tuple[Line, ...]


@dataclass(frozen=True)
class Receipt:
    batch: str
    inserted: tuple[Order, ...]


@dataclass(frozen=True)
class Report:
    new: int
    existing: int
    repeated: int
    totals: dict[str, int]  # once per distinct input order, including replays
    receipt: Receipt | None


def _check_key(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", value):
        raise ValueError("Invalid source key")


def _check_amount(value: int) -> None:
    # bool is an int subclass and silently binds to 0 or 1 in SQLite.
    if type(value) is not int or not -(2**63) <= value < 2**63:
        raise ValueError("Expected a signed 64-bit integer in minor units")


def _canonical(order: Order) -> Order:
    _check_key(order.key)
    if not isinstance(order.currency, str) or not re.fullmatch(
        "[A-Z]{3}", order.currency
    ):
        raise ValueError("Expected a three-letter currency code")
    _check_amount(order.total)
    if not isinstance(order.lines, tuple) or not order.lines:
        raise ValueError(f"{order.key}: empty order")
    seen = set()
    for line in order.lines:
        _check_key(line.key)
        _check_amount(line.amount)
        if line.key in seen:
            raise Conflict(f"{order.key}: repeated line key {line.key}")
        seen.add(line.key)
    if sum(line.amount for line in order.lines) != order.total:
        raise ValueError(f"{order.key}: header total differs from its lines")
    return Order(
        order.key,
        order.currency,
        order.total,
        tuple(sorted(order.lines, key=lambda x: x.key)),
    )


def open_store(path: str = ":memory:") -> sqlite3.Connection:
    """Open a dedicated demo store. The caller closes the connection."""
    db = sqlite3.connect(path, isolation_level=None)
    try:
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS orders (
                ref TEXT PRIMARY KEY NOT NULL,
                currency TEXT NOT NULL,
                total INTEGER NOT NULL,
                batch TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS by_batch ON orders(batch);
            CREATE TABLE IF NOT EXISTS lines (
                parent TEXT NOT NULL REFERENCES orders(ref) ON DELETE CASCADE,
                ref TEXT NOT NULL,
                amount INTEGER NOT NULL,
                PRIMARY KEY (parent, ref)
            );
        """)
        return db
    except BaseException:
        db.close()
        raise


@contextmanager
def _write(db: sqlite3.Connection) -> Iterator[None]:
    # Take the writer lock before checking for prior imports. Never commit a caller's work.
    if db.in_transaction or db.execute("PRAGMA foreign_keys").fetchone() != (1,):
        raise RuntimeError(
            "Use an idle open_store connection with foreign keys enabled"
        )
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def read_order(db: sqlite3.Connection, key: str) -> Order | None:
    rows = db.execute(
        """SELECT o.currency, o.total, l.ref, l.amount
           FROM orders AS o LEFT JOIN lines AS l ON l.parent = o.ref
           WHERE o.ref = ? ORDER BY l.ref""",
        (key,),
    ).fetchall()
    if not rows:
        return None
    lines = tuple(Line(ref, amount) for _, _, ref, amount in rows if ref is not None)
    return Order(key, rows[0][0], rows[0][1], lines)


def load_orders(db: sqlite3.Connection, orders: Iterable[Order]) -> Report:
    """Commit a small batch in full or reject it. No upserts or partial replacements."""
    unique: dict[str, Order] = {}
    repeated = 0
    for raw in orders:
        order = _canonical(raw)
        if order.key in unique:
            if unique[order.key] != order:
                raise Conflict(f"{order.key}: conflicting versions in input")
            repeated += 1
        else:
            unique[order.key] = order

    batch = uuid4().hex
    totals: Counter[str] = Counter()
    inserted = []
    with _write(db):
        for key in sorted(unique):
            order = unique[key]
            totals[order.currency] += order.total
            old = read_order(db, key)
            if old is not None:
                if old != order:
                    raise Conflict(f"{key}: stored header or lines differ")
                continue
            db.execute(
                "INSERT INTO orders VALUES (?, ?, ?, ?)",
                (key, order.currency, order.total, batch),
            )
            db.executemany(
                "INSERT INTO lines VALUES (?, ?, ?)",
                ((key, line.key, line.amount) for line in order.lines),
            )
            if read_order(db, key) != order:
                raise Conflict(f"{key}: write verification failed")
            inserted.append(order)
    receipt = Receipt(batch, tuple(inserted)) if inserted else None
    return Report(
        len(inserted), len(unique) - len(inserted), repeated, dict(totals), receipt
    )


def undo(db: sqlite3.Connection, receipt: Receipt) -> None:
    """Reverse only unchanged inserts from this receipt, or change nothing."""
    with _write(db):
        rows = db.execute(
            "SELECT ref FROM orders WHERE batch = ? ORDER BY ref", (receipt.batch,)
        )
        current = tuple(read_order(db, key) for (key,) in rows)
        if not current or current != receipt.inserted:
            raise Conflict("Batch was changed, removed or already reversed")
        db.execute("DELETE FROM orders WHERE batch = ?", (receipt.batch,))
