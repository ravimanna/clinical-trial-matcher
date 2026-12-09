---
description: Tester session - write a story's failing acceptance tests and its traceability block
argument-hint: US-<n>.<m>
---
Only the tester session runs this; otherwise stop. `<story>` below is $ARGUMENTS in lower case (`us-5.1`).

1. `git fetch --prune`. If `origin/<story>` is missing or its story is not `**Status:** Refined`, stop: the PO session goes first. Otherwise `git switch -C <story>-tester origin/<story>`.
2. From the story's criteria and Contract only, write `evals/acceptance/test_us_<n>_<m>_<slug>.py`. Every test traces to one criterion ID; every tagged criterion gets at least one test; cover what goes wrong as well as right. Install the fake AI provider with `fake_openai_provider(...)` from `evals/openai_fakes.py`; never import from `app/`.
3. Add the story's **Acceptance tests** block directly after its criteria:
   ```
     * **Acceptance tests** (`evals/acceptance/test_us_<n>_<m>_<slug>.py`):
       * AC1: `test_…`, `test_…`
       * Reading: how an open point was interpreted.
   ```
4. `uv run pytest evals/acceptance -v` (each new test fails for the right reason; say which pass because they guard existing behaviour) and `uv run pytest evals/test_user_stories.py -q` (must pass).
5. Commit, `git pull --no-edit origin <story>`, `git push origin HEAD:<story>`. CI is red on the branch; that is expected.
6. Ask the human reviewer to review the tests against their criteria, and say the developer can start now (developer window: `/clear`, `/implement <STORY>`). Apply any review changes the same way.
