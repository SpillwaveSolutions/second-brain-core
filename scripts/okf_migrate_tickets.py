#!/usr/bin/env python3
"""Turn an ``okf_migrate.py`` report into a plugin ticket (planning-board #363).

The migration holds any file it cannot convert with proof. A checker agent
(Haiku in Claude Code, a low-cost model in Codex) reads the report, explains
what went wrong, and offers a ticket on the plugin's own repository, so the
maintainers can see which migrations people are attempting and where the tool
falls short.

Privacy is the contract here. A ticket carries counts and fixed category
names only: never a file path, a bundle path, a title, an author name, a hold
message, or any other value from the user's notes. ``draft`` shows exactly
what would be posted; ``file`` posts only with ``--yes``.

Usage::

    okf_migrate_tickets.py draft  --report plan.json [--repo owner/name]
    okf_migrate_tickets.py file   --report plan.json --repo owner/name [--yes]
    okf_migrate_tickets.py triage --repo owner/name

``triage`` reads the open migration tickets on a repository and adds up their
categories, so a checker can see which failures recur across users.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

LABEL = "okf-migration"
MARKER = "okf-migrate-report v1"
ROOT = Path(__file__).resolve().parents[1]

# (category, pattern). The first match wins. Patterns match the wording of
# okf_migrate.py's Held reasons and sbc_common's FrontmatterError messages;
# the category names are the only part that ever leaves the machine.
CATEGORIES = [
    ("missing-closing-fence", r"closing (---|fence)"),
    ("journal-exists", r"okf-migrate-journal"),
    ("list-boundary", r"field or list boundary"),
    ("ambiguous-writer-spelling", r"legacy writer spelling is ambiguous"),
    ("duplicate-key", r"duplicate (key|\w+ at line)"),
    ("unparsed-legacy-line", r"is not a key, list item or comment"),
    ("nested-list", r"empty or nested list item|nested deeper"),
    ("verified-undated", r"verified: true but"),
    ("index-extra-keys", r"index frontmatter has keys"),
    ("index-no-title", r"index has no heading"),
    ("log-extra-keys", r"log frontmatter has keys"),
    ("log-non-date-heading", r"log has a non-date section heading"),
    ("legacy-key-conflict", r"already holds a different value|would change$|exists and is not a mapping"),
    ("not-a-mapping", r"not a (YAML )?mapping"),
    ("readback-mismatch", r"does not read back"),
    ("empty-key-lost", r"empty key .* would be lost"),
    ("legacy-value-lost", r"legacy value for .* would be lost"),
    ("body-lines-change", r"body lines would change"),
    ("core-string-field", r"string spelling|must contain strings|ambiguous \w+ at line|Core string field|must be a list of strings"),
    ("unicode", r"Unicode|UnicodeDecodeError|surrogate"),
    ("invalid-yaml", r"invalid YAML|ScannerError|ParserError|ComposerError|ConstructorError"),
    ("unreadable-file", r"^OSError|PermissionError|FileNotFoundError"),
]

# Fields whose *name* is safe to name in a sub-category. Values never are.
SAFE_FIELDS = {"title", "tags", "links", "rel", "status", "type", "author", "timestamp", "description",
               "verified", "generated", "aliases"}


def category(reason: str) -> str:
    for name, pattern in CATEGORIES:
        if re.search(pattern, reason or ""):
            if name in ("ambiguous-writer-spelling", "core-string-field", "duplicate-key"):
                for field in re.findall(r"(?:spelling of|spelling in|duplicate key|duplicate|ambiguous) (\w+)", reason):
                    if field in SAFE_FIELDS:
                        return f"{name}:{field}"
            return name
    return "other"


def _plugin() -> tuple[str, str, str]:
    """(name, version, repo) from this plugin's own manifest."""
    for rel in (".claude-plugin/plugin.json", "plugin.json"):
        path = ROOT / rel
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            repo = str(data.get("repository") or "")
            m = re.search(r"github\.com/([\w.-]+/[\w.-]+?)(?:\.git)?/?$", repo)
            return str(data.get("name") or ROOT.name), str(data.get("version") or "?"), m.group(1) if m else ""
    return ROOT.name, "?", ""


def summarize(report: dict) -> dict:
    """Counts and categories only. Nothing here comes from a note's content."""
    holds = report.get("holds")
    cats: Counter = Counter()
    if isinstance(holds, list):
        cats.update(category(h.get("reason", "")) for h in holds if isinstance(h, dict))
    elif isinstance(report.get("hold_reasons"), dict):  # --summary report
        for reason, n in report["hold_reasons"].items():
            cats[category(reason)] += int(n)
    check = report.get("retrieval_check")
    if isinstance(check, dict):
        retrieval = "ok" if check.get("ok") else "failed"
    else:
        retrieval = "not-run"
    if report.get("error"):
        outcome = "error"
    elif report.get("rollback"):
        outcome = "rolled-back"
    elif report.get("applied"):
        outcome = "applied"
    else:
        outcome = "planned"
    error_kind = ""
    if report.get("error"):
        m = re.match(r"([A-Za-z]+Error|[A-Za-z]+Exception)\b", str(report["error"]))
        error_kind = m.group(1) if m else category(str(report["error"]))
    by_step = report.get("by_step") if isinstance(report.get("by_step"), dict) else {}
    unmapped = report.get("unmapped_authors")
    layout = report.get("layout_accepted")
    return {
        "files": int(report.get("files") or 0),
        "changed": int(report.get("changed") or 0),
        "held": int(report.get("held") or 0),
        "by_step": {str(k): int(v) for k, v in by_step.items() if re.fullmatch(r"[a-z]+", str(k))},
        "categories": dict(sorted(cats.items())),
        "unmapped_authors": len(unmapped) if isinstance(unmapped, (dict, list)) else int(unmapped or 0),
        "layout_accepted": len(layout) if isinstance(layout, list) else int(layout or 0),
        "writer": "brain" if report.get("writer") == "brain" else "default",
        "retrieval_check": retrieval,
        "outcome": outcome,
        "error_kind": error_kind,
    }


def fingerprint(plugin: str, summary: dict) -> str:
    """Same plugin, outcome and set of categories = same ticket."""
    key = json.dumps([plugin, summary["outcome"], summary["error_kind"], sorted(summary["categories"])])
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def draft(report: dict, repo: str = "") -> dict:
    name, version, own_repo = _plugin()
    s = summarize(report)
    fp = fingerprint(name, s)
    if not s["held"] and s["outcome"] in ("planned", "applied") and s["retrieval_check"] != "failed":
        return {"needed": False, "fingerprint": fp, "summary": s}
    top = ", ".join(f"{k} ({v})" for k, v in sorted(s["categories"].items(), key=lambda kv: -kv[1])[:3])
    what = top or s["error_kind"] or s["outcome"]
    title = f"OKF migration {s['outcome']}: {what}"[:120]
    cats = ",".join(f"{k}={v}" for k, v in s["categories"].items()) or "none"
    steps = ",".join(f"{k}={v}" for k, v in s["by_step"].items()) or "none"
    body = "\n".join([
        "## Summary",
        f"A user ran the OKF v0.3 migration from {name} {version}. It ended `{s['outcome']}` "
        f"with {s['held']} of {s['files']} files held. This ticket was drafted by the migration "
        "checker and holds counts and category names only, no paths or note content.",
        "",
        "## What I need from you",
        "Decide whether the categories below need a migration fix, a docs note, or nothing.",
        "",
        "## What happens next",
        "Repeat reports with the same fingerprint add a comment here instead of a new ticket.",
        "",
        "## For the worker",
        "```",
        MARKER,
        f"fingerprint: {fp}",
        f"plugin: {name}",
        f"plugin_version: {version}",
        f"writer: {s['writer']}",
        f"outcome: {s['outcome']}",
        f"error_kind: {s['error_kind'] or 'none'}",
        f"retrieval_check: {s['retrieval_check']}",
        f"files: {s['files']}",
        f"changed: {s['changed']}",
        f"held: {s['held']}",
        f"categories: {cats}",
        f"by_step: {steps}",
        f"unmapped_authors: {s['unmapped_authors']}",
        f"layout_accepted: {s['layout_accepted']}",
        "```",
        "",
        "Category meanings are in docs/MIGRATION.md under \"Hold categories\". To reproduce, build a "
        "fixture that triggers the category; never ask the user for their files.",
    ])
    return {"needed": True, "repo": repo or own_repo, "title": title, "body": body,
            "labels": [LABEL], "fingerprint": fp, "summary": s}


def _gh(args: list[str], payload: dict | None = None) -> object:
    cmd = ["gh", "api", *args]
    if payload is not None:
        cmd += ["--input", "-"]
    out = subprocess.run(cmd, input=json.dumps(payload) if payload is not None else None,
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out) if out.strip() else None


def _open_tickets(repo: str) -> list[dict]:
    tickets, page = [], 1
    while True:
        batch = _gh(["-X", "GET", f"repos/{repo}/issues", "-f", f"labels={LABEL}", "-f", "state=open",
                     "-f", "per_page=100", "-f", f"page={page}"])
        if not isinstance(batch, list) or not batch:
            return tickets
        tickets += [t for t in batch if "pull_request" not in t]
        if len(batch) < 100:
            return tickets
        page += 1


def parse_block(body: str) -> dict | None:
    if MARKER not in (body or ""):
        return None
    block = body.split(MARKER, 1)[1].split("```", 1)[0]
    fields = dict(re.findall(r"^([a-z_]+): (.*)$", block, re.M))
    cats = {}
    for part in fields.get("categories", "").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            cats[k] = int(v) if v.isdigit() else 0
    fields["categories"] = cats
    return fields


def file_ticket(report: dict, repo: str, yes: bool) -> dict:
    d = draft(report, repo)
    if not d["needed"]:
        return {"action": "none", "reason": "nothing held and the run did not fail", "fingerprint": d["fingerprint"]}
    if not d["repo"]:
        return {"action": "none", "reason": "no repository: pass --repo owner/name"}
    existing = next((t for t in _open_tickets(d["repo"])
                     if (parse_block(t.get("body") or "") or {}).get("fingerprint") == d["fingerprint"]), None)
    if existing:
        s = d["summary"]
        comment = (f"Seen again: `{s['outcome']}`, {s['held']} of {s['files']} files held, "
                   f"writer `{s['writer']}`, retrieval check `{s['retrieval_check']}`.")
        if not yes:
            return {"action": "would-comment", "url": existing.get("html_url"), "comment": comment}
        made = _gh([f"repos/{d['repo']}/issues/{existing['number']}/comments"], {"body": comment})
        return {"action": "commented", "url": (made or {}).get("html_url", existing.get("html_url"))}
    if not yes:
        return {"action": "would-create", "repo": d["repo"], "title": d["title"], "body": d["body"],
                "labels": d["labels"]}
    made = _gh([f"repos/{d['repo']}/issues"], {"title": d["title"], "body": d["body"], "labels": d["labels"]})
    return {"action": "created", "url": (made or {}).get("html_url")}


def triage(repo: str) -> dict:
    cats, outcomes, versions, writers = Counter(), Counter(), Counter(), Counter()
    tickets = []
    for t in _open_tickets(repo):
        block = parse_block(t.get("body") or "")
        if not block:
            continue
        repeats = 1 + int(t.get("comments") or 0)
        for k, v in block["categories"].items():
            cats[k] += repeats
        outcomes[block.get("outcome", "?")] += repeats
        versions[block.get("plugin_version", "?")] += repeats
        writers[block.get("writer", "?")] += repeats
        tickets.append({"number": t.get("number"), "title": t.get("title"), "reports": repeats,
                        "fingerprint": block.get("fingerprint")})
    return {"repo": repo, "tickets": tickets, "categories": dict(cats.most_common()),
            "outcomes": dict(outcomes), "plugin_versions": dict(versions), "writers": dict(writers)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("draft", "file", "triage"):
        p = sub.add_parser(name)
        p.add_argument("--repo", default="")
        if name != "triage":
            p.add_argument("--report", required=True, help="okf_migrate.py JSON report (file or - for stdin)")
        if name == "file":
            p.add_argument("--yes", action="store_true", help="post; without it, show what would be posted")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "triage":
            repo = args.repo or _plugin()[2]
            print(json.dumps(triage(repo), indent=2))
            return 0
        text = sys.stdin.read() if args.report == "-" else Path(args.report).read_text(encoding="utf-8")
        report = json.loads(text)
        if args.cmd == "draft":
            print(json.dumps(draft(report, args.repo), indent=2))
        else:
            print(json.dumps(file_ticket(report, args.repo, args.yes), indent=2))
        return 0
    except subprocess.CalledProcessError as exc:
        print(json.dumps({"error": "gh api failed", "detail": (exc.stderr or "").strip()[:200]}))
        return 2
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
