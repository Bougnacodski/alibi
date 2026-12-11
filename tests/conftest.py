from __future__ import annotations

import itertools
from pathlib import Path

import duckdb
import pytest

from alibi import engine
from alibi.store import Analysis

CONTRACT = """
contract: {version: "1.0", owner: tests}
model:
  version: "0.1.1"
  name: t
  datasets: [{name: sales, source: sales}]
  relationships: []
  metrics:
    - name: avg_amount
      expression: {dialects: [{dialect: ANSI_SQL, expression: AVG(amount)}]}
"""


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "src.duckdb"
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE TABLE sales (id INTEGER, grp VARCHAR, amount DOUBLE)")
        # Group B is 10 higher than A in every partition, so findings hold on the holdout.
        rows = [(i, "A" if i % 2 else "B", 100.0 + (0 if i % 2 else 10) + (i % 7)) for i in range(1, 401)]
        con.executemany("INSERT INTO sales VALUES (?, ?, ?)", rows)
    return path


class Driver:
    """Drives an analysis like the CLI does: request ids and expected revisions included."""

    def __init__(self, root: Path):
        self.a = Analysis(root)
        self._ids = itertools.count(1)

    def req(self) -> dict:
        return {"request_id": f"r{next(self._ids)}", "expected_revision": self.a.load()["revision"]}

    def __getattr__(self, name):
        fn = getattr(engine, name)
        return lambda *args, **kw: fn(self.a, *args, **{**self.req(), **kw})


@pytest.fixture
def make(tmp_path: Path, db: Path):
    def _make(type_id: str = "comparison", mode: str = "guided", card: bool = True, holdout: str | None = "id % 5 = 0"):
        root = tmp_path / f"an-{type_id}-{mode}"
        (tmp_path / "contract.yaml").write_text(CONTRACT)
        engine.new(root, db=str(db), source="sales", key="id", type_id=type_id, mode=mode)
        d = Driver(root)
        if card:
            fields = {
                "question": "Is B higher than A?", "decision": "d", "decision_owner": "o",
                "population": "all", "period": "all",
                "metric": {"name": "avg_amount", "contract": str(tmp_path / "contract.yaml"), "version": "1.0"},
            }
            d.card_propose(fields)
            d.card_confirm("Yes, that is the question.")
            if holdout is not False:
                d.seal(holdout=holdout, user_words="Keep a quarter aside.")
        return d

    return _make


GROUP_SQL = "SELECT grp, count(*) AS n, round({{metric}}, 1) AS avg FROM data GROUP BY grp ORDER BY grp"
