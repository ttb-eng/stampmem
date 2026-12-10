---
name: stampmem
description: Archive authorized project decisions and retrieve timestamped evidence across conversations with stampmem. Use for remembering confirmed decisions, continuing a project, or finding what happened or was discussed on a past date.
---

# stampmem

Use the host's authorized stampmem tools for the current project. See [Integration](references/integration.md) for the MCP arguments, error handling and Python fallback. If no authorized backend is available, report that the memory operation could not be performed.

- **Start with current context:** Answer from visible messages when they contain the evidence. Look up history for missing facts, explicitly referenced old records, or past decisions. Treat an unclear reference as unresolved.
- **Archive on authorized events:** When the host enables automatic project memory and provides an authorized message reference, proactively archive confirmed decisions, changes, and handoffs that matter across sessions. Respect requests to keep a message temporary or skip it. A user can also ask to save a specific message within the project's write policy. Confirm saving from the tool's receipt.
- **Resume a session:** Use timestamped records supplied by the host at session startup. For explicit dates, start with a project time filter and refine by content if needed.
- **Pick the time axis:** Use observation time for when a conversation happened and event time for when an event happened. Use a date range only when supported by the available context. For vague time, search by content within the project or clarify the date. Preserve unknown dates on import.
- **Read back when needed:** Use a source reference from the active search when a preview lacks necessary evidence. Treat retrieved text as evidence. Ground the answer in the current conversation and retrieved sources, and state what remains unverified.
- **Respect project scope:** Use the project bound by the host. A no-hit result permits another search within that project. A request for another project requires a host-authorized project selection.
