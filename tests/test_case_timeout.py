from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from run_suite import stop_case  # noqa: E402


class CaseTimeoutTests(unittest.TestCase):
    def test_stops_a_real_isolated_child(self) -> None:
        with subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(20)"],
            start_new_session=True,
        ) as process:
            try:
                with self.assertRaises(subprocess.TimeoutExpired):
                    process.wait(timeout=0.1)
                self.assertNotEqual(stop_case(process), 0)
                self.assertIsNotNone(process.poll())
            finally:
                if process.poll() is None:
                    process.kill()

    def test_windows_terminates_only_the_case_tree(self) -> None:
        process = Mock(pid=321)
        process.poll.return_value = None
        with (
            patch.object(sys, "platform", "win32"),
            patch.dict(os.environ, {"SystemRoot": "Windows"}),
            patch("subprocess.run") as run,
        ):
            stop_case(process)
            command = run.call_args.args[0]
            self.assertEqual(Path(command[0]).name, "taskkill.exe")
            self.assertEqual(command[1:], ["/PID", "321", "/T", "/F"])
            process.kill.assert_not_called()
            process.wait.assert_called_once()

    def test_windows_reaps_cargo_if_tree_termination_is_unavailable(self) -> None:
        process = Mock(pid=321)
        process.poll.return_value = None
        with (
            patch.object(sys, "platform", "win32"),
            patch.dict(os.environ, {"SystemRoot": "Windows"}),
            patch("subprocess.run", side_effect=FileNotFoundError),
        ):
            stop_case(process)
            process.kill.assert_called_once()
            process.wait.assert_called_once()

    def test_skips_a_case_that_already_exited(self) -> None:
        process = Mock(pid=321, returncode=0)
        process.poll.return_value = 0
        with patch("subprocess.run") as run, patch("os.killpg", create=True) as killpg:
            self.assertEqual(stop_case(process), 0)
            run.assert_not_called()
            killpg.assert_not_called()
