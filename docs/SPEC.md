# Alibi — specification for traceable ad hoc analysis

Draft of December 11, 2026

Alibi (every number has one) lets an analyst run an ad hoc analysis with an agent while guaranteeing that every delivered number is traceable, that every analytical choice is owned by a human, and that the deliverable states what is not yet defensible. It carries over to ad hoc analysis the principles of [Hypotrail](https://github.com/hypotrail/hypotrail), which was built for machine learning studies.

## Context and objective

Ad hoc analyses typically produce numbers that end up in slides and emails with no link to their query, period or metric definition. The main risk is not information leaking into a test set, as in machine learning: it is the multiplication of analysis paths (filters, segments, periods) before keeping the one that tells the best story.

Objectives, in priority order:

1. Every number in a deliverable links to a query, a dated data snapshot and a metric definition version.
2. Every choice that moves a number is recorded with the analyst's rationale, in their own words.
3. The deliverable shows the list of caveats that keep it from being defensible.
4. The overhead stays low: at most 15% of a typical analysis's time in express mode (target to validate at the first milestone).

## Principles and invariants

Six invariants, each enforced by the engine rather than by the agent's discipline:

| # | Invariant | Hypotrail equivalent | Enforced by |
| --- | --- | --- | --- |
| I1 | A question card is written before any query on business data | Data card before any decision | The engine refuses any execution until the card is confirmed |
| I2 | Part of the data is set aside at opening (a period, a customer sample or a market) and is used only to confirm | Final test sealed, opened once | Sealed snapshot, single recorded opening; the holdout must agree with exploration, not only be recomputed |
| I3 | Every cut looked at (segment, filter, period) is logged | Data exposure tracking | Append-only log, fed by every execution |
| I4 | Every analytical choice is proposed by the agent and confirmed in the analyst's words | Ten decisions confirmed in the junior's words | Confirmation refused without the analyst's text or an explicit delegation |
| I5 | Every number in the deliverable has an id that links to its query, snapshot and definition | Content-addressed result registry | Rendering refuses a number missing from the registry |
| I6 | The deliverable shows what is not yet defensible | "Not yet defensible" list | Computed by the engine, never written by the agent |

Design rule taken from Hypotrail: the structured state on disk is authoritative. An agent proposal, a draft or a chat answer is never a confirmed decision.

## The analysis folder

One ad hoc request = one folder versioned in Git. The agent never writes the state directly: it goes through the `alibi` command-line interface (CLI).

```text
<request>/
  CLAUDE.md              agent instructions (see Working with an agent)
  .claude/               the agent's skill and /alibi-resume command
  question.yaml          question card (I1)
  .alibi/
    state.json           authoritative state, with revision and hash
    decisions.jsonl      proposed, confirmed, withdrawn choices (I4)
    exposure.jsonl       cuts looked at, append-only (I3)
    registry/            one file per result, content-addressed (I5)
    snapshots.json       data snapshots used, including the sealed holdout (I2)
  queries/               SQL queries and scripts, referenced by hash
  report/analysis.html   deliverable, regenerated after every change
  notebook/analysis.py   Marimo notebook that recomputes every number
```

| Object | Minimum content | Written by |
| --- | --- | --- |
| Question card | Business question, decision informed and who makes it, population, period, metric (reference to the metric contract and its version), analysis type, optional confirmatory hypothesis | Agent proposes, analyst confirms |
| Decision | Id, value, restatement, rationale, rejected alternative, analyst's words, basis (explicit, delegated, automatic), revision | Agent proposes, analyst confirms |
| Exposure record | Cut (filters, segment, period), partition (exploration or holdout), row count, result produced, timestamp | Engine, at every execution |
| Result | Query and its hash, parameters, snapshot, metric version, values, output hash | Engine |
| Snapshot | Source table, table version or timestamp, holdout filter, key hash | Engine, at opening |

Result identity follows Hypotrail's rule: a SHA-256 (Secure Hash Algorithm, 256 bits) hash of the query, parameters and inputs. Rerunning the same query on the same snapshot gives the same id.

## Running an analysis with the agent

The analyst works in chat (Claude Code or GitHub Copilot); the agent calls `alibi` and decides nothing on its own.

1. **Open**: `alibi new <request> --db <database> --source <table> --key <column> --type <type>`. The agent sees only the table structure, not the values, and the agent instructions are installed in the folder (see Working with an agent).
2. **Frame**: the agent asks the card's questions (decision informed, population, period, metric, hypothesis). The analyst answers; `alibi seal` freezes the snapshot and sets the holdout aside.
3. **Explore**: queries run on the exploration partition only. Every cut is logged; every choice that moves a number becomes a decision to confirm.
4. **Confirm**: retained findings are recomputed once on the holdout (`alibi confirm`) and must agree with exploration (see Holdout agreement). The opening is recorded before the first holdout row is read. A second opening is refused, even if the recomputation failed or was interrupted: a finding left without a holdout result stays blocked.
5. **Deliver**: `alibi render` produces the HTML report and the notebook; only registry numbers appear, with the list of caveats.
6. **Export**: validated numbers go to the slide or email with their id (a link to the report).

Three modes, chosen at opening:

| Mode | For | Question card | Sealed holdout | Decision confirmation |
| --- | --- | --- | --- | --- |
| Express | A question under half a day | 3 fields (question, population, metric) | Optional; its absence becomes a caveat | One batch at the end |
| Guided (default) | An analysis that informs a decision | Full | Required if a finding is presented as established | One by one |
| Training | Junior or newcomer | Full, with each field explained | Required | One by one, with the statistical term explained on an example |

As in Hypotrail, changing a decision invalidates the results that depend on it: they become stale and must be recomputed before rendering.

## Analysis types and known traps

Each type carries its mandatory decisions and automatic checks. The first three types make up the first milestone; the list should be checked against the real requests of the team adopting it.

| Type | Mandatory decisions | Traps checked | Default holdout |
| --- | --- | --- | --- |
| Campaign or operation impact | Exposed and control populations, attribution window, exclusions (staff, resellers) | No control group, seasonality, overlapping operations | Later period or randomly drawn control |
| Customer cohorts and retention | Definition of an active customer, cohort entry date, customer deduplication | Incomplete cohorts (truncation bias), definition change during the period | Last complete cohort |
| Before / after or segment comparison | Periods compared, segment boundaries, metric and denominator | Mix effect, multiple comparisons, small samples | Random customer sample |
| Diagnosis of a KPI (key performance indicator) gap | KPI and version, decomposition used | Recomputation outside the metric contract, stale data | None: descriptive analysis, flagged as such |
| Sizing (market size, potential) | Quantified assumptions and their source | Unsourced assumptions, double counting | None: sensitivity to assumptions required |

Cross-cutting checks, whatever the type: join cardinality (rows before and after), share of missing values on filtered columns, source freshness, minimum sample size per displayed cell.

## Defensibility status

The engine computes a list of caveats from the state; the agent can neither add nor remove one. Three levels, taken from Hypotrail: blocking (the deliverable cannot be presented as established), caveat (shown next to the number), context (information).

| Caveat | Level | Trigger |
| --- | --- | --- |
| Decision not confirmed by the analyst | Blocking | A decision has the "automatic" basis or is still only proposed |
| Finding not confirmed on the holdout | Blocking (caveat in express mode) | A finding presented as established has no result on the holdout partition |
| Finding does not hold on the holdout | Blocking | On the columns the finding quotes, the holdout disagrees with exploration (see Holdout agreement) |
| Holdout recomputation failed | Blocking (every mode) | The holdout was opened for a finding, but its recomputation failed or was interrupted; it cannot be confirmed any more |
| Mandatory decision missing | Blocking | A decision the analysis type requires is not confirmed |
| Stale result | Blocking | A finding rests on a result whose decision or question card changed since it ran |
| Metric outside its contract | Blocking | The query does not reference a metric contract version |
| Multiple comparisons | Caveat | More than N cuts looked at for a retained finding (N set per type) |
| Small sample | Caveat | A displayed cell is under the type's minimum sample size |
| Causal reading | Caveat | The conclusion uses a causal verb with no control group in the plan |
| Stale source | Caveat | Snapshot older than the declared refresh frequency |
| Descriptive analysis | Context | Type with no possible holdout |

The deliverable carries a badge at the top: "defensible", "defensible with caveats (n)" or "not defensible (n)".

### Holdout agreement

Recomputing a finding on the holdout is not enough: the holdout must agree. The engine compares only the columns whose cells the finding's statement quotes, because counts scale with partition size and would always differ.

| Result shape | The holdout disagrees when | Default threshold |
| --- | --- | --- |
| One row | The quoted value moves by more than the level tolerance, relative to exploration | 10% |
| Several rows | A contrast between consecutive rows changes sign, or keeps less than (1 − contrast tolerance) of its size | 50% |
| Any | The holdout result does not have the same columns and number of rows | — |

Thresholds are set per analysis type. The walking skeleton's walkthrough shows why the rule exists: a gap of 8.1 in average order value between exposed and non-exposed customers in exploration falls to 1.0 on the holdout. Without the rule, the report said "defensible".

## What the framework refuses

- Running a business query before the question card is confirmed.
- Opening the holdout a second time, or querying it during exploration.
- Rendering a deliverable that contains a number missing from the registry (including a number typed by hand by the agent).
- Confirming a decision without the analyst's text or an explicit delegation.
- Changing the source or snapshot of an open analysis: a new one must be opened.
- Deleting a line from the exposure log: changing the cut does not make data already seen "new".
- Removing a caveat computed by the engine; the analyst can only add a note to it.

## Working with an agent

`alibi new` installs the agent's instructions in the analysis folder, in the layout Claude Code reads. It never overwrites a file that already exists, and `--no-agent-files` skips them.

| File | Role |
| --- | --- |
| `CLAUDE.md` | The rules: the analyst decides; change the analysis only through `alibi`; never read the data files directly; pass the analyst's words verbatim; report caveats and refusals as they are |
| `.claude/skills/alibi/SKILL.md` | The command reference, the analysis types and their mandatory decisions, and the refusal codes with their next step |
| `.claude/commands/alibi-resume.md` | `/alibi-resume`: read the status and tell the analyst where the analysis stands before changing anything |

Rules the engine cannot enforce on its own, and which the instructions therefore state:

- **Data access.** The engine keeps the holdout out of `alibi run`, and switches file access off inside queries. An agent with a shell could still open the snapshot file directly. The instructions forbid it; a future version can run the engine under a separate account.
- **The analyst's words.** The engine refuses a confirmation without words, but cannot tell who typed them. The agent asks one closed question, waits for the reply, and passes it unchanged with `--user-words-file`, never in the same turn as the proposal.
- **Fishing.** Every query is logged and counted towards the multiple-comparisons caveat. The instructions ask the agent not to run cuts it has no reason to run.

Create an analysis folder outside any repository that has its own `CLAUDE.md`: Claude Code also loads instructions from parent folders.

## Architecture and integration

![Target architecture: agent, CLI, engine, state](architecture.png)

The agent has a single door: the `alibi` CLI, which applies every write under a lock, with the expected revision and a request id (a replayed request is not applied twice). A refusal changes nothing (exit code 2). A failure is reported only after the analysis changed, and is recorded (exit code 3): replaying the request returns the same failure. Evidence (the exposure log, the holdout opening) is written when the act happens and never undone; the log may over-report, never under-report. The engine reads the data platform and the metric contracts read-only, writes the state, and rendering draws only on the registry.

- **Data platform**: the snapshot relies on a table version from a table format with time travel, such as Delta Lake or Apache Iceberg (or on a copy of the extract if retention is too short); the holdout is a filter recorded on that snapshot.
- **Metric contracts**: the question card points to a contract and its version; the executor injects the contract's definition instead of letting the agent recode it. Candidate format: an Apache Ossie model, imported from the existing BI semantic layer with one of the [Ossie converters](https://github.com/apache/ossie-converters) (for example the [Microsoft converter](https://github.com/apache/ossie-converters/tree/main/microsoft) with `ossie-microsoft import --strict --report`), wrapped in an in-house contract (version, owner, tests, refresh frequency).
- **Git**: the analysis folder is versioned; continuous integration can replay the notebook and check that the hashes match.

## First milestone and success criteria

Scope: three types (campaign impact, cohorts, before / after comparison), express and guided modes, Claude Code only, read-only warehouse sources, HTML rendering. Out of scope: interface panel, GitHub Copilot, PowerPoint export.

Tested on three real ad hoc requests, run in parallel with the current method.

| Criterion | Success threshold |
| --- | --- |
| Deliverable numbers traceable to their query | 100% |
| Decisions confirmed in the analyst's words | 100% before distribution |
| Express-mode overhead versus the current method | 15% at most |
| Caveats judged relevant by the reviewer | At least 4 out of 5 |
| Analysts ready to use it on their next request | At least 2 out of 3 |

## Open questions

- How to freeze a snapshot at reasonable cost: table-format time travel (what retention?) or a copy of the extract?
- Apache Ossie for metric definitions: converters may target different spec versions (the Microsoft one targets the 0.3.0.dev0 draft) and may keep measures in the BI tool's own language (DAX for Power BI) unless an exact SQL translation exists. What share of measures translates exactly, and are the others evaluated through the semantic layer instead of SQL?
- Which constructs that converters report as lossy (row-level security, KPIs, others) matter for ad hoc analysis?
- What threshold N of cuts triggers the "multiple comparisons" caveat, per type?
- Which past ad hoc requests will serve as test cases?
- Reuse Hypotrail's engine (no license chosen yet) or only its contracts?
- Who reviews the caveats at the first milestone: someone outside the analysis, so the review is independent?
