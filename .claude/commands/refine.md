---
description: PO session - refine a story until it is Ready, then hand it to the tester
argument-hint: US-<n>.<m>
---
Only the PO session runs this; otherwise stop. `<story>` below is $ARGUMENTS in lower case (`us-5.1`).

At each **Stop**, explain briefly and in plain terms, invite questions, and end the turn; go on only when the human reviewer says so.

1. `git fetch --prune`. Work on local branch `<story>-po`:
   - if `origin/<story>` exists: `git switch -C <story>-po origin/<story>`;
   - otherwise: `git switch -C <story>-po origin/main`.
2. Read the story in `docs/user-stories.md`, the stories it depends on, `docs/cross-story-decisions.md` and Deferred Work. Explain the story's purpose, what it builds on, the Deferred Work rows that point at it, its scope, and every open decision together (options plus your recommendation). **Stop.**
3. Write the PO parts: story, criteria with IDs (`**AC1**`, …; never renumber), **Contract**, **Decisions**, Deferred Work rows.
4. Record each settled decision under **Decisions** with today's date. A new question that comes up while drafting goes back to the human reviewer first.
5. Set `**Status:** Refined`; `uv run pytest evals/test_user_stories.py -q` must pass (Definition of Ready).
6. Explain each criterion in plain terms (what it protects, what it rules out, how it would be observed), the Contract and what was deferred, then show the diff. **Stop.** After the human reviewer approves: commit `Refine <STORY>: <title>`, then `git push origin HEAD:<story>`.
7. Next step for the human reviewer: tester window, new chat, `/write-tests <STORY>`.
