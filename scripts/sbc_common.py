#!/usr/bin/env python3
"""Deterministic helpers: init bundle, write concept, pack, validate."""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None

sys.path.insert(0, str(Path(__file__).resolve().parent))
from okf_v03 import dump_frontmatter as _okf_dump_frontmatter, quote as _okf_quote  # noqa: E402
from okf_edges import body_link_targets, edge_target, encode_target, mirror_body, strip_mirror, transition_links  # noqa: E402
from okf_lifecycle import RECORD_KEY, STATUS_MAP, superseded_by, write_status  # noqa: E402
import okf_rank  # noqa: E402


OWNED_TYPES = {
    "Concept": "concepts",
    "ContextPack": "packs",
    "TypedEdge": "packs",
    "AgentIdentity": "identities",
    "WriteEvent": "write-events",
}

DEFAULT_WINDOW_TOKENS = 128_000
PACK_BUDGET_DENOMINATOR = 4
TINY_HOPS = 1
TINY_MAX_NODES = 8
LEAD_MAX = 8



def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def slugify(title: str) -> str:
    s = str(title).lower().strip()  # number titles (#363 F10)
    s = re.sub(r"[^a-z0-9]+", "-", s)
    return s.strip("-") or "untitled"


class FrontmatterError(ValueError):
    """Frontmatter that a standard YAML parser cannot read (OKF v0.3 E002)."""


def frontmatter_hint() -> str:
    if yaml is None:
        return "install PyYAML in the Python environment running Core"
    return "run: sbc_common.py repair-frontmatter --bundle <bundle>"


_OPENING_FENCE = re.compile(r"\A\ufeff?---[ \t]*\r?$", re.MULTILINE)
_FENCE = re.compile(r"^---[ \t]*\r?$", re.MULTILINE)
_SURROGATE = re.compile(r"[\ud800-\udfff]")
_SURROGATE_ESCAPE = re.compile(r"\\(?:u|U0000)[dD][89a-fA-F]")
# Consume escaped backslashes so a literal "\\ud83d\\ude80" stays literal.
_PAIR = re.compile(r"\\\\|\\(?:u|U0000)([dD][89aAbB][\da-fA-F]{2})"
                   r"\\(?:u|U0000)([dD][c-fC-F][\da-fA-F]{2})", re.ASCII)


if yaml is not None:
    class _OKFLoader(yaml.SafeLoader):
        """OKF keeps implicit dates and timestamps as strings."""

    _OKFLoader.yaml_implicit_resolvers = {
        ch: [(tag, rx) for tag, rx in entries if tag != "tag:yaml.org,2002:timestamp"]
        for ch, entries in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }


    class _LegacyLoader(_OKFLoader):
        """Check whether combining UTF-16 escapes would collapse distinct field names."""

        def construct_mapping(self, node, deep=False):
            mapping = super().construct_mapping(node, deep=deep)
            normalized_keys = set()
            for key in mapping:
                if isinstance(key, str) and _SURROGATE.search(key):
                    normalized = key.encode("utf-16-le", "surrogatepass").decode("utf-16-le")
                    if normalized in mapping or normalized in normalized_keys:
                        raise FrontmatterError(
                            f"Unicode repair would create a duplicate mapping key at line {node.start_mark.line + 1}; "
                            "resolve the conflicting keys manually"
                        )
                    normalized_keys.add(normalized)
            return mapping


def _load_okf_yaml(block: str, *, check_legacy_keys: bool = False):
    try:
        return yaml.load(block, Loader=_LegacyLoader if check_legacy_keys else _OKFLoader)
    except FrontmatterError:
        raise
    except (ValueError, OverflowError) as exc:
        raise FrontmatterError(f"invalid YAML scalar: {exc}") from exc


def _join_pair(match: re.Match) -> str:
    if match[1] is None:
        return match[0]
    high, low = int(match[1], 16), int(match[2], 16)
    return chr(0x10000 + ((high - 0xD800) << 10) + low - 0xDC00)


def _normalize_legacy_unicode(block: str) -> tuple[str, list[int]]:
    """Repair only decoded surrogate pairs inside double-quoted YAML tokens."""
    if not _SURROGATE_ESCAPE.search(block):
        return block, []
    pieces, lines = [], []
    start = 0
    for token in yaml.scan(block):
        if not isinstance(token, yaml.ScalarToken) or token.style != '"' or not _SURROGATE.search(token.value):
            continue
        line = token.start_mark.line + 1
        try:
            normalized = token.value.encode("utf-16-le", "surrogatepass").decode("utf-16-le")
        except UnicodeDecodeError as exc:
            raise FrontmatterError(
                f"unpaired Unicode surrogate at line {line}; replace the invalid escape with the intended character"
            ) from exc
        left, right = token.start_mark.index, token.end_mark.index
        spelling = _PAIR.sub(_join_pair, block[left:right])
        # YAML also permits line continuations between escapes. In that case
        # re-quote only this token from its verified value, retaining any anchor.
        if yaml.safe_load(spelling) != normalized:
            spelling = _okf_quote(normalized)
        pieces.extend((block[start:left], spelling))
        start = right
        lines.append(line)
    if lines:
        _load_okf_yaml(block, check_legacy_keys=True)
    pieces.append(block[start:])
    return "".join(pieces), lines


def _frontmatter_bounds(text: str) -> tuple[int, int, int] | None:
    opening = _OPENING_FENCE.match(text)
    if opening is None:
        return None
    closing = _FENCE.search(text, opening.end())
    if closing is None:
        raise FrontmatterError("frontmatter is missing its closing --- line")
    return opening.end(), closing.start(), closing.end()


def parse_frontmatter(text: str, *, lenient: bool = False, require_canonical: bool = False) -> tuple[dict, str]:
    """Split and parse frontmatter.

    Invalid YAML raises FrontmatterError. ``lenient=True`` falls back to the
    hand-written parser for explicit recovery (planning-board#363).
    """
    bounds = _frontmatter_bounds(text)
    if bounds is None:
        return {}, text
    start, end, body_start = bounds
    block, body = text[start:end], text[body_start:].lstrip("\r\n")
    if yaml:
        try:
            block, legacy_lines = _normalize_legacy_unicode(block)
            if require_canonical and legacy_lines:
                raise FrontmatterError(f"legacy Unicode surrogate pair at line {legacy_lines[0]}")
            meta = _load_okf_yaml(block)
        except yaml.YAMLError as exc:
            if lenient:
                return _parse_frontmatter_naive(block), body
            mark = getattr(exc, "problem_mark", None)
            where = f" at line {mark.line + 1}" if mark is not None else ""
            problem = getattr(exc, "problem", None) or str(exc).splitlines()[0]
            raise FrontmatterError(f"invalid YAML{where}: {problem}") from exc
        if meta is None and all(not line.strip() or line.lstrip().startswith("#") for line in block.splitlines()):
            return {}, body
        if not isinstance(meta, dict):
            if lenient:
                return _parse_frontmatter_naive(block), body
            raise FrontmatterError("frontmatter is not a YAML mapping")
        if require_canonical:
            _check_core_strings(block, meta)
        return meta, body
    if not lenient:
        raise FrontmatterError("PyYAML is required for strict frontmatter parsing")
    return _parse_frontmatter_naive(block), body


# The old Core CLI wrote these schema-defined strings verbatim. A successful
# YAML parse alone cannot distinguish 007 from 7, or a literal # from a comment.
_STRING_FIELDS = {"title", "author", "description", "status", "timestamp"}
_INLINE_HASH = re.compile(r"[ \t]+#")
_LEGACY_STAMP = re.compile(r"^timestamp: [0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\r?\nauthor: ", re.M)


def _ambiguous_hash(field: str, line: int) -> FrontmatterError:
    return FrontmatterError(
        f"ambiguous # in {field} at line {line}; quote the intended string "
        "and leave any YAML comment outside the quotes"
    )


def _has_string_fields(meta: dict) -> bool:
    tags = meta.get("tags", [])
    return (isinstance(tags, list) and all(isinstance(tag, str) for tag in tags)
            and all(isinstance(meta[k], str) for k in _STRING_FIELDS.intersection(meta)))


def _check_core_strings(block: str, meta: dict) -> None:
    """Diagnose ambiguous Core fields during strict preflight."""
    if not isinstance(meta, dict) or not isinstance(meta.get("type"), str) or meta["type"] not in OWNED_TYPES:
        return
    # The old writer put an unquoted UTC timestamp immediately before author.
    # That layout warrants checking, but cannot establish where a comment starts.
    check_types = not _has_string_fields(meta) or _LEGACY_STAMP.search(block) is not None
    if not check_types and not _INLINE_HASH.search(block):
        return
    # Inspect tags without constructing dates. OKF accepts date-looking
    # timestamps, but an ordinary YAML reader must still get strings for tags.
    root = yaml.compose(block, Loader=yaml.SafeLoader)
    seen = set()
    for key, node in root.value:
        field = key.value
        if field == "tags":
            if not isinstance(node, yaml.SequenceNode):
                raise FrontmatterError(f"tags at line {node.start_mark.line + 1} must be a list of strings; review manually")
            items = node.value
        elif isinstance(field, str) and field in _STRING_FIELDS:
            items = [node]
        else:
            continue
        if field in seen:
            raise FrontmatterError(f"duplicate {field} at line {key.start_mark.line + 1}; select the intended value manually")
        seen.add(field)
        for item in items:
            line = item.start_mark.line + 1
            if not isinstance(item, yaml.ScalarNode):
                raise FrontmatterError(f"{field} at line {line} must contain strings; quote the intended value manually")
            start, end = item.start_mark.index, item.end_mark.index
            # The old CLI accepted an independent --body. Even an exact copy
            # of a heading or actor line cannot identify an inline comment.
            if item.style is None and _INLINE_HASH.match(block, end):
                raise _ambiguous_hash(field, line)
            if not check_types:
                continue
            spelling = block[start:end]
            is_string = item.tag == "tag:yaml.org,2002:str" or (
                field == "timestamp" and item.tag == "tag:yaml.org,2002:timestamp"
            )
            plain = item.style is None and spelling == item.value and bool(spelling)
            if not plain and (not is_string or item.style is None):
                raise FrontmatterError(f"ambiguous {field} at line {line}; quote the intended string manually")
            if not is_string:
                raise FrontmatterError(f"legacy string spelling in {field} at line {line}; quote the intended value")
    if not _has_string_fields(meta):
        raise FrontmatterError("inherited or ambiguous Core string field; quote the intended strings manually")


# Every legacy write/init/index has a bare UTC timestamp. The current writer
# quotes it. This identifies records needing the stronger check, never values.
_RAW_CLOCK = re.compile(r"^timestamp: (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\r?$", re.M)
_CLI_FIELDS = {
    ("type", "title", "status", "timestamp", "author"),
    ("type", "title", "timestamp"),
    ("okf_version", "title", "description", "timestamp"),
}


def _cannot_verify(detail: str) -> FrontmatterError:
    return FrontmatterError(f"{detail}. Verify the complete original metadata and re-emit it with the current "
                            "serializer (quote literal strings). File held for owner review")


def _repair_flat_cli(source: str) -> tuple[str, list[str]]:
    """Recover only fixed, flat CLI records with one literal string per line."""
    expected = {}
    lines = source.split("\n")
    changed = []
    crlf = source.endswith("\r\n")
    for number, line in enumerate(lines[1:-1], 2):
        if line.endswith("\r") != crlf:
            raise _cannot_verify(f"ambiguous carriage return or mixed line ending at line {number}")
        key, sep, value = line.removesuffix("\r").partition(": ")
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) or key in expected:
            raise _cannot_verify(f"ambiguous legacy field or list boundary at line {number}")
        if _INLINE_HASH.search(value):
            raise _ambiguous_hash(key, number)
        # YAML properties, quoting, escapes, block/flow syntax, whitespace
        # boundaries and continuations can have two distinct interpretations.
        if (not re.fullmatch(r"[\w./+\-][\w ./:,+#\-]*", value)
                or value.endswith(" ") or value.startswith("- ")):
            raise _cannot_verify(f"ambiguous legacy spelling of {key} at line {number}")
        expected[key] = value
    if tuple(expected) not in _CLI_FIELDS:
        raise _cannot_verify("legacy key sequence or optional list boundaries are ambiguous")
    if tuple(expected) == ("type", "title", "timestamp") and expected["type"] != "Index":
        raise _cannot_verify("unrecognized legacy catalog index")
    if "okf_version" in expected and expected["okf_version"] != "0.2":
        raise _cannot_verify("unrecognized legacy index version")
    if "type" in expected and expected["type"] not in OWNED_TYPES and expected["type"] != "Index":
        raise _cannot_verify("unrecognized Core record type")
    # The legacy CLI supplied every field in these layouts as a string.
    # Independently decode each spelling, quoting only fields needing it.
    for i, (key, value) in enumerate(expected.items(), 1):
        if key == "timestamp":
            continue
        try:
            decoded = yaml.safe_load("v: " + value)["v"]
        except (yaml.YAMLError, ValueError, OverflowError):
            decoded = None
        if decoded != value:
            lines[i] = lines[i].replace(": " + value, ": " + _okf_quote(value), 1)
            changed.append(key)
    if changed:
        # Use current writer syntax for the verified timestamp on migration.
        i = list(expected).index("timestamp") + 1
        value = expected["timestamp"]
        lines[i] = lines[i].replace(value, _okf_quote(value), 1)
        changed.append("timestamp")
    proposed = "\n".join(lines)
    try:
        actual = _load_okf_yaml(proposed)
        matches = actual == expected and (not changed or yaml.safe_load(proposed) == expected)
    except (yaml.YAMLError, ValueError, OverflowError):
        matches = False
    if not matches:
        raise _cannot_verify("strict parse differs from the complete original string mapping")
    return proposed, changed


def _unicode_graph(block: str, *, normalize: bool) -> str:
    """Include all tagged nodes, mapping entries, list order and alias references."""
    root = yaml.compose(block, Loader=_OKFLoader)
    if normalize:
        pending, seen = [root], set()
        while pending:
            node = pending.pop()
            if node in seen:
                continue
            seen.add(node)
            if isinstance(node, yaml.MappingNode):
                pending.extend(child for pair in node.value for child in pair)
            elif isinstance(node, yaml.SequenceNode):
                pending.extend(node.value)
            elif _SURROGATE.search(node.value):
                node.value = node.value.encode("utf-16-le", "surrogatepass").decode("utf-16-le")
    return yaml.serialize(root, allow_unicode=True)


def repair_frontmatter_text(text: str, *, normalized_lines: list[int] | None = None) -> tuple[str, list[str]]:
    bounds = _frontmatter_bounds(text)
    if bounds is None:
        return text, []
    if yaml is None:
        raise FrontmatterError("PyYAML is required to verify frontmatter repairs")
    start, end, body_start = bounds
    source = text[start:end]
    cli_prefix = source.startswith(("\ntype: ", "\nokf_version: "))
    # A fence can itself have been part of an old CLI argument. Never choose
    # between possible record boundaries using the Markdown body as evidence.
    if cli_prefix and _FENCE.search(text, body_start) and _RAW_CLOCK.search(text, start):
        raise _cannot_verify("multiple possible legacy closing fences")
    if cli_prefix and _RAW_CLOCK.search(source):
        proposed, fields = _repair_flat_cli(source)
        return text[:start] + proposed + text[end:], fields

    # Outside the proven legacy layouts, authored YAML is authoritative.
    # Only the verified Unicode token repair may change its bytes.
    try:
        normalized, changed = _normalize_legacy_unicode(source)
    except (FrontmatterError, yaml.YAMLError) as exc:
        raise _cannot_verify(f"strict source mapping unavailable ({exc})") from exc
    if not changed:
        try:
            parse_frontmatter(text, require_canonical=True)
        except FrontmatterError as exc:
            raise _cannot_verify(f"strict source mapping unavailable ({exc})") from exc
        return text, []
    new = text[:start] + normalized + text[end:]
    parse_frontmatter(new, require_canonical=True)
    if _unicode_graph(source, normalize=True) != _unicode_graph(normalized, normalize=False):
        raise _cannot_verify("Unicode repair changes the complete typed YAML mapping")
    if normalized_lines is not None:
        normalized_lines.extend(changed)
    return new, []


def _legacy_value(raw: str) -> str:
    value = raw.strip()
    if value.startswith('"') and value.endswith('"'):
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError as exc:
            if _SURROGATE_ESCAPE.search(value):
                raise FrontmatterError("invalid Unicode escape in legacy quoted value") from exc
        else:
            if _SURROGATE.search(decoded):
                raise FrontmatterError("unpaired Unicode surrogate; replace the invalid escape with the intended character")
            return decoded
    if value.startswith("'") and value.endswith("'"):
        return value[1:-1].replace("''", "'")
    return value


def _parse_frontmatter_naive(block: str) -> dict:
    """Parse simple YAML frontmatter without PyYAML.

    Supports scalars, string lists, and list-of-dicts used for typed links:
      links:
        - target: /concepts/northstar.md
          rel: related_to
    """
    meta: dict = {}
    key: str | None = None
    acc: list | None = None
    current: dict | None = None
    for raw in block.splitlines():
        if not raw.strip():
            continue
        if re.match(r"^[A-Za-z0-9_]+:\s*$", raw):
            key = raw.split(":", 1)[0].strip()
            acc = []
            current = None
            meta[key] = acc
            continue
        if key is not None and acc is not None and raw.startswith("  - "):
            rest = raw[4:].strip()
            if ":" in rest and not rest.startswith(('"', "'")):
                current = {}
                k, v = rest.split(":", 1)
                current[k.strip()] = _legacy_value(v)
                acc.append(current)
            else:
                current = None
                acc.append(_legacy_value(rest))
            continue
        if key is not None and current is not None and raw.startswith("    "):
            if ":" in raw:
                k, v = raw.strip().split(":", 1)
                current[k.strip()] = _legacy_value(v)
            continue
        if ":" in raw and not raw.startswith(" "):
            key = None
            acc = None
            current = None
            k, v = raw.split(":", 1)
            val = _legacy_value(v)
            if v.strip().lower() == "true":
                meta[k.strip()] = True
            elif v.strip().lower() == "false":
                meta[k.strip()] = False
            else:
                meta[k.strip()] = val
    return meta


def dump_frontmatter(meta: dict) -> str:
    """Quote every scalar that YAML would misread (see okf_v03.yaml_scalar)."""
    return _okf_dump_frontmatter(meta)


def resolve_bundle(raw: str | None) -> Path:
    value = (raw or os.environ.get("SECOND_BRAIN_ROOT") or "knowledge").strip()
    p = Path(value)
    if p.exists() and p.is_dir():
        return p
    p.mkdir(parents=True, exist_ok=True)
    return p


def resolve_author(explicit: str | None) -> str:
    author = (explicit or os.environ.get("SECOND_BRAIN_IDENTITY") or "").strip()
    if not author:
        print(
            json.dumps(
                {
                    "error": "claim an identity first",
                    "hint": "pass --author or set SECOND_BRAIN_IDENTITY",
                }
            )
        )
        raise SystemExit(1)
    return author


def bundle_root(path: Path) -> Path:
    p = Path(path)
    if p.exists() and p.is_dir():
        return p
    p.mkdir(parents=True, exist_ok=True)
    return p


def write_concept(path: Path, meta: dict, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(meta.get("links"), list):
        # #369: both target and to for one release, and a body link per in-bundle edge.
        meta = dict(meta)
        meta["links"] = transition_links(meta["links"])
        body, _ = mirror_body(body, meta["links"])
    content = dump_frontmatter(meta) + "\n" + body.rstrip() + "\n"
    path.write_text(content, encoding="utf-8")
    return path


def catalog_index(bundle: Path, folder: str, title: str) -> None:
    d = bundle / folder
    d.mkdir(parents=True, exist_ok=True)
    idx = d / "index.md"
    if not idx.exists():
        # OKF v0.3 section 8: an index below the bundle root has no frontmatter (#364).
        idx.write_text(f"# {title}\n\nCatalog of `{folder}` concepts.\n", encoding="utf-8")


def append_log(bundle: Path, line: str) -> None:
    """Add a dated entry to log.md: no frontmatter, newest date first (OKF v0.3 section 9, #364)."""
    log = bundle / "log.md"
    stamp = now_iso()
    day = stamp[:10]
    entry = f"- {stamp} {line}"
    if not log.exists():
        log.write_text(f"# Log\n\n## {day}\n\n{entry}\n", encoding="utf-8")
        return
    text = log.read_text(encoding="utf-8")
    heading = f"## {day}"
    found = re.search(rf"^{re.escape(heading)}[ \t]*$", text, re.M)  # a whole line, not a substring
    if found:
        head, rest = text[:found.start()], text[found.end():].lstrip("\r\n")
        text = f"{head}{heading}\n\n{entry}\n{rest}"
    else:
        match = re.search(r"^## \d{4}-\d{2}-\d{2}\s*$", text, re.M)
        cut = match.start() if match else len(text)
        before = text[:cut].rstrip("\n") + "\n\n"
        text = f"{before}{heading}\n\n{entry}\n\n{text[cut:]}".rstrip("\n") + "\n"
    log.write_text(text, encoding="utf-8")


def emit_write_event(bundle: Path, *, author: str, typ: str, dest: Path, host: str) -> Path | None:
    if typ == "WriteEvent":
        return None
    rel = "/" + str(dest.relative_to(bundle)).replace("\\", "/")
    event_id = f"{int(datetime.now(timezone.utc).timestamp())}-{secrets.token_hex(3)}"
    ev = bundle / "write-events" / f"{event_id}.md"
    write_concept(
        ev,
        {
            "type": "WriteEvent",
            "title": f"write {typ} {dest.name}",
            "status": "stable",
            RECORD_KEY: "recorded",
            "tags": ["write-event", typ.lower()],
            "generated": {"by": author, "at": now_iso()},
            "links": [{"target": rel, "rel": "documents"}],
        },
        (
            f"# Write {typ}\n\n"
            f"- actor: `{author}`\n"
            f"- host: `{host}`\n"
            f"- path: `{rel}`\n"
            f"- type: `{typ}`\n"
        ),
    )
    catalog_index(bundle, "write-events", "Write Events")
    return ev


_MEANING_SKIP = {"generated", "verified", "timestamp", "author"}


def carry_trust(dest: Path, meta: dict, body: str, author: str) -> dict:
    """Set generated {by, at} (OKF v0.3 section 5.2, #365).

    generated.at moves only when the meaning changes. Saving the same
    content again, or recording a review, keeps it, so earlier reviews stay
    current. Existing verified events and x- keys are kept.
    """
    previous, old_body = {}, None
    if dest.exists():
        previous, old_body = parse_frontmatter(dest.read_text(encoding="utf-8"))
    same = (
        old_body is not None
        and old_body.strip() == body.strip()
        and {k: v for k, v in previous.items() if k not in _MEANING_SKIP and not str(k).startswith("x-")}
        == {k: v for k, v in meta.items() if k not in _MEANING_SKIP and not str(k).startswith("x-")}
    )
    old_gen = previous.get("generated") if isinstance(previous.get("generated"), dict) else None
    events = previous.get("verified") if isinstance(previous.get("verified"), list) else []
    if same and old_gen and old_gen.get("at"):
        meta["generated"] = old_gen
    else:
        meta["generated"] = {"by": author, "at": _after_events(now_iso(), events)}
    for key, value in previous.items():
        if key == "verified" and isinstance(value, list):
            meta["verified"] = value
        elif str(key).startswith("x-") and key not in meta:
            meta[key] = value
    keep = {}
    legacy_verified = previous.get("verified")
    if legacy_verified is not None and not isinstance(legacy_verified, list):
        keep["verified"] = legacy_verified  # true, or a note (#363 round 10 F2)
    if not isinstance(previous.get("generated"), dict):
        for key in ("timestamp", "author"):  # legacy provenance (round 11 L5)
            if previous.get(key) not in (None, "") and key not in meta:
                keep[key] = previous[key]
    if keep:
        existing = meta.get("x-sbc-legacy")
        if existing is not None and not isinstance(existing, dict):
            # Never drop or reshape a value someone else put there (round 12 F3).
            raise ValueError("x-sbc-legacy is not a mapping; fix it by hand before writing")
        legacy = dict(existing or {})
        for key, value in keep.items():
            old = legacy.get(key, value)
            if type(old) is not type(value) or old != value:  # true is not 1 (round 11 L2)
                raise ValueError(f"{key} holds a legacy value that x-sbc-legacy already holds differently")
            legacy[key] = value
        meta["x-sbc-legacy"] = legacy
        if not isinstance(meta.get("verified"), list):
            meta.pop("verified", None)
    return meta


def _after_events(at: str, events: list) -> str:
    """A content change must make every earlier review stale (#365 review).

    Times have one-second resolution. A review and an edit inside the same
    second would otherwise share a timestamp, and an event "at or after"
    generated.at keeps counting. Move generated.at past the newest event.
    """
    moment = _parse_moment(at)
    latest = None
    for event in events:
        when = _parse_moment(event.get("at")) if isinstance(event, dict) else None
        if when is not None and (latest is None or when > latest):
            latest = when
    if moment is None or latest is None or latest < moment:
        return at
    # Convert to UTC before writing Z (round 13 M4).
    return (latest + timedelta(seconds=1)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


TIERS = ("human-reviewed", "machine-confirmed", "unverified")


def trust_tier(meta: dict) -> str:
    """OKF v0.3 section 5.3: only events at or after generated.at count."""
    gen = meta.get("generated")
    gen_at = _parse_moment(gen.get("at")) if isinstance(gen, dict) else None
    current = []
    events = meta.get("verified")
    for event in events if isinstance(events, list) else []:
        if not isinstance(event, dict) or not event.get("by") or not event.get("at"):
            continue
        at = _parse_moment(event["at"])
        if at is None or (gen_at is not None and at < gen_at):
            continue
        current.append(str(event["by"]))
    if any(by.startswith("human:") for by in current):
        return "human-reviewed"
    if current:
        return "machine-confirmed"
    return "unverified"


def _parse_moment(value):
    text = str(value or "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        text += "T00:00:00+00:00"
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def cmd_verify(args) -> int:
    """Record a review as a verified event. Never moves generated.at."""
    author = resolve_author(getattr(args, "author", "") or None)
    by = args.by or author
    if by.startswith("human:") and by != author:
        print(json.dumps({"ok": False, "error": f"verified.by must be the session identity; {by} is not it",
                          "hint": "identity is self-asserted: a person signs with SECOND_BRAIN_IDENTITY=human:<id>"}))
        return 1
    if by != author:
        print(json.dumps({"ok": False, "error": f"verified.by must be the session actor {author}"}))
        return 1
    bundle = resolve_bundle(args.bundle)
    dest = bundle / args.path.lstrip("/")
    if not dest.resolve().is_relative_to(bundle.resolve()):
        print(json.dumps({"ok": False, "error": "path is outside the bundle"}))  # round 11 M4
        return 1
    meta, body = parse_frontmatter(dest.read_text(encoding="utf-8"))
    if any(v is None for k, v in meta.items() if k != "verified"):  # verified: null is no review yet (round 12 F2)
        # The writer drops null keys; okf_migrate keeps them under x-sbc-legacy (round 11 M3).
        print(json.dumps({"ok": False, "error": "frontmatter has null keys the writer would drop",
                          "hint": "run okf_migrate.py apply first"}))
        return 1
    current = meta.get("verified")
    if current not in (None, []) and not isinstance(current, list):
        # A legacy value (true, a note) is never overwritten; migrate it first (#363).
        print(json.dumps({"ok": False, "error": "verified holds a legacy value",
                          "hint": "run okf_migrate.py apply, which keeps it under x-sbc-legacy"}))
        return 1
    events = list(current or [])
    events.append({"by": by, "at": now_iso()})
    meta["verified"] = events
    write_concept(dest, meta, body)
    print(json.dumps({"ok": True, "path": str(dest), "tier": trust_tier(meta)}))
    return 0


def _bundle_target(raw: str) -> str:
    return "/" + raw.strip().lstrip("/")


def retire_concept(bundle: Path, rel: str, *, replacement: str | None, reason: str, author: str) -> dict:
    """Keep the file, mark it deprecated, point at the replacement (OKF 5.4, #366).

    The definition, links and verified history stay. A legacy
    ``truth_state: superseded`` is dropped once ``superseded_by`` says the same.
    """
    dest = bundle / rel.lstrip("/")
    meta, body = parse_frontmatter(dest.read_text(encoding="utf-8"))
    old = meta.get("status")
    if isinstance(old, str) and old not in ("stable", "deprecated", "draft") and RECORD_KEY not in meta:
        meta[RECORD_KEY] = old
    meta["status"] = "deprecated"
    if replacement:
        meta["superseded_by"] = replacement
        if meta.get("truth_state") in ("superseded", "archived"):
            meta.pop("truth_state")
        if replacement not in body_link_targets(body, rel):
            label = Path(replacement).stem
            body = body.rstrip("\n") + f"\n\nSuperseded by [{label}]({encode_target(replacement)})."
            if reason:
                body += f" {reason.strip()}"
            body += "\n"
    elif reason:
        body = body.rstrip("\n") + f"\n\nRetired: {reason.strip()}\n"
    meta = carry_trust(dest, meta, body, author)
    write_concept(dest, meta, body)
    append_log(bundle, f"retired {rel}" + (f" superseded_by {replacement}" if replacement else ""))
    return {"path": rel, "superseded_by": replacement}


def cmd_retire(args) -> int:
    author = resolve_author(getattr(args, "author", "") or None)
    bundle = resolve_bundle(args.bundle)
    rel = _bundle_target(args.path)
    replacement = _bundle_target(args.superseded_by) if args.superseded_by else None
    if replacement and not (bundle / replacement.lstrip("/")).is_file():
        print(json.dumps({"ok": False, "error": f"replacement not found: {replacement}"}))
        return 1
    out = retire_concept(bundle, rel, replacement=replacement, reason=args.reason, author=author)
    print(json.dumps({"ok": True, **out}))
    return 0


def cmd_move(args) -> int:
    """Move or rename: the concept goes to the new path, a tombstone stays (OKF 5.4)."""
    author = resolve_author(getattr(args, "author", "") or None)
    bundle = resolve_bundle(args.bundle)
    old, new = _bundle_target(args.path), _bundle_target(args.to)
    src, dst = bundle / old.lstrip("/"), bundle / new.lstrip("/")
    if dst.exists():
        print(json.dumps({"ok": False, "error": f"target exists: {new}"}))
        return 1
    text = src.read_text(encoding="utf-8")
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(text, encoding="utf-8")
    meta, _ = parse_frontmatter(text)
    title = str(meta.get("title") or Path(old).stem)
    stub = {"type": meta.get("type") or "Concept", "title": title, "status": "deprecated", "superseded_by": new}
    body = f"# {title}\n\nMoved to [{Path(new).stem}]({encode_target(new)}).\n"
    stub = carry_trust(src, stub, body, author)
    stub.pop("verified", None)  # the reviews belong to the moved concept
    write_concept(src, stub, body)
    append_log(bundle, f"moved {old} to {new}")
    print(json.dumps({"ok": True, "from": old, "to": new}))
    return 0


_SPDX_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+-]*(?: (?:AND|OR|WITH) [A-Za-z0-9][A-Za-z0-9.+-]*)*")


def cmd_init(args) -> int:
    bundle = resolve_bundle(args.bundle)
    catalogs = args.catalogs.split(",") if args.catalogs else []
    root = bundle / "index.md"
    if not _SPDX_ID.fullmatch(args.license or ""):
        print(json.dumps({"ok": False, "error": f"--license must be an SPDX id, got {args.license!r}"}))
        return 2
    note = None
    if root.exists():
        # OKF v0.3 section 8.1: keep the root frontmatter and body on
        # regeneration. Only missing title and description are added, as new
        # lines at the end of the block; nothing else is rewritten, and
        # okf_version is never raised here (okf_migrate declares it, #368).
        text = root.read_bytes().decode("utf-8")  # raw: read_text would hide CRLF line ends
        meta, _body = parse_frontmatter(text)
        # Only keys that are absent; an empty value is the owner's (review 2, H1).
        missing = {k: v for k, v in (("title", args.title), ("description", args.description or args.title))
                   if k not in meta}
        bounds = _frontmatter_bounds(text)
        block = text[bounds[0]:bounds[1]] if bounds else ""
        # An empty block takes new keys too (#368 review 3, low).
        plain = (not block.strip() or bool(re.match(r"[A-Za-z_]", block.lstrip()))) and "\r" not in text
        if missing and bounds and plain:
            added = dump_frontmatter(missing).strip().split("\n")[1:-1]
            insert = bounds[1]
            prefix = "" if text[:insert].endswith("\n") else "\n"
            new_text = text[:insert] + prefix + "\n".join(added) + "\n" + text[insert:]
            # Reparse before writing: lines after a YAML "..." end marker, or any
            # other surprise, must not reach disk (#368 review 3, medium).
            try:
                after, after_body = parse_frontmatter(new_text)
            except FrontmatterError:
                after, after_body = None, None
            if after == dict(meta, **missing) and after_body == _body:
                root.write_bytes(new_text.encode("utf-8"))
            else:
                note = "adding title or description would change more than those keys; left as is"
        elif missing:
            note = "the root index.md frontmatter is not a plain key list; left as is"
    else:
        populated = bundle.exists() and any(
            not any(part.startswith(".") for part in p.relative_to(bundle).parts) for p in bundle.rglob("*.md"))
        meta = {
            "title": args.title,
            "description": args.description or args.title,
            "license": args.license,
            "timestamp": now_iso(),
        }
        if populated:
            # Declaring 0.3 is a promise about every file; existing notes
            # are checked by okf_migrate, which declares once none is held.
            # Declare the old version so hooks and validators still find the
            # bundle; okf_migrate raises it to 0.3 (review 2, H3).
            note = "existing notes found: run okf_migrate.py apply to declare OKF 0.3"
            meta = {"okf_version": "0.2", **meta}
        else:
            meta = {"okf_version": "0.3", **meta}
        root.parent.mkdir(parents=True, exist_ok=True)
        root.write_text(dump_frontmatter(meta) + "\n# " + str(args.title)
                        + "\n\nShared second-brain bundle. Progressive disclosure starts here.\n", encoding="utf-8")
    if not (bundle / "log.md").exists():
        append_log(bundle, "bundle initialized")
    for cat in catalogs:
        catalog_index(bundle, cat.strip(), cat.strip().replace("-", " ").title())
    print(json.dumps({"ok": True, "bundle": str(bundle), "catalogs": catalogs, **({"note": note} if note else {})}))
    return 0


def cmd_write(args) -> int:
    author = resolve_author(getattr(args, "author", "") or None)
    typ = args.type
    script_dir = Path(__file__).resolve().parent
    if str(script_dir) not in sys.path:
        sys.path.insert(0, str(script_dir))
    from sbc_actors import require_type_allowed  # noqa: WPS433

    require_type_allowed(author, typ, start=Path.cwd(), pack_root=script_dir.parent)
    bundle = resolve_bundle(args.bundle)
    if typ not in OWNED_TYPES and typ not in {"Index"}:
        # Core allows its own types; job packs override this script.
        pass
    slug = args.slug or slugify(args.title)
    folder = args.folder or OWNED_TYPES.get(typ, "concepts")
    dest = bundle / folder / f"{slug}.md"
    host = os.environ.get("SECOND_BRAIN_HOST", "")
    # OKF v0.3 section 5.4 (#366): status is draft, stable or deprecated; a
    # richer write word is kept under x-sbc-record.
    status, record = write_status(args.status)
    if status is None:
        raise SystemExit(f"--status must be one of {', '.join(sorted(STATUS_MAP))}, got {args.status!r}")
    meta = {
        "type": typ,
        "title": args.title,
        "status": status,
    }
    if record:
        meta[RECORD_KEY] = record
    if args.tags:
        meta["tags"] = [t.strip() for t in args.tags.split(",") if t.strip()]
    links = []
    for spec in getattr(args, "link", None) or []:
        rel, sep, target = spec.partition(":")
        if not sep or not rel.strip() or not target.strip().startswith("/"):
            raise SystemExit(f"--link must be REL:/path.md, got {spec!r}")
        links.append({"target": target.strip(), "rel": rel.strip()})
    body = args.body or f"# {args.title}\n"
    if links:
        # Shape the edges before the save-trap comparison, so a resave is a no-op.
        meta["links"] = transition_links(links)
        body, _ = mirror_body(body, meta["links"])
    try:
        meta = carry_trust(dest, meta, body, author)
    except FrontmatterError:
        raise  # keeps the repair hint and exit 2 (round 12 F1)
    except ValueError as exc:  # round 11 L1: no traceback, nothing written
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    write_concept(dest, meta, body)
    catalog_index(bundle, folder, folder.replace("-", " ").title())
    event = None
    if not getattr(args, "no_event", False):
        event = emit_write_event(bundle, author=author, typ=typ, dest=dest, host=host)
    print(
        json.dumps(
            {
                "ok": True,
                "path": str(dest),
                "author": author,
                "event": str(event) if event else None,
            }
        )
    )
    return 0


def _bundle_markdown(bundle: Path):
    """Visible Markdown inside the bundle, including indexes and logs (OKF §3.2)."""
    root = bundle.resolve()
    if not root.is_dir():
        raise OSError(f"bundle is not a directory: {bundle}")

    def raise_walk_error(error: OSError):
        raise error

    for directory, dirs, files in os.walk(bundle, onerror=raise_walk_error):
        dirs[:] = sorted(name for name in dirs if not name.startswith("."))
        for name in sorted(files):
            if name.startswith(".") or not name.endswith(".md"):
                continue
            path = Path(directory) / name
            try:
                target = path.resolve()
            except RuntimeError as exc:
                raise OSError(f"cannot resolve bundle path {path}: {exc}") from exc
            if not target.is_relative_to(root) or any(p.startswith(".") for p in target.relative_to(root).parts):
                continue
            if not path.is_file():
                raise OSError(f"bundle Markdown is not a readable regular file: {path}")
            yield path


def _preflight_files(bundle: Path) -> list[Path]:
    paths = list(_bundle_markdown(bundle))
    if not paths:
        raise OSError(f"bundle contains no visible Markdown files: {bundle}")
    if yaml is None:
        raise FrontmatterError("PyYAML is required to validate or repair bundle frontmatter")
    return paths


def iter_concepts(bundle: Path):
    for p in _bundle_markdown(bundle):
        if p.name in {"index.md", "log.md"}:
            continue
        try:
            meta, body = parse_frontmatter(p.read_text(encoding="utf-8"))
        except UnicodeDecodeError as exc:
            raise FrontmatterError(f"{p}: could not read UTF-8 Markdown: {exc}") from exc
        except FrontmatterError as exc:
            raise FrontmatterError(f"{p}: {exc}") from exc
        if not meta.get("type"):
            continue
        rel = "/" + str(p.relative_to(bundle)).replace("\\", "/")
        yield {"path": rel, "file": p, "meta": meta, "body": body}


def merge_overlay(base: Path, overlay: Path) -> dict:
    """Session overlay wins for the same relative path."""
    concepts = {c["path"]: c for c in iter_concepts(base)}
    if overlay.exists():
        for c in iter_concepts(overlay):
            concepts[c["path"]] = c
    return concepts


def cmd_validate(args) -> int:
    bundle = Path(args.bundle or os.environ.get("SECOND_BRAIN_ROOT") or "knowledge")
    errors = []
    seen = []
    for p in _preflight_files(bundle):
        rel = "/" + p.relative_to(bundle).as_posix()
        try:
            meta, _ = parse_frontmatter(p.read_text(encoding="utf-8"), require_canonical=True)
        except FrontmatterError as exc:
            errors.append(f"{rel}: {exc} ({frontmatter_hint()})")
            continue
        except (UnicodeDecodeError, OSError) as exc:
            errors.append(f"{rel}: could not read UTF-8 Markdown: {exc}")
            continue
        if p.name in {"index.md", "log.md"} or not meta.get("type"):
            continue
        seen.append(rel)
        if meta.get("title") in (None, ""):  # a title of 0 is a title (round 12 F8)
            errors.append(f"{rel}: missing title")
        for link in meta.get("links") or []:
            if isinstance(link, dict):
                target = edge_target(link)
                if isinstance(target, str) and target.startswith("/") and not (bundle / target.lstrip("/")).exists():
                    errors.append(f"{rel}: broken link {target}")
    result = {"ok": len(errors) == 0, "concepts": len(seen), "errors": errors}
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


def cmd_repair_frontmatter(args) -> int:
    """Preview or apply verified repairs and report files requiring a decision."""
    bundle = Path(args.bundle or os.environ.get("SECOND_BRAIN_ROOT") or "knowledge")
    repaired, unrepaired = [], []
    for p in _preflight_files(bundle):
        rel = "/" + p.relative_to(bundle).as_posix()
        try:
            text = p.read_bytes().decode("utf-8")
        except (UnicodeDecodeError, OSError) as exc:
            unrepaired.append({"path": rel, "error": f"could not read UTF-8 Markdown: {exc}"})
            continue
        normalized_lines = []
        try:
            new, keys = repair_frontmatter_text(text, normalized_lines=normalized_lines)
            parse_frontmatter(new, require_canonical=True)
            if new == text:
                continue
            if not args.dry_run:
                p.write_bytes(new.encode("utf-8"))
        except (FrontmatterError, OSError) as exc:
            unrepaired.append({"path": rel, "error": str(exc)})
            continue
        entry = {"path": rel, "quoted": keys}
        if normalized_lines:
            entry["normalized_unicode_lines"] = normalized_lines
        repaired.append(entry)
    print(json.dumps({"ok": not unrepaired, "dry_run": bool(args.dry_run), "repaired": repaired,
                      "unrepaired": unrepaired}, indent=2))
    return 0 if not unrepaired else 1


def estimate_tokens(text: str) -> int:
    """Cheap chars/4 estimator. Not a model tokenizer."""
    if not text:
        return 0
    return (len(text) + 3) // 4


def resolve_pack_budget(args) -> tuple[int, int]:
    """Return (window, budget). Budget is 1/4 window unless overridden.

    Node clip (--max-nodes) is not a token budget.
    """
    raw_window = getattr(args, "window_tokens", "") or os.environ.get("SECOND_BRAIN_WINDOW_TOKENS") or ""
    window = int(raw_window) if str(raw_window).strip() else DEFAULT_WINDOW_TOKENS
    if window < 1:
        print(json.dumps({"error": "window tokens must be >= 1"}))
        raise SystemExit(1)
    raw_budget = getattr(args, "max_tokens", "") or os.environ.get("SECOND_BRAIN_PACK_MAX_TOKENS") or ""
    budget = int(raw_budget) if str(raw_budget).strip() else max(1, window // PACK_BUDGET_DENOMINATOR)
    if budget < 1:
        print(json.dumps({"error": "max tokens must be >= 1"}))
        raise SystemExit(1)
    return window, budget


def _one_line(text: object) -> str:
    return " ".join(str(text or "").split())


def render_pack_summary(
    root: str,
    included: list[str],
    concepts: dict,
    hops: int,
    tokens: int,
    budget: int,
) -> str:
    """Compact card-friendly markdown. Bodies off for every node."""
    seed = concepts[root]
    seed_type = seed["meta"].get("type") or "Concept"
    seed_title = root if seed["meta"].get("title") in (None, "") else seed["meta"]["title"]
    lines = [
        "## Pack summary",
        f"- Seed: `{root}` (`{seed_type}`) - {seed_title}",
        (
            f"- Pack: hops={hops} nodes={len(included)} "
            f"tokens={tokens}/{budget}"
        ),
        "- Lead nodes:",
    ]
    leads = included[:LEAD_MAX]
    if not leads:
        lines.append("  - none")
    else:
        for path in leads:
            c = concepts[path]
            title = path if c["meta"].get("title") in (None, "") else c["meta"]["title"]
            typ = c["meta"].get("type") or "Concept"
            why = _one_line(c["meta"].get("description")) or typ
            lines.append(f"  - {title} · {typ} · `{path}` · {why}")
    lines.append("")
    return "\n".join(lines)


def render_context_pack(root: str, included: list[str], concepts: dict, hops: int, tokens: int, budget: int) -> str:
    """Bodies off unless that node is the pack root."""
    lines = [
        f"# Context pack: {concepts[root]['meta'].get('title', root)}",
        "",
        (
            f"Hops: {hops} | Nodes: {len(included)} | "
            f"Tokens: {tokens}/{budget} | Generated: {now_iso()}"
        ),
        "",
    ]
    for p in included:
        c = concepts[p]
        lines.append(f"## {c['meta'].get('title')} (`{c['meta'].get('type')}`)")
        lines.append(f"Path: `{p}` | Trust: {trust_tier(c['meta'])}")
        if p == root:
            body = strip_mirror(c.get("body") or "", c["meta"].get("links")).strip()
            if body:
                lines.append("")
                lines.append(body)
        else:
            desc = c["meta"].get("description")
            if desc:
                lines.append(str(desc))
        lines.append("")
    return "\n".join(lines)


def render_with_count(render, root, included, concepts, hops, budget):
    draft = render(root, included, concepts, hops, 0, budget)
    reported = estimate_tokens(draft)
    return render(root, included, concepts, hops, reported, budget), reported


def rank_signals(concepts) -> dict:
    """Derived ranking signals per concept (#370). Reported in packs when ranking is on."""
    edges = []
    for path, c in concepts.items():
        for link in c["meta"].get("links") or []:
            target = edge_target(link)
            if target and isinstance(link, dict):
                edges.append((path, target, link.get("rel")))
    counts = okf_rank.inbound_counts(edges)
    return {p: okf_rank.signals(c["meta"], trust_tier(c["meta"]), counts.get(p)) for p, c in concepts.items()}


def pack_paths(root, concepts, hops, max_nodes, signals=None):
    """Outbound BFS from root. With ``signals`` (OKF_RANK=derived), each hop's
    neighbors are ordered by derived signals instead of encounter order."""
    def neighbors(path: str):
        c = concepts.get(path)
        if not c:
            return []
        out = []
        # A retired concept points at its replacement first (OKF section 5.4, #366).
        replacement = superseded_by(c["meta"])
        if replacement:
            out.append(replacement)
        for link in c["meta"].get("links") or []:
            target = edge_target(link)
            if target:
                out.append(target)
        # Body links, absolute or relative, are edges too (OKF section 6.1, #369).
        out.extend(sorted(body_link_targets(c["body"], path)))
        return out

    included = []
    frontier = [(root, 0)]
    seen = set()
    while frontier and len(included) < max_nodes:
        node, d = frontier.pop(0)
        if node in seen or node not in concepts:
            continue
        seen.add(node)
        included.append(node)
        if d < hops:
            nxt = [n for n in dict.fromkeys(neighbors(node)) if n not in seen]
            if signals:
                nxt.sort(key=lambda n: okf_rank.rank_key(signals[n]) if n in signals else (9,))
            for n in nxt:
                frontier.append((n, d + 1))

    return included


def cmd_pack(args) -> int:
    bundle = Path(args.bundle or os.environ.get("SECOND_BRAIN_ROOT") or "knowledge")
    overlay = Path(args.overlay) if getattr(args, "overlay", "") else None
    concepts = merge_overlay(bundle, overlay) if overlay else {c["path"]: c for c in iter_concepts(bundle)}
    root = args.root
    if not root.startswith("/"):
        matches = [
            p
            for p, c in concepts.items()
            if ("" if c["meta"].get("title") is None else str(c["meta"]["title"])).lower() == root.lower()  # F10, M5
            or p.endswith("/" + root + ".md")
            or p.endswith(root + ".md")
        ]
        if not matches:
            print(json.dumps({"error": f"root not found: {root}"}))
            return 1
        root = matches[0]
    if root not in concepts:
        print(json.dumps({"error": f"root not found: {root}"}))
        return 1
    tiny = bool(getattr(args, "tiny", False))
    if tiny:
        hops = TINY_HOPS
        max_nodes = TINY_MAX_NODES
    else:
        hops = int(args.hops)
        max_nodes = int(args.max_nodes)
    summary = bool(getattr(args, "summary", False))
    window, budget = resolve_pack_budget(args)

    signals = rank_signals(concepts) if okf_rank.enabled() else None
    included = pack_paths(root, concepts, hops, max_nodes, signals)

    render = render_pack_summary if summary else render_context_pack
    text, _ = render_with_count(render, root, included, concepts, hops, budget)
    tokens = estimate_tokens(text)
    if tokens > budget:
        print(
            json.dumps(
                {
                    "error": "pack exceeds token budget",
                    "tokens": tokens,
                    "budget": budget,
                    "window": window,
                    "nodes": included,
                    "hint": "narrow --hops / --tiny / --root; node clip is not a token budget",
                }
            )
        )
        return 1
    if summary:
        if args.out:
            out = Path(args.out)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
        print(text, end="")
        return 0
    out = Path(args.out) if args.out else bundle / "packs" / f"{slugify(concepts[root]['meta'].get('title', 'pack'))}-pack.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(
        json.dumps(
            {
                "ok": True,
                "path": str(out),
                "nodes": included,
                "tokens": tokens,
                "budget": budget,
                "window": window,
                "hops": hops,
                "tiny": tiny,
                "overlay": str(overlay) if overlay else None,
                "rank": "derived" if signals else "encounter",
                **({"signals": {p: signals[p] for p in included if p in signals}} if signals else {}),
            }
        )
    )
    return 0


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)

    i = sub.add_parser("init-bundle")
    i.add_argument("--bundle", default="")
    i.add_argument("--title", default="Second Brain")
    i.add_argument("--description", default="")
    i.add_argument("--catalogs", default="")
    i.add_argument("--license", default="MIT", help="SPDX license for a new bundle (default MIT)")

    w = sub.add_parser("write")
    w.add_argument("--bundle", default="")
    w.add_argument("--type", required=True)
    w.add_argument("--title", required=True)
    w.add_argument("--folder", default="")
    w.add_argument("--slug", default="")
    w.add_argument("--status", default="stable", help="draft, stable or deprecated (legacy words map, #366)")
    w.add_argument("--author", default="")
    w.add_argument("--tags", default="")
    w.add_argument("--body", default="")
    w.add_argument(
        "--link",
        action="append",
        default=[],
        metavar="REL:/PATH.md",
        help="typed edge, repeatable; also written as a body link (#369)",
    )
    w.add_argument("--no-event", action="store_true")

    v = sub.add_parser("validate")
    v.add_argument("--bundle", default="")

    k = sub.add_parser("pack")
    k.add_argument("--bundle", default="")
    k.add_argument("--root", required=True)
    k.add_argument("--hops", default="2")
    k.add_argument("--max-nodes", default="20")
    k.add_argument("--max-tokens", default="")
    k.add_argument("--window-tokens", default="")
    k.add_argument("--out", default="")
    k.add_argument("--overlay", default="")
    k.add_argument(
        "--tiny",
        action="store_true",
        help=f"Chat probe: hops={TINY_HOPS}, max_nodes={TINY_MAX_NODES}",
    )
    k.add_argument(
        "--summary",
        action="store_true",
        help="Print compact card-friendly markdown. Bodies off. Fail-closed budget.",
    )

    vf = sub.add_parser("verify", help="Record a review (OKF v0.3 verified event)")
    vf.add_argument("--bundle", default="")
    vf.add_argument("--path", required=True)
    vf.add_argument("--author", default="")
    vf.add_argument("--by", default="")

    rt = sub.add_parser("retire", help="Deprecate a concept and point at its replacement (OKF 5.4)")
    rt.add_argument("--bundle", default="")
    rt.add_argument("--path", required=True)
    rt.add_argument("--superseded-by", default="")
    rt.add_argument("--reason", default="")
    rt.add_argument("--author", default="")

    mv = sub.add_parser("move", help="Move or rename a concept; leave a deprecated tombstone")
    mv.add_argument("--bundle", default="")
    mv.add_argument("--path", required=True)
    mv.add_argument("--to", required=True)
    mv.add_argument("--author", default="")

    r = sub.add_parser("repair-frontmatter", help="Recover legacy string values and report ambiguous frontmatter")
    r.add_argument("--bundle", default="")
    r.add_argument("--dry-run", action="store_true")

    args = p.parse_args()
    fn = {
        "init-bundle": cmd_init,
        "write": cmd_write,
        "validate": cmd_validate,
        "pack": cmd_pack,
        "repair-frontmatter": cmd_repair_frontmatter,
        "verify": cmd_verify,
        "retire": cmd_retire,
        "move": cmd_move,
    }[args.cmd]
    try:
        return fn(args)
    except OSError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    except FrontmatterError as exc:
        print(json.dumps({"ok": False, "error": "invalid frontmatter", "detail": str(exc),
                          "hint": frontmatter_hint()}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
