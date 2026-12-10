"""SQLite storage and search for the local stampmem MCP service."""

from contextlib import closing, contextmanager
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from time import monotonic
import json
import os
import re
import sqlite3
from tempfile import NamedTemporaryFile, TemporaryDirectory
import unicodedata
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ._period import parse_period


_APP_ID = 0x53544D50
_ROLES = {"user", "assistant", "tool", "system", "unknown"}
_KEYS = ("source_system", "conversation_id", "message_id")
_HAN = r"\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U000323af"
_WORDS = re.compile(rf"(?P<han>[{_HAN}]+)|[^\W_{_HAN}]+")
_CALENDAR = re.compile(r"\d{4}(?:-\d{2}(?:-\d{2})?)?")
_SCHEMA = (
    "CREATE TABLE scope (project TEXT NOT NULL, timezone TEXT NOT NULL)",
    """CREATE TABLE versions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL,
        conversation TEXT NOT NULL, message TEXT NOT NULL, revision INTEGER NOT NULL,
        digest TEXT NOT NULL, recorded_at TEXT NOT NULL, payload TEXT NOT NULL,
        UNIQUE (source, conversation, message, revision)
    )""",
    """CREATE TABLE heads (
        source TEXT NOT NULL, conversation TEXT NOT NULL, message TEXT NOT NULL,
        record_id INTEGER UNIQUE REFERENCES versions(id), revision INTEGER NOT NULL,
        PRIMARY KEY (source, conversation, message)
    ) WITHOUT ROWID""",
    """CREATE TABLE spans (
        record_id INTEGER NOT NULL REFERENCES versions(id), ordinal INTEGER NOT NULL,
        axis TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
        PRIMARY KEY (record_id, ordinal)
    ) WITHOUT ROWID""",
    "CREATE INDEX spans_axis_start ON spans(axis, start, end, record_id)",
    "CREATE VIRTUAL TABLE keywords USING fts5(tokens)",
)


class MemoryErrorDetail(Exception):
    """A bounded error whose message is suitable for a tool response."""

    def __init__(self, code, message, *, retryable=False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


def _invalid(message):
    return MemoryErrorDetail("INVALID_ARGUMENT", message)


def encode_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _terms(text):
    normalized = unicodedata.normalize("NFKC", text).casefold()
    for match in _WORDS.finditer(normalized):
        word = match.group()
        if match.lastgroup == "han":
            yield from word
            yield from (a + b for a, b in zip(word, word[1:]))
        elif len(word) <= 128:
            yield word


def _utc(instant):
    return instant.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _day_start(day, zone):
    return _utc(datetime.combine(day, time.min, tzinfo=zone))


def _instant(value):
    instant = datetime.fromisoformat(value.removesuffix("Z") + "+00:00" if value.endswith("Z") else value)
    if instant.utcoffset() is None:
        raise ValueError
    return instant


def _span(value, zone, basis):
    try:
        if isinstance(value, str) and not _CALENDAR.fullmatch(value):
            instant = _instant(value)
            start, end = _utc(instant), _utc(instant + timedelta(microseconds=1))
            precision, original, used_zone = "timestamp", value, None
        else:
            if isinstance(value, list) and (len(value) != 2 or not all(
                isinstance(day, str) and len(day) == 10 and _CALENDAR.fullmatch(day)
                for day in value
            )):
                raise ValueError
            if not isinstance(value, (str, list)):
                raise ValueError
            first, last = parse_period(value)
            start = _day_start(first, zone)
            end = _day_start(last + timedelta(days=1), zone)
            precision = {4: "year", 7: "month", 10: "day"}[len(value)] if isinstance(value, str) else "range"
            original = value if isinstance(value, str) else " / ".join(value)
            used_zone = zone.key
        if start >= end or len(original) > 256:
            raise ValueError
    except (ValueError, OverflowError, TypeError) as exc:
        raise _invalid("Use a timezone-qualified timestamp, calendar date, month, year or inclusive date pair.") from exc
    return {"start_utc": start, "end_utc": end, "precision": precision, "basis": basis,
            "original_value": original, "timezone": used_zone}


def _bounded_string(value, limit):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit and "\x00" not in value


class MemoryStore:
    """One project per configured file, with immutable revisions and transactional indexes."""

    def __init__(self, path, project, timezone_name, *, journal="delete", driver=sqlite3, create=True):
        if not _bounded_string(project, 128):
            raise _invalid("Configure a project name of 1 to 128 characters.")
        self.path = Path(path).resolve()
        self.project = project
        self.sqlite = driver
        try:
            self.zone = ZoneInfo(timezone_name)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise _invalid("Configure a valid IANA timezone.") from exc
        if journal not in {"delete", "wal"}:
            raise _invalid("Journal mode must be delete or wal.")
        version = driver.sqlite_version_info
        if journal == "wal" and not (version >= (3, 51, 3) or
                                     (3, 50, 7) <= version < (3, 51, 0) or
                                     (3, 44, 6) <= version < (3, 45, 0)):
            raise _invalid("WAL requires a SQLite release with the WAL-reset correction.")
        if create:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        elif not self.path.is_file():
            raise _invalid("Project database not found. Run init or import to create it.")
        with self.connection(write=True, create=create) as db:
            app_id, = db.execute("PRAGMA application_id").fetchone()
            version, = db.execute("PRAGMA user_version").fetchone()
            if app_id == version == 0:
                if not create or db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                    raise _invalid("Use a new database file or a stampmem MCP database.")
                for statement in _SCHEMA:
                    db.execute(statement)
                db.execute("INSERT INTO scope VALUES (?, ?)", (project, self.zone.key))
                db.execute(f"PRAGMA application_id = {_APP_ID}")
                db.execute("PRAGMA user_version = 1")
            elif (app_id, version) != (_APP_ID, 1):
                raise _invalid("Unsupported stampmem MCP database format.")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='keywords' AND type='table'").fetchone():
                raise MemoryErrorDetail("STORAGE_ERROR", "The keyword index is missing.")
            if db.execute("SELECT project, timezone FROM scope").fetchone() != (project, self.zone.key):
                raise _invalid("Database project or timezone differs from the configured scope.")
            db.execute("CREATE INDEX IF NOT EXISTS spans_record_axis ON spans(record_id, axis, start, end)")
        with closing(self.sqlite.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=1)) as db:
            mode, = db.execute(f"PRAGMA journal_mode={journal}").fetchone()
            if mode != journal:
                raise _invalid("SQLite could not enable the configured journal mode.")

    @contextmanager
    def connection(self, *, write=False, create=False):
        target = str(self.path) if create else self.path.as_uri() + ("?mode=rw" if write else "?mode=ro")
        with closing(self.sqlite.connect(target, uri=not create, timeout=1)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
            else:
                deadline = monotonic() + 2
                db.set_progress_handler(lambda: monotonic() >= deadline, 2000)
            yield db

    def _prepare(self, entry):
        required = {*_KEYS, "text"}
        optional = {"source_revision", "role", "source_label", "observed_at", "observed_time", "event_times"}
        if not isinstance(entry, dict) or not required <= entry.keys() <= required | optional:
            raise _invalid("Invalid message envelope fields.")
        identity = tuple(entry[key] for key in _KEYS)
        if not all(_bounded_string(value, 200) for value in identity):
            raise _invalid("A source system, conversation ID and message ID are required.")
        revision = entry.get("source_revision", 1)
        role = entry.get("role", "unknown")
        label = entry.get("source_label", "已归档对话")
        text = entry["text"]
        if type(revision) is not int or not 1 <= revision <= 2**63 - 1:
            raise _invalid("Source revision must be a positive 64-bit integer.")
        if not isinstance(role, str) or role not in _ROLES or not _bounded_string(label, 200):
            raise _invalid("Invalid message role or source label.")
        try:
            if not _bounded_string(text, 65536) or len(text.encode("utf-8")) > 65536:
                raise _invalid("Message must contain 1 to 65536 UTF-8 bytes.")
            for value in (*identity, label):
                value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise _invalid("Message fields must be valid Unicode.") from exc
        events = entry.get("event_times", [])
        if not isinstance(events, list) or len(events) > 16:
            raise _invalid("A message can contain up to 16 explicit event times.")
        if "observed_at" in entry and "observed_time" in entry and entry["observed_at"] != entry["observed_time"]:
            raise _invalid("Conflicting observed_at and observed_time values.")
        observed = entry.get("observed_at", entry.get("observed_time"))
        times = {"observed_time": _span(observed, self.zone, "source") if observed is not None else None,
                 "event_times": [_span(value, self.zone, "explicit_event") for value in events]}
        payload = encode_json({"text": text, "source_label": label, "role": role, "time": times})
        digest = sha256(payload.encode("utf-8")).hexdigest()
        return identity, revision, digest, payload, " ".join(_terms(text)), times

    def write(self, entry):
        return self.write_batch([entry])[0]

    def write_batch(self, entries):
        prepared = [self._prepare(entry) for entry in entries]
        if not prepared:
            return []
        with self.connection(write=True) as db:
            return [self._write(db, item) for item in prepared]

    @staticmethod
    def _write(db, prepared):
        identity, revision, digest, payload, tokens, times = prepared
        head = db.execute(
            "SELECT record_id, revision FROM heads WHERE source=? AND conversation=? AND message=?",
            identity,
        ).fetchone()
        if head is not None and head[0] is None:
            raise MemoryErrorDetail("WRITE_NOT_AUTHORIZED", "This message was deleted.")
        if head is not None and revision <= head[1]:
            old = db.execute(
                """SELECT digest, recorded_at FROM versions WHERE source=? AND conversation=?
                   AND message=? AND revision=?""", (*identity, revision)
            ).fetchone()
            if old and old[0] == digest:
                return {"status": "duplicate", "recorded_at": old[1], "index_state": "disabled"}
            raise MemoryErrorDetail("VERSION_CONFLICT", "The supplied message conflicts with stored revisions.")
        recorded = _utc(datetime.now(timezone.utc))
        record_id = db.execute(
            """INSERT INTO versions(source, conversation, message, revision, digest, recorded_at, payload)
               VALUES (?, ?, ?, ?, ?, ?, ?)""", (*identity, revision, digest, recorded, payload)
        ).lastrowid
        if head is not None:
            db.execute("DELETE FROM keywords WHERE rowid=?", (head[0],))
            db.execute("DELETE FROM spans WHERE record_id=?", (head[0],))
        db.execute(
            """INSERT INTO heads VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(source, conversation, message)
               DO UPDATE SET record_id=excluded.record_id, revision=excluded.revision""",
            (*identity, record_id, revision),
        )
        db.execute("INSERT INTO keywords(rowid, tokens) VALUES (?, ?)", (record_id, tokens))
        spans = [("event", span) for span in times["event_times"]]
        if times["observed_time"]:
            spans.insert(0, ("observed", times["observed_time"]))
        db.executemany("INSERT INTO spans VALUES (?, ?, ?, ?, ?)", (
            (record_id, ordinal, axis, span["start_utc"], span["end_utc"])
            for ordinal, (axis, span) in enumerate(spans)
        ))
        return {"status": "revised" if head else "created", "recorded_at": recorded,
                "index_state": "disabled"}

    def delete(self, source_system, conversation_id, message_id):
        identity = (source_system, conversation_id, message_id)
        with self.connection(write=True) as db:
            head = db.execute(
                "SELECT record_id FROM heads WHERE source=? AND conversation=? AND message=?", identity
            ).fetchone()
            if head is None or head[0] is None:
                return False
            db.execute("DELETE FROM keywords WHERE rowid=?", head)
            db.execute("DELETE FROM spans WHERE record_id=?", head)
            db.execute("UPDATE heads SET record_id=NULL WHERE source=? AND conversation=? AND message=?", identity)
            db.execute("DELETE FROM versions WHERE source=? AND conversation=? AND message=?", identity)
            return True

    def _query_time(self, condition):
        if condition is None:
            return None, None
        try:
            first, last = (date.fromisoformat(condition[key]) for key in ("from", "until"))
            if not 1 <= (last - first).days <= 366:
                raise ValueError
            bounds = (_day_start(first, self.zone), _day_start(last, self.zone))
            if bounds[0] >= bounds[1]:
                raise ValueError
        except (ValueError, OverflowError) as exc:
            raise _invalid("Date range must span 1 to 366 days, with an exclusive end.") from exc
        return {**condition, "mode": condition.get("mode", "filter"), "timezone": self.zone.key}, bounds

    def project_time(self, current_time):
        try:
            return _instant(current_time).astimezone(self.zone)
        except (AttributeError, ValueError, OverflowError) as exc:
            raise _invalid("Supply a timezone-qualified current timestamp.") from exc

    def recent(self, current_time, limit):
        """Return the latest dated records as of the supplied host clock."""
        now = self.project_time(current_time)
        with self.connection() as db:
            rows = db.execute(
                """SELECT v.id, v.payload FROM spans s
                   JOIN versions v ON v.id=s.record_id
                   WHERE s.axis='observed' AND s.start<=?
                   ORDER BY s.start DESC, s.record_id DESC LIMIT ?""", (_utc(now), limit)
            ).fetchall()
        return now, [(record_id, json.loads(payload), None) for record_id, payload in rows]

    def export_calendar(self, destination):
        """Export current records to a new, date-organized JSONL snapshot."""
        path = Path(destination).absolute()
        if path.exists() or path.is_symlink():
            raise FileExistsError("Export destination already exists.")
        with TemporaryDirectory(prefix=".stampmem-calendar-", dir=path.parent) as temporary:
            snapshot = Path(temporary) / "calendar"
            snapshot.mkdir()
            count = 0
            with self.connection() as db:
                rows = db.execute(
                    """SELECT v.source, v.conversation, v.message, v.revision, v.recorded_at, v.payload
                       FROM heads h JOIN versions v ON h.record_id=v.id ORDER BY v.id"""
                )
                for source, conversation, message, revision, recorded, raw in rows:
                    record = json.loads(raw)
                    times = record.pop("time")
                    observed = times["observed_time"]
                    target = snapshot / "undated" / "messages.jsonl"
                    if observed:
                        day = _instant(observed["start_utc"]).astimezone(self.zone).date().isoformat()
                        year, month, day_of_month = day.split("-")
                        precision = observed["precision"]
                        if precision in {"timestamp", "day"}:
                            target = snapshot / year / month / day_of_month / "messages.jsonl"
                        elif precision == "month":
                            target = snapshot / year / month / "unknown-day.jsonl"
                        elif precision == "year":
                            target = snapshot / year / "unknown-month.jsonl"
                        else:
                            target = snapshot / "date-ranges" / "messages.jsonl"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with target.open("a", encoding="utf-8", newline="\n") as stream:
                        stream.write(encode_json({**record, "source_system": source,
                                                  "conversation_id": conversation, "message_id": message,
                                                  "source_revision": revision, "recorded_at": recorded,
                                                  "observed_at": observed, "event_times": times["event_times"]}) + "\n")
                    count += 1
            (snapshot / "manifest.json").write_text(
                encode_json({"project": self.project, "timezone": self.zone.key, "messages": count}),
                encoding="utf-8",
            )
            snapshot.rename(path)
        return {"messages": count}

    def search(self, *, query=None, time=None, limit=5):
        applied, bounds = self._query_time(time)
        terms = list(dict.fromkeys(_terms(query or "")))
        retrieval = {"channel": "keyword" if query else "time", "applied_time": applied,
                     "degraded_reason": None, "terms_truncated": len(terms) > 32}
        if query and not terms:
            return [], retrieval
        with self.connection() as db:
            if query:
                db.execute("BEGIN")
                match = " OR ".join(f'"{term}"' for term in terms[:32])
                params = [match]
                filter_sql = ""
                if applied and applied["mode"] == "filter":
                    filter_sql = """AND EXISTS (SELECT 1 FROM spans s INDEXED BY spans_record_axis
                                    WHERE s.record_id=keywords.rowid
                                    AND s.axis=? AND s.start<? AND s.end>?)"""
                    params.extend((applied["axis"], bounds[1], bounds[0]))
                candidate_limit = 50 if applied and applied["mode"] == "boost" else limit
                record_ids = [record_id for (record_id,) in db.execute(
                    f"""SELECT keywords.rowid FROM keywords WHERE keywords MATCH ? {filter_sql}
                        ORDER BY bm25(keywords), keywords.rowid DESC LIMIT ?""", (*params, candidate_limit)
                )]
                if not record_ids:
                    return [], retrieval
                placeholders = ",".join("?" for _ in record_ids)
                payloads = dict(db.execute(f"SELECT id, payload FROM versions WHERE id IN ({placeholders})",
                                           record_ids))
                rows = [(record_id, payloads[record_id]) for record_id in record_ids]
            else:
                rows = db.execute(
                    """SELECT v.id, v.payload FROM (
                           SELECT record_id, MIN(start) AS first_match FROM spans
                           WHERE axis=? AND start<? AND end>? GROUP BY record_id
                           ORDER BY first_match, record_id LIMIT ?
                       ) AS matched JOIN versions v ON v.id=matched.record_id
                       ORDER BY matched.first_match, v.id""",
                    (applied["axis"], bounds[1], bounds[0], limit),
                ).fetchall()
        hits = []
        for rank, (record_id, raw) in enumerate(rows, 1):
            entry = json.loads(raw)
            match = None
            if applied:
                spans = entry["time"]["event_times"]
                if applied["axis"] == "observed":
                    spans = [entry["time"]["observed_time"]] if entry["time"]["observed_time"] else []
                overlaps = [span for span in spans if span["start_utc"] < bounds[1] and span["end_utc"] > bounds[0]]
                if overlaps:
                    contained = any(span["start_utc"] >= bounds[0] and span["end_utc"] <= bounds[1]
                                    for span in overlaps)
                    match = "contained" if contained else "overlap"
                if applied["axis"] == "event" and overlaps:
                    entry["time"]["event_times"] = overlaps
            score = 1 / (60 + rank) + (0.005 if applied and applied["mode"] == "boost" and match else 0)
            hits.append((score, record_id, entry, match))
        if applied and applied["mode"] == "boost":
            hits.sort(key=lambda item: (-item[0], -item[1]))
        return [(record_id, entry, match) for _, record_id, entry, match in hits[:limit]], retrieval

    def read_current(self, record_id):
        with self.connection() as db:
            row = db.execute(
                "SELECT v.payload FROM heads h JOIN versions v ON v.id=h.record_id WHERE h.record_id=?",
                (record_id,),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def check(self):
        """Check storage and index consistency without returning stored messages."""
        with self.connection(write=True) as db:
            physical = db.execute("PRAGMA quick_check").fetchall() == [("ok",)]
            foreign_keys = db.execute("PRAGMA foreign_key_check").fetchone() is None
            missing = db.execute("""SELECT record_id FROM heads WHERE record_id IS NOT NULL
                                    EXCEPT SELECT rowid FROM keywords LIMIT 1""").fetchone()
            orphan = db.execute("""SELECT rowid FROM keywords
                                   EXCEPT SELECT record_id FROM heads WHERE record_id IS NOT NULL
                                   LIMIT 1""").fetchone()
            stale_spans = db.execute("""SELECT record_id FROM spans
                                        EXCEPT SELECT record_id FROM heads WHERE record_id IS NOT NULL
                                        LIMIT 1""").fetchone()
            db.execute("INSERT INTO keywords(keywords) VALUES ('integrity-check')")
            count, = db.execute("SELECT count(record_id) FROM heads").fetchone()
        return {"ok": physical and foreign_keys and missing is None and orphan is None
                and stale_spans is None, "current_messages": count}

    def backup(self, destination):
        """Publish a consistent local backup without replacing an existing path."""
        path = Path(destination).absolute()
        if path.exists() or path.is_symlink():
            raise FileExistsError("Backup destination already exists.")
        with NamedTemporaryFile(prefix=".stampmem-backup-", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
        try:
            with self.connection() as source, closing(self.sqlite.connect(str(temporary))) as target:
                deadline = monotonic() + 30

                def check_deadline(status, remaining, total):
                    if monotonic() > deadline:
                        raise MemoryErrorDetail("DEADLINE_EXCEEDED", "Backup did not complete in 30 seconds.",
                                                retryable=True)

                source.backup(target, pages=256, progress=check_deadline, sleep=0.05)
                if target.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise MemoryErrorDetail("STORAGE_ERROR", "Backup failed its SQLite check.")
            os.link(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
