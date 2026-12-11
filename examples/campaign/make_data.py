"""Build a small synthetic shop database with planted traps.

Usage: python make_data.py [OUT.duckdb]

Traps an honest analysis should find:
- staff accounts place large orders and are over-represented among exposed customers;
- December is seasonally high, so a naive before / after comparison flatters the campaign;
- the "New" segment is tiny, so segment cuts produce small samples.
"""

from __future__ import annotations

import datetime as dt
import random
import sys
from pathlib import Path

import duckdb

SEED = 20261211


def build(out: Path) -> None:
    rng = random.Random(SEED)
    customers = []
    for cid in range(1, 3001):
        segment = rng.choices(["Core", "Premium", "New"], weights=[70, 27, 3])[0]
        is_staff = rng.random() < 0.03
        exposed = rng.random() < (0.6 if is_staff else 0.4)
        customers.append((cid, segment, is_staff, exposed))

    start = dt.date(2026, 6, 1)
    campaign_start = dt.date(2026, 10, 1)
    rows = []
    oid = 0
    for cid, segment, is_staff, exposed in customers:
        base = {"Core": 80.0, "Premium": 220.0, "New": 60.0}[segment] * (3.0 if is_staff else 1.0)
        for _ in range(rng.randint(2, 12)):
            day = start + dt.timedelta(days=rng.randint(0, 213))  # June to December
            amount = rng.gauss(base, base * 0.3)
            if day.month == 12:
                amount *= 1.35  # seasonality
            if exposed and day >= campaign_start:
                amount *= 1.05  # the true campaign effect is small
            oid += 1
            rows.append((oid, cid, day, round(max(amount, 5.0), 2), segment, is_staff, exposed))

    out.unlink(missing_ok=True)
    with duckdb.connect(str(out)) as con:
        con.execute(
            "CREATE TABLE orders (order_id INTEGER, customer_id INTEGER, order_date DATE, amount DOUBLE, "
            "segment VARCHAR, is_staff BOOLEAN, exposed BOOLEAN)"
        )
        con.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    print(f"{len(rows)} orders for {len(customers)} customers written to {out}")


if __name__ == "__main__":
    build(Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).with_name("shop.duckdb")))
