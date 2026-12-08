#!/usr/bin/env bash
# Codex equivalent of the Haiku okf-migration-checker agent.
#
# Runs the same checker prompt (agents/okf-migration-checker.md) through
# `codex exec` on a low-cost model, in a read-only sandbox, and writes the
# checker's reply next to the report. It never files a ticket: the parent
# session asks the user, then runs okf_migrate_tickets.py file --yes.
#
# Usage:
#   okf-migrate-check-codex.sh check  REPORT.json BUNDLE [--background]
#   okf-migrate-check-codex.sh triage OWNER/REPO        [--background]
#
# Settings:
#   SBC_CODEX_CHECK_MODEL   model for the checker (default gpt-5.1-codex-mini)
#   CODEX_BIN               codex executable (default: codex on PATH)
set -euo pipefail

SBC="$(cd "$(dirname "$0")/.." && pwd)"
MODEL="${SBC_CODEX_CHECK_MODEL:-gpt-5.1-codex-mini}"
CODEX="${CODEX_BIN:-codex}"

usage() { sed -n '9,12p' "$0" | sed 's/^# //' >&2; exit 2; }

MODE="${1:-}"; shift || true
BACKGROUND=0
ARGS=()
for a in "$@"; do
  if [[ "$a" == "--background" ]]; then BACKGROUND=1; else ARGS+=("$a"); fi
done

case "$MODE" in
  check)
    [[ ${#ARGS[@]} -eq 2 ]] || usage
    REPORT="$(cd "$(dirname "${ARGS[0]}")" && pwd)/$(basename "${ARGS[0]}")"
    BUNDLE="$(cd "${ARGS[1]}" && pwd)"
    [[ -f "$REPORT" ]] || { echo "report not found: $REPORT" >&2; exit 2; }
    OUT="${REPORT%.json}.check.md"
    TASK="Mode: check. REPORT=$REPORT BUNDLE=$BUNDLE SBC=$SBC"
    WORKDIR="$(dirname "$BUNDLE")"
    ;;
  triage)
    [[ ${#ARGS[@]} -eq 1 && "${ARGS[0]}" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]] || usage
    OUT="${TMPDIR:-/tmp}/okf-migrate-triage-${ARGS[0]//\//-}.md"
    TASK="Mode: triage. REPO=${ARGS[0]} SBC=$SBC"
    WORKDIR="$SBC"
    ;;
  *) usage ;;
esac

if ! command -v "$CODEX" >/dev/null 2>&1; then
  echo "codex not found; set CODEX_BIN or install the Codex CLI" >&2
  exit 3
fi

# The prompt is the agent body without its YAML frontmatter, so Claude and
# Codex run one checker definition.
PROMPT="$(awk 'NR==1 && /^---$/ {fm=1; next} fm && /^---$/ {fm=0; next} !fm' "$SBC/agents/okf-migration-checker.md")
$TASK"

run() {
  printf '%s\n' "$PROMPT" | "$CODEX" exec \
    --model "$MODEL" \
    --sandbox read-only \
    --skip-git-repo-check \
    --cd "$WORKDIR" \
    --output-last-message "$OUT" \
    - >/dev/null
}

if [[ $BACKGROUND -eq 1 ]]; then
  ( run || echo "checker failed (exit $?)" >"$OUT" ) </dev/null >/dev/null 2>&1 &
  echo "{\"started\": true, \"model\": \"$MODEL\", \"output\": \"$OUT\"}"
else
  run
  echo "{\"done\": true, \"model\": \"$MODEL\", \"output\": \"$OUT\"}"
fi
