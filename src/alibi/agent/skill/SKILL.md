---
name: alibi
description: Run an Alibi ad hoc analysis in this folder with the alibi command line — question card, sealed holdout, decisions confirmed in the analyst's words, findings, holdout confirmation and report. Use for any data question asked in an Alibi analysis folder (one with a .alibi/ directory).
---

# Alibi command reference

Run from the analysis folder. Every command prints one JSON document: `ok`, then the receipt or `code` and `message`. Exit code 2 is a refusal that changed nothing. Exit code 3 is a failure that changed the analysis: report it as it is, never retry it.

Commands that change the analysis also take `--expected-revision N --request-id ID`; get `N` from `alibi status`.

| Step | Command |
| --- | --- |
| Where are we | `alibi status` |
| Propose the card | `alibi card propose --json '{"question": …, "decision": …, "decision_owner": …, "population": …, "period": …, "metric": {"name": …, "contract": …, "version": …}}'` |
| Confirm the card | `alibi card confirm --user-words-file FILE` |
| Seal | `alibi seal --holdout "PREDICATE" --user-words-file FILE` or `alibi seal --no-holdout --user-words-file FILE` |
| Propose a decision | `alibi decide propose ID --value V --rationale R --alternative A` |
| Confirm decisions | `alibi decide confirm ID --user-words-file FILE [--basis delegated]`, or `--all` in express mode |
| Withdraw a proposal | `alibi decide withdraw ID` |
| Run a query | `alibi run --sql "SELECT … {{metric}} … FROM data …" --label L [--cut C] [--depends-on D1,D2] [--n-column N]` |
| State a finding | `alibi finding add --result RID --statement S` |
| Withdraw a finding | `alibi finding withdraw FID` |
| Open the holdout, once | `alibi confirm --user-words-file FILE` |
| Write the report | `alibi render` |

## Analysis types and their mandatory decisions

| Type | Mandatory decisions | Holdout |
| --- | --- | --- |
| `campaign_impact` | `populations`, `attribution_window`, `exclusions` | Yes |
| `cohort_retention` | `active_definition`, `cohort_entry`, `deduplication` | Yes |
| `comparison` | `periods`, `segments`, `denominator` | Yes |
| `kpi_diagnosis` | `kpi_version`, `decomposition` | No (descriptive) |
| `sizing` | `assumptions` | No (descriptive) |

## Refusal codes worth knowing

| Code | Meaning | Next step |
| --- | --- | --- |
| `card_not_confirmed` | No query before the question card is confirmed | Propose the card, get it confirmed |
| `not_sealed` | No query before the snapshot is sealed | Agree a holdout, seal |
| `user_words_required` | The step needs the analyst's words | Ask them, pass their reply verbatim |
| `stale_revision` | Someone changed the analysis since you read it | `alibi status`, then retry |
| `number_not_in_registry` | The statement quotes a number the result does not hold | Quote the result's own numbers |
| `stale_result` | The result predates a changed decision or card | Rerun the query |
| `holdout_already_opened` | The holdout opens once | Report with what you have |
| `query_failed` | SQL error, or an attempt to read files | Fix the SQL; query only `data` |

## Failure codes (exit code 3)

| Code | Meaning | Next step |
| --- | --- | --- |
| `holdout_recomputation_failed` | The holdout was opened, but a finding could not be recomputed on it. It is opened for good | Tell the analyst which finding stays unconfirmed; report with what you have |

The rules for working with the analyst are in `CLAUDE.md` at the root of the analysis folder.
