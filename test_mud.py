#!/usr/bin/env python3
"""
MUD Core Test Suite — Python stdlib unittest (zero external dependencies).

    python -m unittest -v
"""

import os
import shutil
import tempfile
import threading
import unittest

from mud import MUD, Conflict, _est_tokens, _hash


class MUDTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmpdir, "test.db")
        self.mud = MUD(self.db_path)

    def tearDown(self):
        self.mud.close()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _w(self, uri, content, **kw):
        return self.mud.write(uri, content, actor="test", **kw)

    # -- hashing & token estimation ------------------------------------------
    def test_hash_is_deterministic(self):
        self.assertEqual(_hash("hello"), _hash("hello"))
        self.assertNotEqual(_hash("hello"), _hash("world"))
        self.assertTrue(_hash("x").startswith("sha256:"))

    def test_est_tokens_positive(self):
        self.assertGreaterEqual(_est_tokens(""), 1)
        self.assertLess(_est_tokens("abcd"), _est_tokens("abcd" * 100))

    # -- write & versioning ---------------------------------------------------
    def test_create_starts_at_v1(self):
        r = self._w("mud:test/a", {"x": 1})
        self.assertEqual(r["op"], "create")
        self.assertEqual(r["version"], 1)

    def test_update_increments_version(self):
        r1 = self._w("mud:test/a", {"x": 1})
        r2 = self._w("mud:test/a", {"x": 2}, before_hash=r1["content_hash"])
        self.assertEqual(r2["op"], "update")
        self.assertEqual(r2["version"], 2)

    def test_partial_update_preserves_metadata(self):
        r1 = self._w(
            "mud:test/meta",
            {"pool": 10},
            category="env",
            title="DB Pool",
            summary="Production pool",
            tags=["db", "prod"],
        )
        self._w("mud:test/meta", {"pool": 20}, before_hash=r1["content_hash"])
        block = self.mud.resolve("mud:test/meta")
        self.assertEqual(block["version"], 2)
        self.assertEqual(block["category"], "env")
        self.assertEqual(block["title"], "DB Pool")
        self.assertEqual(block["summary"], "Production pool")
        self.assertEqual(block["tags"], "db,prod")

    # -- optimistic concurrency ----------------------------------------------
    def test_conflict_on_stale_hash(self):
        r1 = self._w("mud:test/a", {"x": 1})
        self._w("mud:test/a", {"x": 2}, before_hash=r1["content_hash"])
        with self.assertRaises(Conflict):
            self._w("mud:test/a", {"x": 3}, before_hash=r1["content_hash"])

    def test_create_with_before_hash_rejected(self):
        with self.assertRaises(Conflict):
            self._w("mud:test/new", {"x": 1}, before_hash="sha256:anything")

    def test_conflict_does_not_corrupt_block(self):
        r1 = self._w("mud:test/a", {"x": 1})
        self._w("mud:test/a", {"x": 2}, before_hash=r1["content_hash"])
        with self.assertRaises(Conflict):
            self._w("mud:test/a", {"x": 3}, before_hash=r1["content_hash"])
        block = self.mud.resolve("mud:test/a")
        self.assertEqual(block["version"], 2)

    def test_threaded_race_only_one_writer_wins(self):
        r1 = self._w("mud:test/race", {"val": 0})
        h0 = r1["content_hash"]
        wins, conflicts = [], []
        barrier = threading.Barrier(6)

        def worker(i):
            barrier.wait()
            try:
                res = self.mud.write("mud:test/race", {"val": i}, before_hash=h0, actor=f"w{i}")
                wins.append(res)
            except Conflict:
                conflicts.append(i)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(wins), 1)
        self.assertEqual(len(conflicts), 5)
        self.assertEqual(self.mud.resolve("mud:test/race")["version"], 2)

    # -- resolution & pointer normalization ----------------------------------
    def test_resolve_missing_returns_none(self):
        self.assertIsNone(self.mud.resolve("mud:test/missing"))

    def test_resolve_accepts_versioned_pointer_and_fragment(self):
        self._w("mud:test/db", "postgres pool 20")
        b1 = self.mud.resolve("mud:test/db@v1")
        b2 = self.mud.resolve("mud:test/db@v1#pool_size")
        self.assertIsNotNone(b1)
        self.assertEqual(b1["uri"], "mud:test/db")
        self.assertEqual(b2["uri"], "mud:test/db")

    # -- query, token budget & reranking -------------------------------------
    def test_query_finds_matching_block(self):
        self._w("mud:test/db", "postgres connection pool production",
                title="pool", summary="postgres pool", tags=["db"])
        res = self.mud.query("postgres pool", budget_tokens=200)
        uris = [s["uri"] for s in res["selected"]]
        self.assertIn("mud:test/db", uris)

    def test_budget_never_exceeded(self):
        for i in range(6):
            self._w(f"mud:test/big{i}", "alpha " * 200,
                    summary="alpha " * 200, tags=["alpha"])
        res = self.mud.query("alpha", budget_tokens=60)
        self.assertLessEqual(res["context_tokens_used"], 60)

    def test_reranking_raises_precision_without_losing_gold(self):
        self._w("mud:test/gold", "alpha beta gamma delta unique target",
                summary="alpha beta gamma delta", tags=["alpha"])
        for i in range(5):
            self._w(f"mud:test/noise{i}", "alpha generic unrelated filler",
                    summary="alpha filler", tags=["alpha"])
        q = "alpha beta gamma delta"
        base = self.mud.query(q, budget_tokens=800, keep_ratio=0.0)
        rr = self.mud.query(q, budget_tokens=800, keep_ratio=0.5)
        self.assertLessEqual(len(rr["selected"]), len(base["selected"]))
        self.assertIn("mud:test/gold", [s["uri"] for s in rr["selected"]])

    # -- list & audit ---------------------------------------------------------
    def test_list_and_audit(self):
        r1 = self._w("mud:test/a", {"x": 1}, category="ops")
        self._w("mud:test/a", {"x": 2}, before_hash=r1["content_hash"])
        blocks = self.mud.list_blocks(category="ops")
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["version"], 2)

        log = self.mud.audit("mud:test/a@v2")
        self.assertEqual(len(log), 2)
        self.assertEqual(log[0]["version"], 2)
        self.assertEqual(log[0]["actor"], "test")


if __name__ == "__main__":
    unittest.main(verbosity=2)
