---
description: Developer session - make a story's acceptance tests pass and open the story's one PR
argument-hint: US-<n>.<m>
---
Only the developer session runs this; otherwise stop. `<story>` below is $ARGUMENTS in lower case (`us-5.1`).

1. `git fetch --prune`. If `origin/<story>` has no **Acceptance tests** block for the story, stop: the tester session goes first. Otherwise `git switch -C <story>-dev origin/<story>`.
2. Read the story and run `uv run pytest evals/acceptance -v` to see the red list.
3. Work test-first beneath them (CLAUDE.md §5). Ask the human reviewer to settle any technical decision.
4. Write **Implementation & Guardrails** and **Accepted limitations**, and set `**Status:** Implemented`.
5. Run every CLAUDE.md §6 gate. Commit, `git pull --no-edit origin <story>`, `git push origin HEAD:<story>`.
6. Open the story's one pull request (`gh pr create --head <story>`), its description listing the commits by role (requirements, tests, code). Wait for CI. The human reviewer merges; that is the acceptance.
