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
   compared with what the legacy reader saw (`retrieval_check`).
4. On any error, or any retrieval difference, every file is restored from
   the journal and the report carries `rollback`. On success the journal is
   removed.

If the process is killed mid-run, the journal stays. `apply` refuses to run
over it (exit 4). `recover` looks only at files the run had started to
replace. It restores a file only if it still holds the migrated bytes and
its backup matches the manifest checksum; anything else is refused and the
journal is kept. A run killed before the manifest was published replaced
nothing, so `recover` just removes the partial journal. A second `apply`
changes nothing, and still reports `retrieval_check.recall_ready`. One
`apply` or `recover` runs per bundle at a time (`.okf-migrate.lock`), and
every written file must pass the canonical reader; `apply`
exits 1 when files are held or recall cannot read the whole bundle.

## Steps

| Step | Ticket | What changes |
|------|--------|--------------|
| `yaml` | #363 | Frontmatter that YAML rejects or misreads is written again with the YAML-safe writer (`okf_v03.py`). |
| `index` | #364 | `index.md` below the bundle root loses its frontmatter. A missing `# heading` comes from `title`. The root index is left for #368. |
| `log` | #364 | `log.md` loses its frontmatter and gets `## YYYY-MM-DD` headings, newest first. Text before the first entry stays under the title. |
| `trust` | #365 | `timestamp` and `author` become `generated: {by, at}`. `verified: true` becomes a current event by `okf-migrate/0.3`, so readers report it as machine-confirmed. `verified: false` and boolean `generated` leave no event. |
| `lifecycle` | #366 | `status` becomes `draft`, `stable` or `deprecated` (OKF v0.3 section 5.4). The old word stays verbatim under `x-rkc-review` for `/research/` nodes and `x-sbc-record` elsewhere. A workflow word with no mapping (`open`, `done`, `published`) becomes `stable`, because the old readers treated it as current; it is kept the same way and counted in `unmapped_status`, so a checker can offer a ticket. A deprecated node named by exactly one inbound `supersedes` edge gets `superseded_by`. `truth_state: superseded` moves under `x-sbc-legacy` once `superseded_by` says the same. |
| `edges` | #369 | Each `links` entry gets both `target` and `to` (same value) for one release. Every in-bundle edge that the body does not link yet gets a plain body link under `## Related`, so OKF-only readers see it. Lines are only added. An entry whose `target` and `to` disagree is held. |

Pick steps with `--steps yaml,index`. The default runs all six.

## What a legacy value means

The value a writer was given decides, not what a reader made of it. The
tests use the writers' typed inputs as the oracle, never the migration's
own reader.

- **Old Core CLI records.** The b7fe2d6 CLI wrote `f"{key}: {value}"` with
  no quoting, so `title: 007` was the string "007" and `title: null` the
  string "null". Any record in that layout (starts with `type:` or
  `okf_version:`, bare UTC clock) goes through Core's verified repair
  (`sbc_common.repair_frontmatter_text`, #363). It quotes what has one
  reading and raises on the rest; a raised record is held byte for byte.
  Bytes cannot tell a `tags:` key from an author value that held
  `"a\ntags:\n  - off"`, so a record with lists is held by default.
- **`--writer brain`.** An operator's assertion that the legacy records came
  from working-knowledge's `brain.py`. That writer kept tags and links in
  separate fields and wrote every other value as a string (booleans only for
  `verified`/`generated`). With the flag, plain values YAML typed as
  numbers, dates, nulls or booleans get their source spelling back. Any
  other value whose spelling would change is still held. brain.py left
  newlines unquoted, so two different tag lists (`["a\n  - b"]` and
  `["a", "b"]`) left the same bytes: with the flag, a list whose items are
  not all quoted is held. Use the flag only for records the default holds
  for spelling; on a whole Working Knowledge bundle the default holds far
  fewer files.
- **Other authored YAML** is authoritative, as long as rewriting it keeps
  every plain value's spelling. A plain `007`, `0x1F` or `yes` would come
  back as `7`, `31` or `true`; the writer may have been given the string, so
  the record is held. When YAML fails, the line parser the old readers fell
  back to is used, which is how `author: Grok Bot: Articles` was read.

## Nothing is lost

Before a file is written, two checks run:

1. The new frontmatter reads back, under the strict reader, as exactly the
   mapping the migration meant to write.
2. Every legacy key and value is still in the new mapping, or verbatim
   under `x-sbc-legacy`. YAML comments are kept there too. Body lines are
   compared as a multiset, so a log or index rewrite cannot drop a line.

Also held, never guessed: symbolic links, files with a byte order mark,
YAML anchors and aliases, keys that are not plain strings (`yes` and `true`
are one key to YAML 1.1), escaped surrogates, flow collections the old line
reader kept as text, YAML comments on index and log pages, a body line that
an added heading or description would duplicate, impossible log dates,
trust fields that are not `{by, at}` events with a valid ISO 8601 extended
date (a verified event needs an actor id), duplicate keys (YAML keeps only the last), a
value that `x-sbc-legacy` already holds differently, and `verified: true`
next to a timestamp that is not a valid date (a verified event is never
written without a valid date). Explicit nulls are listed under
`x-sbc-legacy.null_keys`. Index and log pages keep their whole original
frontmatter in one trailing `<!-- x-sbc-legacy: {...} -->` comment, so two
different inputs never produce the same page; a body that already holds
such a comment is held.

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

A copy of a 2,513-file working bundle (not published), counts only. Without
`--writer brain`: 2,269 files change, 241 held (219 with tags and links
that bytes alone cannot prove, 16 ambiguous title spellings, 6 duplicate
`rel` keys). `--writer brain` holds 2,454, since it cannot prove list
boundaries, so the live run uses the default. The retrieval check passes and a rerun changes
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
