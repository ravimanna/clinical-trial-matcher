---
description: PO session - refine a story until it is Ready, then hand it to the tester
argument-hint: US-<n>.<m>
---
Only the PO session runs this; otherwise stop. `<story>` below is $ARGUMENTS in lower case (`us-5.1`).

1. `git fetch --prune`. Work on local branch `<story>-po`:
   - if `origin/<story>` exists: `git switch -C <story>-po origin/<story>`;
   - otherwise: `git switch -C <story>-po origin/main`.
2. Read the story in `docs/user-stories.md`, the stories it depends on, `docs/cross-story-decisions.md` and Deferred Work.
3. Write the PO parts: story, criteria with IDs (`**AC1**`, …; never renumber), **Contract**, design constraints, Deferred Work rows.
4. Ask the human reviewer to settle every open decision (options plus your recommendation). Record each under **Decisions** with today's date.
5. Set `**Status:** Refined`; `uv run pytest evals/test_user_stories.py -q` must pass (Definition of Ready).
6. Show the diff. After the human reviewer approves: commit `Refine <STORY>: <title>`, then `git push origin HEAD:<story>`.
7. Next step for the human reviewer: tester window, new chat, `/write-tests <STORY>`.
