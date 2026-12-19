"""Tests for T2.1 environment scrubbing in local sandbox."""

import os
import unittest
from unittest.mock import patch

from specguard.sandbox import SandboxRunner


class TestSandboxEnv(unittest.TestCase):
    def test_worker_cannot_read_parent_secrets(self) -> None:
        mod = (
            "import os\n"
            "def read_secret() -> object:\n"
            "    return os.environ.get('FAKE_SECRET')\n"
        )
        runner = SandboxRunner(per_call_timeout_s=2)
        with patch.dict(os.environ, {"FAKE_SECRET": "x"}):
            out = runner.evaluate_one(mod, "read_secret", {})
        self.assertTrue(out.ok)
        self.assertEqual(out.return_repr, "None")


if __name__ == "__main__":
    unittest.main()
