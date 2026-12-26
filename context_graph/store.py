"""A local SQLite index for notes and typed links."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import json
import os
import re
import sqlite3
import stat
from typing import Iterable

_APP = int.from_bytes(b"CGX1", "big")
_VERSION = 1
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_RELATIONS = frozenset(("depends_on", "documents", "derived_from", "related_to"))
_SCOPES = frozenset(("local", "shareable"))

# Deliberately conservative, supplementary screen for accidentally labelled records.
# This cannot prove an arbitrary string is non-sensitive.
_BLOCK_PATTERNS = (
    re.compile(r"(?i)\b(?:https?|ssh|git|ftp)://"),
    re.compile(r"(?i)[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}"),
    re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
    re.compile(r"(?i)(?:^|[\s\"'=])(?:/[^\s/]+/|[a-z]:[\\/])"),
    re.compile(r"(?i)\b(?:password|passphrase|api[_ -]?key|access[_ -]?token|private[_ -]?key|bearer|secret)\b\s*[:=]"),
    re.compile(r"(?i)\bbearer\s+\S"),
    re.compile(r"(?i)-{5}BEGIN\s+"),
    re.compile(r"[A-Za-z0-9_+/=-]{32,}"),
)


class ExportRefused(ValueError):
    """User data did not pass the conservative shareable-record screen."""


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError("invalid identifier")
    return value


def _bounded(value: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("empty or oversized text")
    if any(ord(c) < 32 and c not in "\n\r\t" for c in value):
        raise ValueError("control characters are not accepted")
    return value


@dataclass(frozen=True)
class Note:
    note_id: str
    project: str
    title: str
    body: str
    source: str
    scope: str = "local"

    def validate(self) -> None:
        _identifier(self.note_id)
        _identifier(self.project)
        _bounded(self.title, 200)
        _bounded(self.body, 8000)
        _bounded(self.source, 500)
        if self.scope not in _SCOPES:
            raise ValueError("invalid scope")
        if self.scope == "shareable" and not shareable_screen(self):
            raise ExportRefused("shareable note refused by conservative screen")


def shareable_screen(note: Note) -> bool:
    if note.scope != "shareable":
        return False
    fields = (note.note_id, note.project, note.title, note.body, note.source)
    return not any(pattern.search(field) for pattern in _BLOCK_PATTERNS for field in fields)


def _tokens(text: str) -> set[str]:
    # Score each distinct word once per field.
    return set(re.findall(r"[^\W_]+", text.casefold(), flags=re.UNICODE))


def _serialize(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True,
                       allow_nan=False) + "\n").encode("utf-8")


class ContextStore:
    """Use an explicit local SQLite file. Never scan a home directory or call a network service."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        if self.path.is_symlink():
            raise ValueError("database path must not be a symbolic link")
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if not stat.S_ISREG(self.path.stat().st_mode):
                raise ValueError("database path must be a regular file")
        else:
            os.close(fd)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        try:
            self.conn.execute("PRAGMA foreign_keys = ON")
            self.conn.execute("PRAGMA busy_timeout = 5000")
            self._ensure_schema()
        except Exception:
            self.conn.close()
            raise

    def _ensure_schema(self) -> None:
        # The write lock makes initialization safe against another opener using this same format.
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            app = self.conn.execute("PRAGMA application_id").fetchone()[0]
            version = self.conn.execute("PRAGMA user_version").fetchone()[0]
            entries = self.conn.execute(
                "SELECT name FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'"
            ).fetchall()
            names = {r[0] for r in entries}
            if app == _APP and version == _VERSION and names == {"notes", "links"}:
                return
            if app != 0 or version != 0 or names:
                raise ValueError("refusing to change an unrelated or unsupported database")
            self.conn.execute("""
                CREATE TABLE notes (
                    note_id TEXT PRIMARY KEY, project TEXT NOT NULL,
                    title TEXT NOT NULL, body TEXT NOT NULL, source TEXT NOT NULL,
                    scope TEXT NOT NULL CHECK(scope IN ('local', 'shareable'))
                )
            """)
            self.conn.execute("""
                CREATE TABLE links (
                    src TEXT NOT NULL REFERENCES notes(note_id),
                    dst TEXT NOT NULL REFERENCES notes(note_id),
                    relation TEXT NOT NULL CHECK(relation IN
                        ('depends_on','documents','derived_from','related_to')),
                    PRIMARY KEY(src,dst,relation), CHECK(src <> dst)
                )
            """)
            self.conn.execute(f"PRAGMA application_id = {_APP}")
            self.conn.execute(f"PRAGMA user_version = {_VERSION}")

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "ContextStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def put(self, note: Note) -> str:
        """Repeated identical writes are idempotent. Changes require a new ID."""
        note.validate()
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            row = self.conn.execute("SELECT * FROM notes WHERE note_id=?", (note.note_id,)).fetchone()
            if row is not None:
                if Note(**dict(row)) != note:
                    raise ValueError("note ID already exists with different contents")
                return "unchanged"
            self.conn.execute(
                "INSERT INTO notes(note_id,project,title,body,source,scope) VALUES(?,?,?,?,?,?)",
                (note.note_id, note.project, note.title, note.body, note.source, note.scope),
            )
        return "created"

    def link(self, src: str, dst: str, relation: str) -> str:
        _identifier(src)
        _identifier(dst)
        if src == dst or relation not in _RELATIONS:
            raise ValueError("invalid relationship")
        with self.conn:
            cursor = self.conn.execute(
                "INSERT OR IGNORE INTO links(src,dst,relation) VALUES(?,?,?)",
                (src, dst, relation),
            )
        return "created" if cursor.rowcount else "unchanged"

    def _notes(self, project: str | None, shareable_only: bool) -> list[Note]:
        filters: list[str] = []
        args: list[str] = []
        if project is not None:
            filters.append("project=?")
            args.append(_identifier(project))
        if shareable_only:
            filters.append("scope=?")
            args.append("shareable")
        where = " WHERE " + " AND ".join(filters) if filters else ""
        rows = self.conn.execute("SELECT * FROM notes" + where + " ORDER BY note_id", args)
        return [Note(**dict(row)) for row in rows]

    def _edges(self, allowed: set[str]) -> list[dict]:
        rows = self.conn.execute("SELECT src,dst,relation FROM links ORDER BY src,dst,relation")
        return [dict(row) for row in rows
                if row["src"] in allowed and row["dst"] in allowed
                and row["src"] != row["dst"] and row["relation"] in _RELATIONS]

    @staticmethod
    def _rank(notes: Iterable[Note], query: str) -> list[tuple[Note, int]]:
        words = _tokens(query)
        if not words:
            return []
        ranked = []
        for note in notes:
            score = (3 * len(words & _tokens(note.title)) +
                     len(words & _tokens(note.body)) +
                     len(words & _tokens(note.source)))
            if score:
                ranked.append((note, score))
        ranked.sort(key=lambda x: (-x[1], x[0].note_id))
        return ranked

    def search(self, query: str, *, project: str | None = None, limit: int = 10) -> list[dict]:
        """Local search can include local records. Do not treat this output as shareable."""
        _bounded(query, 2000)
        if not 1 <= limit <= 100:
            raise ValueError("invalid result limit")
        return [{"note": asdict(note), "score": score}
                for note, score in self._rank(self._notes(project, False), query)[:limit]]

    def context_pack(self, query: str, *, project: str | None = None,
                     max_notes: int = 8, max_bytes: int = 4096) -> bytes:
        """Export only screened, explicitly shareable nodes and their induced edges.

        The query itself is omitted. Local notes do not affect ranking or graph expansion.
        The UTF-8 byte budget includes the complete JSON document and trailing newline.
        """
        _bounded(query, 2000)
        if not 1 <= max_notes <= 100 or not 64 <= max_bytes <= 1_000_000:
            raise ValueError("invalid context budget")

        # Recheck at the output boundary, even if an external local editor changed the DB.
        allowed: dict[str, Note] = {}
        for note in self._notes(project, True):
            try:
                note.validate()
            except ValueError:
                continue
            if note.scope == "shareable":
                allowed[note.note_id] = note
        edges = self._edges(set(allowed))
        ranked = self._rank(allowed.values(), query)
        seed_ids = [n.note_id for n, _ in ranked]
        seed_set = set(seed_ids)
        neighbors: set[str] = set()
        for edge in edges:
            if edge["src"] in seed_set:
                neighbors.add(edge["dst"])
            if edge["dst"] in seed_set:
                neighbors.add(edge["src"])
        order = seed_ids + sorted(neighbors - seed_set)
        selected: list[str] = []

        def document(ids: list[str]) -> bytes:
            chosen = set(ids)
            return _serialize({
                "format": "context-pack/v1",
                "notes": [asdict(allowed[i]) for i in ids],
                "links": [edge for edge in edges if edge["src"] in chosen and edge["dst"] in chosen],
            })

        empty = document([])
        if len(empty) > max_bytes:
            raise ValueError("context budget smaller than the empty document")
        for note_id in order:
            if len(selected) == max_notes:
                break
            trial = selected + [note_id]
            if len(document(trial)) <= max_bytes:
                selected = trial
        return document(selected)
