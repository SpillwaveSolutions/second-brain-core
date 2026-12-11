#!/usr/bin/env python3
"""OKF v0.3 writers and trust tiers in Core (planning-board #364, #365)."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "sbc_common.py"
sys.path.insert(0, str(ROOT / "scripts"))
from sbc_common import parse_frontmatter, trust_tier  # noqa: E402


def cli(*args, identity="grok-bot/second-brain-core"):
    env = dict(os.environ, SECOND_BRAIN_IDENTITY=identity)
    env.pop("SECOND_BRAIN_ACTORS", None)
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=env)


class Tier(unittest.TestCase):
    def test_rule(self):
        gen = {"by": "a/b", "at": "2026-02-01T00:00:00Z"}
        self.assertEqual(trust_tier({"generated": gen}), "unverified")
        self.assertEqual(trust_tier({"generated": gen, "verified": [{"by": "x/y", "at": "2026-02-02T00:00:00Z"}]}),
                         "machine-confirmed")
        self.assertEqual(trust_tier({"generated": gen, "verified": [
            {"by": "x/y", "at": "2026-02-02T00:00:00Z"}, {"by": "human:rick", "at": "2026-02-01T00:00:00Z"}]}),
            "human-reviewed")
        # A review recorded before the content changed is history.
        self.assertEqual(trust_tier({"generated": gen, "verified": [{"by": "human:rick", "at": "2026-01-31T23:59:59Z"}]}),
                         "unverified")
        self.assertEqual(trust_tier({"verified": True}), "unverified")
        self.assertEqual(trust_tier({"generated": gen, "verified": [{"by": "x/y"}]}), "unverified")


class Writers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bundle = Path(self.tmp.name) / "knowledge"
        r = cli("init-bundle", "--bundle", str(self.bundle), "--title", "T", "--catalogs", "concepts")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, body="# A\n", title="A", identity="grok-bot/second-brain-core"):
        r = cli("write", "--bundle", str(self.bundle), "--type", "Concept", "--title", title, "--slug", "a",
                "--body", body, "--no-event", identity=identity)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return parse_frontmatter((self.bundle / "concepts" / "a.md").read_text())[0]

    def test_verify_never_overwrites_a_legacy_verified_value(self):
        """Tech Council round 9 B2: true or a note is kept, not replaced."""
        dest = self.bundle / "concepts" / "a.md"
        for value in ("true", '"reviewed by Ann in March"'):
            dest.write_text(f"---\ntype: Concept\ntitle: A\nverified: {value}\n---\n\n# A\n")
            before = dest.read_text()
            r = cli("verify", "--bundle", str(self.bundle), "--path", "/concepts/a.md")
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("legacy value", json.loads(r.stdout)["error"])
            self.assertEqual(dest.read_text(), before)

    def test_write_keeps_a_legacy_verified_value(self):
        """Tech Council round 10 F2: write keeps true or a note under x-sbc-legacy."""
        dest = self.bundle / "concepts" / "a.md"
        dest.write_text('---\ntype: Concept\ntitle: A\nverified: "reviewed by Ann in March"\n---\n\n# A\n')
        meta = self.write()
        self.assertEqual(meta["x-sbc-legacy"]["verified"], "reviewed by Ann in March")
        self.assertNotIn("verified", meta)

    def test_pack_root_by_number_title(self):
        """Tech Council round 10 F10: a number title never crashes pack --root."""
        (self.bundle / "concepts" / "n.md").write_text("---\ntype: Concept\ntitle: 2026\n---\n\n# 2026\n")
        r = cli("pack", "--bundle", str(self.bundle), "--root", "2026")
        self.assertNotIn("Traceback", r.stderr)

    def test_verify_refuses_null_keys_and_outside_paths(self):
        """Tech Council round 11 M3, M4."""
        dest = self.bundle / "concepts" / "a.md"
        dest.write_text("---\ntype: Concept\ntitle: A\nowner: null\n---\n\n# A\n")
        before = dest.read_text()
        r = cli("verify", "--bundle", str(self.bundle), "--path", "/concepts/a.md")
        self.assertEqual(r.returncode, 1)
        self.assertIn("null keys", r.stdout)
        self.assertEqual(dest.read_text(), before)
        outside = self.bundle.parent / "outside.md"
        outside.write_text("---\ntype: Concept\ntitle: O\n---\n")
        r = cli("verify", "--bundle", str(self.bundle), "--path", "/../outside.md")
        self.assertEqual(r.returncode, 1)
        self.assertIn("outside the bundle", r.stdout)

    def test_368_init_declares_and_keeps_root_frontmatter(self):
        root = self.bundle / "index.md"
        meta = parse_frontmatter(root.read_text())[0]
        self.assertEqual((meta["okf_version"], meta["license"]), ("0.3", "MIT"))
        self.assertIn('okf_version: "0.3"', root.read_text())
        root.write_text('---\nokf_version: "0.2"\ntitle: Mine\nx-team-note: keep\n---\n\n# Mine\n\nMy body.\n')
        r = cli("init-bundle", "--bundle", str(self.bundle), "--title", "Other", "--catalogs", "concepts")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        meta, body = parse_frontmatter(root.read_text())
        self.assertEqual(meta["okf_version"], "0.2")  # never raised by init
        self.assertEqual(meta["title"], "Mine")
        self.assertEqual(meta["x-team-note"], "keep")
        self.assertEqual(meta["description"], "Other")  # only a missing key is filled
        self.assertIn("My body.", body)

    def test_368_review_init_keeps_body_and_links_byte_for_byte(self):
        root = self.bundle / "index.md"
        text = ('---\nokf_version: "0.2"\ntitle: Mine\nlinks:\n  - target: /concepts/x.md\n    rel: about\n---\n\n'
                "# Mine\n\nNo related section here.\n")
        root.write_text(text)
        r = cli("init-bundle", "--bundle", str(self.bundle), "--title", "Other")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        after = root.read_text()
        self.assertEqual(after.replace("description: Other\n", ""), text)
        self.assertNotIn("## Related", after)

    def test_368_review_init_on_populated_folder_does_not_declare(self):
        d = Path(self.tmp.name) / "populated"
        (d / "concepts").mkdir(parents=True)
        (d / "concepts" / "old.md").write_text("---\ntitle: Old\n---\n")
        r = cli("init-bundle", "--bundle", str(d), "--title", "P")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('okf_version: "0.2"', (d / "index.md").read_text())  # hooks still find it
        self.assertIn("okf_migrate", json.loads(r.stdout)["note"])
        e = Path(self.tmp.name) / "dotonly"
        (e / ".github").mkdir(parents=True)
        (e / ".github" / "README.md").write_text("# CI\n")
        cli("init-bundle", "--bundle", str(e), "--title", "E")
        self.assertIn('okf_version: "0.3"', (e / "index.md").read_text())  # dot folders do not count

    def test_368_review2_init_keeps_empty_values_and_odd_roots(self):
        root = self.bundle / "index.md"
        text = '---\nokf_version: "0.2"\ntitle: Mine\ndescription: ""\n---\n\n# Mine\n'
        root.write_text(text)
        cli("init-bundle", "--bundle", str(self.bundle), "--title", "Other")
        self.assertEqual(root.read_text(), text)  # an empty value is not missing
        for odd in ("---\n{title: Mine}\n---\n\n# Mine\n", "---\r\ntitle: Mine\r\n---\r\n\r\n# Mine\r\n"):
            root.write_bytes(odd.encode())
            r = cli("init-bundle", "--bundle", str(self.bundle), "--title", "Other")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(root.read_bytes(), odd.encode())

    def test_368_review3_init_never_writes_after_a_yaml_end_marker(self):
        root = self.bundle / "index.md"
        text = '---\nokf_version: "0.2"\ntitle: Mine\n...\n---\n\n# Mine\n'
        root.write_text(text)
        r = cli("init-bundle", "--bundle", str(self.bundle), "--title", "Other")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(root.read_text(), text)
        self.assertIn("left as is", json.loads(r.stdout)["note"])

    def test_368_review3_init_fills_an_empty_root_block(self):
        root = self.bundle / "index.md"
        root.write_text("---\n---\n\n# Mine\n")
        r = cli("init-bundle", "--bundle", str(self.bundle), "--title", "Other")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        meta, body = parse_frontmatter(root.read_text())
        self.assertEqual((meta["title"], meta["description"]), ("Other", "Other"))
        self.assertIn("# Mine", body)

    def test_368_review_license_must_be_spdx(self):
        d = Path(self.tmp.name) / "lic"
        r = cli("init-bundle", "--bundle", str(d), "--title", "L", "--license", "my own terms")
        self.assertEqual(r.returncode, 2)
        self.assertFalse((d / "index.md").exists())
        r = cli("init-bundle", "--bundle", str(d), "--title", "L", "--license", "Apache-2.0")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("license: Apache-2.0", (d / "index.md").read_text())

    def test_round12_verify_accepts_verified_null(self):
        """Tech Council round 12 F2: verified: null means no review yet."""
        dest = self.bundle / "concepts" / "a.md"
        dest.write_text("---\ntype: Concept\ntitle: A\nverified: null\n---\n\n# A\n")
        r = cli("verify", "--bundle", str(self.bundle), "--path", "/concepts/a.md")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(parse_frontmatter(dest.read_text())[0]["verified"]), 1)

    def test_round12_write_keeps_the_repair_hint(self):
        """Tech Council round 12 F1: invalid frontmatter still exits 2 with the hint."""
        dest = self.bundle / "concepts" / "a.md"
        dest.write_text("---\ntype: Concept\ntitle: [A\n---\n\n# A\n")
        before = dest.read_text()
        r = cli("write", "--bundle", str(self.bundle), "--type", "Concept", "--title", "A", "--slug", "a",
                "--body", "# A\n", "--no-event")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("repair-frontmatter", r.stdout + r.stderr)
        self.assertEqual(dest.read_text(), before)

    def test_round12_write_refuses_a_non_mapping_legacy_key(self):
        """Tech Council round 12 F3: a scalar or list x-sbc-legacy is never lost."""
        dest = self.bundle / "concepts" / "a.md"
        for value in ("false", "true", "1", "[a, b]"):
            dest.write_text(f"---\ntype: Concept\ntitle: A\nverified: true\nx-sbc-legacy: {value}\n---\n\n# A\n")
            before = dest.read_text()
            r = cli("write", "--bundle", str(self.bundle), "--type", "Concept", "--title", "A", "--slug", "a",
                    "--body", "# A\n", "--no-event")
            self.assertEqual(r.returncode, 1, value)
            self.assertNotIn("Traceback", r.stderr)
            self.assertIn("not a mapping", r.stdout)
            self.assertEqual(dest.read_text(), before)

    def test_round13_review_time_with_offset_is_converted(self):
        """Tech Council round 13 M4."""
        import sbc_common
        at = sbc_common._after_events("2026-12-09T00:00:00Z", [{"by": "x", "at": "2026-12-08T16:00:00-08:00"}])
        self.assertEqual(at, "2026-12-09T00:00:01Z")

    def test_round12_validate_accepts_title_zero(self):
        """Tech Council round 12 F8."""
        (self.bundle / "concepts" / "z.md").write_text("---\ntype: Concept\ntitle: 0\n---\n\n# 0\n")
        r = cli("validate", "--bundle", str(self.bundle))
        self.assertNotIn("missing title", r.stdout + r.stderr)

    def test_write_keeps_legacy_provenance_and_refuses_conflicts(self):
        """Tech Council round 11 L1, L2, L5."""
        dest = self.bundle / "concepts" / "a.md"
        dest.write_text("---\ntype: Concept\ntitle: A\nverified: true\nauthor: someone\n"
                        'timestamp: "2026-01-01T00:00:00Z"\n---\n\n# A\n')
        meta = self.write()
        self.assertEqual(meta["x-sbc-legacy"], {"verified": True, "author": "someone",
                                                "timestamp": "2026-01-01T00:00:00Z"})
        dest.write_text("---\ntype: Concept\ntitle: A\nverified: true\nx-sbc-legacy:\n  verified: 1\n---\n\n# A\n")
        r = cli("write", "--bundle", str(self.bundle), "--type", "Concept", "--title", "A", "--slug", "a",
                "--body", "# A\n", "--no-event")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("holds differently", r.stdout)

    def test_index_and_log_have_no_frontmatter(self):
        self.assertTrue((self.bundle / "concepts" / "index.md").read_text().startswith("# Concepts\n"))
        log = (self.bundle / "log.md").read_text()
        self.assertFalse(log.startswith("---"))
        self.assertRegex(log, r"^# Log\n\n## \d{4}-\d{2}-\d{2}\n\n- \S+ bundle initialized\n$")

    def test_generated_shape(self):
        meta = self.write()
        self.assertEqual(set(meta["generated"]), {"by", "at"})
        self.assertEqual(meta["generated"]["by"], "grok-bot/second-brain-core")
        self.assertNotIn("timestamp", meta)
        self.assertNotIn("author", meta)

    def test_save_trap(self):
        first = self.write()
        time.sleep(1.1)
        r = cli("verify", "--bundle", str(self.bundle), "--path", "/concepts/a.md")
        self.assertEqual(json.loads(r.stdout)["tier"], "machine-confirmed", r.stdout)
        again = self.write()  # same meaning
        self.assertEqual(again["generated"]["at"], first["generated"]["at"])
        self.assertEqual(trust_tier(again), "machine-confirmed")
        time.sleep(1.1)
        changed = self.write(body="# A\n\nNew claim.\n")
        self.assertNotEqual(changed["generated"]["at"], first["generated"]["at"])
        self.assertEqual(len(changed["verified"]), 1, "history is kept")
        self.assertEqual(trust_tier(changed), "unverified")

    def test_edit_in_the_same_second_as_a_review_is_unverified(self):
        self.write()
        path = self.bundle / "concepts" / "a.md"
        text = path.read_text()
        meta = parse_frontmatter(text)[0]
        # A review stamped in the future second covers any edit made "now".
        import sbc_common
        future = sbc_common.now_iso()
        text = text.replace("---\n\n", f'verified:\n  - by: x/y\n    at: "{future}"\n---\n\n', 1) \
            if "verified" not in meta else text
        path.write_text(text)
        self.assertEqual(trust_tier(parse_frontmatter(path.read_text())[0]), "machine-confirmed")
        changed = self.write(body="# A\n\nEdited in the same second.\n")
        self.assertGreater(changed["generated"]["at"], future)
        self.assertEqual(trust_tier(changed), "unverified")

    def test_agent_cannot_record_human(self):
        self.write()
        r = cli("verify", "--bundle", str(self.bundle), "--path", "/concepts/a.md", "--by", "human:rick")
        self.assertEqual(r.returncode, 1)
        self.assertIn("is not it", r.stdout)
        meta = parse_frontmatter((self.bundle / "concepts" / "a.md").read_text())[0]
        self.assertNotIn("verified", meta)

    def test_human_session_records_human(self):
        self.write()
        r = cli("verify", "--bundle", str(self.bundle), "--path", "/concepts/a.md", identity="human:rick")
        self.assertEqual(json.loads(r.stdout)["tier"], "human-reviewed", r.stdout)


if __name__ == "__main__":
    unittest.main()
