import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from threading import Barrier

from order_check import Conflict, Line, Order, load_orders, open_store, read_order, undo

ORDER = Order("B", "EUR", 750, (Line("1", 900), Line("2", -150)))
OTHER = Order("A", "JPY", 200, (Line("1", 200),))
SWAPPED = replace(ORDER, lines=(Line("1", -150), Line("2", 900)))


def snapshot(db):
    return (
        db.execute("SELECT * FROM orders ORDER BY ref").fetchall(),
        db.execute("SELECT * FROM lines ORDER BY parent, ref").fetchall(),
    )


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.db = open_store()
        self.addCleanup(self.db.close)

    def test_duplicates_replays_and_currencies(self):
        flipped = replace(ORDER, lines=ORDER.lines[::-1])
        first = load_orders(self.db, [ORDER, OTHER, flipped])
        self.assertEqual((first.new, first.existing, first.repeated), (2, 0, 1))
        self.assertEqual(first.totals, {"EUR": 750, "JPY": 200})
        before = snapshot(self.db)
        replay = load_orders(self.db, [flipped, OTHER])
        self.assertEqual((replay.new, replay.existing, replay.repeated), (0, 2, 0))
        self.assertIsNone(replay.receipt)
        self.assertEqual(first.totals, replay.totals)
        self.assertEqual(snapshot(self.db), before)

    def test_equal_totals_can_hide_a_change_in_line_identity(self):
        with self.assertRaisesRegex(Conflict, "conflicting versions"):
            load_orders(self.db, [ORDER, SWAPPED])
        self.assertEqual(snapshot(self.db), ([], []))

    def test_late_conflict_rolls_back_an_earlier_insert(self):
        load_orders(self.db, [ORDER])
        before = snapshot(self.db)
        for changed in [SWAPPED, replace(ORDER, currency="USD")]:
            with self.assertRaisesRegex(Conflict, "stored header"):
                load_orders(self.db, [OTHER, changed])
            self.assertEqual(snapshot(self.db), before)
            self.assertFalse(self.db.in_transaction)

    def test_incomplete_or_ambiguous_orders_are_rejected(self):
        for bad in [
            replace(ORDER, total=749),
            replace(ORDER, total=0, lines=()),
            replace(ORDER, key=""),
            replace(ORDER, currency="eur"),
            replace(ORDER, total=0, lines=(Line("1", 50), Line("1", -50))),
            replace(ORDER, total=0, lines=(Line("", 0),)),
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                load_orders(self.db, [OTHER, bad])
        self.assertEqual(snapshot(self.db), ([], []))

    def test_no_implicit_conversions(self):
        for value in (True, 1.0, "1", 2**63, -(2**63) - 1):
            with self.subTest(value=value), self.assertRaises(ValueError):
                load_orders(self.db, [Order("bad", "EUR", 1, (Line("1", value),))])

    def test_same_amount_distinct_lines_are_not_duplicates(self):
        split = Order("X", "EUR", 100, (Line("1", 50), Line("2", 50)))
        load_orders(self.db, [split])
        self.assertEqual(read_order(self.db, "X"), split)

    def test_undo_keeps_preexisting_orders_and_removes_only_new_lines(self):
        load_orders(self.db, [ORDER])
        before = snapshot(self.db)
        report = load_orders(self.db, [ORDER, OTHER])
        self.assertEqual(report.receipt.inserted, (OTHER,))
        undo(self.db, report.receipt)
        self.assertEqual(snapshot(self.db), before)
        with self.assertRaises(Conflict):
            undo(self.db, report.receipt)

    def test_undo_stops_on_later_edits(self):
        report = load_orders(self.db, [ORDER, OTHER])
        self.db.execute("UPDATE lines SET amount = 5 WHERE parent = 'B' AND ref = '1'")
        before = snapshot(self.db)
        with self.assertRaises(Conflict):
            undo(self.db, report.receipt)
        self.assertEqual(snapshot(self.db), before)

    def test_foreign_keys_and_transaction_ownership(self):
        self.db.execute("PRAGMA foreign_keys=OFF")
        with self.assertRaises(RuntimeError):
            load_orders(self.db, [OTHER])
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("BEGIN")
        with self.assertRaises(RuntimeError):
            load_orders(self.db, [OTHER])
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()

    def test_storage_error_cannot_commit_a_partial_order(self):
        self.db.execute("""CREATE TRIGGER reject_line BEFORE INSERT ON lines
            WHEN NEW.ref='2' BEGIN SELECT RAISE(ABORT, 'fixture failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            load_orders(self.db, [OTHER, ORDER])
        self.assertEqual(snapshot(self.db), ([], []))

    def test_replayed_after_a_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "orders.db")
            with closing(open_store(path)) as writer:
                result = load_orders(writer, [ORDER])
            with closing(open_store(path)) as reader:
                self.assertEqual(load_orders(reader, [ORDER]).existing, 1)
                undo(reader, result.receipt)
                self.assertEqual(snapshot(reader), ([], []))

    def test_two_writers_racing_on_one_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "orders.db")
            ready = Barrier(2, timeout=10)

            def run():
                with closing(open_store(path)) as db:
                    ready.wait()
                    return load_orders(db, [ORDER]).new

            with ThreadPoolExecutor(max_workers=2) as pool:
                tasks = [pool.submit(run) for _ in range(2)]
                self.assertEqual(sorted(task.result() for task in tasks), [0, 1])
            with closing(open_store(path)) as db:
                self.assertEqual(read_order(db, ORDER.key), ORDER)
                self.assertEqual(
                    db.execute("PRAGMA integrity_check").fetchone(), ("ok",)
                )
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
