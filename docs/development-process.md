# Development Process

How a story moves from an idea to production: who does what, where each kind of test lives, and what each environment proves. The rules that Claude sessions follow are in [CLAUDE.md](../CLAUDE.md) (§5 Testing, §7 Git Workflow); this page explains them for people.

Parts of the flow are not built yet. They are marked with the story that adds them.

## Roles

One human reviewer approves every hand-off. Three Claude role sessions do the drafting, each in its own window and git worktree, and none of them decides or merges.

| Role | Writes | Does not |
|---|---|---|
| **Human reviewer** | Every decision. Approves the requirements before tests start, reviews the tests, and merges the story's pull request, which is its acceptance | Approve work they have not read |
| **PO session** | The *what* and *why* in [user-stories.md](user-stories.md): story, criteria (with `AC` IDs), Contract, Decisions, phase order, Deferred Work | Read the code, decide, or write another role's part |
| **Tester session** | *How it is proven:* the acceptance tests in `evals/acceptance/` and the story's **Acceptance tests** block, written from the story before any code exists | Read `app/`, or fit tests to the implementation |
| **Developer session** | *How it is built:* the code, its unit and integration tests, the story's Implementation & Guardrails, and Status `Implemented` | Edit the tester's tests or the PO's criteria ([When a session disagrees](#when-a-session-disagrees)) |

The split pays off even in a team of one. Criteria written from clinical need catch what criteria written from the code would miss, and tests written from the story catch what tests written from the code would miss.

## The flow

```
PO: refine ─► tester: failing tests ─► developer: make them pass ─► one PR + CI ─► merge = acceptance ─► staging ─► production
(reviewer      (reviewed while the       (test-first)                (automatic gate)                        (smoke)    (same image)
 approves)      developer starts)
```

All three roles push to one branch per story, `us-n.m`, and the developer opens its only pull request.

Every role command stops twice to explain, briefly and in plain terms: once before its work (the story's scope and decisions, how each criterion will be tested, the design) and once after it (the criteria, which test checks what, one path through the finished code). `/backlog` stops once, with its approval. The aim is that the human reviewer understands each story, not only approves it.

1. **Refine** (`/refine US-n.m`, PO session). Settle every open decision with the human reviewer, until the story meets the *Definition of Ready* in [How to Read These Stories](user-stories.md#how-to-read-these-stories). Mark it `Refined`, then push after the reviewer approves. This is the one gate before work starts: requirements are cheap to change now and costly later.
2. **Tester goes red** (`/write-tests US-n.m`, tester session). Write the acceptance tests and the story's Acceptance tests block. Each test must fail for the right reason, such as a missing endpoint rather than a broken fixture. Push as soon as that holds. The human reviewer reviews the tests while the developer starts; a test the reviewer changes arrives as one more push.
3. **Developer goes green** (`/implement US-n.m`, developer session). Work test-first beneath the acceptance tests: a small failing unit or integration test, the least code that passes it, then refactor. Write Implementation & Guardrails, mark the story `Implemented`, and run the verification gates.
4. **One pull request and CI.** The developer session opens the pull request for `us-n.m`. Its description lists the commits by role: requirements, tests, code. CI reruns every gate on a clean machine with a fresh database. *(CI: US-4.0, ✅.)*
5. **Review and merge.** The human reviewer reads each part and merges. The merge is the story's acceptance; there is no separate "mark complete" step. `main` accepts only pull requests that pass CI. *(Branch protection: US-4.0, ✅: admins included, no force-pushes.)*
6. **Staging.** Merging builds one Docker image, deploys it to staging with synthetic data, runs the migrations, then runs the smoke tests. Live-model tests run here nightly or on demand. *(US-5.3b.)*
7. **Production.** The same image that passed staging is promoted unchanged, by a deliberate approval. Rollback means redeploying the previous image, so migrations must be backward-compatible. *(US-5.3b.)*

## Role sessions

Each role session has its own worktree and rules. The rules are untracked local files installed from `.claude/roles/<role>/`, so each set binds only its own role:

| | PO session | Tester session | Developer session |
|---|---|---|---|
| Folder | `../<repo>-po` | `../<repo>-tester` | the main checkout |
| Permission denies | reading `app/` and `evals/`; editing outside `docs/` | reading and editing `app/`; editing outside `evals/acceptance/` and `docs/` | editing `evals/acceptance/` |
| Test database | none: it runs no database tests | `app_db_tester_test` | `app_db_test` |
| Commands | `/refine`, `/backlog` | `/write-tests` | `/implement` |

* **Setup:** `scripts/setup-role-worktree.sh po|tester|developer` creates the worktree if needed, and installs its `CLAUDE.local.md`, `.claude/settings.local.json` and `.env`, and links Streamlit's agent skills (`/developing-with-streamlit`) into the worktree's own `.venv`; the links are gitignored. Re-run it after changing a template or upgrading Streamlit. Sessions in the PO and tester worktrees also load the main checkout's `.claude/settings.local.json`, with each `/...` rule rooted at their own folder, so the developer template anchors its deny to the main checkout with `@MAIN_CHECKOUT@`, which the script fills in with that checkout's absolute path. Open each folder in its own window (`code ../<repo>-po`).
* **One session per story.** Start every story in a new chat. A story's state lives in its Status and on its branch, never in a chat. Each command starts by fetching, so there is nothing to clean up afterwards; `git fetch --prune` drops merged branches.
* **One branch, three worktrees.** Git won't check out one branch in two worktrees, so each session works on a local branch named for its role (`us-n.m-po`, `-tester`, `-dev`) and pushes to `us-n.m` with `git push origin HEAD:us-n.m`. Before pushing, it merges the latest with `git pull origin us-n.m`. Roles edit different files, or different sections of `user-stories.md`, so these merges rarely conflict.
* **Black-box helpers.** Acceptance tests install the fake AI provider with `fake_openai_provider(...)` from `evals/openai_fakes.py`. It replaces only the raw SDK client, so the app's own factories and wrappers still run, and the tester never imports from `app/`.
* **Limitation:** permission denies stop Claude's file tools, not shell commands (`cat app/…`, `sed -i`). Each role's rules forbid those too. Review is the backstop: the commits are listed by role, so an edit outside a role's part stands out.

## Pull requests other than stories

* **Backlog-only changes** (`/backlog <topic>`, PO session): reordering phases, adding, splitting or dropping stories, refining ahead, deferring work. Each goes on `backlog-<topic>` from `main` as a small pull request, and never touches a story that has a branch.
* **Process changes** (`process-<topic>`, developer session) are reviewed line by line.

## When a session disagrees

A session that thinks another role's part is wrong stops. It tells the human reviewer what is wrong, why, and what it proposes, and never edits that part itself. The owner fixes it on the story branch: the tester for a test or a reading, the PO for a criterion or the Contract, the developer for a design. Everyone else picks the fix up with their next `git pull`, and the commit is the durable record.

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
| **Acceptance** | One story's criteria, black-box through the API, each test traced to a criterion in the story's Acceptance tests block | `evals/acceptance/test_us_<n>_<m>_<slug>.py` | Tester session | Every run, including CI |
| **Guardrails** | Layering, logging rules, docs traceability, Definition of Ready, acceptance tracing | `evals/test_architecture_guardrails.py`, `evals/test_user_stories.py` | Developer | Every run |
| **Live** | Real model behaviour | `evals/test_llm_clinical_reasoner_live.py` | Developer | Opt-in: `pytest -m live` |
| **Smoke** | A deployed system is up and wired correctly | `smoke/`, outside `evals/`, against `SMOKE_BASE_URL` | Developer | After each deploy (US-5.3b) |

The tester's acceptance tests form the outer loop: is the story done, as a user would see it? The developer's unit and integration tests form the inner loop: how is it built, and which rule broke? The tester's tests are traced in the story's Acceptance tests block; the developer's decisive tests are cited under *Verified by*.

## From acceptance criteria to tests

How to write a story is described in [How to Read These Stories](user-stories.md#how-to-read-these-stories). For the tester, the essentials are:

* **Criteria describe behaviour, not mechanism.** "A stale result cannot be accepted", not "the graph suspends at `interrupt()`". Endpoints and codes belong in the story's contract.
* **Every tagged criterion has at least one test, and every test traces to one criterion,** by its `AC` ID in the Acceptance tests block. A test with no criterion means a criterion is missing; a criterion with no test is a promise nothing checks. `evals/test_user_stories.py` enforces both.
* **Cover what goes wrong, not only what goes right:** missing data, refusals, conflicts, and "nothing is saved".
* **Every new test must fail first.** A test that passes before the code exists proves nothing about that code. If it guards behaviour that already exists, say so in a *Reading*.
* **When the criterion is ambiguous,** record your interpretation as a *Reading* in the block. If the interpretation would change the criterion, take it to the PO session.
