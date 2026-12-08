#!/usr/bin/env python3
"""
MUD — Unified Distributed Memory (core)
A shared source of truth that multiple AI agents read and write without
overwriting each other, delivering only the minimum relevant context within
an explicit token budget.

Core design (zero external dependencies):
  - Single SQLite + FTS5 database file (WAL mode, thread-safe)
  - Every block has: uri + content_hash + version
  - /query   : full-text search with token budget & relevance-gap reranking
  - /write   : optimistic concurrency via before_hash (no silent overwrites)
  - /resolve : fetch full block by URI or pointer (e.g. mud:a/b@v2)
  - /audit   : append-only log of who changed what and why

Usage:
  python mud.py demo            # 2-agent collaboration + conflict demo (stdlib only)
  python mud.py serve           # start HTTP API (requires: pip install fastapi uvicorn)
"""

import hashlib
import json
import math
import re
import sqlite3
import sys
import threading
import time
from typing import Optional

DB_PATH = "mud.db"


# ---------------------------------------------------------------------------
# Core helpers
# ---------------------------------------------------------------------------

def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _hash(content: str) -> str:
    return "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]


def _est_tokens(text: str) -> int:
    # Fast, deterministic approximation: ~4 characters per token
    return max(1, math.ceil(len(text) / 4))


def _normalize_uri(uri: str) -> str:
    """Strip optional pointer version (@vN / @sha256:...) and #fragment suffixes."""
    base = uri.split("#", 1)[0]
    if "@" in base:
        base = base.rsplit("@", 1)[0]
    return base.strip()


def _fts_query(intent: str) -> str:
    # Sanitize natural-language intent into safe quoted OR terms for FTS5
    words = re.findall(r"\w+", intent, flags=re.UNICODE)
    words = [w for w in words if len(w) > 1][:12]
    if not words:
        return '""'
    return " OR ".join(f'"{w}"' for w in words)


class Conflict(Exception):
    """Optimistic concurrency error: the block changed since the agent read it."""


class MUD:
    def __init__(self, path: str = DB_PATH):
        self._lock = threading.RLock()
        self.db = sqlite3.connect(path, timeout=10.0, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self._init_schema()

    def _init_schema(self):
        with self._lock:
            self.db.executescript(
                """
                CREATE TABLE IF NOT EXISTS blocks (
                    uri          TEXT PRIMARY KEY,
                    category     TEXT,
                    title        TEXT,
                    content      TEXT NOT NULL,
                    summary      TEXT,
                    tags         TEXT,
                    content_hash TEXT NOT NULL,
                    version      INTEGER NOT NULL,
                    updated_at   TEXT NOT NULL,
                    updated_by   TEXT
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS blocks_fts USING fts5(
                    uri UNINDEXED, title, summary, content, tags,
                    content='blocks', content_rowid='rowid'
                );

                -- Keep FTS index synchronized with source-of-truth blocks table
                CREATE TRIGGER IF NOT EXISTS blocks_ai AFTER INSERT ON blocks BEGIN
                    INSERT INTO blocks_fts(rowid, uri, title, summary, content, tags)
                    VALUES (new.rowid, new.uri, new.title, new.summary, new.content, new.tags);
                END;
                CREATE TRIGGER IF NOT EXISTS blocks_ad AFTER DELETE ON blocks BEGIN
                    INSERT INTO blocks_fts(blocks_fts, rowid, uri, title, summary, content, tags)
                    VALUES ('delete', old.rowid, old.uri, old.title, old.summary, old.content, old.tags);
                END;
                CREATE TRIGGER IF NOT EXISTS blocks_au AFTER UPDATE ON blocks BEGIN
                    INSERT INTO blocks_fts(blocks_fts, rowid, uri, title, summary, content, tags)
                    VALUES ('delete', old.rowid, old.uri, old.title, old.summary, old.content, old.tags);
                    INSERT INTO blocks_fts(rowid, uri, title, summary, content, tags)
                    VALUES (new.rowid, new.uri, new.title, new.summary, new.content, new.tags);
                END;

                CREATE TABLE IF NOT EXISTS writes_log (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    uri         TEXT NOT NULL,
                    op          TEXT NOT NULL,          -- create | update
                    before_hash TEXT,
                    after_hash  TEXT NOT NULL,
                    version     INTEGER NOT NULL,
                    actor       TEXT,
                    reason      TEXT,
                    ts          TEXT NOT NULL
                );
                """
            )
            self.db.commit()

    # -- optimistic concurrency write ---------------------------------------
    def write(self, uri, content, *, category=None, title=None, summary=None,
              tags=None, before_hash=None, actor=None, reason=None) -> dict:
        uri = _normalize_uri(uri)
        if isinstance(content, (dict, list)):
            content = json.dumps(content, ensure_ascii=False)
        tags_val = ",".join(tags) if isinstance(tags, list) else tags
        after_hash = _hash(content)

        with self._lock:
            # BEGIN IMMEDIATE acquires write lock upfront to prevent race conditions
            self.db.execute("BEGIN IMMEDIATE")
            try:
                row = self.db.execute(
                    "SELECT category, title, summary, tags, content_hash, version "
                    "FROM blocks WHERE uri=?",
                    (uri,),
                ).fetchone()

                if row is None:
                    if before_hash not in (None, ""):
                        raise Conflict(f"{uri} does not exist, but before_hash was provided")
                    version, op = 1, "create"
                    self.db.execute(
                        """INSERT INTO blocks
                           (uri, category, title, content, summary, tags,
                            content_hash, version, updated_at, updated_by)
                           VALUES (?,?,?,?,?,?,?,?,?,?)""",
                        (uri, category, title, content, summary, tags_val or "",
                         after_hash, version, _now(), actor),
                    )
                else:
                    if before_hash != row["content_hash"]:
                        raise Conflict(
                            f"conflict on {uri}: expected {row['content_hash']}, "
                            f"got {before_hash!r}. Re-read and retry."
                        )
                    version, op = row["version"] + 1, "update"
                    # Preserve existing metadata when omitted by partial update
                    new_category = row["category"] if category is None else category
                    new_title = row["title"] if title is None else title
                    new_summary = row["summary"] if summary is None else summary
                    new_tags = row["tags"] if tags_val is None else tags_val
                    self.db.execute(
                        """UPDATE blocks SET category=?, title=?, content=?, summary=?,
                           tags=?, content_hash=?, version=?, updated_at=?, updated_by=?
                           WHERE uri=?""",
                        (new_category, new_title, content, new_summary, new_tags,
                         after_hash, version, _now(), actor, uri),
                    )

                self.db.execute(
                    """INSERT INTO writes_log
                       (uri, op, before_hash, after_hash, version, actor, reason, ts)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (uri, op, before_hash, after_hash, version, actor, reason, _now()),
                )
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise

        return {"uri": uri, "op": op, "version": version,
                "content_hash": after_hash}

    # -- pointer / URI resolution -------------------------------------------
    def resolve(self, uri: str) -> Optional[dict]:
        clean_uri = _normalize_uri(uri)
        with self._lock:
            row = self.db.execute(
                "SELECT * FROM blocks WHERE uri=?", (clean_uri,)
            ).fetchone()
        return dict(row) if row else None

    # -- list blocks --------------------------------------------------------
    def list_blocks(self, category: Optional[str] = None, limit: int = 100) -> list:
        sql = (
            "SELECT uri, category, title, version, content_hash, updated_at, "
            "length(content) AS size_chars FROM blocks "
        )
        params = []
        if category:
            sql += "WHERE category = ? "
            params.append(category)
        sql += "ORDER BY updated_at DESC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            rows = self.db.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    # -- token-budgeted query -----------------------------------------------
    def query(self, intent, *, budget_tokens=800, top_k=5,
              category=None, view="auto", keep_ratio=0.5) -> dict:
        """
        Query blocks by natural-language intent within an explicit token budget.

        keep_ratio: relevance-gap reranking cutoff (default 0.5).
          0.0   -> disabled: return up to top_k BM25 matches.
          0<r<1 -> discard matches whose relevance is below (best * r).
                   The top match is always kept; raises context precision
                   without sacrificing recall when a clear match exists.
        """
        match = _fts_query(intent)
        sql = (
            "SELECT b.uri, b.category, b.title, b.summary, b.content, "
            "b.content_hash, b.version, bm25(blocks_fts) AS rank "
            "FROM blocks_fts JOIN blocks b ON b.rowid = blocks_fts.rowid "
            "WHERE blocks_fts MATCH ? "
        )
        params = [match]
        if category:
            sql += "AND b.category = ? "
            params.append(category)
        sql += "ORDER BY rank LIMIT ?"  # bm25: lower = more relevant
        params.append(int(top_k))

        with self._lock:
            rows = self.db.execute(sql, params).fetchall()

        # Relevance-gap reranking: convert bm25 rank to positive relevance = -rank
        if rows and keep_ratio > 0.0:
            rels = [-r["rank"] for r in rows]
            best = rels[0]
            if best > 0:
                cut = best * keep_ratio
                rows = [r for r, rel in zip(rows, rels) if rel >= cut]

        selected, omitted, used = [], [], 0
        for r in rows:
            pointer = f"{r['uri']}@v{r['version']}"
            full = r["content"]
            summ = r["summary"] or (full[:160] + ("…" if len(full) > 160 else ""))

            if view in ("auto", "full") and used + _est_tokens(full) <= budget_tokens:
                chosen, payload = "full", full
            elif view in ("auto", "full", "summary") and used + _est_tokens(summ) <= budget_tokens:
                chosen, payload = "summary", summ
            elif used + _est_tokens(pointer) <= budget_tokens:
                chosen, payload = "pointer", pointer
            else:
                omitted.append({"uri": r["uri"], "pointer": pointer,
                                "reason": "budget_exceeded"})
                continue

            used += _est_tokens(payload)
            selected.append({
                "uri": r["uri"], "pointer": pointer, "view": chosen,
                "content_hash": r["content_hash"],
                ("content" if chosen == "full" else "value"): payload,
            })

        return {"intent": intent, "budget_tokens": budget_tokens,
                "context_tokens_used": used, "selected": selected,
                "omitted": omitted}

    # -- lifecycle ----------------------------------------------------------
    def close(self):
        with self._lock:
            self.db.close()

    # -- audit trail --------------------------------------------------------
    def audit(self, uri: Optional[str] = None, limit: int = 50) -> list:
        with self._lock:
            if uri:
                clean_uri = _normalize_uri(uri)
                rows = self.db.execute(
                    "SELECT * FROM writes_log WHERE uri=? ORDER BY id DESC LIMIT ?",
                    (clean_uri, int(limit)),
                ).fetchall()
            else:
                rows = self.db.execute(
                    "SELECT * FROM writes_log ORDER BY id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
        return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Optional HTTP API (lazy imports: core & demo require only stdlib)
# ---------------------------------------------------------------------------

def build_app(db_path: str = DB_PATH):
    from fastapi import FastAPI, HTTPException
    from pydantic import BaseModel

    mud = MUD(db_path)
    app = FastAPI(title="MUD — Unified Distributed Memory", version="0.3.0")

    class WriteReq(BaseModel):
        uri: str
        content: object
        category: Optional[str] = None
        title: Optional[str] = None
        summary: Optional[str] = None
        tags: Optional[list] = None
        before_hash: Optional[str] = None
        actor: Optional[str] = None
        reason: Optional[str] = None

    class QueryReq(BaseModel):
        intent: str
        budget_tokens: int = 800
        top_k: int = 5
        category: Optional[str] = None
        view: str = "auto"
        keep_ratio: float = 0.5

    class ResolveReq(BaseModel):
        uri: str

    @app.get("/health")
    def health():
        return {"ok": True, "ts": _now()}

    @app.post("/write")
    def write(req: WriteReq):
        try:
            return mud.write(req.uri, req.content, category=req.category,
                             title=req.title, summary=req.summary, tags=req.tags,
                             before_hash=req.before_hash, actor=req.actor,
                             reason=req.reason)
        except Conflict as e:
            raise HTTPException(status_code=409, detail=str(e))

    @app.post("/query")
    def query(req: QueryReq):
        return mud.query(req.intent, budget_tokens=req.budget_tokens,
                         top_k=req.top_k, category=req.category, view=req.view,
                         keep_ratio=req.keep_ratio)

    @app.post("/resolve")
    def resolve_post(req: ResolveReq):
        block = mud.resolve(req.uri)
        if not block:
            raise HTTPException(status_code=404, detail=f"{req.uri} not found")
        return block

    @app.get("/resolve")
    def resolve_get(uri: str):
        block = mud.resolve(uri)
        if not block:
            raise HTTPException(status_code=404, detail=f"{uri} not found")
        return block

    @app.get("/blocks")
    def list_blocks(category: Optional[str] = None, limit: int = 100):
        return mud.list_blocks(category=category, limit=limit)

    @app.get("/audit")
    def audit(uri: Optional[str] = None, limit: int = 50):
        return mud.audit(uri, limit)

    return app


def serve():
    import os
    import uvicorn
    db_path = os.environ.get("MUD_DB", DB_PATH)
    host = os.environ.get("MUD_HOST", "127.0.0.1")
    port = int(os.environ.get("MUD_PORT", "8077"))
    uvicorn.run(build_app(db_path), host=host, port=port)


# ---------------------------------------------------------------------------
# Zero-dependency demo: multiple agents sharing one source of truth
# ---------------------------------------------------------------------------

def demo():
    import os
    demo_db = "mud_demo.db"
    if os.path.exists(demo_db):
        os.remove(demo_db)
    mud = MUD(demo_db)

    print("== 1) Agent A writes a knowledge block ==")
    r1 = mud.write(
        "mud:knowledge/db/pool",
        {"pool_size": 20, "db": "postgres", "env": "production"},
        category="environment", title="PostgreSQL connection pool",
        summary="Production PostgreSQL: pool_size=20.",
        tags=["db", "postgres", "production"],
        actor="agent-a", reason="initial configuration")
    print("  ->", r1)

    print("\n== 2) Agent B queries with a token budget (never dumps everything) ==")
    q = mud.query("postgres connection pool production", budget_tokens=200)
    print("  tokens used:", q["context_tokens_used"])
    for s in q["selected"]:
        print("  ->", s["pointer"], f"[{s['view']}]",
              s.get("content") or s.get("value"))

    print("\n== 3) Two agents race to update the SAME block ==")
    current = mud.resolve("mud:knowledge/db/pool@v1")["content_hash"]
    print("  current hash:", current)

    # Agent B writes first with valid hash -> OK
    r2 = mud.write(
        "mud:knowledge/db/pool",
        {"pool_size": 25, "db": "postgres", "env": "production"},
        summary="Production PostgreSQL: pool_size=25 (increased for load).",
        before_hash=current, actor="agent-b", reason="higher traffic observed")
    print("  Agent B OK ->", r2)

    # Agent C writes with STALE hash -> conflict detected (no silent overwrite)
    try:
        mud.write(
            "mud:knowledge/db/pool",
            {"pool_size": 30},
            before_hash=current, actor="agent-c", reason="wanted 30")
    except Conflict as e:
        print("  Agent C BLOCKED ->", e)

    print("\n== 4) Audit trail: who changed what ==")
    for a in mud.audit("mud:knowledge/db/pool"):
        print(f"  v{a['version']} {a['op']:6} by {a['actor']:10} — {a['reason']}")

    print("\nOK. One truth, multiple agents, zero overwrites.")
    mud.close()
    for suffix in ("", "-wal", "-shm"):
        p = demo_db + suffix
        if os.path.exists(p):
            os.remove(p)


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "demo"
    if cmd == "serve":
        serve()
    else:
        demo()


if __name__ == "__main__":
    main()
