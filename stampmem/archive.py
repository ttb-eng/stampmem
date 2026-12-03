"""Local source archive and a rebuildable observation-date index."""

from contextlib import closing, contextmanager
from datetime import date, datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

from .timestamps import parse_period


def _now():
    return datetime.now(timezone.utc).isoformat()


def _time(value, basis):
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
    if isinstance(value, str) and ("T" in value or " " in value):
        timestamp = datetime.fromisoformat(value)
        return {"value": timestamp.isoformat(), "start": timestamp.date().isoformat(),
                "end": timestamp.date().isoformat(), "precision": "timestamp", "basis": basis}
    start, end = parse_period(value)
    precision = {0: "year", 1: "month", 2: "day"}.get(value.count("-"), "range") if isinstance(value, str) else "range"
    return {"start": start.isoformat(), "end": end.isoformat(), "precision": precision,
            "basis": basis}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class LocalArchive:
    """Archive explicitly supplied records inside an authorized project."""

    def __init__(self, path, *, project):
        if not isinstance(project, str) or not project.strip():
            raise ValueError("project must be non-empty")
        self.path = Path(path).resolve()
        self.project = project
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS records (
                version INTEGER PRIMARY KEY,
                id TEXT NOT NULL UNIQUE,
                project TEXT NOT NULL,
                source TEXT NOT NULL,
                conversation TEXT NOT NULL,
                message TEXT NOT NULL,
                payload TEXT NOT NULL
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS record_identity ON records
                (project, source, conversation, message, version)""")
            db.execute("""CREATE INDEX IF NOT EXISTS project_revision ON records (project, version)""")

    def import_file(self, file, *, source=None):
        """Import a stampmem JSON archive. The caller may supply a stable source name."""
        path = Path(file).resolve()
        document = json.loads(path.read_text(encoding="utf-8-sig"))
        name = source if source is not None else str(path)
        messages = document["messages"]
        ids = [row["id"] for row in messages]
        if len(ids) != len(set(map(str, ids))):
            raise ValueError("duplicate message identity inside archive")
        rows = []
        for entry in messages:
            observed = entry.get("observed_at") or document.get("observed_at")
            interval = entry.get("period") or document.get("period")
            rows.append(self._record(name, document["conversation"], entry["id"], entry["text"],
                                     _time(observed, "original") if observed is not None else
                                     _time(interval, "archive_range"),
                                     entry.get("event_time"), role=entry.get("role")))
        return self._save(rows)

    def write(self, *, source, conversation, message, text, observed_at=None, event_time=None,
              role=None):
        """Write a live message; only this entry point may use capture time."""
        observed = _time(observed_at, "provided") if observed_at is not None else _time(_now(), "capture")
        row = self._record(source, conversation, message, text, observed, event_time, role=role)
        self._save([row])
        return row[0]

    def _record(self, source, conversation, message, text, observed, event_time, *, role):
        if not isinstance(message, (str, int)) or isinstance(message, bool):
            raise ValueError("message must be a string or integer")
        names = (source, conversation, str(message))
        if any(not isinstance(value, str) or not value.strip() for value in (*names, text)):
            raise ValueError("source, conversation, message and text must be non-empty")
        content = {"text": text, "observed_time": observed, "event_time": _time(event_time, "provided"),
                   "role": role}
        # A retry of the same live message without a supplied timestamp keeps the first capture time.
        version_content = dict(content)
        if observed and observed["basis"] == "capture":
            version_content["observed_time"] = {"basis": "capture"}
        record_id = sha256(_json([self.project, *names, version_content]).encode()).hexdigest()
        return record_id, self.project, *names, _json({**content, "recorded_at": _now()})

    def _save(self, rows):
        with closing(sqlite3.connect(self.path)) as db, db:
            before = db.total_changes
            db.executemany("""INSERT INTO records (id, project, source, conversation, message, payload)
                VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING""", rows)
            return db.total_changes - before

    def read(self, record_id):
        return self._read_many([record_id]).get(record_id)

    def _read_many(self, record_ids):
        if not record_ids:
            return {}
        placeholders = ",".join("?" for _ in record_ids)
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(f"""SELECT id, source, conversation, message, payload FROM records
                WHERE project = ? AND id IN ({placeholders})""", (self.project, *record_ids)).fetchall()
        return {record_id: {"id": record_id, "project": self.project, "source": source,
                            "conversation": conversation, "message": message, **json.loads(payload)}
                for record_id, source, conversation, message, payload in rows}

    def _revision(self):
        with closing(sqlite3.connect(self.path)) as db:
            revision, = db.execute("SELECT COALESCE(MAX(version), 0) FROM records WHERE project = ?",
                                   (self.project,)).fetchone()
        return revision

    def _vector_snapshot(self):
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("""SELECT version, id, json_extract(payload, '$.text')
                FROM records WHERE project = ? AND version IN (
                    SELECT MAX(version) FROM records WHERE project = ?
                    GROUP BY source, conversation, message
                ) ORDER BY version""", (self.project, self.project)).fetchall()
        return (rows[-1][0] if rows else 0), [(record_id, text) for _, record_id, text in rows]

    def _vector_changes(self, after):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("""SELECT current.version, current.id, json_extract(current.payload, '$.text'), (
                    SELECT previous.id FROM records AS previous
                    WHERE previous.project = current.project AND previous.source = current.source
                    AND previous.conversation = current.conversation AND previous.message = current.message
                    AND previous.version <= ? ORDER BY previous.version DESC LIMIT 1
                ) FROM records AS current WHERE current.version IN (
                    SELECT MAX(version) FROM records WHERE project = ? AND version > ?
                    GROUP BY source, conversation, message
                ) ORDER BY current.version""", (after, self.project, after)).fetchall()

    @contextmanager
    def _publish_at(self, revision):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            current, = db.execute("SELECT COALESCE(MAX(version), 0) FROM records WHERE project = ?",
                                  (self.project,)).fetchone()
            if current != revision:
                raise ValueError("archive advanced during indexing; retry synchronization")
            yield

    def find_source(self, *, source, conversation, message):
        """Return the current version of a message at this source identity."""
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("""SELECT id FROM records WHERE
                project = ? AND source = ? AND conversation = ? AND message = ?
                ORDER BY version DESC LIMIT 1""",
                (self.project, source, conversation, str(message))).fetchone()
        return self.read(row[0]) if row else None

    def rebuild_date_index(self, index_path):
        """Replace a derived index with current versions, preserving the source archive."""
        index = Path(index_path).resolve()
        if index == self.path or (index.exists() and index.samefile(self.path)):
            raise ValueError("index must be separate from archive")
        if index.exists():
            with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True)) as db:
                table = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'info'")
                if not table.fetchone() or db.execute("SELECT archive, project FROM info").fetchone() != (
                    str(self.path), self.project
                ):
                    raise ValueError("refusing to replace a file that is not this project's index")
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("""SELECT version, id, payload, source, conversation, message
                FROM records WHERE project = ? ORDER BY version""", (self.project,)).fetchall()
        latest = {(source, chat, message): (record_id, json.loads(payload))
                  for _, record_id, payload, source, chat, message in rows}
        with NamedTemporaryFile(dir=index.parent, delete=False) as stream:
            temporary = Path(stream.name)
        try:
            with closing(sqlite3.connect(temporary)) as db, db:
                db.execute("CREATE TABLE info (archive TEXT, project TEXT, revision INTEGER)")
                db.execute("INSERT INTO info VALUES (?, ?, ?)",
                           (str(self.path), self.project, rows[-1][0] if rows else 0))
                for table, field in (("dates", "observed_time"), ("events", "event_time")):
                    db.execute(f"CREATE TABLE {table} (id TEXT PRIMARY KEY, start TEXT, end TEXT)")
                    db.execute(f"CREATE INDEX {table}_start ON {table} (start, end, id)")
                    db.executemany(f"INSERT INTO {table} VALUES (?, ?, ?)", (
                        (record_id, time["start"], time["end"])
                        for record_id, payload in latest.values()
                        if (time := payload.get(field)) is not None
                    ))
            with self._publish_at(rows[-1][0] if rows else 0):
                os.replace(temporary, index)
        finally:
            temporary.unlink(missing_ok=True)

    def find_observed(self, index_path, day):
        """Look up observation dates overlapping a day, month, year or date range."""
        return self._find_dates(index_path, day, "dates")

    def find_event(self, index_path, period):
        """Look up recorded event dates overlapping a day, month, year or date range."""
        return self._find_dates(index_path, period, "events")

    def _find_dates(self, index_path, period, table):
        if isinstance(period, str):
            try:
                period = date.fromisoformat(period).isoformat()
            except ValueError:
                pass
        start, end = (bound.isoformat() for bound in parse_period(period))
        revision = self._revision()
        uri = Path(index_path).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            if db.execute("SELECT archive, project, revision FROM info").fetchone() != (
                str(self.path), self.project, revision
            ):
                raise ValueError("index does not match this archive revision and project")
            if table == "events" and not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'events'"
            ).fetchone():
                raise ValueError("date index has no event table; rebuild the date index")
            return [row[0] for row in db.execute(f"""SELECT id FROM {table} WHERE start <= ? AND end >= ?
                ORDER BY start, id""", (end, start))]
