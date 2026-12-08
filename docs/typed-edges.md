# Typed edges — Second Brain Core

Direction matters. Packs follow outbound edges by default.

| `rel` | Meaning |
|-------|---------|
| `related_to` | Soft association |
| `depends_on` | Hard dependency |
| `owned_by` | Accountability |
| `originates_from` | Provenance |
| `supersedes` | Replaces older concept |
| `documents` | Narrative about target |

Unknown `rel` values are treated as `info` by validation. Do not invent new names in this plugin.

## Where an edge lives (#369)

Every edge is written twice:

1. In frontmatter `links`, with its `rel`:

   ```yaml
   links:
     - target: /concepts/northstar-concept.md
       to: /concepts/northstar-concept.md
       rel: related_to
   ```

2. As a plain body link under `## Related`, in bundle-root form with spaces
   percent-encoded, so readers that only follow body links (OKF v0.3
   section 6.1) still find it:

   ```markdown
   ## Related

   - related_to: [northstar-concept](/concepts/northstar-concept.md)
   ```

`write --link REL:/path.md` and the migration's `edges` step do both.

**Transition.** AI-XF names the entry key `to`. For one release writers emit
both `target` and `to`; every reader accepts `target`, `to` or `href`
(`scripts/okf_edges.py`). Retiring `target` is a later decision. The `links`
key itself is not renamed. Any new edge field is named `x-sbc-...`.

Packs and graph walks also follow relative body links (`../decisions/x.md`).
Context packs drop the generated mirror lines from the root body, since the
same edges are already listed as nodes.
