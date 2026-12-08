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

    # Exact synthetic output of sbc_common.py write from b7fe2d66384ce43ce60f7e0fe50c5f1d504656b9.
    legacy = ROOT / "tests/fixtures/legacy-core-write"

    def test_custom_bodies_cannot_authorize_removing_a_hash_suffix(self):
        # The pinned CLI accepted --body independently of --title and --author,
        # including a directly authored WriteEvent with the generated body shape.
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp)
            page = bundle / "record.md"
            cases = [(name, (self.legacy / f"{name}.md").read_bytes())
                     for name in ("short-title", "partial-title", "direct-event")]
            # The same ambiguity can already be syntactically valid YAML.
            parseable = cases[0][1].replace(b"Synthetic:", b"Synthetic")
            cases.append(("parseable-title", parseable))
            cases.append(("no-timestamp", b"---\ntype: AgentIdentity\ntitle: Sprint #2\n---\n# Sprint\n"))
            for name, source in cases:
                for flags in (["--dry-run"], []):
                    with self.subTest(case=name, flags=flags):
                        page.write_bytes(source)
                        result = self.cli("repair-frontmatter", bundle, *flags)
                        report = json.loads(result.stdout)
                        self.assertEqual(result.returncode, 1, report)
                        self.assertEqual(report["repaired"], [])
                        self.assertEqual([r["path"] for r in report["unrepaired"]], ["/record.md"])
                        self.assertIn("quote", report["unrepaired"][0]["error"])
                        self.assertEqual(page.read_bytes(), source)
                with self.subTest(case=name, command="validate"):
                    self.assertEqual(self.cli("validate", bundle).returncode, 1)
            # Without separating whitespace, the hash belongs to the value.
            source = cases[0][1].replace(b"probe #2", b"probe#2")
            page.write_bytes(source)
            result = self.cli("repair-frontmatter", bundle)
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertEqual(parse_frontmatter(page.read_text())[0]["title"], "Synthetic: probe#2")
            self.assertEqual(page.read_bytes().split(b"\n---\n", 1)[1], source.split(b"\n---\n", 1)[1])

    def test_legacy_cli_pair_retains_values_or_requires_an_owner_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp)
            identity = bundle / "identities/fixture.md"
            identity.parent.mkdir()
            event = bundle / "event.md"
            original = (self.legacy / "identity.md").read_bytes()
            original_event = (self.legacy / "event.md").read_bytes()
            identity.write_bytes(original)
            event.write_bytes(original_event)
            for flags in (["--dry-run"], []):
                result = self.cli("repair-frontmatter", bundle, *flags)
                self.assertEqual(result.returncode, 1, result.stdout)
                report = json.loads(result.stdout)
                self.assertEqual(report["repaired"], [])
                problems = {r["path"]: r["error"] for r in report["unrepaired"]}
                self.assertEqual(set(problems), {"/event.md", "/identities/fixture.md"})
                self.assertIn("ambiguous # in author", problems["/event.md"])
                self.assertIn("ambiguous # in title", problems["/identities/fixture.md"])
                self.assertEqual(identity.read_bytes(), original)
                self.assertEqual(event.read_bytes(), original_event)
            # An owner verifies the complete mapping, including list boundaries,
            # and emits it in the current format. Partial quoting is insufficient.
            for path, raw in ((identity, original), (event, original_event)):
                safe = raw.replace(b"author: Laptop: Fixture #7", b'author: "Laptop: Fixture #7"')
                safe = safe.replace(b"title: Synthetic: probe #2", b'title: "Synthetic: probe #2"')
                safe = safe.replace(b"  - off", b'  - "off"').replace(b"  - 007", b'  - "007"')
                meta, body = parse_frontmatter(safe.decode())
                path.write_text(dump_frontmatter(meta) + "\n" + body)
            result = self.cli("repair-frontmatter", bundle)
            self.assertEqual(result.returncode, 0, result.stdout)
            meta, body = parse_frontmatter(identity.read_text())
            self.assertEqual(meta["title"], "Synthetic: probe #2")
            self.assertEqual(meta["author"], "Laptop: Fixture #7")
            self.assertEqual(meta["tags"], ["off", "007", "stable"])
            for key in ("title", "author", "tags"):
                self.assertEqual(load(identity.read_text())[key], meta[key])
            self.assertEqual(body, "# Synthetic: probe #2\n")
            self.assertEqual(self.cli("validate", bundle).returncode, 0)
            packed = self.cli("pack", bundle, "--root", "/identities/fixture.md", "--summary")
            self.assertEqual(packed.returncode, 0, packed.stdout)
            after = identity.read_bytes(), event.read_bytes()
            for flags in (["--dry-run"], []):
                result = self.cli("repair-frontmatter", bundle, *flags)
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertEqual(json.loads(result.stdout)["repaired"], [])
                self.assertEqual((identity.read_bytes(), event.read_bytes()), after)

    def test_fresh_cli_write_with_the_legacy_inputs_needs_no_repair(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp)
            result = self.cli("write", bundle, "--type", "AgentIdentity", "--slug", "fixture",
                              "--title", "Synthetic: probe #2", "--author", "Laptop: Fixture #7",
                              "--tags", "off,007,stable")
            self.assertEqual(result.returncode, 0, result.stdout)
            receipt = json.loads(result.stdout)
            identity, event = (Path(receipt[k]) for k in ("path", "event"))
            original = identity.read_bytes(), event.read_bytes()
            self.assertEqual(load(identity.read_text())["tags"], ["off", "007", "stable"])
            self.assertEqual(load(identity.read_text())["title"], "Synthetic: probe #2")
            for path in (identity, event):
                self.assertEqual(load(path.read_text())["generated"]["by"], "Laptop: Fixture #7")
            result = self.cli("repair-frontmatter", bundle)
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertEqual(json.loads(result.stdout)["repaired"], [])
            self.assertEqual((identity.read_bytes(), event.read_bytes()), original)

    def test_parseable_legacy_fields_and_real_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp)
            page = bundle / "fixture.md"
            page.write_text("---\ntype: AgentIdentity\ntitle: Issue #2\n"
                            "author: 'Fixture' # human comment\ntags: [off, 007, 2026-12-06, stable] # list comment\n"
                            "rank: 7\nenabled: false\n"
                            "---\n\n# Issue #2\n")
            before = self.cli("validate", bundle)
            self.assertEqual(before.returncode, 1, before.stdout)
            self.assertIn("ambiguous # in title", before.stdout)
            source = page.read_bytes()
            result = self.cli("repair-frontmatter", bundle)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertEqual(page.read_bytes(), source)
            partly_resolved = source.replace(b"title: Issue #2", b"title: 'Issue #2'")
            page.write_bytes(partly_resolved)
            self.assertEqual(self.cli("repair-frontmatter", bundle).returncode, 1)
            self.assertEqual(page.read_bytes(), partly_resolved)
            page.write_bytes(partly_resolved.replace(b"[off, 007, 2026-12-06", b"['off', '007', '2026-12-06'"))
            result = self.cli("repair-frontmatter", bundle)
            self.assertEqual(result.returncode, 0, result.stdout)
            meta, _ = parse_frontmatter(page.read_text())
            self.assertEqual(meta["tags"], ["off", "007", "2026-12-06", "stable"])
            self.assertEqual(load(page.read_text())["tags"], meta["tags"])
            self.assertEqual(meta["title"], "Issue #2")
            self.assertEqual(meta["rank"], 7)
            self.assertIs(meta["enabled"], False)
            self.assertIn("'Fixture' # human comment", page.read_text())
            self.assertIn('stable] # list comment', page.read_text())
            valid = b"---\ntype: AgentIdentity\ntitle: 'Good' # human comment\ntags: ['off', '007']\n---\n# Good\n"
            page.write_bytes(valid)
            again = self.cli("repair-frontmatter", bundle)
            self.assertEqual(again.returncode, 0, again.stdout)
            self.assertEqual(json.loads(again.stdout)["repaired"], [])
            self.assertEqual(page.read_bytes(), valid)

    def test_legacy_event_keeps_an_explicitly_quoted_actor_and_trailing_comment(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "event.md"
            original = (self.legacy / "event.md").read_bytes()
            source = original.replace(b"author: Laptop: Fixture #7", b"author: Laptop: Fixture #7  # audit note")
            page.write_bytes(source)
            result = self.cli("repair-frontmatter", page.parent)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertEqual(page.read_bytes(), source)
            resolved = source.replace(b"author: Laptop: Fixture #7", b'author: "Laptop: Fixture #7"')
            page.write_bytes(resolved)
            result = self.cli("repair-frontmatter", page.parent)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertEqual(page.read_bytes(), resolved)
            # Confirm the whole event, retaining the explicit comment.
            resolved = resolved.replace(b"timestamp: 2026-12-06T23:23:07Z", b'timestamp: "2026-12-06T23:23:07Z"')
            page.write_bytes(resolved)
            result = self.cli("repair-frontmatter", page.parent)
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertEqual(json.loads(result.stdout)["repaired"], [])
            self.assertEqual(page.read_bytes(), resolved)

    def test_legacy_unconfirmed_comment_or_shared_typed_values_require_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "identity.md"
            cases = [
                "timestamp: 2026-12-06T12:00:00Z\nauthor: Laptop #7",
                "tags: &items [off, 007]\nother: *items",
                "tags: !!seq &items [off, 007]\nother: *items",
                "tags: [!!int 007]",
                "defaults: &defaults {tags: [off]}\n<<: *defaults",
            ]
            for fields in cases:
                source = ("---\ntype: AgentIdentity\ntitle: Fixture\n" + fields + "\n---\n# Fixture\n").encode()
                page.write_bytes(source)
                with self.subTest(fields=fields):
                    for command in ("validate", "repair-frontmatter"):
                        result = self.cli(command, page.parent)
                        self.assertEqual(result.returncode, 1, result.stdout)
                        self.assertIn("quote", result.stdout)
                        self.assertEqual(page.read_bytes(), source)

    def test_ambiguous_hash_on_a_second_valid_field_does_not_slip_through_repair(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp)
            page = bundle / "fixture.md"
            for field in ("title: Issue #2", "tags:\n  - stable #2", "tags:\n  - off #2"):
                source = f"---\ntype: AgentIdentity\nauthor: Laptop: Fixture\n{field}\n---\ncustom body\n".encode()
                page.write_bytes(source)
                result = self.cli("repair-frontmatter", bundle)
                self.assertEqual(result.returncode, 1, (field, result.stdout))
                self.assertIn("quote", result.stdout)
                self.assertEqual(page.read_bytes(), source)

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
            root_index.write_text("---\nokf_version: 0.2\ntitle: 2026-02-30\ndescription: Bot: Synthetic\n"
                                  "timestamp: 2026-12-06T12:00:00Z\n---\n")
            dry = json.loads(self.cli("repair-frontmatter", bundle, "--dry-run").stdout)
            self.assertEqual([r["path"] for r in dry["repaired"]], ["/index.md"])
            self.assertEqual(self.cli("repair-frontmatter", bundle).returncode, 0)
            self.assertEqual(self.cli("validate", bundle).returncode, 0)
            self.assertEqual(parse_frontmatter(root_index.read_text())[0]["title"], "2026-02-30")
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
