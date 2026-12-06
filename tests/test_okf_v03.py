#!/usr/bin/env python3
"""Round-trip cases for okf_v03.yaml_scalar and dump_frontmatter (planning-board#363).

Every ContentPack copy of the quoting rule must pass CASES.
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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

    def test_legacy_surrogates_in_strict_and_explicit_recovery_readers(self):
        from sbc_common import FrontmatterError

        value = "A---B: 🚀\x7f"
        encoded = json.dumps(value)
        text = f"---\ntitle: {encoded}\ntags:\n  - {encoded}\n---\n\nBody"
        self.assertEqual(parse_frontmatter(text), ({"title": value, "tags": [value]}, "Body"))
        with patch("sbc_common.yaml", None):
            self.assertEqual(parse_frontmatter(text, lenient=True), ({"title": value, "tags": [value]}, "Body"))
        for bad in (r"\ud800", r"\udc00", r"\ud800x\udc00"):
            broken = text.replace(encoded, '"' + bad + '"')
            with self.subTest(bad=bad), self.assertRaisesRegex(FrontmatterError, "unpaired Unicode"):
                parse_frontmatter(broken)
            with patch("sbc_common.yaml", None), self.assertRaisesRegex(FrontmatterError, "unpaired Unicode"):
                parse_frontmatter(broken, lenient=True)


class BundlePreflightTest(unittest.TestCase):
    def cli(self, command, bundle, *args, no_yaml=False):
        flags = ["-S"] if no_yaml else []
        return subprocess.run(
            [sys.executable, *flags, str(ROOT / "scripts/sbc_common.py"), command, "--bundle", str(bundle), *args],
            capture_output=True, text=True, encoding="utf-8",
        )

    def test_preflight_and_pack_on_old_writer_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "bundle"
            bundle.mkdir()
            page = bundle / "seed.md"
            pair = r"\ud83d\ude80"
            field = f'"old---{pair}\\u007f"'
            text = (
                f'\ufeff---\r\ntype: Concept\r\ntitle: &alias {field}  # {pair}\r\n'
                f'tags: [*alias, {field}]\r\n'
                r'literal: "\\ud83d\\ude80"' "\r\n"
                f"squoted: '{pair}'\r\nblock: |\r\n  {pair}\r\n---\r\n\r\nBody {pair}\r\n"
            )
            source = text.encode("utf-8")
            page.write_bytes(source)
            validation = self.cli("validate", bundle)
            self.assertNotEqual(validation.returncode, 0)
            self.assertIn("/seed.md: legacy Unicode surrogate pair at line 3", validation.stdout)
            out = Path(tmp) / "pack.md"
            packed = self.cli("pack", bundle, "--root", "/seed.md", "--out", str(out))
            self.assertEqual(packed.returncode, 0, (packed.stdout, packed.stderr))
            self.assertIn("old---🚀\x7f", out.read_text(encoding="utf-8"))
            dry = self.cli("repair-frontmatter", bundle, "--dry-run")
            self.assertEqual(json.loads(dry.stdout)["repaired"][0]["normalized_unicode_lines"], [3, 4])
            self.assertEqual(page.read_bytes(), source)
            repaired = self.cli("repair-frontmatter", bundle)
            self.assertEqual(repaired.returncode, 0, repaired.stdout)
            self.assertEqual(page.read_bytes(), text.replace(field, field.replace(pair, "🚀")).encode("utf-8"))
            self.assertEqual(self.cli("validate", bundle).returncode, 0)
            self.assertEqual(json.loads(self.cli("repair-frontmatter", bundle, "--dry-run").stdout)["repaired"], [])
            for bad in (r"\ud800", r"\udc00", r"\ud800x\udc00"):
                broken = source.replace(field.encode(), ('"' + bad + '"').encode())
                page.write_bytes(broken)
                for command, args in (("pack", ["--root", "/seed.md", "--out", str(out)]),
                                      ("validate", []), ("repair-frontmatter", [])):
                    with self.subTest(command=command, bad=bad):
                        result = self.cli(command, bundle, *args)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn("unpaired Unicode surrogate", result.stdout)
                        self.assertIn("seed.md", result.stdout)
                        self.assertEqual(result.stderr, "")
                        self.assertEqual(page.read_bytes(), broken)

    def test_repair_refuses_a_mapping_key_collision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "index.md"
            text = r'labels: {"🚀": 1, "\ud83d\ude80": 2}'
            source = ("---\n" + text + "\n---\n").encode("utf-8")
            path.write_bytes(source)
            result = self.cli("repair-frontmatter", root)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("duplicate mapping key", result.stdout)
            self.assertEqual(result.stderr, "")
            self.assertEqual(path.read_bytes(), source)

    def test_traversal_and_date_like_strings(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "bundle"
            bundle.mkdir()
            excluded_text = b"---\nauthor: Bot: Synthetic\n---\n"
            historical = bundle / ".history" / "old.md"
            historical.parent.mkdir()
            historical.write_bytes(excluded_text)
            external = Path(tmp) / "external.md"
            external.write_bytes(excluded_text)
            (bundle / "outside.md").symlink_to(external)
            (bundle / "historical.md").symlink_to(historical)
            root_index = bundle / "index.md"
            root_index.write_text("---\nupdated: 2026-02-30\ntags: [broken\n---\n")
            for command in ("validate", "repair-frontmatter"):
                result = self.cli(command, bundle)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("/index.md", result.stdout)
                self.assertEqual(result.stderr, "")
            root_index.write_text("---\nupdated: 2026-02-30\nauthor: Bot: Synthetic\n---\n")
            dry = json.loads(self.cli("repair-frontmatter", bundle, "--dry-run").stdout)
            self.assertEqual([r["path"] for r in dry["repaired"]], ["/index.md"])
            self.assertEqual(self.cli("repair-frontmatter", bundle).returncode, 0)
            self.assertEqual(self.cli("validate", bundle).returncode, 0)
            self.assertEqual(parse_frontmatter(root_index.read_text())[0]["updated"], "2026-02-30")
            self.assertEqual(historical.read_bytes(), excluded_text)
            self.assertEqual(external.read_bytes(), excluded_text)

    def test_unusable_bundle_and_missing_parser_fail_clearly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            file = root / "regular-file"
            file.touch()
            empty = root / "empty"
            empty.mkdir()
            for path in (root / "missing", file, empty):
                for command in ("validate", "repair-frontmatter"):
                    with self.subTest(path=path, command=command):
                        result = self.cli(command, path)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn(str(path), json.loads(result.stdout)["error"])
                        self.assertEqual(result.stderr, "")
            seed = root / "bad.md"
            seed.write_bytes(b"---\ntitle: \xff\n---\n")
            for command in ("validate", "repair-frontmatter"):
                result = self.cli(command, root)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("UTF-8", result.stdout)
                self.assertIn("bad.md", result.stdout)
            seed.write_text("---\ntags: [broken\n---\n")
            for command in ("validate", "repair-frontmatter"):
                result = self.cli(command, root, no_yaml=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("PyYAML", result.stdout)
                self.assertEqual(result.stderr, "")


if __name__ == "__main__":
    unittest.main()
