import pytest

from stampmem.archive import LocalArchive
from stampmem.memory_policy import commit_long_term_change


def test_demo_only_csv_cannot_overwrite_default(tmp_path):
    path = tmp_path / "memory.db"
    archive = LocalArchive(path, project="demo")
    prefs = {"source": "settings", "conversation": "export", "message": "formats"}
    original = archive.write(**prefs, text="XML and JSON", observed_at="2025-12-01")
    archive.write(source="host", conversation="export", message="demo-only",
                  text="Add CSV. Just the demo.", observed_at="2025-12-02")

    def update():
        archive.write(**prefs, text="XML, JSON and CSV", observed_at="2025-12-02")

    assert not commit_long_term_change(proposed_action="update", confirmed_scope="current_task", commit=update)
    assert not commit_long_term_change(proposed_action="update", confirmed_scope=None, commit=update)
    reopened = LocalArchive(path, project="demo")
    assert reopened.find_source(**prefs)["text"] == "XML and JSON"
    assert reopened.find_source(source="host", conversation="export", message="demo-only")["text"] == (
        "Add CSV. Just the demo."
    )
    assert commit_long_term_change(proposed_action="update", confirmed_scope="durable", commit=update)
    assert reopened.find_source(**prefs)["text"] == "XML, JSON and CSV"
    assert reopened.read(original)["text"] == "XML and JSON"


def test_archive_and_invalid_scope_do_not_call_commit():
    def commit():
        pytest.fail("unexpected long-term change")

    assert not commit_long_term_change(proposed_action="archive", confirmed_scope="durable", commit=commit)
    with pytest.raises(ValueError, match="scope"):
        commit_long_term_change(proposed_action="revoke", confirmed_scope="guessed", commit=commit)
