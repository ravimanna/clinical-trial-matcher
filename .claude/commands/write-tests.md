---
description: Tester session - write a story's failing acceptance tests and its traceability block
argument-hint: US-<n>.<m>
---
Only the tester session runs this. If your `CLAUDE.local.md` is not the tester session's, stop and say so.

Write the acceptance tests for $ARGUMENTS:

1. `git fetch`. If `origin/<story>-refine` is missing, or the story there is not `**Status:** Refined`, stop: the PO session goes first.
2. If `origin/<story>-tests` exists, switch to it and `git merge origin/<story>-refine`; otherwise `git switch -c <story>-tests origin/<story>-refine`.
3. From the story's criteria and Contract only, draft `evals/acceptance/test_us_<n>_<m>_<slug>.py`. Every test traces to one criterion ID; every tagged criterion gets at least one test. Cover what goes wrong as well as what goes right.
4. Add the story's **Acceptance tests** block directly after its Acceptance Criteria:
   ```
     * **Acceptance tests** (`evals/acceptance/test_us_<n>_<m>_<slug>.py`):
       * AC1: `test_…`, `test_…`
       * Reading: how an open point was interpreted.
   ```
5. Run `uv run pytest evals/acceptance -v` and `uv run pytest evals/test_user_stories.py -q`. Each new test must fail for the right reason (a missing endpoint or rule, not a broken fixture); say which, if any, pass because they guard existing behaviour. The traceability checks must pass.
6. Walk the human reviewer through each test against its criterion. After approval: commit, then `git push -u origin HEAD`. CI is red on this branch; that is expected.
7. Tell the human reviewer the next step: in the developer window, `/clear`, then `/implement <story>`.
