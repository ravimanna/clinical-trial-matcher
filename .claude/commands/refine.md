---
description: PO session - refine a story until it is Ready, then hand it to the tester
argument-hint: US-<n>.<m>
---
Only the PO session runs this. If your `CLAUDE.local.md` is not the PO session's, stop and say so.

Refine $ARGUMENTS:

1. `git fetch`. If `origin/<story>-refine` exists (story id in lower case, e.g. `us-5.1-refine`), switch to it; otherwise `git switch -c <story>-refine origin/main`.
2. Read the story in `docs/user-stories.md`, its Depends on stories, `docs/cross-story-decisions.md` and the Deferred Work table.
3. Rewrite the PO parts of the story: persona and story, Acceptance Criteria with stable IDs (`**AC1**`, …; never renumber an existing ID), the **Contract**, design constraints and Deferred Work rows.
4. List every open decision with options and your recommendation, and ask the human reviewer. Record each answer under **Decisions** with today's date. Leave no **Open Decisions**.
5. Set `**Status:** Refined` and run `uv run pytest evals/test_user_stories.py -q`. The Definition of Ready must pass.
6. Show the human reviewer the story diff. After approval: commit (subject `Refine <story>: <title>`), then `git push -u origin HEAD`. Do not open a pull request: the story's one PR comes from the developer session.
7. Tell the human reviewer the next step: in the tester window, start a new chat and run `/write-tests <story>`.
