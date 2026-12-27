# 1. The holdout opening is recorded before the holdout is read

Date: 2026-12-27 · Status: accepted · Issue: #6

## Context

`alibi confirm` recomputes every finding on the holdout. It used to set `holdout.status = "opened"`
only after the last recomputation, inside a single save. When a recomputation failed half-way, the
holdout rows of the first findings had been read and logged, but the state was never saved: the
holdout stayed `sealed` and could be opened again. That broke I2's "single recorded opening".

## Decision

1. **Evidence is written when the act happens and never undone.** Evidence is the exposure log
   and the holdout opening. The exposure log may over-report, never under-report: one line per
   query, written as soon as data comes back.
2. **What the state references is written before it** (registry files, `queries/`): an orphan is
   harmless, a dangling reference breaks I5. **What describes the state is written after it**
   (decisions log, `question.yaml`): the state is authoritative.
3. **The opening is saved before the first holdout read**, through a single checkpoint in
   `Analysis.mutate`, after every guard. Each save bumps the revision.
4. **A failure after the checkpoint is not a refusal.** It is recorded in the state, kept with what
   succeeded, raised as `AlibiFailure` (exit code 3), and replayed as the same failure. An
   interrupted confirm is never run again. Findings left without a holdout result get the
   Blocking caveat `holdout_recomputation_failed`, in every mode.

## Rejected

- **Roll every write back when a command fails.** Data already read cannot become unseen: the SPEC
  refuses deleting a line from the exposure log, and Hypotrail's final test is opened once, with no
  second chance. Rolling back would let a failed opening be retried as if nothing had been read.
- **Recompute in memory first, write only if every finding succeeds.** It treats a computation
  whose result is thrown away as not a look at the holdout, which a second attempt would turn
  into a second opening.
