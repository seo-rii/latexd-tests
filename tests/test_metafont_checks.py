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

import run_metafont_checks as checks  # noqa: E402


class BrowserMetafontChecks(unittest.TestCase):
    def compare(self, *, generated=b"tfm", reference=b"tfm", gf=b"gf", pk=b"pk", count="4", fail=""):
        calls = []

        def invoke(command, root, timeout):
            self.assertEqual(timeout, 7)
            self.assertEqual((root / "probe.mf").read_text(encoding="ascii"), checks.PROGRAMS["mixed"][1])
            calls.append(command[0])
            if command[0] == fail:
                raise subprocess.TimeoutExpired(command, timeout)
            if command[0] == "node":
                self.assertEqual(command[1:], ["--experimental-strip-types", "driver.mts",
                                               "probe.mf", "720", "browser"])
                self.assertEqual([path.name for path in root.iterdir()], ["probe.mf"])
                (root / "browser.tfm").write_bytes(generated)
                (root / "browser.720pk").write_bytes(pk)
            elif command[0] == "mf":
                self.assertIn("mag:=720/600", command[-1])
                self.assertIn("input probe.mf", command[-1])
                (root / "probe.tfm").write_bytes(reference)
                (root / "probe.720gf").write_bytes(gf)
            else:
                self.assertEqual(command, ["pkcheck", "probe.720gf", "browser.720pk"])
            return count

        with tempfile.TemporaryDirectory() as root, patch.object(checks, "run", invoke):
            checks.check(Path("driver.mts"), Path("pkcheck"), Path(root), "mixed", 720, 7)
        return calls

    def test_same_source_independent_compilers_and_decoded_pixels(self):
        self.assertEqual(self.compare(), ["node", "mf", "pkcheck"])
        self.assertEqual(checks.RESOLUTIONS, (300, 600, 720, 1200))
        self.assertEqual(sum(count for count, _ in checks.PROGRAMS.values()), 174)
        self.assertEqual(checks.PROGRAMS["macros"][0], 2)
        self.assertIn("vardef padded(expr a)", checks.PROGRAMS["macros"][1])
        self.assertIn("def stripe(expr p)(expr breadth)", checks.PROGRAMS["macros"][1])
        self.assertEqual(checks.PROGRAMS["smooth"][0], 4)
        self.assertEqual(checks.PROGRAMS["tension"][0], 4)
        self.assertIn("tension 1 and 2", checks.PROGRAMS["tension"][1])
        self.assertEqual(checks.PROGRAMS["parameters"][0], 2)
        for spec in ("suffix $", "suffix a,b", "text edge", "vardef offsetpoint", "install(4)"):
            self.assertIn(spec, checks.PROGRAMS["parameters"][1])
        self.assertEqual(checks.PROGRAMS["directions"][0], 4)
        for spec in ("{dir 90}", "{curl 0}", "{up}", "{1,0}"):
            self.assertIn(spec, checks.PROGRAMS["directions"][1])
        self.assertEqual(checks.PROGRAMS["slopes"][0], 128)

    def test_tfm_byte_difference_missing_bytes_and_empty_outputs(self):
        for value in (b"tFm", b"t", b"tfm!"):
            offset = 3 if value == b"tfm!" else 1
            with self.subTest(value=value), self.assertRaisesRegex(RuntimeError, f"byte {offset}"):
                self.compare(generated=value)
        for problem in ({"generated": b"", "reference": b""}, {"gf": b""}, {"pk": b""},
                        {"count": "3"}, {"count": "5"}, {"count": ""}):
            with self.subTest(problem=problem), self.assertRaises(RuntimeError):
                self.compare(**problem)

    def test_every_subprocess_obeys_the_timeout(self):
        for command in ("node", "mf", "pkcheck"):
            with self.subTest(command=command), self.assertRaises(subprocess.TimeoutExpired):
                self.compare(fail=command)

    def test_continues_after_a_failure_and_exits_nonzero(self):
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as repo:
            driver = Path(repo) / checks.DRIVER
            driver.parent.mkdir(parents=True)
            driver.touch()
            with (
                patch.object(sys, "argv", ["check", "--latexd", repo, "--pkcheck", sys.executable]),
                patch.object(checks, "PROGRAMS", {"block": checks.PROGRAMS["block"]}),
                patch.object(checks, "check", side_effect=[None, OSError("missing"), None, None]),
                redirect_stdout(out), redirect_stderr(err),
            ):
                self.assertEqual(checks.main(), 1)
        self.assertIn("3/4 fonts matched TFM bytes and decoded PK, 3 glyphs", out.getvalue())
        self.assertIn("block at 600 dpi", err.getvalue())
