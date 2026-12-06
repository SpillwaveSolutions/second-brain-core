# Frontmatter key policy

Every new frontmatter key that OKF does not define is named `x-<project>-<name>`.

This follows OKF v0.3 section 4.1: future OKF versions will not define a key that starts with `x-`, so a prefixed key can never collide with a later OKF field. AI-XF v0.6 section 2 applies the same rule. Planning board: SpillwaveSolutions/planning-board#371.

## The rule

1. Use an OKF key when one fits: `type`, `title`, `description`, `resource`, `tags`, `sources`, `usage_window`, `generated`, `verified`, `status`, `superseded_by`, `stale_after`, `runtime`, `parameters`, `computation`, `executor`, `attester`, plus `okf_version` and `license` on the bundle root. Never give an OKF key a different meaning.
2. Otherwise name the key with your project's prefix:

| Prefix | Owner |
| --- | --- |
| `x-sbc-` | second-brain-core |
| `x-okf-ge-` | okf-plugin (okf-graph-eng) |
| `x-rkc-` | research-knowledge-capture |
| `x-pkc-` | project-knowledge-capture |
| `x-sac-` | system-architecture-capture |
| `x-dekc-` | data-engineering-knowledge-capture |

   A new pack adds its prefix to `schemas/okf-concepts/extension-keys.json` in the same pull request as its first key.
3. Keys in use before 2026-12-06 are grandfathered. They are listed once, with their owners, in `schemas/okf-concepts/extension-keys.json`, and keep their names. Examples: `author`, `links`, `id`, `truth_state`, `claim_key`, `as_of`, `confidence`, `source_hash`, `external_id`, `worklog_id`. This policy renames nothing.
4. When OKF adopts a feature we built under our own key, we retire our key in favor of OKF's (the superset rule).

## The check

```bash
python3 scripts/sbc_extension_keys.py check                      # this pack's schemas
python3 scripts/sbc_extension_keys.py check --schemas <pack>/schemas --bundle <pack>/sample-knowledge
```

It reads the top-level properties of every `*.schema.json` and, with `--bundle`, the frontmatter of every Markdown file. A key that is not an OKF key, not grandfathered, and not under a registered prefix fails with exit 1. An `x-` key with an unregistered prefix is a warning, since OKF allows any `x-` name.
