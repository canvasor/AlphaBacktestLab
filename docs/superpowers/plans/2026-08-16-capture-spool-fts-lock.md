# Capture Spool and FTS Lock Mitigation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stop request-time FTS scans and preserve every primary capture failure in a durable, replayable local spool while keeping HTTP 200 behavior.

**Architecture:** Keep `prompts` and the proxy capture tables authoritative, but stop maintaining `prompts_fts` in the synchronous transaction. Add a focused filesystem spool module that atomically publishes one restricted JSON file per failed capture, integrate it only into the primary capture failure path, and add a separate replay service function plus thin CLI. Normal capture calls remain backward compatible; replay passes an optional original timestamp so recovered rows retain event time.

**Tech Stack:** Python 3.12 standard library, SQLite/FTS5, `unittest`, `http.server`, atomic POSIX filesystem operations.

---

## File Map

- Modify `alpha_backtest_lab/proxy/store.py`: remove synchronous FTS writes, preserve an optional original capture timestamp, and ensure closing a failed transaction cannot commit partial rows.
- Create `alpha_backtest_lab/proxy/capture_spool.py`: versioned spool schema, secure atomic file persistence, loading, enumeration, and replay acknowledgement moves.
- Modify `alpha_backtest_lab/proxy/config.py`: add optional `capture_spool_dir` configuration sourced from `ALPHA_PROXY_CAPTURE_SPOOL_DIR`.
- Modify `scripts/run_proxy.py`: propagate the environment-derived spool directory into the runtime `ProxyConfig` instance.
- Modify `alpha_backtest_lab/proxy/server.py`: persist a spool record after a primary capture failure while continuing to return HTTP 200.
- Create `alpha_backtest_lab/proxy/spool_replay.py`: testable replay orchestration and summary reporting.
- Create `scripts/replay_capture_spool.py`: command-line adapter around replay orchestration.
- Modify `tests/test_proxy_store.py`: capture timestamp, rollback, and no-request-time-FTS regressions.
- Create `tests/test_capture_spool.py`: spool schema, atomicity, permissions, and config tests.
- Modify `tests/test_proxy_server.py`: HTTP 200 fallback and critical fallback-failure tests.
- Create `tests/test_capture_spool_replay.py`: replay success, failure retention, timestamp preservation, and limit tests.
- Modify `tests/test_proxy_script.py`: replay command help smoke test.
- Modify `.gitignore`: prevent spool payloads from being committed.
- Modify `README.md`: document stale FTS behavior, spool configuration, monitoring, and replay operation.

### Task 1: Make Primary Capture Transactions Fast and Atomic

**Files:**
- Modify: `tests/test_proxy_store.py`
- Modify: `alpha_backtest_lab/proxy/store.py:22-36,156-247,461-471`

- [ ] **Step 1: Write failing store regression tests**

Add three focused tests to `AlphaProxyStoreTest`:

First update the existing `test_save_capture_writes_proxy_and_replay_compatible_rows`: remove its assertion that a new `prompts_fts` row exists and replace it with `SELECT count(*) ... == 0`. This existing test must describe the new authoritative-table-only behavior before the complete store module can pass.

```python
def test_save_capture_does_not_update_fts_on_request_path(self):
    # Save once to obtain the exact agent_id/decision_id, replace any current FTS row
    # with a legacy marker, then save the same capture again.
    conn.execute("DELETE FROM prompts_fts")
    conn.execute(
        "INSERT INTO prompts_fts(agent_id, decision_id, system_prompt, user_prompt) VALUES (?, ?, ?, ?)",
        (capture.agent_id, capture.decision_id, "legacy system", "legacy user"),
    )
    conn.commit()
    store.save_capture(...same parsed request...)
    row = conn.execute("SELECT system_prompt, user_prompt FROM prompts_fts").fetchone()
    self.assertEqual(("legacy system", "legacy user"), tuple(row))

def test_save_capture_preserves_explicit_created_at(self):
    store.save_capture(..., created_at="2026-08-16T07:00:00+00:00")
    self.assertEqual(
        "2026-08-16T07:00:00+00:00",
        conn.execute("SELECT created_at FROM proxy_llm_requests").fetchone()[0],
    )
    self.assertEqual(
        "2026-08-16T07:00:00+00:00",
        conn.execute("SELECT fetched_at FROM prompts").fetchone()[0],
    )

def test_failed_capture_is_rolled_back_when_store_closes(self):
    with patch.object(store, "_upsert_replay_rows", side_effect=RuntimeError("boom")):
        with self.assertRaisesRegex(RuntimeError, "boom"):
            store.save_capture(...)
    store.close()
    self.assertEqual(0, sqlite3.connect(db_path).execute(
        "SELECT count(*) FROM proxy_llm_requests"
    ).fetchone()[0])
```

Factor a small private test helper only if needed to avoid repeating the request construction; do not change production code during this step.

- [ ] **Step 2: Run the focused tests and verify RED**

Run:

```bash
.venv/bin/python -m unittest \
  tests.test_proxy_store.AlphaProxyStoreTest.test_save_capture_does_not_update_fts_on_request_path \
  tests.test_proxy_store.AlphaProxyStoreTest.test_save_capture_preserves_explicit_created_at \
  tests.test_proxy_store.AlphaProxyStoreTest.test_failed_capture_is_rolled_back_when_store_closes -v
```

Expected: FAIL because FTS currently receives a row, `save_capture` has no `created_at` parameter, and `close()` commits the partial insert.

- [ ] **Step 3: Implement the minimal store changes**

In `ProxyStore.close`, remove the unconditional commit so closing an unfinished Python SQLite transaction rolls it back:

```python
def close(self) -> None:
    self.conn.close()
    log.debug("sqlite connection closed")
```

Extend `save_capture` with a backward-compatible keyword:

```python
def save_capture(..., error: Optional[str], created_at: Optional[str] = None) -> CaptureRecord:
    now = created_at or utc_now()
```

Remove only the `DELETE FROM prompts_fts` and `INSERT INTO prompts_fts` statements at the end of `_upsert_replay_rows`. Keep the FTS schema and all authoritative table writes unchanged.

- [ ] **Step 4: Run store tests and verify GREEN**

Run:

```bash
.venv/bin/python -m unittest tests.test_proxy_store -v
```

Expected: all store tests PASS and no error/warning output.

- [ ] **Step 5: Commit the store fix**

```bash
git add alpha_backtest_lab/proxy/store.py tests/test_proxy_store.py
git commit -m "fix: remove FTS scans from capture writes"
```

### Task 2: Add Secure Atomic Capture Spooling

**Files:**
- Create: `alpha_backtest_lab/proxy/capture_spool.py`
- Create: `tests/test_capture_spool.py`
- Modify: `alpha_backtest_lab/proxy/config.py:10-54`
- Modify: `scripts/run_proxy.py:20-48`

- [ ] **Step 1: Write failing spool and configuration tests**

Create `tests/test_capture_spool.py` with real filesystem tests under `TemporaryDirectory`:

```python
class CaptureSpoolTest(unittest.TestCase):
    def test_persist_capture_writes_complete_replay_record_atomically(self):
        spool = CaptureSpool(db_path=db_path, spool_dir=spool_dir)
        result = spool.persist_capture(
            parsed=parsed,
            raw_request={"model": "deepseek-v4-flash", "messages": []},
            raw_response={"choices": []},
            endpoint="/vergex/nexus/v1/chat/completions",
            mode="capture",
            upstream_model=None,
            latency_ms=25,
            response_error=None,
            capture_error=sqlite3.OperationalError("database is locked"),
        )
        record = json.loads(result.path.read_text(encoding="utf-8"))
        self.assertEqual(1, record["schema_version"])
        self.assertEqual(result.spool_id, record["spool_id"])
        self.assertEqual("Vergex", record["capture"]["parsed"]["platform_name"])
        self.assertEqual({"choices": []}, record["capture"]["raw_response"])
        self.assertEqual([], list(spool.pending_dir.glob("*.tmp")))

    def test_persist_capture_uses_restrictive_permissions(self):
        # Assert pending/replayed modes are 0o700 and final record mode is 0o600.

    def test_proxy_config_reads_capture_spool_dir(self):
        with patch.dict(os.environ, {"ALPHA_PROXY_CAPTURE_SPOOL_DIR": "/tmp/custom-spool"}, clear=False):
            self.assertEqual("/tmp/custom-spool", ProxyConfig.from_env().capture_spool_dir)
```

Also test that `CaptureSpool(db_path=db_path, spool_dir=None)` resolves to `<db-path>.capture_spool` and that loading rejects a non-version-1 object with `ValueError`.

- [ ] **Step 2: Run spool tests and verify RED**

Run:

```bash
.venv/bin/python -m unittest tests.test_capture_spool -v
```

Expected: import failure because `capture_spool.py`, `CaptureSpool`, and `capture_spool_dir` do not exist.

- [ ] **Step 3: Implement configuration and spool types**

Add the optional dataclass field at the end of `ProxyConfig` defaults and populate it from the environment:

```python
capture_spool_dir: Optional[str] = None

# in from_env
capture_spool_dir=_empty_to_none(os.getenv("ALPHA_PROXY_CAPTURE_SPOOL_DIR")),
```

Create `capture_spool.py` with:

```python
SPOOL_SCHEMA_VERSION = 1

@dataclass(frozen=True)
class SpoolWriteResult:
    spool_id: str
    path: Path

class CaptureSpool:
    def __init__(self, *, db_path: str | Path, spool_dir: str | Path | None = None) -> None: ...
    def persist_capture(...) -> SpoolWriteResult: ...
    def load(self, path: Path) -> dict[str, Any]: ...
    def pending_files(self) -> list[Path]: ...
    def mark_replayed(self, path: Path) -> Path: ...
```

Implementation requirements:

- Resolve `None` to `Path(f"{db_path}.capture_spool")`.
- Lazily create `pending/` and `replayed/`, then `chmod(0o700)` them.
- Serialize `ParsedPrompt` with `dataclasses.asdict`.
- Use `uuid.uuid4().hex`, UTC ISO timestamps, and one-line UTF-8 JSON.
- Open a unique same-directory temporary file with mode `0o600`, flush and `os.fsync`, then `os.replace` it to `<recorded timestamp>_<spool id>.json`.
- Open and fsync the pending directory after rename where the platform supports directory descriptors.
- Clean up the unpublished temporary path if any pre-rename step raises.
- Validate top-level type, schema version, spool ID, recorded timestamp, and capture object in `load`.
- `mark_replayed` uses `os.replace` into `replayed/` and fsyncs both affected directories.

In `scripts/run_proxy.py`, propagate the new field when rebuilding the runtime configuration:

```python
capture_spool_dir=env_cfg.capture_spool_dir,
```

This ensures `ALPHA_PROXY_CAPTURE_SPOOL_DIR` is honored by the normal service entry point rather than only by direct `ProxyConfig.from_env()` users.

- [ ] **Step 4: Run spool tests and verify GREEN**

Run:

```bash
.venv/bin/python -m unittest tests.test_capture_spool -v
```

Expected: all spool/config tests PASS.

- [ ] **Step 5: Run store and spool tests together**

Run:

```bash
.venv/bin/python -m unittest tests.test_proxy_store tests.test_capture_spool -v
```

Expected: both modules PASS with no regression.

- [ ] **Step 6: Commit atomic spool support**

```bash
git add alpha_backtest_lab/proxy/config.py alpha_backtest_lab/proxy/capture_spool.py scripts/run_proxy.py tests/test_capture_spool.py
git commit -m "feat: add durable capture fallback spool"
```

### Task 3: Spool Primary Save Failures While Returning HTTP 200

**Files:**
- Modify: `tests/test_proxy_server.py`
- Modify: `alpha_backtest_lab/proxy/server.py:1-20,164-188`

- [ ] **Step 1: Write both failing HTTP fallback tests**

Add a server test using a temporary main database and explicit temporary spool path. Patch only `ProxyStore.save_capture` so HTTP audit can still use its real method:

```python
def test_capture_save_failure_spools_full_payload_and_returns_200(self):
    cfg = make_test_config(db_path, capture_spool_dir=str(spool_dir))
    with patch.object(ProxyStore, "save_capture", side_effect=sqlite3.OperationalError("database is locked")):
        response = post_chat_completion(httpd, request_body)
    self.assertEqual(200, response.status)
    pending = list((spool_dir / "pending").glob("*.json"))
    self.assertEqual(1, len(pending))
    record = json.loads(pending[0].read_text(encoding="utf-8"))
    self.assertEqual(request_body, record["capture"]["raw_request"])
    self.assertIn("choices", record["capture"]["raw_response"])
```

Reuse or extract local test helpers for server startup and POST only if it reduces repeated setup without changing production behavior.

Also add the fallback-filesystem-failure behavior before production implementation:

```python
def test_capture_and_spool_failure_still_returns_200_and_logs_critical(self):
    with patch.object(ProxyStore, "save_capture", side_effect=sqlite3.OperationalError("database is locked")), \
         patch.object(CaptureSpool, "persist_capture", side_effect=OSError("disk unavailable")), \
         self.assertLogs("alpha_proxy.server", level="CRITICAL") as logs:
        response = post_chat_completion(httpd, request_body)
    self.assertEqual(200, response.status)
    self.assertTrue(any("disk unavailable" in line for line in logs.output))
```

- [ ] **Step 2: Run both fallback tests and verify RED**

Run the exact new test:

```bash
.venv/bin/python -m unittest \
  tests.test_proxy_server.AlphaProxyServerTest.test_capture_save_failure_spools_full_payload_and_returns_200 \
  tests.test_proxy_server.AlphaProxyServerTest.test_capture_and_spool_failure_still_returns_200_and_logs_critical -v
```

Expected: FAIL because the server logs the error but creates no pending spool file.

- [ ] **Step 3: Implement server fallback persistence**

Import `CaptureSpool`. In the existing primary capture exception block, keep the current `ERROR`, then attempt the fallback:

```python
except Exception as exc:
    log.error("failed to save capture: %s", exc, exc_info=True)
    try:
        spooled = CaptureSpool(db_path=cfg.db_path, spool_dir=cfg.capture_spool_dir).persist_capture(
            parsed=parsed,
            raw_request=body,
            raw_response=response_payload,
            endpoint=request_path.rstrip("/"),
            mode=cfg.mode,
            upstream_model=upstream_model,
            latency_ms=latency_ms,
            response_error=error,
            capture_error=exc,
        )
        log.warning("capture persisted to fallback spool id=%s path=%s", spooled.spool_id, spooled.path)
    except Exception as spool_exc:
        log.critical(
            "failed to persist capture to fallback spool after database error: db_error=%s spool_error=%s",
            exc,
            spool_exc,
            exc_info=True,
        )
```

Do not change the response status or skip the existing HTTP audit attempt.

- [ ] **Step 4: Run both fallback tests and verify GREEN**

Run the same two-test command again. Expected: PASS, both responses have status 200, the database-only failure produces one complete pending record, and the double failure emits `CRITICAL`.

- [ ] **Step 5: Run the complete server module**

```bash
.venv/bin/python -m unittest tests.test_proxy_server -v
```

Expected: all server tests PASS.

- [ ] **Step 6: Commit server fallback behavior**

```bash
git add alpha_backtest_lab/proxy/server.py tests/test_proxy_server.py
git commit -m "fix: spool captures when database writes fail"
```

### Task 4: Add Safe Operator-Controlled Replay

**Files:**
- Create: `alpha_backtest_lab/proxy/spool_replay.py`
- Create: `scripts/replay_capture_spool.py`
- Create: `tests/test_capture_spool_replay.py`
- Modify: `tests/test_proxy_script.py`

- [ ] **Step 1: Write failing replay service tests**

Create records with the real `CaptureSpool`, then test a wished-for `replay_pending` API:

```python
def test_replay_pending_saves_original_timestamp_and_moves_confirmed_file(self):
    summary = replay_pending(db_path=str(db_path), spool_dir=str(spool_dir))
    self.assertEqual(ReplaySummary(attempted=1, replayed=1, failed=0, skipped=0, remaining=0), summary)
    self.assertEqual([], list((spool_dir / "pending").glob("*.json")))
    self.assertEqual(1, len(list((spool_dir / "replayed").glob("*.json"))))
    row = sqlite3.connect(db_path).execute(
        "SELECT created_at FROM proxy_llm_requests"
    ).fetchone()
    self.assertEqual(recorded_at, row[0])

def test_replay_pending_leaves_malformed_and_failed_files_pending(self):
    # One invalid JSON and one ProxyStore failure remain pending; summary.failed == 2.

def test_replay_limit_caps_attempted_files(self):
    # Create three valid pending records, replay with limit=2, then assert
    # attempted == 2, skipped == 1, failed == 0, and one remains.
```

- [ ] **Step 2: Run replay tests and verify RED**

```bash
.venv/bin/python -m unittest tests.test_capture_spool_replay -v
```

Expected: import failure because `spool_replay.py` does not exist.

- [ ] **Step 3: Implement replay orchestration**

Create:

```python
@dataclass(frozen=True)
class ReplaySummary:
    attempted: int
    replayed: int
    failed: int
    skipped: int
    remaining: int

def replay_pending(
    *, db_path: str, spool_dir: str | Path | None = None, limit: int | None = None,
    on_error: Callable[[Path, Exception], None] | None = None,
) -> ReplaySummary:
    ...
```

For each stable sorted pending path up to the attempted-file limit:

- Load and validate through `CaptureSpool.load`.
- Reconstruct `ParsedPrompt(**record["capture"]["parsed"])`.
- Call `ProxyStore.save_capture` with all stored fields and `created_at=record["recorded_at"]`.
- Close the store in `finally`.
- Only after `save_capture` returns successfully, call `mark_replayed`.
- Catch per-file errors, invoke `on_error`, leave the file pending, and continue.
- Compute `skipped` as the number of initially pending files not attempted because of `--limit`.
- Compute `remaining` from a fresh pending file listing; unlike `skipped`, it includes attempted files that failed.

- [ ] **Step 4: Run replay tests and verify GREEN**

```bash
.venv/bin/python -m unittest tests.test_capture_spool_replay -v
```

Expected: all replay service tests PASS.

- [ ] **Step 5: Write both failing replay CLI tests**

Add to `tests/test_proxy_script.py`:

```python
def test_replay_capture_spool_help_works_when_invoked_by_path(self):
    result = subprocess.run(
        [sys.executable, "scripts/replay_capture_spool.py", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    self.assertEqual(0, result.returncode, result.stderr)
    self.assertIn("Replay pending proxy capture spool records", result.stdout)
```

Also add a real subprocess partial-failure test before creating the CLI. It creates `<spool>/pending/bad.json` containing malformed JSON, invokes:

```python
result = subprocess.run(
    [
        sys.executable,
        "scripts/replay_capture_spool.py",
        "--db", str(db_path),
        "--spool-dir", str(spool_dir),
    ],
    capture_output=True,
    text=True,
    check=False,
)
self.assertEqual(1, result.returncode)
self.assertIn("failed=1", result.stdout)
self.assertTrue((spool_dir / "pending" / "bad.json").exists())
```

Run both exact tests. Expected: FAIL because the script does not exist.

- [ ] **Step 6: Implement the thin replay CLI**

Follow the existing `scripts/run_proxy.py` path bootstrap. Parse `--db`, `--spool-dir`, and positive `--limit`; use `ProxyConfig.from_env()` defaults. Print one stderr line per failed file without payload content and a final summary. Return `1` if `summary.failed > 0`, otherwise `0`.

- [ ] **Step 7: Run replay and script tests**

```bash
.venv/bin/python -m unittest tests.test_capture_spool_replay tests.test_proxy_script -v
```

Expected: all tests PASS.

- [ ] **Step 8: Commit replay support**

```bash
git add \
  alpha_backtest_lab/proxy/spool_replay.py \
  scripts/replay_capture_spool.py \
  tests/test_capture_spool_replay.py \
  tests/test_proxy_script.py
git commit -m "feat: replay pending capture spool records"
```

### Task 5: Document Operations and Verify the Complete Change

**Files:**
- Modify: `.gitignore`
- Modify: `README.md`

- [ ] **Step 1: Ignore capture spool payloads**

Add patterns covering the default and configured in-repository spool directories without ignoring source fixtures:

```gitignore
*.capture_spool/
capture_spool/
```

- [ ] **Step 2: Document degraded FTS and recovery operations**

Update the database/operations sections of `README.md` to state:

- `prompts` is authoritative; `prompts_fts` is no longer updated on the request path.
- `ALPHA_PROXY_CAPTURE_SPOOL_DIR` overrides the default `<db>.capture_spool` directory.
- A warning containing `fallback spool` means the response returned 200 but primary capture must be replayed.
- Example dry operational sequence: inspect pending count, stop or confirm healthy write contention, run `python scripts/replay_capture_spool.py --db ...`, verify exit status and replay summary.
- Replayed files are retained under `replayed/`; no command in this change deletes them.
- Spool files contain sensitive complete prompts and responses and must not be copied into Git.

- [ ] **Step 3: Run focused regression tests**

```bash
.venv/bin/python -m unittest \
  tests.test_proxy_store \
  tests.test_capture_spool \
  tests.test_proxy_server \
  tests.test_capture_spool_replay \
  tests.test_proxy_script -v
```

Expected: all focused tests PASS with zero failures/errors.

- [ ] **Step 4: Run the full test suite**

```bash
.venv/bin/python -m unittest discover -s tests -v
```

Expected: the complete suite PASS with zero failures/errors.

- [ ] **Step 5: Run source and diff verification**

```bash
.venv/bin/python -m compileall -q alpha_backtest_lab scripts
git diff --check
git status --short
```

Expected: compilation and diff checks exit 0; status shows only the intended README and `.gitignore` changes before their commit.

- [ ] **Step 6: Commit documentation**

```bash
git add .gitignore README.md
git commit -m "docs: document capture spool recovery"
```

- [ ] **Step 7: Verify branch history and final cleanliness**

```bash
git status --short
git log --oneline --decorate -8
```

Expected: clean worktree; separate design, store, spool, server fallback, replay, and documentation commits on `fix/capture-spool-fts-lock`.
