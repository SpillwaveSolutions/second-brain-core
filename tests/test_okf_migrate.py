#!/usr/bin/env python3
"""Legacy simulations for the one-pass OKF v0.3 migration (#363, #364, #365).

Every fixture is synthetic. The simulations write records the way the old
writers did, migrate them, and prove that the strict reader sees the same
values the old reader saw, with nothing lost.
"""
from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

try:
    import yaml  # noqa: F401
    import okf_migrate as m
except ImportError:  # pragma: no cover
    m = None

SCRIPT = ROOT / "scripts" / "okf_migrate.py"
NOW = "2026-12-07T00:00:00Z"


def ctx(**kw):
    base = {"steps": set(m.STEPS), "actor_map": {}, "now": NOW, "unmapped": Counter(), "unmapped_status": Counter(),
            "layout_accepted": []}
    base.update(kw)
    return base


def old_brain_dump(meta: dict) -> str:
    """working-knowledge brain.py before it quoted colons: str() every scalar."""
    lines = ["---"]
    for k, v in meta.items():
        if isinstance(v, list):
            lines.append(f"{k}:")
            for item in v:
                if isinstance(item, dict):
                    lines.append(f"  - target: {item['target']}")
                    lines.append(f"    rel: {item['rel']}")
                else:
                    lines.append(f"  - {item}")
        elif isinstance(v, bool):
            lines.append(f"{k}: {'true' if v else 'false'}")
        else:
            lines.append(f"{k}: {v}")
    lines.append("---")
    return "\n".join(lines) + "\n"


def quoting_brain_dump(meta: dict) -> str:
    """brain.py today: json-quote values with YAML indicators or reserved words."""
    def q(s):
        s = str(s)
        if s == "" or any(c in s for c in ":#{}[],&*!|>'\"%@`") or s[:1] in " -" or s.lower() in {
            "true", "false", "null", "yes", "no", "on", "off"}:
            return json.dumps(s)
        return s
    lines = ["---"]
    for k, v in meta.items():
        if isinstance(v, list):
            lines.append(f"{k}:")
            for item in v:
                if isinstance(item, dict):
                    lines.append(f"  - target: {q(item['target'])}")
                    lines.append(f"    rel: {q(item['rel'])}")
                else:
                    lines.append(f"  - {q(item)}")
        elif isinstance(v, bool):
            lines.append(f"{k}: {'true' if v else 'false'}")
        else:
            lines.append(f"{k}: {q(v)}")
    lines.append("---")
    return "\n".join(lines) + "\n"


def restore(new_meta: dict) -> dict:
    """Undo the trust step using only what the migrated file holds."""
    meta = dict(new_meta)
    legacy = dict(meta.pop(m.LEGACY_KEY, {}) or {})
    legacy.pop("comments", None)
    for key in legacy.pop("null_keys", []):
        meta[key] = None
    gen = meta.get("generated")
    if isinstance(gen, dict) and ("author" in legacy or "timestamp" in legacy or set(gen) == {"by", "at"}):
        del meta["generated"]
        meta["author"] = legacy.pop("author", gen["by"])
        meta["timestamp"] = legacy.pop("timestamp", gen["at"])
    if "verified" in legacy:
        meta.pop("verified", None)
    meta.update(legacy)
    for key in ("x-sbc-record", "x-rkc-review"):
        # Undo the lifecycle step: the old status word was kept verbatim.
        if key in meta and "status" not in legacy:
            meta["status"] = meta.pop(key)
    if isinstance(meta.get("links"), list):
        # Undo the edges step: drop the transition key when it repeats target.
        meta["links"] = [
            {k: v for k, v in l.items() if not (k == "to" and l.get("target") == v)} if isinstance(l, dict) else l
            for l in meta["links"]
        ]
    return meta


@unittest.skipIf(m is None, "PyYAML is required")
class TestLegacyValues(unittest.TestCase):
    def migrate(self, text, rel="/concepts/a.md", **kw):
        return m.migrate_text(rel, text, ctx(**kw))

    def read_new(self, text):
        block, body = m.split_frontmatter(text)
        return m.strict_read(block), body

    def test_colon_authors_with_lists_are_held(self):
        # Codex 2026-12-07: a multi-line author or tag could leave the same
        # bytes, so neither the default nor --writer brain may pick a reading.
        for author in ("Grok Bot: Articles", "Laptop: Articles"):
            text = (f"---\ntype: Concept\ntitle: T\nstatus: draft\ntimestamp: 2026-08-14T12:00:00Z\n"
                    f"author: {author}\ntags:\n  - a\n---\n\n# T\n")
            with self.assertRaises(m.Held):
                self.migrate(text)
            with self.assertRaisesRegex(m.Held, "ambiguous"):
                self.migrate(text)

    def test_two_tag_lists_with_the_same_bytes_are_held(self):
        # ["a\n  - b"] and ["a", "b"] leave identical old-writer bytes.
        text = ("---\ntype: Concept\ntitle: T: x\nstatus: draft\ntimestamp: 2026-08-14T12:00:00Z\n"
                "author: x/y\ntags:\n  - a\n  - b\n---\n")
        with self.assertRaises(m.Held):
            self.migrate(text)

    def test_actor_map_keeps_the_display_name(self):
        text = "---\ntype: Concept\ntitle: T\nstatus: draft\ntimestamp: 2026-08-14T12:00:00Z\nauthor: Grok Bot: Articles\n---\n"
        new, _ = self.migrate(text, actor_map={"Grok Bot: Articles": "grok-bot/content-media"})
        meta, _ = self.read_new(new)
        self.assertEqual(meta["generated"]["by"], "grok-bot/content-media")
        self.assertEqual(meta[m.LEGACY_KEY]["author"], "Grok Bot: Articles")

    def test_line_reader_text_tags_are_held(self):
        text = ("---\ntype: Concept\ntitle: Off: 007\nstatus: draft\ntimestamp: 2026-08-14T12:00:00Z\n"
                "author: A: B\ntags:\n  - off\n  - 007\n  - yes\n---\n")
        with self.assertRaises(m.Held):
            self.migrate(text)

    def test_old_cli_hash_is_held(self):
        # The old CLI wrote "Pick #2 # chosen" verbatim: title or comment? Unknowable.
        text = "---\ntype: Concept\ntitle: Pick #2 # chosen\nstatus: draft\ntimestamp: 2026-01-01T00:00:00Z\nauthor: x/y\n---\n"
        with self.assertRaises(m.Held):
            self.migrate(text)
        with self.assertRaises(m.Held):
            self.migrate(text)

    def test_yaml_comment_text_is_kept(self):
        # Authored YAML (not the old CLI layout) is authoritative, comments included.
        text = '---\ntype: Article\ntitle: Pick #2 # chosen\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: x/y\n---\n'
        new, _ = self.migrate(text)
        meta, _ = self.read_new(new)
        self.assertEqual(meta["title"], "Pick")  # what every old reader returned
        self.assertEqual(meta[m.LEGACY_KEY]["comments"], ["#2 # chosen"])

    def test_glued_closing_fence(self):
        text = ("---\ntype: Concept\ntitle: T\ntimestamp: 2026-01-01T00:00:00Z\nauthor: x/y\nlinks:\n"
                "  - target: /concepts/b.md\n    rel: related_to---\n\n# T\n")
        with self.assertRaises(m.Held):  # where the frontmatter ends is not provable
            self.migrate(text)

    def test_unplaceable_line_is_held(self):
        text = "---\ntype: Concept\ntitle: A: B\nnested:\n  deeper:\n    - x\n---\n"
        with self.assertRaises(m.Held):
            self.migrate(text)

    def test_clean_v03_file_is_untouched(self):
        text = ('---\ntype: Concept\ntitle: T\ngenerated:\n  by: x/y\n  at: "2026-01-01T00:00:00Z"\n---\n\n# T\n')
        new, rec = self.migrate(text)
        self.assertEqual(new, text)
        self.assertEqual(rec["steps"], [])


@unittest.skipIf(m is None, "PyYAML is required")
class TestTrust(unittest.TestCase):
    def meta_after(self, text, **kw):
        new, _ = m.migrate_text("/concepts/a.md", text, ctx(**kw))
        return m.strict_read(m.split_frontmatter(new)[0])

    def test_verified_true_is_carried_forward_not_human(self):
        meta = self.meta_after('---\ntype: Concept\ntitle: T\ntimestamp: "2026-01-01T00:00:00Z"\n'
                               "author: x/y\nverified: true\ngenerated: true\n---\n")
        self.assertEqual(meta["verified"], [{"by": m.MIGRATION_ACTOR, "at": "2026-01-01T00:00:00Z"}])
        self.assertFalse(any(e["by"].startswith("human:") for e in meta["verified"]))
        self.assertEqual(meta[m.LEGACY_KEY], {"verified": True, "generated": True})
        self.assertEqual(meta["generated"], {"by": "x/y", "at": "2026-01-01T00:00:00Z"})

    def test_verified_false_leaves_no_event(self):
        meta = self.meta_after("---\ntype: Concept\ntitle: T\nverified: false\n---\n")
        self.assertNotIn("verified", meta)
        self.assertEqual(meta[m.LEGACY_KEY], {"verified": False})

    def test_no_author_keeps_timestamp(self):
        meta = self.meta_after('---\ntype: Concept\ntitle: T\ntimestamp: "2026-01-01T00:00:00Z"\n---\n')
        self.assertEqual(meta.get("timestamp"), "2026-01-01T00:00:00Z")
        self.assertNotIn("generated", meta)


@unittest.skipIf(m is None, "PyYAML is required")
class TestIndexAndLog(unittest.TestCase):
    def test_subdirectory_index_loses_frontmatter_only(self):
        text = "---\ntype: Index\ntitle: concepts\ntimestamp: 2026-01-01T00:00:00Z\n---\n\n# concepts\n\n- [A](/concepts/a.md)\n"
        new, rec = m.migrate_text("/concepts/index.md", text, ctx())
        self.assertEqual(new, '# concepts\n\n- [A](/concepts/a.md)\n\n'
                              '<!-- x-sbc-legacy: {"timestamp": "2026-01-01T00:00:00Z", "title": "concepts", "type": "Index"} -->\n')
        self.assertEqual(rec["steps"], ["index"])
        self.assertEqual(rec["dropped_keys"], [])

    def test_index_without_heading_gets_title(self):
        text = "---\ntype: Index\ntitle: Packs\ndescription: Context packs\n---\n- [A](/packs/a.md)\n"
        new, _ = m.migrate_text("/packs/index.md", text, ctx())
        self.assertEqual(new, '# Packs\n\nContext packs\n\n- [A](/packs/a.md)\n\n<!-- x-sbc-legacy: {"_added": ["# Packs", "Context packs"], "description": "Context packs", "title": "Packs", "type": "Index"} -->\n')

    def test_root_index_is_left_to_ticket_368(self):
        text = '---\nokf_version: "0.2"\ntitle: Brain\n---\n\n# Brain\n'
        new, _ = m.migrate_text("/index.md", text, ctx())
        self.assertEqual(new, text)

    def test_index_with_unknown_keys_is_held(self):
        text = "---\ntype: Index\ntitle: c\nowner: someone\n---\n# c\n"
        with self.assertRaises(m.Held):
            m.migrate_text("/c/index.md", text, ctx())

    def test_log_gets_dated_headings_newest_first(self):
        text = ("---\ntype: Log\ntitle: Write log\n---\n# Write log\n\nAppend-only notes.\n\n"
                "- 2026-08-14: seeded.\n- 2026-08-17T22:53:54Z: Laptop: Articles refreshed.\n"
                "  continued line\n- 2026-08-18T00:04:38Z: paired.\n- 2026-08-17T23:00:00Z: later same day.\n")
        new, rec = m.migrate_text("/log.md", text, ctx())
        self.assertEqual(rec["steps"], ["log"])
        self.assertFalse(new.startswith("---"))
        heads = [ln for ln in new.splitlines() if ln.startswith("## ")]
        self.assertEqual(heads, ["## 2026-08-18", "## 2026-08-17", "## 2026-08-14"])
        day = new.split("## 2026-08-17")[1].split("## 2026-08-14")[0]
        self.assertLess(day.index("later same day"), day.index("refreshed"))
        self.assertIn("refreshed.\n  continued line", new)
        self.assertIn("Append-only notes.", new.split("## ")[0])

    def test_log_with_dated_sections_is_stable(self):
        text = "# Log\n\n## 2026-08-18\n\n- did a\n\n## 2026-08-17\n\n- did b\n"
        new, rec = m.migrate_text("/log.md", text, ctx())
        self.assertEqual(new, text)


@unittest.skipIf(m is None, "PyYAML is required")
class TestLegacySimulation(unittest.TestCase):
    """Hundreds of records from the old writers. Nothing may change meaning."""

    WORDS = ["Grok Bot: Sales", "Laptop: Articles", "off", "007", "yes", "a #b", "x: y", "-dash", "?q",
             "[x]", "{y}", "100%", "@me", "plain", "2026-01-01", "1.5", "null", "it's", 'say "hi"',
             "🚀 rocket", "ünïcode", "a, b", "tab\there", "colon:end", "*star", "&amp", "!bang", "|pipe"]

    def records(self, n=300, seed=20261207):
        rng = random.Random(seed)
        for i in range(n):
            meta = {
                "type": rng.choice(["Concept", "WriteEvent", "Article"]),
                "title": rng.choice(self.WORDS) + f" {i}",
                "status": rng.choice(["draft", "active", "recorded"]),
                "timestamp": f"2026-0{rng.randint(1, 9)}-1{rng.randint(0, 9)}T12:00:00Z",
                "author": rng.choice(["Grok Bot: Sales", "Laptop: Articles", "grok-bot/news", "x/y"]),
                "tags": rng.sample(self.WORDS, rng.randint(0, 4)),
                "links": [{"target": f"/concepts/c{rng.randint(0, 50)}.md", "rel": "related_to"}
                          for _ in range(rng.randint(0, 2))],
            }
            if rng.random() < 0.3:
                meta["verified"] = rng.random() < 0.5
            writer = rng.choice([old_brain_dump, quoting_brain_dump])
            yield i, meta, writer(meta) + f"\n# Body {i}\n\nText with --- inside.\n"

    def test_writer_input_survives_or_is_held(self):
        """The oracle is the typed mapping each writer was given."""
        migrated = held = 0
        for i, meta, text in self.records():
            want = {k: v for k, v in meta.items() if v not in ([], None)}
            try:
                new, _ = m.migrate_text(f"/concepts/c{i}.md", text, ctx())
            except m.Held:
                held += 1
                continue
            migrated += 1
            nblock, nbody = m.split_frontmatter(new)
            body = m.split_frontmatter(text)[1]
            # The edges step only appends a ## Related mirror; the old body is a prefix.
            self.assertTrue(nbody.startswith(body.rstrip("\n")), f"record {i}")
            extra = nbody[len(body.rstrip("\n")):].strip()
            self.assertTrue(not extra or extra.startswith("## Related"), f"record {i}")
            # The old writer spelled an empty list as an empty key (YAML null).
            got = {k: v for k, v in restore(m.strict_read(nblock)).items() if v not in ([], None)}
            self.assertEqual(json.dumps(got, sort_keys=True), json.dumps(want, sort_keys=True), f"record {i}")
            again, _ = m.migrate_text(f"/concepts/c{i}.md", new, ctx())
            self.assertEqual(again, new, f"record {i} is not idempotent")
        print(f"\nsimulation: {migrated} migrated, {held} held", file=sys.stderr)
        self.assertGreater(migrated, 30)  # most random records carry multi-item lists, held since H6


@unittest.skipIf(m is None, "PyYAML is required")
class TestBundleRun(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        b = self.tmp / "knowledge"
        (b / "concepts").mkdir(parents=True)
        (b / "index.md").write_text('---\nokf_version: "0.2"\ntitle: B\nlicense: MIT\n---\n\n# B\n')
        (b / "concepts" / "index.md").write_text("---\ntype: Index\ntitle: concepts\n---\n\n# concepts\n")
        (b / "log.md").write_text("# Log\n\n- 2026-01-02: two\n- 2026-01-01: one\n")
        (b / "concepts" / "a.md").write_text(
            '---\ntype: Concept\ntitle: A\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: Grok Bot: X\nlinks:\n'
            "  - target: /concepts/b.md\n    rel: related_to\n---\n\n# A\n")
        (b / "concepts" / "b.md").write_text(
            '---\ntype: Concept\ntitle: B\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: x/y\nverified: true\n---\n\n# B\n')
        self.bundle = b

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args, "--bundle", str(self.bundle), "--now", NOW],
                              capture_output=True, text=True)

    def test_detect_plan_apply_rerun(self):
        detect = self.cli("detect")
        self.assertEqual(detect.returncode, 10, detect.stdout + detect.stderr)
        before = {p: p.read_bytes() for p in self.bundle.rglob("*.md")}
        plan = self.cli("plan")
        self.assertEqual(plan.returncode, 0, plan.stdout)
        self.assertEqual({p: p.read_bytes() for p in self.bundle.rglob("*.md")}, before, "plan must not write")
        report = json.loads(plan.stdout)
        self.assertEqual(report["by_step"], {"edges": 1, "index": 1, "log": 1, "trust": 2, "yaml": 1})
        self.assertIn("run apply again", report["declare"]["reason"])
        applied = self.cli("apply")
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertTrue(json.loads(applied.stdout)["retrieval_check"]["ok"])
        self.assertNotIn('okf_version: "0.3"', (self.bundle / "index.md").read_text())
        self.assertEqual(self.cli("detect").returncode, 10)  # the declaration is still on offer
        second = self.cli("apply")  # repaired files are on disk, so the validator sees them now
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(json.loads(second.stdout)["by_step"], {"declare": 1})
        self.assertEqual(self.cli("detect").returncode, 0)
        self.assertFalse(list(self.bundle.rglob("*.tmp")))
        self.assertIn('okf_version: "0.3"\n', (self.bundle / "index.md").read_text())
        rerun = json.loads(self.cli("plan").stdout)
        self.assertEqual(rerun["changed"], 0)
        self.assertEqual(rerun["declare"], {"declared": True, "already": True})

    def test_368_held_file_blocks_the_declaration(self):
        (self.bundle / "concepts" / "c.md").write_text("---\ntype: Concept\ntitle: C\n")  # never closes
        report = m.run(self.bundle, apply=True, now=NOW)
        self.assertEqual(report["held"], 1)
        self.assertFalse(report["declare"]["declared"])
        self.assertNotIn("declare", report["by_step"])
        self.assertNotIn('okf_version: "0.3"', (self.bundle / "index.md").read_text())

    def test_368_declare_changes_only_the_version_line(self):
        root = self.bundle / "index.md"
        root.write_text('---\nokf_version: "0.2"\ntitle: T\ndescription: D\nlicense: MIT\n'
                        'timestamp: "2026-01-01T00:00:00Z"\nx-team-note: keep\n---\n\n# T\n\nBody kept.\n')
        m.run(self.bundle, apply=True, now=NOW)
        m.run(self.bundle, apply=True, now=NOW)
        self.assertEqual(root.read_text(), '---\nokf_version: "0.3"\ntitle: T\ndescription: D\nlicense: MIT\n'
                         'timestamp: "2026-01-01T00:00:00Z"\nx-team-note: keep\n---\n\n# T\n\nBody kept.\n')

    def test_368_review_b1_step_subset_never_declares(self):
        report = m.run(self.bundle, apply=True, now=NOW, steps=("declare",))
        self.assertFalse(report["declare"]["declared"])
        self.assertEqual(report["changed"], 0)
        self.assertNotIn('okf_version: "0.3"', (self.bundle / "index.md").read_text())
        r = subprocess.run([sys.executable, str(SCRIPT), "apply", "--steps", "declare", "--bundle", str(self.bundle),
                            "--now", NOW], capture_output=True, text=True)
        self.assertNotIn('okf_version: "0.3"', (self.bundle / "index.md").read_text(), r.stdout)

    def test_368_review_h1_quick_detect_offers_the_declaration(self):
        m.run(self.bundle, apply=True, now=NOW)
        m.run(self.bundle, apply=True, now=NOW)
        root = self.bundle / "index.md"
        root.write_text(root.read_text().replace('okf_version: "0.3"', 'okf_version: "0.2"'))
        quick = m.run(self.bundle, apply=False, now=NOW, first=True)
        self.assertEqual(quick["changed"], 1)
        self.assertEqual(quick["by_step"], {"declare": 1})
        r = subprocess.run([sys.executable, str(SCRIPT), "detect", "--quick", "--bundle", str(self.bundle),
                            "--now", NOW], capture_output=True, text=True)
        self.assertEqual(r.returncode, 10, r.stdout)

    def test_368_review_h2_odd_root_blocks_are_refused_not_crashed(self):
        root = self.bundle / "index.md"
        for block in ("{okf_version: '0.2', title: T}\n", "# note\nokf_version: '0.2'\n"):
            root.write_text("---\n" + block + "---\n\n# T\n")
            before = root.read_text()
            report = m.run(self.bundle, apply=False, now=NOW)
            self.assertFalse(report["declare"]["declared"], block)
            self.assertEqual(root.read_text(), before)

    def test_368_review_empty_root_block_is_held_not_crashed(self):
        root = self.bundle / "index.md"
        root.write_text("---\n---\n\n# T\n")
        report = m.run(self.bundle, apply=True, now=NOW)  # held by the yaml step, never a crash
        self.assertFalse(report["declare"]["declared"])
        self.assertEqual(root.read_text(), "---\n---\n\n# T\n")

    def test_368_review_unquoted_version_is_quoted(self):
        root = self.bundle / "index.md"
        root.write_text("---\nokf_version: 0.3\ntitle: T\nlicense: MIT\n---\n\n# T\n")
        m.run(self.bundle, apply=True, now=NOW)
        m.run(self.bundle, apply=True, now=NOW)
        self.assertIn('okf_version: "0.3"\n', root.read_text())

    def test_368_review2_fallback_paths_block_the_declaration(self):
        (self.bundle / "docs").mkdir()
        (self.bundle / "docs" / "data.txt").write_text("x\n")
        (self.bundle / "concepts" / "r.md").write_text(
            '---\ntype: Concept\ntitle: R\nresource: docs/data.txt\n---\n\n# R\n')
        m.run(self.bundle, apply=True, now=NOW)
        report = m.run(self.bundle, apply=True, now=NOW)
        self.assertFalse(report["declare"]["declared"])
        self.assertIn("W119", report["declare"]["reason"])
        self.assertNotIn('okf_version: "0.3"', (self.bundle / "index.md").read_text())

    def test_368_review2_odd_root_dates_never_crash(self):
        root = self.bundle / "index.md"
        root.write_text('---\nokf_version: "0.2"\ntitle: T\nlicense: MIT\nx-date: 2026-02-30\n---\n\n# T\n')
        for first in (False, True):
            report = m.run(self.bundle, apply=False, now=NOW, first=first)
            if "declare" in report:  # a quick check that stopped early never reaches the declaration
                self.assertFalse(report["declare"].get("reason", "").startswith("declare check failed"),
                                 report["declare"])
        # Once the other files are written, the full check must reach the root and report a real reason.
        m.run(self.bundle, apply=True, now=NOW)
        report = m.run(self.bundle, apply=False, now=NOW)
        self.assertFalse(report["declare"].get("reason", "").startswith("declare check failed"), report["declare"])
        # With the license in place the run reaches the validator: either it declares, or it names why.
        self.assertTrue(report["declare"].get("declared") or report["declare"]["reason"], report["declare"])

    def _bare_resource(self):
        (self.bundle / "docs").mkdir()
        (self.bundle / "docs" / "data.txt").write_text("x\n")

    def test_368_review3_relative_and_symlinked_bundle_still_counts_w119(self):
        self._bare_resource()
        (self.bundle / "concepts" / "r.md").write_text(
            '---\ntype: Concept\ntitle: R\nresource: docs/data.txt\n---\n\n# R\n')
        m.run(self.bundle, apply=True, now=NOW)  # repair everything else first
        link = self.tmp / "link"
        link.symlink_to(self.bundle)
        self.assertEqual(m._fallback_paths(link)["W119"], 1)
        r = subprocess.run([sys.executable, str(SCRIPT), "apply", "--bundle", "knowledge", "--now", NOW],
                           capture_output=True, text=True, cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("W119", json.loads(r.stdout)["declare"]["reason"])
        self.assertNotIn('okf_version: "0.3"', (self.bundle / "index.md").read_text())

    def test_368_review3_repaired_file_is_checked_before_declaring(self):
        self._bare_resource()
        (self.bundle / "concepts" / "r.md").write_text(
            '---\ntype: Concept\ntitle: R\nauthor: Grok Bot: X\nresource: docs/data.txt\n---\n\n# R\n')
        first = m.run(self.bundle, apply=True, now=NOW)  # repairs the YAML, never declares in the same run
        self.assertFalse(first["declare"]["declared"])
        self.assertNotIn('okf_version: "0.3"', (self.bundle / "index.md").read_text())
        second = m.run(self.bundle, apply=True, now=NOW)  # now the bare resource is visible
        self.assertFalse(second["declare"]["declared"])
        self.assertIn("W119", second["declare"]["reason"])
        self.assertNotIn('okf_version: "0.3"', (self.bundle / "index.md").read_text())

    def test_368_review3_root_without_license_is_not_declared(self):
        root = self.bundle / "index.md"
        root.write_text('---\nokf_version: "0.2"\ntitle: B\n---\n\n# B\n')
        m.run(self.bundle, apply=True, now=NOW)
        report = m.run(self.bundle, apply=True, now=NOW)
        self.assertFalse(report["declare"]["declared"])
        self.assertIn("license", report["declare"]["reason"])
        self.assertNotIn('okf_version: "0.3"', root.read_text())

    def _settled(self):
        m.run(self.bundle, apply=True, now=NOW)  # repairs land first; the declaration waits for the next run

    def test_368_review4_root_fence_with_trailing_blank_is_not_declared(self):
        self._settled()
        root = self.bundle / "index.md"
        root.write_text(root.read_text().replace("---\n", "--- \n", 1))
        report = m.run(self.bundle, apply=True, now=NOW)
        self.assertFalse(report["declare"]["declared"])
        self.assertIn("trailing blanks", report["declare"]["reason"])
        self.assertNotIn('okf_version: "0.3"', root.read_text())

    def test_368_review4_note_fence_hides_no_bare_path(self):
        self._settled()
        self._bare_resource()
        (self.bundle / "concepts" / "r.md").write_text(
            '--- \ntype: Concept\ntitle: R\nresource: docs/data.txt\n---\n\n# R\n')
        m.run(self.bundle, apply=True, now=NOW)
        report = m.run(self.bundle, apply=True, now=NOW)
        self.assertFalse(report["declare"]["declared"])
        self.assertIn("trailing blanks", report["declare"]["reason"])
        self.assertNotIn('okf_version: "0.3"', (self.bundle / "index.md").read_text())

    def test_368_review4_e002_blocks_the_declaration(self):
        self._settled()
        real = m._fallback_paths
        try:
            m._fallback_paths = lambda bundle: {"W119": 0, "E002": 2, "fence": 0}
            report = m.run(self.bundle, apply=True, now=NOW)
        finally:
            m._fallback_paths = real
        self.assertFalse(report["declare"]["declared"])
        self.assertIn("E002", report["declare"]["reason"])

    def test_368_review4_license_must_be_spdx_and_comment_is_kept(self):
        self._settled()
        root = self.bundle / "index.md"
        root.write_text('---\nokf_version: "0.2"  # raised by okf_migrate\ntitle: B\nlicense: my own terms\n---\n\n# B\n')
        report = m.run(self.bundle, apply=True, now=NOW)
        self.assertFalse(report["declare"]["declared"])
        self.assertIn("license", report["declare"]["reason"])
        root.write_text(root.read_text().replace("license: my own terms", "license: MIT"))
        report = m.run(self.bundle, apply=True, now=NOW)
        self.assertTrue(report["declare"]["declared"], report["declare"])
        self.assertIn('okf_version: "0.3"  # raised by okf_migrate\n', root.read_text())

    def test_368_review4_quick_detect_reports_why_it_did_not_declare(self):
        self._settled()
        root = self.bundle / "index.md"
        root.write_text(root.read_text().replace("license: MIT\n", ""))
        r = subprocess.run([sys.executable, str(SCRIPT), "detect", "--quick", "--bundle", str(self.bundle),
                            "--now", NOW], capture_output=True, text=True)
        out = json.loads(r.stdout)
        self.assertFalse(out["declare"]["declared"])
        self.assertIn("license", out["declare"]["reason"])

    def test_368_unknown_version_is_left_alone(self):
        root = self.bundle / "index.md"
        root.write_text('---\nokf_version: "1.0"\ntitle: T\n---\n\n# T\n')
        report = m.run(self.bundle, apply=True, now=NOW)
        self.assertFalse(report["declare"]["declared"])
        self.assertIn('okf_version: "1.0"', root.read_text())

    def test_retrieval_snapshot_matches_before_and_after(self):
        before = m.retrieval_view(self.bundle, legacy=True)
        report = m.run(self.bundle, apply=True, now=NOW)
        self.assertTrue(report["retrieval_check"]["ok"], report["retrieval_check"])
        self.assertTrue(report["retrieval_check"]["recall_ready"])
        self.assertEqual(m.retrieval_view(self.bundle, legacy=False)["concepts"], before["concepts"])
        self.assertEqual(before["concepts"]["/concepts/a.md"]["pack"], ["/concepts/a.md", "/concepts/b.md"])

    def test_validator_errors_clear(self):
        validator = ROOT / "tools" / "okf-conformance" / "validate.py"
        if not validator.exists():
            self.skipTest("validator lands with #367")
        m.run(self.bundle, apply=True, now=NOW)
        out = subprocess.run([sys.executable, str(validator), "--json", str(self.bundle)],
                             capture_output=True, text=True).stdout
        codes = {f["code"] for f in json.loads(out).get("findings", [])}
        self.assertFalse(codes & {"E002", "E004", "E006", "W102", "W104"}, codes)



@unittest.skipIf(m is None, "PyYAML is required")
class TestOldCoreWriterMatrix(unittest.TestCase):
    """The b7fe2d6 writer matrix. The oracle is the writer's typed input.

    Never the migration's own reader: a reader that misreads 007 as 7 would
    agree with itself. Every rewritten record must restore to exactly the
    mapping the old writer was given; anything else must be held unchanged.
    """

    def test_matrix_restores_the_writer_input_or_holds(self):
        import test_legacy_migration as legacy
        seen = held = 0
        wrong = []
        for role in legacy.ROLES:
            for value in legacy.VALUES:
                for broken in (False, True):
                    source, expected = legacy.fixture(role, value, broken)
                    text = source.decode()
                    rel = "/index.md" if role in {"index-title", "description"} else "/x/record.md"
                    seen += 1
                    try:
                        new, _ = m.migrate_text(rel, text, ctx())
                    except m.Held:
                        held += 1
                        continue
                    nblock, nbody = m.split_frontmatter(new)
                    _, body = m.split_frontmatter(text)
                    self.assertEqual(nbody.lstrip("\n"), body.lstrip("\n"), (role, value))
                    got = restore(m.strict_read(nblock) or {})
                    if json.dumps(got, sort_keys=True) != json.dumps(expected, sort_keys=True):
                        wrong.append((role, value, broken, got, expected))
        self.assertEqual(wrong, [], f"{len(wrong)} of {seen} rewritten records changed a value")
        self.assertEqual(seen, len(legacy.ROLES) * len(legacy.VALUES) * 2)
        print(f"\nmatrix: {seen} records, {held} held", file=sys.stderr)


@unittest.skipIf(m is None, "PyYAML is required")
class TestCodexFindings(unittest.TestCase):
    """Regression tests for the review of SBC#22 at a499ed1 (planning-board #363)."""

    def migrate(self, text, rel="/concepts/a.md", **kw):
        new, rec = m.migrate_text(rel, text, ctx(**kw))
        return new, rec, m.strict_read(m.split_frontmatter(new)[0]) if new.startswith("---") else None

    # 1. value preservation
    def test_old_cli_007_and_null_stay_strings(self):
        for title in ("007", "null"):
            text = (f"---\ntype: Concept\ntitle: {title}\nstatus: draft\n"
                    "timestamp: 2026-01-01T00:00:00Z\nauthor: x/y\n---\n\n# T\n")
            _, _, meta = self.migrate(text)
            self.assertEqual(meta["title"], title)

    def test_multiline_author_or_tags_is_held_by_default(self):
        text = ("---\ntype: AgentIdentity\ntitle: Fixture\nstatus: active\ntimestamp: 2026-12-06T12:00:00Z\n"
                "author: a\ntags:\n  - off\n---\n\n# Synthetic body\n")
        with self.assertRaises(m.Held):
            self.migrate(text)

    def test_explicit_null_is_kept(self):
        text = '---\ntype: Article\ntitle: T\ndescription:\nowner: null\n---\n'
        new, _, meta = self.migrate(text)
        self.assertEqual(meta[m.LEGACY_KEY]["null_keys"], ["description", "owner"])
        self.assertEqual(restore(meta), {"type": "Article", "title": "T", "description": None, "owner": None})

    def test_duplicate_yaml_key_is_held(self):
        for text in ("---\ntype: Article\ntitle: A\ntitle: B\n---\n",
                     "---\ntype: Article\ntitle: A\nlinks:\n  - target: /a.md\n    rel: x\n    rel: y\n---\n"):
            with self.assertRaises(m.Held):
                self.migrate(text)

    def test_existing_legacy_key_is_never_overwritten(self):
        text = ('---\ntype: Article\ntitle: T\nverified: true\ngenerated: true\n'
                'x-sbc-legacy:\n  verified: "kept"\n---\n')
        with self.assertRaises(m.Held):
            self.migrate(text)
        same = '---\ntype: Article\ntitle: T\nverified: false\nx-sbc-legacy:\n  verified: false\n  note: n\n---\n'
        _, _, meta = self.migrate(same)
        self.assertEqual(meta[m.LEGACY_KEY], {"verified": False, "note": "n"})

    def test_index_and_log_metadata_is_kept(self):
        text = '---\ntype: Index\ntitle: c\nauthor: x/y\ntimestamp: "2026-01-01T00:00:00Z"\n---\n\n# c\n'
        new, _, _ = self.migrate(text, rel="/c/index.md")
        line = new.strip().splitlines()[-1]
        self.assertTrue(line.startswith("<!-- x-sbc-legacy: "))
        self.assertEqual(json.loads(line[len("<!-- x-sbc-legacy: "):-4]),
                         {"type": "Index", "title": "c", "author": "x/y", "timestamp": "2026-01-01T00:00:00Z"})
        log = "---\ntype: Log\ntitle: Log\nowner: me\n---\n# Log\n\n- 2026-01-01: a\n"
        with self.assertRaises(m.Held):  # unknown keys are still held
            self.migrate(log, rel="/log.md")
        log = '---\ntype: Log\ntitle: Log\ntimestamp: "2026-01-01T00:00:00Z"\n---\n# Log\n\n- 2026-01-01: a\n'
        new, _, _ = self.migrate(log, rel="/log.md")
        self.assertIn('"timestamp": "2026-01-01T00:00:00Z"', new)

    def test_writer_flag_is_gone(self):
        # Tech Council round 2: --writer brain could not prove boundaries or
        # spellings on every path, so it was removed. The default holds 007.
        text = ('---\ntype: Article\ntitle: 007\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: x/y\n---\n')
        with self.assertRaisesRegex(m.Held, "spelling would be lost: title"):
            self.migrate(text)
        out = subprocess.run([sys.executable, str(SCRIPT), "plan", "--writer", "brain",
                              "--bundle", str(ROOT / "sample-knowledge")], capture_output=True, text=True)
        self.assertEqual(out.returncode, 2)

    # Codex re-review 2026-12-07 (issuecomment-7497982663), findings 1 and 4.
    def test_plain_spellings_that_would_change_are_held(self):
        for value in ("007", "0x1F", "yes", "True", "1_000", "+1"):
            text = f'---\ntype: Article\ntitle: {value}\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: x/y\n---\n'
            with self.assertRaisesRegex(m.Held, "spelling would be lost: title", msg=value):
                self.migrate(text)
        for value, typed in (("42", 42), ("true", True), ("3.5", 3.5)):
            text = f'---\ntype: Article\ntitle: {value}\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: x/y\n---\n'
            _, _, meta = self.migrate(text)
            self.assertEqual(meta["title"], typed)

    def test_distinct_index_inputs_stay_distinct(self):
        body = "\n# c\n\nAlpha beta\n"
        outs = set()
        for fm in ("type: Index\ntitle: c\ndescription: Alpha", "type: Index\ntitle: c\ndescription: Alpha beta",
                   "type: Index\ntitle: c"):
            new, _, _ = self.migrate(f"---\n{fm}\n---\n{body}", rel="/c/index.md")
            outs.add(new)
        self.assertEqual(len(outs), 3)

    def test_index_body_with_a_legacy_comment_is_held(self):
        text = '---\ntype: Index\ntitle: c\n---\n\n# c\n\n<!-- x-sbc-legacy: {"type": "Index"} -->\n'
        with self.assertRaisesRegex(m.Held, "already holds"):
            self.migrate(text, rel="/c/index.md")

    def test_verified_with_only_an_invalid_fallback_date_is_held(self):
        text = "---\ntype: Article\ntitle: T\ngenerated:\n  by: x/y\ntimestamp: pending\nverified: true\n---\n"
        with self.assertRaisesRegex(m.Held, "not a valid date"):
            self.migrate(text)

    def test_now_must_be_a_valid_time(self):
        out = subprocess.run([sys.executable, str(SCRIPT), "plan", "--bundle", str(ROOT / "sample-knowledge"),
                              "--now", "pending"], capture_output=True, text=True)
        self.assertEqual(out.returncode, 2)
        self.assertIn("--now", out.stdout)

    def test_quoted_true_is_not_a_verification(self):
        _, _, meta = self.migrate('---\ntype: Article\ntitle: T\nverified: "true"\n---\n')
        self.assertNotIn("verified", meta)
        self.assertEqual(meta[m.LEGACY_KEY]["verified"], "true")

    def test_verified_with_invalid_timestamp_is_held(self):
        text = '---\ntype: Article\ntitle: T\ntimestamp: "2026-02-30T00:00:00Z"\nauthor: x/y\nverified: true\n---\n'
        with self.assertRaises(m.Held):
            self.migrate(text)
        text = text.replace("verified: true\n", "")
        _, _, meta = self.migrate(text)
        self.assertEqual(meta["timestamp"], "2026-02-30T00:00:00Z")
        self.assertNotIn("generated", meta)

    # 5. log idempotence
    def test_log_ties_keep_order_and_rerun_is_byte_stable(self):
        text = "# Log\n\n- 2026-01-02: b first\n- 2026-01-02: b second\n- 2026-01-01: a\n"
        once, _ = m.migrate_text("/log.md", text, ctx())
        twice, _ = m.migrate_text("/log.md", once, ctx())
        self.assertEqual(once, twice)
        self.assertLess(once.index("b first"), once.index("b second"))


@unittest.skipIf(m is None, "PyYAML is required")
class TestApplySafety(unittest.TestCase):
    """2. retrieval check with the real readers; 4. permissions, rollback, recovery."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        b = self.tmp / "knowledge"
        (b / "concepts").mkdir(parents=True)
        (b / "_archive").mkdir()
        (b / "index.md").write_text("# B\n")
        for name, target in (("a", "/concepts/b.md"), ("b", "/concepts/a.md")):
            (b / "concepts" / f"{name}.md").write_text(
                f'---\ntype: Concept\ntitle: {name}\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: Grok Bot: X\n'
                f"links:\n  - target: {target}\n    rel: related_to\n---\n\n# {name}\n")
        (b / "_archive" / "old.md").write_text(
            '---\ntype: Concept\ntitle: old\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: Grok Bot: X\n---\n\n# old\n')
        os.chmod(b / "concepts" / "a.md", 0o600)
        self.bundle = b

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def snapshot(self):
        return {p: p.read_bytes() for p in self.bundle.rglob("*") if p.is_file()}

    def test_archive_is_migrated_and_recall_reader_works(self):
        report = m.run(self.bundle, apply=True, now=NOW)
        self.assertTrue(report["applied"], report)
        self.assertIn("/_archive/old.md", [c["path"] for c in report["changes"]])
        self.assertTrue(report["retrieval_check"]["recall_ready"])
        import sbc_common
        self.assertEqual(len(list(sbc_common.iter_concepts(self.bundle))), 3)

    def test_long_file_names_migrate(self):
        long = self.bundle / "concepts" / ("n" * 240 + ".md")
        long.write_text('---\ntype: Concept\ntitle: L\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: Grok Bot: X\n---\n\n# L\n')
        report = m.run(self.bundle, apply=True, now=NOW)
        self.assertTrue(report["applied"], report.get("error"))

    def test_held_neighbor_does_not_fail_the_check(self):
        # b.md is held (duplicate key). a.md links to it. The strict reader cannot
        # open b.md before or after, so a's pack is compared without it.
        (self.bundle / "concepts" / "b.md").write_text("---\ntype: Concept\ntitle: b\ntitle: c\nauthor: A: B\n---\n")
        report = m.run(self.bundle, apply=True, now=NOW)
        self.assertEqual([h["path"] for h in report["holds"]], ["/concepts/b.md"])
        self.assertTrue(report["retrieval_check"]["ok"], report["retrieval_check"])
        self.assertFalse(report["retrieval_check"]["recall_ready"])

    def test_permissions_are_kept(self):
        m.run(self.bundle, apply=True, now=NOW)
        self.assertEqual((self.bundle / "concepts" / "a.md").stat().st_mode & 0o777, 0o600)

    def test_fault_mid_write_rolls_back_everything(self):
        before = self.snapshot()
        calls = []

        def boom(path, when):
            if when != "after":
                return
            calls.append(path)
            if len(calls) == 2:
                raise OSError("injected")
        report = m.run(self.bundle, apply=True, now=NOW, fault=boom)
        self.assertIn("injected", report["error"])
        self.assertEqual(report["rollback"]["refused"], [])
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.bundle / m.JOURNAL).exists())
        self.assertEqual((self.bundle / "concepts" / "a.md").stat().st_mode & 0o777, 0o600)

    def test_lost_neighbor_fails_the_check_and_rolls_back(self):
        before = self.snapshot()
        original = m.migrate_text

        def lossy(rel, text, c):
            new, rec = original(rel, text, c)
            return new.replace("rel: related_to\n", "rel: related_to\n").replace("/concepts/b.md", "/concepts/zz.md"), rec
        m.migrate_text = lossy
        try:
            report = m.run(self.bundle, apply=True, now=NOW)
        finally:
            m.migrate_text = original
        self.assertFalse(report["retrieval_check"]["ok"])
        self.assertIn("/concepts/a.md", report["retrieval_check"]["changed"])
        self.assertEqual(self.snapshot(), before)

    def test_interrupted_run_recovers_from_journal(self):
        before = self.snapshot()

        def die(path, when):
            if when == "after":
                raise KeyboardInterrupt  # not caught: simulates a killed process
        with self.assertRaises(KeyboardInterrupt):
            m.run(self.bundle, apply=True, now=NOW, fault=die)
        self.assertTrue((self.bundle / m.JOURNAL).exists())
        out = subprocess.run([sys.executable, str(SCRIPT), "apply", "--bundle", str(self.bundle)],
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 4, out.stdout)  # refuses to run over a journal
        result = m.recover(self.bundle)
        self.assertEqual(len(result["restored"]), 1)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(m.recover(self.bundle)["journal"], False)

    def test_recover_never_clobbers_a_later_edit(self):
        def die(path, when):
            if when == "after":
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run(self.bundle, apply=True, now=NOW, fault=die)
        manifest = json.loads((self.bundle / m.JOURNAL / "manifest.json").read_text())
        touched = self.bundle / manifest["files"][0]["path"].lstrip("/")
        touched.write_text("edited by a person\n")
        result = m.recover(self.bundle)
        self.assertEqual(len(result["refused"]), 1)
        self.assertEqual(touched.read_text(), "edited by a person\n")

    # Codex re-review 2026-12-07 (issuecomment-7497982663), finding 3.
    def test_killed_before_the_manifest_is_published(self):
        before = self.snapshot()
        original = m._write_private

        def die_on_manifest(path, data):
            if path.name == "manifest.json.tmp":
                raise KeyboardInterrupt
            original(path, data)
        m._write_private = die_on_manifest
        try:
            with self.assertRaises(KeyboardInterrupt):
                m.run(self.bundle, apply=True, now=NOW)
        finally:
            m._write_private = original
        self.assertTrue((self.bundle / m.JOURNAL).exists())
        self.assertEqual({p: b for p, b in self.snapshot().items() if m.JOURNAL not in p.parts}, before)
        result = m.recover(self.bundle)
        self.assertTrue(result["partial"])
        self.assertFalse((self.bundle / m.JOURNAL).exists())
        self.assertTrue(m.run(self.bundle, apply=True, now=NOW)["applied"])

    def test_damaged_backup_is_never_restored(self):
        def die(path, when):
            if when == "after":
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run(self.bundle, apply=True, now=NOW, fault=die)
        journal = self.bundle / m.JOURNAL
        manifest = json.loads((journal / "manifest.json").read_text())
        touched = self.bundle / manifest["files"][0]["path"].lstrip("/")
        written = touched.read_bytes()
        backup = journal / "files" / "0.orig"
        backup.chmod(0o600)
        backup.write_bytes(b"damaged")
        result = m.recover(self.bundle)
        self.assertEqual(result["refused"][0]["reason"], "journal backup is missing or damaged")
        self.assertEqual(touched.read_bytes(), written)
        self.assertTrue(journal.exists())

    def test_edit_after_planning_is_not_overwritten(self):
        before = self.snapshot()
        edited = {}

        def person_edits(path, when):
            if when == "before" and not edited:
                path.write_text("edited by a person\n")
                edited[path] = True
        report = m.run(self.bundle, apply=True, now=NOW, fault=person_edits)
        self.assertIn("ConcurrentEdit", report["error"])
        (path,) = edited
        self.assertEqual(path.read_text(), "edited by a person\n")
        before[path] = b"edited by a person\n"
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.bundle / m.JOURNAL).exists())

    def test_journal_is_private(self):
        seen = {}

        def look(path, when):
            journal = self.bundle / m.JOURNAL
            seen["dir"] = journal.stat().st_mode & 0o777
            seen["files"] = {p.stat().st_mode & 0o777 for p in (journal / "files").iterdir()}
            seen["manifest"] = (journal / "manifest.json").stat().st_mode & 0o777
        m.run(self.bundle, apply=True, now=NOW, fault=look)
        self.assertEqual(seen, {"dir": 0o700, "files": {0o600}, "manifest": 0o600})

    def test_no_change_apply_reports_recall_readiness(self):
        m.run(self.bundle, apply=True, now=NOW)
        (self.bundle / "_archive").mkdir(exist_ok=True)
        (self.bundle / "_archive" / "bad.md").write_text("---\ntype: Concept\ntitle: a\n")
        report = m.run(self.bundle, apply=True, now=NOW)
        self.assertEqual(report["changed"], 0)
        self.assertFalse(report["retrieval_check"]["recall_ready"])
        out = subprocess.run([sys.executable, str(SCRIPT), "apply", "--bundle", str(self.bundle)],
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 1, out.stdout)


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound1(unittest.TestCase):
    """Tech Council review of SBC#22 at 7b06b7d: one test per confirmed repro."""

    def migrate(self, text, rel="/concepts/a.md", **kw):
        new, rec = m.migrate_text(rel, text, ctx(**kw))
        return new, rec

    BASE = '---\ntype: Article\ntitle: T\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: x/y\n'

    def test_b1_brain_does_not_retype_unrestored_paths(self):
        with self.assertRaisesRegex(m.Held, "spelling would be lost: aliases"):
            self.migrate(self.BASE + "aliases:\n  - 007\n---\n")
        with self.assertRaisesRegex(m.Held, "spelling would be lost: verified"):
            self.migrate(self.BASE + "verified: yes\n---\n")

    def test_b1_line_reader_flow_values_are_held(self):
        text = '---\ntype: Article\ntitle: a: b\ntags: [true, {x: "y"}]\n---\n'
        with self.assertRaises(m.Held):
            self.migrate(text)

    def test_b2_verified_mapping_needs_actor_and_date(self):
        for event in ("{by: x/y, at: pending}", "{by: someone, at: 2026-01-01}", "{at: 2026-01-01}"):
            with self.assertRaises(m.Held, msg=event):
                self.migrate(f"---\ntype: Article\ntitle: T\nverified: {event}\n---\n")
        new, _ = self.migrate('---\ntype: Article\ntitle: T\nverified: {by: x/y, at: "2026-01-01"}\n---\n')
        self.assertEqual(m.strict_read(m.split_frontmatter(new)[0])["verified"], [{"by": "x/y", "at": "2026-01-01"}])

    def test_b3_comments_are_never_dropped(self):
        outs = set()
        for c in ("# first", "# second"):
            text = f"---\ntype: Index\ntitle: c {c}\n---\n\n# c\n"
            with self.assertRaisesRegex(m.Held, "comments"):
                self.migrate(text, rel="/c/index.md")
            line = f"---\ntype: Article\ntitle: a: b\n{c}\nauthor: x/y\n---\n"
            new, _ = self.migrate(line)
            outs.add(new)
        self.assertEqual(len(outs), 2)

    def test_b4_non_string_keys_are_held(self):
        with self.assertRaisesRegex(m.Held, "not a plain string"):
            self.migrate("---\ntype: Article\ntitle: T\nyes: a\ntrue: b\n---\n")

    def test_h3_anchors_are_held_not_looped(self):
        with self.assertRaisesRegex(m.Held, "anchors"):
            self.migrate("---\ntype: Article\ntitle: T\nextra: &item [*item]\n---\n")

    def test_h5_added_index_line_that_already_exists_is_held(self):
        text = "---\ntype: Index\ntitle: c\ndescription: Alpha\n---\n\n# c\n\n- x\n\nAlpha\n"
        new, _ = self.migrate(text, rel="/c/index.md")  # Alpha is already a body line: not added
        self.assertEqual(new.count("\nAlpha\n"), 1)
        text = "---\ntype: Index\ntitle: c\n---\n\nintro\n\n# c\n"
        with self.assertRaisesRegex(m.Held, "already appears"):
            self.migrate(text, rel="/c/index.md")

    def test_m2_trust_shapes(self):
        with self.assertRaises(m.Held):
            self.migrate('---\ntype: Article\ntitle: T\ngenerated: "true"\nverified: true\n---\n')
        new, rec = self.migrate('---\ntype: Article\ntitle: T\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: 42\n---\n')
        self.assertNotIn("generated", m.strict_read(m.split_frontmatter(new)[0]))
        self.assertFalse(m._valid_moment("20260101"))
        self.assertTrue(m._valid_moment("2026-01-01T00:00:00Z"))

    def test_m3_impossible_log_dates_are_held(self):
        with self.assertRaisesRegex(m.Held, "not a real date"):
            self.migrate("---\ntype: Log\ntitle: Log\n---\n# Log\n\n## 2026-02-30\n\n- a\n", rel="/log.md")


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound1Bundle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bundle = self.tmp / "knowledge"
        (self.bundle / "concepts").mkdir(parents=True)
        (self.bundle / "index.md").write_text("# B\n")
        self.legacy = '---\ntype: Concept\ntitle: x\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: Grok Bot: X\n---\n\n# x\n'

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_h1_symlinks_are_held(self):
        real = self.bundle / "concepts" / "real.md"
        real.write_text(self.legacy)
        (self.bundle / "concepts" / "link.md").symlink_to(real)
        report = m.run(self.bundle, apply=True, now=NOW)
        self.assertEqual([(h["path"], "symbolic link" in h["reason"]) for h in report["holds"]],
                         [("/concepts/link.md", True)])
        self.assertTrue((self.bundle / "concepts" / "link.md").is_symlink())

    def test_h4_escaped_surrogates_are_held_not_crashing(self):
        (self.bundle / "concepts" / "s.md").write_text('---\ntype: Concept\ntitle: "\\ud800"\nauthor: a: b\n---\n')
        report = m.run(self.bundle, apply=False, now=NOW)
        self.assertEqual(report["held"], 1)

    def test_m1_bom_files_are_held(self):
        (self.bundle / "concepts" / "bom.md").write_bytes(b"\xef\xbb\xbf" + self.legacy.encode())
        report = m.run(self.bundle, apply=False, now=NOW)
        self.assertIn("byte order mark", report["holds"][0]["reason"])

    def test_m4_journal_error_leaves_no_journal(self):
        (self.bundle / "concepts" / "x.md").write_text(self.legacy)
        original = m._write_private

        def fail(path, data):
            raise OSError("disk full")
        m._write_private = fail
        try:
            report = m.run(self.bundle, apply=True, now=NOW)
        finally:
            m._write_private = original
        self.assertIn("could not write the journal", report["error"])
        self.assertFalse((self.bundle / m.JOURNAL).exists())
        self.assertEqual((self.bundle / "concepts" / "x.md").read_text(), self.legacy)

    def test_l2_progress_without_manifest_keeps_the_journal(self):
        (self.bundle / m.JOURNAL).mkdir()
        (self.bundle / m.JOURNAL / "progress").write_text("0\n")
        result = m.recover(self.bundle)
        self.assertTrue(result["refused"])
        self.assertTrue((self.bundle / m.JOURNAL).exists())

    def test_l6_n12_recover_only_removes_its_own_temp_files(self):
        x = self.bundle / "concepts" / "x.md"
        x.write_text(self.legacy)

        def die(path, when):
            if when == "after":
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run(self.bundle, apply=True, now=NOW, fault=die)
        pid = json.loads((self.bundle / m.JOURNAL / "manifest.json").read_text())["pid"]
        mine = x.with_name(m._tmp_name(x, pid))
        other = self.bundle / "concepts" / ".okf-migrate-999999-0123456789ab.tmp"
        mine.write_bytes(x.read_bytes())  # the "after" fault leaves the new bytes in place
        other.write_text("y")
        m.recover(self.bundle)
        self.assertFalse(mine.exists())
        self.assertTrue(other.exists())
        self.assertEqual(x.read_text(), self.legacy)

    def test_l7_detect_exit_matches_needs_migration(self):
        (self.bundle / "concepts" / "held.md").write_text("---\ntype: Concept\ntitle: a\n")
        out = subprocess.run([sys.executable, str(SCRIPT), "detect", "--bundle", str(self.bundle)],
                             capture_output=True, text=True)
        self.assertEqual((out.returncode, json.loads(out.stdout)["needs_migration"]), (0, False))

    def test_h2_apply_and_recover_take_one_lock(self):
        with m.bundle_lock(self.bundle):
            out = subprocess.run([sys.executable, str(SCRIPT), "recover", "--bundle", str(self.bundle)],
                                 capture_output=True, text=True)
        self.assertEqual(out.returncode, 4)
        self.assertIn("another migrate", out.stdout)


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound2(unittest.TestCase):
    """Tech Council round 2 on c7c69dd: one test per confirmed repro."""

    def migrate(self, text, rel="/concepts/a.md"):
        return m.migrate_text(rel, text, ctx())[0]

    def test_n1_index_inputs_never_collapse(self):
        fm = "---\ntype: Index\ntitle: c\ndescription: Alpha\n---\n\n"
        a = self.migrate(fm + "# c\n", rel="/c/index.md")
        b = self.migrate(fm + "# c\n\nAlpha\n", rel="/c/index.md")
        self.assertNotEqual(a, b)
        with self.assertRaises(m.Held):
            self.migrate("---\ntype: Index\ntitle: !!binary YQ==\n---\n\n# c\n", rel="/c/index.md")

    def test_n3_log_headings_are_never_dropped(self):
        for body in ("# Log\n\n## 2026-01-02\n\n## 2026-01-01\n\n- 2026-01-01: a\n",
                     "# Log\n\n## 2026-01-02\n\n- 2026-01-01: a\n"):
            with self.assertRaisesRegex(m.Held, "dated heading|sits under the heading", msg=body):
                self.migrate("---\ntype: Log\ntitle: Log\n---\n" + body, rel="/log.md")

    def test_n4_dotted_keys_are_not_paths(self):
        text = ('---\ntype: Article\ntitle: T\nverified: true\n'
                'extra:\n  - a:\n      b: "007"\n    a.b: 007\n---\n')
        with self.assertRaisesRegex(m.Held, "spelling would be lost: extra\\[0\\].a.b"):
            self.migrate(text)

    def test_n5_block_scalar_header_comments_are_held(self):
        for rel in ("/concepts/a.md", "/c/index.md"):
            with self.assertRaisesRegex(m.Held, "block scalar"):
                self.migrate("---\ntype: Index\ntitle: | # first\n  c\nverified: true\n---\n\n# c\n", rel=rel)

    def test_n9_flag_with_bad_timestamp_is_reported(self):
        with self.assertRaisesRegex(m.Held, "generated is a flag"):
            self.migrate('---\ntype: Article\ntitle: T\ngenerated: true\ntimestamp: pending\n---\n')

    def test_line_reader_values_yaml_would_retype_are_held(self):
        for value in ("42", "&a foo", "null", "3.5"):
            text = f"---\ntype: Article\ntitle: a: b\ncount: {value}\n---\n"
            with self.assertRaisesRegex(m.Held, "YAML would read", msg=value):
                self.migrate(text)
        new = self.migrate("---\ntype: Article\ntitle: a: b\nauthor: Grok Bot: X\n---\n")
        self.assertEqual(m.strict_read(m.split_frontmatter(new)[0])["title"], "a: b")


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound2Bundle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bundle = self.tmp / "knowledge"
        (self.bundle / "concepts").mkdir(parents=True)
        (self.bundle / "index.md").write_text("# B\n")
        self.legacy = '---\ntype: Concept\ntitle: x\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: Grok Bot: X\n---\n\n# x\n'

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_n11_hard_links_are_held(self):
        a = self.bundle / "concepts" / "a.md"
        a.write_text(self.legacy)
        os.link(a, self.tmp / "other-name.md")
        report = m.run(self.bundle, apply=True, now=NOW)
        self.assertIn("hard link", report["holds"][0]["reason"])
        self.assertEqual(os.stat(a).st_ino, os.stat(self.tmp / "other-name.md").st_ino)

    def test_n11_symlinked_directories_are_held(self):
        real = self.bundle / "real"
        real.mkdir()
        (real / "a.md").write_text(self.legacy)
        (self.bundle / "concepts" / "linked").symlink_to(real, target_is_directory=True)
        report = m.run(self.bundle, apply=False, now=NOW)
        paths = {h["path"] for h in report["holds"]}
        self.assertNotIn("/real/a.md", paths)
        self.assertTrue(all("symbolic link" in h["reason"] for h in report["holds"]))

    def test_n7_lock_file_is_never_unlinked_while_held(self):
        with m.bundle_lock(self.bundle):
            pass
        self.assertTrue((self.bundle / m.LOCK).exists())
        with m.bundle_lock(self.bundle):
            with self.assertRaises(m.Held):
                with m.bundle_lock(self.bundle):
                    pass


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound3(unittest.TestCase):
    """Tech Council round 3 on d7f4375: one test per confirmed repro."""

    def migrate(self, text, rel="/concepts/a.md", **kw):
        return m.migrate_text(rel, text, ctx(**kw))[0]

    def test_c1_block_scalar_comments_in_lists_and_tags_are_held(self):
        for text in ("---\ntype: Article\ntitle: T\ntags:\n  - | # note\n    a\nverified: true\n---\n",
                     "---\ntype: Article\ntitle: T\nsummary: !!str | # note\n  a\nverified: true\n---\n"):
            with self.assertRaisesRegex(m.Held, "block scalar", msg=text):
                self.migrate(text)

    def test_c2_old_cli_record_without_the_yaml_step_is_held(self):
        text = ("---\ntype: Concept\ntitle: null\nstatus: draft\n"
                "timestamp: 2026-01-01T00:00:00Z\nauthor: x/y\n---\n\n# T\n")
        with self.assertRaisesRegex(m.Held, "needs the yaml step"):
            self.migrate(text, steps={"index", "trust"})
        self.assertIn('title: "null"', self.migrate(text))

    def test_c3_log_repeats_and_misplaced_entries_are_held(self):
        repeated = "# Log\n\n## 2026-01-01\n\n- 2026-01-01: a\n\n## 2026-01-01\n\n- 2026-01-01: b\n"
        with self.assertRaisesRegex(m.Held, "repeats the heading"):
            self.migrate("---\ntype: Log\ntitle: Log\n---\n" + repeated, rel="/log.md")
        misplaced = "# Log\n\n## 2026-01-02\n\n- 2026-01-01: a\n"
        with self.assertRaisesRegex(m.Held, "sits under the heading"):
            self.migrate("---\ntype: Log\ntitle: Log\n---\n" + misplaced, rel="/log.md")

    def test_c3_continuation_lines_survive(self):
        body = "# Log\n\n## 2026-01-01\n\n- 2026-01-01: a\n  more text\n"
        out = self.migrate("---\ntype: Log\ntitle: Log\n---\n" + body, rel="/log.md")
        self.assertIn("- 2026-01-01: a\n  more text\n", out)
        self.assertEqual(out.count("## 2026-01-01"), 1)

    def test_c4_line_values_yaml_reads_differently_are_held(self):
        cases = {
            "tags: [true]": "flow collection",
            'note: "a" # note': "YAML would read",
            'note: "\\x41"': "YAML would read",
            "'a': 'b'": "not a key",
        }
        for line, reason in cases.items():
            with self.assertRaisesRegex(m.Held, reason, msg=line):
                self.migrate(f"---\ntype: Article\ntitle: a: b\n{line}\n---\n")

    def test_c4_bare_boolean_keeps_its_type(self):
        out = self.migrate("---\ntype: Article\ntitle: a: b\nrel: true\n---\n")
        self.assertIn("rel: true\n", out)

    def test_c5_every_null_spelling_is_kept(self):
        for spelling in ("~", "Null", "NULL"):
            text = f"---\ntype: Article\ntitle: T\nsummary: {spelling}\nverified: true\n---\n"
            with self.assertRaisesRegex(m.Held, "spelling would be lost", msg=spelling):
                self.migrate(text)

    def test_o1_flag_that_cannot_become_an_event_is_held(self):
        for extra in ("author:\n  - a\ntimestamp: \"2026-01-01T00:00:00Z\"\n",
                      "author: claude-code/x\ntimestamp: soon\n"):
            with self.assertRaisesRegex(m.Held, "cannot build an event", msg=extra):
                self.migrate("---\ntype: Article\ntitle: T\ngenerated: true\n" + extra + "---\n")

    def test_o1_lone_flag_is_kept_losslessly(self):
        out = self.migrate("---\ntype: Article\ntitle: T\ngenerated: true\n---\n")
        self.assertIn("x-sbc-legacy:\n  generated: true", out)

    def test_o3_glued_fence_is_held(self):
        with self.assertRaisesRegex(m.Held, "closing ---"):
            self.migrate("---\ntype: Article\ntitle: abc---\n")

    def test_o5_flatten_uses_tuple_paths(self):
        flat = dict(m._flatten({"generated": {"by": "a", "at": "b"}, "a.b": 1}))
        self.assertIn(("generated", "by"), flat)
        self.assertIn(("a.b",), flat)


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound3Bundle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bundle = self.tmp / "knowledge"
        (self.bundle / "concepts").mkdir(parents=True)
        (self.bundle / "index.md").write_text("# B\n")
        self.legacy = '---\ntype: Concept\ntitle: x\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: Grok Bot: X\n---\n\n# x\n'
        self.x = self.bundle / "concepts" / "x.md"
        self.x.write_text(self.legacy)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_o2_committed_marker_makes_recover_finish_cleanup(self):
        report = m.run(self.bundle, apply=True, now=NOW)
        new = self.x.read_text()
        self.assertNotEqual(new, self.legacy, report)
        journal = self.bundle / m.JOURNAL
        journal.mkdir()
        (journal / "committed").write_text("ok\n")
        (journal / "manifest.json").write_text("{}")
        result = m.recover(self.bundle)
        self.assertTrue(result.get("committed"))
        self.assertFalse(journal.exists())
        self.assertEqual(self.x.read_text(), new)

    def test_o4_recover_keeps_a_temp_file_with_foreign_bytes(self):
        def die(path, when):
            if when == "after":
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run(self.bundle, apply=True, now=NOW, fault=die)
        pid = json.loads((self.bundle / m.JOURNAL / "manifest.json").read_text())["pid"]
        tmp = self.x.with_name(m._tmp_name(self.x, pid))
        tmp.write_text("someone else's bytes")
        m.recover(self.bundle)
        self.assertTrue(tmp.exists())
        self.assertEqual(self.x.read_text(), self.legacy)


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound4(unittest.TestCase):
    """Tech Council round 4 on cd6d3e4: one test per confirmed repro."""

    def migrate(self, text, rel="/concepts/a.md"):
        return m.migrate_text(rel, text, ctx())[0]

    def test_b2_list_items_the_old_reader_read_as_maps_are_held(self):
        for item in ("urn:example", "todo:"):
            text = f"---\ntype: Article\ntitle: a: b\ntags:\n  - {item}\n---\n"
            with self.assertRaisesRegex(m.Held, "readers disagree|reader disagree", msg=item):
                self.migrate(text)
        out = self.migrate("---\ntype: Article\ntitle: a: b\ntags:\n  - one\n  - two\n---\n")
        self.assertIn("  - one\n  - two\n", out)

    def test_b3_logs_with_code_fences_are_held(self):
        for fence in ("```", "~~~"):
            body = f"# Log\n\n{fence}\n- 2026-01-01: a\n- 2026-01-02: b\n{fence}\n"
            for text in (body, "---\ntype: Log\ntitle: Log\n---\n" + body):
                with self.assertRaisesRegex(m.Held, "code fence", msg=text):
                    self.migrate(text, rel="/log.md")

    def test_f3_entry_before_its_heading_is_held(self):
        with self.assertRaisesRegex(m.Held, "before its first dated heading"):
            self.migrate("# Log\n\n- 2026-01-01: a\n\n## 2026-01-01\n", rel="/log.md")

    def test_f3_headerless_logs_never_collide(self):
        a = self.migrate("# Log\n\n- 2026-01-01: a\n", rel="/log.md")
        b = self.migrate("# Log\n\n## 2026-01-01\n\n- 2026-01-01: a\n", rel="/log.md")
        self.assertNotEqual(a, b)
        self.assertIn('"_added": ["## 2026-01-01"]', a)

    def test_f3_undated_text_stays_at_the_top_of_its_day(self):
        out = self.migrate("# Log\n\n## 2026-01-01\n\nnote first\n- 2026-01-01T01:00:00Z: a\n"
                           "- 2026-01-01T02:00:00Z: b\n", rel="/log.md")
        day = out.split("## 2026-01-01")[1]
        self.assertLess(day.index("note first"), day.index(": b"))
        self.assertLess(day.index(": b"), day.index(": a"))

    def test_f1_bare_fence_is_held(self):
        with self.assertRaisesRegex(m.Held, "closing ---"):
            self.migrate("---", rel="/c/index.md")

    def test_f7_bare_timestamp_is_not_over_held(self):
        out = self.migrate("---\ntitle: a: b\ntype: Article\ntimestamp: 2026-01-01T00:00:00Z\n---\n")
        self.assertIn('timestamp: "2026-01-01T00:00:00Z"', out)

    def test_f8_hash_lines_inside_block_scalars_are_text(self):
        self.assertEqual(m.comment_lines("summary: |\n  # not a comment\n  text\nkey: v # real\n"), ["# real"])

    def test_f9_explicit_tags_are_held(self):
        with self.assertRaisesRegex(m.Held, "explicit YAML tag"):
            self.migrate('---\ntype: Article\ntitle: T\ncode: !!int "007"\n---\n')


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound4Bundle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bundle = self.tmp / "knowledge"
        (self.bundle / "concepts").mkdir(parents=True)
        (self.bundle / "index.md").write_text("# B\n")
        self.legacy = '---\ntype: Concept\ntitle: x\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: Grok Bot: X\n---\n\n# x\n'
        self.files = []
        for name in ("a.md", "b.md"):
            f = self.bundle / "concepts" / name
            f.write_text(self.legacy.replace("title: x", f"title: {name[0]}"))
            self.files.append(f)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_b1_cut_cleanup_never_leaves_a_mixed_bundle(self):
        real = shutil.rmtree
        state = {}

        def cut(path, *a, **kw):
            path = Path(path)
            if path.name == m.TOMBSTONE and not state:
                state["cut"] = True
                (path / "committed").unlink()
                (path / "files" / "0.orig").unlink()
                raise KeyboardInterrupt
            return real(path, *a, **kw)
        with mock.patch.object(m.shutil, "rmtree", cut):
            with self.assertRaises(KeyboardInterrupt):
                m.run(self.bundle, apply=True, now=NOW)
        migrated = [f.read_text() for f in self.files]
        self.assertFalse((self.bundle / m.JOURNAL).exists())
        result = m.recover(self.bundle)
        self.assertEqual((result["restored"], result["refused"]), ([], []))
        self.assertFalse((self.bundle / m.TOMBSTONE).exists())
        self.assertEqual([f.read_text() for f in self.files], migrated)
        self.assertTrue(all(t != self.legacy for t in migrated))

    def test_f6_a_damaged_committed_marker_is_not_a_commit(self):
        def die(path, when):
            if when == "after":
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run(self.bundle, apply=True, now=NOW, fault=die)
        (self.bundle / m.JOURNAL / "committed").write_bytes(b"")
        result = m.recover(self.bundle)
        self.assertFalse(result.get("committed"))
        self.assertEqual(len(result["restored"]), 1)
        self.assertEqual(self.files[0].read_text(), self.legacy.replace("title: x", "title: a"))

    def test_f2_recover_syncs_parents_before_dropping_backups(self):
        def die(path, when):
            if when == "after":
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run(self.bundle, apply=True, now=NOW, fault=die)
        synced = []
        real = m._fsync_dir
        with mock.patch.object(m, "_fsync_dir", lambda d: (synced.append(Path(d)), real(d))):
            # The file is already restored (a retry): it must still be synced.
            backup = (self.bundle / m.JOURNAL / "files" / "0.orig").read_bytes()
            self.files[0].write_bytes(backup)
            m.recover(self.bundle)
        self.assertIn(self.bundle / "concepts", synced)
        self.assertLess(synced.index(self.bundle / "concepts"), synced.index(self.bundle))

    def test_f4_write_steps_aside_from_a_foreign_temp(self):
        foreign = self.files[0].with_name(m._tmp_name(self.files[0], os.getpid()))
        foreign.write_text("not ours")
        m._write_atomic(self.files[0], b"new\n", 0o644)
        self.assertEqual(self.files[0].read_bytes(), b"new\n")
        self.assertEqual(foreign.read_text(), "not ours")

    def test_f1_held_concept_or_broken_index_is_not_recall_ready(self):
        (self.bundle / "concepts" / "s.md").write_text('---\ntype: Concept\ntitle: "\\ud800"\nauthor: a: b\n---\n')
        (self.bundle / "c").mkdir()
        (self.bundle / "c" / "index.md").write_text("---")
        report = m.run(self.bundle, apply=True, now=NOW)
        self.assertFalse(report["retrieval_check"]["recall_ready"])


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound5(unittest.TestCase):
    """Tech Council round 5 on dfd2612: one test per confirmed repro."""

    def migrate(self, text, rel="/concepts/a.md"):
        return m.migrate_text(rel, text, ctx())[0]

    def test_b1_logs_with_html_blocks_are_held(self):
        for body in ("# Log\n\n<!--\n- 2026-01-01: old\n- 2026-01-03: draft\n-->\n",
                     "# Log\n\n<details>\n- 2026-01-01: a\n</details>\n"):
            with self.assertRaisesRegex(m.Held, "HTML block", msg=body):
                self.migrate(body, rel="/log.md")

    def test_b1_own_comment_does_not_hold_a_rerun(self):
        once = self.migrate("---\ntype: Log\ntitle: Log\n---\n# Log\n\n- 2026-01-01: a\n- 2026-01-02: b\n",
                            rel="/log.md")
        self.assertIn("<!-- x-sbc-legacy:", once)
        self.assertEqual(self.migrate(once, rel="/log.md"), once)

    def test_b2_multi_line_plain_strings_are_held(self):
        text = ('---\ntype: Concept\ntitle: first line\n  second line\n'
                'timestamp: "2026-01-01T00:00:00Z"\nauthor: grok-bot/news\n---\n')
        with self.assertRaisesRegex(m.Held, "spelling would be lost: title"):
            self.migrate(text)

    def test_m2_undated_bullet_between_entries_is_held(self):
        body = "# Log\n\n## 2026-01-01\n\n- 2026-01-01T01:00:00Z: a\n- note\n- 2026-01-01T02:00:00Z: b\n"
        with self.assertRaisesRegex(m.Held, "undated"):
            self.migrate(body, rel="/log.md")

    def test_m2_indented_continuation_stays_with_its_entry(self):
        out = self.migrate("# Log\n\n- 2026-01-01: a\n  more\n- 2026-01-02: b\n", rel="/log.md")
        self.assertIn("- 2026-01-01: a\n  more\n", out)

    def test_m3_logs_that_differ_only_in_order_never_collide(self):
        for fm in ("", "---\ntype: Log\ntitle: Log\n---\n"):
            asc = self.migrate(fm + "# Log\n\n- 2026-01-01: a\n- 2026-01-02: b\n", rel="/log.md")
            desc = self.migrate(fm + "# Log\n\n- 2026-01-02: b\n- 2026-01-01: a\n", rel="/log.md")
            self.assertNotEqual(asc, desc)
            self.assertIn('"_order": [[1, 0]]', asc)

    def test_m3_runs(self):
        self.assertEqual(m._runs([3, 2, 1, 0]), [[3, 0]])
        self.assertEqual(m._runs([1, 0, 2, 3, 5]), [[1, 0], [2, 3], [5, 5]])

    def test_m4_year_one_time_is_held_not_crashing(self):
        text = "---\ntitle: a: b\ntype: Article\ntimestamp: 0001-01-01T00:00:00+01:00\n---\n"
        with self.assertRaises(m.Held):
            self.migrate(text)


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound5Bundle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bundle = self.tmp / "knowledge"
        (self.bundle / "concepts").mkdir(parents=True)
        (self.bundle / "index.md").write_text("# B\n")
        self.legacy = '---\ntype: Concept\ntitle: x\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: Grok Bot: X\n---\n\n# x\n'
        self.x = self.bundle / "concepts" / "x.md"
        self.x.write_text(self.legacy)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def interrupted(self):
        def die(path, when):
            if when == "after":
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run(self.bundle, apply=True, now=NOW, fault=die)

    def test_m4_year_one_time_does_not_stop_the_bundle(self):
        (self.bundle / "concepts" / "y.md").write_text(
            "---\ntitle: a: b\ntype: Article\ntimestamp: 0001-01-01T00:00:00+01:00\n---\n")
        report = m.run(self.bundle, apply=False, now=NOW)
        self.assertEqual((report["held"], report["changed"]), (1, 1))

    def test_h1_stuck_tombstone_never_deletes_an_interrupted_journal(self):
        self.interrupted()
        backups = sorted(p.name for p in (self.bundle / m.JOURNAL / "files").iterdir())
        (self.bundle / m.TOMBSTONE).mkdir()
        (self.bundle / m.TOMBSTONE / "mine.txt").write_text("user data")
        (self.bundle / "concepts" / "z.md").write_text(self.legacy.replace("title: x", "title: z"))
        report = m.run(self.bundle, apply=True, now=NOW)
        self.assertIn("did not write", report["error"])
        self.assertTrue((self.bundle / m.TOMBSTONE / "mine.txt").exists())
        self.assertEqual(sorted(p.name for p in (self.bundle / m.JOURNAL / "files").iterdir()), backups)

    def test_m1_a_foreign_tombstone_is_never_deleted(self):
        for make in (lambda p: p.mkdir() or (p / "notes.md").write_text("x"), lambda p: p.write_text("file")):
            tomb = self.bundle / m.TOMBSTONE
            make(tomb)
            result = m.recover(self.bundle)
            self.assertIn("did not write", result["refused"][0]["reason"])
            self.assertTrue(os.path.lexists(tomb))
            report = m.run(self.bundle, apply=True, now=NOW)
            self.assertIn("did not write", report["error"])
            self.assertEqual(self.x.read_text(), self.legacy)
            shutil.rmtree(tomb) if tomb.is_dir() else tomb.unlink()

    def test_m1_a_foreign_journal_is_refused(self):
        (self.bundle / m.JOURNAL).mkdir()
        (self.bundle / m.JOURNAL / "notes.md").write_text("x")
        with self.assertRaisesRegex(m.Held, "did not write"):
            m.recover(self.bundle)
        self.assertTrue((self.bundle / m.JOURNAL / "notes.md").exists())

    def test_m5_marker_write_failure_rolls_back(self):
        real = m._write_private

        def full(path, data):
            if Path(path).name == "committed.tmp":
                raise OSError(28, "No space left on device")
            return real(path, data)
        with mock.patch.object(m, "_write_private", full):
            report = m.run(self.bundle, apply=True, now=NOW)
        self.assertIn("could not record the commit", report["error"])
        self.assertEqual(self.x.read_text(), self.legacy)
        self.assertFalse((self.bundle / m.JOURNAL).exists())

    def test_m6_unreadable_temp_does_not_stop_recover(self):
        self.interrupted()
        pid = json.loads((self.bundle / m.JOURNAL / "manifest.json").read_text())["pid"]
        tmp = self.x.with_name(m._tmp_name(self.x, pid))
        tmp.write_text("foreign")
        real = Path.read_bytes

        def deny(self_, *a, **kw):
            if self_ == tmp:
                raise PermissionError(13, "denied")
            return real(self_, *a, **kw)
        with mock.patch.object(Path, "read_bytes", deny):
            result = m.recover(self.bundle)
        self.assertEqual(len(result["restored"]), 1)
        self.assertTrue(tmp.exists())
        self.assertEqual(self.x.read_text(), self.legacy)

    def test_f4_progress_entry_syncs_the_journal_directory(self):
        synced = []
        real = m._fsync_dir
        with mock.patch.object(m, "_fsync_dir", lambda d: (synced.append(Path(d)), real(d))):
            m.run(self.bundle, apply=True, now=NOW)
        journal = self.bundle / m.JOURNAL
        self.assertGreaterEqual(synced.count(journal), 2)  # manifest, then the progress entry


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound6(unittest.TestCase):
    """Tech Council round 6 on 4c34a34: one test per confirmed repro."""

    def migrate(self, text, rel="/concepts/a.md"):
        return m.migrate_text(rel, text, ctx())[0]

    def test_c1_cdata_and_closing_tags_hold_a_log(self):
        for body in ("# Log\n\n<![CDATA[\n- 2026-01-01: hidden\n- 2026-01-02: b\n]]>\n",
                     "# Log\n\n</div>\n- 2026-01-01: a\n- 2026-01-02: b\n",
                     "# Log\n\n<?php\n- 2026-01-01: a\n- 2026-01-02: b\n"):
            with self.assertRaisesRegex(m.Held, "HTML block", msg=body):
                self.migrate(body, rel="/log.md")

    def test_c2_other_line_breaks_are_held(self):
        for body in ("# Log\n\n- 2026-01-01: a\u2028b\n- 2026-01-02: c\n",
                     "# Log\r\n\r\n- 2026-01-01: a\r\n- 2026-01-02: b\r\n",
                     "# Log\n\n- 2026-01-01: a\rb\n- 2026-01-02: c\n"):
            with self.assertRaisesRegex(m.Held, "line break", msg=repr(body)):
                self.migrate(body, rel="/log.md")
        with self.assertRaisesRegex(m.Held, "line breaks"):
            self.migrate("---\ntype: Index\ntitle: c\n---\n\n# c\n\na\u2028b\n", rel="/c/index.md")

    def test_c4_undated_text_after_an_entry_is_held(self):
        for body in ("# Log\n\n- 2026-01-01T01:00:00Z: a\n- note\n- 2026-01-01T02:00:00Z: b\n",
                     "# Log\n\n## 2026-01-01\n\n- 2026-01-01T01:00:00Z: a\n\nparagraph\n\n"
                     "- 2026-01-01T02:00:00Z: b\n"):
            with self.assertRaisesRegex(m.Held, "undated text", msg=body):
                self.migrate(body, rel="/log.md")

    def test_c6_headerless_log_never_gets_a_second_comment(self):
        body = '# Log\n\n- 2026-01-01: a\n- 2026-01-02: b\n\n<!-- x-sbc-legacy: {"title": "Log"} -->\n'
        with self.assertRaisesRegex(m.Held, "already holds"):
            self.migrate(body, rel="/log.md")


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound6Bundle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bundle = self.tmp / "knowledge"
        (self.bundle / "concepts").mkdir(parents=True)
        (self.bundle / "index.md").write_text("# B\n")
        self.legacy = '---\ntype: Concept\ntitle: x\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: Grok Bot: X\n---\n\n# x\n'
        self.x = self.bundle / "concepts" / "x.md"
        self.x.write_text(self.legacy)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def interrupted(self):
        def die(path, when):
            if when == "after":
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run(self.bundle, apply=True, now=NOW, fault=die)

    def test_c3_a_lost_mkdir_race_never_deletes_the_other_journal(self):
        other = self.bundle / m.JOURNAL
        real_mkdir = Path.mkdir

        def race(self_, *a, **kw):
            if self_ == other:
                real_mkdir(self_, *a, **kw)
                (self_ / "manifest.json").write_text("{}")  # the other run's
                raise FileExistsError(17, "File exists")
            return real_mkdir(self_, *a, **kw)
        with mock.patch.object(Path, "mkdir", race):
            report = m.run(self.bundle, apply=True, now=NOW)
        self.assertIn("exists from an interrupted run", report["error"])
        self.assertTrue((other / "manifest.json").exists())
        self.assertEqual(self.x.read_text(), self.legacy)

    def test_c3_journal_write_error_removes_only_its_own_journal(self):
        real = m._write_private

        def fail(path, data):
            if Path(path).name == "0.orig":
                raise OSError(28, "No space left on device")
            return real(path, data)
        with mock.patch.object(m, "_write_private", fail):
            report = m.run(self.bundle, apply=True, now=NOW)
        self.assertIn("could not write the journal", report["error"])
        self.assertFalse((self.bundle / m.JOURNAL).exists())

    def test_c5_sync_failure_after_commit_reports_applied(self):
        real = m._fsync_dir
        state = {}

        def flaky(d):
            if (Path(d) / "committed").exists() and not state:
                state["hit"] = True
                raise OSError(5, "I/O error")
            return real(d)
        with mock.patch.object(m, "_fsync_dir", flaky):
            report = m.run(self.bundle, apply=True, now=NOW)
        self.assertTrue(report["applied"])
        self.assertIn("run recover", report["warning"])
        self.assertNotEqual(self.x.read_text(), self.legacy)
        self.assertTrue(m.recover(self.bundle)["committed"])
        self.assertNotEqual(self.x.read_text(), self.legacy)

    def test_c7_foreign_tombstone_never_blocks_a_rollback(self):
        self.interrupted()
        (self.bundle / m.TOMBSTONE).mkdir()
        (self.bundle / m.TOMBSTONE / "notes.md").write_text("user data")
        result = m.recover(self.bundle)
        self.assertEqual(len(result["restored"]), 1)
        self.assertEqual(self.x.read_text(), self.legacy)
        self.assertEqual(result["refused"][0]["path"], m.TOMBSTONE)
        self.assertTrue((self.bundle / m.TOMBSTONE / "notes.md").exists())

    def test_c7_undeletable_temp_never_blocks_a_rollback(self):
        self.interrupted()
        pid = json.loads((self.bundle / m.JOURNAL / "manifest.json").read_text())["pid"]
        tmp = self.x.with_name(m._tmp_name(self.x, pid))
        tmp.write_bytes(self.x.read_bytes())
        real = Path.unlink

        def stuck(self_, *a, **kw):
            if self_ == tmp:
                raise PermissionError(1, "not permitted")
            return real(self_, *a, **kw)
        with mock.patch.object(Path, "unlink", stuck):
            result = m.recover(self.bundle)
        self.assertEqual(len(result["restored"]), 1)
        self.assertEqual(self.x.read_text(), self.legacy)

    def test_c10_os_litter_in_a_journal_does_not_block_recover(self):
        self.interrupted()
        (self.bundle / m.JOURNAL / ".DS_Store").write_bytes(b"\0")
        (self.bundle / m.JOURNAL / "files" / "._0.orig").write_bytes(b"\0")
        result = m.recover(self.bundle)
        self.assertEqual(len(result["restored"]), 1)
        self.assertEqual(self.x.read_text(), self.legacy)

    def test_c9_a_folder_with_only_committed_tmp_is_not_a_journal(self):
        tomb = self.bundle / m.TOMBSTONE
        tomb.mkdir()
        (tomb / "committed.tmp").write_text("mine")
        self.assertFalse(m._is_our_journal(tomb))
        with self.assertRaisesRegex(m.Held, "did not write"):
            m._clear_tombstone(self.bundle)
        self.assertTrue((tomb / "committed.tmp").exists())

    def test_c8_progress_entry_is_synced_before_the_first_replace(self):
        events = []
        real_sync, real_replace = m._fsync_dir, m.os.replace
        journal = self.bundle / m.JOURNAL

        def spy_sync(d):
            if Path(d) == journal and (journal / "progress").exists():
                events.append("sync")
            return real_sync(d)

        def spy_replace(a, b):
            if Path(b) == self.x:
                events.append("replace")
            return real_replace(a, b)
        with mock.patch.object(m, "_fsync_dir", spy_sync), mock.patch.object(m.os, "replace", spy_replace):
            m.run(self.bundle, apply=True, now=NOW)
        self.assertEqual(events[:2], ["sync", "replace"])

@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound7(unittest.TestCase):
    """Tech Council round 7 on 401e14c: one test per confirmed repro."""

    def migrate(self, text, rel="/concepts/a.md"):
        return m.migrate_text(rel, text, ctx())[0]

    def test_b1_l6_odd_separators_in_frontmatter_are_held(self):
        for sep in ("\x0b", "\x0c", "\x1c", "\x85", "\u2028", "\u2029"):
            text = f"---\ntype: Article\ntitle: T\ntimestamp: 2026-01-01\nauthor: A: B{sep}\n---\n"
            with self.assertRaisesRegex(m.Held, "line separator", msg=repr(sep)):
                self.migrate(text)

    def test_b2_whitespace_only_body_survives(self):
        for body in ("\u00a0\n", "\t\n", "  \n"):
            out = self.migrate("---\ntype: Article\ntitle: T\nverified: false\n---\n" + body)
            self.assertTrue(out.endswith(body), repr(out))

    def test_m1_bare_cr_is_held_everywhere(self):
        for text, rel in (("---\rtype: Index\rtitle: A: B\r---\r# A\r", "/c/index.md"),
                          ("---\ntype: Article\ntitle: T\nverified: true\n---\na\rb\n", "/concepts/a.md"),
                          ("# Log\r\r- 2026-01-01: a\r", "/log.md")):
            with self.assertRaisesRegex(m.Held, "bare CR", msg=repr(text)):
                self.migrate(text, rel=rel)

    def test_m2_one_space_sibling_bullet_is_held(self):
        body = "# Log\n\n- 2026-01-01T01:00:00Z: a\n - note\n- 2026-01-01T02:00:00Z: b\n"
        with self.assertRaisesRegex(m.Held, "undated text"):
            self.migrate(body, rel="/log.md")

    def test_m2_nested_bullet_stays_with_its_entry(self):
        out = self.migrate("# Log\n\n- 2026-01-01: a\n  - sub\n- 2026-01-02: b\n", rel="/log.md")
        self.assertIn("- 2026-01-01: a\n  - sub\n", out)


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound7Bundle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bundle = self.tmp / "knowledge"
        (self.bundle / "concepts").mkdir(parents=True)
        (self.bundle / "index.md").write_text("# B\n")
        (self.bundle / "concepts" / "x.md").write_text(
            '---\ntype: Concept\ntitle: x\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: Grok Bot: X\n---\n\n# x\n')

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_m3_tombstone_delete_waits_for_a_durable_rename(self):
        tomb = self.bundle / m.TOMBSTONE
        (tomb / "files").mkdir(parents=True)
        events = []
        real_sync, real_rmtree = m._fsync_dir, m.shutil.rmtree
        with mock.patch.object(m, "_fsync_dir", lambda d: (events.append(("sync", Path(d))), real_sync(d))), \
                mock.patch.object(m.shutil, "rmtree", lambda p, *a, **k: (events.append(("rm", Path(p))),
                                                                          real_rmtree(p, *a, **k))):
            m._clear_tombstone(self.bundle)
        self.assertEqual(events[:2], [("sync", self.bundle), ("rm", tomb)])

    def test_l3_cleanup_warning_exits_nonzero(self):
        script = (
            "import sys, runpy; sys.path.insert(0, %r)\n"
            "import okf_migrate as m\n"
            "def boom(*a, **k): raise OSError(5, 'I/O error')\n"
            "m._discard_journal = boom\n"
            "sys.argv = ['okf_migrate.py', 'apply', '--bundle', %r, '--now', %r]\n"
            "sys.exit(m.main())\n") % (str(SCRIPT.parent), str(self.bundle), NOW)
        out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
        self.assertEqual(out.returncode, 3, out.stdout + out.stderr)
        self.assertIn("run recover", json.loads(out.stdout)["warning"])

    def test_l4_recover_reports_a_cleanup_os_error(self):
        def die(path, when):
            if when == "after":
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run(self.bundle, apply=True, now=NOW, fault=die)
        with mock.patch.object(m, "_discard_journal", side_effect=OSError(5, "I/O error")):
            result = m.recover(self.bundle)
        self.assertEqual(len(result["restored"]), 1)
        self.assertTrue(result["refused"])


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound8(unittest.TestCase):
    """Tech Council round 8 on 0770575: one test per confirmed repro."""

    def migrate(self, text, rel="/concepts/a.md"):
        return m.migrate_text(rel, text, ctx())[0]

    def test_c1_unicode_spaces_at_a_value_edge_are_held(self):
        spaces = ["\u00a0", "\u3000"] + [chr(c) for c in range(0x2000, 0x200B)]
        for sp in spaces:
            for line in (f"author: A: B{sp}", f"author: {sp}A: B"):
                text = f"---\ntype: Article\ntitle: T\ntimestamp: 2026-01-01\n{line}\n---\n"
                with self.assertRaisesRegex(m.Held, "Unicode spacing", msg=repr(line)):
                    self.migrate(text)

    def test_c1_inner_unicode_space_is_kept(self):
        out = self.migrate("---\ntype: Article\ntitle: T\ntimestamp: 2026-01-01\nauthor: A: B\u00a0C\n---\n")
        self.assertIn("A: B\u00a0C", out)

    def test_c2_siblings_left_of_the_content_column_are_held(self):
        for body in ("# Log\n\n-   2026-01-01T01:00:00Z: a\n  - note\n-   2026-01-01T02:00:00Z: b\n",
                     "# Log\n\n- 2026-01-01T01:00:00Z: a\n 1. note\n- 2026-01-01T02:00:00Z: b\n"):
            with self.assertRaisesRegex(m.Held, "undated text", msg=body):
                self.migrate(body, rel="/log.md")

    def test_c3_titles_that_cannot_be_one_heading_line_are_held(self):
        for rel, body in (("/c/index.md", "\nbody\n"), ("/log.md", "\n- 2026-01-01: a\n")):
            kind = "Index" if "index" in rel else "Log"
            with self.assertRaisesRegex(m.Held, "one-line body line", msg=rel):
                self.migrate(f'---\ntype: {kind}\ntitle: "a\\u2028b"\n---\n' + body, rel=rel)


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound8Bundle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bundle = self.tmp / "knowledge"
        (self.bundle / "concepts").mkdir(parents=True)
        (self.bundle / "index.md").write_text("# B\n")
        self.legacy = '---\ntype: Concept\ntitle: {t}\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: Grok Bot: X\n---\n\n# x\n'
        self.files = []
        for name in ("a.md", "b.md"):
            f = self.bundle / "concepts" / name
            f.write_text(self.legacy.format(t=name[0]))
            self.files.append(f)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_c5_one_failed_restore_does_not_stop_the_rollback(self):
        def die(path, when):
            if when == "after" and path == self.files[1]:
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run(self.bundle, apply=True, now=NOW, fault=die)
        real = m._write_atomic
        state = {}

        def flaky(path, data, mode):
            if not state:
                state["hit"] = True
                raise PermissionError(13, "denied")
            return real(path, data, mode)
        with mock.patch.object(m, "_write_atomic", flaky):
            result = m.recover(self.bundle)
        self.assertEqual((len(result["restored"]), len(result["refused"])), (1, 1))
        self.assertTrue((self.bundle / m.JOURNAL).exists())
        second = m.recover(self.bundle)
        self.assertEqual(second["refused"], [])
        self.assertEqual([f.read_text() for f in self.files], [self.legacy.format(t=t) for t in "ab"])

    def test_c4_cleanup_errors_are_reported_on_every_path(self):
        journal = self.bundle / m.JOURNAL
        journal.mkdir()
        (journal / "committed").write_bytes(b"ok\n")
        with mock.patch.object(m, "_discard_journal", side_effect=OSError(5, "I/O error")):
            result = m.recover(self.bundle)
        self.assertTrue(result["committed"])
        self.assertTrue(result["refused"])
        (journal / "committed").unlink()
        with mock.patch.object(m, "_discard_journal", side_effect=OSError(5, "I/O error")):
            self.assertTrue(m.recover(self.bundle)["refused"])
        shutil.rmtree(journal)
        with mock.patch.object(m, "_clear_tombstone", side_effect=OSError(5, "I/O error")):
            self.assertTrue(m.recover(self.bundle)["refused"])

    def test_c8_list_status_does_not_crash(self):
        (self.bundle / "concepts" / "s.md").write_text(
            '---\ntype: Concept\ntitle: s\nstatus: [active]\ntimestamp: "2026-01-01T00:00:00Z"\n'
            'author: Grok Bot: X\n---\n')
        report = m.run(self.bundle, apply=True, now=NOW)
        self.assertNotIn("error", report)


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound9(unittest.TestCase):
    """Tech Council round 9 on 8e12964: one test per confirmed repro."""

    def migrate(self, text, rel="/concepts/a.md"):
        return m.migrate_text(rel, text, ctx())[0]

    def test_m2_index_description_must_be_one_line(self):
        for desc in ('"a\\Lb"', '"a\\Nb"', '"a\\rb"', '"a\\nb"'):
            with self.assertRaisesRegex(m.Held, "one-line body line", msg=desc):
                self.migrate(f"---\ntype: Index\ntitle: c\ndescription: {desc}\n---\n\n# c\n", rel="/c/index.md")

    def test_m2_legacy_comment_escapes_separators(self):
        text = '---\ntype: Log\ntitle: "a\\u2028b"\n---\n# Log\n\n- 2026-01-01: a\n- 2026-01-02: b\n'
        out = self.migrate(text, rel="/log.md")
        self.assertNotIn("\u2028", out)
        self.assertIn("\\u2028", out)
        self.assertEqual(self.migrate(out, rel="/log.md"), out)

    def test_m3_lines_left_of_the_content_column_are_held(self):
        for body in ("# Log\n\n- 2026-01-01T01:00:00Z: a\n\n para\n- 2026-01-01T02:00:00Z: b\n",
                     "# Log\n\n- 2026-01-01T01:00:00Z: a\n > q\n- 2026-01-01T02:00:00Z: b\n"):
            with self.assertRaisesRegex(m.Held, "undated text", msg=body):
                self.migrate(body, rel="/log.md")

    def test_l1_comment_keeps_trailing_spaces(self):
        self.assertEqual(m.comment_lines("a: b # note  \n"), ["# note  "])
        self.assertEqual(m.comment_lines("a: b # note\u00a0\n"), ["# note\u00a0"])

    def test_l3_number_title_becomes_a_heading(self):
        out = self.migrate("---\ntype: Index\ntitle: 2026\n---\n\nbody\n", rel="/c/index.md")
        self.assertTrue(out.startswith("# 2026\n"))

    def test_l4_list_item_unicode_space_edge_is_held(self):
        text = "---\ntype: Article\ntitle: a: b\ntags:\n  - one\u00a0\n---\n"
        with self.assertRaisesRegex(m.Held, "Unicode spacing"):
            self.migrate(text)


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound9Bundle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bundle = self.tmp / "knowledge"
        (self.bundle / "concepts").mkdir(parents=True)
        (self.bundle / "index.md").write_text("# B\n")
        self.legacy = '---\ntype: Concept\ntitle: {t}\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: Grok Bot: X\n---\n\n# x\n'
        self.files = []
        for name in ("a.md", "b.md"):
            f = self.bundle / "concepts" / name
            f.write_text(self.legacy.format(t=name[0]))
            self.files.append(f)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def interrupted(self):
        def die(path, when):
            if when == "after" and path == self.files[1]:
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run(self.bundle, apply=True, now=NOW, fault=die)

    def test_b1_recall_ready_runs_the_real_recall(self):
        import sbc_recall
        with mock.patch.object(sbc_recall, "recall", side_effect=TypeError("unhashable type: 'list'")):
            report = m.run(self.bundle, apply=True, now=NOW)
        self.assertFalse(report["retrieval_check"]["recall_ready"])
        self.assertIn("TypeError", report["retrieval_check"]["recall_error"])

    def test_b1_list_status_does_not_crash_real_recall(self):
        import sbc_recall
        (self.bundle / "concepts" / "s.md").write_text(
            '---\ntype: Article\ntitle: s\nstatus: [active]\n---\n\n# s\n\n3 probes\n')
        report = m.run(self.bundle, apply=True, now=NOW)
        self.assertIsNone(report["retrieval_check"]["recall_error"])
        sbc_recall.recall(self.bundle.resolve(), "probes", "probes")  # no TypeError

    def test_m1_read_error_does_not_stop_recovery(self):
        self.interrupted()
        real = Path.read_bytes

        def deny(self_, *a, **kw):
            if self_ == self.files[0]:
                raise PermissionError(13, "denied")
            return real(self_, *a, **kw)
        with mock.patch.object(Path, "read_bytes", deny):
            result = m.recover(self.bundle)
        self.assertEqual((len(result["restored"]), len(result["refused"])), (1, 1))
        self.assertTrue((self.bundle / m.JOURNAL).exists())
        self.assertEqual(m.recover(self.bundle)["refused"], [])
        self.assertEqual([f.read_text() for f in self.files], [self.legacy.format(t=t) for t in "ab"])

    def test_l2_recover_never_widens_a_tightened_mode(self):
        self.interrupted()
        os.chmod(self.files[0], 0o600)
        m.recover(self.bundle)
        self.assertEqual(self.files[0].stat().st_mode & 0o777, 0o600)


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound10(unittest.TestCase):
    """Tech Council round 10 on 445e6f2: one test per confirmed repro."""

    def migrate(self, text, rel="/concepts/a.md"):
        return m.migrate_text(rel, text, ctx())[0]

    def test_f3_non_ascii_indent_after_an_entry_is_held(self):
        body = "# Log\n\n- 2026-01-01T01:00:00Z: a\n\n\u00a0para\n- 2026-01-01T02:00:00Z: b\n"
        with self.assertRaisesRegex(m.Held, "undated text"):
            self.migrate(body, rel="/log.md")

    def test_f3_tab_continuation_stays_with_its_entry(self):
        out = self.migrate("# Log\n\n- 2026-01-01: a\n\tmore\n- 2026-01-02: b\n", rel="/log.md")
        self.assertIn("- 2026-01-01: a\n\tmore\n", out)

    def test_f5_line_path_comment_keeps_trailing_spaces(self):
        self.assertEqual(m.comment_lines("a: b: c\n# note  \n"), ["# note  "])

    def test_f9_zero_title_is_a_heading(self):
        out = self.migrate("---\ntype: Log\ntitle: 0\n---\n\n- 2026-01-01: a\n", rel="/log.md")
        self.assertTrue(out.startswith("# 0\n"))


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound10Bundle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bundle = self.tmp / "knowledge"
        (self.bundle / "concepts").mkdir(parents=True)
        (self.bundle / "index.md").write_text("# B\n")
        self.legacy = '---\ntype: Concept\ntitle: {t}\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: Grok Bot: X\n---\n\n# x\n'
        self.files = []
        for name in ("a.md", "b.md"):
            f = self.bundle / "concepts" / name
            f.write_text(self.legacy.format(t=name[0]))
            self.files.append(f)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def originals(self):
        return [self.legacy.format(t=t) for t in "ab"]

    def test_f1_rewrite_that_breaks_recall_is_rolled_back(self):
        with mock.patch.object(m, "_recall_probe", return_value=None), \
                mock.patch.object(m, "_recall_failure", return_value=("TypeError: broken", None)):
            report = m.run(self.bundle, apply=True, now=NOW)
        self.assertTrue(report["retrieval_check"]["recall_broken_by_rewrite"])
        self.assertTrue(report["rollback"])
        self.assertEqual([f.read_text() for f in self.files], self.originals())
        self.assertFalse((self.bundle / m.JOURNAL).exists())

    def test_f1_recall_that_already_failed_does_not_roll_back(self):
        with mock.patch.object(m, "_recall_probe", return_value="FrontmatterError: legacy"), \
                mock.patch.object(m, "_recall_failure",
                                  return_value=("FrontmatterError: legacy", "/concepts/untouched.md")):
            report = m.run(self.bundle, apply=True, now=NOW)
        self.assertTrue(report["applied"])
        self.assertFalse(report["retrieval_check"]["recall_ready"])

    def test_f7_missing_progress_still_restores_migrated_files(self):
        def die(path, when):
            if when == "after" and path == self.files[1]:
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run(self.bundle, apply=True, now=NOW, fault=die)
        (self.bundle / m.JOURNAL / "progress").unlink()
        result = m.recover(self.bundle)
        self.assertEqual(len(result["restored"]), 2)
        self.assertEqual([f.read_text() for f in self.files], self.originals())

    def test_f12_recover_never_writes_through_a_new_symlink(self):
        def die(path, when):
            if when == "after" and path == self.files[1]:
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run(self.bundle, apply=True, now=NOW, fault=die)
        elsewhere = self.tmp / "elsewhere"
        os.rename(self.bundle / "concepts", elsewhere)
        (self.bundle / "concepts").symlink_to(elsewhere, target_is_directory=True)
        result = m.recover(self.bundle)
        self.assertEqual(result["restored"], [])
        self.assertTrue(all("symbolic link" in r["reason"] for r in result["refused"]))
        self.assertTrue((self.bundle / m.JOURNAL).exists())


@unittest.skipIf(m is None, "PyYAML is required")
class TestCouncilRound11Bundle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bundle = self.tmp / "knowledge"
        (self.bundle / "concepts").mkdir(parents=True)
        (self.bundle / "index.md").write_text("# B\n")
        self.legacy = '---\ntype: Concept\ntitle: {t}\ntimestamp: "2026-01-01T00:00:00Z"\nauthor: Grok Bot: X\n---\n\n# x\n'
        self.files = []
        for name in ("a.md", "b.md"):
            f = self.bundle / "concepts" / name
            f.write_text(self.legacy.format(t=name[0]))
            self.files.append(f)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def interrupted(self):
        def die(path, when):
            if when == "after" and path == self.files[1]:
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run(self.bundle, apply=True, now=NOW, fault=die)

    def test_b1_missing_progress_never_drops_an_edited_files_backup(self):
        self.interrupted()
        (self.bundle / m.JOURNAL / "progress").unlink()
        self.files[0].write_text(self.files[0].read_text() + "edited\n")
        result = m.recover(self.bundle)
        self.assertEqual([r["path"] for r in result["refused"]], ["/concepts/a.md"])
        self.assertTrue((self.bundle / m.JOURNAL / "files" / "0.orig").exists())
        self.assertEqual(self.files[1].read_text(), self.legacy.format(t="b"))

    def test_round12_b1_emptied_progress_still_restores_every_file(self):
        self.interrupted()
        (self.bundle / m.JOURNAL / "progress").write_bytes(b"")
        result = m.recover(self.bundle)
        self.assertEqual(result["refused"], [])
        self.assertEqual(sorted(result["restored"]), ["/concepts/a.md", "/concepts/b.md"])
        for f in self.files:
            self.assertEqual(f.read_text(), self.legacy.format(t=f.name[0]))
        self.assertFalse((self.bundle / m.JOURNAL).exists())

    def test_round12_b1_cli_recover_with_emptied_progress(self):
        self.interrupted()
        (self.bundle / m.JOURNAL / "progress").write_bytes(b"")
        self.files[0].write_text("a person edited this\n")
        r = subprocess.run([sys.executable, str(SCRIPT), "recover", "--bundle", str(self.bundle)],
                           capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertEqual(self.files[1].read_text(), self.legacy.format(t="b"))
        self.assertEqual(self.files[0].read_text(), "a person edited this\n")
        self.assertTrue((self.bundle / m.JOURNAL / "files" / "0.orig").exists())

    def test_round13_damaged_progress_never_crashes_recover(self):
        self.interrupted()
        (self.bundle / m.JOURNAL / "progress").write_bytes(b"\xff\xfe \xd9\xa1 0\n")
        result = m.recover(self.bundle)
        self.assertEqual(result["refused"], [])
        for f in self.files:
            self.assertEqual(f.read_text(), self.legacy.format(t=f.name[0]))

    def test_round13_unreached_edit_is_refused_with_a_hint(self):
        def die(path, when):
            if when == "after" and path == self.files[0]:
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            m.run(self.bundle, apply=True, now=NOW, fault=die)
        self.files[1].write_text("a person edited this\n")
        result = m.recover(self.bundle)
        reasons = [r["reason"] for r in result["refused"]]
        self.assertEqual(len(reasons), 1)
        self.assertIn("never migrated", reasons[0])
        self.assertEqual(self.files[1].read_text(), "a person edited this\n")

    def test_b1_empty_progress_exists_before_the_manifest(self):
        seen = {}
        real = m.os.replace

        def spy(a, b):
            if Path(b).name == "manifest.json":
                seen["progress"] = (Path(b).parent / "progress").exists()
            return real(a, b)
        with mock.patch.object(m.os, "replace", spy):
            m.run(self.bundle, apply=True, now=NOW)
        self.assertTrue(seen["progress"])

    def test_m1_failure_on_a_written_file_rolls_back_even_if_recall_already_failed(self):
        with mock.patch.object(m, "_recall_probe", return_value="FrontmatterError: legacy"), \
                mock.patch.object(m, "_recall_failure", return_value=("FrontmatterError: x", "/concepts/a.md")):
            report = m.run(self.bundle, apply=True, now=NOW)
        self.assertTrue(report["rollback"])
        self.assertEqual([f.read_text() for f in self.files], [self.legacy.format(t=t) for t in "ab"])

    def test_m1_failure_that_names_no_file_rolls_back(self):
        with mock.patch.object(m, "_recall_probe", return_value="FrontmatterError: legacy"), \
                mock.patch.object(m, "_recall_failure", return_value=("TypeError: x", None)):
            report = m.run(self.bundle, apply=True, now=NOW)
        self.assertTrue(report["rollback"])

    def test_m1_recall_failure_names_the_file(self):
        for f in self.files:
            f.unlink()
        (self.bundle / "concepts" / "bad.md").write_text("---\ntype: Concept\ntitle: a: b: c\n---\n")
        error, rel = m._recall_failure(self.bundle)
        self.assertTrue(error.startswith("FrontmatterError"))
        self.assertEqual(rel, "/concepts/bad.md")

    def test_m5_index_title_zero(self):
        out = m.migrate_text("/c/index.md", "---\ntype: Index\ntitle: 0\n---\n\nbody\n", ctx())[0]
        self.assertTrue(out.startswith("# 0\n"))


if __name__ == "__main__":
    unittest.main()
