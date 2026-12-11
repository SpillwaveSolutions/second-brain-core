# Migrating a bundle to OKF v0.3

`scripts/okf_migrate.py` converts a legacy (v0.2) bundle in one pass. It
walks the bundle recursively, changes every file that needs it, and checks
its own work. Nobody rechecks nodes by hand. Tickets: planning-board #363,
#364 and #365, under the migration rules on #342.

```bash
python3 scripts/okf_migrate.py detect --bundle knowledge   # exit 10: migration needed
python3 scripts/okf_migrate.py plan   --bundle knowledge --summary
python3 scripts/okf_migrate.py apply  --bundle knowledge --actor-map actors.json
python3 scripts/okf_migrate.py recover --bundle knowledge  # only after an interrupted apply
```

`plan` never writes. `apply` writes all planned files or none:

1. Every original is saved to a private `.okf-migrate-journal/` (0700,
   files 0600). Its manifest of checksums and permission bits is published
   last, by an atomic rename, before the first file is replaced.
2. Each file is re-read just before it is replaced. If it changed since the
   plan, the run stops and rolls back. Each replacement is atomic and keeps
   the file's permission bits.
3. The real Core readers then run over the whole bundle and the result is
   compared with what the legacy reader saw (`retrieval_check`). The real
   recall also runs. The run rolls back (`recall_broken_by_rewrite`) when
   recall worked before the rewrite and fails after, or when it now fails
   on a file this run wrote or for a reason that names no file. A failure
   on a file the run left alone (a held legacy file) does not roll back;
   the report says `recall_ready: false` with `recall_error`.
4. On any error, or any retrieval difference, every file is restored from
   the journal and the report carries `rollback`. On success a `committed`
   marker is published by rename, every touched directory is synced, and the
   journal is renamed to `.okf-migrate-journal.done` before it is deleted. A
   cut cleanup therefore leaves the whole journal (which `recover` sees as
   committed) or a tombstone (which `apply` and `recover` delete), never a
   journal with some backups gone. Neither command deletes a journal or
   tombstone that holds anything this tool does not write; it stops instead.
   If the `committed` marker cannot be written, the run rolls back. Once it
   is written, the run counts as applied; a later cleanup failure only adds
   a warning to run `recover`, which finishes the cleanup (exit 3).

If the process is killed mid-run, the journal stays. `apply` refuses to run
over it (exit 4). `recover` checks every file in the manifest (the progress
record is only a hint, since it can be edited by hand). It restores a
file only if it still holds the migrated bytes and its backup matches the manifest checksum; anything else is refused and the
journal is kept. If you edited a file after the crash that the run never
reached, `recover` refuses it too, because it cannot tell your edit from a
damaged migration: revert the edit and run `recover` again, or, once every
other file reports restored, delete `.okf-migrate-journal` by hand. A
leftover temp file is deleted only when its bytes are the
run's new bytes; any other file at that name is left alone. A run killed
before the manifest was published replaced nothing, so `recover` just
removes the partial journal. A second `apply` changes nothing except the
root declaration, which waits for a run where no other file changes (see
the `declare` step), and still
reports `retrieval_check.recall_ready`. One `apply` or `recover` runs per
bundle at a time (`.okf-migrate.lock`), and every written file must pass the
canonical reader; `apply` exits 1 when files are held or recall cannot read
the whole bundle.

## Steps

| Step | Ticket | What changes |
|------|--------|--------------|
| `yaml` | #363 | Frontmatter that YAML rejects or misreads is written again with the YAML-safe writer (`okf_v03.py`). |
| `index` | #364 | `index.md` below the bundle root loses its frontmatter. A missing `# heading` comes from `title`. The root index is left for #368. |
| `log` | #364 | `log.md` loses its frontmatter and gets `## YYYY-MM-DD` headings, newest first. Text before the first entry stays under the title. A log with a code fence, any HTML block, comment, CDATA or tag line, unindented undated text after a dated entry, line breaks other than `\n`, or entries before its first dated heading, is held. When the sort moves entries, their original positions are listed (`_order`). Headings the step made up are listed in the legacy comment, also on logs with no frontmatter. |
| `trust` | #365 | `timestamp` and `author` become `generated: {by, at}`. `verified: true` becomes a current event by `okf-migrate/0.3`, so readers report it as machine-confirmed. `verified: false` and boolean `generated` leave no event. |
| `lifecycle` | #366 | `status` becomes `draft`, `stable` or `deprecated` (OKF v0.3 section 5.4). The old word stays verbatim under `x-rkc-review` for `/research/` nodes and `x-sbc-record` elsewhere. A workflow word with no mapping (`open`, `done`, `published`) becomes `stable`, because the old readers treated it as current; it is kept the same way and counted in `unmapped_status`, so a checker can offer a ticket. A deprecated node named by exactly one inbound `supersedes` edge gets `superseded_by`. `truth_state: superseded` moves under `x-sbc-legacy` once `superseded_by` says the same. |
| `declare` | #368 | The root `index.md` declares `okf_version: "0.3"` (OKF v0.3 section 8.1), but only when no file is held, no other file changes in the same run, the root `license` is an SPDX id, the OKF validator finds no W119 (v0.2 root fallback) and no E002 (unparsed frontmatter), and the validator reads every file's frontmatter where the migration does (an opening `---` with trailing blanks is refused), because the declaration is a promise about every file. A bundle that needs repairs therefore declares on the second `apply`, after the repaired files are on disk. Only the `okf_version` value changes; an inline comment on that line stays. An unknown version is left alone. The report says why a bundle was not declared. |
| `edges` | #369 | Each `links` entry gets both `target` and `to` (same value) for one release. Every in-bundle edge that the body does not link yet gets a plain body link under `## Related`, so OKF-only readers see it. Lines are only added. An entry whose `target` and `to` disagree is held. |

Pick steps with `--steps yaml,index`. The default runs all seven. `declare` runs only in a full run, never with a `--steps` subset.

## What a legacy value means

The value a writer was given decides, not what a reader made of it. The
tests use the writers' typed inputs as the oracle, never the migration's
own reader.

- **Old Core CLI records** need the `yaml` step. With `--steps` that leaves
  it out, a CLI record whose strings the repair would quote is held.
- **Old Core CLI layout.** The b7fe2d6 CLI wrote `f"{key}: {value}"` with
  no quoting, so `title: 007` was the string "007" and `title: null` the
  string "null". Any record in that layout (starts with `type:` or
  `okf_version:`, bare UTC clock) goes through Core's verified repair
  (`sbc_common.repair_frontmatter_text`, #363). It quotes what has one
  reading and raises on the rest; a raised record is held byte for byte.
  Bytes cannot tell a `tags:` key from an author value that held
  `"a\ntags:\n  - off"`, so a record with lists is held by default.
- **Other authored YAML** is authoritative, as long as rewriting it keeps
  every plain value's spelling. A plain `007`, `0x1F` or `yes` would come
  back as `7`, `31` or `true`; the writer may have been given the string, so
  the record is held. `~`, `Null` and `NULL` count as spellings too.
  Explicit YAML tags (`!!int "007"`) are held. When YAML fails and the line
  reader is used, it must agree with the old hand-written reader (`- urn:x`
  was a map there), or the record is held. A plain string that spans lines
  is held, since the rewrite would fold it into one line. A bare number such
  as `42` stays a number: the old brain writer spelled the string "42" and
  the number 42 the same way, but every old reader read it as a number, so
  the migration keeps that reading. A non-ASCII space at the edge of a value
  read by the line reader is held, since that reader strips it. Blank lines
  and a body of only line breaks are normalized (readers ignore them); a
  page with a bare CR line break is held even if nothing else would change.
  When YAML fails, the line parser the old readers fell back to is used,
  which is how `author: Grok Bot: Articles` was read.

## Nothing is lost

Before a file is written, two checks run:

1. The new frontmatter reads back, under the strict reader, as exactly the
   mapping the migration meant to write.
2. Every legacy key and value is still in the new mapping, or verbatim
   under `x-sbc-legacy`. YAML comments are kept there too. Body lines are
   compared as a multiset, so a log or index rewrite cannot drop a line.

Also held, never guessed: symbolic links, files with a byte order mark, YAML
anchors and aliases, keys that are not plain strings (`yes` and `true` are
one key to YAML 1.1), escaped surrogates, flow collections the old line
reader kept as text, YAML comments on index and log pages, a body line that
an added heading or description would duplicate, impossible log dates, trust
fields that are not `{by, at}` events with a valid ISO 8601 extended date (a
verified event needs an actor id), duplicate keys (YAML keeps only the
last), a value that `x-sbc-legacy` already holds differently, and `verified:
true` next to a timestamp that is not a valid date (a verified event is
never written without a valid date). Explicit nulls are listed under
`x-sbc-legacy.null_keys`. Index and log pages keep their whole original
frontmatter, plus the lines the step made up (`_added`), in one trailing
`<!-- x-sbc-legacy: {...} -->` comment, so two different inputs never
produce the same page. A body that already holds such a comment, a value
JSON cannot carry exactly, and a log heading with no entry of its date are
held. Hard links and anything reached through a symbolic link are held.

Only a real boolean `verified: true` becomes an event. A quoted `"true"` is
a string; it is kept under `x-sbc-legacy` with no event.

A file that fails a check is held unchanged and listed under `holds` with
the reason. The checker turns holds into tickets.

## Actors

`--actor-map` takes a JSON object from legacy display names to registry
actors, for example `{"Grok Bot: Articles": "grok-bot/content-media"}`. A
mapped name is kept under `x-sbc-legacy.author`. An unmapped name stays in
`generated.by` verbatim and is counted under `unmapped_authors`; the OKF
validator reports it as W103 until a map covers it. The migration never
writes a `human:` actor.

## Results on a real bundle

A copy of a 2,513-file working bundle (not published), counts only:
2,269 files change, 241 held (219 with tags and links
that bytes alone cannot prove, 16 ambiguous title spellings, 6 duplicate
`rel` keys). The retrieval check passes and a rerun changes
nothing. The held files stay byte for byte and are listed for tickets.

## Retire or move a concept (#366)

Never delete a concept. Retire it, so links and stored references keep working:

```bash
python3 scripts/sbc_common.py retire --path /concepts/old.md --superseded-by /concepts/new.md --reason "Recounted."
python3 scripts/sbc_common.py move --path /concepts/old.md --to /archive/old.md
```

`retire` keeps the file, its definition and its `verified` history, sets
`status: deprecated` and `superseded_by`, adds one body link to the
replacement and a `log.md` entry. `move` writes the concept at the new path
and leaves a short deprecated tombstone at the old one. Packs follow
`superseded_by` first, and recall skips deprecated concepts.

## Startup offer and checkers

A `SessionStart` hook (`scripts/sbc-hook-migrate-offer.sh`, registered for
Claude Code and Codex) runs `okf_migrate.py detect --quick`, which stops at
the first file that needs the migration. When the bundle needs it, or a
journal shows an interrupted run, the hook adds one note to the session so
the agent offers `/sbc-migrate`. It never migrates by itself and prints
nothing otherwise. Turn it off with `SBC_MIGRATE_OFFER=0`, or snooze it by
writing a `YYYY-MM-DD` date to `<bundle>/.okf-migrate-snooze`.

After plan or apply, `/sbc-migrate` starts a low-cost checker in the
background:

| Host | Checker | Model |
|---|---|---|
| Claude Code | `agents/okf-migration-checker.md` | Haiku |
| Codex | `scripts/okf-migrate-check-codex.sh check REPORT BUNDLE --background` (`codex exec`, read-only sandbox) | `SBC_CODEX_CHECK_MODEL`, default `gpt-5.1-codex-mini` |

Both run the same prompt. The checker confirms the result (detect, validate,
retrieval check), explains each hold category, and recommends a ticket or
not. It never files one. With the user's yes, `/sbc-migrate` runs
`okf_migrate_tickets.py file --report REPORT --yes`, which posts to this
plugin's repository with the `okf-migration` label. A ticket carries counts
and category names only: no paths, titles, author names, hold messages or
note content. The same plugin, outcome and set of categories share a
fingerprint, so a repeat adds a "seen again" comment instead of a new
ticket. Maintainers run `okf_migrate_tickets.py triage --repo owner/name`
(or the checker in triage mode) to add up open tickets by category.

### Hold categories

| Category | Meaning |
|---|---|
| `ambiguous-writer-spelling[:field]` | An old writer left a value with two readings. |
| `list-boundary` | The old line reader and YAML disagree where a list or field ends. |
| `duplicate-key[:field]` | A key appears twice; one value would be lost. |
| `missing-closing-fence` | Frontmatter has no closing `---`. |
| `unparsed-legacy-line`, `nested-list` | A line the old parser skipped or read differently. |
| `verified-undated` | `verified: true` without a valid date. |
| `index-extra-keys`, `index-no-title`, `log-extra-keys`, `log-non-date-heading` | Index or log metadata with no place in the v0.3 body. |
| `legacy-key-conflict` | `x-sbc-legacy` already holds a different value. |
| `readback-mismatch`, `legacy-value-lost`, `empty-key-lost`, `body-lines-change` | The rewrite could not be proven lossless (a migration bug). |
| `core-string-field`, `invalid-yaml`, `unicode`, `unreadable-file` | The file cannot be read as written. |
| `other` | No known category; always worth a ticket. |
