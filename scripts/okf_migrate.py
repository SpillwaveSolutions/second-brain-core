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
verification. A legacy boolean ``verified: true`` is carried forward as a
current event by ``okf-migrate/0.3``, which readers report as
machine-confirmed.

What a writer was given decides a value, not what a reader made of it. Old
Core CLI records go through Core's verified repair (``core_gate``); other
authored YAML is authoritative when every plain spelling survives, with the
old line parser as the fallback. Anything with two readings is held.

``apply`` writes all files or none: originals go to a journal first, and an
error or a difference in what the real Core readers return rolls every file
back. ``recover`` finishes the job after a killed run. See docs/MIGRATION.md.

Usage::

    okf_migrate.py detect --bundle knowledge          # exit 10 when migration is needed
    okf_migrate.py plan   --bundle knowledge          # dry run, JSON report
    okf_migrate.py apply  --bundle knowledge [--actor-map actors.json]
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import glob
import hashlib
import json
import os
import shutil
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
from okf_lifecycle import RECORD_KEY, REVIEW_KEY, is_current, map_status  # noqa: E402

import sbc_common as sbc  # noqa: E402

MIGRATION_ACTOR = "okf-migrate/0.3"
LEGACY_KEY = "x-sbc-legacy"
STEPS = ("yaml", "index", "log", "trust", "edges", "lifecycle", "declare")
DECLARED = "0.3"
JOURNAL = ".okf-migrate-journal"
TOMBSTONE = ".okf-migrate-journal.done"
_OWN_COMMENT = re.compile(r"^<!-- x-sbc-legacy: \{.*\} -->$")  # the line this tool writes
ACTOR_RE = re.compile(r"^([^\s/:]+/\S+|[A-Za-z][A-Za-z0-9+.-]*:\S+)$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_OPEN = re.compile(r"^---[ \t]*\r?(?:\n|\Z)")  # as sbc._OPENING_FENCE (F1)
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
        # The old readers split at the first "---" anywhere, but "title:
        # abc---" may be a value ending in dashes (Tech Council O3). Hold it.
        raise Held("frontmatter is missing its closing --- line")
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


def _duplicate_keys(block: str) -> None:
    """YAML keeps the last of two equal keys. That silently drops a value.

    Keys must also be plain strings: YAML 1.1 reads ``yes`` and ``true`` as
    the same boolean key (Tech Council B4). Anchors and aliases are held, so
    a self-referencing value cannot loop the planner (H3).
    """
    for event in yaml.parse(block, Loader=yaml.SafeLoader):
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None):
            raise Held("YAML anchors and aliases are not migrated")
    root = yaml.compose(block, Loader=StrictLoader)
    pending = [root]
    while pending:
        node = pending.pop()
        if isinstance(node, yaml.MappingNode):
            seen = set()
            for key, value in node.value:
                if not isinstance(key, yaml.ScalarNode) or key.tag != "tag:yaml.org,2002:str":
                    raise Held(f"key at line {key.start_mark.line + 1} is not a plain string")
                if isinstance(key, yaml.ScalarNode):
                    if key.value in seen:
                        raise Held(f"duplicate key {key.value} at line {key.start_mark.line + 1}")
                    seen.add(key.value)
                pending.append(value)
        elif isinstance(node, yaml.SequenceNode):
            pending.extend(node.value)


def legacy_read(block: str) -> tuple[dict, str]:
    """Read a block the way the legacy tools did: YAML first, then lines."""
    try:
        meta = strict_read(block)
        method = "yaml"
    except yaml.YAMLError:
        meta = line_read(block)
        method = "lines"
        for number, line in enumerate(block.split("\n"), 1):
            # A non-ASCII space at a value's edge: line start or end, or right
            # after a space, tab, colon or list dash.
            if re.search(r"(?:^|[ \t:-])[^\S \t\r\n]|[^\S \t\r\n][ \t\r]*$", line):
                # U+00A0, U+3000 and friends: the line reader strips them, so the
                # byte would vanish from the value (Tech Council round 8 C1).
                raise Held(f"legacy line {number} has Unicode spacing at its edge")
        # The old readers fell back to sbc's hand-written parser. Where it
        # reads a line differently ("- urn:x" as {urn: x}), hold (B2).
        try:
            naive = sbc._parse_frontmatter_naive(block)
        except Exception:
            naive = None
        if naive != meta:
            raise Held("the line reader and the old hand-written reader disagree")
    else:
        _duplicate_keys(block)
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
        return [ln.lstrip().rstrip("\r") for ln in block.split("\n") if ln.lstrip().startswith("#")]  # F5
    # PyYAML drops comments while scanning. Find text after the last token
    # on each line that starts with " #" or a line that is only a comment.
    ends: dict[int, int] = {}
    inside: set[int] = set()
    for tok in tokens:
        ends[tok.end_mark.line] = max(ends.get(tok.end_mark.line, 0), tok.end_mark.column)
        # Lines inside a multi-line scalar are text, never comments (F8).
        inside.update(range(tok.start_mark.line + 1, tok.end_mark.line))
    for number, line in enumerate(block.splitlines()):
        if number in inside:
            continue
        rest = line[ends.get(number, 0):]
        stripped = rest.lstrip().rstrip("\r")  # trailing spaces are the author's (L1)
        if stripped.startswith("#"):
            found.append(stripped)
    return found


# ---------------------------------------------------------------- steps

def _stamp_text(text: str) -> str:
    """Normalize a valid ISO-8601 string the way _stamp normalizes a value."""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text
    moment = _dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    return _stamp(moment)


def _stamp(value) -> str:
    if isinstance(value, _dt.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=_dt.timezone.utc)
        return value.astimezone(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, _dt.date):
        return value.isoformat()
    return str(value)


_MOMENT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?$")


def _valid_moment(value) -> bool:
    """An ISO 8601 extended date or date-time that readers can order.

    The basic form (``20260101``) parses in Python but not in most readers,
    so it is not accepted (Tech Council M2).
    """
    if isinstance(value, (_dt.date, _dt.datetime)):
        return True
    text = str(value or "").strip()
    if not _MOMENT_RE.match(text):
        return False
    try:
        if DATE_RE.match(text):
            _dt.date.fromisoformat(text)
        else:
            _dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (ValueError, OverflowError):
        return False
    return bool(text)


def step_trust(meta: dict, legacy: dict, ctx: dict) -> list[str]:
    """#365: legacy provenance to OKF v0.3 trust shapes. Lossless by design.

    Only a real boolean ``verified: true`` becomes an event. A quoted
    ``"true"`` is a string the old readers never treated as a flag. An event
    needs a valid time, so ``verified: true`` beside an invalid timestamp is
    held rather than silently becoming unverified.
    """
    notes = []
    author = meta.get("author")
    stamp = meta.get("timestamp")
    generated = meta.get("generated")
    verified = meta.get("verified")
    stamp_ok = stamp not in (None, "") and _valid_moment(stamp)
    if verified is True and stamp not in (None, "") and not stamp_ok and not isinstance(generated, dict):
        raise Held("verified: true but the timestamp is not a valid date, so the event cannot be dated")
    if not isinstance(generated, dict) and author not in (None, "") and stamp not in (None, ""):
        if isinstance(generated, bool):
            if not isinstance(author, str) or not stamp_ok:
                raise Held("generated is a flag and author or timestamp cannot build an event")  # O1
        if not isinstance(author, str):
            notes.append("author is not text: author and timestamp left in place")
        elif not stamp_ok:
            notes.append("timestamp is not a valid date: author and timestamp left in place")
        else:
            by = ctx["actor_map"].get(author, author) if isinstance(author, str) else author
            new_generated = {"by": by, "at": _stamp(stamp)}
            if generated is not None:
                _save(legacy, "generated", generated)
            del meta["author"]
            del meta["timestamp"]
            if by != author:
                _save(legacy, "author", author)
                notes.append("author mapped to registry actor")
            elif not (isinstance(by, str) and ACTOR_RE.match(by)):
                notes.append("author kept verbatim: no registry actor for it")
                ctx["unmapped"][str(author)] += 1
            if _stamp(stamp) != stamp:
                _save(legacy, "timestamp", stamp)
            meta["generated"] = new_generated
            notes.append("timestamp and author moved to generated")
    elif isinstance(generated, bool) and stamp not in (None, "") and not stamp_ok:
        raise Held("generated is a flag and the timestamp is not a valid date, so no event can be built")
    elif isinstance(generated, bool):
        _save(legacy, "generated", generated)
        del meta["generated"]
        notes.append("boolean generated kept under x-sbc-legacy (no author or timestamp to build an event)")

    if isinstance(verified, bool):
        _save(legacy, "verified", verified)
        del meta["verified"]
        if verified:
            gen = meta.get("generated")
            at = gen.get("at") if isinstance(gen, dict) and gen.get("at") else None
            if at is not None and not _valid_moment(at):
                raise Held("verified: true but generated.at is not a valid date")
            if at is None and meta.get("timestamp") not in (None, ""):
                if not _valid_moment(meta["timestamp"]):
                    raise Held("verified: true but the timestamp is not a valid date, so the event cannot be dated")
                at = _stamp(meta["timestamp"])
            at = at or ctx["now"]
            if not _valid_moment(at):
                # Codex 2026-12-07: never write an event a reader cannot date.
                raise Held("verified: true but no valid date exists for the event")
            meta["verified"] = [{"by": MIGRATION_ACTOR, "at": at}]
            notes.append("verified: true carried forward as a current machine event")
        else:
            notes.append("verified: false dropped (no event)")
    elif isinstance(verified, str):
        _save(legacy, "verified", verified)
        del meta["verified"]
        notes.append("verified is a string, not a flag: kept under x-sbc-legacy with no event")
    elif isinstance(verified, dict):
        _save(legacy, "verified", verified)
        meta["verified"] = [verified]
        notes.append("single verified event wrapped in a list")
    return notes


def _legacy_current(meta: dict) -> bool:
    """The old recall filter: every status but superseded and rejected."""
    return meta.get("status") not in ("superseded", "rejected")  # a list never crashes (C8)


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
                _save(legacy, "status", word)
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
        _save(legacy, "truth_state", meta.pop("truth_state"))
        notes.append("truth_state retired in favor of superseded_by")
    return notes


def _heading(body: str) -> bool:
    for line in body.splitlines():
        if line.strip():
            return line.startswith("# ")
    return False


def step_index(meta: dict, body: str) -> tuple[str, list[str]]:
    """#364: subdirectory index pages carry no frontmatter."""
    _plain_breaks(body)
    extra = set(meta) - _INDEX_KEYS
    if extra:
        raise Held(f"index frontmatter has keys with no place in the body: {sorted(extra)}")
    added = []
    title = meta.get("title")
    description = meta.get("description")
    body = body.lstrip("\r\n")
    if not _heading(body):
        if title is None or title == "":  # title 0 is a title (round 11 M5)
            raise Held("index has no heading and no title")
        body = f"# {_heading_text(title)}\n\n{body}"
        added.append(f"# {_heading_text(title)}")
    if description and _heading_text(description) not in {ln.strip() for ln in body.split("\n")}:
        head, _, rest = body.partition("\n")
        body = f"{head}\n\n{_heading_text(description)}\n{rest}"
        added.append(_heading_text(description))
    return body, added, _leftover(meta, body)


def _leftover(meta: dict, body: str) -> dict:
    """The whole original frontmatter, kept in the comment.

    Dropping a key because the body "already says it" made distinct inputs
    collide: a description that overlapped body text, or a title that
    matched an existing heading, left the same output as a file that never
    had the key. Keeping every key makes the rewrite reversible.
    """
    return dict(meta)


def _no_old_comment(body: str) -> None:
    """A body that already holds a legacy comment could collide with ours."""
    if re.search(rf"^<!-- {LEGACY_KEY}:", body, re.M):
        raise Held(f"body already holds an {LEGACY_KEY} comment")


def _runs(seq: list[int]) -> list[list[int]]:
    """Compress a permutation into [first, last] runs that step by +1 or -1."""
    runs: list[list[int]] = []
    for x in seq:
        if runs:
            a, b = runs[-1]
            step = (b > a) - (b < a)
            if (step == 0 and abs(x - b) == 1) or (step and x == b + step):
                runs[-1][1] = x
                continue
        runs.append([x, x])
    return runs


def _heading_text(title) -> str:
    """Text that becomes one body line must be one line of text (C3, M2).

    Numbers are written as YAML spelled them (L3); anything else that is
    not a string, or holds a line break of any kind, is held.
    """
    if isinstance(title, (int, float)) and not isinstance(title, bool):
        title = str(title)
    if not isinstance(title, str) or re.search("[\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]", title):
        raise Held("title or description cannot become a one-line body line")
    return title


_ODD_BREAK = re.compile("[\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]")


def _plain_breaks(body: str) -> None:
    """Only \\n breaks: splitting on others would move text across lines (C2)."""
    if _ODD_BREAK.search(body):
        raise Held("page has line breaks other than \\n (CRLF, CR or Unicode separators)")


def step_log(meta: dict, body: str) -> tuple[str, list[str], list[str]]:
    """#364: log.md has no frontmatter and dated headings, newest first."""
    _plain_breaks(body)
    extra = set(meta) - _LOG_KEYS
    if extra:
        raise Held(f"log frontmatter has keys with no place in the body: {sorted(extra)}")
    lines = body.splitlines()
    if any(re.match(r"^ {0,3}(```|~~~)", ln) for ln in lines):
        raise Held("log has a code fence; entries inside it are not log entries")  # B3
    if any(re.match(r"^\s*<(!--|![A-Za-z\[]|\?|/?[A-Za-z])", ln) and not _OWN_COMMENT.match(ln)
           for ln in lines):  # comments, CDATA, declarations, processing, open and close tags (C1)
        raise Held("log has an HTML block or comment; entries inside it are not log entries")  # B-1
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
    entry_col = 2
    orphan = False
    dropped = []
    for line in lines[k:]:
        heading = re.match(r"^## +(\d{4}-\d{2}-\d{2})\s*$", line)
        if heading:
            if heading.group(1) in [d.strip()[3:].strip() for d in dropped]:
                raise Held(f"log repeats the heading {heading.group(1)}")  # C3
            section_date = heading.group(1)
            if not _valid_moment(section_date):
                raise Held(f"log heading is not a real date: {section_date}")
            dropped.append(line)
            continue
        if line.startswith("## "):
            raise Held(f"log has a non-date section heading: {line.strip()[:40]}")
        entry = _LOG_ENTRY.match(line)
        if entry and not _valid_moment(entry.group(1)):
            raise Held(f"log entry date is not a real date: {entry.group(1)}")
        if entry and section_date and entry.group(1)[:10] != section_date:
            raise Held(f"log entry {entry.group(1)[:10]} sits under the heading {section_date}")  # C3
        if entry and section_date is None:
            orphan = True
        if entry:
            entries.append((entry.group(1)[:10], entry.group(1) + entry.group(2), [line]))
            entry_col = len(re.match(r"^[-*+] +", line).group(0))
        elif section_date and (not entries or entries[-1][0] != section_date) and line.strip():
            # Undated text that opens a day stays at the top of that day (F3).
            entries.append((section_date, section_date + "~", [line]))
        elif entries:
            lead = line[:len(line) - len(line.lstrip())]
            if line.strip() and any(ch not in " \t" for ch in lead):
                raise Held("log has undated text after a dated entry")  # U+00A0 indent (F3)
            indent = len(lead.expandtabs(4))
            if line.strip() and 0 < indent < entry_col:
                # Left of the entry's content column: a sibling, not a child,
                # and the sort would carry it with the wrong entry (M2, C2).
                raise Held("log has undated text after a dated entry")
            if line.strip() and not line[:1].isspace() and not _OWN_COMMENT.match(line) and \
                    (section_date is None or entries[-1][0] == section_date):
                # Unindented text after an entry belongs to neither neighbour
                # for sure; the newest-first sort would move it (M-2, C4).
                raise Held("log has undated text after a dated entry")
            entries[-1][2].append(line)
        else:
            preamble.append(line)
    # Every dated heading must come back: one with no entry, or with entries
    # of another date, would vanish in the rewrite (Tech Council N3).
    if orphan and dropped:
        # An entry before the first heading would end up under it (F3).
        raise Held("log has entries before its first dated heading")
    heading_dates = [ln.strip()[3:].strip() for ln in dropped]
    entry_dates = {e[0] for e in entries}
    if any(d not in entry_dates for d in heading_dates):
        raise Held("log has a dated heading with no entry of that date")
    if not title_line:
        title = meta.get("title")
        title_line = f"# {_heading_text('Log' if title in (None, '') else title)}"  # title: 0 (F9)
    added = [title_line] if title_line not in lines else []
    by_date: dict[str, list] = {}
    # Newest first. Python's sort is stable with reverse=True, so entries with
    # the same date keep their order and a second run is byte-identical.
    order = sorted(range(len(entries)), key=lambda n: entries[n][1], reverse=True)
    moved = _runs(order) if order != list(range(len(entries))) else None
    for n in order:
        by_date.setdefault(entries[n][0], []).append(entries[n][2])
    out = [title_line, ""]
    pre = "\n".join(preamble).strip("\n")
    if pre:
        out += [pre, ""]
    original = {d.strip() for d in dropped}
    for date in sorted(by_date, reverse=True):
        out += [f"## {date}", ""]
        if f"## {date}" not in original:
            added.append(f"## {date}")  # only headings the step made up (C3)
        for block in by_date[date]:
            out += [ln for ln in block if ln.strip() or len(block) > 1]
            while out and not out[-1].strip():
                out.pop()
        out.append("")
    text = "\n".join(out).rstrip("\n") + "\n"
    # Every original heading is written again (N3), so none is dropped.
    leftover = _leftover(meta, text)
    if moved:
        # Where each entry came from, as runs of input positions, so logs that
        # differ only in order never give the same page (M-3).
        leftover["_order"] = moved
    return text, added, [], leftover


# ---------------------------------------------------------------- one file

def _flatten(value, prefix=()):
    """(key path tuple, JSON) pairs; tuples keep a key "a.b" apart from a, b (O5)."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _flatten(v, prefix + (str(k),))
    else:
        yield prefix, json.dumps(value, sort_keys=True, default=str)


def _nonblank(text: str) -> Counter:
    # split("\n"), not splitlines(): a Unicode separator must not pass as a break (C2).
    return Counter(line.rstrip() for line in text.split("\n") if line.strip())


def _is_cli_record(block: str, text: str = "") -> bool:
    """Bytes the old Core CLI could have written (b7fe2d6 write/init/index).

    That CLI wrote ``f"{key}: {value}"`` with no quoting, starting with
    ``type:`` (records, catalog indexes) or ``okf_version:`` (the root
    index), and always a bare UTC clock. The type line is itself a value it
    wrote verbatim, so it is not evidence of which writer ran. The clock may
    sit past the first fence when a value held a ``---`` line, so the whole
    text is searched, as Core's repair does.
    """
    if not block.startswith(("type: ", "okf_version: ")):
        return False
    return sbc._RAW_CLOCK.search(text or block) is not None


def lost_spellings(block: str) -> list[tuple[tuple, str]]:
    """Plain values whose source spelling the rewrite would not keep.

    YAML reads a plain ``007`` as the integer 7, ``yes`` as true and ``0x1F``
    as 31. The writer would then spell them ``7``, ``true`` and ``31``. The
    old writer may have been given the string "007", and nothing in the bytes
    says which, so such a record is held rather than rewritten. Values whose
    spelling survives (``42``, ``true``, ``3.5``) read the same before and
    after. Returns (key path tuple, source spelling) pairs. Paths are
    tuples, so a key named ``a.b`` is never confused with ``a`` then ``b``.
    """
    try:
        root = yaml.compose(block, Loader=StrictLoader)
    except yaml.YAMLError:
        return []
    out: list[str] = []

    def walk(node, path):
        if isinstance(node, yaml.MappingNode):
            for k, v in node.value:
                walk(v, path + (str(k.value),))
        elif isinstance(node, yaml.SequenceNode):
            for n, v in enumerate(node.value):
                walk(v, path + (n,))
        elif isinstance(node, yaml.ScalarNode) and node.style is None:
            if node.tag == "tag:yaml.org,2002:str":
                if node.start_mark.line != node.end_mark.line:
                    out.append((path, node.value))  # folded lines would be rewritten as one (B-2)
                return
            if node.tag == "tag:yaml.org,2002:null":
                if node.value not in ("", "null"):  # ~, Null, NULL (Tech Council C5)
                    out.append((path, node.value))
                return
            value = strict_read(f"v: {node.value}")["v"]
            if dump_frontmatter({"v": value}) != f"---\nv: {node.value}\n---\n":
                out.append((path, node.value))

    walk(root, ())
    return out


def core_gate(text: str, block: str, body: str) -> tuple[str, list[str], str]:
    """Let Core's verified repair decide what an old CLI record meant.

    The old CLI wrote every value with ``f"{key}: {value}"``, so ``007`` or
    ``null`` was a string and a value with a newline could pose as another
    key. Core's repair (#363) recovers only spellings with one reading and
    raises on the rest, and the record is held byte for byte. No writer
    flag overrides that: two distinct original lists can leave identical
    bytes (Codex re-review, 2026-12-07).
    """
    if not _is_cli_record(block, text):
        return text, [], ""
    try:
        new, fixed = sbc.repair_frontmatter_text(text)
        return new, fixed, "core"
    except sbc.FrontmatterError as exc:
        reason = str(exc).split(". Verify")[0]
        raise Held("legacy writer spelling is ambiguous: " + reason) from exc


def _save(legacy: dict, key: str, value) -> None:
    """Keep a legacy value under x-sbc-legacy. Never overwrite a different one."""
    if key in legacy and legacy[key] != value:
        raise Held(f"{LEGACY_KEY}.{key} already holds a different value")
    legacy[key] = value


def _legacy_comment(leftover: dict) -> str:
    """Index and log metadata with no place in the body, kept as an HTML comment."""
    data = json.dumps(leftover, sort_keys=True, ensure_ascii=False, default=str).replace("--", "-\\u002d")
    for ch in ("\x85", "\u2028", "\u2029"):  # JSON leaves these raw; a reader splits on them (M2)
        data = data.replace(ch, f"\\u{ord(ch):04x}")
    return f"<!-- {LEGACY_KEY}: {data} -->"


def _with_comment(body: str, leftover: dict, added: list[str]) -> str:
    """Keep the old frontmatter and the lines the step made up.

    With the synthesized lines listed (``_added``), a body that already said
    a line and one that did not can never give the same page (N1). Values
    JSON cannot carry exactly (bytes, dates as objects) are held.
    """
    leftover = dict(leftover)
    if added:
        leftover["_added"] = list(added)
    if not leftover:
        return body
    try:
        exact = json.loads(json.dumps(leftover, sort_keys=True, ensure_ascii=False)) == leftover
    except (TypeError, ValueError):
        exact = False
    if not exact:
        raise Held("index or log metadata has a value JSON cannot keep exactly")
    line = _legacy_comment(leftover)
    added.append(line)
    return body.rstrip("\n") + "\n\n" + line + "\n"


def _show(path: tuple) -> str:
    out = ""
    for part in path:
        out += f"[{part}]" if isinstance(part, int) else (f".{part}" if out else part)
    return out


def _check_line_values(meta: dict, block: str) -> None:
    """The old line reader kept text; a rewrite must not change any value.

    Held (Tech Council B1, round 2, C4):
    * flow collections such as ``[true]``, which that reader kept as text;
    * an unquoted value YAML would type or read differently (``42``,
      ``null``, ``&a foo``); top-level ``true``/``false`` are the one
      exception, since every old reader returned booleans for them;
    * booleans inside lists or link maps;
    * a quoted value whose YAML reading differs from what the line reader
      decoded (``"a" # note``, ``'a': 'b'``, ``"\\x41"``).
    """
    for number, line in enumerate(block.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        nested = line[:1] in (" ", "\t", "-")
        m = re.match(r"^\s*(?:-\s+)?(?:[A-Za-z_][\w.-]*:(?:\s+|$))?(.*)$", line)
        raw = (m.group(1) if m else "").strip()
        if not raw:
            continue
        if raw[:1] in "[{":
            raise Held(f"legacy line {number}: a flow collection the old line reader kept as text")
        decoded = _decode(raw)
        if isinstance(decoded, bool):
            if nested:
                raise Held(f"legacy line {number}: a boolean inside a list the old reader typed")
            continue
        try:
            seen = yaml.safe_load(f"v: {raw}")
        except yaml.YAMLError:
            if raw[:1] in "\"'":
                raise Held(f"legacy line {number}: a quoted value YAML cannot read the same way") from None
            continue  # YAML cannot read it at all: the line reader's text is the only reading
        value = seen.get("v") if isinstance(seen, dict) else None
        if isinstance(value, (_dt.date, _dt.datetime)) and isinstance(decoded, str) and \
                not nested and _valid_moment(decoded):
            try:
                same = _stamp(value) == _stamp_text(decoded)
            except (OverflowError, ValueError):
                raise Held(f"legacy line {number}: a time that cannot be normalized") from None  # M-4
            if same:
                continue  # a bare timestamp names the same instant either way (F7)
        if not (isinstance(seen, dict) and value == decoded):
            raise Held(f"legacy line {number}: YAML would read {raw[:30]!r} as something else")


def _no_block_scalar_comments(block: str) -> None:
    """A comment on a block scalar header (``| # note``) is dropped by PyYAML
    (Tech Council N5, C1). Any ``|`` or ``>`` scalar whose header line carries
    a ``#`` is held, wherever it sits (key, list item, after a tag)."""
    try:
        tokens = list(yaml.scan(block, Loader=StrictLoader))
    except yaml.YAMLError:
        tokens = []
    lines = block.splitlines()
    for tok in tokens:
        if isinstance(tok, yaml.ScalarToken) and tok.style in ("|", ">"):
            rest = lines[tok.start_mark.line][tok.start_mark.column:]
            if re.match(r"^[|>][-+0-9]*[ \t]+#", rest):
                raise Held("a block scalar header carries a comment")
    if not tokens and re.search(r"(?:^|[\s:-])[|>][-+0-9]*[ \t]+#", block, re.M):
        raise Held("a block scalar header carries a comment")
    if any(isinstance(tok, yaml.TagToken) for tok in tokens):
        # "!!int 007" reads as 7: the tag, not the spelling, decides (F9).
        raise Held("an explicit YAML tag decides a value the rewrite cannot keep")


def _no_comments(block: str) -> None:
    if comment_lines(block):
        raise Held("index or log frontmatter has YAML comments with no place in the body")


def _check_shapes(meta: dict) -> None:
    """Trust fields must be shapes every v0.3 reader accepts (B2, M2)."""
    gen = meta.get("generated")
    if gen is not None:
        if not (isinstance(gen, dict) and isinstance(gen.get("by"), str) and gen.get("by")
                and _valid_moment(gen.get("at"))):
            raise Held("generated is not a {by, at} event with a valid date")
    ver = meta.get("verified")
    if ver is not None:
        if not isinstance(ver, list):
            raise Held("verified is not a list of events")
        for ev in ver:
            if not (isinstance(ev, dict) and isinstance(ev.get("by"), str) and ACTOR_RE.match(ev["by"])
                    and _valid_moment(ev.get("at"))):
                raise Held("a verified event needs an actor id and a valid date")


def migrate_text(rel: str, text: str, ctx: dict) -> tuple[str, dict]:
    """Return (new text, record). Raises Held to leave the file unchanged."""
    steps = ctx["steps"]
    block, body = split_frontmatter(text)
    name = rel.rsplit("/", 1)[-1]
    is_index = name == "index.md" and rel != "/index.md"
    is_log = name == "log.md"
    record = {"path": rel, "steps": [], "notes": []}

    if block is None:
        if re.search(r"\r(?!\n)", text):
            raise Held("file has a bare CR line break, which readers turn into a new line")  # M1
        if is_log and "log" in steps and re.search(r"^[-*] +\d{4}-\d{2}-\d{2}", body, re.M):
            new_body, added, dropped, leftover = step_log({}, body)
            if new_body != body:
                _no_old_comment(body)  # one legacy comment per page (C6)
                new_body = _with_comment(new_body, leftover, added)  # F3, M-3: say what changed
                _check_body(body, new_body, added, dropped)
                record["steps"].append("log")
                return new_body, record
        return text, record

    if re.search(r"\r(?!\n)", text):
        raise Held("file has a bare CR line break, which readers turn into a new line")  # M1
    if re.search("[\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]", block):
        # The fallback reader splits on these and drops them; a rewrite would too (B1, L6).
        raise Held("frontmatter has a line separator other than a line break")
    source = text
    if "yaml" in steps:
        text, repaired, _how = core_gate(text, block, body)
        if text != source:
            block, body = split_frontmatter(text)
            record["steps"].append("yaml")
            record["repaired"] = repaired
            record["notes"].append("old CLI strings quoted by the verified Core repair")
    elif _is_cli_record(block, text):
        repaired_text, _, _ = core_gate(text, block, body)  # holds ambiguous records
        if repaired_text != text:
            # The old CLI's strings need the yaml step to keep their meaning (C2).
            raise Held("old CLI record needs the yaml step, which was not selected")

    old, method = legacy_read(block)
    record["read"] = method
    lost = [p for p, _spelling in lost_spellings(block)] if method == "yaml" else []
    if method == "lines":
        _check_line_values(old, block)
    _no_block_scalar_comments(block)

    def keep_spelling():
        # Checked only when the file would be rewritten, so a second run over
        # migrated files stays a no-op.
        if lost:
            raise Held("plain value spelling would be lost: " + ", ".join(_show(p) for p in lost[:3]))

    strict_ok = method == "yaml"
    if strict_ok and isinstance(old.get("type"), str) and old["type"] in sbc.OWNED_TYPES:
        try:
            sbc._check_core_strings(block, old)
        except sbc.FrontmatterError as exc:
            raise Held(str(exc)) from exc

    if is_index and "index" in steps:
        keep_spelling()
        _no_old_comment(body)
        _no_comments(block)
        new_body, added, leftover = step_index(old, body)
        new_body = _with_comment(new_body, leftover, added)
        _check_body(body, new_body, added, [])
        record["steps"].append("index")
        record["dropped_keys"] = sorted(set(old) - set(leftover))
        return new_body, record
    if is_log and "log" in steps:
        keep_spelling()
        _no_old_comment(body)
        _no_comments(block)
        new_body, added, dropped, leftover = step_log(old, body)
        new_body = _with_comment(new_body, leftover, added)
        _check_body(body, new_body, added, dropped)
        record["steps"].append("log")
        record["dropped_keys"] = sorted(set(old) - set(leftover))
        return new_body, record

    if LEGACY_KEY in old and not isinstance(old[LEGACY_KEY], dict):
        raise Held(f"{LEGACY_KEY} exists and is not a mapping")
    meta = {k: v for k, v in old.items() if v is not None}
    legacy = dict(old.get(LEGACY_KEY) or {})
    before_legacy = dict(legacy)
    nulls = sorted(k for k, v in old.items() if v is None)
    if nulls:
        # The writer drops null values. Keep the key names so nothing is lost.
        _save(legacy, "null_keys", nulls)
        record["notes"].append("empty keys kept under x-sbc-legacy.null_keys")
    if "trust" in steps and not is_index and rel != "/index.md":
        record["notes"] += step_trust(meta, legacy, ctx)
        if {k: v for k, v in meta.items() if k != LEGACY_KEY} != {
            k: v for k, v in old.items() if k != LEGACY_KEY and v is not None
        } or {k: v for k, v in legacy.items() if k != "null_keys"} != before_legacy:
            record["steps"].append("trust")
    if "lifecycle" in steps and not is_index and rel != "/index.md":
        snapshot = (dict(meta), dict(legacy))
        record["notes"] += step_lifecycle(meta, legacy, rel, ctx)
        if (meta, legacy) != snapshot:
            record["steps"].append("lifecycle")
            if _legacy_current(old) != is_current(meta):
                # Intended: an archived or retired record stops being recalled.
                record.setdefault("repaired", []).append("current")
            if meta.get("superseded_by") and not old.get("superseded_by"):
                # Intended: packs now lead with the replacement.
                record.setdefault("repaired", []).append("pack")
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
    comments = comment_lines(block)

    needs_yaml = not strict_ok
    if strict_ok and "yaml" in steps:
        # A clean parse can still hold values the YAML-safe writer would spell
        # differently, for example a bare date. Rewrite only when the strict
        # reader would not read the canonical text back the same way.
        clean = {k: v for k, v in old.items() if v is not None}
        needs_yaml = strict_read(dump_frontmatter(clean)[4:-4]) != clean
    if not record["steps"] and not (needs_yaml and "yaml" in steps) and not nulls:
        try:
            sbc.parse_frontmatter(source, require_canonical=True)
        except sbc.FrontmatterError as exc:
            # Left as it is, but reported: recall's canonical reader rejects it (O1).
            raise Held(f"unchanged file fails the canonical reader: {str(exc)[:80]}") from exc
        _check_shapes(old)
        return source, record
    if needs_yaml and "yaml" not in record["steps"]:
        record["steps"].insert(0, "yaml")
    if comments:
        _save(legacy, "comments", comments)
    if legacy:
        meta[LEGACY_KEY] = legacy

    keep_spelling()
    new_fm = dump_frontmatter(meta)
    readback = strict_read(new_fm[4:-4])
    if readback != meta:
        raise Held("the new frontmatter does not read back as the intended mapping")
    _check_lossless(old, meta)
    _check_shapes(meta)
    # Only line breaks may go: a body of spaces, tabs or U+00A0 is content (B2).
    new_text = new_fm + "\n" + body.lstrip("\r\n") if body.lstrip("\r\n") else new_fm
    try:
        sbc.parse_frontmatter(new_text, require_canonical=True)
    except sbc.FrontmatterError as exc:
        raise Held(f"the new file does not pass the canonical reader: {str(exc)[:80]}") from exc
    if text.endswith("\n") and not new_text.endswith("\n"):
        new_text += "\n"
    return new_text, record


def _check_lossless(old: dict, new: dict) -> None:
    """Every legacy (key, value) survives in place or verbatim under x-sbc-legacy."""
    kept = dict(_flatten({k: v for k, v in new.items() if k != LEGACY_KEY}))
    saved = dict(_flatten(new.get(LEGACY_KEY) or {}))
    # Whatever x-sbc-legacy held before must still be there, unchanged.
    for path, encoded in _flatten(old.get(LEGACY_KEY) or {}):
        if saved.get(path) != encoded:
            raise Held(f"{LEGACY_KEY}.{_show(path)} would change")
    nulls = (new.get(LEGACY_KEY) or {}).get("null_keys") or []
    for key, value in old.items():
        if key == LEGACY_KEY:
            continue
        if value is None:
            if key not in nulls:
                raise Held(f"empty key {key} would be lost")
            continue
        flat = dict(_flatten({key: value}))
        for path, encoded in flat.items():
            if kept.get(path) == encoded or saved.get(path) == encoded:
                continue
            # Moved verbatim into the v0.3 trust shapes.
            if key == "timestamp" and kept.get(("generated", "at")) == encoded:
                continue
            if key == "author" and kept.get(("generated", "by")) == encoded:
                continue
            # #369 adds the transition key to each edge; the edges are the same.
            if key == "links" and same_edges(value, new.get("links")):
                continue
            # #366 keeps the old status word verbatim under the plugin's x- key.
            if key == "status" and encoded in (kept.get((RECORD_KEY,)), kept.get((REVIEW_KEY,))):
                continue
            raise Held(f"legacy value for {_show(path)} would be lost")


def _check_body(before: str, after: str, added: list[str], dropped: list[str]) -> None:
    kept = _nonblank(before) - Counter(d.rstrip() for d in dropped)
    clash = Counter(a.rstrip() for a in "\n".join(added).split("\n") if a.strip()) & kept
    if clash:
        # An added line equal to an existing one makes two inputs give one
        # output (Tech Council H5).
        raise Held(f"an added line already appears in the body: {next(iter(clash))[:60]!r}")
    lost = _nonblank(before) - _nonblank(after) - Counter(d.rstrip() for d in dropped)
    extra = _nonblank(after) - _nonblank(before) - Counter(a.rstrip() for a in "\n".join(added).split("\n"))
    if lost or extra:
        sample = next(iter(lost or extra))
        raise Held(f"body lines would change: {sample[:60]!r}")


# ---------------------------------------------------------------- bundle

def bundle_files(bundle: Path):
    """The files the real readers see (sbc_common._bundle_markdown).

    Walking a narrower set (for example skipping ``_archive``) would leave a
    legacy record behind that the strict recall reader then fails on.
    """
    yield from sbc._bundle_markdown(bundle)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _mode(path: Path) -> int:
    return path.stat().st_mode & 0o7777


def _tmp_name(path: Path, pid: int) -> str:
    # A short name: the original may already sit at the file-name length limit.
    return f".okf-migrate-{pid}-{hashlib.sha256(path.name.encode('utf-8')).hexdigest()[:12]}.tmp"


def _write_atomic(path: Path, data: bytes, mode: int) -> None:
    """Replace one file. Keeps its permission bits; never widens them."""
    # A short name: the original may already sit at the file-name length limit.
    # A file already at that name is never ours to remove (recover keeps a temp
    # whose bytes it cannot account for, and pids are reused), so step aside.
    base = _tmp_name(path, os.getpid())
    for attempt in range(100):
        tmp = path.with_name(base if attempt == 0 else f"{base[:-4]}-{attempt}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            break
        except FileExistsError:
            continue
    else:
        raise Held(f"no free temp name beside {path.name}")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _fsync_dir(path.parent)


LOCK = ".okf-migrate.lock"


@contextlib.contextmanager
def bundle_lock(bundle: Path):
    """One apply or recover at a time per bundle (Tech Council H2)."""
    import fcntl
    fd = os.open(bundle / LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Held("another migrate apply or recover is running on this bundle") from None
        yield
    finally:
        os.close(fd)


def _fsync_dir(path: Path) -> None:
    """Make directory entries durable. Errors are raised, never swallowed (C6)."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_private(path: Path, data: bytes) -> None:
    """Write a journal file readable by its owner only, and flush it."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def _journal_open(bundle: Path, plans: list) -> Path:
    """Save every original before the first replacement (deterministic recovery).

    The journal is private (0700, files 0600). The manifest is published
    last, by an atomic rename, so a run killed while the journal is being
    built leaves no manifest and no replaced file; ``recover`` then only
    removes the partial journal.
    """
    journal = bundle / JOURNAL
    try:
        journal.mkdir(mode=0o700)
    except FileExistsError:
        # Another run's journal: never ours to delete (C3).
        raise Held(f"{JOURNAL} exists from an interrupted run: run `okf_migrate.py recover` first") from None
    try:
        return _journal_fill(bundle, journal, plans)
    except Exception:
        shutil.rmtree(journal, ignore_errors=True)  # only the journal this call created
        raise


def _journal_fill(bundle: Path, journal: Path, plans: list) -> Path:
    os.chmod(journal, 0o700)
    _fsync_dir(bundle)
    (journal / "files").mkdir(mode=0o700)
    os.chmod(journal / "files", 0o700)
    entries = []
    for n, (path, rel, old, new, mode) in enumerate(plans):
        _write_private(journal / "files" / f"{n}.orig", old)
        entries.append({"n": n, "path": rel, "mode": mode, "old": _sha(old), "new": _sha(new)})
    _fsync_dir(journal / "files")
    # An empty progress record exists before the manifest does, so a missing one
    # later can only mean it was removed by hand (round 11 B1).
    _write_private(journal / "progress", b"")
    staged = journal / "manifest.json.tmp"
    _write_private(staged, json.dumps({"pid": os.getpid(), "files": entries}, indent=1).encode("utf-8"))
    os.replace(staged, journal / "manifest.json")
    _fsync_dir(journal)
    _fsync_dir(bundle)
    return journal


def _mark_started(journal: Path, n: int) -> None:
    """Record that file n is about to be replaced (before the replace)."""
    new = not (journal / "progress").exists()
    with open(journal / "progress", "a", encoding="utf-8") as fh:
        fh.write(f"{n}\n")
        fh.flush()
        os.fsync(fh.fileno())
    if new:
        _fsync_dir(journal)  # the progress entry itself must survive a power cut (C6)


_JOURNAL_NAMES = {"files", "manifest.json", "manifest.json.tmp", "progress", "committed", "committed.tmp"}
_CORE_NAMES = {"files", "manifest.json", "progress", "committed"}
_OS_LITTER = re.compile(r"^(\.DS_Store|\._.*|Thumbs\.db|desktop\.ini)$")  # left by file browsers (C10)


def _is_our_journal(path: Path) -> bool:
    """A real directory holding only what this tool writes (M-1)."""
    if path.is_symlink() or not path.is_dir():
        return False
    names = set()
    for entry in path.iterdir():
        if _OS_LITTER.match(entry.name) and entry.is_file() and not entry.is_symlink():
            continue
        if entry.name not in _JOURNAL_NAMES or entry.is_symlink():
            return False
        names.add(entry.name)
        if entry.name == "files":
            if not entry.is_dir():
                return False
            for f in entry.iterdir():
                if _OS_LITTER.match(f.name) and f.is_file() and not f.is_symlink():
                    continue
                if f.is_symlink() or not f.is_file() or not re.fullmatch(r"\d+\.orig", f.name):
                    return False
        elif not entry.is_file():
            return False
    # Empty (a cleanup cut short), or holding something only a journal holds (C9).
    return not names or bool(names & _CORE_NAMES)


def _symlinked_parent(bundle: Path, path: Path) -> bool:
    here = bundle
    for part in path.relative_to(bundle).parts[:-1]:
        here = here / part
        if here.is_symlink():
            return True
    return False


def _clear_tombstone(bundle: Path) -> None:
    """Delete a retired journal, and only one this tool could have made."""
    tomb = bundle / TOMBSTONE
    if not os.path.lexists(tomb):
        return
    if not _is_our_journal(tomb):
        raise Held(f"{TOMBSTONE} holds files this tool did not write: move it out of the bundle first")
    _fsync_dir(bundle)  # the rename that made it a tombstone must be durable first (M3)
    shutil.rmtree(tomb)


def _discard_journal(bundle: Path, journal: Path, parents=()) -> None:
    """Retire the journal in one step, then delete it (B1).

    rmtree deletes in directory order, so a cut could leave a journal with
    some backups gone. Renaming it to a tombstone first means recover sees
    either the whole journal or none. The parents of every replaced file are
    synced first, so no backup goes before its restore is durable (F2).
    """
    for parent in sorted(set(parents)):
        _fsync_dir(parent)
    _clear_tombstone(bundle)
    os.replace(journal, bundle / TOMBSTONE)
    _fsync_dir(bundle)
    shutil.rmtree(bundle / TOMBSTONE)


def _committed(journal: Path) -> bool:
    marker = journal / "committed"
    return marker.is_file() and not marker.is_symlink() and marker.read_bytes() == b"ok\n"


def recover(bundle: Path, *, live_progress: bool = False) -> dict:
    """Restore every file a journaled run replaced. Safe to run twice.

    Every file in the manifest is checked; progress is only a hint, except
    for the in-process rollback (``live_progress``), which wrote it. A backup is
    restored only if its checksum matches the manifest, and only over bytes
    the migration wrote; anything else is refused and the journal is kept.
    """
    journal = bundle / JOURNAL
    if not os.path.lexists(journal):
        try:
            _clear_tombstone(bundle)
        except (Held, OSError) as exc:  # reported, never raised (C4)
            return {"journal": False, "restored": [], "refused": [{"path": TOMBSTONE, "reason": str(exc)}]}
        return {"journal": False, "restored": [], "refused": []}
    if not _is_our_journal(journal):
        # Keep it in place: it may still hold the backups a rollback needs (C10).
        raise Held(f"{JOURNAL} holds files this tool did not write: remove only those files, "
                   "then run recover again")
    manifest = journal / "manifest.json"
    if _committed(journal):
        try:
            _discard_journal(bundle, journal)  # the run finished; only its cleanup was cut short
        except (Held, OSError) as exc:  # C4
            return {"journal": True, "committed": True, "restored": [], "refused": [
                {"path": JOURNAL, "reason": f"cleanup failed: {exc}"}]}
        return {"journal": True, "committed": True, "restored": [], "refused": []}
    if not manifest.exists():
        progress_file = journal / "progress"
        if progress_file.exists() and progress_file.read_bytes().strip():
            # Files were replaced but the manifest is gone: keep everything (L2).
            return {"journal": True, "restored": [], "refused": [
                {"path": JOURNAL, "reason": "progress recorded but the manifest is missing"}]}
        # Killed before the manifest was published: nothing was replaced.
        try:
            _discard_journal(bundle, journal)
        except (Held, OSError) as exc:  # C4
            return {"journal": True, "partial": True, "restored": [], "refused": [
                {"path": JOURNAL, "reason": f"cleanup failed: {exc}"}]}
        return {"journal": True, "partial": True, "restored": [], "refused": []}
    data = json.loads(manifest.read_text(encoding="utf-8"))
    progress = journal / "progress"
    started = set()
    if progress.exists():
        try:  # a damaged record is only a weaker hint; every file is checked anyway (round 13 M3)
            words = progress.read_bytes().decode("ascii", errors="replace").split()
        except OSError:
            words = []
        started = {int(x) for x in words if x.isascii() and x.isdigit()}
    # Every file is checked, whatever progress says: progress is only a hint,
    # since it can be emptied or removed by hand. Bytes the run wrote are
    # restored; a file holding neither old nor new bytes is refused, so the
    # journal and its backup stay (F7, round 11 B1, round 12 B1).
    restored, refused, parents = [], [], set()
    for entry in data["files"]:
        if live_progress and entry["n"] not in started:
            # In-process rollback: this run wrote progress itself a moment ago,
            # so a file it never reached belongs to whoever edited it.
            continue
        path = bundle / entry["path"].lstrip("/")
        if _symlinked_parent(bundle, path):
            # A folder replaced by a link since the run: never write through it (F12).
            refused.append({"path": entry["path"], "reason": "a parent folder is now a symbolic link"})
            continue
        parents.add(path.parent)
        try:
            current = path.read_bytes() if path.exists() else None
        except OSError as exc:  # keep going; the journal stays (M1)
            refused.append({"path": entry["path"], "reason": f"cannot read: {type(exc).__name__}"})
            continue
        if current is not None and _sha(current) == entry["old"]:
            continue
        if current is None or _sha(current) != entry["new"]:
            # Edited after the migration wrote it, or removed. Never clobber that.
            reason = ("changed since the migration wrote it" if entry["n"] in started
                      else "changed, and progress does not say the run replaced it; if this edit is "
                           "yours and the file was never migrated, run recover again after reverting it, "
                           "or delete the journal once every other file is restored")
            refused.append({"path": entry["path"], "reason": reason})
            continue
        backup = journal / "files" / f"{entry['n']}.orig"
        try:
            old = backup.read_bytes() if backup.exists() else None
        except OSError:
            old = None  # reported below as missing or damaged (M1)
        if old is None or _sha(old) != entry["old"]:
            refused.append({"path": entry["path"], "reason": "journal backup is missing or damaged"})
            continue
        try:
            _write_atomic(path, old, entry["mode"] & _mode(path))  # never widen (L2)
        except (OSError, Held) as exc:  # keep going; the journal stays for a retry (C5)
            refused.append({"path": entry["path"], "reason": f"restore failed: {type(exc).__name__}: {exc}"})
            continue
        restored.append(entry["path"])
    # After the restores (C7): remove only the temp files this run could have made (N12).
    for entry in data["files"]:
        path = bundle / entry["path"].lstrip("/")
        base = _tmp_name(path, data.get("pid", -1))
        if _symlinked_parent(bundle, path):
            continue  # never reach through a folder that became a link (M2)
        try:
            candidates = [path.with_name(base), *path.parent.glob(glob.escape(base[:-4]) + "-*.tmp")]
        except OSError:
            continue  # F11: a folder we cannot list never blocks the rollback
        for tmp in candidates:
            try:
                ours = tmp.is_file() and not tmp.is_symlink() and _sha(tmp.read_bytes()) == entry["new"]
            except OSError:
                ours = False  # unreadable: not provably ours, so leave it (M-6)
            if ours:
                try:
                    tmp.unlink()  # only a temp file with this run's exact bytes (O4)
                except OSError:
                    pass  # a temp that cannot go never blocks the rollback (C7)
    if not refused:
        try:
            _discard_journal(bundle, journal, parents)  # a retry syncs too (F2)
        except (Held, OSError) as exc:  # files are restored, journal kept (C7, L4)
            refused.append({"path": TOMBSTONE, "reason": str(exc)})
    return {"journal": True, "restored": restored, "refused": refused}


class ConcurrentEdit(Exception):
    """A file changed between planning and writing."""


_VALIDATOR = None


def _validator():
    """Load the vendored OKF validator once per process (#368 review 3, low)."""
    global _VALIDATOR  # noqa: PLW0603
    if _VALIDATOR is None:
        tool = Path(__file__).resolve().parent.parent / "tools" / "okf-conformance" / "validate.py"
        if not tool.is_file():
            return None
        import importlib.util  # noqa: PLC0415
        import sys as _sys  # noqa: PLC0415

        spec = importlib.util.spec_from_file_location("okf_conformance_validate", tool)
        module = importlib.util.module_from_spec(spec)
        _sys.modules.setdefault(spec.name, module)  # dataclasses look the module up by name
        spec.loader.exec_module(module)
        _VALIDATOR = module
    return _VALIDATOR


def _fallback_paths(bundle: Path) -> dict | None:
    """Count blocking validator findings before the declaration.

    W119: a path field resolves only through the v0.2 root fallback.
    E002: frontmatter does not parse, so its path fields were never checked.
    The bundle is resolved first, as validate.py main does: the checker skips
    every file whose resolved path is not inside its bundle, so a relative or
    symlinked --bundle would count nothing (#368 review 3, blocker 1).
    """
    module = _validator()
    if module is None:
        return None
    checker = module.Checker(bundle.resolve(), _dt.datetime.now(_dt.timezone.utc))
    checker.root_fallback = True  # what resolves today, before the declaration
    checker.run()
    counts = Counter(f.code for f in checker.findings if f.code in ("W119", "E002"))
    # The migration opens frontmatter on "---" with trailing blanks; the
    # validator needs an exact "---" line. A file the migration reads as a
    # concept but the validator reads as plain Markdown hides its path fields
    # from the W119 count, and a root read that way stays W125 (#368 review 4).
    fences = 0
    for path in bundle_files(bundle):
        try:
            text = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeError):
            continue  # unreadable files are held by the walk itself
        if _OPEN.match(text) and module.split_frontmatter(text.lstrip("\ufeff"))[0] == "absent":
            fences += 1
    return {"W119": counts["W119"], "E002": counts["E002"], "fence": fences}


_VERSION_LINE = re.compile(r"^okf_version:[^\n]*$", re.M)


def _declare_root(bundle: Path, plans: list, changed: list, held: list, ctx: dict) -> dict:
    """Declare okf_version "0.3" on the root index once every file conforms (#368).

    Declaring 0.3 is a promise about every file (OKF v0.3 section 8.1), so it
    happens only when no file is held. Only the okf_version line changes; the
    rest of the root frontmatter and the body are kept as they are.
    """
    root = bundle / "index.md"
    if set(ctx["steps"]) != set(STEPS):
        # A partial run leaves other steps undone, so it never declares (#368 review B1).
        return {"declared": False, "reason": "declare runs only when every step runs"}
    if held:
        return {"declared": False, "reason": f"{len(held)} held files; fix them, then run apply again"}
    pending = [plan[1] for plan in plans if plan[1] != "/index.md"]
    if pending:
        # The validator reads the files on disk, before this run's repairs. A
        # repaired file can carry a bare path the checker never saw, so declare
        # only on a run that changes nothing but the root (#368 review 3, blocker 2).
        return {"declared": False, "reason": f"{len(pending)} files change in this run; "
                "run apply again to declare once they are written"}
    if not root.is_file() or root.is_symlink():
        return {"declared": False, "reason": "no root index.md"}
    planned = next((i for i, plan in enumerate(plans) if plan[1] == "/index.md"), None)
    if planned is not None:
        text = plans[planned][3].decode("utf-8")
    else:
        raw = root.read_bytes()
        text = raw.decode("utf-8")
    block, body = split_frontmatter(text)
    if block is None:
        return {"declared": False, "reason": "the root index.md has no frontmatter"}
    try:
        meta = strict_read(block) or {}  # the same reader as every other file (#368 review 2, H2)
    except Exception as exc:  # noqa: BLE001 - any read failure refuses, never crashes
        return {"declared": False, "reason": f"the root frontmatter does not read: {type(exc).__name__}"}
    if not isinstance(meta, dict):
        return {"declared": False, "reason": "the root index.md frontmatter is not a mapping"}
    if meta.get("okf_version") == DECLARED:
        return {"declared": True, "already": True}
    if "okf_version" in meta and meta["okf_version"] not in ("0.2", 0.2, 0.3):  # 0.3 unquoted gets quoted
        return {"declared": False, "reason": f"unexpected okf_version {meta['okf_version']!r}; left as is"}
    license_id = meta.get("license")
    if not isinstance(license_id, str) or not sbc._SPDX_ID.fullmatch(license_id.strip()):
        # Section 8.1 asks the root for a license; the #368 done list needs one.
        # The migration never picks a license for the owner (#368 review 3, medium).
        return {"declared": False, "reason": "the root index.md has no license; add license: <SPDX id> "
                "(for example MIT), then run apply again"}
    found = _fallback_paths(bundle)
    if found is None:
        return {"declared": False, "reason": "the OKF validator is not installed next to this script"}
    if found["fence"]:
        return {"declared": False, "reason": f"{found['fence']} files open frontmatter with a '---' line that has "
                "trailing blanks, which the OKF validator does not read as frontmatter; write a plain '---', "
                "then run apply again"}
    if found["E002"]:
        return {"declared": False, "reason": f"{found['E002']} files have frontmatter the validator cannot parse "
                "(validator E002); fix them, then run apply again"}
    if found["W119"]:
        # Declaring 0.3 turns off the v0.2 root fallback (section 6.2), so a
        # bare path field would stop resolving (#368 review 2, blocker).
        return {"declared": False, "reason": f"{found['W119']} path fields resolve only through the v0.2 root "
                "fallback (validator W119); write them as /<path>, then run apply again"}
    line = f'okf_version: "{DECLARED}"'
    if "\r" in text:
        return {"declared": False, "reason": "the root index.md has CRLF line ends; declare it by hand"}
    if block.strip() and not re.match(r"[A-Za-z_]", block.lstrip()):
        # Flow style, a document marker or a comment first: never splice (#368 review H2).
        return {"declared": False, "reason": "the root frontmatter is not a plain key list; declare it by hand"}
    if _VERSION_LINE.search(block):
        if len(_VERSION_LINE.findall(block)) != 1:
            return {"declared": False, "reason": "okf_version appears more than once"}
        current = _VERSION_LINE.search(block).group(0)
        comment = re.search(r"\s+#.*$", current)  # an inline comment stays (#368 review 4)
        new_block = _VERSION_LINE.sub(lambda _m: line + (comment.group(0) if comment else ""), block)
    else:
        new_block = line + "\n" + block
    start = _OPEN.match(text).end()  # splice by position, never by search (H2)
    new_text = text[:start] + new_block + text[start + len(block):]
    try:
        after = strict_read(split_frontmatter(new_text)[0]) or {}
    except Exception:  # noqa: BLE001
        return {"declared": False, "reason": "the declaration would not parse; left as is"}
    expected = dict(meta, okf_version=DECLARED)
    if after != expected or split_frontmatter(new_text)[1] != body:
        return {"declared": False, "reason": "the declaration would change more than okf_version; left as is"}
    if planned is not None:
        path, rel, raw, _new, mode = plans[planned]
        plans[planned] = (path, rel, raw, new_text.encode("utf-8"), mode)
        record = next(r for r in changed if r["path"] == "/index.md")
        record["steps"].append("declare")
    else:
        plans.append((root, "/index.md", raw, new_text.encode("utf-8"), _mode(root)))
        changed.append({"path": "/index.md", "steps": ["declare"], "notes": []})
    return {"declared": True, "planned": True}


def run(bundle: Path, *, apply: bool, steps=STEPS, actor_map=None, now=None, fault=None,
        first: bool = False) -> dict:
    """Plan every file, then (with apply) write them all or none.

    ``fault`` is a test hook: a callable run after each replacement.
    ``first`` stops the plan at the first file that would change or be held,
    so a session-start check stays fast on a large bundle. It never applies.
    """
    ctx = {
        "steps": set(steps),
        "actor_map": actor_map or {},
        "now": now or _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "unmapped": Counter(),
        "unmapped_status": Counter(),
        "replaced_by": replaced_by(bundle) if "lifecycle" in set(steps) else {},
    }
    changed, held, by_step, plans = [], [], Counter(), []
    total = 0
    for path in bundle_files(bundle):
        total += 1
        rel = "/" + path.relative_to(bundle).as_posix()
        try:
            if path.is_symlink() or any((bundle / p).is_symlink() for p in path.relative_to(bundle).parents
                                        if p != Path(".")):
                raise Held("symbolic link: replacing it would turn it into a regular file")
            if path.stat().st_nlink > 1:
                raise Held("hard link: replacing it would split it from its other names")
            raw = path.read_bytes()
            if raw.startswith(b"\xef\xbb\xbf"):
                raise Held("file starts with a byte order mark")
            text = raw.decode("utf-8")
            new, record = migrate_text(rel, text, ctx)
            new.encode("utf-8")
        except Held as exc:
            held.append({"path": rel, "reason": str(exc)})
            if first:
                break
            continue
        except (UnicodeError, yaml.YAMLError, OSError, sbc.FrontmatterError, RecursionError,
                OverflowError, ValueError) as exc:  # a year-1 time with an offset overflows (M-4)
            held.append({"path": rel, "reason": f"{type(exc).__name__}: {str(exc).splitlines()[0][:120]}"})
            if first:
                break
            continue
        if new == text:
            continue
        changed.append(record)
        by_step.update(record["steps"])
        plans.append((path, rel, raw, new.encode("utf-8"), _mode(path)))
        if first:
            break
    # A quick check that found nothing walked every file, so it can still offer
    # the declaration to a bundle an earlier release migrated (#368 review H1).
    full_walk = not first or (not changed and not held)
    declare = None
    if "declare" in ctx["steps"] and full_walk:
        try:
            declare = _declare_root(bundle, plans, changed, held, ctx)
        except Exception as exc:  # noqa: BLE001 - the declaration never breaks plan, apply or detect
            declare = {"declared": False, "reason": f"declare check failed: {type(exc).__name__}"}
    if declare and declare.get("planned"):
        by_step.update(["declare"])
    report = {
        "bundle": str(bundle),
        "applied": False,
        "files": total,
        "changed": len(changed),
        "held": len(held),
        "by_step": dict(sorted(by_step.items())),
        "unmapped_authors": dict(ctx["unmapped"].most_common()),
        "unmapped_status": dict(ctx["unmapped_status"].most_common()),
        "changes": changed,
        "holds": held,
    }
    if declare is not None:
        report["declare"] = {k: v for k, v in declare.items() if k != "planned"}
    if first:
        report["quick"] = True
        return report
    if not apply:
        return report
    if not plans:
        # Nothing to write. Still report whether recall can read the bundle
        # (Codex 2026-12-07: a no-change apply skipped this check).
        held_paths = {h["path"] for h in held}
        report["retrieval_check"] = compare_views(retrieval_view(bundle, legacy=True),
                                                  retrieval_view(bundle, legacy=False), held_paths, {})
        report["applied"] = True
        return report

    held_paths = {h["path"] for h in held}
    repaired = {r["path"]: set(r.get("repaired") or []) for r in changed}
    before = retrieval_view(bundle, legacy=True)
    recall_before = _recall_probe(bundle)  # a recall that already failed is not the rewrite's doing
    try:
        _clear_tombstone(bundle)  # outside the try below: its cleanup removes the journal (H-1)
    except (Held, OSError) as exc:
        report["error"] = str(exc)
        return report
    try:
        journal = _journal_open(bundle, plans)
    except Held as exc:
        report["error"] = str(exc)
        return report
    except OSError as exc:
        # Nothing was replaced yet; _journal_open removed what it created (M4, C3).
        report["error"] = f"could not write the journal: {type(exc).__name__}: {exc}"
        return report
    try:
        for n, (path, rel, old, new, mode) in enumerate(plans):
            if fault:
                fault(path, "before")
            current = path.read_bytes() if path.exists() else None
            if current != old:
                raise ConcurrentEdit(f"{rel} changed after the plan was made")
            _mark_started(journal, n)
            _write_atomic(path, new, mode)
            if fault:
                fault(path, "after")
        after = retrieval_view(bundle, legacy=False)
        check = compare_views(before, after, held_paths, repaired)
        changed_paths = {r["path"] for r in changed}
        untouched = after.get("recall_path") and after["recall_path"] not in changed_paths
        if after.get("recall_error") and (not recall_before or not untouched):
            # The rewrite broke recall: it worked before, or it now fails on a
            # file this run wrote or for a reason that names no file (F1, M1).
            check["ok"] = False
            check["recall_broken_by_rewrite"] = True
    except Exception as exc:  # roll back on any failure, then report it
        report["error"] = f"{type(exc).__name__}: {exc}"
        report["rollback"] = recover(bundle, live_progress=True)
        return report
    report["retrieval_check"] = check
    if not check["ok"]:
        report["rollback"] = recover(bundle, live_progress=True)
        return report
    # Publish "committed" before the backups go, so an interrupted cleanup
    # is finished by recover, never rolled back half way (O2).
    # The marker is published by rename, so it is whole or absent (F6).
    try:
        _write_private(journal / "committed.tmp", b"ok\n")
        os.replace(journal / "committed.tmp", journal / "committed")
    except Exception as exc:  # no commit recorded: roll back, like any other failure (M-5)
        report["error"] = f"could not record the commit: {type(exc).__name__}: {exc}"
        report["rollback"] = recover(bundle, live_progress=True)
        return report
    report["applied"] = True  # the commit is recorded; recover will only finish cleanup (C5)
    try:
        _fsync_dir(journal)
        _discard_journal(bundle, journal, {p[0].parent for p in plans})
    except (OSError, Held) as exc:
        report["warning"] = f"migrated; journal cleanup is incomplete, run recover: {type(exc).__name__}: {exc}"
    report["applied"] = True
    return report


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


def retrieval_view(bundle: Path, *, legacy: bool) -> dict:
    """What the real Core readers return for every concept.

    ``legacy=True`` reads the way the old tools did (YAML, then the
    hand-written parser). ``legacy=False`` is the strict reader that recall
    and pack use. The view holds each concept's type, title, whether recall
    treats it as current, and its real one-hop pack in order.
    """
    concepts, errors = {}, {}
    for path in bundle_files(bundle):
        rel = "/" + path.relative_to(bundle).as_posix()
        try:
            meta, body = sbc.parse_frontmatter(path.read_text(encoding="utf-8"), lenient=legacy,
                                               require_canonical=not legacy)
        except (sbc.FrontmatterError, UnicodeDecodeError) as exc:
            # Index and log pages count too: a broken one is not recall-ready (F1).
            errors[rel] = str(exc).splitlines()[0][:120]
            continue
        if path.name in ("index.md", "log.md"):
            continue
        if not meta.get("type"):
            continue
        concepts[rel] = {"path": rel, "file": path, "meta": meta, "body": body}
    view = {}
    for rel, c in concepts.items():
        meta = c["meta"]
        view[rel] = {
            "type": meta.get("type"),
            "title": meta.get("title"),
            "current": _legacy_current(meta) if legacy else is_current(meta),
            "pack": sbc.pack_paths(rel, concepts, 1, 10**6),
        }
    recall_error = recall_path = None
    if not legacy:
        recall_error, recall_path = _recall_failure(bundle, concepts)
    return {"concepts": view, "errors": errors, "recall_error": recall_error, "recall_path": recall_path}


def _recall_probe(bundle: Path, concepts: dict | None = None) -> str | None:
    """Run the real recall, and the trust tier it reports, over the bundle (B1, F4)."""
    return _recall_failure(bundle, concepts)[0]


def _recall_failure(bundle: Path, concepts: dict | None = None) -> tuple[str | None, str | None]:
    """(error, bundle path of the file recall could not read, if it names one)."""
    try:
        import sbc_recall  # the real recall path, not a model of it
        sbc_recall.recall(bundle.resolve(), "okf-migrate-probe", "probes")
        for c in (concepts or {}).values():
            sbc.trust_tier(c["meta"])
    except sbc.FrontmatterError as exc:
        found = re.match(r"^(/.+?\.md): ", str(exc))
        rel = None
        if found:
            try:
                rel = "/" + Path(found.group(1)).relative_to(bundle.resolve()).as_posix()
            except ValueError:
                rel = None
        return f"FrontmatterError: {str(exc)[:100]}", rel
    except Exception as exc:  # noqa: BLE001
        return f"{type(exc).__name__}: {str(exc)[:100]}", None
    return None, None


def compare_views(before: dict, after: dict, held: set, repaired: dict) -> dict:
    """Equal outside held files, except fields the verified Core repair corrected."""
    diff, now_readable = [], []

    # A held file is not touched, so whether a strict reader can open it is
    # the same before and after. A file the legacy reader could not open has
    # no "before" to compare. Both are left out of every pack.
    skip = held | set(before["errors"])

    def visible(view):
        return {**view, "pack": [p for p in view["pack"] if p not in skip]}

    for rel in sorted(before["concepts"].keys() | after["concepts"].keys()):
        if rel in held:
            continue
        a, b = before["concepts"].get(rel), after["concepts"].get(rel)
        if a is None and b is not None and rel in before["errors"]:
            now_readable.append(rel)  # the legacy reader failed; now it reads
            continue
        if a is None or b is None:
            diff.append(rel)
            continue
        a, b = visible(a), visible(b)
        fixed = repaired.get(rel, set())
        if any(a[k] != b[k] for k in a if k not in fixed):
            diff.append(rel)
    unreadable = sorted(after["errors"])
    return {
        "concepts": len(after["concepts"]),
        "now_readable": now_readable[:50],
        "changed": diff[:50],
        "ok": not diff and not (set(unreadable) - held),
        "recall_ready": not unreadable and not after.get("recall_error"),
        "recall_error": after.get("recall_error"),
        "strict_unreadable": unreadable[:50],
    }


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
    for name in ("detect", "plan", "apply", "recover"):
        p = sub.add_parser(name)
        p.add_argument("--bundle", default=os.environ.get("SECOND_BRAIN_ROOT", "knowledge"))
        if name == "recover":
            continue
        p.add_argument("--steps", default=",".join(STEPS), help="comma list of " + ",".join(STEPS))
        p.add_argument("--actor-map", help="JSON object mapping legacy author names to actor ids")
        p.add_argument("--now", help="timestamp for carried-forward events (default: now, UTC)")
        p.add_argument("--summary", action="store_true", help="omit per-file lists from the report")
        if name == "detect":
            p.add_argument("--quick", action="store_true",
                           help="stop at the first file that needs the migration (for session-start hooks)")
    args = ap.parse_args(argv)
    if yaml is None:
        print(json.dumps({"error": "PyYAML is required: pip install pyyaml"}))
        return 2
    bundle = Path(args.bundle)
    if not bundle.is_dir():
        print(json.dumps({"error": f"bundle not found: {bundle}"}))
        return 2
    if args.cmd == "recover":
        try:
            with bundle_lock(bundle):
                result = recover(bundle)
        except Held as exc:
            print(json.dumps({"error": str(exc)}))
            return 4
        print(json.dumps(result, indent=2))
        return 0 if not result["refused"] else 1
    steps = [s for s in args.steps.split(",") if s]
    unknown = set(steps) - set(STEPS)
    if unknown:
        print(json.dumps({"error": f"unknown steps {sorted(unknown)}"}))
        return 2
    if (bundle / JOURNAL).exists():
        print(json.dumps({"error": f"{JOURNAL} exists from an interrupted run: run recover first"}))
        return 4
    if args.now and not _valid_moment(args.now):
        print(json.dumps({"error": f"--now is not a valid ISO-8601 time: {args.now}"}))
        return 2
    actor_map = load_actor_map(args.actor_map)
    try:
        with (bundle_lock(bundle) if args.cmd == "apply" else contextlib.nullcontext()):
            report = run(bundle, apply=args.cmd == "apply", steps=steps, actor_map=actor_map, now=args.now,
                         first=args.cmd == "detect" and args.quick)
    except Held as exc:
        print(json.dumps({"error": str(exc)}))
        return 4
    if args.cmd == "detect":
        print(json.dumps({"needs_migration": report["changed"] > 0, "files": report["changed"],
                          "held": report["held"], "by_step": report["by_step"],
                          "quick": bool(report.get("quick")),
                          **({"declare": report["declare"]} if "declare" in report else {})}))
        return 10 if report["changed"] else 0
    if args.summary:
        report = {k: v for k, v in report.items() if k not in ("changes", "holds")} | {
            "hold_reasons": dict(Counter(re.sub(r"\d+", "N", h["reason"])[:80] for h in report["holds"]).most_common(10))
        }
    print(json.dumps(report, indent=2, default=str))
    if report.get("error") or report.get("rollback") or report.get("warning"):
        return 3  # a cleanup warning needs `recover` before the next apply (L3)
    check = report.get("retrieval_check") or {}
    if report["held"] or check.get("recall_ready") is False:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
