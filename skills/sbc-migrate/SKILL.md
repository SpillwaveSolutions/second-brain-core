---
name: sbc-migrate
description: Migrate a legacy OKF v0.2 second-brain bundle to OKF v0.3 in one checked pass, then run a low-cost background checker that explains holds and offers a ticket for the plugin. Use when the session-start note offers the migration, or the user says migrate, upgrade the bundle, or OKF v0.3.
---

# sbc-migrate

One pass, no hand rechecks. Nothing changes until the user says yes. Every
rewritten file is proven lossless, and `apply` rolls every file back if any
check fails. Details: [docs/MIGRATION.md](../../docs/MIGRATION.md).

Every question to the user is multiple choice with the recommended option
first and marked. Never ask an open question.

`M="${CLAUDE_PLUGIN_ROOT}/scripts/okf_migrate.py"`,
`T="${CLAUDE_PLUGIN_ROOT}/scripts/okf_migrate_tickets.py"`, and `BUNDLE` is
the bundle the session note named (default `knowledge`).

## 1. Recover first

If `BUNDLE/.okf-migrate-journal` exists, run `python3 "$M" recover --bundle BUNDLE`
and report what it restored before doing anything else.

## 2. Plan

```bash
mkdir -p .okf-migrate-reports
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
python3 "$M" plan --bundle BUNDLE > ".okf-migrate-reports/$STAMP-plan.json"
python3 "$M" plan --bundle BUNDLE --summary
```

Add `.okf-migrate-reports/` to `.gitignore` if it is not there: reports list
local paths. If the repo has `scripts/brain.py` (a Working Knowledge style
brain), also plan with `--writer brain` and use whichever plan holds fewer
files; say which you chose.

## 3. Ask

Show changed, held and the top hold reasons in three lines, then ask:

- **Migrate now (recommended)**: apply this plan; held files stay as they are.
- **Snooze 7 days**: write the date 7 days from today (`YYYY-MM-DD`) to
  `BUNDLE/.okf-migrate-snooze`.
- **Not now**: ask again next session.

## 4. Apply

```bash
python3 "$M" apply --bundle BUNDLE [--writer brain] > ".okf-migrate-reports/$STAMP-apply.json"
```

Exit 0 or 1 (1 = some files held) is success. Exit 3 means an error or a
retrieval difference and every file was rolled back: say so plainly.

## 5. Check in the background

Start the checker on the apply report (or the plan report if the user chose
not to apply) and keep working while it runs:

- **Claude Code**: spawn the `okf-migration-checker` agent (Haiku) in the
  background with `Mode: check. REPORT=<path> BUNDLE=<path> SBC=${CLAUDE_PLUGIN_ROOT}`.
- **Codex**: run
  `"${CLAUDE_PLUGIN_ROOT}/scripts/okf-migrate-check-codex.sh" check <report> BUNDLE --background`
  and read `<report>.check.md` when it exists. The model is
  `SBC_CODEX_CHECK_MODEL` (default `gpt-5.1-codex-mini`).

## 6. Offer the ticket

Relay the checker's reply. If it recommends a ticket, show
`python3 "$T" draft --report <report>` output's title and ask:

- **File the ticket (recommended)**: `python3 "$T" file --report <report> --yes`.
  A matching open ticket gets a "seen again" comment instead of a duplicate.
- **Skip**.

Tickets go to this plugin's own repository with the `okf-migration` label
and hold counts and category names only: no paths, titles, names or note
content. Never paste anything from the full report into a ticket.

## Maintainers: review migration tickets

To see which migrations people attempt and where they fail, run the checker
in triage mode: `Mode: triage. REPO=<owner/name>` (Claude), or
`okf-migrate-check-codex.sh triage <owner/name>` (Codex). It adds up open
`okf-migration` tickets by category and proposes up to three fixes.
