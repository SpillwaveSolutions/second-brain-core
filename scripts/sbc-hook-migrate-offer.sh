#!/usr/bin/env bash
# SessionStart hook: offer the OKF v0.3 migration when the bundle in this
# repo is still in the legacy layout (planning-board #363, #364, #365).
#
# Silence is the contract. This prints nothing, and exits 0, unless a bundle
# is found AND `okf_migrate.py detect --quick` says it needs the migration or
# an interrupted run left a journal. It never migrates anything itself: it
# only adds a short note to the session so the agent can offer /sbc-migrate.
#
# Off switches:
#   SBC_MIGRATE_OFFER=0                    no offer at all
#   <bundle>/.okf-migrate-snooze           holds a date (YYYY-MM-DD); no offer
#                                          until that date has passed
set -uo pipefail

[[ "${SBC_MIGRATE_OFFER:-1}" == "0" ]] && exit 0

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# Claude and Codex send {"cwd": ...} on stdin. Read it if present, quietly.
CWD=""
if [[ ! -t 0 ]]; then
  CWD="$(python3 -c '
import json, sys
try:
    data = json.load(sys.stdin)
    print(data.get("cwd") or "")
except Exception:
    pass
' 2>/dev/null || true)"
fi
[[ -n "$CWD" && -d "$CWD" ]] || CWD="$(pwd)"

find_bundle() {
  if [[ -n "${SECOND_BRAIN_ROOT:-}" ]]; then
    local root="$SECOND_BRAIN_ROOT"
    [[ "$root" != /* ]] && root="$CWD/$root"
    [[ -f "$root/index.md" ]] && { echo "$root"; return 0; }
    return 1
  fi
  local name
  for name in knowledge sample-knowledge .okf; do
    if [[ -f "$CWD/$name/index.md" ]]; then
      echo "$CWD/$name"
      return 0
    fi
  done
  return 1
}

BUNDLE="$(find_bundle)" || exit 0

SNOOZE="$BUNDLE/.okf-migrate-snooze"
if [[ -f "$SNOOZE" ]]; then
  until_date="$(head -c 10 "$SNOOZE" 2>/dev/null || true)"
  today="$(date -u +%Y-%m-%d)"
  if [[ "$until_date" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ && ! "$today" > "$until_date" ]]; then
    exit 0
  fi
fi

emit() {
  python3 -c '
import json, sys
print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                         "additionalContext": sys.argv[1]}}))
' "$1"
  exit 0
}

if [[ -d "$BUNDLE/.okf-migrate-journal" ]]; then
  emit "Second Brain: an OKF migration in ${BUNDLE} was interrupted. Tell the user and offer /sbc-migrate, which runs \`okf_migrate.py recover\` first. Do not edit files in that bundle until it is recovered."
fi

TIMEOUT_BIN="$(command -v timeout || true)"
if [[ -n "$TIMEOUT_BIN" ]]; then
  OUT="$("$TIMEOUT_BIN" 25 python3 "$SCRIPT_DIR/okf_migrate.py" detect --quick --bundle "$BUNDLE" 2>/dev/null)"
else
  OUT="$(python3 "$SCRIPT_DIR/okf_migrate.py" detect --quick --bundle "$BUNDLE" 2>/dev/null)"
fi
RC=$?

# 10 means the bundle needs the migration. Anything else (0 = current,
# 2 = no PyYAML or no bundle, 124 = timeout) stays silent.
[[ $RC -eq 10 ]] || exit 0
[[ "$OUT" == *'"needs_migration"'* ]] || exit 0

emit "Second Brain: the knowledge bundle at ${BUNDLE} uses the legacy OKF v0.2 layout. At a natural pause, offer the user /sbc-migrate (one pass, nothing changes until they say yes, every file is checked and rolled back on any problem). If they decline, offer to snooze the reminder for 7 days. Do not migrate without consent."
