from stampmem.host import reference_route
from stampmem.llm import LLMJudge


def test_no_model_call_without_host_messages():
    class Provider:
        def chat(self, **options):
            raise AssertionError("host must supply messages before provider invocation")

    judge = LLMJudge(Provider())
    assert judge.judge("old", "2025-01-01", "current") == {"status": "uncertain", "reply": ""}
    assert judge.detect_conflict("old", "new")["action"] == "ask"


def test_model_receives_host_messages_unchanged():
    messages = [{"role": "user", "content": "host-defined text"}]

    class Provider:
        def chat(self, **options):
            assert options["messages"] is messages
            return '{"status":"ongoing","reply":""}'

    judge = LLMJudge(Provider(), judge_messages=lambda *args: messages)
    assert judge.judge("old", "2025-01-01", "current")["status"] == "ongoing"


def test_active_reference_takes_priority_over_its_archived_copy():
    assert reference_route("a", current_refs={"a"}, archive_refs={"a", "b"}) == "current"
    assert reference_route("b", current_refs={"a"}, archive_refs={"a", "b"}) == "archive"
    assert reference_route("c", current_refs={"a"}, archive_refs={"a", "b"}) == "unresolved"
