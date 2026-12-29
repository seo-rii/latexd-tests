from __future__ import annotations

import io
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import run_luatex_checks as checks  # noqa: E402
from pdf_diff import GrayscaleRaster  # noqa: E402


INK = GrayscaleRaster(4, 1, b"\x00\xff\xff\xff")
BLANK = GrayscaleRaster(4, 1, b"\xff" * 4)
SHIFTED = GrayscaleRaster(4, 1, b"\xff\xff\xff\x00")


class LuaTeXChecks(unittest.TestCase):
    def compare(self, *, case_name="state", exit_side="", writes=b"Total 11\nTotal 34\n",
                log=b"LUA-CHECK[11] [0]\nLUA-CHECK[34]", pdf=b"page",
                text=b"Total 11\n\fTotal 34\n\f", reference=(INK, INK), engine=(INK, INK)):
        commands = {}
        case = next(case for case in checks.CASES if case.name == case_name)

        def call(command, directory, timeout):
            side = directory.name
            commands[side] = command
            self.assertTrue((directory / command[-1]).is_file())
            for name, data in (("result.txt", writes), ("check.log", log), ("check.pdf", pdf)):
                if data is not None:
                    (directory / name).write_bytes(data)
            return (1 if side == exit_side else 0), 0, b""

        stderr = io.StringIO()
        with (
            patch.object(sys, "argv", ["check", "--texrun", sys.executable, "--luatex", sys.executable]),
            patch.object(checks, "CASES", (case,)),
            patch.object(checks, "call", call),
            patch.object(checks, "pictures", side_effect=[reference, engine]),
            patch.object(checks, "decode", return_value=text),
            redirect_stdout(io.StringIO()), redirect_stderr(stderr),
        ):
            status = checks.main()
        self.assertIn("-ini", commands["reference"])
        self.assertEqual(commands["engine"][1:4], ["--program", "luatex", "--ini"])
        return status, stderr.getvalue()

    def test_two_matching_pages(self):
        self.assertEqual(self.compare(), (0, ""))

    def test_callbacks_must_run_in_order_and_finish_the_job(self):
        markers = [
            "start 1", "finish 1 true", "stop 1",
            "start 2", "finish 2 true", "stop 2", "done 2",
        ]
        wrong_mode = markers.copy()
        wrong_mode[1] = "finish 1 false"
        for events in (markers, markers[:-1], sorted(markers), markers + ["done 2"], wrong_mode):
            with self.subTest(events=events):
                status, errors = self.compare(
                    case_name="callbacks", writes=b"Page 1\nPage 2\n", text=b"Page 1\fPage 2\f",
                    log="\n".join(f"LUA-CHECK[{event}]" for event in events).encode(),
                )
                self.assertEqual(status, 0 if events == markers else 1)
                if status:
                    self.assertIn("expected log markers", errors)

    def test_nonzero_status_fails_even_with_outputs(self):
        for side in ("reference", "engine"):
            with self.subTest(side=side):
                status, errors = self.compare(exit_side=side)
                self.assertEqual(status, 1)
                self.assertIn(f"({side}): exit 1", errors)

    def test_shared_missing_or_wrong_outputs_fail(self):
        for problem in (
            {"writes": None}, {"writes": b"Total 11\nTotal 35\n"},
            {"log": b"LUA-CHECK[11]"}, {"log": b"LUA-CHECK[11]LUA-CHECK[34]"},
            {"pdf": None}, {"pdf": b""},
            {"text": b"Total 34\fTotal 11\f"}, {"text": b""},
        ):
            with self.subTest(problem=problem):
                status, errors = self.compare(**problem)
                self.assertEqual(status, 1)
                self.assertIn("(reference)", errors)
                self.assertIn("(engine)", errors)

    def test_lost_or_blank_second_page_fails_even_when_shared(self):
        for pages in ((INK,), (INK, BLANK)):
            with self.subTest(pages=pages):
                self.assertEqual(self.compare(reference=pages, engine=pages)[0], 1)

    def test_different_size_or_ink_on_second_page_fails(self):
        for page in (GrayscaleRaster(2, 2, INK.pixels), SHIFTED):
            with self.subTest(page=page):
                status, errors = self.compare(engine=(INK, page))
                self.assertEqual(status, 1)
                self.assertIn("page 2", errors)

    def test_function_log_must_preserve_unicode_and_exclude_terminal_only_text(self):
        expected = "LUA-CHECK[함수 27]\n".encode()
        for log, status in [(expected, 0), (expected + b"LUA-CHECK[terminal only]", 1),
                            (b"LUA-CHECK[?? 27]", 1)]:
            result, error = self.compare(
                case_name="functions", log=log, writes=b"Counter 27\n",
                text=b"Counter 27\n\f", reference=(INK,), engine=(INK,),
            )
            self.assertEqual(result, status, error)
