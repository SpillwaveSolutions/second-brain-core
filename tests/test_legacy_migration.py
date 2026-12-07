"""Offline differential preflight against the pinned legacy Core writer's output."""
import contextlib
import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import sbc_common
from sbc_common import parse_frontmatter

ROLES = ("title", "author", "status", "type", "tags", "index-title", "description")
STAMP = "2026-12-06T12:00:00Z"
VALUES = (
    "plain", "Synthetic: probe", "issue#2", "Fixture #2", "# note", "|", ">", "|-", ">+",
    "&gt;", "*a", "!str", "!!str 7", '"literal"', "'literal'", '"a\\nb"', r"a\b",
    '""', "''", "[]", "{}", "[x]", "{k: v}", "[broken", "- x", "? x", ": x",
    "null", "~", "no", "true", "False", "007", "0x10", ".nan", "1.50", "2026-02-30",
    "2026-12-06", "🚀", " leading", "trail ", "a\nb", "a\nextra: changed",
    "a\n  - b", "a\n---\nbody", "A---B", "a\tb", "off,007,stable", "a\rb", "tail\r", "a\r\nb", "a\x85b", "a\u2028b",
    "a\nstatus: overwritten", "a\ntags:\n  - off", "a\n---\ntimestamp: 2026-12-06T12:00:00Z\n---\nz",
)


def fixture(role, value, broken):
    """Exact b7fe2d6 init-bundle/write templates with fixed clock and --body."""
    title = "Lab: fixture" if broken else "Fixture"
    if role in {"index-title", "description"}:
        meta = dict(okf_version="0.2", title=value if role == "index-title" else title,
                    description=value if role == "description" else title, timestamp=STAMP)
        body = f"# {meta['title']}\n\nShared second-brain bundle. Progressive disclosure starts here.\n"
    else:
        meta = dict(type="WriteEvent" if role == "author" else "AgentIdentity", title=title,
                    status="active", timestamp=STAMP, author="Lab: fixture" if broken else "Fixture")
        if role == "tags":
            meta["tags"] = [s.strip() for s in value.split(",") if s.strip()]
        else:
            meta[role] = value.strip() if role == "author" else value
        body = "# Synthetic body\n"
    lines = ["---"]
    for key, datum in meta.items():
        if isinstance(datum, list):
            lines.append(key + ":")
            lines.extend("  - " + item for item in datum)
        else:
            lines.append(f"{key}: {datum}")
    lines.append("---")
    return ("\n".join(lines) + "\n\n" + body).encode(), meta


class LegacyMigration(unittest.TestCase):
    def test_old_writer_matrix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = {}
            for role in ROLES:
                for i, value in enumerate(VALUES):
                    for broken in (False, True):
                        name = f"{role}-{i}-{int(broken)}"
                        path = root / name / ("index.md" if role in {"index-title", "description"} else "record.md")
                        path.parent.mkdir()
                        source, expected = fixture(role, value, broken)
                        path.write_bytes(source)
                        cases["/" + path.relative_to(root).as_posix()] = (path, source, expected)

            def run(*args):
                proc = subprocess.run([sys.executable, str(ROOT / "scripts/sbc_common.py"), "repair-frontmatter",
                                       "--bundle", str(root), *args], capture_output=True, text=True)
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                return json.loads(proc.stdout)

            dry = run("--dry-run")
            self.assertTrue(all(path.read_bytes() == raw for path, raw, _ in cases.values()))
            applied = run()
            for key in ("repaired", "unrepaired"):
                self.assertEqual(applied[key], dry[key])
            held = {r["path"] for r in applied["unrepaired"]}
            changed = {r["path"] for r in applied["repaired"]}
            self.assertFalse(held & changed)
            counts = Counter()
            wrong = []
            for name, (path, raw, expected) in cases.items():
                if name in held:
                    self.assertEqual(path.read_bytes(), raw, name)
                    counts["held"] += 1
                    continue
                actual, _ = parse_frontmatter(path.read_bytes().decode("utf-8"))
                # JSON distinguishes bools from ints and checks every nested value.
                if json.dumps(actual, sort_keys=True) != json.dumps(expected, sort_keys=True):
                    wrong.append((name, actual, expected))
                self.assertEqual(path.read_bytes() != raw, name in changed, name)
                self.assertEqual(path.read_bytes().split(b"\n---\n", 1)[1], raw.split(b"\n---\n", 1)[1], name)
                counts["repaired" if name in changed else "unchanged"] += 1
            print("old writer matrix", dict(counts))
            self.assertEqual(len(wrong), 0, f"first three accepted mismatches: {wrong[:3]}")
            self.assertTrue(all(counts[key] for key in ("held", "repaired", "unchanged")))
            again = run()
            self.assertEqual(again["repaired"], [])
            self.assertEqual({r["path"] for r in again["unrepaired"]}, held)


    def test_colliding_legacy_inputs_and_valid_authored_yaml(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            page = root / "record.md"
            a, first = fixture("tags", "off", False)
            b, second = fixture("author", "Fixture\ntags:\n  - off", False)
            b = b.replace(b"type: WriteEvent", b"type: AgentIdentity")
            second["type"] = "AgentIdentity"
            self.assertEqual(a, b)
            self.assertNotEqual(first, second)
            page.write_bytes(a)
            authored = root / "authored.md"
            valid = ("---\ntype: AgentIdentity\ntitle: 'Real # title' # comment\n"
                     "tags: ['off', '007']\nextra: {a: true, b: 1, nested: [null, 1.25]}\n"
                     "note: |\n  literal: preserved # here\n---\n\nBody\n").replace("\n", "\r\n").encode()
            authored.write_bytes(valid)
            proc = subprocess.run([sys.executable, str(ROOT / "scripts/sbc_common.py"), "repair-frontmatter",
                                   "--bundle", str(root)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 1, proc.stdout)
            report = json.loads(proc.stdout)
            self.assertEqual(report["repaired"], [])
            self.assertEqual([r["path"] for r in report["unrepaired"]], ["/record.md"])
            self.assertEqual(page.read_bytes(), a)
            self.assertEqual(authored.read_bytes(), valid)

    def test_unicode_repair_checks_other_keys_types_and_list_items_before_writing(self):
        # Exercise the final invariant independently of the token rewriter.
        source = (r'---' "\n" r'title: "old \ud83d\ude80"' "\n"
                  "other: {flag: true, values: [1, 2]}\n---\n\nBody\n").encode()
        real_rewriter = sbc_common._normalize_legacy_unicode
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "authored.md"
            page.write_bytes(source)
            for old, new in (("flag: true", "flag: 1"), ("flag:", "other:"), ("[1, 2]", "[1]")):
                def faulty_rewrite(block):
                    result, lines = real_rewriter(block)
                    return (result.replace(old, new) if lines else result), lines

                with self.subTest(edit=new), patch.object(sbc_common, "_normalize_legacy_unicode", faulty_rewrite):
                    with contextlib.redirect_stdout(io.StringIO()) as out:
                        code = sbc_common.cmd_repair_frontmatter(SimpleNamespace(bundle=tmp, dry_run=False))
                    self.assertEqual(code, 1)
                    self.assertIn("complete typed YAML mapping", json.loads(out.getvalue())["unrepaired"][0]["error"])
                    self.assertEqual(page.read_bytes(), source)

    def test_crlf_flat_record_preserves_every_unaffected_byte(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "record.md"
            source, _ = fixture("title", "Lab: fixture", False)
            source = source.replace(b"\n", b"\r\n")
            page.write_bytes(source)
            proc = subprocess.run([sys.executable, str(ROOT / "scripts/sbc_common.py"), "repair-frontmatter",
                                   "--bundle", tmp], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout)
            expected = source.replace(b"title: Lab: fixture", b'title: "Lab: fixture"')
            expected = expected.replace(STAMP.encode(), ('"' + STAMP + '"').encode())
            self.assertEqual(page.read_bytes(), expected)


def verify_pinned_writer(script: Path):
    """Exercise the actual old CLI to check every frozen byte and not just the formatter."""
    digest = hashlib.sha256(script.read_bytes()).hexdigest()
    if digest != "b807b9aebe731e8d1fe290cd3a2587b977f26d4e211eb76bbeae9e0b3eb34a27":
        raise ValueError("expected scripts/sbc_common.py from b7fe2d66384ce43ce60f7e0fe50c5f1d504656b9")
    actor_digest = hashlib.sha256(script.with_name("sbc_actors.py").read_bytes()).hexdigest()
    if actor_digest != "7e848815321e422f8cf0fcfe86cb95d4c2a56b4f80e351010acd311747a01b29":
        raise ValueError("expected the matching pinned sbc_actors.py")
    spec = importlib.util.spec_from_file_location("pinned_legacy_core", script)
    old = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old)
    count = 0
    with tempfile.TemporaryDirectory() as tmp, patch.object(old, "now_iso", return_value=STAMP):
        for role in ROLES:
            for value in VALUES:
                for broken in (False, True):
                    wanted, meta = fixture(role, value, broken)
                    if "okf_version" in meta:
                        args = ["init-bundle", "--title=" + meta["title"], "--description=" + meta["description"]]
                    else:
                        args = ["write", "--no-event", "--slug=record", "--body=# Synthetic body",
                                "--author=" + (value if role == "author" else meta["author"]), "--type=" + meta["type"],
                                "--status=" + meta["status"], "--title=" + meta["title"]]
                        if role == "tags":
                            args.append("--tags=" + value)
                    with patch.object(sys, "argv", [str(script), *args, "--bundle", tmp]), \
                            contextlib.redirect_stdout(io.StringIO()) as out:
                        if old.main() != 0:
                            raise AssertionError((role, value, broken))
                    path = (Path(tmp) / "index.md" if "okf_version" in meta
                            else Path(json.loads(out.getvalue())["path"]))
                    if path.read_bytes() != wanted:
                        raise AssertionError((role, value, broken, path))
                    count += 1
    print(f"{count} synthetic records byte-matched the pinned old CLI")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--verify-writer":
        verify_pinned_writer(Path(sys.argv[2]).resolve())
        del sys.argv[1:]
    unittest.main()
