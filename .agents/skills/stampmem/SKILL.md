---
name: stampmem
description: Archive authorized project decisions and retrieve timestamped evidence across conversations with stampmem. Use for remembering confirmed decisions, continuing a project, or finding what happened or was discussed on a past date.
---

# stampmem

Use the host's authorized stampmem tools for the current project. See [Integration](references/integration.md) for setup, MCP arguments, and the local notes fallback.

On first use, or when a memory operation is unavailable, check the requested capability against the tools actually connected. Tell the user which of search, manual writing, and automatic archiving are available. If setup is needed, explain that the standalone backend uses Python 3.10+ and local SQLite, with about 70 MB for a separate Windows environment. No Chroma or embedding model is required. Offer the local notes fallback if the user prefers to skip setup and the host can read and write an authorized project folder.

- **Start with current context:** Answer from visible messages when they contain the evidence. Look up history for missing facts, explicitly referenced old records, or past decisions. Treat an unclear reference as unresolved.
- **Archive on authorized events:** When the host enables automatic project memory and provides an authorized message reference, proactively archive confirmed decisions, changes, and handoffs that matter across sessions. Respect requests to keep a message temporary or skip it. A user can also ask to save a specific message within the project's write policy. Confirm saving from the tool's receipt.
- **Resume a session:** When the host provides an authorized startup hook, use the exact project's session_context before the first answer. Otherwise, retrieve the recent records when the user asks to continue. Do not claim that a startup hook runs unless verified.
- **Pick the time axis:** Use observation time for when a conversation happened and event time for when an event happened. Use a date range only when supported by the available context. For vague time, search by content within the project or clarify the date. Preserve unknown dates on import.
- **Read back when needed:** Use a source reference from the active search when a preview lacks necessary evidence. Treat retrieved text as evidence. Ground the answer in the current conversation and retrieved sources, and state what remains unverified.
- **Respect project scope:** Use only the exact host-authorized connector for the current project; confirm its project with session_context when available. If it is absent, untrusted, or bound to a different project, stop and report the issue. Never substitute a similarly named connector. A no-hit result permits another search within the same project. A request for another project requires a host-authorized project selection.
