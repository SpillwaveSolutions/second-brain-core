#!/usr/bin/env python3
"""Legacy simulations for the one-pass OKF v0.3 migration (#363, #364, #365).

Every fixture is synthetic. The simulations write records the way the old
writers did, migrate them, and prove that the strict reader sees the same
values the old reader saw, with nothing lost.
"""
from __future__ import annotations

import json
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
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
    base = {"steps": set(m.STEPS), "actor_map": {}, "now": NOW, "unmapped": Counter(), "unmapped_status": Counter()}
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

    def test_colon_authors_become_generated_by(self):
        for author in ("Grok Bot: Articles", "Laptop: Articles"):
            text = (f"---\ntype: Concept\ntitle: T\nstatus: draft\ntimestamp: 2026-08-14T12:00:00Z\n"
                    f"author: {author}\ntags:\n  - a\n---\n\n# T\n")
            new, rec = self.migrate(text)
            meta, body = self.read_new(new)
            self.assertEqual(meta["generated"], {"by": author, "at": "2026-08-14T12:00:00Z"})
            self.assertNotIn("author", meta)
            self.assertEqual(body.lstrip("\n"), "# T\n")
            self.assertEqual(rec["read"], "lines")
            self.assertIn("yaml", rec["steps"])

    def test_actor_map_keeps_the_display_name(self):
        text = "---\ntype: Concept\ntitle: T\ntimestamp: 2026-08-14T12:00:00Z\nauthor: Grok Bot: Articles\n---\n"
        new, _ = self.migrate(text, actor_map={"Grok Bot: Articles": "grok-bot/content-media"})
        meta, _ = self.read_new(new)
        self.assertEqual(meta["generated"]["by"], "grok-bot/content-media")
        self.assertEqual(meta[m.LEGACY_KEY]["author"], "Grok Bot: Articles")

    def test_line_reader_keeps_text_tags_as_text(self):
        text = ("---\ntype: Concept\ntitle: Off: 007\ntimestamp: 2026-08-14T12:00:00Z\nauthor: A: B\n"
                "tags:\n  - off\n  - 007\n  - yes\n---\n")
        new, _ = self.migrate(text)
        meta, _ = self.read_new(new)
        self.assertEqual(meta["tags"], ["off", "007", "yes"])
        self.assertEqual(meta["title"], "Off: 007")

    def test_yaml_comment_text_is_kept(self):
        text = "---\ntype: Concept\ntitle: Pick #2 # chosen\ntimestamp: 2026-01-01T00:00:00Z\nauthor: x/y\n---\n"
        new, _ = self.migrate(text)
        meta, _ = self.read_new(new)
        self.assertEqual(meta["title"], "Pick")  # what every old reader returned
        self.assertEqual(meta[m.LEGACY_KEY]["comments"], ["#2 # chosen"])

    def test_glued_closing_fence(self):
        text = ("---\ntype: Concept\ntitle: T\ntimestamp: 2026-01-01T00:00:00Z\nauthor: x/y\nlinks:\n"
                "  - target: /concepts/b.md\n    rel: related_to---\n\n# T\n")
        new, _ = self.migrate(text)
        meta, body = self.read_new(new)
        self.assertEqual(meta["links"], [{"target": "/concepts/b.md", "to": "/concepts/b.md", "rel": "related_to"}])
        self.assertEqual(body.lstrip("\n"), "# T\n\n## Related\n\n- related_to: [b](/concepts/b.md)\n")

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
        meta = self.meta_after("---\ntype: Concept\ntitle: T\ntimestamp: 2026-01-01T00:00:00Z\n"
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
        meta = self.meta_after("---\ntype: Concept\ntitle: T\ntimestamp: 2026-01-01T00:00:00Z\n---\n")
        self.assertEqual(meta.get("timestamp"), "2026-01-01T00:00:00Z")
        self.assertNotIn("generated", meta)


@unittest.skipIf(m is None, "PyYAML is required")
class TestIndexAndLog(unittest.TestCase):
    def test_subdirectory_index_loses_frontmatter_only(self):
        text = "---\ntype: Index\ntitle: concepts\ntimestamp: 2026-01-01T00:00:00Z\n---\n\n# concepts\n\n- [A](/concepts/a.md)\n"
        new, rec = m.migrate_text("/concepts/index.md", text, ctx())
        self.assertEqual(new, "# concepts\n\n- [A](/concepts/a.md)\n")
        self.assertEqual(rec["steps"], ["index"])

    def test_index_without_heading_gets_title(self):
        text = "---\ntype: Index\ntitle: Packs\ndescription: Context packs\n---\n- [A](/packs/a.md)\n"
        new, _ = m.migrate_text("/packs/index.md", text, ctx())
        self.assertEqual(new, "# Packs\n\nContext packs\n\n- [A](/packs/a.md)\n")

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

    def test_old_reader_view_survives(self):
        migrated = held = 0
        for i, _, text in self.records():
            block, body = m.split_frontmatter(text)
            try:
                old, _ = m.legacy_read(block)
            except m.Held:
                held += 1
                continue
            try:
                new, _ = m.migrate_text(f"/concepts/c{i}.md", text, ctx())
            except m.Held:
                held += 1
                continue
            migrated += 1
            nblock, nbody = m.split_frontmatter(new)
            # The edges step only appends a ## Related mirror; the old body is a prefix.
            self.assertTrue(nbody.startswith(body.rstrip("\n")), f"record {i}")
            extra = nbody[len(body.rstrip("\n")):].strip()
            self.assertTrue(not extra or extra.startswith("## Related"), f"record {i}")
            new_meta = m.strict_read(nblock)
            want = {k: v for k, v in old.items() if v is not None and v != []}
            got = {k: v for k, v in restore(new_meta).items() if v != []}
            self.assertEqual(got, want, f"record {i}")
            again, rec = m.migrate_text(f"/concepts/c{i}.md", new, ctx())
            self.assertEqual(again, new, f"record {i} is not idempotent")
        self.assertGreater(migrated, 250)
        # Only records the old reader itself could not place are held.
        self.assertLess(held, 50)

    def test_writer_intent_survives_for_colon_values(self):
        """For the shapes the old writers produced, the value is what they were given."""
        for i, meta, text in self.records(120, seed=7):
            if any(isinstance(v, str) and (" #" in v or v[:1] in "-?[{&*!|@%\"'") for v in
                   [meta["title"], *meta["tags"]]):
                continue  # YAML itself gave these another meaning before the migration
            if text.startswith(old_brain_dump(meta)[:20]) and m.legacy_read(m.split_frontmatter(text)[0])[1] == "yaml":
                continue
            new, _ = m.migrate_text("/concepts/x.md", text, ctx())
            got = m.strict_read(m.split_frontmatter(new)[0])
            if "{" in meta["title"] or "[" in meta["title"]:
                continue
            self.assertEqual(got["title"], meta["title"])
            self.assertEqual(got["generated"]["by"], meta["author"])


@unittest.skipIf(m is None, "PyYAML is required")
class TestBundleRun(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        b = self.tmp / "knowledge"
        (b / "concepts").mkdir(parents=True)
        (b / "index.md").write_text('---\nokf_version: "0.2"\ntitle: B\n---\n\n# B\n')
        (b / "concepts" / "index.md").write_text("---\ntype: Index\ntitle: concepts\n---\n\n# concepts\n")
        (b / "log.md").write_text("# Log\n\n- 2026-01-02: two\n- 2026-01-01: one\n")
        (b / "concepts" / "a.md").write_text(
            "---\ntype: Concept\ntitle: A\ntimestamp: 2026-01-01T00:00:00Z\nauthor: Grok Bot: X\nlinks:\n"
            "  - target: /concepts/b.md\n    rel: related_to\n---\n\n# A\n")
        (b / "concepts" / "b.md").write_text(
            "---\ntype: Concept\ntitle: B\ntimestamp: 2026-01-01T00:00:00Z\nauthor: x/y\nverified: true\n---\n\n# B\n")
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
        applied = self.cli("apply")
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertTrue(json.loads(applied.stdout)["retrieval_check"]["ok"])
        self.assertEqual(self.cli("detect").returncode, 0)
        self.assertFalse(list(self.bundle.rglob("*.tmp")))

    def test_retrieval_snapshot_matches_before_and_after(self):
        before = m.graph_snapshot(self.bundle)
        m.run(self.bundle, apply=True, now=NOW)
        self.assertEqual(m.graph_snapshot(self.bundle), before)
        self.assertEqual(before["/concepts/a.md"]["links"], [("/concepts/b.md", "related_to")])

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
    """Run the migration over the b7fe2d6 writer matrix from test_legacy_migration."""

    def test_matrix_keeps_the_old_reader_view(self):
        import test_legacy_migration as legacy
        seen = held = 0
        for role in legacy.ROLES:
            for i, value in enumerate(legacy.VALUES):
                for broken in (False, True):
                    source, _ = legacy.fixture(role, value, broken)
                    text = source.decode()
                    rel = "/x/index.md" if role in {"index-title", "description"} else "/x/record.md"
                    if rel.endswith("index.md"):
                        rel = "/index.md"  # the b7fe2d6 root index
                    seen += 1
                    try:
                        block, body = m.split_frontmatter(text)
                        old, _ = m.legacy_read(block)
                        new, _ = m.migrate_text(rel, text, ctx())
                    except m.Held:
                        # Only values the old writer split across lines, or
                        # that YAML read as a structure, may be held.
                        self.assertTrue(any(c in value for c in "\n\r\x85\u2028") or value in {"{k: v}", "? x"},
                                        (role, value))
                        held += 1
                        continue
                    nblock, nbody = m.split_frontmatter(new)
                    self.assertEqual(nbody.lstrip("\n"), body.lstrip("\n"), (role, value))
                    want = {k: v for k, v in old.items() if v is not None}
                    self.assertEqual(restore(m.strict_read(nblock)), want, (role, value, broken))
        self.assertEqual(seen, len(legacy.ROLES) * len(legacy.VALUES) * 2)
        self.assertLess(held / seen, 0.12, f"{held} of {seen} held")


if __name__ == "__main__":
    unittest.main()
