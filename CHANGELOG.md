# Changelog

All notable changes to MUD are documented in this file.
Format based on [Keep a Changelog](https://keepachangelog.com/).

## [0.3.0] — 2026-12-07

### Added
- **Zero-dependency MCP stdio server (`mud_mcp.py`)** exposing `mud_query`, `mud_resolve`, `mud_write`, `mud_list`, `mud_audit`, `mud_index`, and optional `MUD_MEMORY_DIR` markdown tools.
- **End-to-end MCP test suite (`test_mud_mcp.py`)** and expanded core concurrency/metadata tests (`test_mud.py`).
- **`pyproject.toml`** packaging (`mud` and `mud-mcp` console scripts).
- **Bilingual documentation**: English `README.md` with architecture diagram, MCP configuration snippets, and Implemented-vs-Roadmap table, plus Spanish `README.es.md`.
- `GET /resolve?uri=...` and `GET /blocks` endpoints in the optional FastAPI app.
- Switched core repository license to **MIT** for frictionless community adoption.

### Fixed
- **FastAPI / multi-thread SQLite safety:** enabled `check_same_thread=False`, `PRAGMA journal_mode=WAL`, `busy_timeout=5000`, and an internal `threading.RLock`.
- **Pointer resolution (`@vN` / `#fragment`):** `MUD.resolve()` and `MUD.audit()` now normalize versioned pointers returned by `query()`.
- **`POST /resolve` consistency:** accepts JSON `{"uri": "..."}` body matching `/write` and `/query`.
- **Metadata preservation on partial `write()` updates:** omitted `category`, `title`, `summary`, or `tags` now preserve existing values instead of overwriting with `None`.
- Changed default `keep_ratio` from `0.0` to `0.5` for higher out-of-the-box precision.

## [0.2.0] — 2026-08-16

### Added
- Relevance-gap reranking (`keep_ratio`) in `query()`.
- Stdlib benchmark (`bench.py`) and initial unit test suite (`test_mud.py`).
- GitHub Actions CI across Python 3.9, 3.11, and 3.13.

### Fixed
- `MUD.close()` properly closes SQLite handle on Windows.

## [0.1.0] — 2026-08-16

### Added
- `MUD-V3.md` architecture specification and initial `mud.py` SQLite + FTS5 MVP.
