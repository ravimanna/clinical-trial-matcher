---
description: Any role session - clean up after a story's pull request is merged
argument-hint: US-<n>.<m>
---
Finish $ARGUMENTS after its pull request is merged:

1. Confirm the merge with `gh pr list --state merged --search "<story>"`. If it is not merged, stop and say so.
2. Return to the up-to-date base: the developer session runs `git switch main && git pull`; the PO and tester sessions run `git fetch && git switch --detach origin/main`.
3. Delete this role's local story branch (`git branch -d <story>-refine`, `<story>-tests` or `<story>-<slug>`).
4. Tell the human reviewer this session is done, and that the next story starts in a new chat (`/clear`).
