from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from alpha_backtest_lab.vergex.version_manifest import (
    build_vergex_version_manifest,
    verify_version_manifest,
)
from tests.test_capture_source import SCHEMA, insert_request


class VergexVersionManifestTest(unittest.TestCase):
    def test_freezes_boundaries_and_excludes_tiny_versions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capture.sqlite"
            connection = sqlite3.connect(path)
            connection.executescript(SCHEMA)
            insert_request(connection, 1, "2026-01-01T00:00:00+00:00", system_prompt="main")
            insert_request(connection, 2, "2026-01-01T01:00:00+00:00", system_prompt="probe")
            insert_request(connection, 3, "2026-01-02T00:00:00+00:00", system_prompt="main")
            connection.commit()
            connection.close()

            manifest = build_vergex_version_manifest(
                path,
                agents=("ai500",),
                batch_size=1,
                minimum_code_requests=2,
            )

            agent = manifest["agents"]["ai500"]
            self.assertEqual(2, len(agent["versions"]))
            self.assertEqual(1, len(agent["normalized_code_system_prompt_sha256"]))
            selected = agent["normalized_code_system_prompt_sha256"][0]
            self.assertEqual(1, agent["versions"][selected]["first_request_id"])
            self.assertEqual(3, agent["versions"][selected]["last_request_id"])
            self.assertEqual(64, len(manifest["manifest_sha256"]))
            verify_version_manifest(manifest)
            manifest["agents"]["ai500"]["coverage"]["request_count"] = 4
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                verify_version_manifest(manifest)


if __name__ == "__main__":
    unittest.main()
