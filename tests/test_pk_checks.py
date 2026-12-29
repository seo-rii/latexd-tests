from __future__ import annotations

import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import run_pk_checks as checks  # noqa: E402


class BrowserPkChecks(unittest.TestCase):
    def test_counts_and_distinct_resolutions(self):
        for installed, files, glyphs in ((False, 4, 16), (True, 36, 4058)):
            jobs = checks.cases(installed)
            self.assertEqual(len({(name, dpi) for name, dpi, _ in jobs}), files)
            self.assertEqual(sum(count for _, _, count in jobs), glyphs)

    def compare(self, *, source=b"gf", reference=b"pk", count="4", fail="", timeout=False):
        called = []

        def invoke(command, cwd, limit):
            self.assertEqual(limit, 10)
            self.assertEqual((cwd / "pkprobe.mf").read_text(encoding="ascii"), checks.PROBE)
            called.append(command[0])
            if timeout:
                raise subprocess.TimeoutExpired(command, limit)
            if command[0] == fail:
                raise RuntimeError("failed")
            if command[0] == "mf":
                self.assertIn("mag:=720/600", command[-1])
                (cwd / "pkprobe.720gf").write_bytes(source)
            elif command[0] == "gftopk":
                self.assertEqual(command[1:], ["pkprobe.720gf", "pkprobe.720pk"])
                (cwd / "pkprobe.720pk").write_bytes(reference)
            else:
                self.assertEqual(command[1:], ["pkprobe.720gf", "pkprobe.720pk"])
            return count

        with tempfile.TemporaryDirectory() as temp, patch.object(checks, "run", invoke):
            checks.check(Path("pkcheck"), Path(temp), "pkprobe", 720, 4, 10)
        return called

    def test_uses_fresh_outputs_and_checks_every_glyph(self):
        self.assertEqual(self.compare(), ["mf", "gftopk", "pkcheck"])
        for problem in ({"source": b""}, {"reference": b""}, {"count": "3"},
                        {"count": "5"}, {"count": ""}, {"fail": "pkcheck"}):
            with self.subTest(problem=problem), self.assertRaises(RuntimeError):
                self.compare(**problem)

    def test_exit_status_and_timeout_are_failures(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            self.compare(timeout=True)
        with (
            patch.object(checks.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, b"4")),
            self.assertRaisesRegex(RuntimeError, "exited with 1"),
        ):
            checks.run(["pkcheck"], Path.cwd(), 1)

    def test_one_failed_resolution_fails_the_run(self):
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(sys, "argv", ["check", "--pkcheck", sys.executable]),
            patch.object(checks, "check", side_effect=[None, OSError("missing"), None, None]),
            redirect_stdout(out), redirect_stderr(err),
        ):
            self.assertEqual(checks.main(), 1)
        self.assertIn("3/4 fonts matched, 12 glyphs", out.getvalue())
        self.assertIn("600 dpi", err.getvalue())
