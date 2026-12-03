"""Explicit host controls for current context and archive transitions."""


def reference_route(reference, *, current_refs, archive_refs):
    """Route an authorized explicit reference, or leave the decision to the host."""
    if not reference:
        return "unresolved"
    if reference in current_refs:
        return "current"
    if reference in archive_refs:
        return "archive"
    return "unresolved"


def evict_archived(queue, *, keep, archive):
    """Return evicted and retained records after checking the persisted originals."""
    if keep < 0:
        raise ValueError("keep must be nonnegative")
    split = max(0, len(queue) - keep)
    evicted = list(queue[:split])
    for message in evicted:
        row = archive.read(message["id"])
        if row is None or row["text"] != message["text"] or row["observed_time"] != message["observed_time"]:
            raise ValueError("FIFO eviction blocked: original or timestamp differs from archive")
    return evicted, list(queue[split:])
