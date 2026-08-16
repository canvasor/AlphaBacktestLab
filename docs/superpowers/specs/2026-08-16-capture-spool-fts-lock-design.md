# Capture Spool and FTS Lock Mitigation Design

## Summary

The proxy currently updates `prompts_fts` synchronously while saving every capture. Its delete predicate scans the full FTS5 virtual table, so capture transactions have grown from seconds to roughly a minute as the database reached about 12.7 GB. Concurrent request threads then exhaust SQLite's five-second busy timeout and silently lose capture and HTTP audit rows while still returning HTTP 200.

This change prioritizes preserving capture payloads without changing the client-visible success response. It removes FTS maintenance from the synchronous capture transaction and writes a complete, durable JSON spool record whenever the primary capture save fails. A replay command imports pending spool records after the primary database becomes writable.

## Goals

- Keep returning the existing capture response with HTTP 200 even if the primary capture database write fails.
- Preserve enough information outside the primary database to replay every failed capture.
- Remove the known full-table FTS scan from the request path.
- Make fallback persistence atomic and safe for concurrent request threads.
- Provide an operator-controlled replay command that never deletes unconfirmed data.
- Leave the currently running process unaffected until it is restarted.

## Non-goals

- Keep `prompts_fts` current in real time.
- Rebuild or migrate the existing 12.7 GB FTS index during deployment.
- Recover historical requests for which both capture and HTTP audit writes already failed.
- Change HTTP 200 behavior to an error status.
- Introduce a background worker, service manager, container, or zero-downtime deployment layer.
- Redesign all SQLite access around a single writer in this patch.

## Approaches Considered

### Independent atomic JSON files — selected

Each failed capture becomes one JSON file under a pending spool directory. A temporary file is flushed and fsynced before an atomic rename publishes it. Independent files avoid append contention, isolate corruption to one record, and remain usable when the primary SQLite database is locked.

### One append-only JSONL file

This uses fewer files but requires cross-thread and potentially cross-process append locking. It also makes partial-tail recovery and per-record replay acknowledgement more complicated. These risks do not fit the capture-preservation priority.

### A sidecar SQLite spool database

This offers convenient querying but creates another concurrent SQLite writer and another lock/recovery surface. It is unnecessary for a simple durable queue.

## Runtime Data Flow

1. Parse the chat completion request and build the capture response exactly as today.
2. Attempt the normal `ProxyStore.save_capture` transaction.
3. On success, continue to HTTP audit persistence and return the response.
4. On any exception before `save_capture` returns successfully:
   - Build a versioned spool record containing the parsed prompt, complete JSON request and response, endpoint, mode, upstream model, latency, original capture error, and timestamps.
   - Atomically persist that record under `<spool-dir>/pending/`.
   - Log the generated spool ID and final file path without logging the raw payload.
5. Continue the existing best-effort HTTP audit attempt and return HTTP 200.
6. If spool persistence itself fails, log a `CRITICAL` event containing both errors and still return HTTP 200, as explicitly required. This is the only remaining path where a capture can be lost after the patch.

The fallback is only for primary capture failures. An HTTP audit failure after a successful capture does not create a duplicate spool record because `proxy_llm_requests` already contains the complete request and response.

## Spool Record Format

Each record is a single UTF-8 JSON object with this logical shape:

```json
{
  "schema_version": 1,
  "spool_id": "uuid hex",
  "recorded_at": "UTC ISO-8601 timestamp",
  "capture_error": "database is locked",
  "capture": {
    "parsed": {
      "requested_model": "...",
      "platform_name": "...",
      "agent_name": "...",
      "prompt_agent_name": null,
      "system_prompt": "...",
      "user_prompt": "...",
      "market_timestamp": "...",
      "symbols": [],
      "prompt_hash": "...",
      "snapshot": {}
    },
    "raw_request": {},
    "raw_response": {},
    "endpoint": "/vergex/agent/v1/chat/completions",
    "mode": "capture",
    "upstream_model": null,
    "latency_ms": 123,
    "response_error": null
  }
}
```

The serialized `ParsedPrompt` is stored instead of reparsing during replay. This preserves the route-derived platform and agent identity and protects replay from future parser behavior changes.

## Filesystem Safety

- The default spool directory is `<database-path>.capture_spool`; operators may override it with `ALPHA_PROXY_CAPTURE_SPOOL_DIR`.
- `pending/` and `replayed/` directories use mode `0700`.
- Spool files use mode `0600` because prompts can contain sensitive strategy data.
- A record is written to a uniquely named temporary file in `pending/`, flushed, fsynced, and atomically renamed to its final `.json` name.
- The pending directory is fsynced after rename so the filename is durable across an abrupt host restart on supported filesystems.
- No pending file is overwritten. UUID-based names make concurrent writers independent.

## FTS Behavior

The synchronous `DELETE FROM prompts_fts ...` and matching insert are removed from `ProxyStore._upsert_replay_rows`. The `prompts` table remains authoritative and continues to receive system prompts, user prompts, and raw capture JSON.

Existing `prompts_fts` rows are retained but become stale after deployment. No request-time code reads this table in the proxy. Rebuilding it safely is a separate operational task after capture persistence is stable.

## Replay Command

Add `scripts/replay_capture_spool.py` with these behaviors:

- Accept `--db`, `--spool-dir`, and optional `--limit` arguments using the same environment-derived defaults as the proxy.
- Process pending `.json` files in stable filename order, one at a time.
- Treat `--limit` as the maximum number of pending files attempted, regardless of whether each attempt succeeds.
- Validate `schema_version` and required fields before writing.
- Reconstruct `ParsedPrompt` directly from the stored parsed object and call `ProxyStore.save_capture` with the stored capture arguments.
- Pass the spool record's `recorded_at` through an optional capture timestamp parameter so database `created_at` and replay-compatible timestamps preserve the original capture time rather than the replay time. Normal live saves continue to default to the current UTC time.
- After a confirmed database commit, atomically move the file to `replayed/`; never delete it.
- Leave malformed or failed records in `pending/`, report their path and error, continue with later files, and exit nonzero if any record fails.
- Report counts for replayed, skipped by `--limit`, and failed records.

Replay has at-least-once semantics. A process crash after the database commit but before the file move can cause a duplicate on a later run. This is preferable to deleting an unconfirmed capture and is called out in command output and documentation.

## Error Handling and Logging

- Primary save failure: `ERROR` with the original exception.
- Successful fallback spool: `WARNING` with spool ID and path.
- Fallback spool failure: `CRITICAL` with both the database and filesystem errors.
- Replay per-file failure: error to stderr while leaving the source file untouched.
- Logs never include raw request, response, API keys, or complete prompt text.

## Testing Strategy

- Store test proving normal capture writes all authoritative tables while leaving `prompts_fts` unchanged.
- Spool unit tests proving the record contains all replay inputs, final files are complete JSON, permissions are restrictive, and no temporary file remains after success.
- Server integration test forcing `ProxyStore.save_capture` to raise `sqlite3.OperationalError`, then asserting HTTP 200 and a recoverable pending spool file containing the raw request and response.
- Server test forcing both primary save and spool persistence to fail, then asserting HTTP 200 and a critical log record.
- Replay tests proving successful files move to `replayed/`, failed or malformed files stay pending, `--limit` is honored, and the command returns a nonzero status on partial failure.
- Run the focused store, spool, server, and replay tests, followed by the complete unittest suite.

## Deployment and Recovery

Source edits and branch switches do not affect the currently running Python process because it does not auto-reload modules. The existing instance continues serving with its current locking and loss behavior until restart.

After tests pass, restart the proxy once to activate the patch. New captures then avoid synchronous FTS maintenance and use the filesystem spool if the database still rejects a write. Operators should monitor for spool warnings and periodically replay pending files only after normal capture latency and database write health are stable.

Historical audit-only records and already missing records are outside this replay command's scope. They require a separate recovery procedure based on existing audit rows or upstream request sources.
