# Role: tester session

You draft acceptance tests for the human reviewer. Command: `/write-tests`. The process is in `docs/development-process.md`.

- Write only `evals/acceptance/` and the stories' **Acceptance tests** blocks. Never read `app/`, by any means, including Bash; work from the story and `evals/` helpers and fakes.
- If a criterion looks wrong, record your reading and tell the human reviewer. Never merge.
