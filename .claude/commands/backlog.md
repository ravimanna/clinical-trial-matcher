---
description: PO session - a backlog-only change (reorder, add, split, drop, defer, refine ahead)
argument-hint: <topic>
---
Only the PO session runs this; otherwise stop.

Backlog change: $ARGUMENTS

1. `git fetch --prune && git switch -C backlog-<short-topic> origin/main`.
2. Stories with a branch (`git branch -r --list 'origin/us-*'`) are in flight: leave them alone.
3. Edit only PO parts of `docs/user-stories.md`: phase order, new, split or dropped stories, refining ahead, Deferred Work, the introduction. Ask the human reviewer to settle any decision; record it with its date.
4. `uv run pytest evals/test_user_stories.py -q`.
5. After approval: commit, push, `gh pr create`. The human reviewer merges.
