# Alibi

**Every number has one.**

Alibi is a framework for running ad hoc data analyses with an AI agent while guaranteeing that:

- every delivered number links to its query, a dated data snapshot and a metric definition version;
- every analytical choice is confirmed by the analyst, in their own words;
- the deliverable states what is not yet defensible.

It carries over to ad hoc analysis the principles of [Hypotrail](https://github.com/hypotrail/hypotrail), built for machine learning studies. Read the [specification](docs/SPEC.md).

![Target architecture](docs/architecture.png)

## Status

Walking skeleton (v0.0.1): the engine and its command-line interface (CLI) run on [DuckDB](https://duckdb.org) with synthetic data. Includes the agent instructions for Claude Code. Not yet built: platform adapters, the Marimo notebook, training mode.

## Try it

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run python examples/campaign/walkthrough.py   # builds the demo data, runs a full analysis
uv run pytest                                     # one test per invariant
```

The walkthrough ends with **Not defensible (1)** on purpose: the gap it finds in exploration shrinks from 8.1 to 1.0 on the holdout, and Alibi blocks the finding. Open `examples/campaign/runs/october-campaign/report/analysis.html` to see the report.

## Run an analysis with Claude Code

```sh
uv tool install --from . alibi          # puts `alibi` on your PATH
uv run python examples/campaign/make_data.py ~/shop.duckdb
alibi new ~/analyses/october --db ~/shop.duckdb --source orders --key order_id --type campaign_impact
cd ~/analyses/october && claude         # then: "Did the October campaign raise average order value?"
```

`alibi new` installs `CLAUDE.md`, an `alibi` skill and an `/alibi-resume` command in the folder: the agent proposes, the analyst confirms in their own words, and every change goes through `alibi`. Copy the metric contract (`examples/campaign/metrics/revenue.yaml`) next to the analysis and point the question card at it. Keep analysis folders outside any repository with its own `CLAUDE.md`, since Claude Code also reads parent folders.

## How an analysis runs

Every command prints one JSON document. Commands that change the analysis take `--request-id` (a replay is not applied twice) and `--expected-revision` (read from `alibi status`).

| Step | Command | What the engine enforces |
| --- | --- | --- |
| Open | `alibi new DIR --db FILE --source TABLE --key COL --type TYPE [--mode guided\|express]` | The agent sees only the table structure |
| Frame | `alibi card propose --json '{...}'` then `alibi card confirm --user-words "..."` | No query before the card is confirmed |
| Seal | `alibi seal --holdout "SQL predicate" --user-words "..."` | Snapshot frozen and hashed; holdout rows set aside |
| Explore | `alibi run --sql "... {{metric}} ..." --label L [--cut C] [--depends-on D] [--n-column N]` | Queries see only exploration rows and cannot read files; every run is logged; `{{metric}}` is replaced by the contract's definition |
| Decide | `alibi decide propose ID --value V --rationale R` then `alibi decide confirm ID --user-words "..."` | Confirmation needs the analyst's words; changing a decision makes dependent results stale |
| State | `alibi finding add --result RID --statement "..."` | Every number in the statement must come from the result |
| Confirm | `alibi confirm --user-words "..."` | The holdout opens once; every finding is recomputed on it and must agree |
| Deliver | `alibi render` | Report built from the registry only, with the computed caveats and badge |

Analysis types: `campaign_impact`, `cohort_retention`, `comparison`, `kpi_diagnosis`, `sizing`. Each has mandatory decisions and caveat thresholds (see `src/alibi/types.py`).

## Metric contracts

A metric contract is a YAML file wrapping an [Apache Ossie](https://github.com/apache/ossie) semantic model (flat core format) with contract metadata. See `examples/campaign/metrics/revenue.yaml`. The question card pins the contract file and its version; `{{metric}}` in a query is replaced by the metric's SQL expression.

## Layout of an analysis folder

```text
<analysis>/
  question.yaml          readable copy of the question card
  .alibi/
    state.json           authoritative state, with revision and digest
    decisions.jsonl      proposed, confirmed, withdrawn decisions (append-only)
    exposure.jsonl       every query run (append-only)
    registry/            one file per result, content-addressed
    snapshot/data.parquet
  queries/               every SQL query run, by hash
  report/analysis.html
```

## Licence

[Apache License 2.0](LICENSE).
