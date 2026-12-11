#!/usr/bin/env bash
# Install or refresh one Claude role session: po, tester or developer.
# The developer works in the main checkout; po and tester each get a sibling worktree
# (../<repo>-<role>). The role's templates in .claude/roles/<role>/ are copied in as the
# untracked CLAUDE.local.md and .claude/settings.local.json (filling in @MAIN_CHECKOUT@), and
# .env is the main checkout's with the tester's own database name, so the tester's and
# developer's suites never collide. It also links the Streamlit agent skills, which point into the
# worktree's own .venv, so re-run it after a Streamlit upgrade.
# Safe to re-run: it refreshes an existing worktree's rules.
set -euo pipefail

role="${1:-}"
case "$role" in po | tester | developer) ;; *) echo "usage: $0 po|tester|developer" >&2; exit 2 ;; esac

main="$(cd "$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")" && pwd)"
templates="$main/.claude/roles/$role"
if [ "$role" = developer ]; then
  target="$main"
else
  target="$(dirname "$main")/$(basename "$main")-$role"
  if [ ! -d "$target" ]; then
    git -C "$main" fetch --quiet origin
    git -C "$main" worktree add --detach "$target" origin/main
  fi
fi

mkdir -p "$target/.claude"
cp "$templates/rules.md" "$target/CLAUDE.local.md"
# Sessions in a linked worktree also load the main checkout's settings.local.json, with its
# "/..." rules rooted at their own folder: the developer's acceptance-test deny would bind the
# tester too. A template therefore anchors such a rule to this checkout as "/@MAIN_CHECKOUT@/...",
# which becomes the absolute "//<path>/..." form.
sed "s|@MAIN_CHECKOUT@|$main|g" "$templates/settings.json" >"$target/.claude/settings.local.json"

# The PO session runs no database tests, so it keeps the main checkout's .env unchanged.
if [ "$target" != "$main" ]; then
  if [ -f "$templates/database" ]; then
    database="$(tr -d '[:space:]' <"$templates/database")"
    sed -E "s#^(DATABASE_URL=.*/)[A-Za-z0-9_]+\$#\\1$database#" "$main/.env" >"$target/.env"
  else
    cp "$main/.env" "$target/.env"
  fi
fi

(cd "$target" && uv sync --quiet --extra dev --extra ui && uv run --quiet streamlit skills --yes >/dev/null)
echo "$role session ready in $target"
