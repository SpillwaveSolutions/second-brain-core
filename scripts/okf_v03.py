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
import re
from datetime import date, datetime, timezone

# A plain scalar that contains one of these is quoted. ": " and " #" are the
# two that break or truncate a value; the rest start YAML syntax somewhere.
SPECIAL_ANYWHERE = set(":#{}[]&*!|>'\"%@`")
# A plain scalar may not start with one of these.
SPECIAL_START = set("-?,") | SPECIAL_ANYWHERE
# YAML 1.1 readers (PyYAML) turn these into booleans or null.
RESERVED_WORDS = {"true", "false", "yes", "no", "on", "off", "null", "y", "n", "~"}
NUMBER_LIKE = re.compile(
    r"[-+]?(\d[\d_]*)?(\.\d*)?([eE][-+]?\d+)?|0x[0-9a-fA-F]+|0o[0-7]+|[-+]?\.(inf|Inf|INF)|\.(nan|NaN|NAN)"
)
DATE_LIKE = re.compile(r"\d{4}-\d{1,2}-\d{1,2}")


def needs_quote(s: str) -> bool:
    """True when a plain YAML scalar would not read back as the same string."""
    if s == "" or s.strip() != s:
        return True
    if s[0] in SPECIAL_START:
        return True
    if any(c in SPECIAL_ANYWHERE for c in s):
        return True
    if any(ord(c) < 32 for c in s):
        return True
    if s.lower() in RESERVED_WORDS:
        return True
    if NUMBER_LIKE.fullmatch(s) or DATE_LIKE.fullmatch(s):
        return True
    return False


def yaml_scalar(value) -> str:
    """Render one scalar so a YAML 1.2 parser reads the same value back."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc)
        return json.dumps(value.strftime("%Y-%m-%dT%H:%M:%SZ"))
    if isinstance(value, date):
        return json.dumps(value.isoformat())
    s = str(value)
    if needs_quote(s):
        # A JSON string is a valid YAML double-quoted scalar.
        return json.dumps(s, ensure_ascii=False)
    return s


def dump_yaml_lines(key: str, value, indent: int = 0) -> list[str]:
    """Block-style YAML for one key. Mappings and lists nest; scalars quote."""
    pad = "  " * indent
    if isinstance(value, dict):
        if not value:
            return [f"{pad}{key}: {{}}"]
        out = [f"{pad}{key}:"]
        for k, v in value.items():
            if v is not None:
                out.extend(dump_yaml_lines(k, v, indent + 1))
        return out
    if isinstance(value, (list, tuple)):
        if not value:
            return [f"{pad}{key}: []"]
        out = [f"{pad}{key}:"]
        for item in value:
            if isinstance(item, dict):
                first = True
                for k, v in item.items():
                    if v is None:
                        continue
                    lead = f"{pad}  - " if first else f"{pad}    "
                    if isinstance(v, (dict, list, tuple)):
                        nested = dump_yaml_lines(k, v, indent + 2)
                        out.append(lead + nested[0].lstrip())
                        out.extend(nested[1:])
                    else:
                        out.append(f"{lead}{k}: {yaml_scalar(v)}")
                    first = False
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
