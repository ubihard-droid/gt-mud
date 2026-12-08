#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MUD MCP Server — Model Context Protocol server for MUD (Unified Distributed Memory).

Transport: stdio, JSON-RPC 2.0 (one JSON message per line). Pure Python stdlib
— zero external dependencies required.

Exposes:
  1) Structured MUD blocks (SQLite + FTS5):
       mud_query, mud_resolve, mud_write, mud_audit, mud_list, mud_index
  2) Optional markdown memory folder (when MUD_MEMORY_DIR exists):
       memory_list, memory_read, memory_search, memory_append

Usage:
  python mud_mcp.py             # run MCP stdio server (launched by MCP client)
  python mud_mcp.py --index     # index markdown files from MUD_MEMORY_DIR and exit

Environment variables:
  MUD_DB             SQLite path for blocks            (default: ./mud.db)
  MUD_MEMORY_DIR     Optional folder of .md/.txt files (default: ./memory)
  MUD_ACTOR          Default author name for writes    (default: mcp-agent)
  MUD_INDEX_ON_START Auto-index MUD_MEMORY_DIR on boot (default: 1)
  MUD_EXCLUDE        Comma-separated excluded folders
"""

import json
import os
import re
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from mud import MUD, Conflict, _hash  # noqa: E402

PROTOCOL_VERSION = "2025-06-18"
SERVER_INFO = {"name": "mud-memory", "version": "0.3.0"}


def _db_path() -> str:
    return os.path.expanduser(os.environ.get("MUD_DB", os.path.join(BASE, "mud.db")))


def _memory_dir() -> str:
    env_val = os.environ.get("MUD_MEMORY_DIR") or os.environ.get("MUD_MEMORIA")
    return os.path.expanduser(env_val) if env_val else os.path.join(BASE, "memory")


def _default_actor() -> str:
    return os.environ.get("MUD_ACTOR", "mcp-agent")


def _now_label() -> str:
    return time.strftime("%Y-%m-%d %H:%M")


def _safe_path(rel_file: str) -> str:
    """Resolve a file strictly inside MUD_MEMORY_DIR. Rejects path traversal."""
    root = os.path.realpath(_memory_dir())
    target = os.path.realpath(os.path.join(root, rel_file))
    if target != root and not target.startswith(root + os.sep):
        raise ValueError(f"path outside memory directory: {rel_file}")
    return target


def _text_result(result) -> dict:
    if not isinstance(result, str):
        result = json.dumps(result, ensure_ascii=False, indent=1)
    return {"content": [{"type": "text", "text": result}]}


def _memory_files():
    mem_root = _memory_dir()
    if not os.path.isdir(mem_root):
        return []
    raw_excl = os.environ.get("MUD_EXCLUDE", "__pycache__,.git,.venv,node_modules")
    exclude = {d.strip() for d in raw_excl.split(",") if d.strip()}
    out = []
    for root, dirs, files in os.walk(mem_root):
        dirs[:] = [d for d in sorted(dirs) if d not in exclude]
        for fname in sorted(files):
            if fname.endswith((".md", ".txt", ".json")):
                full = os.path.join(root, fname)
                rel = os.path.relpath(full, mem_root).replace("\\", "/")
                out.append((rel, full))
    return out


# --------------------------------------------------------------------------- #
# Living-memory file tools (optional markdown folder)
# --------------------------------------------------------------------------- #
def memory_list(**_) -> str:
    rows = []
    for rel, full in _memory_files():
        st = os.stat(full)
        rows.append(f"{rel}\t{st.st_size}\t{time.strftime('%Y-%m-%d', time.localtime(st.st_mtime))}")
    return "file\tsize\tmodified\n" + "\n".join(rows) if rows else "memory directory is empty"


def memory_read(path: str, offset: int = 0, limit: int = 300) -> str:
    full = _safe_path(path)
    if not os.path.isfile(full):
        return f"not found: {path}"
    with open(full, encoding="utf-8", errors="replace") as fh:
        lines = fh.readlines()
    start = max(0, int(offset))
    chunk = lines[start:start + max(1, int(limit))]
    body = "".join(chunk)
    footer = f"\n[{path} · lines {start + 1}-{start + len(chunk)} of {len(lines)}]"
    return body + footer


def memory_search(query: str, limit: int = 30, context: int = 1) -> str:
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    matches = []
    for rel, full in _memory_files():
        with open(full, encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
        for idx, line in enumerate(lines):
            if pattern.search(line):
                lo = max(0, idx - int(context))
                hi = min(len(lines), idx + 1 + int(context))
                snippet = "".join(lines[lo:hi]).rstrip()
                matches.append(f"{rel}:{idx + 1}\n{snippet}")
                if len(matches) >= int(limit):
                    break
        if len(matches) >= int(limit):
            break
    return "\n\n".join(matches) if matches else f"no matches for: {query}"


def memory_append(path: str, text: str, title: str = "") -> str:
    """Append to a markdown file inside MUD_MEMORY_DIR without overwriting."""
    full = _safe_path(path)
    is_new = not os.path.exists(full)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    header = f"\n\n### {title.strip()} — {_now_label()}\n" if title.strip() else f"\n\n<!-- {_now_label()} -->\n"
    with open(full, "a", encoding="utf-8") as fh:
        fh.write(header + text.rstrip() + "\n")
    action = "created" if is_new else "appended"
    return f"{action}: {path} ({len(text)} chars) — {_now_label()}"


# --------------------------------------------------------------------------- #
# Structured MUD block tools (SQLite + FTS5)
# --------------------------------------------------------------------------- #
def _open_mud() -> MUD:
    db = _db_path()
    parent = os.path.dirname(os.path.abspath(db))
    if parent:
        os.makedirs(parent, exist_ok=True)
    return MUD(db)


def mud_index(actor: str = "", only_if_changed: bool = True) -> str:
    """Index files from MUD_MEMORY_DIR as MUD blocks (uri: mud:memory/<path>)."""
    mud = _open_mud()
    who = actor or _default_actor()
    created = updated = unchanged = 0
    try:
        for rel, full in _memory_files():
            with open(full, encoding="utf-8", errors="replace") as fh:
                content = fh.read()
            uri = f"mud:memory/{rel}"
            prev = mud.resolve(uri)
            if prev and only_if_changed and _hash(content) == prev["content_hash"]:
                unchanged += 1
                continue
            first_line = content.strip().splitlines()[0][:180] if content.strip() else ""
            res = mud.write(
                uri, content,
                category=rel.split("/")[0].replace(".md", ""),
                title=rel,
                summary=first_line,
                tags=["memory", "file"],
                before_hash=prev["content_hash"] if prev else None,
                actor=who,
                reason="indexed from memory directory",
            )
            if res["op"] == "create":
                created += 1
            else:
                updated += 1
    finally:
        mud.close()
    return (f"indexed: {created} created · {updated} updated · {unchanged} unchanged\n"
            f"memory_dir: {_memory_dir()}\ndb: {_db_path()}")


def mud_query(intent: str, budget_tokens: int = 800, top_k: int = 5,
              category: str = "", keep_ratio: float = 0.5, view: str = "auto") -> str:
    mud = _open_mud()
    try:
        r = mud.query(intent, budget_tokens=int(budget_tokens), top_k=int(top_k),
                      category=category or None, view=view, keep_ratio=float(keep_ratio))
    finally:
        mud.close()
    lines = [f"intent: {r['intent']} · tokens_used: {r['context_tokens_used']} / {r['budget_tokens']}"]
    for s in r["selected"]:
        body = s.get("content") or s.get("value") or ""
        lines.append(f"\n--- {s['pointer']} [{s['view']}] hash {s['content_hash']}\n{body}")
    if r["omitted"]:
        lines.append("\nomitted (budget_exceeded): " + ", ".join(o["uri"] for o in r["omitted"]))
    if not r["selected"]:
        lines.append("(no results — write blocks with mud_write or run mud_index)")
    return "\n".join(lines)


def mud_resolve(uri: str) -> str:
    mud = _open_mud()
    try:
        b = mud.resolve(uri)
    finally:
        mud.close()
    if not b:
        return f"block not found: {uri}"
    return (f"{b['uri']}@v{b['version']} · {b['content_hash']} · {b['updated_at']} "
            f"by {b['updated_by']}\ncategory: {b['category']} · title: {b['title']}\n"
            f"tags: {b['tags']}\n\n{b['content']}")


def mud_write(uri: str, content: str, title: str = "", category: str = "",
              summary: str = "", tags: str = "", before_hash: str = "",
              reason: str = "", actor: str = "") -> str:
    mud = _open_mud()
    try:
        tag_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else None
        r = mud.write(
            uri, content,
            category=category or None,
            title=title or None,
            summary=summary or None,
            tags=tag_list,
            before_hash=before_hash or None,
            actor=actor or _default_actor(),
            reason=reason or None,
        )
    except Conflict:
        current = mud.resolve(uri)
        cur_hash = current["content_hash"] if current else "(does not exist)"
        return (f"CONFLICT on {uri}: block changed since last read. "
                f"Current hash: {cur_hash}. Re-read with mud_resolve and retry with before_hash.")
    finally:
        mud.close()
    return f"ok: {r['op']} {r['uri']}@v{r['version']} · {r['content_hash']}"


def mud_audit(uri: str = "", limit: int = 20) -> str:
    mud = _open_mud()
    try:
        rows = mud.audit(uri or None, int(limit))
    finally:
        mud.close()
    if not rows:
        return "no writes recorded"
    return "\n".join(
        f"v{r['version']} {r['op']:6} {r['ts']} · {r['actor']} · {r['reason'] or ''} · {r['uri']}"
        for r in rows
    )


def mud_list(category: str = "", limit: int = 100) -> str:
    mud = _open_mud()
    try:
        rows = mud.list_blocks(category=category or None, limit=int(limit))
    finally:
        mud.close()
    if not rows:
        return "no blocks stored"
    return (f"{len(rows)} blocks\n" +
            "\n".join(
                f"{r['uri']}@v{r['version']} · {r['size_chars']} chars · {r['updated_at']} · [{r['category']}]"
                for r in rows
            ))


# --------------------------------------------------------------------------- #
# MCP Tool Catalog
# --------------------------------------------------------------------------- #
TOOLS = [
    {
        "name": "mud_query",
        "description": "Search MUD memory blocks by intent within a strict token budget "
                       "(BM25 FTS5 + relevance-gap reranking). Returns full, summary, or pointer views.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "intent": {"type": "string", "description": "Natural-language search query"},
                "budget_tokens": {"type": "integer", "description": "Max context tokens (default 800)"},
                "top_k": {"type": "integer", "description": "Max candidate blocks (default 5)"},
                "category": {"type": "string", "description": "Optional category filter"},
                "keep_ratio": {"type": "number", "description": "Relevance-gap cutoff 0..1 (default 0.5)"},
                "view": {"type": "string", "description": "auto | full | summary"},
            },
            "required": ["intent"],
        },
        "fn": mud_query,
    },
    {
        "name": "mud_resolve",
        "description": "Fetch a complete MUD block by URI or versioned pointer (e.g. mud:knowledge/db/pool@v2).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "uri": {"type": "string", "description": "Block URI or versioned pointer"},
            },
            "required": ["uri"],
        },
        "fn": mud_resolve,
    },
    {
        "name": "mud_write",
        "description": "Create or update a MUD block with optimistic concurrency. "
                       "If updating an existing block, pass before_hash from mud_resolve to prevent overwrites.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "uri": {"type": "string", "description": "Block URI (e.g. mud:knowledge/api/auth)"},
                "content": {"type": "string", "description": "Block content (text or JSON string)"},
                "title": {"type": "string"},
                "category": {"type": "string"},
                "summary": {"type": "string"},
                "tags": {"type": "string", "description": "Comma-separated tags"},
                "before_hash": {"type": "string", "description": "Required when updating an existing block"},
                "reason": {"type": "string", "description": "Why this change is made"},
                "actor": {"type": "string", "description": "Agent/author identifier"},
            },
            "required": ["uri", "content"],
        },
        "fn": mud_write,
    },
    {
        "name": "mud_list",
        "description": "List stored MUD blocks with version, size, timestamp, and category.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {"type": "string"},
                "limit": {"type": "integer", "description": "Max blocks (default 100)"},
            },
        },
        "fn": mud_list,
    },
    {
        "name": "mud_audit",
        "description": "Read the append-only audit trail of MUD writes (actor, version, timestamp, reason).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "uri": {"type": "string", "description": "Optional block URI filter"},
                "limit": {"type": "integer", "description": "Max entries (default 20)"},
            },
        },
        "fn": mud_audit,
    },
    {
        "name": "mud_index",
        "description": "Index markdown/text files from MUD_MEMORY_DIR into MUD blocks (uri: mud:memory/<path>).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "actor": {"type": "string"},
                "only_if_changed": {"type": "boolean", "description": "Skip unchanged files (default true)"},
            },
        },
        "fn": mud_index,
    },
    {
        "name": "memory_list",
        "description": "List files inside the optional MUD_MEMORY_DIR markdown folder.",
        "inputSchema": {"type": "object", "properties": {}},
        "fn": memory_list,
    },
    {
        "name": "memory_read",
        "description": "Read a line range from a file inside MUD_MEMORY_DIR.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative path inside MUD_MEMORY_DIR"},
                "offset": {"type": "integer", "description": "Starting line (0-based)"},
                "limit": {"type": "integer", "description": "Lines to read (default 300)"},
            },
            "required": ["path"],
        },
        "fn": memory_read,
    },
    {
        "name": "memory_search",
        "description": "Search text across files inside MUD_MEMORY_DIR.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "description": "Max matches (default 30)"},
                "context": {"type": "integer", "description": "Context lines (default 1)"},
            },
            "required": ["query"],
        },
        "fn": memory_search,
    },
    {
        "name": "memory_append",
        "description": "Append a note to a markdown file inside MUD_MEMORY_DIR without overwriting.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "text": {"type": "string"},
                "title": {"type": "string"},
            },
            "required": ["path", "text"],
        },
        "fn": memory_append,
    },
]

TOOLS_BY_NAME = {t["name"]: t for t in TOOLS}


def tool_catalog():
    return [{k: t[k] for k in ("name", "description", "inputSchema")} for t in TOOLS]


def list_resources():
    return [
        {"uri": f"memory://{rel}", "name": rel, "mimeType": "text/markdown",
         "description": f"MUD memory file — {rel}"}
        for rel, _ in _memory_files()
    ]


def read_resource(uri: str):
    if not uri.startswith("memory://"):
        raise ValueError(f"unknown resource URI: {uri}")
    rel = uri[len("memory://"):]
    full = _safe_path(rel)
    with open(full, encoding="utf-8", errors="replace") as fh:
        return {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": fh.read()}]}


# --------------------------------------------------------------------------- #
# JSON-RPC 2.0 stdio loop
# --------------------------------------------------------------------------- #
def handle_message(msg):
    method = msg.get("method")
    rid = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        req_ver = params.get("protocolVersion") or PROTOCOL_VERSION
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": req_ver,
            "capabilities": {"tools": {"listChanged": False}, "resources": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
            "instructions": (
                "MUD (Unified Distributed Memory) server. Query shared memory with mud_query "
                "(token-budgeted) and resolve pointers with mud_resolve. Write updates with "
                "mud_write passing before_hash for optimistic concurrency."
            ),
        }}

    if method in ("notifications/initialized", "initialized", "notifications/cancelled"):
        return None

    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": tool_catalog()}}

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        tool = TOOLS_BY_NAME.get(name)
        if not tool:
            return {"jsonrpc": "2.0", "id": rid,
                    "error": {"code": -32602, "message": f"unknown tool: {name}"}}
        try:
            return {"jsonrpc": "2.0", "id": rid, "result": _text_result(tool["fn"](**args))}
        except Exception as e:
            return {"jsonrpc": "2.0", "id": rid,
                    "result": {"content": [{"type": "text", "text": f"error in {name}: {type(e).__name__}: {e}"}],
                               "isError": True}}

    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"resources": list_resources()}}

    if method == "resources/read":
        try:
            return {"jsonrpc": "2.0", "id": rid, "result": read_resource(params.get("uri", ""))}
        except Exception as e:
            return {"jsonrpc": "2.0", "id": rid,
                    "error": {"code": -32602, "message": str(e)}}

    if rid is None:
        return None
    return {"jsonrpc": "2.0", "id": rid,
            "error": {"code": -32601, "message": f"unsupported method: {method}"}}


def main():
    if "--index" in sys.argv:
        print(mud_index())
        return

    if os.environ.get("MUD_INDEX_ON_START", "1") != "0" and os.path.isdir(_memory_dir()):
        try:
            mud_index()
        except Exception:
            pass

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            print(json.dumps({"jsonrpc": "2.0", "id": None,
                              "error": {"code": -32700, "message": "Invalid JSON"}}),
                  flush=True)
            continue
        if isinstance(msg, list):
            replies = [r for r in (handle_message(m) for m in msg) if r]
            if replies:
                print(json.dumps(replies, ensure_ascii=False), flush=True)
            continue
        out = handle_message(msg)
        if out:
            print(json.dumps(out, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
