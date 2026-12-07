"""Typed edges mirrored as body links, and the target/to transition (#369)."""

from __future__ import annotations

import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import okf_edges as e  # noqa: E402
import sbc_common as sbc  # noqa: E402

try:
    import okf_migrate as m
except ImportError:  # PyYAML missing
    m = None

NOW = "2026-12-07T00:00:00Z"


def okf_only_edges(bundle: Path) -> dict[str, set[str]]:
    """What an OKF-only reader sees: body links, never frontmatter links."""
    out = {}
    for path in sorted(bundle.rglob("*.md")):
        rel = "/" + path.relative_to(bundle).as_posix()
        _, body = sbc.parse_frontmatter(path.read_text(encoding="utf-8"))
        out[rel] = e.body_link_targets(body, rel)
    return out


def typed_edges(bundle: Path) -> dict[str, set[str]]:
    out = {}
    for path in sorted(bundle.rglob("*.md")):
        rel = "/" + path.relative_to(bundle).as_posix()
        meta, _ = sbc.parse_frontmatter(path.read_text(encoding="utf-8"))
        out[rel] = {t for t in (e.edge_target(l) for l in meta.get("links") or []) if e.in_bundle(t)}
    return out


class TestEdgeModule(unittest.TestCase):
    def test_edge_target_reads_every_key(self):
        self.assertEqual(e.edge_target({"target": "/a.md"}), "/a.md")
        self.assertEqual(e.edge_target({"to": "/a.md"}), "/a.md")
        self.assertEqual(e.edge_target({"href": "/a.md"}), "/a.md")
        self.assertEqual(e.edge_target("/a.md"), "/a.md")
        self.assertIsNone(e.edge_target({"rel": "x"}))

    def test_transition_sets_both_keys_and_keeps_order(self):
        self.assertEqual(
            list(e.transition_link({"target": "/a.md", "rel": "r"}).items()),
            [("target", "/a.md"), ("to", "/a.md"), ("rel", "r")],
        )
        self.assertEqual(e.transition_link({"to": "/a.md", "rel": "r"}), {"target": "/a.md", "to": "/a.md", "rel": "r"})
        done = {"target": "/a.md", "to": "/a.md", "rel": "r"}
        self.assertIs(e.transition_link(done), done)
        with self.assertRaises(e.EdgeConflict):
            e.transition_link({"target": "/a.md", "to": "/b.md"})

    def test_body_links_absolute_relative_and_encoded(self):
        body = "[a](/x/a.md) [b](../y/b%20c.md) [c](d.md#top) [w](https://e.com/z.md) [i](img.png)"
        self.assertEqual(e.body_link_targets(body, "/x/sub/n.md"), {"/x/a.md", "/x/y/b c.md", "/x/sub/d.md"})

    def test_mirror_encodes_spaces_and_skips_linked(self):
        links = [{"target": "/a b.md", "rel": "documents"}, {"target": "/c.md", "rel": "r"}, {"target": "https://x"}]
        body, added = e.mirror_body("# T\n\nSee [c](/c.md).\n", links)
        self.assertEqual(added, ["## Related", "- documents: [a b](/a%20b.md)"])
        self.assertTrue(body.endswith("## Related\n\n- documents: [a b](/a%20b.md)\n"))
        self.assertEqual(e.mirror_body(body, links), (body, []))

    def test_mirror_appends_to_existing_related_section(self):
        body = "# T\n\n## Related\n\n- [x](/x.md)\n\n## Notes\n\nn\n"
        new, added = e.mirror_body(body, [{"target": "/y.md", "rel": "r"}])
        self.assertEqual(added, ["- r: [y](/y.md)"])
        self.assertEqual(new, "# T\n\n## Related\n\n- [x](/x.md)\n- r: [y](/y.md)\n\n## Notes\n\nn\n")


    def test_strip_mirror_keeps_hand_written_lines(self):
        links = [{"target": "/a.md", "rel": "r"}]
        body, _ = e.mirror_body("# T\n\ntext\n", links)
        self.assertEqual(e.strip_mirror(body, links), "# T\n\ntext\n")
        mixed = "# T\n\n## Related\n\n- [x](/x.md)\n- r: [a](/a.md)\n\n## Notes\n\nn\n"
        self.assertEqual(e.strip_mirror(mixed, links), "# T\n\n## Related\n\n- [x](/x.md)\n\n## Notes\n\nn\n")


class TestWriterAndReaders(unittest.TestCase):
    def test_write_mirrors_edges_and_resave_is_a_no_op(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "knowledge"
            env = {"SECOND_BRAIN_IDENTITY": "claude-code/test", "PATH": "/usr/bin:/bin"}
            cmd = [sys.executable, str(ROOT / "scripts" / "sbc_common.py"), "write", "--bundle", str(bundle),
                   "--type", "Concept", "--title", "Edge Demo", "--link", "related_to:/concepts/other note.md",
                   "--no-event"]
            subprocess.run(cmd, check=True, capture_output=True, env=env, cwd=tmp)
            path = bundle / "concepts" / "edge-demo.md"
            first = path.read_text(encoding="utf-8")
            meta, body = sbc.parse_frontmatter(first)
            self.assertEqual(meta["links"], [{"target": "/concepts/other note.md", "to": "/concepts/other note.md",
                                              "rel": "related_to"}])
            self.assertIn("- related_to: [other note](/concepts/other%20note.md)", body)
            subprocess.run(cmd, check=True, capture_output=True, env=env, cwd=tmp)
            self.assertEqual(path.read_text(encoding="utf-8"), first)

    def test_pack_reads_target_to_and_relative_body_links(self):
        concepts = {
            "/a.md": {"meta": {"links": [{"to": "/b.md", "rel": "r"}]}, "body": "[c](sub/c.md)"},
            "/b.md": {"meta": {"links": [{"target": "/d.md"}]}, "body": ""},
            "/sub/c.md": {"meta": {}, "body": ""},
            "/d.md": {"meta": {}, "body": ""},
        }
        self.assertEqual(sorted(sbc.pack_paths("/a.md", concepts, 2, 20)), ["/a.md", "/b.md", "/d.md", "/sub/c.md"])


@unittest.skipIf(m is None, "PyYAML is required")
class TestMigrationMirrorsEveryEdge(unittest.TestCase):
    def build(self, bundle: Path, n=120, seed=369):
        rng = random.Random(seed)
        names = [f"/concepts/n{i}.md" for i in range(n)] + ["/decisions/with space.md"]
        for rel in names:
            path = bundle / rel.lstrip("/")
            path.parent.mkdir(parents=True, exist_ok=True)
            links = []
            for _ in range(rng.randint(0, 4)):
                key = rng.choice(["target", "target", "to"])
                links.append({key: rng.choice(names), "rel": rng.choice(["related_to", "documents", "depends_on"])})
            if rng.random() < 0.2:
                links.append({"target": "https://example.com/x", "rel": "cites"})
            lines = ["---", "type: Concept", f"title: Node {rel}", "timestamp: \"2026-01-01T00:00:00Z\"",
                     "author: grok-bot/demo"]
            if links:
                lines.append("links:")
                for link in links:
                    k, v = next(iter(link.items()))
                    lines += [f"  - {k}: {v}", f"    rel: {link['rel']}"]
            lines.append("---")
            body = f"\n# Node\n\nText.\n"
            if links and rng.random() < 0.3:
                first = e.edge_target(links[0])
                if e.in_bundle(first):
                    body += f"\nAlready linked: [x]({e.encode_target(first)}).\n"
            path.write_text("\n".join(lines) + body, encoding="utf-8")

    def test_every_in_bundle_edge_reachable_by_body_links_after_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp)
            self.build(bundle)
            before = m.retrieval_view(bundle, legacy=True)
            report = m.run(bundle, apply=True, now=NOW)
            self.assertEqual(report["held"], 0, report["holds"][:3])
            self.assertTrue(report["retrieval_check"]["ok"], report["retrieval_check"])
            self.assertEqual(m.retrieval_view(bundle, legacy=False)["concepts"], before["concepts"])
            okf = okf_only_edges(bundle)
            for rel, wanted in typed_edges(bundle).items():
                self.assertLessEqual(wanted, okf[rel], rel)
            # Old readers (target) and new readers (to) see the same edges.
            for path in bundle.rglob("*.md"):
                meta, _ = sbc.parse_frontmatter(path.read_text(encoding="utf-8"))
                for link in meta.get("links") or []:
                    self.assertEqual(link.get("target"), link.get("to"))
            again = m.run(bundle, apply=True, now=NOW)
            self.assertEqual(again["changed"], 0)

    def test_conflicting_target_and_to_is_held(self):
        text = ("---\ntype: Concept\ntitle: T\nlinks:\n  - target: /a.md\n    to: /b.md\n    rel: r\n---\n\n# T\n")
        with self.assertRaises(m.Held):
            m.migrate_text("/c.md", text, {"steps": set(m.STEPS), "actor_map": {}, "now": NOW,
                                           "unmapped": __import__("collections").Counter(),
                                           "layout_accepted": []})


if __name__ == "__main__":
    unittest.main()
