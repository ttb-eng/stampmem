"""Host-controlled policy for promoting an authorized archive record."""


def commit_long_term_change(*, proposed_action, confirmed_scope, commit):
    """Commit a proposed change only when the host has confirmed durable scope.

    The host must obtain the scope from an authorized user confirmation or
    equivalent trusted application metadata. Model output can propose an
    action, but cannot supply the confirmed scope. Raw archiving is separate.

    Return True once the host's commit callback succeeds; otherwise return
    False without invoking it.
    """
    if proposed_action not in ("promote", "update", "revoke", "archive"):
        raise ValueError("unknown long-term memory action")
    if confirmed_scope not in ("durable", "current_task", None):
        raise ValueError("unknown confirmed memory scope")
    if proposed_action == "archive" or confirmed_scope != "durable":
        return False
    commit()
    return True
