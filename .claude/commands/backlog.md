---
description: PO session - a backlog-only change (reorder, add, split, drop, defer, refine ahead)
argument-hint: <topic>
---
Only the PO session runs this. If your `CLAUDE.local.md` is not the PO session's, stop and say so.

Backlog change: $ARGUMENTS

1. `git fetch && git switch -c backlog-<short-topic> origin/main`.
2. `git branch -r --list 'origin/us-*-refine'` lists stories in flight. Do not touch them: a change to one goes on its refine branch instead.
3. Edit only PO parts of `docs/user-stories.md`: phase order, new, split or dropped stories, refining a story ahead, Deferred Work, the introduction. Ask the human reviewer to settle any decision and record it with its date.
4. Run `uv run pytest evals/test_user_stories.py -q`.
5. After the human reviewer approves the diff: commit, push and open a small pull request (`gh pr create`). The human reviewer merges it.
