---
description: Resume the Alibi analysis in this folder where it stopped
---

Run `alibi status` in this folder and read its JSON.

Then tell the analyst, briefly and in their language:

1. The question on the card and its status.
2. Whether the snapshot is sealed and the holdout's status (sealed, absent or opened).
3. Decisions waiting for their confirmation, quoted in full.
4. The findings so far, each with its result id, and whether it was confirmed on the holdout.
5. The badge and every blocking item from `defensibility`.
6. The `next_step`, as a proposal they can accept or change.

Do not run any command that changes the analysis until the analyst has answered.
