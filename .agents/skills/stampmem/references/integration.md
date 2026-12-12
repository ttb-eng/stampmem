# Integrate stampmem with an agent

## First use and setup

Check whether the current project has an authorized stampmem connection. A working search tool verifies access to read archived records. Report manual writing only after a write receipt. Report automatic archiving only after a normal host message triggers a write without an explicit save request and the record can be read back in a new session.

If there is no backend, offer the [standalone MCP deployment guide](https://github.com/ttb-eng/stampmem/blob/main/release/portable/INTEGRATION.md#跨平台安装与部署). For the 1.3.0 or later bundle, use its supplied `install.py` and doctor rather than hand-writing configuration or replacement scripts. Explain that the separate Windows Python environment measured around 70 MB with 1.2.0, excluding the system Python installation and stored messages. The standalone package uses SQLite with FTS5. Chroma and embedding models apply only to the separate legacy vector-backed library.

For a single-day query use an inclusive from date and the following day as the exclusive until date; or use relative_time with the confirmed current timestamp. From backend 1.3.1, a rejected call returns JSON text with code, message and retryable; correct invalid arguments instead of repeatedly retrying unchanged parameters.

Use the generated MCP entry with the host's supported configuration mechanism. In WorkBuddy desktop 5.12.3, writing the config file alone and closing the window did not register a newly added connector; use the native MCP manager to save the generated JSON, then let the user confirm the first-use trust prompt. Verify the exact tool namespace and project. If unavailable, never try a similarly named connector or another project's database. Host-level project isolation is required if several projects are configured. Reopen or restart the host if needed, then verify the actual host tool list; direct stdio testing alone verifies the backend. For automatic archival or historical import, prefer the supplied adapter for the host and preserve its canonical source identity, original message ID, role and timestamp.

## Local notes without the backend

If the user prefers to skip installation and the host has authorized persistent local file access, offer manual project notes. Use a user-approved location and an append-only UTF-8 JSONL file. For each explicitly selected message, write one object with `source_system`, `conversation_id`, `message_id`, `text`, and optionally `observed_at` and `event_times`. Use stable source IDs when available. If no original ID exists, generate one with a host tool and retain it for later reuse. Read back the file to confirm a save and check for the same identity before retrying. The resulting file can later be imported through the standalone MCP command.

Use a trusted host clock to obtain a current timestamp when recording a new observation. Windows PowerShell can use `Get-Date -Format o`; an equivalent host clock or other local runtime is fine. For older messages use the original host-provided or user-confirmed time and omit `observed_at` if unknown. Keep any explicitly confirmed event time separate. Never infer an original message time from the current clock.

Describe this as manual local notes. It requires a file write and verification for each save. Cross-session lookup depends on the later session having access to the same project files. If local file access is unavailable, provide the selected text for the user to save and report that no local record was written.

## Local MCP tools

Use the host's authorized project connection. The host binds the database, project, timezone and optional write inbox when starting the server.

- **Search:** Call `search_memory` with a `query` and optionally `time`. For when a conversation occurred use `time.axis="observed"`, and for when an event occurred use `"event"`. Provide absolute dates `from` and exclusive `until`. An unresolved date can use a content query. A successful empty result can be refined within the same project.
- **Read the source:** Pass the returned `source_ref` to `read_source`. If the source is unavailable, repeat the search within the same project. Read further parts only when necessary.
- **Archive:** Call `remember` only with a host-authorized `message_ref`. When automatic archiving is enabled, the host supplies selected messages with their original identity and time. A missing write tool or reference means the host must supply authorization or offer manual import.
- **Handle errors:** Distinguish missing evidence from a temporarily unavailable store. Retry a transient write with the same authorized message and version. Confirm success from the receipt. Leave project and file selection to the host.

## Existing Python backend

If the integration uses the original Python library, install `stampmem` in its virtual environment.

```sh
python -m pip install "stampmem @ git+https://github.com/ttb-eng/stampmem.git@v0.5.0"
```

If the agent can run Python, use the application's configured memory backend. For a tool-only agent, the host can expose narrow operations for retrieval, authorized writes, and optional source readback. The host determines the authenticated user, database, and collection. Pass the query or record text through the tool interface and keep backend paths and private reference maps out of model inputs. If the host has no path to execute these operations, provide setup guidance without acting on memory.

Use `DefaultEmbedder(model_name=...)` with a compatible local Sentence Transformers model directory if the default model is unavailable. An existing Chroma collection must keep the same embedding model. Rebuild into a separate collection when changing models. `use_model=False` is only for offline smoke tests.

```python
from stampmem import Memory, render_context

mem = Memory(persist_dir="./authorized_memory", collection_name="user_memory")
hits = mem.retrieve("Where did the user previously live?", include_embeddings=False)["hits"]
context = render_context(hits)
```

For an authorized live write, call `mem.add(text)`; pass `observed_at` for a known historical observation and `event_time` only when independently known. For archive month ranges, use `stamp_documents(docs, periods=...)` → `to_memory_payload(...)` → `mem.add(**payload)`. If time is unknown, retain the source separately pending review. Only opt in to using dates from the body when they are confirmed to be observation dates. The default renderer hides inferred days; exact native/provided dates and trusted ranges remain available.

To wire a readback tool, start with original retrieval hits. Optionally provide server-side excerpts keyed by hit ID, with one excerpt per original record.

```python
from stampmem import render_context_with_sources

context, private_refs = render_context_with_sources(hits, excerpts=approved_excerpts)
# Send only context to the reader. In the authorized request's tool handler:
source = mem.read_source(requested_ref, source_refs=private_refs)
```

Pass no `excerpts` when the application has no reliable excerpt. A stale, deleted, rewritten, or unknown reference returns `None`. Keep any source text local unless the user's data policy and task authorize the chosen model provider. The references control lookup scope, not authentication. The library does not guarantee that excerpts keep all evidence or improve answer accuracy.

## Context-first host and local archive

- Resolve explicit references with `stampmem.host.reference_route`. Use the authorized active message when it provides enough evidence. When a question needs an archived source, search the authorized project before answering.
- Use `stampmem.archive.LocalArchive` for full source messages and `stampmem.local_vector.IncrementalVectorMemory` to search a separate vector index. Supply a stable project name, host-managed paths, a batch encoder and a model ID. Call `sync()` after writes. Call `compact()` during host idle time if appropriate.
- Use `stampmem.time_query.route_search` with a confirmed `observed` or `event` field and a user-local reference date. Supply a host content-search callback for unresolved dates. Rebuild the date index after archive changes before querying it.
- Use `stampmem.memory_policy.commit_long_term_change` with the proposed action, confirmed scope and a host commit callback. Scope derives from authorized user confirmation or trusted application metadata. Archive-only and current-task changes leave the durable record alone.
- Before dropping old context by FIFO, check the exact archived source with `stampmem.host.evict_archived`. Use the source reference returned by a search for an authorized single read.

The host owns any model instructions and message construction. The optional `LLMJudge` accepts message-builder callbacks for status and conflict checks.

## Time fields and archive coverage

For standalone MCP imports and host writes, use `observed_at` for the original message time and `event_times` for explicitly supplied event dates. MCP 1.0.1 returns these as spans beneath `time`. The write receipt's `recorded_at` is the database write time. The original Python backend uses singular `event_time` for its single event field.

Search covers archived conversations. When asked about conversations from before installation, ask the host to import user-provided records with their known timestamps, then search the archive.
