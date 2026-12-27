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
