---
description: Developer session - make a story's acceptance tests pass and open the story's one PR
argument-hint: US-<n>.<m>
---
Only the developer session runs this. If your `CLAUDE.local.md` is not the developer session's, stop and say so.

Implement $ARGUMENTS:

1. `git fetch`. If `origin/<story>-tests` is missing, stop: the tester session goes first.
2. `git switch -c <story>-<slug> origin/<story>-tests` (or switch to the existing branch and `git merge origin/<story>-tests`).
3. Read the story: criteria, Contract, Decisions, Acceptance tests block. Run `uv run pytest evals/acceptance -v` to see the red list.
4. Work test-first beneath them (CLAUDE.md §5): a failing unit or integration test, the least code that passes it, then refactor. Ask the human reviewer to settle any technical decision.
5. Write the story's **Implementation & Guardrails** (what enforces each safeguard, where, why, *Verified by* its decisive tests, seen to fail with the safeguard removed) and **Accepted limitations**, replacing any planned text. Remove a *Planned acceptance tests* list if the story still has one. Set `**Status:** Implemented`.
6. Run every gate in CLAUDE.md §6. Commit, push, and open the story's one pull request. Its description lists the commits by role (requirements, tests, code) so the human reviewer can review each part. Wait for CI.
7. The human reviewer merges; that merge is the story's acceptance. Never merge yourself.
