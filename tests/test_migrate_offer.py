#!/usr/bin/env python3
"""Startup migration offer, checker agents and ticket drafts (#363).

Every fixture is synthetic. External tools (gh, codex) are replaced by fake
executables on PATH that record their arguments.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

try:
    import yaml  # noqa: F401
    import okf_migrate_tickets as t
except ImportError:  # pragma: no cover
    yaml = None
    t = None

MIGRATE = ROOT / "scripts" / "okf_migrate.py"
HOOK = ROOT / "scripts" / "sbc-hook-migrate-offer.sh"
CODEX = ROOT / "scripts" / "okf-migrate-check-codex.sh"
SECRET = "Zanzibar-Private-7731"  # stands in for anything from a user's notes

ROOT_INDEX = '---\ntype: Index\ntitle: "Brain"\nokf_version: "0.3"\n---\n\n# Brain\n'
CURRENT = ('---\ntype: Concept\ntitle: "Current"\ndescription: "d"\n'
           'generated:\n  by: "claude-code/x"\n  at: "2026-12-01T00:00:00Z"\n---\n\nBody.\n')
LEGACY = ('---\ntype: Concept\ntitle: "Old {n}"\ntimestamp: "2026-01-0{n}T00:00:00Z"\n'
          'author: "someone"\nverified: true\n---\n\nBody.\n')


def make_bundle(root: Path, legacy: int) -> Path:
    bundle = root / "knowledge"
    (bundle / "concepts").mkdir(parents=True)
    (bundle / "index.md").write_text(ROOT_INDEX)
    (bundle / "concepts" / "current.md").write_text(CURRENT)
    for n in range(1, legacy + 1):
        (bundle / "concepts" / f"old-{n}.md").write_text(LEGACY.format(n=n))
    return bundle


def run_hook(cwd: Path, env_extra=None, stdin=None):
    env = {k: v for k, v in os.environ.items() if k not in ("SECOND_BRAIN_ROOT", "SBC_MIGRATE_OFFER")}
    env.update(env_extra or {})
    payload = stdin if stdin is not None else json.dumps({"cwd": str(cwd), "hook_event_name": "SessionStart"})
    return subprocess.run(["bash", str(HOOK)], input=payload, capture_output=True, text=True,
                          cwd=str(cwd), env=env, timeout=60)


@unittest.skipIf(yaml is None, "PyYAML is required")
class TestQuickDetect(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_quick_stops_at_the_first_file(self):
        bundle = make_bundle(self.tmp, 3)
        full = subprocess.run([sys.executable, str(MIGRATE), "detect", "--bundle", str(bundle)],
                              capture_output=True, text=True)
        quick = subprocess.run([sys.executable, str(MIGRATE), "detect", "--quick", "--bundle", str(bundle)],
                               capture_output=True, text=True)
        self.assertEqual(full.returncode, 10)
        self.assertEqual(quick.returncode, 10)
        self.assertEqual(json.loads(full.stdout)["files"], 3)
        out = json.loads(quick.stdout)
        self.assertEqual(out["files"], 1)
        self.assertTrue(out["quick"] and out["needs_migration"])

    def test_quick_never_writes(self):
        bundle = make_bundle(self.tmp, 2)
        before = {p: p.read_bytes() for p in bundle.rglob("*.md")}
        subprocess.run([sys.executable, str(MIGRATE), "detect", "--quick", "--bundle", str(bundle)],
                       capture_output=True, text=True)
        self.assertEqual(before, {p: p.read_bytes() for p in bundle.rglob("*.md")})

    def test_current_bundle_is_clean(self):
        bundle = make_bundle(self.tmp, 0)
        r = subprocess.run([sys.executable, str(MIGRATE), "detect", "--quick", "--bundle", str(bundle)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_report_names_the_writer(self):
        bundle = make_bundle(self.tmp, 1)
        r = subprocess.run([sys.executable, str(MIGRATE), "plan", "--writer", "brain", "--bundle", str(bundle)],
                           capture_output=True, text=True)
        self.assertEqual(json.loads(r.stdout)["writer"], "brain")


@unittest.skipIf(yaml is None, "PyYAML is required")
class TestStartupHook(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_offers_on_a_legacy_bundle(self):
        make_bundle(self.tmp, 2)
        r = run_hook(self.tmp)
        self.assertEqual(r.returncode, 0)
        out = json.loads(r.stdout)["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "SessionStart")
        self.assertIn("/sbc-migrate", out["additionalContext"])
        self.assertIn("consent", out["additionalContext"])

    def test_silent_when_current(self):
        make_bundle(self.tmp, 0)
        r = run_hook(self.tmp)
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_silent_outside_a_bundle(self):
        r = run_hook(self.tmp)
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_silent_with_bad_stdin(self):
        make_bundle(self.tmp, 0)
        r = run_hook(self.tmp, stdin="not json")
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_off_switch(self):
        make_bundle(self.tmp, 2)
        r = run_hook(self.tmp, {"SBC_MIGRATE_OFFER": "0"})
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_snooze_until_a_date(self):
        bundle = make_bundle(self.tmp, 2)
        (bundle / ".okf-migrate-snooze").write_text("2999-01-01\n")
        self.assertEqual(run_hook(self.tmp).stdout, "")
        (bundle / ".okf-migrate-snooze").write_text("2000-01-01\n")
        self.assertIn("/sbc-migrate", run_hook(self.tmp).stdout)

    def test_second_brain_root_wins(self):
        other = self.tmp / "elsewhere"
        other.mkdir()
        make_bundle(other, 1)
        r = run_hook(self.tmp, {"SECOND_BRAIN_ROOT": str(other / "knowledge")})
        self.assertIn("/sbc-migrate", r.stdout)

    def test_interrupted_run_is_reported(self):
        bundle = make_bundle(self.tmp, 0)
        (bundle / ".okf-migrate-journal").mkdir()
        r = run_hook(self.tmp)
        self.assertIn("recover", json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"])

    def test_registered_for_claude_and_codex(self):
        for name in ("hooks.json", "codex-hooks.json"):
            data = json.loads((ROOT / "hooks" / name).read_text())
            cmds = [h["command"] for e in data["hooks"]["SessionStart"] for h in e["hooks"]]
            self.assertTrue(any("sbc-hook-migrate-offer.sh" in c for c in cmds), name)


def report(**kw):
    base = {
        "bundle": f"/home/{SECRET}/knowledge", "applied": False, "files": 10, "changed": 6, "held": 3,
        "by_step": {"trust": 6, "yaml": 2}, "writer": "default",
        "unmapped_authors": {SECRET: 4}, "layout_accepted": [f"/{SECRET}.md"],
        "changes": [{"path": f"/notes/{SECRET}.md"}],
        "holds": [
            {"path": f"/a/{SECRET}.md", "reason": "legacy writer spelling is ambiguous: ambiguous legacy spelling of title at line 2"},
            {"path": f"/b/{SECRET}.md", "reason": "duplicate key rel at line 9"},
            {"path": f"/c/{SECRET}.md", "reason": f"log has a non-date section heading: ## {SECRET}"},
        ],
    }
    base.update(kw)
    return base


@unittest.skipIf(t is None, "PyYAML is required")
class TestTicketDrafts(unittest.TestCase):
    def test_categories(self):
        cases = {
            "frontmatter is missing its closing --- line": "missing-closing-fence",
            "legacy writer spelling is ambiguous: ambiguous legacy field or list boundary at line 4": "list-boundary",
            "legacy writer spelling is ambiguous: ambiguous legacy spelling of title at line 2": "ambiguous-writer-spelling:title",
            f"duplicate key {SECRET} at line 3": "duplicate-key",
            "duplicate key rel at line 3": "duplicate-key:rel",
            "verified: true but the timestamp is not a valid date, so the event cannot be dated": "verified-undated",
            f"body lines would change: '{SECRET}'": "body-lines-change",
            "ScannerError: mapping values are not allowed here": "invalid-yaml",
            f"something new about {SECRET}": "other",
        }
        for reason, want in cases.items():
            self.assertEqual(t.category(reason), want, reason)

    def test_draft_never_carries_user_values(self):
        d = t.draft(report(error=f"ValueError: {SECRET}", rollback={"restored": [SECRET]}))
        self.assertTrue(d["needed"])
        self.assertNotIn(SECRET, json.dumps(d))
        self.assertEqual(d["summary"]["outcome"], "error")
        self.assertEqual(d["summary"]["error_kind"], "ValueError")
        self.assertEqual(d["summary"]["unmapped_authors"], 1)

    def test_summary_report_is_accepted(self):
        r = report()
        r.pop("holds")
        r["hold_reasons"] = {"duplicate key rel at line N": 5, f"{SECRET} oddity": 1}
        d = t.draft(r)
        self.assertEqual(d["summary"]["categories"], {"duplicate-key:rel": 5, "other": 1})
        self.assertNotIn(SECRET, json.dumps(d))

    def test_fingerprint_ignores_counts(self):
        a = t.draft(report())
        b = t.draft(report(files=999, held=1, holds=report()["holds"][:1] * 7 + report()["holds"][1:]))
        self.assertEqual(a["fingerprint"], b["fingerprint"])
        c = t.draft(report(holds=report()["holds"][:1]))
        self.assertNotEqual(a["fingerprint"], c["fingerprint"])

    def test_clean_run_needs_no_ticket(self):
        d = t.draft(report(held=0, holds=[], applied=True, retrieval_check={"ok": True}))
        self.assertFalse(d["needed"])

    def test_failed_retrieval_needs_a_ticket(self):
        d = t.draft(report(held=0, holds=[], retrieval_check={"ok": False}, rollback={"restored": []}))
        self.assertTrue(d["needed"])
        self.assertEqual(d["summary"]["retrieval_check"], "failed")

    def test_block_round_trips(self):
        d = t.draft(report())
        block = t.parse_block(d["body"])
        self.assertEqual(block["fingerprint"], d["fingerprint"])
        self.assertEqual(block["categories"], d["summary"]["categories"])


FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
log = os.environ["FAKE_LOG"]
args = sys.argv[1:]
data = sys.stdin.read() if "--input" in args else ""
with open(log, "a") as fh:
    fh.write(json.dumps({"args": args, "input": data}) + "\n")
if "-X" in args and "GET" in args:
    page = [a for a in args if a.startswith("page=")]
    print(os.environ.get("FAKE_ISSUES", "[]") if page == ["page=1"] else "[]")
else:
    print(json.dumps({"html_url": "https://example.invalid/issue/1"}))
'''


@unittest.skipIf(t is None, "PyYAML is required")
class TestFiling(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        self.log = self.tmp / "gh.log"
        self.rep = self.tmp / "r.json"
        self.rep.write_text(json.dumps(report()))
        self.env = dict(os.environ, PATH=f"{self.tmp / 'bin'}:{os.environ['PATH']}", FAKE_LOG=str(self.log))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def cli(self, *args, issues="[]"):
        env = dict(self.env, FAKE_ISSUES=issues)
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "okf_migrate_tickets.py"), *args],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def calls(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_without_yes_nothing_is_posted(self):
        out = self.cli("file", "--report", str(self.rep), "--repo", "o/r")
        self.assertEqual(out["action"], "would-create")
        self.assertTrue(all("GET" in c["args"] for c in self.calls()))

    def test_yes_creates_with_label(self):
        out = self.cli("file", "--report", str(self.rep), "--repo", "o/r", "--yes")
        self.assertEqual(out["action"], "created")
        post = [c for c in self.calls() if "GET" not in c["args"]]
        self.assertEqual(post[0]["args"][:2], ["api", "repos/o/r/issues"])
        body = json.loads(post[0]["input"])
        self.assertEqual(body["labels"], ["okf-migration"])
        self.assertNotIn(SECRET, post[0]["input"])

    def test_matching_ticket_gets_a_comment(self):
        d = t.draft(report())
        issues = json.dumps([{"number": 7, "body": d["body"], "html_url": "u7", "comments": 0}])
        out = self.cli("file", "--report", str(self.rep), "--repo", "o/r", "--yes", issues=issues)
        self.assertEqual(out["action"], "commented")
        post = [c for c in self.calls() if "GET" not in c["args"]]
        self.assertEqual(post[0]["args"][1], "repos/o/r/issues/7/comments")
        self.assertNotIn(SECRET, post[0]["input"])

    def test_triage_adds_up_reports(self):
        d1 = t.draft(report())
        d2 = t.draft(report(holds=report()["holds"][1:2]))
        issues = json.dumps([
            {"number": 1, "title": "a", "body": d1["body"], "comments": 2},
            {"number": 2, "title": "b", "body": d2["body"], "comments": 0},
            {"number": 3, "title": "pr", "body": d2["body"], "pull_request": {}},
            {"number": 4, "title": "unrelated", "body": "hello"},
        ])
        out = self.cli("triage", "--repo", "o/r", issues=issues)
        self.assertEqual([x["number"] for x in out["tickets"]], [1, 2])
        self.assertEqual(out["categories"]["duplicate-key:rel"], 3 + 1)


FAKE_CODEX = r'''#!/usr/bin/env bash
printf '%s\n' "$@" > "$FAKE_ARGS"
cat > "$FAKE_PROMPT"
out=""
while [[ $# -gt 0 ]]; do
  if [[ "$1" == "--output-last-message" ]]; then out="$2"; fi
  shift
done
echo "Outcome: planned" > "$out"
'''


class TestCodexChecker(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        fake = self.tmp / "codex"
        fake.write_text(FAKE_CODEX)
        fake.chmod(0o755)
        (self.tmp / "knowledge").mkdir()
        self.rep = self.tmp / "plan.json"
        self.rep.write_text("{}")
        self.env = dict(os.environ, CODEX_BIN=str(fake), FAKE_ARGS=str(self.tmp / "args"),
                        FAKE_PROMPT=str(self.tmp / "prompt"))
        self.env.pop("SBC_CODEX_CHECK_MODEL", None)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_runs_low_cost_model_read_only(self):
        r = subprocess.run(["bash", str(CODEX), "check", str(self.rep), str(self.tmp / "knowledge")],
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        args = (self.tmp / "args").read_text().split("\n")
        self.assertIn("gpt-5.1-codex-mini", args)
        self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
        prompt = (self.tmp / "prompt").read_text()
        self.assertTrue(prompt.lstrip().startswith("# OKF migration checker"))
        self.assertNotIn("model: haiku", prompt)
        self.assertIn("Mode: check.", prompt)
        self.assertEqual((self.tmp / "plan.check.md").read_text().strip(), "Outcome: planned")

    def test_model_override_and_triage(self):
        env = dict(self.env, SBC_CODEX_CHECK_MODEL="cheap-model")
        r = subprocess.run(["bash", str(CODEX), "triage", "o/r"], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("cheap-model", (self.tmp / "args").read_text())
        self.assertIn("REPO=o/r", (self.tmp / "prompt").read_text())

    def test_rejects_bad_repo(self):
        r = subprocess.run(["bash", str(CODEX), "triage", "o/r; rm -rf /"], capture_output=True, text=True,
                           env=self.env)
        self.assertEqual(r.returncode, 2)


class TestPackaging(unittest.TestCase):
    def test_haiku_agent(self):
        text = (ROOT / "agents" / "okf-migration-checker.md").read_text()
        self.assertIn("\nmodel: haiku\n", text)
        self.assertIn("never run\n`okf_migrate_tickets.py file`", text)

    def test_skill_and_command(self):
        self.assertTrue((ROOT / "skills" / "sbc-migrate" / "SKILL.md").is_file())
        self.assertIn("sbc-migrate", (ROOT / "commands" / "sbc-migrate.md").read_text())


if __name__ == "__main__":
    unittest.main()
