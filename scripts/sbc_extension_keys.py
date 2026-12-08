#!/usr/bin/env python3
"""Check that frontmatter keys follow the x-<project>- policy.

Policy (planning-board#371, OKF v0.3 section 4.1): a key that OKF does not
define is named x-<project>-<name>. Keys in use before the policy are listed
once, with their owners, in schemas/okf-concepts/extension-keys.json and keep
their names.

    sbc_extension_keys.py check [--schemas DIR ...] [--bundle DIR ...]

--schemas reads the top-level properties of every *.schema.json under DIR
(default: this pack's schemas/). --bundle also reads the frontmatter keys of
every Markdown file under DIR. Exit 1 names each key that is not an OKF key,
not grandfathered, and not under a registered x- prefix. An x- key with an
unregistered prefix is reported as a warning, since OKF allows any x- name.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
POLICY = HERE.parent / "schemas" / "okf-concepts" / "extension-keys.json"


def load_policy(path: Path = POLICY) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        "okf": set(data["okf_keys"]),
        "prefixes": dict(data["prefixes"]),
        "grandfathered": {g["key"] for g in data["grandfathered"]},
    }


def classify(key: str, policy: dict) -> str:
    """Return ok, grandfathered, unregistered-prefix, or violation."""
    if key in policy["okf"]:
        return "ok"
    if key.startswith("x-"):
        if any(key.startswith(p) and len(key) > len(p) for p in policy["prefixes"]):
            return "ok"
        return "unregistered-prefix"
    if key in policy["grandfathered"]:
        return "grandfathered"
    return "violation"


def schema_keys(root: Path):
    for f in sorted(root.rglob("*.schema.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        for key in (data.get("properties") or {}):
            yield str(key), str(f)


def bundle_keys(root: Path):
    """Yield (key, file); yield (None, message) for a file whose frontmatter cannot be read."""
    try:
        import yaml
    except ImportError:
        raise SystemExit("sbc_extension_keys: --bundle needs PyYAML (pip install pyyaml)")

    for f in sorted(root.rglob("*.md")):
        text = f.read_text(encoding="utf-8")
        if not text.startswith("---"):
            continue
        try:
            meta = yaml.safe_load(text.split("---", 2)[1])
        except yaml.YAMLError:
            yield None, f"{f}: frontmatter is not valid YAML, so its keys were not checked"
            continue
        if isinstance(meta, dict):
            for key in meta:
                yield str(key), str(f)


def check(schemas: list[Path], bundles: list[Path], policy: dict) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    seen: set[tuple[str, str]] = set()
    sources = [schema_keys(s) for s in schemas] + [bundle_keys(b) for b in bundles]
    for gen in sources:
        for key, where in gen:
            if key is None:
                warnings.append(where)
                continue
            if (key, where) in seen:
                continue
            seen.add((key, where))
            kind = classify(key, policy)
            if kind == "violation":
                errors.append(
                    f"{where}: key '{key}' is not an OKF key; name it x-<project>-{key} "
                    f"(registered prefixes: {', '.join(sorted(policy['prefixes']))})"
                )
            elif kind == "unregistered-prefix":
                warnings.append(f"{where}: key '{key}' uses an unregistered x- prefix")
    return errors, warnings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--schemas", action="append", type=Path, default=[])
    c.add_argument("--bundle", action="append", type=Path, default=[])
    c.add_argument("--policy", type=Path, default=POLICY)
    args = ap.parse_args(argv)
    schemas = args.schemas or [HERE.parent / "schemas"]
    errors, warnings = check(schemas, args.bundle, load_policy(args.policy))
    for w in warnings:
        print(f"warning: {w}")
    for e in errors:
        print(f"error: {e}")
    print(json.dumps({"ok": not errors, "errors": len(errors), "warnings": len(warnings)}))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
