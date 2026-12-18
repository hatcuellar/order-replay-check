# Can we import this order twice?

A warehouse export contains a sale for 900 cents and a credit for 150.
A second export lists 950 and 200 instead. Both totals say 750.
Comparing just the order total would approve a change to both lines.

This small Python example checks the full order, reports duplicates and
rolls back a batch if a single line conflicts. The demo uses an in-memory
SQLite database. The tests also exercise persistence and concurrent writers
in temporary directories. Everything runs locally with the standard library.

## Try it

Use Python 3.10 or later with SQLite.

```sh
python3 demo.py
python3 -m unittest -v
```

The example first seeds order B. It attempts to add A and the changed B
together, retries with the original B and an extra copy of A, then reruns
and reverses that successful batch.

```text
Rejected: B: stored header or lines differ
Earlier insert rolled back: True
New 1, existing 1, repeated in file 1
Unique input totals in minor units: {'JPY': 200, 'EUR': 750}
Replayed in reverse order: 0 new, 2 existing
After undo: ['B']
```

## Decisions you can check

- One source provides complete orders. Order keys are unique in the store.
  Each line key must be unique within its order. Input order is irrelevant.
- Amounts are signed integers in the currency's minor units. The source
  has already allocated tax and discounts. No exchange rate or rounding
  is inferred. A three-letter code is a format check only.
- An identical order repeated in one batch counts as a duplicate. The
  same line ID twice within one order is ambiguous and stops the load.
  Totals count distinct input orders once, including existing orders.
  They describe the file, not the amount newly inserted.
- Validation runs before taking a write lock. `BEGIN IMMEDIATE` serializes
  writers before they check the destination. A storage error or a late
  conflict rolls the whole batch back. A retried load inserts nothing.
- `undo` takes the original receipt, checks the exact set and content of
  inserted records, then deletes only those records in one transaction.
  A subsequent edit or missing order blocks the entire undo. Identical
  replays do not acquire ownership of existing records.

## What if an order never reaches the importer?

[Five orders in the source, two in the report](POLLING.md) shows how a
timestamp cursor can skip late orders. Run the same poll four ways and
check the missing IDs against the source.

## Scope

This is a small-batch exercise with synthetic data. It assumes a dedicated
store with no downstream effects, trusted receipts and stable source keys.
SQLite permits one writer at a time. The batch and receipt fit in memory.
A retry after a lost receipt can establish that the data exists, but it
cannot reconstruct permission to undo the original write.

A real integration would need source-specific mappings, durable receipts,
authorization, an audit trail, backup and restore tests, and an explicit
policy for returns, subsequent edits and downstream dependencies. Never
point this example at a live business database.

Created with OpenAI Codex as a portfolio exercise. The implementation and
tests were generated and run by Codex. All fixtures are fictional.
