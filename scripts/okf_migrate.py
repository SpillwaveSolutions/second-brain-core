#!/usr/bin/env python3
"""One-pass OKF v0.2 to v0.3 bundle migration (planning-board #363, #364, #365, #369).

Walks a bundle recursively and converts every legacy file in one pass:

* ``yaml``  (#363) re-emits frontmatter that a strict YAML reader rejects or
  misreads, using the YAML-safe writer in ``okf_v03.py``.
* ``index`` (#364) removes frontmatter from ``index.md`` below the bundle root.
* ``log``   (#364) gives ``log.md`` no frontmatter and ``## YYYY-MM-DD``
  headings, newest first.
* ``trust`` (#365) moves ``timestamp``, ``author`` and boolean
  ``generated``/``verified`` to OKF v0.3 ``generated: {by, at}`` and
  ``verified: [{by, at}]``.
* ``edges`` (#369) writes each ``links`` entry with both ``target`` and
  ``to`` for one release, and adds a plain body link under ``## Related``
  for every in-bundle edge the body does not link yet. Existing text is
  never changed; only lines are added.

No step waits on a person. Every rewritten file passes two automatic checks
before it is written:

1. The new frontmatter reads back, under the strict OKF reader, exactly as
   the mapping the migration meant to write.
2. No data is lost. Every legacy key and value still appears unchanged in the
   new mapping, or verbatim under ``x-sbc-legacy``. Body lines are compared
   as a multiset.

A file that fails either check is held, unchanged, and listed in the report
so a checker can open a ticket. The migration never invents a ``human:``
verification. A legacy ``verified: true`` is carried forward as a current
event by ``okf-migrate/0.3``, which readers report as machine-confirmed.

The old readers define what a legacy value means. They tried YAML first and
fell back to a line parser when YAML failed (``Grok Bot: X`` authors). The
migration reads each legacy file the same way, so retrieval sees the same
values before and after.

Usage::

    okf_migrate.py detect --bundle knowledge          # exit 10 when migration is needed
    okf_migrate.py plan   --bundle knowledge          # dry run, JSON report
    okf_migrate.py apply  --bundle knowledge [--actor-map actors.json]
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - reported by main()
    yaml = None

sys.path.insert(0, str(Path(__file__).resolve().parent))
from okf_v03 import dump_frontmatter  # noqa: E402
from okf_edges import EdgeConflict, edge_target, mirror_body, same_edges, transition_links  # noqa: E402
from okf_lifecycle import RECORD_KEY, REVIEW_KEY, map_status  # noqa: E402

MIGRATION_ACTOR = "okf-migrate/0.3"
LEGACY_KEY = "x-sbc-legacy"
STEPS = ("yaml", "index", "log", "trust", "edges", "lifecycle")
ACTOR_RE = re.compile(r"^([^\s/:]+/\S+|[A-Za-z][A-Za-z0-9+.-]*:\S+)$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_OPEN = re.compile(r"^---[ \t]*\r?\n")
_CLOSE = re.compile(r"^---[ \t]*\r?$", re.M)
_KEY_LINE = re.compile(r"^([A-Za-z_][\w.-]*|x-[\w.-]+):(?:[ \t]+(.*))?$")
_LOG_ENTRY = re.compile(r"^[-*] +(\d{4}-\d{2}-\d{2})((?:T[0-9:.]+(?:Z|[+-]\d{2}:?\d{2})?)?)")
_INDEX_KEYS = {"type", "title", "timestamp", "description", "author", "okf_version"}
_LOG_KEYS = {"type", "title", "timestamp", "description", "author"}


class Held(Exception):
    """The file cannot be migrated without risk. It is left unchanged."""


if yaml is not None:
    class StrictLoader(yaml.SafeLoader):
        """OKF reader: implicit timestamps stay strings (matches sbc_common)."""

    StrictLoader.yaml_implicit_resolvers = {
        ch: [(tag, rx) for tag, rx in entries if tag != "tag:yaml.org,2002:timestamp"]
        for ch, entries in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }


# ---------------------------------------------------------------- reading

def split_frontmatter(text: str) -> tuple[str | None, str]:
    """Return (block, body). Only a standalone ``---`` line closes the block."""
    opening = _OPEN.match(text)
    if not opening:
        return None, text
    closing = _CLOSE.search(text, opening.end())
    if not closing:
        # The old readers split at the first "---" anywhere. Accept that split
        # only when it ends a line, as in "rel: related_to---".
        glued = re.compile(r"\S---[ \t]*\r?$", re.M).search(text, opening.end())
        if not glued or "---" in text[opening.end():glued.start() + 1]:
            raise Held("frontmatter is missing its closing --- line")
        block = text[opening.end():glued.start() + 1] + "\n"
        body = text[glued.end():].lstrip("\r\n")
        return block, body
    body = text[closing.end():]
    if body.startswith("\r\n"):
        body = body[2:]
    elif body.startswith("\n"):
        body = body[1:]
    return text[opening.end():closing.start()], body


def strict_read(block: str):
    return yaml.load(block, Loader=StrictLoader)


def _decode(raw: str):
    """Decode one legacy scalar the way the old writers meant it."""
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    # brain.py and Core wrote booleans bare and quoted the strings true/false.
    if value in ("true", "false"):
        return value == "true"
    return value


def line_read(block: str) -> dict:
    """The old fallback parser: scalars, string lists, and lists of maps.

    Unlike the old parser it refuses any line it cannot place, so nothing is
    silently dropped (the old reader skipped such lines).
    """
    meta: dict = {}
    lines = block.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1
            continue
        m = _KEY_LINE.match(line)
        if not m:
            raise Held(f"legacy line {i + 1} is not a key, list item or comment")
        key, raw = m.group(1), m.group(2)
        if key in meta:
            raise Held(f"duplicate key {key} at line {i + 1}")
        i += 1
        if raw is not None and raw.strip():
            meta[key] = _decode(raw)
            continue
        items: list = []
        current: dict | None = None
        while i < len(lines) and (lines[i].startswith((" ", "\t", "-")) or not lines[i].strip()):
            item = lines[i]
            stripped = item.strip()
            i += 1
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith("- ") or stripped == "-":
                rest = stripped[2:].strip()
                sub = _KEY_LINE.match(rest)
                if sub and sub.group(2) is not None:
                    current = {sub.group(1): _decode(sub.group(2))}
                    items.append(current)
                elif rest:
                    current = None
                    items.append(_decode(rest))
                else:
                    raise Held(f"empty or nested list item at line {i}")
                continue
            sub = _KEY_LINE.match(stripped)
            if current is not None and sub and sub.group(2) is not None and item.startswith(("    ", "\t")):
                if sub.group(1) in current:
                    raise Held(f"duplicate key {sub.group(1)} at line {i}")
                current[sub.group(1)] = _decode(sub.group(2))
                continue
            raise Held(f"legacy line {i} is nested deeper than the old parser read")
        meta[key] = items
    return meta


def legacy_read(block: str) -> tuple[dict, str]:
    """Read a block the way the legacy tools did: YAML first, then lines."""
    try:
        meta = strict_read(block)
        method = "yaml"
    except yaml.YAMLError:
        meta = line_read(block)
        method = "lines"
    if meta is None:
        meta = {}
    if not isinstance(meta, dict):
        raise Held("frontmatter is not a mapping")
    return meta, method


def comment_lines(block: str) -> list[str]:
    """Full-line and inline YAML comments, so a rewrite keeps their text."""
    found = []
    try:
        tokens = list(yaml.scan(block))
    except yaml.YAMLError:
        return [ln.strip() for ln in block.splitlines() if ln.lstrip().startswith("#")]
    # PyYAML drops comments while scanning. Find text after the last token
    # on each line that starts with " #" or a line that is only a comment.
    ends: dict[int, int] = {}
    for tok in tokens:
        ends[tok.end_mark.line] = max(ends.get(tok.end_mark.line, 0), tok.end_mark.column)
    for number, line in enumerate(block.splitlines()):
        rest = line[ends.get(number, 0):]
        stripped = rest.strip()
        if stripped.startswith("#"):
            found.append(stripped)
    return found


# ---------------------------------------------------------------- steps

def _stamp(value) -> str:
    if isinstance(value, _dt.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=_dt.timezone.utc)
        return value.astimezone(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, _dt.date):
        return value.isoformat()
    return str(value)


def step_trust(meta: dict, legacy: dict, ctx: dict) -> list[str]:
    """#365: legacy provenance to OKF v0.3 trust shapes. Lossless by design."""
    notes = []
    author = meta.get("author")
    stamp = meta.get("timestamp")
    generated = meta.get("generated")
    verified = meta.get("verified")

    if not isinstance(generated, dict) and author not in (None, "") and stamp not in (None, ""):
        by = ctx["actor_map"].get(author, author) if isinstance(author, str) else author
        new_generated = {"by": by, "at": _stamp(stamp)}
        if generated is not None:
            legacy["generated"] = generated
        del meta["author"]
        del meta["timestamp"]
        if by != author:
            legacy["author"] = author
            notes.append("author mapped to registry actor")
        elif not (isinstance(by, str) and ACTOR_RE.match(by)):
            notes.append("author kept verbatim: no registry actor for it")
            ctx["unmapped"][str(author)] += 1
        if _stamp(stamp) != stamp:
            legacy["timestamp"] = stamp
        meta["generated"] = new_generated
        notes.append("timestamp and author moved to generated")
    elif isinstance(generated, bool):
        legacy["generated"] = generated
        del meta["generated"]
        notes.append("boolean generated kept under x-sbc-legacy (no author or timestamp to build an event)")

    if isinstance(verified, bool) or verified in ("true", "false"):
        flag = verified is True or verified == "true"
        legacy["verified"] = verified
        del meta["verified"]
        if flag:
            gen = meta.get("generated")
            at = gen.get("at") if isinstance(gen, dict) and gen.get("at") else None
            at = at or (_stamp(meta["timestamp"]) if meta.get("timestamp") else ctx["now"])
            meta["verified"] = [{"by": MIGRATION_ACTOR, "at": at}]
            notes.append("verified: true carried forward as a current machine event")
        else:
            notes.append("verified: false dropped (no event)")
    elif isinstance(verified, dict):
        legacy["verified"] = verified
        meta["verified"] = [verified]
        notes.append("single verified event wrapped in a list")
    return notes


def step_lifecycle(meta: dict, legacy: dict, rel: str, ctx: dict) -> list[str]:
    """#366: OKF v0.3 section 5.4 status words, superseded_by, truth_state.

    The old word stays verbatim under x-rkc-review (research nodes) or
    x-sbc-record (everything else). A word with no mapping (a workflow word
    such as ``open`` or ``published``) stays current, as the old readers
    treated it, and is counted in ``unmapped_status``. A deprecated node with exactly one inbound ``supersedes``
    edge gets ``superseded_by``. A legacy ``truth_state: superseded`` moves
    under x-sbc-legacy once ``superseded_by`` says the same thing.
    """
    notes = []
    word = meta.get("status")
    if word not in (None, ""):
        new, keep = map_status(word)
        if new is None:
            # The old readers treated every word but superseded/rejected as
            # current, so a workflow word (open, done, published) stays current.
            # It is counted so a checker can offer a ticket for a better home.
            ctx["unmapped_status"][str(word)] += 1
            new, keep = "stable", word
            notes.append(f"status {word!r} has no OKF mapping: kept current, as the old readers did")
        if new != word:
            key = REVIEW_KEY if rel.startswith("/research/") else RECORD_KEY
            if key in meta and meta[key] != keep:
                legacy["status"] = word
            else:
                meta[key] = keep
            meta["status"] = new
            notes.append(f"status {word!r} -> {new!r}, word kept under {key}")
    if meta.get("status") == "deprecated" and not meta.get("superseded_by"):
        replacement = ctx.get("replaced_by", {}).get(rel)
        if replacement:
            meta["superseded_by"] = replacement
            notes.append("superseded_by from the inbound supersedes edge")
    if meta.get("superseded_by") and meta.get("truth_state") in ("superseded", "archived"):
        legacy["truth_state"] = meta.pop("truth_state")
        notes.append("truth_state retired in favor of superseded_by")
    return notes


def _heading(body: str) -> bool:
    for line in body.splitlines():
        if line.strip():
            return line.startswith("# ")
    return False


def step_index(meta: dict, body: str) -> tuple[str, list[str]]:
    """#364: subdirectory index pages carry no frontmatter."""
    extra = set(meta) - _INDEX_KEYS
    if extra:
        raise Held(f"index frontmatter has keys with no place in the body: {sorted(extra)}")
    added = []
    title = meta.get("title")
    description = meta.get("description")
    body = body.lstrip("\r\n")
    if not _heading(body):
        if not title:
            raise Held("index has no heading and no title")
        body = f"# {title}\n\n{body}"
        added.append(f"# {title}")
    if description and str(description) not in body:
        head, _, rest = body.partition("\n")
        body = f"{head}\n\n{description}\n{rest}"
        added.append(str(description))
    return body, added


def step_log(meta: dict, body: str) -> tuple[str, list[str], list[str]]:
    """#364: log.md has no frontmatter and dated headings, newest first."""
    extra = set(meta) - _LOG_KEYS
    if extra:
        raise Held(f"log frontmatter has keys with no place in the body: {sorted(extra)}")
    lines = body.splitlines()
    title_line = None
    k = 0
    while k < len(lines) and not lines[k].strip():
        k += 1
    if k < len(lines) and lines[k].startswith("# "):
        title_line = lines[k]
        k += 1
    preamble: list[str] = []
    entries: list[tuple[str, str, list[str]]] = []  # (date, sort key, lines)
    section_date = None
    dropped = []
    for line in lines[k:]:
        heading = re.match(r"^## +(\d{4}-\d{2}-\d{2})\s*$", line)
        if heading:
            section_date = heading.group(1)
            dropped.append(line)
            continue
        if line.startswith("## "):
            raise Held(f"log has a non-date section heading: {line.strip()[:40]}")
        entry = _LOG_ENTRY.match(line)
        if entry:
            entries.append((entry.group(1), entry.group(1) + entry.group(2), [line]))
        elif section_date and (not entries or entries[-1][0] != section_date) and line.strip():
            entries.append((section_date, section_date, [line]))
        elif entries:
            entries[-1][2].append(line)
        else:
            preamble.append(line)
    if not title_line:
        title_line = f"# {meta.get('title') or 'Log'}"
    added = [title_line] if title_line not in lines else []
    by_date: dict[str, list] = {}
    order = sorted(range(len(entries)), key=lambda n: (entries[n][1], n), reverse=True)
    for n in order:
        by_date.setdefault(entries[n][0], []).append(entries[n][2])
    out = [title_line, ""]
    pre = "\n".join(preamble).strip("\n")
    if pre:
        out += [pre, ""]
    for date in sorted(by_date, reverse=True):
        out += [f"## {date}", ""]
        added.append(f"## {date}")
        for block in by_date[date]:
            out += [ln for ln in block if ln.strip() or len(block) > 1]
            while out and not out[-1].strip():
                out.pop()
        out.append("")
    return "\n".join(out).rstrip("\n") + "\n", added, dropped


# ---------------------------------------------------------------- one file

def _flatten(value, prefix=""):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _flatten(v, f"{prefix}.{k}" if prefix else str(k))
    else:
        yield prefix, json.dumps(value, sort_keys=True, default=str)


def _nonblank(text: str) -> Counter:
    return Counter(line.rstrip() for line in text.splitlines() if line.strip())


def migrate_text(rel: str, text: str, ctx: dict) -> tuple[str, dict]:
    """Return (new text, record). Raises Held to leave the file unchanged."""
    steps = ctx["steps"]
    block, body = split_frontmatter(text)
    name = rel.rsplit("/", 1)[-1]
    is_index = name == "index.md" and rel != "/index.md"
    is_log = name == "log.md"
    record = {"path": rel, "steps": [], "notes": []}

    if block is None:
        if is_log and "log" in steps and re.search(r"^[-*] +\d{4}-\d{2}-\d{2}", body, re.M):
            new_body, added, dropped = step_log({}, body)
            if new_body != body:
                _check_body(body, new_body, added, dropped)
                record["steps"].append("log")
                return new_body, record
        return text, record

    old, method = legacy_read(block)
    record["read"] = method
    strict_ok = method == "yaml"

    if is_index and "index" in steps:
        new_body, added = step_index(old, body)
        _check_body(body, new_body, added, [])
        record["steps"].append("index")
        record["dropped_keys"] = sorted(old)
        return new_body, record
    if is_log and "log" in steps:
        new_body, added, dropped = step_log(old, body)
        _check_body(body, new_body, added, dropped)
        record["steps"].append("log")
        record["dropped_keys"] = sorted(old)
        return new_body, record

    meta = {k: v for k, v in old.items() if v is not None}
    if len(meta) != len(old):
        record["notes"].append("empty keys dropped")
    legacy = dict(meta.get(LEGACY_KEY) or {}) if isinstance(meta.get(LEGACY_KEY), dict) else {}
    if LEGACY_KEY in meta and not isinstance(meta[LEGACY_KEY], dict):
        raise Held(f"{LEGACY_KEY} exists and is not a mapping")
    before_legacy = dict(legacy)
    if "trust" in steps and not is_index and rel != "/index.md":
        record["notes"] += step_trust(meta, legacy, ctx)
        if meta != old or legacy != before_legacy:
            record["steps"].append("trust")
    if "lifecycle" in steps and not is_index and rel != "/index.md":
        snapshot = (dict(meta), dict(legacy))
        record["notes"] += step_lifecycle(meta, legacy, rel, ctx)
        if (meta, legacy) != snapshot:
            record["steps"].append("lifecycle")
    added_body: list[str] = []
    if "edges" in steps and isinstance(meta.get("links"), list):
        # #369: target and to both set for one release; every in-bundle edge
        # also reachable through a body link for OKF-only readers.
        try:
            links = transition_links(meta["links"])
        except EdgeConflict as exc:
            raise Held(str(exc)) from exc
        new_body, added_body = mirror_body(body, links, rel)
        if links != meta["links"] or new_body != body:
            meta["links"] = links
            _check_body(body, new_body, added_body, [])
            body = new_body
            record["steps"].append("edges")
    comments = comment_lines(block) if strict_ok else []

    needs_yaml = not strict_ok
    if strict_ok and "yaml" in steps:
        # A clean parse can still hold values the YAML-safe writer would spell
        # differently, for example a bare date. Rewrite only when the strict
        # reader would not read the canonical text back the same way.
        clean = {k: v for k, v in old.items() if v is not None}
        needs_yaml = strict_read(dump_frontmatter(clean)[4:-4]) != clean
    if not record["steps"] and not (needs_yaml and "yaml" in steps) and len(meta) == len(old):
        return text, record
    if needs_yaml:
        record["steps"].insert(0, "yaml")
    if comments:
        legacy.setdefault("comments", comments)
    if legacy:
        meta[LEGACY_KEY] = legacy

    new_fm = dump_frontmatter(meta)
    readback = strict_read(new_fm[4:-4])
    if readback != meta:
        raise Held("the new frontmatter does not read back as the intended mapping")
    _check_lossless(old, meta)
    new_text = new_fm + "\n" + body.lstrip("\r\n") if body.strip() else new_fm
    if text.endswith("\n") and not new_text.endswith("\n"):
        new_text += "\n"
    return new_text, record


def _check_lossless(old: dict, new: dict) -> None:
    """Every legacy (key, value) survives in place or verbatim under x-sbc-legacy."""
    kept = dict(_flatten({k: v for k, v in new.items() if k != LEGACY_KEY}))
    saved = dict(_flatten(new.get(LEGACY_KEY) or {}))
    for key, value in old.items():
        if key == LEGACY_KEY or value is None:
            continue
        flat = dict(_flatten({key: value}))
        for path, encoded in flat.items():
            if kept.get(path) == encoded or saved.get(path) == encoded:
                continue
            # Moved verbatim into the v0.3 trust shapes.
            if key == "timestamp" and kept.get("generated.at") == encoded:
                continue
            if key == "author" and kept.get("generated.by") == encoded:
                continue
            # #369 adds the transition key to each edge; the edges are the same.
            if key == "links" and same_edges(value, new.get("links")):
                continue
            # #366 keeps the old status word verbatim under the plugin's x- key.
            if key == "status" and encoded in (kept.get(RECORD_KEY), kept.get(REVIEW_KEY)):
                continue
            raise Held(f"legacy value for {path} would be lost")


def _check_body(before: str, after: str, added: list[str], dropped: list[str]) -> None:
    lost = _nonblank(before) - _nonblank(after) - Counter(d.rstrip() for d in dropped)
    extra = _nonblank(after) - _nonblank(before) - Counter(a.rstrip() for a in "\n".join(added).splitlines())
    if lost or extra:
        sample = next(iter(lost or extra))
        raise Held(f"body lines would change: {sample[:60]!r}")


# ---------------------------------------------------------------- bundle

def bundle_files(bundle: Path):
    for directory, dirs, files in os.walk(bundle):
        dirs[:] = sorted(d for d in dirs if not d.startswith((".", "_")))
        for name in sorted(files):
            if name.endswith(".md") and not name.startswith("."):
                yield Path(directory) / name


def run(bundle: Path, *, apply: bool, steps=STEPS, actor_map=None, now=None) -> dict:
    ctx = {
        "steps": set(steps),
        "actor_map": actor_map or {},
        "now": now or _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "unmapped": Counter(),
        "unmapped_status": Counter(),
        "replaced_by": replaced_by(bundle) if "lifecycle" in set(steps) else {},
    }
    changed, held, by_step = [], [], Counter()
    total = 0
    for path in bundle_files(bundle):
        total += 1
        rel = "/" + path.relative_to(bundle).as_posix()
        try:
            raw = path.read_bytes()
            text = raw.decode("utf-8")
            new, record = migrate_text(rel, text, ctx)
        except Held as exc:
            held.append({"path": rel, "reason": str(exc)})
            continue
        except (UnicodeDecodeError, yaml.YAMLError, OSError) as exc:
            held.append({"path": rel, "reason": f"{type(exc).__name__}: {str(exc).splitlines()[0][:120]}"})
            continue
        if new == text:
            continue
        changed.append(record)
        by_step.update(record["steps"])
        if apply:
            tmp = path.with_name(f".okf-migrate-{os.getpid()}.tmp")
            tmp.write_bytes(new.encode("utf-8"))
            os.replace(tmp, path)
    return {
        "bundle": str(bundle),
        "applied": apply,
        "files": total,
        "changed": len(changed),
        "held": len(held),
        "by_step": dict(sorted(by_step.items())),
        "unmapped_authors": dict(ctx["unmapped"].most_common()),
        "unmapped_status": dict(ctx["unmapped_status"].most_common()),
        "changes": changed,
        "holds": held,
    }


def replaced_by(bundle: Path) -> dict:
    """Old path -> new path for every concept named by exactly one ``supersedes`` edge.

    Edges may name a bundle path or a node id (RKC). Unreadable files are
    skipped here; the main pass holds them.
    """
    by_id, edges = {}, []
    for path in bundle_files(bundle):
        rel = "/" + path.relative_to(bundle).as_posix()
        try:
            block, _ = split_frontmatter(path.read_text(encoding="utf-8"))
            if block is None:
                continue
            meta, _ = legacy_read(block)
        except (Held, yaml.YAMLError, UnicodeDecodeError, OSError):
            continue
        if isinstance(meta.get("id"), str):
            by_id[meta["id"]] = rel
        for link in meta.get("links") or []:
            if isinstance(link, dict) and link.get("rel") == "supersedes" and edge_target(link):
                edges.append((rel, str(edge_target(link))))
    found: dict[str, set] = {}
    for new, target in edges:
        old = target if target.startswith("/") else by_id.get(target)
        if old and old != new:
            found.setdefault(old, set()).add(new)
    return {old: next(iter(news)) for old, news in found.items() if len(news) == 1}


def graph_snapshot(bundle: Path) -> dict:
    """What retrieval sees: each concept's type, title and link targets.

    Read with the legacy reader before a migration and the strict reader
    after it. Equal snapshots mean pack and graph walks find the same pages.
    """
    snap = {}
    for path in bundle_files(bundle):
        rel = "/" + path.relative_to(bundle).as_posix()
        if path.name in ("index.md", "log.md"):
            continue
        try:
            block, _ = split_frontmatter(path.read_text(encoding="utf-8"))
            if block is None:
                continue
            meta, _ = legacy_read(block)
        except (Held, yaml.YAMLError, UnicodeDecodeError):
            snap[rel] = None
            continue
        links = sorted(
            (str(edge_target(l)), str(l.get("rel"))) for l in meta.get("links") or [] if isinstance(l, dict)
        )
        snap[rel] = {"type": meta.get("type"), "title": meta.get("title"), "links": links}
    return snap


def load_actor_map(path: str | None) -> dict:
    if not path:
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in data.items()):
        raise SystemExit("actor map must be a JSON object of display name to actor id")
    bad = [v for v in data.values() if not ACTOR_RE.match(v)]
    if bad:
        raise SystemExit(f"actor map values must be actor ids such as grok-bot/articles: {bad[:3]}")
    return data


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("detect", "plan", "apply"):
        p = sub.add_parser(name)
        p.add_argument("--bundle", default=os.environ.get("SECOND_BRAIN_ROOT", "knowledge"))
        p.add_argument("--steps", default=",".join(STEPS), help="comma list of " + ",".join(STEPS))
        p.add_argument("--actor-map", help="JSON object mapping legacy author names to actor ids")
        p.add_argument("--now", help="timestamp for carried-forward events (default: now, UTC)")
        p.add_argument("--summary", action="store_true", help="omit per-file lists from the report")
    args = ap.parse_args(argv)
    if yaml is None:
        print(json.dumps({"error": "PyYAML is required: pip install pyyaml"}))
        return 2
    steps = [s for s in args.steps.split(",") if s]
    unknown = set(steps) - set(STEPS)
    if unknown:
        print(json.dumps({"error": f"unknown steps {sorted(unknown)}"}))
        return 2
    bundle = Path(args.bundle)
    if not bundle.is_dir():
        print(json.dumps({"error": f"bundle not found: {bundle}"}))
        return 2
    actor_map = load_actor_map(args.actor_map)
    before = graph_snapshot(bundle) if args.cmd == "apply" else None
    report = run(bundle, apply=args.cmd == "apply", steps=steps, actor_map=actor_map, now=args.now)
    if args.cmd == "apply":
        after = graph_snapshot(bundle)
        diff = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
        report["retrieval_check"] = {"concepts": len(after), "changed": diff[:50], "ok": not diff}
    if args.cmd == "detect":
        print(json.dumps({"needs_migration": report["changed"] > 0, "files": report["changed"],
                          "held": report["held"], "by_step": report["by_step"]}))
        return 10 if report["changed"] or report["held"] else 0
    if args.summary:
        report = {k: v for k, v in report.items() if k not in ("changes", "holds")} | {
            "hold_reasons": dict(Counter(re.sub(r"\d+", "N", h["reason"])[:80] for h in report["holds"]).most_common(10))
        }
    print(json.dumps(report, indent=2, default=str))
    if args.cmd == "apply" and not report["retrieval_check"]["ok"]:
        return 3
    return 0 if not report["held"] else 1


if __name__ == "__main__":
    sys.exit(main())
