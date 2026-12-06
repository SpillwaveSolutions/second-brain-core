#!/usr/bin/env python3
"""Round-trip cases for okf_v03.yaml_scalar and dump_frontmatter (planning-board#363).

Every ContentPack copy of the quoting rule must pass CASES.
"""
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from okf_v03 import dump_frontmatter, needs_quote, yaml_scalar  # noqa: E402
from sbc_common import parse_frontmatter  # noqa: E402

CASES = [
    "Grok Bot: Articles", "Laptop: Packer", "a # hash", "- leading dash", "? q", ": lead colon",
    "trailing colon:", "0.2", "1e3", "12", "-7", "yes", "No", "on", "OFF", "null", "~", "true",
    "2026-12-06", "2026-12-06T01:02:03Z", "@at", "`tick", "%pct", "*star", "&amp", "!bang",
    "|pipe", ">gt", "{brace}", "[brack]", "it's", 'say "hi"', "back\\slash", "trail ", " lead",
    "", "a: b # c - d", "line\nbreak", "tab\tin", "C:\\path", "x,y", ", lead comma",
    "émoji ✓", "Plain words", "/concepts/northstar.md", "grok-bot/okf-graph-eng",
    "Title: colon, # hash, - dash",
    "=", "<<", "0b101", "+0x1f", "0x1_F", "1.5_0", "1_000", ".5", "-.inf", ".NaN", "12:30:45",
    "3 tips for agents", "del\x7f", "nel\x85", "ls\u2028", "bom\ufeff", "Pros and cons",
    "🚀\x7f", "🪐\x00\x85🌍\u2028\u2029\ufeff", r"🚀\u007f" + "\x9f",
]


def load(text: str) -> dict:
    return yaml.safe_load(text.split("---", 2)[1])


class YamlScalarTest(unittest.TestCase):
    def test_every_case_round_trips(self):
        for case in CASES:
            with self.subTest(case=case):
                meta = {"title": case, "tags": [case, "ok"], "links": [{"target": "/a.md", "rel": case}]}
                text = dump_frontmatter(meta)
                got = load(text)
                self.assertEqual(parse_frontmatter(text)[0], meta)
                self.assertEqual(got["title"], case)
                self.assertEqual(got["tags"][0], case)
                self.assertEqual(got["links"][0]["rel"], case)

    def test_plain_words_stay_plain(self):
        for case in ("Plain words", "/concepts/northstar.md", "grok-bot/okf-graph-eng", "Concept"):
            self.assertFalse(needs_quote(case), case)
            self.assertEqual(yaml_scalar(case), case)

    def test_non_strings_keep_their_type(self):
        meta = {"n": 3, "f": 0.5, "b": True, "x": False, "big": 1e20, "tiny": 1e-7, "neg": -2.5}
        self.assertEqual(load(dump_frontmatter(meta)), meta)
        got = load(dump_frontmatter({"inf": float("inf"), "ninf": float("-inf"), "nan": float("nan")}))
        self.assertEqual(got["inf"], float("inf"))
        self.assertEqual(got["ninf"], float("-inf"))
        self.assertNotEqual(got["nan"], got["nan"])

    def test_empty_and_nested_containers(self):
        meta = {"m": {}, "items": [{}, ["a", "🪐\x7f", "b: c"], {"k": "v"}], "sub": {"inner": {"deep": "Grok Bot: X"}}}
        self.assertEqual(load(dump_frontmatter(meta)), meta)
        self.assertEqual(load(dump_frontmatter({"m": {"only": None}})), {"m": {}})

    def test_list_of_dicts_keeps_every_key(self):
        meta = {"sources": [{"resource": "/a.md", "title": "A: one", "note": "x"}]}
        self.assertEqual(load(dump_frontmatter(meta)), meta)

    def test_nested_mapping(self):
        meta = {"generated": {"by": "grok-bot/okf-graph-eng", "at": "2026-12-06T00:00:00Z"}}
        self.assertEqual(load(dump_frontmatter(meta)), meta)

    def test_templates_round_trip_with_tricky_values(self):
        for tpl in sorted((ROOT / "templates").glob("*.md")):
            with self.subTest(template=tpl.name):
                meta, _ = parse_frontmatter(tpl.read_text(encoding="utf-8"))
                meta["title"] = "Title: colon, # hash"
                meta["author"] = "- Grok Bot: X"
                self.assertEqual(load(dump_frontmatter(meta)), {k: v for k, v in meta.items() if v is not None})

    def test_strict_parser_refuses_and_lenient_reads(self):
        from sbc_common import FrontmatterError

        bad = "---\ntitle: Grok Bot: X\n---\n\nbody\n"
        with self.assertRaises(FrontmatterError):
            parse_frontmatter(bad)
        meta, body = parse_frontmatter(bad, lenient=True)
        self.assertEqual(meta["title"], "Grok Bot: X")
        self.assertEqual(body, "body\n")

    @patch("sbc_common.yaml", None)
    def test_strict_read_requires_parser_and_repair_stays_explicit(self):
        from sbc_common import FrontmatterError

        for value in ("[broken", "valid"):
            text = f"---\ntags: {value}\n---\n\nbody\n"
            with self.subTest(value=value), self.assertRaisesRegex(FrontmatterError, "PyYAML"):
                parse_frontmatter(text)
            self.assertEqual(parse_frontmatter(text, lenient=True), ({"tags": value}, "body\n"))


if __name__ == "__main__":
    unittest.main()
