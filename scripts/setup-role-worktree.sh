#!/usr/bin/env bash
# Install or refresh one Claude role session: po, tester or developer.
# The developer works in the main checkout; po and tester each get a sibling worktree
# (../<repo>-<role>). The role's templates in .claude/roles/<role>/ are copied in as the
# untracked CLAUDE.local.md and .claude/settings.local.json, and .env is the main checkout's
# with the role's own database name, so every role's tests run against their own database.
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
cp "$templates/settings.json" "$target/.claude/settings.local.json"

database="$(tr -d '[:space:]' <"$templates/database")"
if [ "$target" != "$main" ]; then
  sed -E "s#^(DATABASE_URL=.*/)[A-Za-z0-9_]+\$#\\1$database#" "$main/.env" >"$target/.env"
fi
grep -q "^DATABASE_URL=.*/$database\$" "$target/.env" || {
  echo "warning: $target/.env does not point DATABASE_URL at $database" >&2
}

(cd "$target" && uv sync --quiet --extra dev)
echo "$role session ready in $target (tests use ${database}_test)"
