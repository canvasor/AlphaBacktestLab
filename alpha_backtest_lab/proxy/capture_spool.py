from __future__ import annotations

import json
import os
import tempfile
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .prompt_parser import ParsedPrompt


SPOOL_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class SpoolWriteResult:
    spool_id: str
    path: Path


class CaptureSpool:
    def __init__(
        self,
        *,
        db_path: str | Path,
        spool_dir: str | Path | None = None,
    ) -> None:
        self.root_dir = Path(spool_dir) if spool_dir is not None else Path(f"{db_path}.capture_spool")
        self.pending_dir = self.root_dir / "pending"
        self.replayed_dir = self.root_dir / "replayed"

    def persist_capture(
        self,
        *,
        parsed: ParsedPrompt,
        raw_request: dict[str, Any],
        raw_response: Any,
        endpoint: str,
        mode: str,
        upstream_model: str | None,
        latency_ms: int | None,
        response_error: str | None,
        capture_error: BaseException,
    ) -> SpoolWriteResult:
        self._ensure_directories()
        spool_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc)
        recorded_at = now.isoformat(timespec="microseconds")
        record = {
            "schema_version": SPOOL_SCHEMA_VERSION,
            "spool_id": spool_id,
            "recorded_at": recorded_at,
            "capture_error": str(capture_error),
            "capture": {
                "parsed": asdict(parsed),
                "raw_request": raw_request,
                "raw_response": raw_response,
                "endpoint": endpoint,
                "mode": mode,
                "upstream_model": upstream_model,
                "latency_ms": latency_ms,
                "response_error": response_error,
            },
        }
        filename = f"{now.strftime('%Y%m%dT%H%M%S%fZ')}_{spool_id}.json"
        final_path = self.pending_dir / filename
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{spool_id}.",
            suffix=".tmp",
            dir=self.pending_dir,
        )
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                os.fchmod(handle.fileno(), 0o600)
                json.dump(record, handle, ensure_ascii=False, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, final_path)
            _fsync_directory(self.pending_dir)
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise
        return SpoolWriteResult(spool_id=spool_id, path=final_path)

    def load(self, path: Path) -> dict[str, Any]:
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            raise ValueError("spool record must be a JSON object")
        if record.get("schema_version") != SPOOL_SCHEMA_VERSION:
            raise ValueError(f"unsupported spool schema_version: {record.get('schema_version')!r}")
        if not isinstance(record.get("spool_id"), str) or not record["spool_id"]:
            raise ValueError("spool record requires spool_id")
        if not isinstance(record.get("recorded_at"), str) or not record["recorded_at"]:
            raise ValueError("spool record requires recorded_at")
        if not isinstance(record.get("capture"), dict):
            raise ValueError("spool record requires capture object")
        return record

    def pending_files(self) -> list[Path]:
        self._ensure_directories()
        return sorted(self.pending_dir.glob("*.json"))

    def mark_replayed(self, path: Path) -> Path:
        self._ensure_directories()
        destination = self.replayed_dir / path.name
        if destination.exists():
            raise FileExistsError(f"replayed spool record already exists: {destination}")
        os.replace(path, destination)
        _fsync_directory(self.replayed_dir)
        _fsync_directory(self.pending_dir)
        return destination

    def _ensure_directories(self) -> None:
        for directory in (self.root_dir, self.pending_dir, self.replayed_dir):
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            directory.chmod(0o700)


def _fsync_directory(path: Path) -> None:
    flags = os.O_RDONLY
    if hasattr(os, "O_DIRECTORY"):
        flags |= os.O_DIRECTORY
    fd = os.open(path, flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
