# Role session templates

One folder per Claude role session: `po`, `tester`, `developer`. Each holds:

- `rules.md`: installed as the worktree's `CLAUDE.local.md` (role identity and rules);
- `settings.json`: installed as the worktree's `.claude/settings.local.json` (permission denies);
- `database`: the database name the worktree's `.env` uses, so each role's test suite gets its own `<name>_test` database.

Install or refresh a role with `scripts/setup-role-worktree.sh <role>`. The installed copies are untracked, so edit the templates here and re-run the script. See `docs/development-process.md` (Role sessions).
