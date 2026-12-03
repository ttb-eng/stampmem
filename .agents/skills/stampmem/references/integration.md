# Integrate stampmem with an agent

Install `stampmem` in the virtual environment used by the host application.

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
