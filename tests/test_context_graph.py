from contextlib import closing
from dataclasses import replace
from pathlib import Path
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from context_graph import ContextStore, ExportRefused, Note


def note(identifier, project="demo", title="Task guide", body="Record checkpoints.",
         scope="shareable", source="synthetic-fixture"):
    return Note(identifier, project, title, body, source, scope)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "test.db"
        self.s = ContextStore(self.path)
        self.addCleanup(self.s.close)

    def test_idempotence(self):
        record = note("alpha")
        self.assertEqual(self.s.put(record), "created")
        self.assertEqual(self.s.put(record), "unchanged")
        with self.assertRaises(ValueError):
            self.s.put(note("alpha", body="Changed text"))
        for change in ({"project": "other"}, {"source": "other"}, {"scope": "local"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.s.put(replace(record, **change))
        self.assertEqual(self.s.search("checkpoints")[0]["note"]["body"], record.body)

    def test_provenance(self):
        draft = Note("draft", "demo", "Sketch", "Draw a square.", "synthetic-sketch")
        guide = note("guide", source="synthetic-outline")
        self.s.put(draft)
        self.s.put(guide)
        with ContextStore(self.path) as reopened:
            rows = reopened.conn.execute(
                "SELECT note_id, project, source, scope FROM notes ORDER BY note_id"
            )
            self.assertEqual([tuple(row) for row in rows], [
                ("draft", "demo", "synthetic-sketch", "local"),
                ("guide", "demo", "synthetic-outline", "shareable"),
            ])
            self.assertEqual(reopened.search("outline")[0]["score"], 1)
            pack = json.loads(reopened.context_pack("outline sketch"))
            self.assertEqual([n["source"] for n in pack["notes"]], [guide.source])

    def test_persist_and_foreign_keys(self):
        self.s.put(note("alpha"))
        self.s.put(note("beta"))
        self.assertEqual(self.s.link("alpha", "beta", "documents"), "created")
        self.assertEqual(self.s.link("alpha", "beta", "documents"), "unchanged")
        with self.assertRaises(sqlite3.IntegrityError):
            self.s.link("alpha", "missing", "documents")
        with self.assertRaises(ValueError):
            self.s.link("alpha", "beta", "unknown")
        with self.assertRaises(ValueError):
            self.s.link("alpha", "alpha", "documents")
        with ContextStore(self.path) as reopened:
            self.assertEqual(len(reopened.search("task")), 2)
            edges = json.loads(reopened.context_pack("task"))["links"]
            self.assertEqual(edges, [{"src": "alpha", "dst": "beta", "relation": "documents"}])

    def test_ranking_and_expansion(self):
        self.s.put(note("alpha", title="Checkpoint workflow", body="Record results."))
        self.s.put(note("beta", title="Status report", body="Receipt."))
        self.s.put(note("gamma", title="Receipt", body="Checkpoint"))
        self.s.link("alpha", "beta", "documents")
        result = json.loads(self.s.context_pack("checkpoint"))
        self.assertEqual([x["note_id"] for x in result["notes"]], ["alpha", "gamma", "beta"])
        self.assertEqual(result["links"], [{"src": "alpha", "dst": "beta", "relation": "documents"}])

    def test_one_hop(self):
        self.s.put(note("alpha", title="Start"))
        self.s.put(note("beta"))
        self.s.put(note("gamma"))
        self.s.link("beta", "alpha", "derived_from")
        self.s.link("beta", "gamma", "depends_on")
        payload = self.s.context_pack("START absent")
        self.assertNotIn(b"absent", payload)
        result = json.loads(payload)
        self.assertEqual([n["note_id"] for n in result["notes"]], ["alpha", "beta"])
        self.assertEqual(result["links"], [
            {"src": "beta", "dst": "alpha", "relation": "derived_from"}
        ])
        self.assertEqual(json.loads(self.s.context_pack("start", max_notes=1))["links"], [])

    def test_local_isolation(self):
        self.s.put(note("alpha"))
        self.s.put(note("beta", title="Receipt", body="Complete."))
        self.s.link("alpha", "beta", "documents")
        before = self.s.context_pack("task")
        self.s.put(note("hidden", title="Task Task", scope="local", body="Local data."))
        self.s.link("hidden", "alpha", "related_to")
        self.s.link("hidden", "beta", "related_to")
        self.assertEqual(self.s.context_pack("task"), before)
        self.assertEqual(len(self.s.search("task")), 2)
        self.assertNotIn(b"hidden", before)

    def test_project_partition(self):
        self.s.put(note("alpha", project="demo"))
        self.s.put(note("beta", project="other"))
        self.s.link("alpha", "beta", "related_to")
        result = json.loads(self.s.context_pack("task", project="demo"))
        self.assertEqual([x["note_id"] for x in result["notes"]], ["alpha"])
        self.assertEqual(result["links"], [])

    def test_shareable_screen(self):
        # Construct reserved examples only at runtime.
        host = ".".join(("example", "invalid"))
        samples = ["secret" + ": dummy", "api" + "_key=dummy",
                   "https" + "://" + host, "demo" + "@" + host,
                   ".".join(("192", "0", "2", "1")), "/" + "sample/path",
                   "-----" + "BEGIN " + "CERTIFICATE" + "-----",
                   "bearer" + " dummy", "z" * 40]
        for idx, sample in enumerate(samples):
            with self.subTest(idx=idx):
                with self.assertRaises(ExportRefused):
                    self.s.put(note(f"blocked-{idx}", body=sample))
        self.assertEqual(json.loads(self.s.context_pack("task"))["notes"], [])
        self.s.put(note("alpha", scope="local", body="secret" + ": dummy"))
        self.assertEqual(len(self.s.search("task")), 1)
        self.assertNotIn(b"dummy", self.s.context_pack("task"))

    def test_long_runs(self):
        for field in ("note_id", "project", "title", "body", "source"):
            with self.subTest(field=field), self.assertRaises(ExportRefused):
                self.s.put(replace(note("alpha"), **{field: "z" * 32}))

    def test_rescreen_edited_note(self):
        self.s.put(note("alpha"))
        self.s.put(note("beta", title="Square"))
        self.s.link("alpha", "beta", "related_to")
        for body in ("password" + "=synthetic", "", b"binary"):
            with self.s.conn:
                self.s.conn.execute("UPDATE notes SET body=? WHERE note_id=?", (body, "alpha"))
            result = json.loads(self.s.context_pack("task"))
            self.assertEqual(result["notes"], [])
            self.assertEqual(result["links"], [])

    def test_rescreen_links(self):
        self.s.put(note("alpha"))
        self.s.put(note("beta"))
        self.s.link("alpha", "beta", "related_to")
        with self.s.conn:
            self.s.conn.execute("PRAGMA ignore_check_constraints = ON")
            self.s.conn.execute("UPDATE links SET relation='unknown'")
            self.s.conn.execute("PRAGMA ignore_check_constraints = OFF")
        self.assertEqual(json.loads(self.s.context_pack("task"))["links"], [])

    def test_pack_budgets(self):
        self.s.put(note("alpha", body="Count a shape. " * 20))
        self.s.put(note("beta", body="Small shape \u25b3."))
        self.s.link("alpha", "beta", "documents")
        empty = self.s.context_pack("task", max_bytes=64)
        self.assertLessEqual(len(empty), 64)
        self.assertEqual(json.loads(empty)["notes"], [])
        first = self.s.context_pack("task", max_notes=1)
        self.assertEqual([n["note_id"] for n in json.loads(first)["notes"]], ["alpha"])
        short = self.s.context_pack("task", max_bytes=230)
        self.assertLessEqual(len(short), 230)
        self.assertEqual([n["note_id"] for n in json.loads(short)["notes"]], ["beta"])
        self.assertEqual(json.loads(short)["links"], [])
        full = self.s.context_pack("task")
        self.assertTrue(full.endswith(b"\n"))
        self.assertGreater(len(full), len(full.decode("utf-8")))
        self.assertEqual(len(json.loads(full)["links"]), 1)
        self.assertEqual(self.s.context_pack("task", max_bytes=len(full)), full)
        self.assertEqual(self.s.context_pack("task", max_bytes=len(full) - 1), first)

    def test_source_and_identifier(self):
        with self.assertRaises(ValueError):
            self.s.put(note("alpha", source=""))
        with self.assertRaises(ValueError):
            self.s.put(note("invalid/id"))

    def test_unrelated_database(self):
        target = Path(self.tmp.name) / "other.db"
        with closing(sqlite3.connect(target)) as con:
            con.execute("CREATE TABLE sqlitex(x)")
        before = target.read_bytes()
        with self.assertRaises(ValueError):
            ContextStore(target)
        self.assertEqual(target.read_bytes(), before)

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_new_database_owner_only(self):
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)


class CliTests(unittest.TestCase):
    def test_synthetic_cli_end_to_end(self):
        with tempfile.TemporaryDirectory() as temp:
            db = str(Path(temp) / "demo.db")
            base = [sys.executable, "-m", "context_graph", "--db", db]
            subprocess.run(base + ["demo"], check=True, capture_output=True)
            search = subprocess.run(base + ["search", "task"], check=True, capture_output=True)
            hits = json.loads(search.stdout)
            self.assertEqual([h["note"]["note_id"] for h in hits], ["demo-guide", "demo-local"])
            pack = base + ["pack", "task", "--project", "demo"]
            result = subprocess.run(pack, check=True, capture_output=True)
            parsed = json.loads(result.stdout)
            self.assertEqual({x["note_id"] for x in parsed["notes"]}, {"demo-guide", "demo-protocol"})
            self.assertNotIn(b"demo-local", result.stdout)
            subprocess.run(base + ["demo"], check=True, capture_output=True)
            self.assertEqual(subprocess.run(pack, check=True, capture_output=True).stdout,
                             result.stdout)
            with closing(sqlite3.connect(db)) as con:
                self.assertEqual(con.execute("SELECT count(*) FROM notes").fetchone()[0], 3)
                self.assertEqual(con.execute("SELECT count(*) FROM links").fetchone()[0], 2)

    def test_cli_refusal(self):
        with tempfile.TemporaryDirectory() as temp:
            db = str(Path(temp) / "demo.db")
            base = [sys.executable, "-m", "context_graph", "--db", db]
            add = base + ["add", "--note-id", "alpha", "--project", "demo", "--title", "Task",
                          "--source", "synthetic", "--body", "z" * 32, "--scope"]
            for scope in ("shareable", "invalid-scope"):
                result = subprocess.run(add + [scope], capture_output=True)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, b"")
                self.assertNotIn(b"z" * 32, result.stderr)
                self.assertNotIn(scope.encode(), result.stderr)
