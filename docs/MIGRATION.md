# Migrating a bundle to OKF v0.3

`scripts/okf_migrate.py` converts a legacy (v0.2) bundle in one pass. It
walks the bundle recursively, changes every file that needs it, and checks
its own work. Nobody rechecks nodes by hand. Tickets: planning-board #363,
#364 and #365, under the migration rules on #342.

```bash
python3 scripts/okf_migrate.py detect --bundle knowledge   # exit 10: migration needed
python3 scripts/okf_migrate.py plan   --bundle knowledge --summary
python3 scripts/okf_migrate.py apply  --bundle knowledge --actor-map actors.json
```

`plan` never writes. `apply` writes each file atomically, then compares
what retrieval sees before and after (`retrieval_check`). Run it on a clean
Git tree so the commit diff is the full record. A second run changes
nothing.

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

The old readers tried YAML first and fell back to a line parser when YAML
failed, which is how `author: Grok Bot: Articles` was read. The migration
reads each file the same way, so every value keeps the meaning it had
before. Unquoted `true` and `false` in the line parser are booleans,
because the old writers quoted the strings.

## Nothing is lost

Before a file is written, two checks run:

1. The new frontmatter reads back, under the strict reader, as exactly the
   mapping the migration meant to write.
2. Every legacy key and value is still in the new mapping, or verbatim
   under `x-sbc-legacy`. YAML comments are kept there too. Body lines are
   compared as a multiset, so a log or index rewrite cannot drop a line.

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

A copy of a 2,512-file working bundle (not published): 2,509 files changed,
0 held, retrieval snapshot unchanged for 2,469 concepts, second run 0
changes. OKF validator errors went from 111 E002, 41 E004 and 6 E007 to
none. 211 W103 warnings remain for 13 unmapped display names.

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
