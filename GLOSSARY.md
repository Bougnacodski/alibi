# Glossary

Terms of the Alibi domain. `docs/SPEC.md` is the reference; this file pins the words its readers
and the code must use. Decisions are in `docs/adr/`.

**Refusal**: a command the engine turns down before changing anything. Stable code, exit code 2.
A refusal never leaves a trace in the state. _Avoid_: error, when you mean a refusal.

**Failure**: a command that went wrong after it changed the analysis. Recorded in the state,
exit code 3, and replayed as the same failure; never a second chance. _Avoid_: calling it a refusal.

**Evidence**: what records that data was read: the exposure log and the holdout opening. Written
when the act happens, never undone. The exposure log may over-report, never under-report.

**Holdout opening**: the single, recorded moment the holdout partition becomes readable, at
`alibi confirm`. Saved before the first holdout row is read; there is no second one (I2).

**Recomputation**: running each finding's query again on the holdout, right after the holdout
opening. It completes, fails, or is interrupted; a finding it did not reach stays unconfirmed for
good (caveat `holdout_recomputation_failed`).

**Analysis folder**: one ad hoc request, on disk. Its interface (`Analysis`, `src/alibi/store.py`)
speaks the domain, not file paths: state, exposure log, decisions log, registry, queries,
question card mirror, report. _Avoid_: store, repository.

**Exposure log**: the append-only record of every read of business data (I3), one line per query
with its purpose: structural inspection, exploration query, holdout confirmation. Evidence.

**Decisions log**: the history of proposed, confirmed and withdrawn decisions (I4). It describes
the state, so it is written after the state is saved, and a refused request leaves no line in it.

**Question card mirror**: `question.yaml`, a readable copy of the card, regenerated after every
save. A view of the state, never a source.
