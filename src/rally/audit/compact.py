"""Write a compacted copy of a database whose audit log predates brief recording.

    python -m rally.audit.compact /data/rally.db /data/backups/rally-compacted.db

The audit log is append-only and Rally never edits it. This is the one
documented exception (docs/audit-log.md, "Compacting an old log"), and it never
touches the database it is given: it copies it, applies to the copy's old audit
rows the two rules the recorder now applies to new ones, and checks that nothing
else differs. Putting the new file in the old one's place is left to a person,
who keeps the old file until satisfied.

1. A job's read that repeats one it already made that UTC day is removed; the
   first is kept.
2. A cached calendar's full before/after lists become the occurrences that
   changed.

The new log says so itself, in an ``audit.compacted`` event with the counts. If
any check fails, the new file is deleted and the exit code is 1.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from rally.audit import context as audit_context
from rally.audit import recorder

TABLE = recorder.AUDIT_TABLE
BACKUP_PAGES = 4096  # 16 MB a step, so a running Rally can write in between

# Only plain successes: a flagged, failed or denied event is never a repeat.
REPEATED_READS = f"""
    SELECT id FROM (
        SELECT id, row_number() OVER (
            PARTITION BY actor_id, action, after, substr(occurred_at, 1, 10)
            ORDER BY occurred_at, id
        ) AS nth
        FROM {TABLE}
        WHERE source = 'job' AND action LIKE '%.read'
          AND outcome = 'success' AND NOT flagged
    ) WHERE nth > 1
"""


class CompactionError(RuntimeError):
    """The new file is not provably the old one minus what was meant to go."""


def _summarize_lists(db: sqlite3.Connection) -> list[tuple[str, str | None, str | None]]:
    """(id, before, after) for each old row still holding a whole list."""
    found = []
    for table, column in sorted(recorder.LIST_COLUMNS):
        rows = db.execute(
            f"SELECT id, before, after FROM {TABLE} WHERE entity_type = ?"
            " AND action NOT LIKE '%.read' AND (before LIKE ? OR after LIKE ?)",
            (table, f'%"{column}"%', f'%"{column}"%'),
        )
        for row_id, *sides in rows:
            before, after = (json.loads(side) if side else None for side in sides)
            if not any(isinstance((side or {}).get(column), list) for side in (before, after)):
                continue  # already in brief
            new = recorder._changed_items(table, before or {}, after or {})
            found.append(
                (
                    row_id,
                    *(
                        json.dumps(value) if old is not None else None
                        for value, old in zip(new, (before, after), strict=True)
                    ),
                )
            )
    return found


def _rows(db: sqlite3.Connection, query: str) -> int:
    return db.execute(f"SELECT count(*) FROM ({query})").fetchone()[0]


def _check(db: sqlite3.Connection, condition: bool, problem: str) -> None:
    if not condition:
        raise CompactionError(problem)


def _verify(db: sqlite3.Connection, marker_id: str) -> None:
    """Compare the compacted ``main`` with the untouched copy attached as ``old``."""
    schema = "SELECT type, name, tbl_name, sql FROM {}.sqlite_master WHERE name NOT LIKE 'sqlite_%'"
    _check(
        db,
        set(db.execute(schema.format("main"))) == set(db.execute(schema.format("old"))),
        "the schema differs",
    )
    tables = [
        name
        for (name,) in db.execute(
            "SELECT name FROM old.sqlite_master WHERE type = 'table' AND name <> ?", (TABLE,)
        )
    ]
    for name in tables:
        new, old = f'SELECT * FROM main."{name}"', f'SELECT * FROM old."{name}"'
        same = _rows(db, new) == _rows(db, old) and not _rows(db, f"{old} EXCEPT {new}")
        _check(db, same, f"table {name} differs")

    columns = [row[1] for row in db.execute(f"PRAGMA main.table_info({TABLE})")]
    every = ", ".join(columns)
    others = ", ".join(c for c in columns if c not in ("before", "after"))
    kept = "WHERE id NOT IN (SELECT id FROM temp.repeats)"
    ours = "WHERE id <> ?"
    brief = "(SELECT id FROM temp.brief)"

    count = f"SELECT count(*) FROM main.{TABLE} {ours}"
    _check(
        db,
        db.execute(count, (marker_id,)).fetchone()[0]
        == _rows(db, f"SELECT id FROM old.{TABLE} {kept}"),
        "the number of audit events is not what it should be",
    )
    _check(
        db,
        not _rows(
            db,
            f"SELECT {every} FROM old.{TABLE} {kept} AND id NOT IN {brief}"
            f" EXCEPT SELECT {every} FROM main.{TABLE}",
        ),
        "an audit event that should be untouched differs",
    )
    _check(
        db,
        not _rows(
            db,
            f"SELECT {others} FROM old.{TABLE} WHERE id IN {brief}"
            f" EXCEPT SELECT {others} FROM main.{TABLE}",
        ),
        "a calendar event differs outside before/after",
    )
    # Every removed read still has the identical one it repeated.
    same = "actor_id, action, after, substr(occurred_at, 1, 10)"
    _check(
        db,
        not _rows(
            db,
            f"SELECT {same} FROM old.{TABLE} WHERE id IN (SELECT id FROM temp.repeats)"
            f" EXCEPT SELECT {same} FROM main.{TABLE}",
        ),
        "a removed read has no identical one left",
    )
    result = db.execute("PRAGMA main.integrity_check").fetchone()[0]
    _check(db, result == "ok", f"integrity check: {result}")
    for statement in (f"DELETE FROM main.{TABLE}", f"UPDATE main.{TABLE} SET action = 'x'"):
        try:
            db.execute(statement)
        except sqlite3.IntegrityError:
            db.rollback()
        else:
            db.rollback()
            raise CompactionError("the new log is not append-only")


def _event(after: dict) -> dict:
    """The log's own record of what was done to it."""
    ctx = audit_context.AuditContext(
        request_id=audit_context.new_request_id(),
        source=audit_context.SOURCE_JOB,
        actor_type=audit_context.ACTOR_JOB,
        actor_id="rally.audit.compact",
    )
    row = recorder.event_row(ctx, action="audit.compacted", entity_type=TABLE, after=after)
    row["occurred_at"] = row["occurred_at"].strftime("%Y-%m-%d %H:%M:%S.%f")
    row["after"] = json.dumps(row["after"])
    return row


def compact(source: Path, output: Path) -> dict:
    """Build ``output`` from ``source`` and return what was done. Never edits ``source``."""
    if not source.is_file():
        raise CompactionError(f"{source} does not exist")
    reference = output.with_name(output.name + ".reference")
    for path in (output, reference):
        if path.exists():
            raise CompactionError(f"{path} already exists")

    try:
        # One consistent copy, which the result is both made from and checked
        # against, so a Rally still writing to ``source`` can't blur the check.
        live = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
        version = live.execute("PRAGMA data_version").fetchone()[0]
        copy = sqlite3.connect(reference)
        live.backup(copy, pages=BACKUP_PAGES, sleep=0.05)
        copy.execute(f"VACUUM INTO '{str(output).replace(chr(39), chr(39) * 2)}'")
        copy.close()

        db = sqlite3.connect(output)
        db.execute("ATTACH DATABASE ? AS old", (str(reference),))
        db.execute(f"CREATE TEMP TABLE repeats AS {REPEATED_READS.replace(TABLE, f'old.{TABLE}')}")
        db.execute("CREATE UNIQUE INDEX temp.ix_repeats ON repeats (id)")
        db.execute("CREATE TEMP TABLE brief (id TEXT PRIMARY KEY)")
        brief = _summarize_lists(db)
        db.executemany("INSERT INTO temp.brief VALUES (?)", [(row_id,) for row_id, *_ in brief])

        names = [f"{TABLE}_no_update", f"{TABLE}_no_delete"]
        triggers = [
            sql
            for (sql,) in db.execute(
                f"SELECT sql FROM main.sqlite_master WHERE name IN ('{names[0]}', '{names[1]}')"
            )
        ]
        _check(db, len(triggers) == 2, "the append-only triggers are missing")
        for name in names:
            db.execute(f"DROP TRIGGER main.{name}")
        db.execute(f"DELETE FROM main.{TABLE} WHERE id IN (SELECT id FROM temp.repeats)")
        db.executemany(
            f"UPDATE main.{TABLE} SET before = ?, after = ? WHERE id = ?",
            [(before, after, row_id) for row_id, before, after in brief],
        )
        report = {
            "events_before": _rows(db, f"SELECT id FROM old.{TABLE}"),
            "job_reads_removed": _rows(db, "SELECT id FROM temp.repeats"),
            "calendar_events_shortened": len(brief),
        }
        marker = _event(report)
        db.execute(
            f"INSERT INTO main.{TABLE} ({', '.join(marker)}) VALUES ({', '.join('?' * len(marker))})",
            list(marker.values()),
        )
        for sql in triggers:
            db.execute(sql)
        db.commit()
        db.execute("VACUUM main")
        _verify(db, marker["id"])
        report["events_after"] = _rows(db, f"SELECT id FROM main.{TABLE}")
        db.close()
        report["bytes_before"] = reference.stat().st_size
        report["bytes_after"] = output.stat().st_size
        # Rally wrote to the source after the copy: the new file lacks that.
        report["source_changed"] = live.execute("PRAGMA data_version").fetchone()[0] != version
        live.close()
        return report
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    finally:
        reference.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m rally.audit.compact", description=__doc__)
    parser.formatter_class = argparse.RawDescriptionHelpFormatter
    parser.add_argument("source", type=Path, help="the database to copy; it is never changed")
    parser.add_argument("output", type=Path, help="the new file; it must not exist")
    args = parser.parse_args(argv)
    try:
        report = compact(args.source, args.output)
    except (CompactionError, sqlite3.Error) as exc:
        print(f"Not compacted: {exc}", file=sys.stderr)
        return 1
    for key, value in report.items():
        print(f"{key}: {value}")
    if report["source_changed"]:
        print(
            "Rally wrote to the source while this ran, so the new file is already behind it."
            " Use it as a rehearsal only; stop Rally and run this again for the real one."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
