# Changelog

## Unreleased

## 0.4.1 (2026-12-16)

OKF v0.3 declaration release. What changes for you:

- **New bundles say they are OKF v0.3.** `init-bundle` writes a root
  `index.md` with `okf_version: "0.3"` and an SPDX `license` (MIT unless you
  pass `--license`).
- **Your existing root stays yours.** On an existing bundle `init-bundle`
  adds only a missing `title` or `description`, never rewrites the body or
  links, and never raises the version. A folder that already holds notes
  gets `"0.2"` until it is migrated.
- **The migration finishes by declaring v0.3.** A full `okf_migrate.py`
  run adds a `declare` step that sets the root to `"0.3"` only once nothing
  is held and the validator agrees, so a bundle that needs repairs declares
  on its second `apply`.
- **The startup check tells you why.** `detect --quick` offers the
  declaration to a bundle an earlier release migrated, and reports the
  reason when it does not declare.
- **The sample bundle declares `"0.3"`** with an MIT license.

### Methodology

- **Tests.** The #368 commits add 25 unit tests in
  `tests/test_okf_migrate.py` and `tests/test_trust_v03.py`. They cover held
  files, step subsets, W119 fallback paths, E002, relative and symlinked
  bundles, unusual or empty root blocks, YAML end markers, CRLF roots,
  frontmatter fences with trailing blanks, SPDX license checks, and
  byte-for-byte preservation of root bodies and links.
- **CI.** Each change passed the repo CI: script compile, the full unit
  suite, sample-bundle validation, the extension-key policy check, and the
  OKF conformance check (the vendored OKF v0.3 validator run against
  `sample-knowledge` with `okf-baseline.json`).
- **Four review rounds on planning-board #368.** Each round's findings were
  fixed in their own commit (see the review notes below) before the next
  round. No scores were recorded for these rounds.
- **Model spend.** No model run was part of testing; the checks are
  deterministic.
- **Shared files changed:** `scripts/okf_migrate.py` and
  `scripts/sbc_common.py` (plus `docs/MIGRATION.md`).

### Details

- Declare OKF v0.3 (planning-board #368). `init-bundle` writes a new root
  `index.md` with `okf_version: "0.3"` and `license: MIT` (`--license` to
  change it). On an existing bundle it keeps the root frontmatter and body
  and adds only a missing `title` or `description`; it never raises the
  version. The migration
  has a `declare` step that sets the root to `"0.3"` once no file is held.
  The sample bundle declares `"0.3"` with an MIT license.
  Review fixes: `declare` runs only in a full run, never with a `--steps`
  subset; `detect --quick` offers it to a bundle an earlier release
  migrated; an unusual root block is refused, not crashed on, and an
  unquoted `0.3` is quoted. `init-bundle` adds missing keys as new lines
  without rewriting links or the body, checks `--license` is an SPDX id,
  and does not declare `"0.3"` on a folder that already holds notes.
  Review 2 fixes: `declare` also refuses while any path field still
  resolves only through the v0.2 root fallback (validator W119), reads the
  root with the same strict reader as every other file, and refuses a CRLF
  root. `init-bundle` treats an empty value as present, leaves a CRLF or
  flow-style root untouched, writes `okf_version: "0.2"` on a folder that
  already holds notes (so hooks still find it), and ignores dot folders
  such as `.github` when it checks for notes.
  Review 3 fixes: the W119 check resolves the bundle path first, so a
  relative or symlinked `--bundle` is counted. `declare` waits until a run
  changes no other file, so the validator reads repaired files from disk:
  a bundle that needs repairs declares on its second `apply`. It also
  refuses while the validator reports E002 or the root has no `license`.
  `init-bundle` reparses before it writes, so it never adds keys after a
  YAML `...` end marker, and it fills an empty root block.
  Review 4 fixes: `declare` refuses while any file opens its frontmatter
  with a `---` line that has trailing blanks (the OKF validator does not
  read that as frontmatter, so it could hide a bare path or leave the root
  at W125), requires an SPDX license id, and keeps an inline comment on
  the `okf_version` line. `detect` reports why it did not declare.

## 0.4.0 (2026-12-08)

OKF v0.3 release. What changes for you:

- **Trust tiers.** `generated: {by, at}` and `verified` events give each
  concept a tier: unverified, machine-confirmed, or human-reviewed.
- **Lifecycle words.** `status` is `draft`, `stable`, or `deprecated`.
- **Typed edges in the body.** Each frontmatter edge also has a plain body
  link, so OKF-only readers follow it.
- **YAML-safe frontmatter.** Values that YAML would misread are quoted.
- **`x-` extension keys.** A new non-OKF key is named `x-<project>-<name>`.
- **One-pass migration.** `scripts/okf_migrate.py` moves an OKF v0.2 bundle
  to v0.3 in one pass. A startup note offers `/sbc-migrate` only when a
  bundle needs it, and a low-cost checker (Haiku in Claude Code, a Codex
  mini model in Codex) explains each held file.
- **Derived ranking ships off.** `OKF_RANK=derived` is opt-in.

### Methodology

- **One-pass migration, tested on heavy legacy fixtures.** Second Brain
  Core's `okf_migrate.py` does every OKF v0.3 repair in one pass. Its suite
  (more than 270 tests) runs it on fixtures that carry the legacy spellings found in real
  brains.
- **Retrieval checked before and after.** Each apply runs the real recall and
  the trust tier for every concept before and after the rewrite. If the
  rewrite breaks recall, the run rolls back and keeps the old bytes.
- **13 Tech Council review rounds.** Three reviewer seats (Grok, Codex, and
  Claude Opus) graded the migration in each round. The final round passed at
  79/100 with no reproduced blockers.
- **A live repair of one private brain.** The migration ran on a
  2,535-file private brain: it rewrote 2,293 files and held 242 for a later
  fix. Retrieval did not change, and a second run found 0 changes.
- **Derived ranking measured before release.** The retrieval lab ran
  `OKF_RANK=derived` on the #315 KPIs. Recall and tokens were identical to
  the default ranking, so derived ranking ships off.

### Details

- Frontmatter key policy (planning-board#371, OKF v0.3 section 4.1): a new
  non-OKF key is named `x-<project>-<name>`. `docs/EXTENSION-KEYS.md` states
  the rule, `schemas/okf-concepts/extension-keys.json` lists OKF keys,
  registered prefixes, and 91 grandfathered keys with their owners, and
  `scripts/sbc_extension_keys.py check` fails on a new unprefixed key in a
  schema or bundle. No key is renamed.
- Startup migration offer and low-cost checkers (planning-board #363, Rick's
  #342 rules). A `SessionStart` hook (Claude Code and Codex) runs
  `okf_migrate.py detect --quick` and, only when the bundle still needs the
  migration or a run was interrupted, adds one note offering `/sbc-migrate`.
  It is silent otherwise; `SBC_MIGRATE_OFFER=0` or a dated
  `.okf-migrate-snooze` file turns it off. The new `sbc-migrate` skill plans,
  asks, applies, and starts a background checker: the `okf-migration-checker`
  agent on Haiku in Claude Code, or `scripts/okf-migrate-check-codex.sh` on
  `gpt-5.1-codex-mini` (`SBC_CODEX_CHECK_MODEL`) in Codex, read-only. The
  checker explains each hold and, with the user's yes, files one ticket on
  the plugin's repository through `scripts/okf_migrate_tickets.py`: counts
  and category names only, never paths or note content, and a repeat of
  the same failure adds a comment instead of a new ticket. `triage` adds up
  open `okf-migration` tickets so maintainers can see which migrations
  people attempt and where they fail. Reports now name the `writer`.
- Derived-signal pack ranking, off by default (planning-board #370, AI-XF
  section 7.2). With `OKF_RANK=derived`, each hop's neighbors are ordered by
  trust tier, freshness (`stale_after`; an unparseable value is never
  fresh), inbound `supports`/`evidenced_by`, open `contradicts`, then
  asserted `confidence`. The pack bound is unchanged. Pack JSON reports
  `rank` and the signals used. Shared module `scripts/okf_rank.py`. It is
  promoted to the default only after the retrieval lab measures a gain on
  the #315 KPIs.
- Tech Council round 12 on 19ee351 (#363). `recover` checks every file in
  the manifest, so an emptied or edited progress record can no longer skip
  a restore and delete the backups; a file it cannot account for is refused
  and the journal kept. `write` over invalid frontmatter keeps exit 2 and
  the repair hint, refuses an `x-sbc-legacy` that is not a mapping, and
  `verify` accepts `verified: null` again. A title of `0` shows in pack
  summaries; `validate` still asks for the quoted spelling `"0"`, since old
  readers read it as text. Round 13: `recover` survives a damaged progress
  record and its refusal says how to clear an edit; a review time with an
  offset is converted to UTC before a later edit is stamped after it.
- Tech Council round 11 on e816d4d (#363). The journal writes an empty
  progress record before its manifest, so `recover` can tell a run that
  replaced nothing from one whose progress was removed by hand; in that
  case a file holding neither old nor new bytes is refused and its backup
  kept. A recall failure rolls back unless it names a file this run left
  alone. `recover` never cleans temp files through a linked folder.
  `verify` refuses null keys and paths outside the bundle. `write` keeps
  legacy `verified`, `timestamp` and `author` under `x-sbc-legacy`, tells
  `true` from `1`, and reports a conflict without a traceback. A title of
  `0` is a title.
- Tech Council round 10 on 445e6f2 (#363). A rewrite that breaks a real
  recall which worked before now rolls back (`recall_broken_by_rewrite`);
  the probe also runs the trust tier for every concept. `sbc_common.py
  write` keeps a legacy `verified` value (true, or a note) under
  `x-sbc-legacy` instead of dropping it. `pack --root` accepts a number
  title. `recover` checks every file when the progress record is missing,
  restoring only bytes the run wrote, and never writes through a folder
  that became a symbolic link. Held: a log line indented with a non-ASCII
  space after an entry. Line-path comments keep trailing spaces, and a log
  titled `0` gets the heading `# 0`.
- Tech Council round 9 on 8e12964 (#363). `recall_ready` now also runs
  the real recall and reports `recall_error` when it raises, and recall no
  longer crashes on a list-valued `status`. `sbc_common.py verify` refuses
  to overwrite a legacy `verified` value (true, or a note) instead of
  replacing it. `recover` keeps going after a read error, and never widens
  a file mode the user tightened. Held, never guessed: an index
  description that cannot be one body line, and a log line left of its
  entry's content column (paragraphs, quotes). The legacy comment escapes
  NEL and Unicode line separators. YAML comments keep trailing spaces, and
  a number title becomes a heading.
- Tech Council round 8 on 0770575 (#363). Held, never guessed: a
  non-ASCII space (U+00A0, U+3000, U+2000 to U+200A) at the edge of a value
  the line reader would strip, a log list item left of its entry's content
  column (wide bullets, ordered items), and an index or log title that
  cannot become a one-line heading. One failed restore no longer stops a
  rollback: the rest are restored and the journal is kept for a retry.
  Cleanup errors are reported on every `recover` path. A list-valued
  `status` no longer crashes the retrieval check. Known and accepted: a
  body of only line breaks, and blank log lines, are normalized away (no
  reader sees them), and a page with a bare CR is held even when nothing
  else would change.
- Tech Council round 7 on 401e14c (#363). Held, never guessed: bare CR
  line breaks anywhere in a file, frontmatter with vertical tab, form feed,
  NEL or Unicode line separators, and a log bullet one space in (a sibling
  of the entry above, not a child). A body of only spaces, tabs or U+00A0
  is kept. A tombstone is deleted only after the bundle directory is
  synced. A cleanup warning exits 3, so an unattended run is not mistaken
  for success, and a cleanup error during `recover` is reported instead of
  raised.
- Tech Council round 6 on 4c34a34 (#363). Held, never guessed: logs with
  CDATA, declarations, processing instructions or closing tags, log and
  index pages with line breaks other than `\n` (CRLF, CR, Unicode
  separators), unindented undated text after a log entry in any log, and a
  second legacy comment on a log with no frontmatter. Body checks split on
  `\n` only. A journal folder is only removed by the call that created it,
  so a lost race never deletes another run's backups. Once the commit is
  recorded, a later sync or cleanup failure reports `applied` with a
  warning to run `recover`. `recover` restores first and cleans temp files
  and the tombstone afterwards, so neither can block a rollback. File
  browser litter (`.DS_Store`, `._*`) in a journal is ignored, and a folder
  holding only `committed.tmp` is not taken for a journal.
- Tech Council round 5 on dfd2612 (#363). Held, never guessed: logs with
  HTML blocks or comments, an undated bullet after a dated log entry,
  multi-line plain strings, and times that overflow when normalized (a
  year-1 time no longer stops planning for the whole bundle). When the log
  sort moves entries, the legacy comment lists where they came from, so
  logs that differ only in order never give the same page. A journal or
  tombstone holding anything this tool does not write is never deleted,
  and the tombstone is checked before the journal is opened. A failed
  `committed` write rolls back. `recover` skips a temp file it cannot read.
- Tech Council round 4 on cd6d3e4 (#363). A finished run retires its
  journal by renaming it to a tombstone before deleting it, so a cut
  cleanup can never leave half the backups; `apply` and `recover` clear a
  leftover tombstone. The `committed` marker is published by rename and
  must read `ok`. `recover` syncs every restored file's directory before it
  drops backups, retries included. Held, never guessed: list items the old
  hand-written reader read as maps (`- urn:x`, `- todo:`), logs with code
  fences, log entries before their first dated heading, and explicit YAML
  tags. A headerless log records the headings it made up. Undated text that
  opens a day stays at the top of that day. A bare timestamp read by the
  line reader is no longer held. `#` lines inside block scalars are text,
  not comments. Recall readiness uses the canonical reader and counts index
  and log pages, and a bare `---` opens a block as it does in Core.
- Tech Council round 3 on d7f4375 (#363). Held, never guessed: comments
  on block-scalar headers in lists and tagged values (read from YAML
  tokens), `~`, `Null` and `NULL` spellings, flow collections and list
  booleans the line reader kept as text, quoted values YAML reads another
  way, a frontmatter fence glued to a value, a repeated log heading, a log
  entry under another date's heading, a `generated` flag that cannot become
  a dated event, and an old CLI record when the yaml step is not selected.
  Unchanged files must pass the canonical reader. Directory syncs raise on
  error. `apply` writes a `committed` marker before it deletes backups, so
  `recover` finishes an interrupted cleanup. `recover` deletes a temp file
  only when its bytes match the run's new file, and a write steps aside
  from a temp name it does not own.
- Tech Council round 2 on c7c69dd (#363). `--writer brain` is removed:
  brain.py left newlines and plain spellings unquoted, so no path could
  prove what it was given; the default mode holds those records instead.
  Index and log comments list the lines the step made up (`_added`), and
  values JSON cannot keep exactly are held. A log heading with no entry of
  its date is held. Spelling paths are tuples (a key named `a.b` is not
  `a` then `b`). Block-scalar header comments, line-read values YAML would
  retype, hard links, symlinked directories and `generated: true` beside a
  bad timestamp are held. The lock file is never unlinked while held,
  journal directory entries are synced before the first replace, and
  `recover` removes only the temp files the run could have made. The
  test-generated sample pack is no longer committed.
- Migration hardening from the Tech Council review of 7b06b7d (#363).
  Spelling checks run under `--writer brain` too, and the flag now holds
  lists whose boundaries it cannot prove. Held, never guessed: non-string
  and colliding keys, anchors and aliases, symlinks, BOM files, escaped
  surrogates, flow values the line reader kept as text, comments on index
  and log pages, duplicate added lines, impossible log dates, and trust
  fields that are not dated `{by, at}` events. Every output passes the
  canonical reader. A lock serialises `apply` and `recover`; `recover`
  keeps a journal whose manifest is missing after progress and removes only
  its own temp files; a journal write error leaves nothing behind; `detect`
  exits 10 only when files would change. Dead layout code removed.
  `append_log` matches the day heading as a whole line.
- Migration hardening from Codex's re-review (planning-board #363,
  issuecomment-7497982663). A plain value whose spelling the rewrite would
  change (`007`, `0x1F`, `yes`) is held instead of retyped. Index and log
  pages keep their whole original frontmatter in the legacy comment, so
  distinct inputs never collapse. `--writer brain` no longer picks list
  boundaries: a layout record with tags or links is held. A verified event
  is never written without a valid date, and `--now` must be a valid time.
  `apply` re-reads each file before replacing it and stops on an edit made
  after planning; the journal is private (0700/0600), its manifest is
  published by atomic rename, and `recover` restores only files the run
  started, only from backups whose checksum matches, and clears a partial
  journal. A no-change `apply` still reports recall readiness, and exits 1
  when recall cannot read the bundle.
- Lifecycle words follow OKF v0.3 section 5.4 (planning-board #366).
  `status` is `draft`, `stable` or `deprecated`; `write` defaults to
  `stable` and keeps a richer word (for example `recorded`) under
  `x-sbc-record`. New `retire` and `move` commands deprecate a concept with
  `superseded_by`, a body link and a log entry; a move leaves a tombstone
  at the old path. Packs follow `superseded_by`, recall skips deprecated
  concepts. The migration's new `lifecycle` step maps every legacy word,
  keeps it verbatim (`x-rkc-review` for research nodes), derives
  `superseded_by` from a unique inbound `supersedes` edge, and retires
  `truth_state: superseded`. Shared module `scripts/okf_lifecycle.py`.
- Typed edges are mirrored as body links (planning-board #369, OKF v0.3
  section 6.1, AI-XF 6.1 and 6.4). `write --link REL:/path.md` and the new
  migration step `edges` write each in-bundle edge both in frontmatter
  `links` and as a plain `## Related` body link, with spaces
  percent-encoded. Entries carry both `target` and `to` for one release;
  readers accept `target`, `to` or `href`, and packs follow relative body
  links. A test shows an OKF-only reader reaches every in-bundle edge after
  migration, with the retrieval snapshot unchanged. New shared module
  `scripts/okf_edges.py`. sample-knowledge is migrated.
- One-pass bundle migration to OKF v0.3 (planning-board #363, #364, #365):
  `scripts/okf_migrate.py detect|plan|apply`. It repairs frontmatter,
  strips subdirectory index frontmatter, dates `log.md`, and moves
  provenance to `generated`/`verified`. Each file is checked for lossless
  readback before it is written; anything doubtful is held, unchanged, in
  the report. See `docs/MIGRATION.md`.
- Migration hardening after review (#363): the writer's typed input decides
  a legacy value. Old Core CLI records go through Core's verified repair
  (`007` and `null` stay strings; a possible multi-line value is held);
  `--writer brain` asserts the brain.py layout. Duplicate keys, explicit
  nulls, `x-sbc-legacy` collisions and index/log metadata are held or kept,
  never dropped. Only a boolean `verified: true` becomes an event, and an
  invalid timestamp holds it. `apply` journals every original, keeps
  permission bits, compares the real Core recall and pack readers before
  and after (including `_archive/`), and rolls everything back on any error
  or difference; `recover` finishes a killed run. Log entries with the same
  date keep their order, so a rerun is byte-stable.
- `write` moves `generated.at` past the newest review when content changes
  in the same second, so an edit always makes earlier reviews stale.
- Writers emit OKF v0.3 shapes (#364, #365). Folder `index.md` pages and
  `log.md` carry no frontmatter; the log gets `## YYYY-MM-DD` headings,
  newest first. `write` records `generated: {by, at}` instead of
  `timestamp` and `author`, and keeps `generated.at` when the meaning is
  unchanged, so a review stays current. New `verify` records a review; an
  agent cannot record a `human:` event. Context packs and recall JSON
  report the trust tier (unverified, machine-confirmed, human-reviewed).
  sample-knowledge is migrated.
- YAML-safe frontmatter (planning-board#363, OKF v0.3 section 4). Writers
  quote every value that a YAML parser would misread, such as
  `Grok Bot: X`, a leading dash, `yes`, or `0.2`. The rule lives in
  `scripts/okf_v03.py`; `tests/test_okf_v03.py` holds the cases every
  ContentPack copy must pass. Lists of mappings keep every key.
- Invalid frontmatter is an error, not a silent fallback. `validate` names
  the file and line; `pack` and recall stop with a hint. The hand-written
  parser stays only for `sbc_common.py repair-frontmatter`, which quotes the
  breaking values and changes nothing else (`--dry-run` to preview).
- Upgrade note: run `repair-frontmatter --bundle <bundle>` on an existing
  bundle before or with this release. The post-edit hook validates the
  whole bundle, so an unrepaired file blocks writes until it is fixed.
- sample-knowledge: the four `author: Grok Bot: Second Brain Core` values
  are quoted.


## 0.3.8

- Query-time retrieval contract: `docs/RETRIEVAL.md` plus parent skill
  `/sbc-retrieve`. Parent spawns a child for Q&A; search and pack stay
  off the parent context.
- `sbc_common.py pack --tiny --summary`: 1 hop / 8 nodes, compact
  card-friendly stdout, bodies off, fail-closed token budget.
- Foundation retrievers stay in PKC / SAC / DEKC / RKC. Core does not
  absorb those agents.


## 0.3.7

- WikiTicket SDD (worklog) is the tracking system for this plugin.


## 0.3.6

- Three-host hooks: Codex + Cursor-native when Claude hooks exist.


## 0.3.5 — 2026-08-17

- **Cursor host.** `.cursor-plugin/plugin.json` (Cursor Plugins) plus `.cursor/rules/second-brain.mdc`. Docs: `docs/CURSOR.md`. `docs/GROK_BOT.md` now covers Grok Bot spawning Cursor cloud agents.

## 0.3.4 — 2026-08-17

- **Fleet actor registry.** If the operator `actors.json` lists `actors`,
  `brain_session.py open` fails closed on an unknown actor. No registry
  keeps the old behavior.
- **Type allowlist.** `restrict` maps a type to allowed actors. Pack +
  operator lists intersect. DailyDigest / WeeklyDigest are CoS-only.
- Pack roots are packing hints, not access control (`docs/ISOLATION.md`).
- Sample: `actors.sample.json`. Paths only.

## 0.3.3 — 2026-08-16

- ContextPack has a **token budget**: default 1/4 of the model window
  (`SECOND_BRAIN_WINDOW_TOKENS`, default 128000 → 32000 tokens). Override with
  `--max-tokens` or `SECOND_BRAIN_PACK_MAX_TOKENS`.
- Pack is **fail-closed** when the rendered subgraph exceeds the budget. Node
  clip (`--max-nodes`) is not a token budget and does not write a truncated pack.
- **Bodies off** unless that node is the pack root. Neighbors keep title, type,
  path, and frontmatter `description` only.
- Token estimate is chars/4. Success JSON reports `tokens`, `budget`, `window`.

## 0.3.2 — 2026-08-16

- Codex / Claude PostToolUse hook is **fail-closed**: `sbc-hook-validate.sh` runs `sbc_common.py validate` after `apply_patch` / Write / Edit and exits non-zero on a broken bundle.
- Removed the SessionStart print reminder (a reminder is not a harness).
- Writes outside a knowledge bundle stay a silent no-op.

## 0.3.1 — 2026-08-16

- Privacy: isolation tests and docs use only fictional **lumenfield-detector** / **northstar-console** actors.
- `scripts/brain_session.py` marked as the canonical isolation helper; foundation packs vendor this copy.


## 0.3.0 — 2026-08-15

- Grok Bot onboarding: `docs/ONBOARDING.md` (LLM-wiki history, destination state, public repo list)
- Full type ownership in `docs/GROK_BOT.md` (every registry noun, not a subset)
- Registry folders filled so writes land in the right catalog
- Linked Northstar sample graph (typed edges, packable in 2 hops)
- Version stamps aligned across plugin.json, marketplace, and package.json
- README related-plugins list now covers the whole suite plus foundations

## 0.2.0 — 2026-08-15

- Write isolation: `scripts/brain_session.py` (worktree + branch + PR)
- Required `--author` / `SECOND_BRAIN_IDENTITY`; emit `WriteEvent` on write
- Agent Plugins 1.0 root `plugin.json`
- `docs/GROK_BOT.md`, `docs/LANG_CHAIN_DEEP_AGENTS.md`, `docs/ISOLATION.md`
- Codex hooks (`.codex-plugin` + `hooks/hooks.json`)
- Skill `sbc-session`

## 0.1.0 — 2026-08-14

- Initial public release
- Nouns: Concept, ContextPack, TypedEdge, AgentIdentity, WriteEvent
- Skills: sbc-init, sbc-capture, sbc-pack, sbc-validate, sbc-doctor
- Dual-host plugin manifests (Claude Code + Grok Build)
