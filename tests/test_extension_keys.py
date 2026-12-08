#!/usr/bin/env python3
"""x-<project>- key policy (planning-board#371). Synthetic schemas only."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "sbc_extension_keys.py"
POLICY = ROOT / "schemas" / "okf-concepts" / "extension-keys.json"
sys.path.insert(0, str(ROOT / "scripts"))

from sbc_extension_keys import classify, load_policy  # noqa: E402


def run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), "check", *args], capture_output=True, text=True)


class PolicyTest(unittest.TestCase):
    def setUp(self):
        self.policy = load_policy()

    def test_classify(self):
        self.assertEqual(classify("title", self.policy), "ok")
        self.assertEqual(classify("superseded_by", self.policy), "ok")
        self.assertEqual(classify("x-sbc-record", self.policy), "ok")
        self.assertEqual(classify("x-rkc-review", self.policy), "ok")
        self.assertEqual(classify("x-acme-owner", self.policy), "unregistered-prefix")
        self.assertEqual(classify("x-sbc-", self.policy), "unregistered-prefix")
        self.assertEqual(classify("truth_state", self.policy), "grandfathered")
        self.assertEqual(classify("brand_new_field", self.policy), "violation")

    def test_grandfather_list_names_owners_and_no_okf_keys(self):
        data = json.loads(POLICY.read_text(encoding="utf-8"))
        okf = set(data["okf_keys"])
        keys = [g["key"] for g in data["grandfathered"]]
        self.assertEqual(len(keys), len(set(keys)), "duplicate grandfathered key")
        for g in data["grandfathered"]:
            self.assertTrue(g["owners"], g)
            self.assertNotIn(g["key"], okf)
            self.assertFalse(g["key"].startswith("x-"))

    def test_this_pack_passes(self):
        r = run("--bundle", str(ROOT / "sample-knowledge"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_new_unprefixed_schema_key_fails(self):
        with tempfile.TemporaryDirectory() as td:
            schema = {"properties": {"type": {}, "title": {}, "links": {}, "x-sbc-ok": {}, "brand_new_field": {}}}
            (Path(td) / "Thing.schema.json").write_text(json.dumps(schema))
            r = run("--schemas", td)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("'brand_new_field'", r.stdout)
            self.assertNotIn("'x-sbc-ok'", r.stdout)
            self.assertNotIn("'links'", r.stdout)

    def test_bundle_key_checked_too(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "a.md").write_text('---\ntype: Note\ntitle: "A"\nnew_key: 1\nx-pkc-ok: 2\n---\n\nbody\n')
            r = run("--schemas", td, "--bundle", td)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("'new_key'", r.stdout)


if __name__ == "__main__":
    unittest.main()
