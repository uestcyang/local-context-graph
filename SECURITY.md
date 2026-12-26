# Security boundaries

Use a trusted local directory and a dedicated SQLite database. This program
takes explicit inputs. It does not scan directories or contact network services.

## Before entering data

- The database is unencrypted. Protect it, its sidecar files and any backups.
  New database files use owner-only permissions on POSIX. Check permissions
  yourself for existing files.
- Command arguments may appear in shell history and process listings.
  Search output can include every field of a local note.
- The store checks the application ID, version and table names before using
  an existing database. These checks cannot establish authenticity. Avoid
  untrusted files and directories. Anyone with write access can change the data.
- Note IDs, project names and source labels are supplied by the caller.
  They can identify people or systems. Use invented values in examples.

## Before sharing

Notes default to local scope. Mark a note shareable only after reviewing
all its fields and the relationships that could be disclosed. Scope controls
pack selection. It provides no access control over the database.

The store screens shareable notes at insertion and again during export.
Patterns cover common URL schemes, email addresses, IPv4-like text, some
paths, credential markers, PEM headers and long token-like strings.
A run of 32 matching characters can trigger rejection even when repetitive.

The screen can miss names, hostnames, private text and unusual encodings.
A pack can also reveal a topic through the records it selects, even though
it omits the query. Review the complete JSON, including links and metadata,
before sharing it with any audience.
