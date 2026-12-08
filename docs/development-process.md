# Development Process

How a story moves from an idea to production: who does what, where each kind of test lives, and what each environment proves. The rules that Claude sessions follow are in [CLAUDE.md](../CLAUDE.md) (§5 Testing, §7 Git Workflow); this page explains them for people.

Parts of the flow are not built yet. They are marked with the story that adds them.

## Roles

| Role | Owns | Does not |
|---|---|---|
| **Tester** | The acceptance tests in `evals/acceptance/`, written from the story before any code exists | Read `app/` while writing tests, or fit tests to the implementation |
| **Developer** (a person or a Claude session) | The code, plus its unit and integration tests | Edit the tester's tests. If one looks wrong, they raise it and agree the fix |
| **Reviewer** | The merge decision | Approve code they have not read |

In a team of one, the same person plays tester and reviewer, with a Claude tester session drafting tests for them to approve, and a Claude developer session plays developer (see [Two Claude sessions](#two-claude-sessions-tester-and-developer)). The split still pays off: a tester writing from the story catches what a developer writing from the code misses.

## The flow

```
story ─► tester: failing tests ─► developer: make them pass ─► pull request + CI ─► main ─► staging ─► production
          (branch is red)          (test-first, branch green)    (automatic gate)            (smoke)    (same image)
```

1. **Refine the story.** Agree the acceptance criteria and the contract (endpoint, request and response, error codes) in [user-stories.md](user-stories.md). Settle any open decisions before the tester starts.
2. **Tester goes red.** On a new story branch, write the planned acceptance tests and run them. Each must fail for the right reason, such as a missing endpoint rather than a broken fixture. Commit and push.
3. **Developer goes green.** Work test-first beneath the acceptance tests: one small failing unit or integration test, the least code that passes it, then refactor. Run the verification gates locally before every push.
4. **Pull request and CI.** Open a pull request into `main`. CI reruns every gate on a clean machine with a fresh database. *(CI: US-4.0, ✅.)*
5. **Review and merge.** The tester checks edge cases the criteria missed and fills in each criterion's *Verified by* citations. A reviewer reads the code. `main` accepts only pull requests that pass CI. *(Branch protection: US-4.0, ✅: admins included, no force-pushes.)*
6. **Staging.** Merging builds one Docker image, deploys it to staging with synthetic data, runs the migrations, then runs the smoke tests. Live-model tests run here nightly or on demand. *(US-5.3b.)*
7. **Production.** The same image that passed staging is promoted unchanged, by a deliberate approval. Rollback means redeploying the previous image, so migrations must be backward-compatible. *(US-5.3b.)*

## Two Claude sessions: tester and developer

On one machine, the tester and developer roles each get their own git worktree and Claude session. Each session's rules live in untracked local files, so each binds only its own role:

| | Developer | Tester |
|---|---|---|
| Folder | `clinical-trial-matcher/` (the main checkout) | `clinical-trial-matcher-tester/` (`git worktree add --detach ../clinical-trial-matcher-tester origin/main`) |
| `.claude/settings.local.json` | denies edits under `evals/acceptance/` | denies reading and editing `app/`, so tests come from the story, not the code |
| `CLAUDE.local.md` | "You are the developer session …" | "You are the tester session …" |
| `.env` | `DATABASE_URL=…/app_db`, so tests use `app_db_test` | `DATABASE_URL=…/app_db_tester`, so tests use `app_db_tester_test` and both suites can run at once |
| Branch | `us-<n>.<m>-<slug>`, started from the tester's branch | `us-<n>.<m>-tests`, started from `origin/main` |

Git won't check out one branch in two worktrees, hence the two branches. A story runs like this:

1. **Tester session:** in a second VS Code window (`code ../clinical-trial-matcher-tester`), Claude drafts `evals/acceptance/test_us_<n>_<m>_<slug>.py` from the story. You review every test against its criterion; the tests are yours once you approve them.
2. **Red:** `uv run pytest evals/acceptance -v`. Each test fails for the right reason. Commit and push `us-<n>.<m>-tests`; CI goes red, which is allowed on a story branch.
3. **Developer session:** in this window, `git fetch && git switch -c us-<n>.<m>-<slug> origin/us-<n>.<m>-tests`, then implement test-first until the acceptance tests pass.
4. **If a test is wrong:** the developer says so. The tester fixes it and pushes; the developer runs `git merge origin/us-<n>.<m>-tests`. Never fix it from the developer side.
5. **Merge:** the developer opens the pull request from `us-<n>.<m>-<slug>`; CI goes green; you merge.

**Limitation:** the rules stop Claude's file tools, not shell commands (`cat app/…`, `sed -i`). Each session's `CLAUDE.local.md` forbids those too. Review is the backstop: a developer pull request that changes `evals/acceptance/` shows it in the diff.

## Branching: GitHub flow

* `main` is the only permanent branch, and it always passes CI.
* Each story gets a short-lived branch, merged through a pull request.
* Releases are tags on `main` (`v1.3.0`), not branches. The tagged image is the one promoted to production.
* A hotfix is an ordinary short branch from `main`, fast-tracked through the same gates.

We do not use Gitflow. Its `develop` and `release/*` branches suit software shipped as versions, with several supported at once. For a single continuously deployed service they double every merge and delay feedback. Tags plus "promote the same image" give the one thing Gitflow offers a regulated project: an identified, frozen build, validated in staging and deployed unchanged.

## Environments

| Environment | Proves | Data | Status |
|---|---|---|---|
| **Local** | The change works and the tests pass | Disposable `<db>_test` database, faked external APIs | ✅ |
| **CI** | It works on a clean machine, from migrations alone | Fresh container database, faked external APIs | ✅ (US-4.0) |
| **Staging** | The built image works as a deployed service | Synthetic data, real OpenAI and ClinicalTrials.gov | US-5.3b |
| **Production** | It serves users | By design, still synthetic in this project | US-5.3b |

## Test suites

| Kind | Proves | Location | Owner | Runs |
|---|---|---|---|---|
| **Unit** | One rule in isolation | `evals/test_<module>.py` (pure `app/domain/` modules, clients behind fake transports) | Developer | Every run |
| **Integration** | Transactions, locks and audit against a real PostgreSQL | `evals/test_<module>.py` (repositories, services) | Developer | Every run |
| **API** | The whole app in-process: routing, validation, errors | `evals/test_<router>.py` | Developer | Every run |
| **Acceptance** | One story's criteria, black-box through the API | `evals/acceptance/test_us_<n>_<m>_<slug>.py` | Tester | Every run, including CI |
| **Guardrails** | Layering, logging rules, docs traceability | `evals/test_architecture_guardrails.py`, `evals/test_user_stories.py` | Developer | Every run |
| **Live** | Real model behaviour | `evals/test_llm_clinical_reasoner_live.py` | Developer | Opt-in: `pytest -m live` |
| **Smoke** | A deployed system is up and wired correctly | `smoke/`, outside `evals/`, against `SMOKE_BASE_URL` | Developer | After each deploy (US-5.3b) |

The tester's acceptance tests form the outer loop: is the story done, as a user would see it? The developer's unit and integration tests form the inner loop: how is it built, and which rule broke? Both end up cited under *Verified by*.

## From acceptance criteria to tests

How to write a story is described in [How to Read These Stories](user-stories.md#how-to-read-these-stories). For the tester, the essentials are:

* **Criteria describe behaviour, not mechanism.** "A stale result cannot be accepted", not "the graph suspends at `interrupt()`". Endpoints and codes belong in the story's contract.
* **Every tagged criterion has at least one test, and every test traces to one criterion.** A test with no criterion means a criterion is missing; a criterion with no test is a promise nothing checks.
* **Cover what goes wrong, not only what goes right:** missing data, refusals, conflicts, and "nothing is saved".
* **Every new test must fail first.** A test that passes before the code exists proves nothing about that code. If it guards behaviour that already exists, say so in the story.
* **Over time,** a story's *Planned acceptance tests* become *Verified by* citations, which `evals/test_user_stories.py` keeps honest.
