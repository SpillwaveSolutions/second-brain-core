---
name: sbc-retrieve
description: Spawn a retrieval sub-agent for second-brain Q&A so search and pack stay off the parent context.
---

# sbc-retrieve

Parent-facing. Read [docs/RETRIEVAL.md](../../docs/RETRIEVAL.md) first.

For Q&A, or "what does the brain say", spawn a child. Do not run
`sbc_common.py pack`, `pkc_pack`, `sac_pack`, `dekc_pack`, or
`rkc_pack` in this parent turn. Progressive disclosure still lands
the pack in the parent if you run it here.

Do not invent `rel` values. See `docs/typed-edges.md`.

## Foundation retrievers

Spawn the pack that owns the nouns. Each child returns a Retrieval
card only. Fan out in parallel when the question crosses planes.

| Plane | Spawn |
|-------|-------|
| Project memory (Feature, DecisionRecord, Meeting, Experiment) | PKC `knowledge-retriever` (`/pkc-retrieve`) |
| Architecture (Service, ApiContract, Runtime, blast radius) | SAC `architecture-retriever` (`/sac-retrieve`) |
| Data platform (Table, Metric, LineagePath, DataProduct) | DEKC `data-retriever` (`/dekc-retrieve`) |
| Research (ResearchQuestion, Finding, Claim, Evidence) | RKC `research-retriever` (`/research-retrieve`) |

Do not move those agents into core.

For every factual answer, carry its verified source path and numbered
line, Fit, Next and the last successful pack's totals into the final
answer unchanged. If no source answers the question, report the gap
with low Fit. Report only observed nodes and totals.

## Answer a question about a count

The child uses the subject and the unit actually asked for. For a Core
lookup, run the following command in the selected bundle. For an RKC
lookup, delegate to the research retriever and use its archive-backed
card. Keep the question and the selected bundle fixed on a retry.

```sh
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sbc_recall.py" --root "$bundle" --subject "$subject" --unit "$unit"
```

The command returns a sentence from a source body and its numbered
citation, or a low-Fit abstention. Check that the sentence answers the
specific question, including its action and qualifiers. If the evidence
concerns another action, time or entity, abstain and return low/deepen.
Relay the supported sentence, exact citation, Fit, Next, and observed
pack totals verbatim. A permitted follow-up can search more deeply in
the same bundle. If it still misses, report the abstention. If the
child or its tools fail, say the count is unverified and omit pack
totals. Never fill in a seed, source, or count from an example.

## Core-owned concepts

For Concept, ContextPack, TypedEdge, AgentIdentity, or WriteEvent
only, spawn a short-lived child Task (host equivalent). The child resolves an existing seed in the chosen bundle, then runs:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/sbc_common.py" pack \
  --bundle "${SECOND_BRAIN_ROOT:-knowledge}" \
  --root "$seed" \
  --tiny --summary
```

`--tiny` is 1 hop / 8 nodes. `--summary` is compact markdown, bodies
off, fail-closed budget. The child fills the Retrieval card from
that stdout and stops.

## Job-function packs without a retriever

Same temporary path: short-lived child Task, `sbc_common.py pack --tiny --summary`,
same card. Add a pack-local retriever later if the pack needs its own
scoring.

## Consume

Keep only the card. Answer from it. If Next is `deepen` or
`try-alt-seed`, spawn again. Do not paste hit lists or pack bodies
into this context.
