"""End-to-end walkthrough of an Alibi analysis on the synthetic shop data.

It plays both roles: the agent (proposes, runs queries) and the analyst (confirms in their
own words). In real use the analyst's words come from the chat, not from a script.

Usage: uv run python examples/campaign/walkthrough.py

Expected ending: "Not defensible (1)". The exploration gap between exposed and non-exposed
customers is several times larger than on the holdout, so Alibi blocks the finding instead of
letting a lucky cut reach a slide.
"""

from __future__ import annotations

import itertools
import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DB = HERE / "shop.duckdb"
RUN = HERE / "runs" / "october-campaign"
_ids = itertools.count(1)


def alibi(*args: str, mutate: bool = True) -> dict:
    cmd = [sys.executable, "-m", "alibi.cli", *args]
    if mutate:
        cmd += ["--analysis", str(RUN), "--request-id", f"walk-{next(_ids)}", "--expected-revision", str(revision())]
    out = subprocess.run(cmd, capture_output=True, text=True)
    payload = json.loads(out.stdout)
    status = "ok" if payload.get("ok") else f"REFUSED {payload.get('code')}"
    print(f"$ alibi {' '.join(args[:2])} -> {status}")
    return payload


def revision() -> int:
    out = subprocess.run([sys.executable, "-m", "alibi.cli", "status", "--analysis", str(RUN)], capture_output=True, text=True)
    return json.loads(out.stdout)["revision"]


def main() -> None:
    if not DB.exists():
        subprocess.run([sys.executable, str(HERE / "make_data.py"), str(DB)], check=True)
    shutil.rmtree(RUN, ignore_errors=True)

    alibi("new", str(RUN), "--db", str(DB), "--source", "orders", "--key", "order_id",
          "--type", "campaign_impact", mutate=False)

    # I1: no query before the card is confirmed.
    alibi("run", "--sql", "SELECT count(*) AS n FROM data", "--label", "peek")

    card = {
        "question": "Did the October campaign raise average order value among exposed customers?",
        "decision": "Whether to renew the campaign in Q1",
        "decision_owner": "CRM lead",
        "population": "Customers with at least one order since June 2026",
        "period": "2026-06-01 to 2026-12-31, campaign from 2026-10-01",
        "metric": {"name": "average_order_value", "contract": "../../metrics/revenue.yaml", "version": "1.0"},
    }
    alibi("card", "propose", "--json", json.dumps(card))
    alibi("card", "confirm", "--user-words", "Yes, that's the question; the renewal decision is what matters.")

    alibi("seal", "--holdout", "customer_id % 5 = 0",
          "--user-words", "Keep one customer in five aside, chosen by id, to check what we find.")

    for decision, value, rationale, alt in [
        ("populations", "Exposed vs non-exposed customers, same period", "The campaign targeted a random-ish 40%", "Before / after on exposed only"),
        ("attribution_window", "Orders from 2026-10-01 to 2026-12-31", "Campaign ran from October", "October only"),
        ("exclusions", "Exclude staff accounts", "Staff place large orders and are over-represented among exposed", "Keep everyone"),
    ]:
        alibi("decide", "propose", decision, "--value", value, "--rationale", rationale, "--alternative", alt)
        alibi("decide", "confirm", decision, "--user-words", f"Agreed on {decision.replace('_', ' ')}: {value.lower()}.")

    # The naive cut, staff included: it is logged even if we do not retain it.
    alibi("run", "--label", "AOV by exposure, everyone", "--cut", "staff included",
          "--sql", "SELECT exposed, count(*) AS orders, {{metric}} AS aov FROM data "
                   "WHERE order_date >= DATE '2026-10-01' GROUP BY exposed ORDER BY exposed")

    res = alibi("run", "--label", "AOV by exposure, staff excluded", "--cut", "staff excluded, Oct-Dec",
                "--depends-on", "populations,attribution_window,exclusions", "--n-column", "orders",
                "--sql", "SELECT exposed, count(*) AS orders, round({{metric}}, 1) AS aov FROM data "
                         "WHERE order_date >= DATE '2026-10-01' AND NOT is_staff GROUP BY exposed ORDER BY exposed")
    (_, _, aov_no), (_, _, aov_yes) = res["rows"]
    statement = f"Exposed customers' average order value is {aov_yes} against {aov_no} for non-exposed customers, staff excluded."

    # I5: a number that is not in the result is refused.
    alibi("finding", "add", "--result", res["result_id"], "--statement", statement.replace(str(aov_yes), "999.9"))
    alibi("finding", "add", "--result", res["result_id"], "--statement", statement)

    alibi("confirm", "--user-words", "Findings are final, open the holdout.")
    alibi("confirm", "--user-words", "Let's look again.")  # I2: a second opening is refused

    out = alibi("render", "--analysis", str(RUN), mutate=False)
    print(f"Badge: {out['badge']['label']}\nReport: {out['report']}")


if __name__ == "__main__":
    main()
