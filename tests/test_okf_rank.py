"""Derived-signal ranking for packs (#370). Off by default; OKF_RANK=derived turns it on."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import okf_rank as r  # noqa: E402
import sbc_common as sbc  # noqa: E402

NOW = datetime(2026, 12, 7, tzinfo=timezone.utc)


def node(**meta):
    return {"meta": meta, "body": ""}


class TestSignals(unittest.TestCase):
    def test_freshness_and_confidence(self):
        self.assertTrue(r.is_fresh({}, NOW))
        self.assertTrue(r.is_fresh({"stale_after": "2027-01-01"}, NOW))
        self.assertFalse(r.is_fresh({"stale_after": "2026-01-01"}, NOW))
        self.assertFalse(r.is_fresh({"stale_after": "soon"}, NOW))
        self.assertEqual(r.confidence({"confidence": "high"}), 0.9)
        self.assertEqual(r.confidence({"confidence": 0.4}), 0.4)
        self.assertEqual(r.confidence({"confidence": True}), 0.0)

    def test_order_tier_then_fresh_then_support_then_contra_then_confidence(self):
        sig = lambda tier="unverified", fresh=True, support=0, contra=0, conf=0.0: {  # noqa: E731
            "tier": tier, "fresh": fresh, "support": support, "contra": contra, "confidence": conf}
        ranked = sorted(
            [("conf", sig(conf=0.9)), ("contra", sig(contra=2)), ("support", sig(support=3)),
             ("stale", sig(tier="human-reviewed", fresh=False)), ("human", sig(tier="human-reviewed")),
             ("machine", sig(tier="machine-confirmed"))],
            key=lambda x: r.rank_key(x[1]))
        self.assertEqual([n for n, _ in ranked], ["human", "stale", "machine", "support", "conf", "contra"])


class TestPack(unittest.TestCase):
    def concepts(self):
        reviewed = {"generated": {"by": "a/b", "at": "2026-01-01T00:00:00Z"},
                    "verified": [{"by": "human:x", "at": "2026-01-02T00:00:00Z"}]}
        return {
            "/root.md": node(links=[{"target": f"/n{i}.md", "rel": "related_to"} for i in range(4)]),
            "/n0.md": node(confidence="high"),
            "/n1.md": node(stale_after="not a date"),
            "/n2.md": node(**reviewed),
            "/n3.md": node(),
            "/e.md": node(links=[{"target": "/n3.md", "rel": "supports"}]),
        }

    def test_default_is_encounter_order_and_derived_reorders_within_the_bound(self):
        concepts = self.concepts()
        self.assertEqual(sbc.pack_paths("/root.md", concepts, 1, 3), ["/root.md", "/n0.md", "/n1.md"])
        signals = sbc.rank_signals(concepts)
        ranked = sbc.pack_paths("/root.md", concepts, 1, 3, signals)
        self.assertEqual(ranked, ["/root.md", "/n2.md", "/n3.md"])  # reviewed, then supported
        self.assertEqual(len(sbc.pack_paths("/root.md", concepts, 1, 20, signals)), 5)  # same bound, same set

    def test_flag(self):
        old = os.environ.pop("OKF_RANK", None)
        try:
            self.assertFalse(r.enabled())
            os.environ["OKF_RANK"] = "derived"
            self.assertTrue(r.enabled())
        finally:
            os.environ.pop("OKF_RANK", None)
            if old is not None:
                os.environ["OKF_RANK"] = old


if __name__ == "__main__":
    unittest.main()
