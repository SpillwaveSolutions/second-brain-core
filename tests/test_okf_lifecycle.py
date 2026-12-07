"""OKF v0.3 lifecycle: status words, superseded_by, retire and move (#366)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import okf_lifecycle as lc  # noqa: E402
import sbc_common as sbc  # noqa: E402

try:
    import okf_migrate as m
except ImportError:  # PyYAML missing
    m = None

NOW = "2026-12-07T00:00:00Z"
SCRIPT = ROOT / "scripts" / "sbc_common.py"
ENV = {"SECOND_BRAIN_IDENTITY": "claude-code/test", "PATH": os.environ.get("PATH", "/usr/bin:/bin")}


def cli(*args, cwd):
    proc = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=ENV, cwd=cwd)
    return proc.returncode, (json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else proc.stdout + proc.stderr)


def concept(meta_lines: list[str], body: str = "# T\n") -> str:
    return "---\n" + "\n".join(meta_lines) + "\n---\n\n" + body


class TestMapping(unittest.TestCase):
    def test_every_legacy_word_maps_into_the_okf_vocabulary(self):
        for word, new in lc.STATUS_MAP.items():
            self.assertIn(new, lc.STATUSES)
            status, keep = lc.map_status(word)
            self.assertEqual(status, new)
            self.assertEqual(keep, None if word == new else word)
        self.assertEqual(lc.map_status("Weird"), (None, None))

    def test_current_and_follow(self):
        metas = {
            "/a.md": {"status": "deprecated", "superseded_by": "/b.md"},
            "/b.md": {"status": "deprecated", "superseded_by": "/c.md"},
            "/c.md": {"status": "stable"},
            "/loop.md": {"status": "deprecated", "superseded_by": "/loop.md"},
        }
        self.assertEqual(lc.follow("/a.md", metas), "/c.md")
        self.assertEqual(lc.follow("/loop.md", metas), "/loop.md")
        self.assertTrue(lc.is_current({}))
        self.assertTrue(lc.is_current({"status": "active"}))
        self.assertFalse(lc.is_current({"status": "superseded"}))
        self.assertFalse(lc.is_current({"status": "mystery"}))


@unittest.skipIf(m is None, "PyYAML is required")
class TestMigration(unittest.TestCase):
    def ctx(self, **kw):
        base = {"steps": set(m.STEPS), "actor_map": {}, "now": NOW, "unmapped": Counter(),
                "unmapped_status": Counter(), "replaced_by": {}}
        base.update(kw)
        return base

    def test_each_old_word_is_kept_verbatim_and_rerun_is_a_no_op(self):
        for word in [*lc.STATUS_MAP, "Active", "REVIEWED"]:
            for rel, key in (("/concepts/a.md", lc.RECORD_KEY), ("/research/claims/a.md", lc.REVIEW_KEY)):
                text = concept(["type: Concept", "title: T", f"status: {word}"])
                new, _ = m.migrate_text(rel, text, self.ctx())
                block, _ = m.split_frontmatter(new)
                meta = m.strict_read(block)
                self.assertIn(meta["status"], lc.STATUSES, word)
                if word != meta["status"]:
                    self.assertEqual(meta[key], word)
                again, _ = m.migrate_text(rel, new, self.ctx())
                self.assertEqual(again, new, word)

    def test_workflow_word_stays_current_and_is_reported(self):
        """Old readers dropped only superseded/rejected, so `open` stays current."""
        c = self.ctx()
        text = concept(["type: Concept", "title: T", "status: open"])
        new, rec = m.migrate_text("/concepts/a.md", text, c)
        meta = m.strict_read(m.split_frontmatter(new)[0])
        self.assertEqual((meta["status"], meta[lc.RECORD_KEY]), ("stable", "open"))
        self.assertTrue(lc.is_current(meta))
        self.assertEqual(c["unmapped_status"]["open"], 1)

    def test_supersedes_edge_sets_superseded_by_and_nothing_is_lost(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = Path(tmp)
            (b / "concepts").mkdir()
            (b / "concepts" / "old.md").write_text(concept(
                ["type: Concept", "title: Old", "status: superseded", "truth_state: superseded"],
                "# Old\n\nThe old definition.\n"))
            (b / "concepts" / "new.md").write_text(concept(
                ["type: Concept", "title: New", "status: active", "links:", "  - target: /concepts/old.md",
                 "    rel: supersedes"], "# New\n"))
            (b / "concepts" / "gone.md").write_text(concept(["type: Concept", "title: Gone", "status: rejected"]))
            before = m.graph_snapshot(b)
            report = m.run(b, apply=True, now=NOW)
            self.assertEqual(report["held"], 0, report["holds"])
            self.assertEqual(m.graph_snapshot(b), before)
            old, body = sbc.parse_frontmatter((b / "concepts" / "old.md").read_text())
            self.assertEqual((old["status"], old["superseded_by"]), ("deprecated", "/concepts/new.md"))
            self.assertNotIn("truth_state", old)
            self.assertEqual(old[m.LEGACY_KEY]["truth_state"], "superseded")
            self.assertEqual(old[lc.RECORD_KEY], "superseded")
            self.assertIn("The old definition.", body)
            gone, _ = sbc.parse_frontmatter((b / "concepts" / "gone.md").read_text())
            self.assertEqual(gone["status"], "deprecated")
            self.assertNotIn("superseded_by", gone)
            self.assertEqual(len(list(b.rglob("*.md"))), 3)
            self.assertEqual(m.run(b, apply=True, now=NOW)["changed"], 0)


class TestWriterRetireMove(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.bundle = self.dir / "knowledge"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, title, *extra):
        code, out = cli("write", "--bundle", str(self.bundle), "--type", "Concept", "--title", title,
                        "--no-event", *extra, cwd=self.dir)
        self.assertEqual(code, 0, out)
        return sbc.parse_frontmatter(Path(out["path"]).read_text())

    def test_write_status_words(self):
        meta, _ = self.write("Plain")
        self.assertEqual(meta["status"], "stable")
        self.assertNotIn(lc.RECORD_KEY, meta)
        meta, _ = self.write("Recorded", "--status", "recorded")
        self.assertEqual((meta["status"], meta[lc.RECORD_KEY]), ("stable", "recorded"))
        code, _ = cli("write", "--bundle", str(self.bundle), "--type", "Concept", "--title", "Bad",
                      "--status", "someday", "--no-event", cwd=self.dir)
        self.assertNotEqual(code, 0)

    def test_retire_and_readers_follow_superseded_by(self):
        self.write("Old Metric", "--body", "# Old Metric\n\nThe count is 7 widgets.\n")
        self.write("New Metric", "--body", "# New Metric\n\nThe count is 9 widgets.\n")
        code, out = cli("retire", "--bundle", str(self.bundle), "--path", "/concepts/old-metric.md",
                        "--superseded-by", "/concepts/new-metric.md", "--reason", "Recounted.", cwd=self.dir)
        self.assertEqual(code, 0, out)
        meta, body = sbc.parse_frontmatter((self.bundle / "concepts" / "old-metric.md").read_text())
        self.assertEqual((meta["status"], meta["superseded_by"]), ("deprecated", "/concepts/new-metric.md"))
        self.assertIn("Superseded by [new-metric](/concepts/new-metric.md). Recounted.", body)
        self.assertIn("The count is 7 widgets.", body)
        self.assertIn("retired /concepts/old-metric.md", (self.bundle / "log.md").read_text())
        concepts = {c["path"]: c for c in sbc.iter_concepts(self.bundle)}
        self.assertEqual(sbc.pack_paths("/concepts/old-metric.md", concepts, 1, 8)[:2],
                         ["/concepts/old-metric.md", "/concepts/new-metric.md"])
        metas = {p: c["meta"] for p, c in concepts.items()}
        self.assertEqual(lc.follow("/concepts/old-metric.md", metas), "/concepts/new-metric.md")
        import sbc_recall
        card = sbc_recall.recall(self.bundle.resolve(), "count", "widgets")
        self.assertEqual(card["answer"], "The count is 9 widgets.")

    def test_move_leaves_a_tombstone(self):
        self.write("Mover", "--body", "# Mover\n\nBody.\n")
        code, out = cli("move", "--bundle", str(self.bundle), "--path", "/concepts/mover.md",
                        "--to", "/archive/mover renamed.md", cwd=self.dir)
        self.assertEqual(code, 0, out)
        moved, body = sbc.parse_frontmatter((self.bundle / "archive" / "mover renamed.md").read_text())
        self.assertEqual(moved["title"], "Mover")
        self.assertIn("Body.", body)
        stub, stub_body = sbc.parse_frontmatter((self.bundle / "concepts" / "mover.md").read_text())
        self.assertEqual((stub["status"], stub["superseded_by"]), ("deprecated", "/archive/mover renamed.md"))
        self.assertIn("(/archive/mover%20renamed.md)", stub_body)


if __name__ == "__main__":
    unittest.main()
