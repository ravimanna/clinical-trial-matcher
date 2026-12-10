---
description: Developer session - make a story's acceptance tests pass and open the story's one PR
argument-hint: US-<n>.<m>
---
Only the developer session runs this; otherwise stop. `<story>` below is $ARGUMENTS in lower case (`us-5.1`).

At each **Stop**, explain briefly and in plain terms, invite questions, and end the turn; go on only when the human reviewer says so.

1. `git fetch --prune`. If `origin/<story>` has no **Acceptance tests** block for the story, stop: the tester session goes first. Otherwise `git switch -C <story>-dev origin/<story>`.
2. Read the story, run `uv run pytest evals/acceptance -v` to see the red list, and read the code the story touches. Explain how that code works today, the red list by `AC`, any test that cannot pass for the right reason, the design and the first developer tests, and each technical decision with a recommendation. **Stop.**
3. Work test-first beneath the acceptance tests (CLAUDE.md §5), to the approved plan; stop to discuss before departing from it.
4. Write **Implementation & Guardrails** and **Accepted limitations**, and set `**Status:** Implemented`.
5. Run every CLAUDE.md §6 gate. Follow one real path through the change from where it starts to its outcome (a request, a job or a check), with file links; say which test proves which `AC`, and the limitations. **Stop.**
6. Commit, `git pull --no-edit origin <story>`, `git push origin HEAD:<story>`.
7. Open the story's one pull request (`gh pr create --head <story>`), its description listing the commits by role (requirements, tests, code). Wait for CI. The human reviewer merges; that is the acceptance.
