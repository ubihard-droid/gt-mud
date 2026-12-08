# MUD — Unified Distributed Memory

> **Shared multi-agent memory with a token budget:** agents resolve pointers to the exact block they need instead of dumping whole files into context — with optimistic concurrency so agents never overwrite each other.

[![CI](https://github.com/ubihard-droid/gt-mud/actions/workflows/ci.yml/badge.svg)](https://github.com/ubihard-droid/gt-mud/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.9%2B-3776AB)
![deps](https://img.shields.io/badge/core%20%26%20MCP-stdlib%20only-success)
[![license](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

*[Leer en español → README.es.md](README.es.md)*

---

## Why MUD?

In multi-agent setups (Antigravity, Claude Code, Cursor, Codex, custom pipelines), dumping entire `MEMORY.md` files into every prompt inflates context, increases latency/cost, and causes silent race overwrites when two agents update shared facts.

**MUD inverts the model:**

```text
  Agent A / Agent B / Agent C  (MCP stdio · Python API · HTTP)
                       │
          intent + token budget + before_hash
                       ▼
  ┌──────────────────────────────────────────────────────────┐
  │                   MUD Core (mud.py)                      │
  │  SQLite WAL + FTS5 BM25 + keep_ratio Reranker + Audit    │
  │  full  →  summary  →  pointer (@vN)  →  omitted          │
  └──────────────────────────────────────────────────────────┘
```

- **Zero dependencies** for core, CLI demo, benchmark, and the **stdio MCP server** (`mud_mcp.py`).
- **99.7% fewer context tokens** in the reproducible stdlib benchmark (`8,722 → 28` tokens, `100%` hit rate, `80%` precision).
- **Optimistic concurrency (`before_hash`)**: concurrent writers serialize via `BEGIN IMMEDIATE` and stale writes raise `Conflict` (`HTTP 409`) instead of corrupting state.
- **Full audit trail**: append-only `writes_log` tracks actor, version, hash, timestamp, and reason.

---

## 10-Second Demo (Zero Dependencies)

```bash
git clone https://github.com/ubihard-droid/gt-mud.git
cd gt-mud
python mud.py demo
```

Watch two agents collaborate on a shared block while a third agent with a stale hash is cleanly blocked — zero external packages required.

---

## Connect as an MCP Server (Antigravity · Claude Code · Cursor)

`mud_mcp.py` implements **MCP over stdio (JSON-RPC 2.0)** using only the Python standard library.

```json
{
  "mcpServers": {
    "mud-memory": {
      "command": "python",
      "args": ["/path/to/gt-mud/mud_mcp.py"],
      "env": {
        "MUD_DB": "/path/to/mud.db",
        "MUD_MEMORY_DIR": "/path/to/optional-markdown-notes",
        "MUD_ACTOR": "claude-code"
      }
    }
  }
}
```

### Exposed MCP Tools
| Tool | Purpose |
| --- | --- |
| `mud_query` | Token-budgeted FTS5 search with relevance-gap reranking (`keep_ratio=0.5`) |
| `mud_resolve` | Fetch full block by URI or versioned pointer (`mud:knowledge/db/pool@v2`) |
| `mud_write` | Create/update block with `before_hash` optimistic concurrency |
| `mud_list` | List blocks with version, size, timestamp, and category |
| `mud_audit` | Inspect append-only write history |
| `mud_index` | Index `.md`/`.txt`/`.json` files from `MUD_MEMORY_DIR` into MUD blocks |
| `memory_list` / `memory_read` / `memory_search` / `memory_append` | Optional safe file tools scoped inside `MUD_MEMORY_DIR` |

---

## Python API & Optional HTTP Server

```python
from mud import MUD, Conflict

m = MUD("mud.db")
r = m.write(
    "mud:knowledge/db/pool",
    {"pool_size": 20, "env": "production"},
    category="ops",
    title="Postgres pool",
    summary="Production pool_size=20",
    tags=["db", "postgres"],
    actor="agent-a",
)

# Budget-aware retrieval (returns full, summary, or pointer)
res = m.query("postgres pool production", budget_tokens=200)
block = m.resolve(res["selected"][0]["pointer"])  # supports @vN pointers

# Optimistic update (preserves untouched metadata)
m.write("mud:knowledge/db/pool", {"pool_size": 25}, before_hash=block["content_hash"], actor="agent-b")
m.close()
```

Optional FastAPI server:

```bash
pip install -e ".[http]"
python mud.py serve   # http://127.0.0.1:8077
```

Endpoints: `GET /health` · `POST /query` · `POST /write` · `POST /resolve` (`{"uri": "..."}`) · `GET /resolve?uri=...` · `GET /blocks` · `GET /audit`

---

## Benchmark

![MUD Benchmark: 99.7% fewer tokens, 20% to 80% precision, 100% hit rate](assets/benchmark.svg)

[`bench.py`](bench.py) seeds **150 blocks** (12 needle facts + 138 distractors) with fixed seed `42` and runs 12 queries with `budget_tokens=400`. Dumping all memory costs **8,722 tokens**:

| Metric | MUD (`keep_ratio=0.0`) | MUD + rerank (`keep_ratio=0.5`, default) |
| --- | --- | --- |
| Avg. context tokens | 110 | **28** |
| Token savings vs. flat dump | 98.7% | **99.7%** |
| Context hit rate (recall) | 100% | **100%** |
| Context precision | 20% | **80%** |

Reproduce locally: `python bench.py`

---

## Implemented Now vs. Architecture Roadmap

| Capability | Status | Location |
| --- | --- | --- |
| SQLite WAL + FTS5 + `mud:` URIs + content hashing | Implemented | [`mud.py`](mud.py) |
| Optimistic concurrency (`before_hash` + `BEGIN IMMEDIATE`) | Implemented | [`mud.py`](mud.py) |
| Token-budgeted query (`full → summary → pointer → omitted`) | Implemented | [`mud.py`](mud.py) |
| Relevance-gap reranker (`keep_ratio`) | Implemented | [`mud.py`](mud.py) |
| Append-only write audit log | Implemented | [`mud.py`](mud.py) |
| Zero-dependency MCP stdio server + markdown indexer | Implemented | [`mud_mcp.py`](mud_mcp.py) |
| Optional FastAPI HTTP API | Implemented | [`mud.py`](mud.py) |
| Hybrid vector/graph index, Vault/ACL secret redaction, consolidation engine | Specification / Roadmap | [`MUD-V3.md`](MUD-V3.md) |

---

## Tests

```bash
python -m unittest -v
```

Runs core unit + concurrency tests (`test_mud.py`) and end-to-end stdio JSON-RPC MCP tests (`test_mud_mcp.py`) with zero external dependencies.

## License

[MIT License](LICENSE)
