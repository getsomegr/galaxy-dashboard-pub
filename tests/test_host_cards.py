"""Run the Galaxy host-card rendering regression tests with node:test."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
TEST_JS = Path(__file__).resolve().parent / "host_cards.test.js"


class HostCardsNodeTests(unittest.TestCase):
    def test_node_host_cards_suite(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        proc = subprocess.run(
            [node, "--test", str(TEST_JS)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            proc.stdout + "\n" + proc.stderr,
        )
        self.assertIn("fail 0", proc.stdout)


if __name__ == "__main__":
    unittest.main()
