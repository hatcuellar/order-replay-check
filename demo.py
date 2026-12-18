"""Run a synthetic failure, retry and reversal. No network or persistent files."""

from contextlib import closing
from dataclasses import replace

from order_check import Conflict, Line, Order, load_orders, open_store, read_order, undo


def main():
    old = Order("B", "EUR", 750, (Line("goods", 900), Line("credit", -150)))
    fresh = Order("A", "JPY", 200, (Line("goods", 200),))
    changed = replace(old, lines=(Line("goods", 950), Line("credit", -200)))
    with closing(open_store()) as db:
        load_orders(db, [old])
        try:
            load_orders(db, [fresh, changed])
        except Conflict as error:
            print(f"Rejected: {error}")
        else:
            raise RuntimeError("The inconsistent batch was accepted")
        print("Earlier insert rolled back:", read_order(db, "A") is None)

        result = load_orders(db, [fresh, old, fresh])
        print(
            f"New {result.new}, existing {result.existing}, repeated in file {result.repeated}"
        )
        print("Unique input totals in minor units:", result.totals)
        replay = load_orders(db, [old, fresh])
        print(
            f"Replayed in reverse order: {replay.new} new, {replay.existing} existing"
        )
        if result.receipt is None:
            raise RuntimeError("Expected one new order")
        undo(db, result.receipt)
        print(
            "After undo:",
            [row[0] for row in db.execute("SELECT ref FROM orders ORDER BY ref")],
        )


if __name__ == "__main__":
    main()
