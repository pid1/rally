"""Compacting an old audit log into a new file (``rally.audit.compact``)."""

import json
import sqlite3
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, insert

from rally.audit import compact, context
from rally.database import Base
from rally.models import AuditEvent, Todo


def _event(n, action, *, at, source="job", actor="rally.notifications", **extra):
    return {
        "id": f"event-{n}",
        "occurred_at": at,
        "actor_type": "job" if source == "job" else "user",
        "actor_id": actor,
        "source": source,
        "request_id": f"request-{n}",
        "action": action,
        "entity_type": None,
        "before": None,
        "after": None,
        "outcome": "success",
        "flagged": False,
    } | extra


READ = {"count": 1, "ids": ["1"], "truncated": False}
NOON = datetime(2026, 3, 4, 12, 0)


def _occurrences(*titles):
    return [{"uid": str(n), "title": title} for n, title in enumerate(titles)]


@pytest.fixture
def old_database(tmp_path):
    """An install from before brief recording, with one of everything."""
    path = tmp_path / "rally.db"
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    minute = [NOON + timedelta(minutes=n) for n in range(10)]
    update = {"entity_type": "calendar_cache", "entity_id": "1"}
    events = [
        # Three passes of a job, then the same read a day later.
        _event(1, "todo.read", at=minute[0], after=READ),
        _event(2, "todo.read", at=minute[1], after=READ),
        _event(3, "todo.read", at=minute[2], after=READ),
        _event(4, "todo.read", at=NOON + timedelta(days=1), after=READ),
        # Different rows, a different job, and a flagged repeat: all kept.
        _event(5, "todo.read", at=minute[3], after={**READ, "ids": ["2"]}),
        _event(6, "todo.read", at=minute[3], after=READ, actor="rally.generator"),
        _event(7, "todo.read", at=minute[4], after=READ, flagged=True),
        # People and MCP, repeating themselves: all kept.
        *[_event(10 + n, "todo.read", at=minute[n], after=READ, source="api") for n in range(3)],
        *[_event(20 + n, "todo.read", at=minute[n], after=READ, source="mcp") for n in range(3)],
        # A job's writes, repeating themselves: all kept.
        *[_event(30 + n, "todo.update", at=minute[n], after={"title": "x"}) for n in range(3)],
        _event(
            40,
            "calendar_cache.update",
            at=minute[5],
            before={"fetched_at": "a", "occurrences": _occurrences("Practice", "Game")},
            after={"fetched_at": "b", "occurrences": _occurrences("Practice", "Final")},
            **update,
        ),
        _event(
            41,
            "calendar_cache.update",
            at=minute[6],
            before={"fetched_at": "b"},
            after={"fetched_at": "c"},
            **update,
        ),
    ]
    with engine.begin() as conn:
        conn.execute(insert(Todo.__table__), [{"title": "Call the plumber", "completed": False}])
        columns = {"entity_id": None}
        conn.execute(insert(AuditEvent.__table__), [columns | e for e in events])
    engine.dispose()
    return path


def _rows(path):
    with sqlite3.connect(path) as db:
        db.row_factory = sqlite3.Row
        return {r["id"]: dict(r) for r in db.execute("SELECT * FROM audit_events")}


def test_only_repeated_job_reads_go_and_only_calendar_lists_shrink(old_database, tmp_path):
    before = _rows(old_database)
    out = tmp_path / "new.db"
    report = compact.compact(old_database, out)
    after = _rows(out)

    assert set(before) - set(after) == {"event-2", "event-3"}
    [marker] = set(after) - set(before)
    assert {k for k in before if k in after and before[k] != after[k]} == {"event-40"}

    shortened = {side: json.loads(after["event-40"][side]) for side in ("before", "after")}
    assert shortened["before"]["fetched_at"] == "a"
    assert shortened["before"]["occurrences"]["changed"] == [{"uid": "1", "title": "Game"}]
    assert shortened["after"]["occurrences"]["changed"] == [{"uid": "1", "title": "Final"}]

    assert after[marker]["action"] == "audit.compacted"
    assert json.loads(after[marker]["after"]) == {
        "events_before": len(before),
        "job_reads_removed": 2,
        "calendar_events_shortened": 1,
    }
    assert report["events_after"] == len(after) == len(before) - 2 + 1
    assert report["source_changed"] is False


def test_the_source_is_untouched_and_nothing_is_left_behind(old_database, tmp_path):
    original = old_database.read_bytes()
    compact.compact(old_database, tmp_path / "new.db")
    assert old_database.read_bytes() == original
    assert {p.name for p in tmp_path.iterdir()} == {"rally.db", "new.db"}


def test_the_new_log_is_append_only_and_the_rest_is_kept(old_database, tmp_path):
    out = tmp_path / "new.db"
    compact.compact(old_database, out)
    with sqlite3.connect(out) as db:
        assert db.execute("SELECT title FROM todos").fetchall() == [("Call the plumber",)]
        for statement in ("DELETE FROM audit_events", "UPDATE audit_events SET action = 'x'"):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                db.execute(statement)


def test_the_marker_reads_back_through_the_orm(old_database, tmp_path):
    from sqlalchemy.orm import Session

    out = tmp_path / "new.db"
    compact.compact(old_database, out)
    with Session(create_engine(f"sqlite:///{out}")) as session:
        marker = session.query(AuditEvent).filter_by(action="audit.compacted").one()
        assert marker.source == context.SOURCE_JOB
        assert marker.after["job_reads_removed"] == 2
        assert marker.occurred_at.year >= 2026


def test_compacting_twice_removes_nothing_more(old_database, tmp_path):
    compact.compact(old_database, tmp_path / "one.db")
    report = compact.compact(tmp_path / "one.db", tmp_path / "two.db")
    assert (report["job_reads_removed"], report["calendar_events_shortened"]) == (0, 0)


@pytest.mark.parametrize(
    "damage",
    [
        "DELETE FROM main.audit_events WHERE source = 'mcp'",
        "UPDATE main.audit_events SET after = '{}' WHERE id = 'event-30'",
        "UPDATE main.audit_events SET actor_id = 'x' WHERE id = 'event-40'",
        "UPDATE main.todos SET title = 'changed'",
        "DROP INDEX main.ix_audit_events_source",
    ],
)
def test_any_other_difference_refuses_the_new_file(old_database, tmp_path, monkeypatch, damage):
    verify = compact._verify

    def damaged(db, marker_id):
        names = "audit_events_no_update", "audit_events_no_delete"
        triggers = [
            db.execute("SELECT sql FROM main.sqlite_master WHERE name = ?", (n,)).fetchone()[0]
            for n in names
        ]
        for name in names:
            db.execute(f"DROP TRIGGER main.{name}")
        db.execute(damage)
        for sql in triggers:
            db.execute(sql)
        db.commit()
        verify(db, marker_id)

    monkeypatch.setattr(compact, "_verify", damaged)
    out = tmp_path / "new.db"
    assert compact.main([str(old_database), str(out)]) == 1
    assert {p.name for p in tmp_path.iterdir()} == {"rally.db"}


def test_an_existing_output_is_never_overwritten(old_database, tmp_path):
    out = tmp_path / "new.db"
    out.write_text("precious")
    assert compact.main([str(old_database), str(out)]) == 1
    assert out.read_text() == "precious"


def test_a_source_written_to_meanwhile_is_reported(old_database, tmp_path, monkeypatch, capsys):
    verify = compact._verify

    def write_meanwhile(db, marker_id):
        with sqlite3.connect(old_database) as live:
            live.execute("UPDATE todos SET title = 'later'")
        verify(db, marker_id)

    monkeypatch.setattr(compact, "_verify", write_meanwhile)
    assert compact.main([str(old_database), str(tmp_path / "new.db")]) == 0
    assert "rehearsal only" in capsys.readouterr().out


def test_an_output_path_with_a_quote_is_written_where_asked(old_database, tmp_path):
    out = tmp_path / "it's new.db"
    assert compact.main([str(old_database), str(out)]) == 0
    assert out.is_file()
    assert {p.name for p in tmp_path.iterdir()} == {"rally.db", "it's new.db"}
