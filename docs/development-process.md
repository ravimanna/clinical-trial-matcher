# Development Process

How a story moves from an idea to production: who does what, where each kind of test lives, and what each environment proves. The rules that Claude sessions follow are in [CLAUDE.md](../CLAUDE.md) (§5 Testing, §7 Git Workflow); this page explains them for people.

Parts of the flow are not built yet. They are marked with the story that adds them.

## Roles

One human reviewer approves every hand-off. Three Claude role sessions do the drafting, each in its own window and git worktree, and none of them decides or merges.

| Role | Writes | Does not |
|---|---|---|
| **Human reviewer** | Every decision. Approves the requirements before tests start, approves the tests before they're pushed, and merges the story's pull request, which is its acceptance | Approve work they have not read |
| **PO session** | The *what* and *why* in [user-stories.md](user-stories.md): story, criteria (with `AC` IDs), Contract, Decisions, phase order, Deferred Work | Read the code, decide, or write another role's part |
| **Tester session** | *How it is proven:* the acceptance tests in `evals/acceptance/` and the story's **Acceptance tests** block, written from the story before any code exists | Read `app/`, or fit tests to the implementation |
| **Developer session** | *How it is built:* the code, its unit and integration tests, the story's Implementation & Guardrails, and Status `Implemented` | Edit the tester's tests or the PO's criteria. If one looks wrong, it says so (see [When a session disagrees](#when-a-session-disagrees)) |

The split pays off even in a team of one. Criteria written from clinical need catch what criteria written from the code would miss, and tests written from the story catch what tests written from the code would miss.

## The flow

```
PO: refine ─► tester: failing tests ─► developer: make them pass ─► one PR + CI ─► merge = acceptance ─► staging ─► production
(reviewer      (reviewer approves,      (test-first,                 (automatic gate)                        (smoke)    (same image)
 approves)      branch is red)           branch green)
```

1. **Refine** (`/refine US-n.m`, PO session). Settle every open decision with the human reviewer. The story must meet the *Definition of Ready*: every criterion has an ID, there is a Contract, and no Open Decisions remain. `evals/test_user_stories.py` checks this. Set `Refined`, then push `us-n.m-refine` after approval.
2. **Tester goes red** (`/write-tests US-n.m`, tester session). On `us-n.m-tests`, started from the refine branch, write the acceptance tests and the story's Acceptance tests block. Each test must fail for the right reason, such as a missing endpoint rather than a broken fixture. Push after approval.
3. **Developer goes green** (`/implement US-n.m`, developer session). On `us-n.m-<slug>`, started from the tests branch, work test-first beneath the acceptance tests: a small failing unit or integration test, the least code that passes it, then refactor. Write Implementation & Guardrails, set `Implemented`, and run the verification gates.
4. **One pull request and CI.** The developer session opens the story's only pull request. It carries the requirements, test and code commits, listed by role. CI reruns every gate on a clean machine with a fresh database. *(CI: US-4.0, ✅.)*
5. **Review and merge.** The human reviewer reads each part and merges. That merge is the story's acceptance, so there is no separate "mark complete" step. `main` accepts only pull requests that pass CI. *(Branch protection: US-4.0, ✅: admins included, no force-pushes.)*
6. **Finish** (`/finish US-n.m`, every session). Each session returns to `main` and deletes its story branch. The next story starts in a new chat.
7. **Staging.** Merging builds one Docker image, deploys it to staging with synthetic data, runs the migrations, then runs the smoke tests. Live-model tests run here nightly or on demand. *(US-5.3b.)*
8. **Production.** The same image that passed staging is promoted unchanged, by a deliberate approval. Rollback means redeploying the previous image, so migrations must be backward-compatible. *(US-5.3b.)*

## Role sessions

Each role session has its own worktree, rules and test database. Its rules are untracked local files installed from the templates in `.claude/roles/<role>/`, so each set binds only its own role:

| | PO session | Tester session | Developer session |
|---|---|---|---|
| Folder | `../<repo>-po` | `../<repo>-tester` | the main checkout |
| Permission denies (`.claude/settings.local.json`) | reading `app/` and `evals/`; editing anything outside `docs/` | reading and editing `app/`; editing outside `evals/acceptance/` and `docs/` | editing `evals/acceptance/` |
| Test database | `app_db_po_test` | `app_db_tester_test` | `app_db_test` |
| Branches | `us-n.m-refine`, `backlog-<topic>` | `us-n.m-tests` | `us-n.m-<slug>`, `process-<topic>` |
| Commands | `/refine`, `/backlog`, `/finish` | `/write-tests`, `/finish` | `/implement`, `/finish` |

* **Setup:** run `scripts/setup-role-worktree.sh po|tester|developer`. It creates the worktree if needed and installs `CLAUDE.local.md`, `.claude/settings.local.json` and `.env` (with the role's database). Re-run it after changing a template. Then open the folder in its own VS Code window (`code ../<repo>-po`).
* **One session per story.** Start every story in a new chat. A story's state lives in `docs/user-stories.md` (its Status) and in its branches, never in a chat, so a fresh session loses nothing.
* **Limitation:** the permission denies stop Claude's file tools, not shell commands (`cat app/…`, `sed -i`). Each role's rules forbid those too. Review is the backstop: the story's pull request lists its commits by role, so an edit outside a role's part stands out.

## One pull request per story

Git won't check out one branch in two worktrees, so each role has its own branch, and each branch starts from the previous one:

```
origin/main ─► us-n.m-refine (PO) ─► us-n.m-tests (tester) ─► us-n.m-<slug> (developer) ─► one PR into main
```

* **The human reviewer gives two approvals before the pull request,** one in the PO window and one in the tester window. The single merge then accepts the requirements, tests and code together. `main` never holds criteria that nothing implements.
* **Changes mid-story flow down the chain.** The owner pushes to its own branch, and the next session runs `git merge origin/us-n.m-refine` (or `-tests`).
* **Backlog-only changes are the exception** (`/backlog <topic>`, PO session): reordering phases, adding, splitting or dropping stories, refining a story ahead, and deferring work.
  * They go on `backlog-<topic>`, started from `main`, as a small PO-only pull request.
  * They never touch a story that has a refine branch.
* **Process changes** (`process-<topic>`, developer session) are also their own pull requests, reviewed line by line.

## When a session disagrees

A session that thinks another role's part is wrong stops and tells the human reviewer three things: what is wrong, why, and what it proposes. It never edits that part itself.

* **A test or a reading:** the tester session fixes it on `us-n.m-tests`.
* **A criterion or the Contract:** the PO session fixes it on `us-n.m-refine`.
* **A design:** the developer session fixes it on its branch.

The next session down the chain merges the fix. The commit is the durable record, so nothing is lost when a chat ends.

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
