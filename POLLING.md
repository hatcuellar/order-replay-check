# Five orders in the source, two in the report

At 10:00, a sales export contains order B for €7.50. At 10:01, the
next poll picks up E for €3.00. The importer accepts it. Run the poll
again and the destination still has just two orders for €10.50.

The five orders add up to €23.00.

The [replay check](README.md) in this repository can tell us whether
we applied B and E twice. How would we know that A, C and D never
reached the importer?

## Reconstruct the two polls

Suppose a shop stamps each order when a terminal records it. The
terminal can upload the order later. To keep the example small, the
timestamps below count seconds after 09:50. Every amount is in euro
cents. These orders are immutable.

| Order | Recorded at | Timestamp | First visible to the poller | Cents |
|:--|:--|--:|:--|--:|
| B | 10:00:00 | 600 | First poll | 750 |
| A | 10:00:00 | 600 | Second poll | 450 |
| C | 09:59:59 | 599 | Second poll | 200 |
| D | 09:59:57 | 597 | Second poll | 600 |
| E | 10:00:01 | 601 | Second poll | 300 |

The first poll saves the last pair it read, `(600, 'B')`. On the
second poll the query resumes after that pair.

```sql
SELECT recorded, id, cents
FROM orders
WHERE (recorded, id) > (600, 'B')
ORDER BY recorded, id
```

[SQLite compares the two fields from left to right](https://www.sqlite.org/rowvalue.html).
C and D have smaller timestamps. A ties on time, then sorts before B.
Only E qualifies.

An ID breaks ties when paging through a fixed set of rows. A new row
can appear on a page we have already read. Change A's ID to Z in the
example below and the same query picks it up, even though its arrival
time hasn't changed.

## Run four second polls from the same checkpoint

Save this block as `poll.py` and run `python3 poll.py` with Python 3.10
or later and SQLite 3.15 or later. It uses
Python's [sqlite3 module](https://docs.python.org/3/library/sqlite3.html)
and a private in-memory database. Each trial starts with a fresh copy
of the first result. The four trials are alternatives.

```python
import sqlite3

source = sqlite3.connect(":memory:")
source.execute("""
    CREATE TABLE orders (
        recorded INTEGER NOT NULL,
        id TEXT PRIMARY KEY NOT NULL,
        cents INTEGER NOT NULL
    )
""")
source.execute("INSERT INTO orders VALUES (600, 'B', 750)")
first = source.execute("SELECT recorded, id, cents FROM orders").fetchone()
stamp, last_id, paid = first
source.executemany("INSERT INTO orders VALUES (?, ?, ?)", [
    (600, "A", 450), (599, "C", 200), (597, "D", 600), (601, "E", 300)
])
truth = dict(source.execute("SELECT id, cents FROM orders"))


def poll(label, predicate, parameters):
    dest = {last_id: paid}
    query = "SELECT id, cents FROM orders WHERE " + predicate
    repeated = 0
    for key, amount in source.execute(query + " ORDER BY recorded, id", parameters):
        if key in dest:
            if amount != dest[key]:
                raise ValueError(f"Different amount for {key}")
            repeated += 1
        else:
            dest[key] = amount
    missed = "".join(sorted(truth.keys() - dest.keys())) or "-"
    gap = sum(truth.values()) - sum(dest.values())
    print(label, len(dest), repeated, missed, gap)


print("rule orders repeats missing gap_cents")
poll("pair", "(recorded, id) > (?, ?)", (stamp, last_id))
for seconds in (0, 1, 3):
    poll(f"{seconds}s", "recorded >= ?", (stamp - seconds,))
source.close()
```

The predicates are fixed in the script. It binds the data separately.
The full source read that creates `truth` is our independent check.
Remove that check and the first trial looks like an uneventful load.

```text
rule orders repeats missing gap_cents
pair 2 0 ACD 1250
0s 3 1 CD 800
1s 4 1 D 600
3s 5 1 - 0
```

## What does one extra read buy?

Including timestamp 600 recovers A. It also brings B back, so the
destination needs a way to recognise a replay. Moving the lower bound
to 599 recovers C. To pick up D in this poll, the query must include
597. In this tiny example each overlap reads exactly one old order.

Now imagine the terminal uploads D **one poll later**. By then the
checkpoint has advanced to E at 601. The same three-second overlap
starts at 598 and skips D. The relevant distance is from the saved
checkpoint when D first becomes visible to D's own timestamp. A gap
of four seconds is enough to defeat the rule that passed the test.

## Choosing a recovery policy

For an append-only export, ask the source owner for a bound on that
distance. Check that the timestamp precision and clock behaviour are
part of the answer. An inclusive overlap can cover that bound if every
row in the interval gets read and replays are safe. Keep a separate
cursor for paging each interval. Repeatedly reading its first page can
leave a busy timestamp unfinished.

When the source cannot guarantee a bound, decide how long an omission can go
undetected. For a daily report, compare a complete list of source IDs
and amounts against the destination at an agreed cutoff. Reopen older
periods if terminals can still upload into them. Repair missing rows
and investigate changed values before publishing. A matching sum alone
can hide two errors that cancel.

If orders can disappear between polls, even a complete later snapshot
can miss a sale and its reversal. When every change matters, ask for a
retained history of changes, including deletions, with a resumable
position. Test a disconnect longer than the retention period and agree
how to recover before relying on it.

The simplest acceptance test for this export is to hold back one order,
advance the checkpoint, then release the order. The report should
include it exactly once or tell the operator which order is missing.

---

A portfolio example with fictional orders. OpenAI Codex wrote the guide
and ran the examples. No production data or external services are used.
