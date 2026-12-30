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

    def test_registers_verify_scaled_metrics_before_local_and_global_values(self):
        writes = b"Local 12, 5.0pt\nGlobal 13, 4.0pt\n"
        text = writes.replace(b"\n", b"\n\f")
        metrics = b"LUA-CHECK[metrics 786432 589825 537394 786434]\n"
        registers = b"LUA-CHECK[12,327680]\nLUA-CHECK[13,262144]\n"
        for marker, expected in ((metrics, 0), (b"", 1), (metrics.replace(b"589825", b"589824"), 1)):
            status, error = self.compare(case_name="registers", writes=writes, text=text, log=marker + registers)
            self.assertEqual(status, expected, error)

    def test_scanners_check_argument_order_and_named_register_scope(self):
        argv = ["check", "--scanners", "--texrun", sys.executable, "--luatex", sys.executable]
        expected = b"LUA-CHECK[pushed 37X]\nLUA-CHECK[false,true,Score,7]\nLUA-CHECK[35,196608]\nLUA-CHECK[35,131072]\n"
        for log in (
            expected, expected.replace(b"37X", b"73X"), expected.replace(b"false,true", b"false,false"),
            expected.replace(b"Score,7", b"Score,0"), expected.replace(b"35,131072", b"5,196608"),
        ):
            sides = []

            def call(command, directory, timeout):
                sides.append(directory.name)
                source = (directory / command[-1]).read_text(encoding="utf-8")
                self.assertIn(r"\luadef\readargs=27", source)
                self.assertIn(r"\readargs LaBeL{\word}+\factor", source)
                self.assertIn('token.scan_keyword("length")', source)
                self.assertIn('token.scan_keyword("label")', source)
                self.assertIn("token.scan_string()", source)
                self.assertIn('token.put_next(token.create("drop"))', source)
                self.assertIn('token.scan_token().csname=="relax"', source)
                self.assertIn("token.scan_int()", source)
                (directory / "check.log").write_bytes(log)
                (directory / "result.txt").write_bytes(b"Score 35, 3.0pt\n")
                (directory / "check.pdf").write_bytes(b"page")
                return 0, 0, b""

            stderr = io.StringIO()
            with (
                self.subTest(log=log),
                patch.object(sys, "argv", argv),
                patch.object(checks, "CASES", ()),
                patch.object(checks, "call", call),
                patch.object(checks, "pictures", return_value=[INK]),
                patch.object(checks, "decode", return_value=b"Score 35, 3.0pt\f"),
                redirect_stdout(io.StringIO()), redirect_stderr(stderr),
            ):
                self.assertEqual(checks.main(), int(log != expected), stderr.getvalue())
                self.assertEqual(sides, ["reference", "engine"])
                if log != expected:
                    self.assertIn("expected log markers", stderr.getvalue())

    def test_modules_are_local_to_each_engine_and_only_loaded_once(self):
        expected = b"LUA-CHECK[nested]\nLUA-CHECK[helper]\nLUA-CHECK[shared 21]\n"
        for log in (expected, b"LUA-CHECK[nested]\n" + expected, expected.replace(b"21", b"20")):
            sides = []

            def call(command, directory, timeout):
                sides.append(directory.name)
                source = (directory / command[-1]).read_text(encoding="utf-8")
                self.assertIn('require("helper")', source)
                self.assertIn('package.loaded["localpkg.nested"]', source)
                helper = directory / "helper.lua"
                nested = directory / "localpkg/nested.lua"
                self.assertIn('require("localpkg.nested")', helper.read_text(encoding="utf-8"))
                self.assertIn("value = 20", nested.read_text(encoding="utf-8"))
                (directory / "result.txt").write_bytes(b"Module 21\nModule 22\n")
                (directory / "check.log").write_bytes(log)
                (directory / "check.pdf").write_bytes(b"page")
                return 0, 0, b""

            stderr = io.StringIO()
            argv = ["check", "--modules", "--texrun", sys.executable, "--luatex", sys.executable]
            with (
                self.subTest(log=log),
                patch.object(sys, "argv", argv),
                patch.object(checks, "CASES", ()),
                patch.object(checks, "call", call),
                patch.object(checks, "pictures", return_value=[INK, INK]),
                patch.object(checks, "decode", return_value=b"Module 21\fModule 22\f"),
                redirect_stdout(io.StringIO()), redirect_stderr(stderr),
            ):
                status = checks.main()
                self.assertEqual(sides, ["reference", "engine"])
                self.assertEqual(status, 0 if log == expected else 1, stderr.getvalue())
                if status:
                    self.assertIn("expected log markers", stderr.getvalue())

    def plain(self, *, dump_status=0, fmt=b"format", restore_status=0, marker="global nil"):
        restored = []

        def call(command, directory, timeout):
            source = (directory / command[-1]).read_text(encoding="utf-8")
            side = directory.name
            path = directory / "plaincheck.fmt"
            if command[-1] == "plaincheck.tex":
                self.assertIn(r"\input plain", source)
                self.assertIn('callback.register("pre_dump"', source)
                self.assertIn("lua.setbytecode(7,f)", source)
                self.assertIn(r"\dump", source)
                self.assertIn("-ini" if side == "reference" else "--ini", command)
                if fmt is not None:
                    path.write_bytes(fmt)
                return dump_status, 0, b""

            self.assertEqual(command[-1], "check.tex")
            self.assertNotIn(r"\input plain", source)
            self.assertIn("assert(lua.getbytecode(7))", source)
            self.assertIn(r"factor*\the\storednumber", source)
            self.assertNotIn("-ini", command)
            self.assertNotIn("--ini", command)
            if side == "reference":
                self.assertIn("-fmt=./plaincheck.fmt", command)
            else:
                self.assertEqual(command[1:3], ["--fmt", "plaincheck.fmt"])
            self.assertEqual(path.read_bytes(), fmt)
            restored.append(side)
            (directory / "result.txt").write_bytes(b"Restored 36\n")
            (directory / "check.log").write_text(f"LUA-CHECK[{marker}]", encoding="ascii")
            (directory / "check.pdf").write_bytes(b"page")
            return restore_status, 0, b""

        argv = ["check", "--plain", "--texrun", sys.executable, "--luatex", sys.executable]
        stderr = io.StringIO()
        with (
            patch.object(sys, "argv", argv),
            patch.object(checks, "CASES", ()),
            patch.object(checks, "call", call),
            patch.object(checks, "pictures", return_value=[INK]),
            patch.object(checks, "decode", return_value=b"Restored 36\f"),
            redirect_stdout(io.StringIO()), redirect_stderr(stderr),
        ):
            status = checks.main()
        return status, restored, stderr.getvalue()

    def test_plain_reloads_each_engines_own_format(self):
        self.assertEqual(self.plain(), (0, ["reference", "engine"], ""))

    def test_plain_rejects_failed_or_missing_dump_before_restore(self):
        for problem in ({"dump_status": 1}, {"dump_status": None}, {"fmt": None}, {"fmt": b""}):
            with self.subTest(problem=problem):
                status, restored, errors = self.plain(**problem)
                self.assertEqual((status, restored), (1, []))
                self.assertIn("plaincheck", errors)

    def test_plain_rejects_failed_restore_and_persisted_lua_globals(self):
        for problem in ({"restore_status": 1}, {"marker": "global 9"}):
            with self.subTest(problem=problem):
                status, restored, errors = self.plain(**problem)
                self.assertEqual((status, restored), (1, ["reference", "engine"]))
                self.assertIn("(engine)", errors)

    def test_installed_format_requires_a_fresh_dump_and_resolved_plain_macros(self):
        argv = ["check", "--luatex-format", "--bare", "--texrun", sys.executable, "--luatex", sys.executable]
        for problem in ("", "missing", "empty", "partial", "marker"):
            restored = []

            def call(command, directory, timeout):
                side = directory.name
                fmt = directory / "luatex.fmt"
                if command[-1] == "luatex.ini":
                    # The installed input must be found through the program's own search.
                    self.assertFalse(list(directory.iterdir()))
                    if side == "reference":
                        self.assertIn("-ini", command)
                        self.assertIn("-progname=luatex", command)
                        self.assertNotIn("--lua-bare", command)
                        self.assertIn("-no-shell-escape", command)
                    else:
                        self.assertEqual(command[1:4], ["--program", "luatex", "--ini"])
                        self.assertIn("--lua-bare", command)
                    if problem != "missing":
                        fmt.write_bytes(b"" if problem == "empty" else side.encode())
                    if problem == "partial":
                        (directory / "luatex.log").write_bytes(b"! Lua error\n" + b"fonts\n" * 100)
                        return 1, 0, b""
                    return 0, 0, b""

                self.assertEqual(command[-1], "check.tex")
                self.assertNotIn("-ini", command)
                self.assertNotIn("--ini", command)
                if side == "reference":
                    self.assertIn("-fmt=./luatex.fmt", command)
                else:
                    self.assertEqual(command[1:3], ["--fmt", "luatex.fmt"])
                self.assertNotIn("--lua-bare", command)
                self.assertEqual(fmt.read_bytes(), side.encode())
                source = (directory / "check.tex").read_text(encoding="utf-8")
                self.assertIn(r"\newcount\answer", source)
                self.assertIn(r"\fmtname", source)
                self.assertNotIn(r"\input", source)
                restored.append(side)
                (directory / "result.txt").write_bytes(b"Format 42\n")
                marker = "unknown 42" if problem == "marker" else "plain 42"
                (directory / "check.log").write_text(f"LUA-CHECK[{marker}]", encoding="ascii")
                (directory / "check.pdf").write_bytes(b"page")
                return 0, 0, b""

            stderr = io.StringIO()
            with (
                self.subTest(problem=problem),
                patch.object(sys, "argv", argv),
                patch.object(checks, "CASES", ()),
                patch.object(checks, "call", call),
                patch.object(checks, "pictures", return_value=[INK]),
                patch.object(checks, "decode", return_value=b"Format 42\f"),
                redirect_stdout(io.StringIO()), redirect_stderr(stderr),
            ):
                status = checks.main()
                self.assertEqual(status, int(bool(problem)), stderr.getvalue())
                self.assertEqual(restored, ["reference", "engine"] if problem in ("", "marker") else [])
                if problem:
                    self.assertIn("luatex-format (engine)", stderr.getvalue())
                if problem == "partial":
                    self.assertIn("! Lua error", stderr.getvalue())

    def test_lualatex_format_reloads_each_local_kernel_in_a_fresh_process(self):
        argv = ["check", "--texrun", sys.executable, "--luatex", sys.executable,
                "--luahbtex", sys.executable, "--lualatex-format"]
        dump_issues = ("missing", "empty", "timeout", "error", "history", "no_l3", "no_dump", "pages", "pdf", "dvi")
        for issue in ("", *dump_issues, "wrong_kernel", "boot_exit", "boot_history", "boot_error",
                      "boot_date", "boot_answer", "boot_duplicate", "boot_pdf", "boot_no_log"):
            jobs = []
            restored = []

            def call(command, directory, timeout):
                self.assertEqual(timeout, 600)
                problem = issue if directory.name == "engine" else ""
                date = "2024-11-01" if problem == "wrong_kernel" else "2023-11-01"
                fmt = directory / "lualatex.fmt"
                if command[-1] == "boot.tex":
                    self.assertEqual(fmt.read_bytes(), directory.name.encode())
                    self.assertEqual((directory / "boot.tex").read_text(encoding="ascii"), checks.LUALATEX_BOOT)
                    if directory.name == "reference":
                        self.assertEqual(command[1:-1], ["--fmt=./lualatex.fmt", "--progname=lualatex",
                                                         "--no-shell-escape", "--interaction=nonstopmode",
                                                         "--halt-on-error"])
                    else:
                        self.assertEqual(command[1:-1], ["--fmt", "lualatex.fmt", "--epoch", checks.EPOCH, "--"])
                    restored.append(directory.name)
                    if problem == "boot_exit":
                        return 1, 0, b""
                    if problem == "boot_date":
                        date = "2022-01-01"
                    log = "Font Warning: defaults substituted\n"
                    log += f"input. LUA-CHECK[LaTeX {date[:7]}\n{date[7:]}]\nLUA-CHECK[answer 42])\n"
                    if problem == "boot_answer":
                        log = log.replace("42", "41")
                    if problem == "boot_error":
                        log += "! Lua error\n"
                    if problem == "boot_duplicate":
                        log += "LUA-CHECK[answer 42]\n"
                    if problem == "boot_pdf":
                        (directory / "boot.pdf").write_bytes(b"page")
                    if problem != "boot_no_log":
                        (directory / "boot.log").write_text(log + "No pages of output.", encoding="ascii")
                    return 0, 0, b"history 1\n" if problem == "boot_history" else b"history 0\n"

                jobs.append(directory.name)
                self.assertFalse(list(directory.iterdir()))
                self.assertEqual(command[-1], "lualatex.ini")
                if directory.name == "reference":
                    self.assertEqual(command[1:-1], ["--ini", "--progname=lualatex", "--no-shell-escape",
                                                     "--interaction=nonstopmode", "--halt-on-error"])
                else:
                    self.assertEqual(command[1:-1], ["--ini", "--program", "luatex", "--lua-bare",
                                                     "--epoch", checks.EPOCH, "--"])
                if problem == "timeout":
                    return None, timeout, b""
                if problem != "missing":
                    fmt.write_bytes(b"" if problem == "empty" else directory.name.encode())
                log = f"LaTeX2e <{date}>\nL3 programming layer\nBeginning to dump on file lualatex.fmt\n"
                if problem == "error":
                    log += "! Lua error\n"
                if problem == "no_l3":
                    log = log.replace("L3 programming layer", "")
                if problem == "no_dump":
                    log = log.replace("lualatex.fmt", "luatex.fmt")
                if problem != "pages":
                    log += "No pages of output." if directory.name == "engine" else "warning: no pages of output."
                (directory / "lualatex.log").write_text(log, encoding="ascii")
                if problem in ("pdf", "dvi"):
                    (directory / f"lualatex.{problem}").write_bytes(b"page")
                return 0, 0, b"history 1\n" if problem == "history" else b"history 0\n"

            errors = io.StringIO()
            with (
                self.subTest(issue=issue),
                patch.object(sys, "argv", argv),
                patch.object(checks, "CASES", ()),
                patch.object(checks, "call", call),
                patch.object(checks, "lualatex_article", return_value=INK) as article,
                patch.object(checks, "lualatex_twopage", return_value=(b"aux", [INK, INK])),
                redirect_stdout(io.StringIO()), redirect_stderr(errors),
            ):
                self.assertEqual(checks.main(), int(bool(issue)), errors.getvalue())
                self.assertEqual(jobs, ["reference", "engine"])
                self.assertEqual(restored, ["reference"] if issue in dump_issues else jobs)
                self.assertEqual(article.call_count, 2 if issue in ("", "wrong_kernel") else 1)
                if issue:
                    self.assertIn("lualatex-format", errors.getvalue())

    def test_opentype_requires_exact_embedded_design_and_unicode(self):
        heading = "name type encoding emb sub uni object ID\n---\n"
        row = "ABCDEF+LMRoman10-Regular CID Type 0C Identity-H yes yes yes 3 0\n"
        checks.check_opentype_fonts(heading + row)
        for bad in ("", row.replace("10-", "17-"), row.replace("CID Type 0C", "Type 1"),
                    row.replace("yes yes yes", "no yes yes"), row.replace("yes 3", "no 3"),
                    row + row.replace("10-", "17-")):
            with self.subTest(row=bad), self.assertRaises(RuntimeError):
                checks.check_opentype_fonts(heading + bad)

    def test_lualatex_article_checks_the_rendered_page_and_its_footer(self):
        argv = ["check", "--texrun", sys.executable, "--luatex", sys.executable,
                "--luahbtex", sys.executable, "--lualatex-format"]
        for issue in ("", "exit", "history", "error", "marker", "missing", "empty", "blank", "extra",
                      "body", "footer", "size", "ink"):
            jobs = {}

            def boot(init, restore, directory, timeout, *, engine):
                directory.mkdir()
                jobs[directory] = restore
                return "2023-11-01"

            def call(command, directory, timeout):
                self.assertEqual(command, [*jobs.pop(directory), "article.tex"])
                source = (directory / "article.tex").read_text(encoding="ascii")
                self.assertIn(r"\documentclass{article}", source)
                self.assertIn(r"Answer \directlua{tex.sprint(6*7)}.", source)
                log = "Font Warning: using OT1\nLUA-CHECK[article 42]\n"
                if issue == "error":
                    log += "! Lua error\n"
                if issue == "marker":
                    log = log.replace("42", "41")
                (directory / "article.log").write_text(log, encoding="ascii")
                if issue != "missing":
                    (directory / "article.pdf").write_bytes(b"" if issue == "empty" else b"page")
                return int(issue == "exit"), 0, b"history 1\n" if issue == "history" else b"history 0\n"

            def pictures(pdf, prefix):
                self.assertEqual(pdf.name, "article.pdf")
                if issue == "blank":
                    return [BLANK]
                if issue == "extra":
                    return [INK, INK]
                if pdf.parent.name == "engine":
                    if issue == "size":
                        return [GrayscaleRaster(2, 2, INK.pixels)]
                    if issue == "ink":
                        return [SHIFTED]
                return [INK]

            text = b"Hello, LuaLaTeX! Answer 42.\n\n1\n\f"
            if issue == "body":
                text = text.replace(b"42", b"41")
            if issue == "footer":
                text = text.replace(b"1", b"")
            errors = io.StringIO()
            with (
                self.subTest(issue=issue),
                patch.object(sys, "argv", argv),
                patch.object(checks, "CASES", ()),
                patch.object(checks, "lualatex_format", boot),
                patch.object(checks, "lualatex_twopage", return_value=(b"aux", [INK, INK])),
                patch.object(checks, "call", call),
                patch.object(checks, "pictures", pictures),
                patch.object(checks, "decode", return_value=text),
                redirect_stdout(io.StringIO()), redirect_stderr(errors),
            ):
                self.assertEqual(checks.main(), int(bool(issue)), errors.getvalue())
                self.assertFalse(jobs)
                if issue in ("size", "ink"):
                    self.assertIn("article page size or ink differs", errors.getvalue())
                elif issue:
                    self.assertIn("lualatex-format (engine)", errors.getvalue())

    def test_lualatex_two_pass_article_requires_local_lua_state_and_resolved_references(self):
        argv = ["check", "--texrun", sys.executable, "--luatex", sys.executable,
                "--luahbtex", sys.executable, "--lualatex-format"]
        for issue in ("", "history1", "history2", "error1", "error2", "empty1", "empty2", "missing",
                      "undefined", "no_pdf", "no_log", "aux", "first", "second", "reference",
                      "formula", "footer", "blank", "lost", "ink1", "ink2"):
            commands = {}
            passes = {}

            def boot(init, restore, directory, timeout, *, engine):
                directory.mkdir()
                commands[directory] = restore
                passes[directory.name] = 0
                return "2023-11-01"

            def call(command, directory, timeout):
                self.assertEqual(command, [*commands[directory], "twopage.tex"])
                self.assertIn(r"\pageref{sec:test}", (directory / "twopage.tex").read_text(encoding="ascii"))
                self.assertIn("return 40+count", (directory / "localmod.lua").read_text(encoding="ascii"))
                passes[directory.name] += 1
                number = passes[directory.name]
                problem = issue if directory.name == "engine" else ""
                aux = directory / "twopage.aux"
                if number == 1:
                    self.assertFalse(aux.exists())
                    aux.write_bytes(directory.name.encode())
                else:
                    self.assertEqual(aux.read_bytes(), directory.name.encode())
                    aux.write_bytes(b"final\r\n" if problem == "aux" else b"final\n")
                if problem == f"empty{number}":
                    aux.write_bytes(b"")
                if number == 2 and problem == "missing":
                    aux.unlink()
                log = "Output written on twopage.pdf (2 pages).\n"
                if number == 1 or problem == "undefined":
                    log += "LaTeX Warning: There were undefined references.\n"
                if problem == f"error{number}":
                    log += "! Lua error\n"
                if number == 1 or problem != "no_log":
                    (directory / "twopage.log").write_text(log, encoding="ascii")
                if number == 1 or problem != "no_pdf":
                    (directory / "twopage.pdf").write_bytes(b"pages")
                return 0, 0, b"history 1\n" if problem == f"history{number}" else b"history 0\n"

            def pictures(pdf, output):
                self.assertEqual(output.name, "twopage-pages")
                if issue == "blank":
                    return [INK, BLANK]
                if issue == "lost":
                    return [INK]
                if issue in ("ink1", "ink2") and pdf.parent.name == "engine":
                    return [SHIFTED, INK] if issue == "ink1" else [INK, SHIFTED]
                return [INK, INK]

            text = (b"1\nSecond pass\nA local module returns 41. The equation is x2 + y 2 = z 2 .\n\n1\n\f"
                    b"2\nReferences\nSee Section 1 on page 1. The module now returns 42.\n\n2\n\f")
            changes = {"first": (b"41", b"42"), "second": (b"42", b"41"), "reference": (b"page 1", b"page 2"),
                       "formula": (b"x2", b"x3"), "footer": (b"2\n\f", b"1\n\f")}
            if issue in changes:
                text = text.replace(*changes[issue])
            errors = io.StringIO()
            with (
                self.subTest(issue=issue),
                patch.object(sys, "argv", argv),
                patch.object(checks, "CASES", ()),
                patch.object(checks, "lualatex_format", boot),
                patch.object(checks, "lualatex_article", return_value=INK),
                patch.object(checks, "call", call),
                patch.object(checks, "pictures", pictures),
                patch.object(checks, "decode", return_value=text),
                redirect_stdout(io.StringIO()), redirect_stderr(errors),
            ):
                self.assertEqual(checks.main(), int(bool(issue)), errors.getvalue())
                self.assertEqual(passes["reference"], 2)
                self.assertEqual(passes["engine"], 1 if issue in ("history1", "error1", "empty1") else 2)
                if issue == "aux":
                    self.assertIn("twopage.aux bytes differ", errors.getvalue())
                elif issue in ("ink1", "ink2"):
                    self.assertIn(f"page {issue[-1]} size or ink differs", errors.getvalue())
                elif issue:
                    self.assertIn("lualatex-format (engine)", errors.getvalue())

    def test_latex_base_module_uses_installed_format_and_checks_attribute_and_slot(self):
        argv = ["check", "--ltluatex", "--texrun", sys.executable, "--luatex", sys.executable]
        for issue in ("", "wrong_type", "missing_slot"):
            jobs = []

            def call(command, directory, timeout):
                if command[-1] == "luatex.ini":
                    (directory / "luatex.fmt").write_bytes(b"fmt")
                    return 0, 0, b""
                jobs.append(directory.name)
                source = (directory / "check.tex").read_text(encoding="utf-8")
                self.assertIn(r"\input ltluatex.tex", source)
                self.assertIn(r"\newattribute\myattr", source)
                self.assertIn('token.set_lua("fromlua"', source)
                token = b"assign_int" if issue == "wrong_type" else b"assign_attr"
                (directory / "check.log").write_bytes(b"LUA-CHECK[" + token + b"]\n")
                line = b"Attribute 42" if issue == "missing_slot" else b"Attribute 42, slot 27"
                (directory / "result.txt").write_bytes(line + b"\n")
                (directory / "check.pdf").write_bytes(b"page")
                return 0, 0, b""

            with (
                self.subTest(issue=issue),
                patch.object(sys, "argv", argv),
                patch.object(checks, "CASES", ()),
                patch.object(checks, "call", call),
                patch.object(checks, "pictures", return_value=[INK]),
                patch.object(checks, "decode", return_value=b"Attribute 42, slot 27\f"),
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(checks.main(), int(bool(issue)))
                self.assertEqual(jobs, ["reference", "engine"])

    def test_expl3_requires_loaded_command_and_three_comparison_results(self):
        argv = ["check", "--expl3", "--texrun", sys.executable, "--luatex", sys.executable]
        for issue in ("", "missing_module", "wrong_order"):
            jobs = []

            def call(command, directory, timeout):
                if command[-1] == "luatex.ini":
                    (directory / "luatex.fmt").write_bytes(b"fmt")
                    return 0, 0, b""
                jobs.append(directory.name)
                source = (directory / "check.tex").read_text(encoding="utf-8")
                self.assertIn('require("expl3")', source)
                self.assertIn(r"\csname tex_strcmp:D\endcsname", source)
                self.assertIn(r"\compare{same}{\word}", source)
                marker = b"" if issue == "missing_module" else b"LUA-CHECK[comparison ready]\n"
                line = b"Order 0, 0, 0" if issue == "wrong_order" else b"Order -1, 1, 0"
                (directory / "check.log").write_bytes(marker)
                (directory / "result.txt").write_bytes(line + b"\n")
                (directory / "check.pdf").write_bytes(b"page")
                return 0, 0, b""

            with (
                self.subTest(issue=issue),
                patch.object(sys, "argv", argv),
                patch.object(checks, "CASES", ()),
                patch.object(checks, "call", call),
                patch.object(checks, "pictures", return_value=[INK]),
                patch.object(checks, "decode", return_value=b"Order -1, 1, 0\f"),
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(checks.main(), int(bool(issue)))
                self.assertEqual(jobs, ["reference", "engine"])

    def test_installed_luaotfload_parser_in_separate_initex_jobs(self):
        argv = ["check", "--texrun", sys.executable, "--luatex", sys.executable, "--luaotfload", "--timeout", "71"]
        markers = [
            "LUA-CHECK[file lmroman10-regular.otf node latn true]",
            "LUA-CHECK[name Latin Modern Roman harf]",
            "LUA-CHECK[path demo.otf true]",
        ]
        for issue in ("", "reference", "engine", "missing", "wrong", "duplicate", "order", "history", "page", "error"):
            jobs = []

            def call(command, directory, timeout):
                side = directory.name
                jobs.append(side)
                self.assertEqual(timeout, 71)
                self.assertEqual(command[-1], "requests.tex")
                self.assertEqual([p.name for p in directory.iterdir()], ["requests.tex"])
                if side == "reference":
                    self.assertIn("-ini", command)
                    self.assertNotIn("--lua-large-modules", command)
                else:
                    self.assertEqual(command[1:4], ["--program", "luatex", "--ini"])
                    self.assertEqual(command.count("--lua-large-modules"), 1)
                source = (directory / "requests.tex").read_text(encoding="ascii")
                for package in ("luaotfload", "luaotfload-main", "lualibs", "luaotfload-parsers", "lua-uni-case"):
                    self.assertIn(f'require("{package}")', source)
                self.assertIn('require("luaotfload-parsers")()', source)
                self.assertIn("luaotfload.parsers.font_request", source)
                self.assertIn('fold(r.name)=="latin modern roman"', source)
                self.assertIn("utf8.char(963,972,963)", source)
                self.assertNotIn("luaotfload.main(", source)
                self.assertNotIn("package.loaded", source)
                for request in ("file:lmroman10-regular.otf:mode=node;script=latn;+liga",
                                "name:Latin Modern Roman:mode=harf", "[demo.otf]:+kern"):
                    self.assertIn(f'lpeg.match(p,"{request}")', source)
                events = markers.copy()
                if issue == "missing":
                    events.pop()
                elif issue == "wrong":
                    events[0] = events[0].replace("true", "false")
                elif issue == "duplicate":
                    events.append(events[-1])
                elif issue == "order":
                    events.reverse()
                elif issue == "page":
                    (directory / "requests.pdf").write_bytes(b"page")
                elif issue == "error":
                    events.append("! module failed")
                events.append("No pages of output.")
                (directory / "requests.log").write_text("\n".join(events), encoding="ascii")
                return int(issue == side), 0, b"history 1\n" if issue == "history" else b"history 0\n"

            out, err = io.StringIO(), io.StringIO()
            with (
                self.subTest(issue=issue),
                patch.object(sys, "argv", argv),
                patch.object(checks, "CASES", ()),
                patch.object(checks, "call", call),
                redirect_stdout(out), redirect_stderr(err),
            ):
                self.assertEqual(checks.main(), int(bool(issue)), err.getvalue())
                self.assertEqual(jobs, ["reference", "engine"])
                if issue:
                    self.assertNotIn("luaotfload: matched", out.getvalue())
                    self.assertIn("luaotfload (", err.getvalue())
                else:
                    self.assertIn("luaotfload: matched", out.getvalue())

    def test_luaotfload_startup_in_restored_kernel_is_separate_from_articles(self):
        argv = ["check", "--texrun", sys.executable, "--luatex", sys.executable, "--luahbtex", sys.executable,
                "--lualatex-format", "--luaotfload", "--timeout", "73"]
        callbacks = ("pre_linebreak_filter", "hpack_filter", "glyph_stream_provider", "define_font")
        markers = ["fonts table table table", *(f"{name} function" for name in callbacks),
                   "file lmroman10-regular.otf node", "metrics cmr10 786432 589825 537394 786434", "box 3102043",
                   "paragraph 3,1638399,0"]

        def boot(init, restore, directory, timeout, *, engine):
            directory.mkdir()
            (directory / "lualatex.fmt").write_bytes(directory.name.encode())
            return "2023-11-01"

        for issue in ("", "reference", "engine", "timeout", "history", "tables", "duplicate",
                      "wrong", "metrics", "width", "paragraph", "page", "error", *callbacks):
            jobs = []

            def call(command, directory, timeout):
                side = directory.name
                jobs.append(side)
                self.assertEqual(timeout, 73)
                self.assertEqual((directory / "lualatex.fmt").read_bytes(), side.encode())
                self.assertEqual(command[-1], "fontboot.tex")
                if side == "engine":
                    self.assertEqual(command[1:-1], ["--fmt", "lualatex.fmt", "--epoch", checks.EPOCH,
                                                     "--lua-large-modules", "--"])
                else:
                    self.assertIn("--fmt=./lualatex.fmt", command)
                    self.assertNotIn("--lua-large-modules", command)
                source = (directory / "fontboot.tex").read_text(encoding="ascii")
                self.assertNotIn("require(", source)
                self.assertNotIn("documentclass", source)
                self.assertIn("callback.find(n)", source)
                self.assertIn(r"\font\metricface=cmr10 at 12pt", source)
                self.assertIn(r"\setbox0=\hbox{AV office}", source)
                self.assertIn(r"\number\wd0", source)
                self.assertIn(r"\prevgraf", source)
                self.assertIn(r"\number\ht1", source)
                self.assertIn(r"\number\dp1", source)
                self.assertNotIn("face.characters[code]", source)
                self.assertIn('font.getfont(font.id("metricface"))', source)
                self.assertIn("lpeg.match(luaotfload.parsers.font_request", source)
                for name in callbacks:
                    self.assertIn(f'"{name}"', source)
                events = markers.copy()
                if side == "engine":
                    if issue == "timeout":
                        return None, timeout, b""
                    if issue in callbacks:
                        events[events.index(f"{issue} function")] = f"{issue} nil"
                    if issue == "tables":
                        events[0] = "fonts nil table table"
                    if issue == "wrong":
                        events[-4] = "file lmroman10-regular.otf harf"
                    if issue == "metrics":
                        events[-3] = events[-3].replace("589825", "589824")
                    if issue == "width":
                        events[-2] = "box 3102042"
                    if issue == "paragraph":
                        events[-1] = "paragraph 2,1638399,0"
                    if issue == "duplicate":
                        events.append(events[-1])
                    if issue == "page":
                        (directory / "fontboot.pdf").write_bytes(b"page")
                log = "".join(f"LUA-CHECK[{event}]\n" for event in events)
                if side == "engine" and issue == "error":
                    log += "! Lua error\n"
                (directory / "fontboot.log").write_text(log + "No pages of output.", encoding="ascii")
                return int(issue == side), 0, b"history 1\n" if issue == "history" else b"history 0\n"

            out, err = io.StringIO(), io.StringIO()
            with (
                self.subTest(issue=issue),
                patch.object(sys, "argv", argv),
                patch.object(checks, "CASES", ()),
                patch.object(checks, "call", call),
                patch.object(checks, "luaotfload_requests") as requests,
                patch.object(checks, "lualatex_format", boot),
                patch.object(checks, "lualatex_article", return_value=INK) as article,
                patch.object(checks, "lualatex_twopage", return_value=(b"aux", [INK, INK])),
                redirect_stdout(out), redirect_stderr(err),
            ):
                self.assertEqual(checks.main(), int(bool(issue)), err.getvalue())
                self.assertEqual(jobs, ["reference", "engine"])
                self.assertEqual(requests.call_count, 2)
                self.assertEqual(article.call_count, 2)
                for args, _ in article.call_args_list:
                    self.assertNotIn("--lua-large-modules", args[0])
                self.assertEqual("luaotfload: matched restored" in out.getvalue(), not issue)
                if issue:
                    self.assertIn("luaotfload startup (", err.getvalue())

    def test_installed_font_loader_must_read_real_glyph_metrics_when_opentype_is_selected(self):
        import tempfile

        events = [
            "fonts table table table", "pre_linebreak_filter function", "hpack_filter function",
            "glyph_stream_provider function", "define_font function", "file lmroman10-regular.otf node",
            "metrics cmr10 786432 589825 537394 786434", "box 3102043", "paragraph 3,1638399,0",
            "otf LMRoman10-Regular opentype 655360 821", "glyph 65 27 491520 469238 0",
            "glyph 86 111 491520 447611 14418", "glyph 233 251 290980 457441 7209",
            "glyph 64259 123 545915 462029 0",
        ]
        with tempfile.TemporaryDirectory() as tmp, patch.object(checks, "run_tex", return_value=b"history 0\n"):
            directory = Path(tmp)
            for index in [None, -5, -4, -3, -2, -1]:
                with self.subTest(index=index):
                    markers = events.copy()
                    if index is not None:
                        markers[index] += "0"
                    log = "".join(f"LUA-CHECK[{line}]\n" for line in markers)
                    (directory / "fontboot.log").write_text(log + "No pages of output.", encoding="ascii")
                    args = (["texrun", "--"], directory, 30)
                    if index is None:
                        checks.luaotfload_boot(*args, engine=True, opentype=True)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "expected luaotfload startup"):
                            checks.luaotfload_boot(*args, engine=True, opentype=True)
            source = (directory / "fontboot.tex").read_text(encoding="ascii")
            self.assertIn('callback.find("define_font")', source)
            self.assertIn("face.characters[code]", source)
            self.assertIn("loader(request,655360,font.max()+1)", source)

    def test_first_font_uses_a_fresh_callback_and_all_glyph_metrics(self):
        import tempfile

        restore = ["texrun", "--fmt", "lualatex.fmt", "--"]
        events = "LUA-CHECK[face 655360 655360 821]\nLUA-CHECK[box 3185050,469238,14418]\n"
        rows = [f"LUA-METRIC[{i} {i + 1} 33420 41562 10]\n" for i in range(821)]
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(checks, "run_tex", return_value=b"history 0\n") as run,
            patch.object(checks, "check_pdf", return_value=[INK]) as pdf,
            patch.object(checks, "decode", return_value=b"font"),
            patch.object(checks, "check_opentype_fonts") as fonts,
        ):
            directory = Path(tmp)
            log = directory / "native.log"

            def native():
                return checks.luaotfload_native(restore, directory, 81, engine=True)

            log.write_text(events + "".join(rows), encoding="ascii")
            a = native()
            self.assertEqual(a[0][820], (821, 33420, 41562, 10))
            self.assertEqual(a[1], INK)
            self.assertEqual(run.call_args.args[0][-2:], ["--lua-large-modules", "--"])
            self.assertNotIn("--lua-large-modules", restore)
            self.assertEqual(run.call_args.args[2:], ("native.tex", 81))
            pdf.assert_called_once_with(directory / "native.pdf", ("AV ffi Café",), normalize=checks.article_words)
            fonts.assert_called_once_with("font")
            source = (directory / "native.tex").read_text(encoding="utf-8")
            self.assertTrue(source.startswith("\\makeatletter\n\\font\\otface="))
            self.assertIn("font.getfont(id)", source)
            self.assertNotIn("cmr10", source)
            log.write_text(events + "".join(reversed(rows)), encoding="ascii")
            checks.compare_native(a, native())
            for bad in (events.replace("3185050", "3185051") + "".join(rows),
                        events + "".join(rows[1:]), events + "".join(rows) + rows[7]):
                log.write_text(bad, encoding="ascii")
                with self.assertRaises(RuntimeError):
                    native()
            for bad in ("".join(rows).replace(" 33420", " 33421", 1), "".join(rows).replace("[0 1", "[900 1")):
                log.write_text(events + bad, encoding="ascii")
                with self.assertRaisesRegex(RuntimeError, "U\\+0000"):
                    checks.compare_native(a, native())
            with self.assertRaisesRegex(RuntimeError, "ink differs"):
                checks.compare_native(a, (a[0], SHIFTED))

    def test_deferred_lua_reads_each_shipouts_registers(self):
        expected = b"LUA-CHECK[copy 1 9]\nLUA-CHECK[copy 2 13]\nLUA-CHECK[total 2]\n"
        for log in (expected, expected.replace(b"1 9", b"1 3"), expected.replace(b"2 13", b"2 9"),
                    expected.replace(b"total 2", b"total 3")):
            with self.subTest(log=log):
                status, errors = self.compare(
                    case_name="deferred", writes=b"Slot 7\nSlot 7\n", log=log,
                    text=b"Slot 7\fSlot 7\f",
                )
                self.assertEqual(status, 0 if log == expected else 1, errors)
                if status:
                    self.assertIn("expected log markers", errors)

    def test_filters_must_change_both_the_box_and_the_paragraph(self):
        expected = ["kern removed", "forced break", "lines 2"]
        for markers in (expected, expected[1:], expected[:-1], [*expected[:2], "lines 1"]):
            with self.subTest(markers=markers):
                status, errors = self.compare(
                    case_name="filters", writes=b"AB\n", text=b"AB\f", reference=(INK,), engine=(INK,),
                    log="\n".join(f"LUA-CHECK[{event}]" for event in markers).encode(),
                )
                self.assertEqual(status, 0 if markers == expected else 1, errors)
                if status:
                    self.assertIn("expected log markers", errors)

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

    def test_dvi_format_and_bytes_are_checked(self):
        banner = b" LuaTeX output 2001.09.09:0146"
        prefix = b"\xf7\x02" + bytes(12) + bytes([len(banner)]) + banner
        page = bytes([139]) + bytes(44) + b"\x8c"
        post = bytes([248]) + bytes(26) + b"\x00\x01"
        good = prefix + page + post + b"\xf9" + (len(prefix) + len(page)).to_bytes(4, "big") + b"\x02" + b"\xdf" * 4

        for other, status in [(good, 0), (b"", 1), (b"\xf7\x07" + good[2:], 1),
                              (good.replace(b"2001", b"2002"), 1), (good[:-5], 1)]:
            def call(command, directory, timeout):
                data = good if directory.name == "reference" else other
                (directory / "dvi.dvi").write_bytes(data)
                return 0, 0, b""

            with (
                self.subTest(other=other),
                patch.object(sys, "argv", ["check", "--texrun", sys.executable, "--luatex", sys.executable, "--dvi"]),
                patch.object(checks, "CASES", ()),
                patch.object(checks, "call", call),
                redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(checks.main(), status)
