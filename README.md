# Local Context Graph

Local Context Graph is a small, standalone reference implementation of local
agent memory and project relationships. It uses Python and SQLite to answer
two questions. Which notes match a task? Which related notes can go into a
size-limited JSON document?

This project illustrates the design with invented examples only. It does
not contain a production system or its history.

## Quick start

Use Python 3.10 or newer with the standard `sqlite3` module. Run these
commands from the project directory. No downloads or installation are required.
Choose a fresh database for the demo.

```sh
python3 -m unittest discover -s tests -v
python3 -m context_graph --db demo.sqlite init
python3 -m context_graph --db demo.sqlite demo
python3 -m context_graph --db demo.sqlite search task
python3 -m context_graph --db demo.sqlite pack task --project demo --bytes 4096
```

The demo inserts three notes and two links. Run it again to reuse the same
records. The two read commands give different views of those records.

| Command | Notes in order | Links |
| --- | --- | --- |
| `search task` | `demo-guide`, `demo-local` | None (each note has a score) |
| `pack task` | `demo-guide`, `demo-protocol` | `demo-guide` documents `demo-protocol` |

**Keep search output private.** The local draft matches the word `task`.
The pack excludes that draft and its link, then follows the guide's
`documents` link to include the protocol. Review the whole pack before sharing.

## Optional offline installation

To use the module outside the checkout, start with a fresh virtual environment.
This POSIX shell example copies the four module files and license. The final
command ignores the checkout on the import path and checks the installed copy.

```sh
(
  set -eu
  python3 -m venv --without-pip .venv
  site=$(.venv/bin/python -I -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
  mkdir "$site/context_graph"
  cp context_graph/__init__.py context_graph/__main__.py context_graph/cli.py \
     context_graph/store.py LICENSE "$site/context_graph/"
  .venv/bin/python -I -m context_graph --help
)
```

Use the environment's Python for subsequent commands. The installed copy
stays unchanged when you edit the checkout.

## Library example

```python
from context_graph import ContextStore, Note

with ContextStore("example.sqlite") as store:
    store.put(Note(
        note_id="guide",
        project="example",
        title="Preparation checklist",
        body="Review the synthetic setup.",
        source="example-manual",
        scope="shareable",
    ))
    payload = store.context_pack("checklist", project="example", max_bytes=2048)
```

## Storage and retrieval

- Each note has a unique ID, project, title, body, source label and scope.
  Scope defaults to `local`. The source is supplied by the caller.
  Repeating a write returns `unchanged`. A changed note requires a new ID.
- Directed links join distinct existing notes. The supported types are
  `depends_on`, `documents`, `derived_from` and `related_to`. Repeating the same
  link has no effect.
- Search counts distinct matching words after case folding. Each title match
  earns three points. Each body or source match earns one. IDs break ties.
- Pack generation ranks only screened `shareable` notes. It considers all
  matches first, followed by their one-hop neighbors in either direction
  ordered by ID. Use `--project` to restrict both stages to one project.
- Only links between selected notes appear in the pack. The query is omitted.
  The byte limit covers the entire UTF-8 document, including its final newline.
  If a note and its links do not fit, selection skips that note and continues.

See [security limitations](SECURITY.md) before using your own data.

## License

[MIT](LICENSE)
