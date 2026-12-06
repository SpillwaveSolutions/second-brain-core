#!/usr/bin/env python3
"""Deterministic helpers: init bundle, write concept, pack, validate."""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None

sys.path.insert(0, str(Path(__file__).resolve().parent))
from okf_v03 import dump_frontmatter as _okf_dump_frontmatter, quote as _okf_quote  # noqa: E402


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
    s = title.lower().strip()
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
            _, fields = _repair_core_strings(block, meta, _body_evidence(block, body), repairing=False)
            if fields:
                raise FrontmatterError("legacy string spelling in " + ", ".join(fields))
        return meta, body
    if not lenient:
        raise FrontmatterError("PyYAML is required for strict frontmatter parsing")
    return _parse_frontmatter_naive(block), body


_PLAIN_LINE = re.compile(r"^([ \t]*(?:-[ \t]+)?([A-Za-z0-9_.-]+):[ \t]+)(\S.*?)([ \t]*\r?)$")


# The old Core CLI wrote these schema-defined strings verbatim. A successful
# YAML parse alone cannot distinguish 007 from 7, or a literal # from a comment.
_STRING_FIELDS = {"title", "author", "description", "status", "timestamp"}
_EVENT_BODY = re.compile(
    r"# Write (?P<type>[^\r\n]+)\r?\n\r?\n- actor: `(?P<author>[^\r\n]+)`\r?\n"
    r"- host: `[^\r\n]*`\r?\n- path: `/[^\r\n]+`\r?\n- type: `(?P=type)`(?:\r?\n)?"
)
_LEGACY_STAMP = re.compile(r"^timestamp: [0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\r?\nauthor: ", re.M)


def _body_evidence(block: str, body: str) -> dict[str, str]:
    body = body.lstrip("\r\n")
    event = _EVENT_BODY.fullmatch(body)
    if event and re.search(r"^type: WriteEvent[ \t]*\r?$", block, re.M):
        return {"author": event["author"]}
    heading = re.fullmatch(r"# ([^\r\n]+)(?:\r?\n)?", body)
    return {"title": heading[1]} if heading else {}


def _comment_boundary(raw: str, field: str, evidence: dict, line: int) -> int:
    """Separate a literal hash from a comment only with independent evidence."""
    expected = evidence.get(field)
    if expected == raw:
        return len(raw)
    if expected and raw.startswith(expected) and re.match(r"[ \t]+#", raw[len(expected):]):
        return len(expected)
    raise FrontmatterError(
        f"ambiguous # in {field} at line {line}; quote the intended string "
        "and leave any YAML comment outside the quotes"
    )


def _has_string_fields(meta: dict) -> bool:
    tags = meta.get("tags", [])
    return (isinstance(tags, list) and all(isinstance(tag, str) for tag in tags)
            and all(isinstance(meta[k], str) for k in _STRING_FIELDS.intersection(meta)))


def _repair_core_strings(block: str, meta, evidence: dict, *, repairing: bool) -> tuple[str, list[str]]:
    """Edit scalar source spans, retaining comments, flow syntax, and the Markdown body."""
    if not isinstance(meta, dict) or not isinstance(meta.get("type"), str) or meta["type"] not in OWNED_TYPES:
        return block, []
    # The old writer put an unquoted UTC timestamp immediately before author.
    # That layout warrants checking, but cannot establish where a comment starts.
    if not repairing and _has_string_fields(meta) and not _LEGACY_STAMP.search(block):
        return block, []
    # Inspect tags without constructing dates. OKF accepts date-looking
    # timestamps, but an ordinary YAML reader must still get strings for tags.
    root = yaml.compose(block, Loader=yaml.SafeLoader)
    edits = []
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
            spelling = block[start:end]
            is_string = item.tag == "tag:yaml.org,2002:str" or (
                field == "timestamp" and item.tag == "tag:yaml.org,2002:timestamp"
            )
            plain = item.style is None and spelling == item.value and bool(spelling)
            if not plain and (not is_string or item.style is None):
                raise FrontmatterError(f"ambiguous {field} at line {line}; quote the intended string manually")
            if not plain:
                continue
            comment = re.match(r"[ \t]+#[^\r\n]*", block[end:])
            if comment:
                full = (spelling + comment[0]).rstrip(" \t")
                end = start + _comment_boundary(full, field, evidence, line)
            if not is_string or end != item.end_mark.index:
                # An alias refers to the same node as its anchor. Changing an
                # anchored sequence could also change an unrelated field.
                if block[node.start_mark.index] in "&!":
                    raise FrontmatterError(f"tagged or anchored {field} at line {line}; review and quote manually")
                edits.append((start, end, field))
    for start, end, _ in reversed(edits):
        block = block[:start] + _okf_quote(block[start:end]) + block[end:]
    try:
        checked = _load_okf_yaml(block) if edits else meta
    except yaml.YAMLError as exc:
        raise FrontmatterError("could not verify string repair; quote the intended strings manually") from exc
    if not _has_string_fields(checked):
        raise FrontmatterError("inherited or ambiguous Core string field; quote the intended strings manually")
    return block, list(dict.fromkeys(field for _, _, field in edits))


def repair_frontmatter_text(text: str, *, normalized_lines: list[int] | None = None) -> tuple[str, list[str]]:
    """Recover string values whose original spelling can be established."""
    bounds = _frontmatter_bounds(text)
    if bounds is None:
        return text, []
    if yaml is None:
        raise FrontmatterError("PyYAML is required to verify frontmatter repairs")
    start, end, body_start = bounds
    evidence = _body_evidence(text[start:end], text[body_start:])
    lines = text[start:end].split("\n")
    fixed = []
    while True:
        try:
            meta = _load_okf_yaml("\n".join(lines))
            break
        except yaml.MarkedYAMLError as exc:
            mark = exc.problem_mark
            if mark is None or mark.line >= len(lines):
                return text, []
            line = mark.line
        except yaml.YAMLError:
            return text, []
        # A malformed flow collection or block scalar needs human review.
        match = _PLAIN_LINE.fullmatch(lines[line])
        if match is None or match[3][0] in "\"'[{|>&*!":
            return text, []
        raw = match[3]
        comment = re.search(r"[ \t]+#", raw)
        value_end = comment.start() if comment else len(raw)
        value = raw[:value_end]
        # A syntax error elsewhere can be reported at the next valid key.
        try:
            _load_okf_yaml(f"k: {value}")
        except yaml.YAMLError:
            if comment:
                field_evidence = evidence if match[1].startswith(match[2] + ":") else {}
                value_end = _comment_boundary(raw, match[2], field_evidence, line + 1)
            lines[line] = match[1] + _okf_quote(raw[:value_end]) + raw[value_end:] + match[4]
            fixed.append(match[2])
        else:
            return text, []
    block, changed_lines = _normalize_legacy_unicode("\n".join(lines))
    block, string_keys = _repair_core_strings(block, meta, evidence, repairing=bool(fixed or changed_lines))
    fixed.extend(string_keys)
    if normalized_lines is not None:
        normalized_lines.extend(changed_lines)
    return text[:start] + block + text[end:], fixed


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
    content = dump_frontmatter(meta) + "\n" + body.rstrip() + "\n"
    path.write_text(content, encoding="utf-8")
    return path


def catalog_index(bundle: Path, folder: str, title: str) -> None:
    d = bundle / folder
    d.mkdir(parents=True, exist_ok=True)
    idx = d / "index.md"
    if not idx.exists():
        write_concept(
            idx,
            {"type": "Index", "title": title, "timestamp": now_iso()},
            f"# {title}\n\nCatalog of `{folder}` concepts.\n",
        )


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
            "status": "recorded",
            "timestamp": now_iso(),
            "author": author,
            "tags": ["write-event", typ.lower()],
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


def cmd_init(args) -> int:
    bundle = resolve_bundle(args.bundle)
    catalogs = args.catalogs.split(",") if args.catalogs else []
    write_concept(
        bundle / "index.md",
        {
            "okf_version": "0.2",
            "title": args.title,
            "description": args.description or args.title,
            "timestamp": now_iso(),
        },
        f"# {args.title}\n\nShared second-brain bundle. Progressive disclosure starts here.\n",
    )
    log = bundle / "log.md"
    if not log.exists():
        log.write_text(f"# Log\n\n- {now_iso()} — bundle initialized\n", encoding="utf-8")
    for cat in catalogs:
        catalog_index(bundle, cat.strip(), cat.strip().replace("-", " ").title())
    print(json.dumps({"ok": True, "bundle": str(bundle), "catalogs": catalogs}))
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
    meta = {
        "type": typ,
        "title": args.title,
        "status": args.status or "active",
        "timestamp": now_iso(),
        "author": author,
    }
    if args.tags:
        meta["tags"] = [t.strip() for t in args.tags.split(",") if t.strip()]
    body = args.body or f"# {args.title}\n"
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
        if not meta.get("title"):
            errors.append(f"{rel}: missing title")
        for link in meta.get("links") or []:
            if isinstance(link, dict):
                target = link.get("target")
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
    seed_title = seed["meta"].get("title") or root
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
            title = c["meta"].get("title") or path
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
        lines.append(f"Path: `{p}`")
        if p == root:
            body = (c.get("body") or "").strip()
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


def pack_paths(root, concepts, hops, max_nodes):
    def neighbors(path: str):
        c = concepts.get(path)
        if not c:
            return []
        out = []
        for link in c["meta"].get("links") or []:
            if isinstance(link, dict) and link.get("target"):
                out.append(link["target"])
            elif isinstance(link, str):
                out.append(link)
        for m in re.findall(r"\(/[^\)]+\.md\)", c["body"]):
            out.append(m[1:-1])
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
            for n in neighbors(node):
                if n not in seen:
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
            if c["meta"].get("title", "").lower() == root.lower()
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

    included = pack_paths(root, concepts, hops, max_nodes)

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

    w = sub.add_parser("write")
    w.add_argument("--bundle", default="")
    w.add_argument("--type", required=True)
    w.add_argument("--title", required=True)
    w.add_argument("--folder", default="")
    w.add_argument("--slug", default="")
    w.add_argument("--status", default="active")
    w.add_argument("--author", default="")
    w.add_argument("--tags", default="")
    w.add_argument("--body", default="")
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
