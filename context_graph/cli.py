"""Command-line entry point. All inputs and database paths are explicit."""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys

from .store import ContextStore, Note


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # Parser diagnostics can contain raw argument values.
        self.exit(2, "invalid arguments. See --help for usage.\n")


def _parser() -> argparse.ArgumentParser:
    p = _Parser(description=__doc__)
    p.add_argument("--db", required=True, help="explicit local SQLite path")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    add = sub.add_parser("add")
    for field in ("note-id", "project", "title", "body", "source"):
        add.add_argument("--" + field, required=True)
    add.add_argument("--scope", default="local", choices=("local", "shareable"))
    link = sub.add_parser("link")
    link.add_argument("src")
    link.add_argument("dst")
    link.add_argument("relation", choices=("depends_on", "documents", "derived_from", "related_to"))
    for name in ("search", "pack"):
        cmd = sub.add_parser(name)
        cmd.add_argument("query")
        cmd.add_argument("--project")
        cmd.add_argument("--limit", type=int, default=8)
        if name == "pack":
            cmd.add_argument("--bytes", type=int, default=4096)
    sub.add_parser("demo", help="insert synthetic demo records into an explicit database")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        with ContextStore(args.db) as store:
            if args.command == "init":
                print("initialized")
            elif args.command == "add":
                print(store.put(Note(note_id=args.note_id, project=args.project, title=args.title,
                                     body=args.body, source=args.source, scope=args.scope)))
            elif args.command == "link":
                print(store.link(args.src, args.dst, args.relation))
            elif args.command == "search":
                print(json.dumps(store.search(args.query, project=args.project, limit=args.limit),
                                 ensure_ascii=False, indent=2))
            elif args.command == "pack":
                sys.stdout.buffer.write(store.context_pack(
                    args.query, project=args.project, max_notes=args.limit, max_bytes=args.bytes))
            elif args.command == "demo":
                synthetic = (
                    Note("demo-guide", "demo", "Task guide", "Record checkpoints before stopping.",
                         "synthetic-guide", "shareable"),
                    Note("demo-protocol", "demo", "Status protocol", "Record a completion receipt.",
                         "synthetic-protocol", "shareable"),
                    Note("demo-local", "demo", "Task draft", "Synthetic local-only draft.",
                         "synthetic-draft", "local"),
                )
                for note in synthetic:
                    store.put(note)
                store.link("demo-guide", "demo-protocol", "documents")
                store.link("demo-guide", "demo-local", "related_to")
                print("synthetic demo ready")
    except (OSError, ValueError, sqlite3.Error) as exc:
        # Error summaries never repeat the user-supplied note content.
        print("operation refused: " + type(exc).__name__, file=sys.stderr)
        return 2
    return 0
