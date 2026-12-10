# Integrate stampmem with an agent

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

## MCP 1.1.0 session context

A host with access to MCP 1.1.0 can call `session_context` before the first reply with its timezone-qualified `current_time`. The service returns the project-local clock, the most recent archived observation span, and source-backed excerpts. For relative dates, pass `relative_time` to `search_memory` with `axis`, `current_time`, and `days_ago`. Use the absolute `time` filter for other explicit ranges. The host controls which authorized messages to archive and generates the user-facing summary. In MCP 1.0.1, use the existing absolute date filter.
