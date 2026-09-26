# Project Agent Instructions

- Session continuity: read `docs/session-handoff.md` before resuming Vergex research. It records the current scope, completed runs, frozen contracts, artifact paths, and next steps. Keep it current when work or job status changes; do not restart completed jobs based on older handoffs.

- Any task expected to run longer than 10 minutes must be launched as a logout-safe background job, never as a foreground command tied to the current shell.
- A background job must expose a stable job name, PID, status command, and log path before it is left running.
- Verify the process is still running after launch. For LLM backtests, also verify that the cache or progress log is advancing and that the report path is explicit.
- Prefer the repository job controller when available. For Vergex LLM backtests, use `scripts/run_vergex_llm_job.py start`, then use its `status` and `stop` commands.
- Do not treat an interrupted SSH session or shell tool call as evidence that a detached job stopped; check its recorded PID and status first.
- Long database jobs must use bounded, read-only/keyset iteration and must not load the full SQLite dataset into memory.
