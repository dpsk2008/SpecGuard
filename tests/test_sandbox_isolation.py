"""Tests for T2.2 Docker sandbox isolation (skipped when docker is unavailable)."""

import os
import shutil
import unittest
from unittest.mock import patch

from specguard.sandbox import DockerSandboxRunner


@unittest.skipUnless(shutil.which("docker") is not None, "docker binary not installed")
class TestDockerSandboxIsolation(unittest.TestCase):
    def test_blocks_env_network_write_and_root_listing(self) -> None:
        mod = (
            "import os, socket\n"
            "def probe() -> dict:\n"
            "    res = {'env': os.environ.get('FAKE_SECRET')}\n"
            "    try:\n"
            "        s = socket.create_connection(('1.1.1.1', 53), timeout=1)\n"
            "        s.close()\n"
            "        res['net'] = 'OPEN'\n"
            "    except Exception as e:\n"
            "        res['net'] = type(e).__name__\n"
            "    try:\n"
            "        with open('/work/pwn.txt', 'w') as f:\n"
            "            f.write('x')\n"
            "        res['write'] = 'WRITABLE'\n"
            "    except Exception as e:\n"
            "        res['write'] = type(e).__name__\n"
            "    try:\n"
            "        os.listdir('/root')\n"
            "        res['root'] = 'READABLE'\n"
            "    except Exception as e:\n"
            "        res['root'] = type(e).__name__\n"
            "    return res\n"
        )
        runner = DockerSandboxRunner(per_call_timeout_s=3)
        with patch.dict(os.environ, {"FAKE_SECRET": "top_secret"}):
            out = runner.evaluate_one(mod, "probe", {})
        self.assertTrue(out.ok)
        assert out.return_repr is not None
        self.assertIn("'env': None", out.return_repr)
        self.assertNotIn("OPEN", out.return_repr)
        self.assertNotIn("WRITABLE", out.return_repr)
        self.assertNotIn("READABLE", out.return_repr)


if __name__ == "__main__":
    unittest.main()
