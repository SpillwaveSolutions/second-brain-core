#!/usr/bin/env python3
"""Shared OKF v0.3 helpers for second-brain writers.

This module is the reference copy. ContentPacks that cannot import
second-brain-core carry the same rule; tests/test_okf_v03.py holds the cases
every copy must pass.

Planning board: SpillwaveSolutions/planning-board#363 (YAML-safe frontmatter).
OKF v0.3 section 4: frontmatter must parse as a YAML 1.2 mapping.
"""
from __future__ import annotations

import json
import math
import re
from datetime import date, datetime, timezone

# A plain scalar that contains one of these is quoted. ": " and " #" are the
# two that break or truncate a value; the rest start YAML syntax somewhere.
SPECIAL_ANYWHERE = set(":#{}[]&*!|>'\"%@`")
# A plain scalar may not start with one of these.
SPECIAL_START = set("-?,") | SPECIAL_ANYWHERE
# YAML 1.1 readers (PyYAML) turn these into booleans, null, or special tags.
RESERVED_WORDS = {"true", "false", "yes", "no", "on", "off", "null", "y", "n", "~", "=", "<<"}
# Anything that starts like a number (sign or dot, then a digit) may read back
# as an int, float, date, or sexagesimal number under some YAML reader.
NUMBER_START = re.compile(r"[-+.]?\d")
SPECIAL_FLOAT = re.compile(r"[-+]?\.(inf|nan)", re.IGNORECASE)


def _printable(c: str) -> bool:
    return c.isprintable() and c not in "\u0085\u2028\u2029\ufeff"


def needs_quote(s: str) -> bool:
    """True when a plain YAML scalar would not read back as the same string."""
    if s == "" or s.strip() != s:
        return True
    if s[0] in SPECIAL_START:
        return True
    if any(c in SPECIAL_ANYWHERE for c in s):
        return True
    if not all(_printable(c) for c in s):
        return True
    if s.lower() in RESERVED_WORDS:
        return True
    if NUMBER_START.match(s) or SPECIAL_FLOAT.fullmatch(s):
        return True
    return False


# JSON already escapes C0 controls. YAML also rejects or interprets these
# literal code points inside JSON strings. Keep supplementary characters intact.
_YAML_UNSAFE = re.compile(r"[\x7f-\x9f\u2028\u2029\ud800-\udfff\ufeff\ufffe\uffff]")


def _yaml_json(value) -> str:
    encoded = json.dumps(value, ensure_ascii=False, default=str)
    return _YAML_UNSAFE.sub(lambda m: f"\\u{ord(m[0]):04x}", encoded)


def quote(s: str) -> str:
    """Return one YAML-safe double-quoted string."""
    return _yaml_json(s)


def yaml_float(f: float) -> str:
    if math.isnan(f):
        return ".nan"
    if math.isinf(f):
        return ".inf" if f > 0 else "-.inf"
    r = repr(f)
    mant, _, exp = r.partition("e")
    if exp and "." not in mant:
        r = f"{mant}.0e{exp}"  # YAML 1.1 floats need a dot: 1e+20 would read as a string
    return r


def yaml_scalar(value) -> str:
    """Render one scalar so a YAML 1.2 parser reads the same value back."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return yaml_float(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc)
        return quote(value.strftime("%Y-%m-%dT%H:%M:%SZ"))
    if isinstance(value, date):
        return quote(value.isoformat())
    s = str(value)
    return quote(s) if needs_quote(s) else s


def _flow(value) -> str:
    """Nested lists and mappings inside a list item: JSON is valid YAML flow style."""
    return _yaml_json(value)


def dump_yaml_lines(key: str, value, indent: int = 0) -> list[str]:
    """Block-style YAML for one key. Mappings and lists nest; scalars quote."""
    pad = "  " * indent
    if isinstance(value, dict):
        kept = {k: v for k, v in value.items() if v is not None}
        if not kept:
            return [f"{pad}{key}: {{}}"]
        out = [f"{pad}{key}:"]
        for k, v in kept.items():
            out.extend(dump_yaml_lines(k, v, indent + 1))
        return out
    if isinstance(value, (list, tuple)):
        if not value:
            return [f"{pad}{key}: []"]
        out = [f"{pad}{key}:"]
        for item in value:
            if isinstance(item, dict):
                kept = {k: v for k, v in item.items() if v is not None}
                if not kept:
                    out.append(f"{pad}  - {{}}")
                    continue
                first = True
                for k, v in kept.items():
                    lead = f"{pad}  - " if first else f"{pad}    "
                    if isinstance(v, (dict, list, tuple)):
                        nested = dump_yaml_lines(k, v, indent + 2)
                        out.append(lead + nested[0].lstrip())
                        out.extend(nested[1:])
                    else:
                        out.append(f"{lead}{k}: {yaml_scalar(v)}")
                    first = False
            elif isinstance(item, (list, tuple)):
                out.append(f"{pad}  - {_flow(list(item))}")
            else:
                out.append(f"{pad}  - {yaml_scalar(item)}")
        return out
    return [f"{pad}{key}: {yaml_scalar(value)}"]


def dump_frontmatter(meta: dict) -> str:
    lines = ["---"]
    for k, v in meta.items():
        if v is None:
            continue
        lines.extend(dump_yaml_lines(k, v))
    lines.append("---")
    return "\n".join(lines) + "\n"
