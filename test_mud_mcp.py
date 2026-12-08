#!/usr/bin/env python3
"""
MUD MCP Server Test Suite — stdio JSON-RPC 2.0 integration tests (stdlib only).

    python -m unittest test_mud_mcp.py -v
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

BASE = os.path.dirname(os.path.abspath(__file__))
SERVER_SCRIPT = os.path.join(BASE, "mud_mcp.py")


class MUDMCPTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmpdir, "mcp.db")
        self.mem_dir = os.path.join(self.tmpdir, "memory")
        os.makedirs(self.mem_dir, exist_ok=True)
        with open(os.path.join(self.mem_dir, "notes.md"), "w", encoding="utf-8") as fh:
            fh.write("# Architecture Notes\nPostgreSQL pool size is 32 in production.\n")

        env = os.environ.copy()
        env["MUD_DB"] = self.db_path
        env["MUD_MEMORY_DIR"] = self.mem_dir
        env["MUD_ACTOR"] = "test-mcp-client"
        env["MUD_INDEX_ON_START"] = "1"
        env["PYTHONUTF8"] = "1"

        self.proc = subprocess.Popen(
            [sys.executable, SERVER_SCRIPT],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=env,
        )

    def tearDown(self):
        if self.proc.stdin and not self.proc.stdin.closed:
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        if self.proc.stdout:
            self.proc.stdout.close()
        if self.proc.stderr:
            self.proc.stderr.close()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _rpc(self, obj):
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()
        if "id" not in obj:
            return None
        line = self.proc.stdout.readline()
        self.assertTrue(line, "Expected JSON-RPC response line from MCP server")
        return json.loads(line)

    def _call_tool(self, name, arguments=None, rid=1):
        resp = self._rpc({
            "jsonrpc": "2.0",
            "id": rid,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        })
        self.assertIn("result", resp)
        return "\n".join(c.get("text", "") for c in resp["result"].get("content", []))

    def test_mcp_full_lifecycle(self):
        # 1. Initialize handshake
        init = self._rpc({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "ci", "version": "1"}},
        })
        self.assertEqual(init["result"]["serverInfo"]["name"], "mud-memory")
        self._rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})

        # 2. List tools
        listed = self._rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = {t["name"] for t in listed["result"]["tools"]}
        for expected in ("mud_query", "mud_resolve", "mud_write", "mud_audit", "mud_list", "mud_index"):
            self.assertIn(expected, names)

        # 3. Query auto-indexed markdown note
        q_out = self._call_tool("mud_query", {"intent": "PostgreSQL pool size", "budget_tokens": 300}, rid=3)
        self.assertIn("mud:memory/notes.md", q_out)

        # 4. Write + resolve by versioned pointer + optimistic conflict check
        w1 = self._call_tool("mud_write", {
            "uri": "mud:ops/cache",
            "content": "Redis TTL = 300s",
            "title": "Cache TTL",
            "category": "ops",
            "tags": "redis,cache",
        }, rid=4)
        self.assertIn("ok: create mud:ops/cache@v1", w1)

        resolved = self._call_tool("mud_resolve", {"uri": "mud:ops/cache@v1"}, rid=5)
        self.assertIn("Redis TTL = 300s", resolved)

        conflict = self._call_tool("mud_write", {
            "uri": "mud:ops/cache",
            "content": "Redis TTL = 600s",
            "before_hash": "sha256:stalehash",
        }, rid=6)
        self.assertIn("CONFLICT", conflict)

        # 5. Path traversal protection on memory_read
        trav = self._call_tool("memory_read", {"path": "../../etc/passwd"}, rid=7)
        self.assertIn("path outside memory directory", trav)

        # 6. Audit & resources
        audit = self._call_tool("mud_audit", {"uri": "mud:ops/cache"}, rid=8)
        self.assertIn("test-mcp-client", audit)

        resources = self._rpc({"jsonrpc": "2.0", "id": 9, "method": "resources/list"})
        uris = [r["uri"] for r in resources["result"]["resources"]]
        self.assertIn("memory://notes.md", uris)


if __name__ == "__main__":
    unittest.main(verbosity=2)
