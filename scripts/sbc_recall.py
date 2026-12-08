#!/usr/bin/env python3
"""Find a directly stated count in a Core bundle and report its exact source."""
import argparse
import json
import sys
import re
from pathlib import Path

from sbc_common import (FrontmatterError, TINY_HOPS, TINY_MAX_NODES, estimate_tokens, frontmatter_hint, iter_concepts, pack_paths,
                        render_pack_summary, render_with_count, resolve_pack_budget, trust_tier)
from okf_lifecycle import is_current


def recall(bundle, subject, unit):
    card = dict(answer=ABSTENTION, source=None, fit="low", next="deepen", pack=None)
    concepts = {c["path"]: c for c in iter_concepts(bundle)}
    matches = {}
    for path, concept in sorted(concepts.items()):
        if not is_current(concept["meta"]):  # deprecated or unknown words (OKF 5.4, #366); lists never crash
            continue
        file = concept["file"]
        if not file.resolve().is_relative_to(bundle):
            continue
        lines = file.read_text(encoding="utf-8").splitlines()
        body = concept["body"].splitlines()
        first = len(lines) - len(body) + 1
        for number, line in enumerate(body, first):
            if not line.lstrip().startswith("#") and matches_count(line, subject, unit):
                matches.setdefault(line.strip(), (path, number))
    if len(matches) != 1:
        return card

    answer, (seed, number) = next(iter(matches.items()))
    included = pack_paths(seed, concepts, TINY_HOPS, TINY_MAX_NODES)
    _, budget = resolve_pack_budget(argparse.Namespace())
    summary, tokens = render_with_count(render_pack_summary, seed, included, concepts, TINY_HOPS, budget)
    if estimate_tokens(summary) > budget:
        return card
    return dict(answer=answer, source=f"{seed.lstrip('/')}:{number}", fit="high", next="stay",
                pack=dict(hops=TINY_HOPS, nodes=len(included), tokens=tokens, budget=budget),
                trust=trust_tier(concepts[seed]["meta"]))


# A count must modify the requested unit. Other numbers on the line are unrelated.
NUMBER = r"(?:\d+(?:[.,]\d+)*|zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|billion)"
ABSTENTION = "I could not verify the requested count in the local sources."


def matches_count(line, subject, unit):
    subject_pattern = r"\b" + re.escape(subject) + r"\b"
    count_pattern = r"\b" + NUMBER + r"\s+" + re.escape(unit) + r"\b"
    return re.search(subject_pattern, line, re.I) and re.search(count_pattern, line, re.I)


def render(card):
    text = card["answer"]
    if card["source"]:
        text += f' ({card["source"]})'
    lines = [text, f'Fit: {card["fit"]}', f'Next: {card["next"]}']
    if card["pack"]:
        lines.append("Pack: hops={hops} nodes={nodes} tokens={tokens}/{budget}".format(**card["pack"]))
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--subject", required=True, help="Subject phrase from the question")
    parser.add_argument("--unit", required=True, help="Unit being counted, as written in the question")
    parser.add_argument("--json", action="store_true", help="Return raw retrieval fields")
    args = parser.parse_args()
    if not args.root.is_dir() or not args.subject.strip() or not args.unit.strip():
        parser.error("a local bundle, subject and count unit are required")
    try:
        card = recall(args.root.resolve(), args.subject.strip(), args.unit.strip())
    except OSError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2
    except FrontmatterError as exc:
        print(json.dumps({"error": "invalid frontmatter", "detail": str(exc),
                          "hint": frontmatter_hint()}))
        return 2
    print(json.dumps(card) if args.json else render(card))
    return 0


if __name__ == "__main__":
    sys.exit(main())
