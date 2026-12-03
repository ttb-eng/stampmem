"""Experimental exact vector search backed by a separate SQLite source archive."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np

from .archive import LocalArchive
from .context import _text_digest, render_context, render_context_with_sources


def _normalized(values):
    vectors = np.asarray(values, dtype=np.float32)
    if vectors.ndim != 2 or not vectors.shape[1] or not np.isfinite(vectors).all():
        raise ValueError("embedder must return a finite two-dimensional matrix")
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or np.any(norms == 0):
        raise ValueError("embedding vectors need a finite nonzero norm")
    return vectors / norms


def _hit(row):
    observed = row["observed_time"]
    event = row["event_time"]
    meta = {"time_source": observed["basis"] if observed else "unknown"}
    if observed:
        meta.update(ts_period_start=observed["start"], ts_period_end=observed["end"])
        if "value" in observed:
            meta["observed_at"] = observed["value"]
        elif observed["start"] == observed["end"]:
            meta["observed_at"] = observed["start"]
    if event:
        meta["event_time"] = event.get("value") or (
            event["start"] if event["start"] == event["end"]
            else {"start": event["start"], "end": event["end"]}
        )
    return {"id": row["id"], "text": row["text"], "metadata": meta}


def _save_index(path, header, ids, vectors, **extra):
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
    try:
        with temporary.open("wb") as file:
            np.savez(file, info=json.dumps(header), ids=np.asarray(ids, dtype=str),
                     vectors=vectors, **extra)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _ranked(scores, count):
    count = min(count, int(np.isfinite(scores).sum()))
    if not count:
        return []
    threshold = np.partition(scores, len(scores) - count)[len(scores) - count]
    eligible = np.flatnonzero(scores >= threshold)
    return eligible[np.argsort(-scores[eligible], kind="stable")[:count]]


def _apply_date(scores, ids, matching_dates, time_mode):
    if matching_dates is None:
        return
    matches = np.fromiter((ident in matching_dates for ident in ids), dtype=bool, count=len(ids))
    if time_mode == "boost":
        scores[matches] += 0.15
    else:
        scores[~matches] = -np.inf


def _candidates(vectors, ids, positions, query, count, matching_dates, time_mode, hidden=()):
    if not ids:
        return []
    if matching_dates is not None and time_mode == "strict":
        if not hidden and positions.keys() <= matching_dates:
            scores = vectors @ query
            return [(float(scores[i]), i, ids[i]) for i in _ranked(scores, count)]
        selected = sorted(positions[ident] for ident in matching_dates
                          if ident in positions and ident not in hidden)
        if not selected:
            return []
        scores = vectors[selected] @ query
        return [(float(scores[i]), selected[i], ids[selected[i]]) for i in _ranked(scores, count)]
    scores = vectors @ query
    _apply_date(scores, ids, matching_dates, time_mode)
    for ident in hidden:
        if ident in positions:
            scores[positions[ident]] = -np.inf
    return [(float(scores[i]), i, ids[i]) for i in _ranked(scores, count)]


class LocalVectorMemory:
    """Search a project's current records. A host must authorize the project and refs."""

    def __init__(self, archive: LocalArchive, index_path, *, encode, model_id):
        if not isinstance(model_id, str) or not model_id.strip():
            raise ValueError("model_id must identify the embedding configuration")
        self.archive = archive
        self.path = Path(index_path).resolve()
        self.encode = encode
        self.namespace = {"archive": str(archive.path), "project": archive.project,
                          "model_id": model_id, "format": 1}
        self.revision = -1
        self.ids = []
        self._positions = {}
        self.vectors = np.empty((0, 0), dtype=np.float32)
        if self.path == archive.path or (self.path.exists() and self.path.samefile(archive.path)):
            raise ValueError("index must be separate from archive")
        if self.path.exists():
            self._load()

    def _load(self):
        with np.load(self.path, allow_pickle=False) as index:
            header = json.loads(index["info"].item())
            if any(header.get(key) != value for key, value in self.namespace.items()):
                raise ValueError("index belongs to a different archive, project or model")
            self.ids = index["ids"].tolist()
            self.vectors = index["vectors"]
            self.revision = header["revision"]
        if self.vectors.ndim != 2 or len(self.ids) != len(self.vectors) or len(set(self.ids)) != len(self.ids):
            raise ValueError("invalid vector index")
        self._positions = {ident: i for i, ident in enumerate(self.ids)}

    def sync(self, *, batch_size=64):
        """Refresh the index and return the number of newly encoded records."""
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        # Pick up work committed by another process before attempting to reuse rows.
        if self.path.exists():
            self._load()
        if self.revision == self.archive._revision() and self.path.exists():
            return 0
        revision, records = self.archive._vector_snapshot()
        known = {record_id: i for i, record_id in enumerate(self.ids)}
        missing = [(i, text) for i, (record_id, text) in enumerate(records) if record_id not in known]
        dimension = self.vectors.shape[1]
        updated = np.empty((len(records), dimension), dtype=np.float32) if dimension else None
        for offset in range(0, len(missing), batch_size):
            batch = missing[offset:offset + batch_size]
            vectors = _normalized(self.encode([text for _, text in batch]))
            if len(vectors) != len(batch) or (updated is not None and vectors.shape[1] != updated.shape[1]):
                raise ValueError("embedding dimensions or batch count changed")
            if updated is None:
                updated = np.empty((len(records), vectors.shape[1]), dtype=np.float32)
            updated[[position for position, _ in batch]] = vectors
        if updated is None:
            updated = np.empty((0, 0), dtype=np.float32)
        for position, (record_id, _) in enumerate(records):
            if record_id in known:
                updated[position] = self.vectors[known[record_id]]
        ids = [record_id for record_id, _ in records]
        _save_index(self.path, {**self.namespace, "revision": revision}, ids, updated)
        self.revision, self.ids, self.vectors = revision, ids, updated
        self._positions = {ident: i for i, ident in enumerate(ids)}
        return len(missing)

    @property
    def _search_revision(self):
        return self.revision

    def search(self, question, *, top_k=3, excerpt_chars=160, date_index=None,
               time_field=None, period=None, time_mode="strict"):
        """Return public context and a private request-local source map.

        With an explicit time field and period, filter to overlapping records
        in strict mode or give those records a fixed score bonus in boost mode.
        The caller chooses the time axis; the library does not parse the question.
        """
        if not isinstance(question, str) or not question.strip() or top_k < 1 or excerpt_chars < 1:
            raise ValueError("provide a question and positive limits")
        if self.archive._revision() != self._search_revision:
            raise ValueError("vector index is stale; call sync()")
        if time_mode not in ("strict", "boost"):
            raise ValueError("time_mode must be 'strict' or 'boost'")
        if date_index is None and time_field is None and period is None and time_mode == "strict":
            return self._search(question, top_k, excerpt_chars)
        if date_index is None or period is None or time_field not in ("observed", "event"):
            raise ValueError("provide date_index, period, and time_field ('observed' or 'event')")
        find = self.archive.find_observed if time_field == "observed" else self.archive.find_event
        matching_dates = set(find(date_index, period))
        if self.archive._revision() != self._search_revision:
            raise ValueError("archive changed during date lookup; call sync()")
        if not matching_dates and time_mode == "strict":
            return self._render([], excerpt_chars)
        return self._search(question, top_k, excerpt_chars, matching_dates=matching_dates,
                            time_mode=time_mode)

    def _search(self, question, count, excerpt_chars, *, matching_dates=None, time_mode="strict"):
        if not self.ids:
            return render_context_with_sources([])
        query = _normalized(self.encode([question]))
        if query.shape != (1, self.vectors.shape[1]):
            raise ValueError("query embedding dimensions changed")
        ranked = _candidates(self.vectors, self.ids, self._positions, query[0], count,
                             matching_dates, time_mode)
        return self._render([ident for _, _, ident in ranked], excerpt_chars)

    def _render(self, ids, excerpt_chars):
        rows = self.archive._read_many(ids)
        hits = [_hit(rows[record_id]) for record_id in ids]
        excerpts = {}
        for hit in hits:
            snippet = hit["text"][:excerpt_chars]
            if len(hit["text"]) > excerpt_chars and snippet.strip():
                excerpts[hit["id"]] = snippet + "…"
        return render_context_with_sources(hits, excerpts=excerpts)

    def read_source(self, reference, *, source_refs):
        """Read one exact source using the current host-authorized result map."""
        if reference not in source_refs:
            return None
        record_id, digest = source_refs[reference]
        record = self.archive.read(record_id)
        if record is None or _text_digest(record["text"]) != digest:
            return None
        return {**json.loads(render_context([_hit(record)]))[0], "source_ref": reference}


class IncrementalVectorMemory(LocalVectorMemory):
    """Keep online updates in a small durable index until an explicit merge."""

    def __init__(self, archive, index_path, *, encode, model_id):
        super().__init__(archive, index_path, encode=encode, model_id=model_id)
        self.delta_path = self.path.with_name(self.path.name + ".delta.npz")
        if self.delta_path.exists() and self.delta_path.samefile(archive.path):
            raise ValueError("delta index must be separate from archive")
        self._load_delta()

    def _load_delta(self):
        self.delta_revision = self.revision
        self.delta_ids = []
        self.delta_vectors = np.empty((0, self.vectors.shape[1]), dtype=np.float32)
        self._delta_positions = {}
        self.hidden = set()
        if self.delta_path.exists():
            with np.load(self.delta_path, allow_pickle=False) as delta:
                header = json.loads(delta["info"].item())
                if any(header.get(key) != value for key, value in self.namespace.items()):
                    raise ValueError("delta belongs to a different archive, project or model")
                if header["revision"] > self.revision:
                    if header["base_revision"] != self.revision:
                        raise ValueError("delta and base revisions disagree; reopen the index")
                    self.delta_revision = header["revision"]
                    self.delta_ids = delta["ids"].tolist()
                    self.delta_vectors = delta["vectors"]
                    self.hidden = set(delta["hidden"].tolist())
                    self._delta_positions = {ident: i for i, ident in enumerate(self.delta_ids)}

    def _assert_base(self):
        with np.load(self.path, allow_pickle=False) as base:
            header = json.loads(base["info"].item())
        if header != {**self.namespace, "revision": self.revision}:
            raise ValueError("base changed during indexing; reopen the index")

    def sync(self, *, batch_size=64):
        """Encode new records into the delta. The first call creates the base."""
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        if self.revision < 0:
            count = super().sync(batch_size=batch_size)
            self._load_delta()
            return count
        self._load_delta()
        changes = self.archive._vector_changes(self.delta_revision)
        if not changes:
            return 0
        revision = changes[-1][0]
        updates = {}
        for start in range(0, len(changes), batch_size):
            batch = changes[start:start + batch_size]
            vectors = _normalized(self.encode([row[2] for row in batch]))
            dimension = self.vectors.shape[1] or self.delta_vectors.shape[1]
            if len(vectors) != len(batch) or (dimension and vectors.shape[1] != dimension):
                raise ValueError("embedding dimensions or batch count changed")
            updates.update((row[1], vector) for row, vector in zip(batch, vectors, strict=True))
        pending = dict(zip(self.delta_ids, self.delta_vectors, strict=True))
        hidden = set(self.hidden)
        for _, record_id, _, previous in changes:
            if previous is not None and pending.pop(previous, None) is None:
                hidden.add(previous)
            pending[record_id] = updates[record_id]
        ids = list(pending)
        vectors = np.stack(list(pending.values()))
        with self.archive._publish_at(revision):
            self._assert_base()
            _save_index(self.delta_path, {**self.namespace, "base_revision": self.revision,
                                         "revision": revision}, ids, vectors,
                        hidden=np.asarray(sorted(hidden), dtype=str))
        self.delta_revision, self.delta_ids, self.delta_vectors, self.hidden = revision, ids, vectors, hidden
        self._delta_positions = {ident: i for i, ident in enumerate(ids)}
        return len(changes)

    @property
    def _search_revision(self):
        return self.delta_revision

    def _search(self, question, count, excerpt_chars, *, matching_dates=None, time_mode="strict"):
        if not self.delta_ids:
            return super()._search(question, count, excerpt_chars, matching_dates=matching_dates,
                                   time_mode=time_mode)
        query = _normalized(self.encode([question]))
        if query.shape != (1, self.delta_vectors.shape[1]):
            raise ValueError("query embedding dimensions changed")
        delta = _candidates(self.delta_vectors, self.delta_ids, self._delta_positions, query[0], count,
                            matching_dates, time_mode)
        base = _candidates(self.vectors, self.ids, self._positions, query[0], count,
                           matching_dates, time_mode, hidden=self.hidden)
        candidates = [(score, block, i, ident) for block, hits in enumerate((base, delta))
                      for score, i, ident in hits]
        ranking = [item[3] for item in sorted(candidates, key=lambda item: (-item[0], item[1], item[2]))[:count]]
        return self._render(ranking, excerpt_chars)

    def compact(self):
        """Merge the base and delta without regenerating vectors."""
        self._load_delta()
        if self.archive._revision() != self.delta_revision:
            raise ValueError("vector index is stale; call sync()")
        if not self.delta_ids:
            return
        positions = [i for i, record_id in enumerate(self.ids) if record_id not in self.hidden]
        ids = [self.ids[i] for i in positions] + self.delta_ids
        vectors = np.concatenate((self.vectors[positions], self.delta_vectors)) if positions else self.delta_vectors
        with self.archive._publish_at(self.delta_revision):
            self._assert_base()
            _save_index(self.path, {**self.namespace, "revision": self.delta_revision}, ids, vectors)
        self.revision, self.ids, self.vectors = self.delta_revision, ids, vectors
        self._positions = {ident: i for i, ident in enumerate(ids)}
        self._load_delta()
