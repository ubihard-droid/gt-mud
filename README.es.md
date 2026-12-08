# MUD — Memoria Unificada Distribuida

> **Memoria compartida multiagente con presupuesto de atención:** cada agente resuelve punteros hacia el bloque exacto que necesita en lugar de volcar archivos enteros al contexto — con concurrencia optimista para que nunca se pisen entre sí.

[![CI](https://github.com/ubihard-droid/gt-mud/actions/workflows/ci.yml/badge.svg)](https://github.com/ubihard-droid/gt-mud/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.9%2B-3776AB)
![deps](https://img.shields.io/badge/núcleo%20y%20MCP-solo%20stdlib-success)
[![license](https://img.shields.io/badge/licencia-MIT-blue)](LICENSE)

*[Read in English → README.md](README.md)*

---

## ¿Qué resuelve MUD?

Cuando varios agentes de IA (Antigravity, Claude Code, Cursor, Codex, etc.) comparten contexto cargando archivos completos, el prompt se infla, suben los costos y la latencia, y dos escrituras simultáneas terminan pisándose.

**MUD invierte el modelo:**

```text
  Agente A / Agente B / Agente C  (MCP stdio · API Python · HTTP)
                       │
          intención + presupuesto de tokens + before_hash
                       ▼
  ┌──────────────────────────────────────────────────────────┐
  │                   Núcleo MUD (mud.py)                    │
  │  SQLite WAL + FTS5 BM25 + Reranker keep_ratio + Audit    │
  │  full  →  summary  →  pointer (@vN)  →  omitted          │
  └──────────────────────────────────────────────────────────┘
```

- **Cero dependencias externas** para el núcleo, la demo, el benchmark y el **servidor MCP por stdio (`mud_mcp.py`)**.
- **99.7% menos tokens de contexto** en el benchmark reproducible (`8.722 → 28` tokens, `100%` hit rate, `80%` precisión).
- **Concurrencia optimista (`before_hash`):** si otro agente modificó el bloque antes, la escritura se rechaza (`Conflict` / `HTTP 409`) sin corromper nada.
- **Auditoría append-only:** cada cambio queda registrado con actor, versión, hash, fecha y motivo.

---

## Probarlo en 10 segundos

```bash
git clone https://github.com/ubihard-droid/gt-mud.git
cd gt-mud
python mud.py demo
```

---

## Conectarlo por MCP (Antigravity · Claude Code · Cursor)

```json
{
  "mcpServers": {
    "mud-memory": {
      "command": "python",
      "args": ["/ruta/a/gt-mud/mud_mcp.py"],
      "env": {
        "MUD_DB": "/ruta/a/mud.db",
        "MUD_MEMORY_DIR": "/ruta/a/notas-markdown-opcional",
        "MUD_ACTOR": "claude-code"
      }
    }
  }
}
```

Herramientas MCP incluidas: `mud_query`, `mud_resolve`, `mud_write`, `mud_list`, `mud_audit`, `mud_index`, más `memory_list`, `memory_read`, `memory_search` y `memory_append`.

---

## Implementado hoy vs. Roadmap

| Capacidad | Estado | Archivo |
| --- | --- | --- |
| SQLite WAL + FTS5 + URIs `mud:` + content hash | Implementado | [`mud.py`](mud.py) |
| Concurrencia optimista (`before_hash` + `BEGIN IMMEDIATE`) | Implementado | [`mud.py`](mud.py) |
| Consulta con presupuesto (`full → summary → pointer → omitted`) | Implementado | [`mud.py`](mud.py) |
| Reranking por brecha de relevancia (`keep_ratio=0.5`) | Implementado | [`mud.py`](mud.py) |
| Servidor MCP stdio sin dependencias (`mud_mcp.py`) | Implementado | [`mud_mcp.py`](mud_mcp.py) |
| API HTTP opcional (FastAPI) | Implementado | [`mud.py`](mud.py) |
| Índice vectorial/grafo, Vault/ACL, motor de consolidación | Especificación / Roadmap | [`MUD-V3.md`](MUD-V3.md) |

## Tests y Benchmark

```bash
python -m unittest -v
python bench.py
```

## Licencia

[Licencia MIT](LICENSE)
