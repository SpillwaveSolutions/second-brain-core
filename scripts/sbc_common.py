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


def parse_frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    if yaml:
        try:
            return yaml.safe_load(parts[1]) or {}, parts[2].lstrip("\n")
        except yaml.YAMLError:
            # Common author strings contain a colon ("Grok Bot: Second Brain Core").
            # Fall back so validate/pack still work when PyYAML is installed.
            pass
    return _parse_frontmatter_naive(parts[1]), parts[2].lstrip("\n")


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
            if ":" in rest:
                current = {}
                k, v = rest.split(":", 1)
                current[k.strip()] = v.strip().strip('"').strip("'")
                acc.append(current)
            else:
                current = None
                acc.append(rest.strip('"').strip("'"))
            continue
        if key is not None and current is not None and raw.startswith("    "):
            if ":" in raw:
                k, v = raw.strip().split(":", 1)
                current[k.strip()] = v.strip().strip('"').strip("'")
            continue
        if ":" in raw and not raw.startswith(" "):
            key = None
            acc = None
            current = None
            k, v = raw.split(":", 1)
            val = v.strip().strip('"').strip("'")
            if val.lower() == "true":
                meta[k.strip()] = True
            elif val.lower() == "false":
                meta[k.strip()] = False
            else:
                meta[k.strip()] = val
    return meta


def dump_frontmatter(meta: dict) -> str:
    lines = ["---"]
    for k, v in meta.items():
        if v is None:
            continue
        if isinstance(v, list):
            lines.append(f"{k}:")
            for item in v:
                if isinstance(item, dict):
                    lines.append(f"  - target: {item.get('target', '')}")
                    if item.get("rel"):
                        lines.append(f"    rel: {item['rel']}")
                else:
                    lines.append(f"  - {item}")
        elif isinstance(v, bool):
            lines.append(f"{k}: {'true' if v else 'false'}")
        else:
            lines.append(f"{k}: {v}")
    lines.append("---")
    return "\n".join(lines) + "\n"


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


def iter_concepts(bundle: Path):
    for p in bundle.rglob("*.md"):
        if p.name in {"index.md", "log.md"}:
            continue
        text = p.read_text(encoding="utf-8")
        meta, body = parse_frontmatter(text)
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
    for c in iter_concepts(bundle):
        seen.append(c["path"])
        for req in ("type", "title"):
            if not c["meta"].get(req):
                errors.append(f"{c['path']}: missing {req}")
        for link in c["meta"].get("links") or []:
            if isinstance(link, dict):
                target = link.get("target", "")
                if target.startswith("/") and not (bundle / target.lstrip("/")).exists():
                    errors.append(f"{c['path']}: broken link {target}")
    result = {"ok": len(errors) == 0, "concepts": len(seen), "errors": errors}
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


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

    args = p.parse_args()
    fn = {"init-bundle": cmd_init, "write": cmd_write, "validate": cmd_validate, "pack": cmd_pack}[args.cmd]
    return fn(args)


if __name__ == "__main__":
    sys.exit(main())
