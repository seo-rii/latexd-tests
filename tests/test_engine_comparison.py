from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]

import run_engine_comparison as comparison  # noqa: E402
from manifest import read_manifest  # noqa: E402
from pdf_diff import GrayscaleRaster  # noqa: E402
from run_suite import DEFAULT_MANIFEST  # noqa: E402
from test_holdout import as_holdout  # noqa: E402
from test_page_checks import write_pdf  # noqa: E402


# Both programs are this one. It writes what the source tells it to write.
PROGRAM = """#!{python}
import re, sys
from pathlib import Path
side, name = {side!r}, sys.argv[-1]
if name == "pdflatex.ini":
    Path("pdflatex.fmt").write_text("format")
    sys.exit()
if "--edits" in sys.argv:
    text = Path(name).read_text()
    count = int(sys.argv[sys.argv.index("--edits") + 1])
    if "no text" in text:
        print("no text to edit")
        sys.exit()
    if "no edits" in text:
        count = 0
    elif "partial" in text:
        count -= 1
    for trial in range(count):
        print("1 insert paper.tex:9 first 0.050 all 0.100 [2 pages, 1 + 0]")
        print("   clean 1.000 settled true true " + ("page 1" if "bad edit" in text else "equal"))
    sys.exit(int("crash" in text))
job = Path(name).stem
text = Path(name).read_text()
runs = Path(job + ".runs")
runs.write_text(runs.read_text() + "x" if runs.exists() else "x")
Path(job + ".log").write_text(
    f"This is {{side}}TeX, version of {{side}}\\nl.3 a mess\\nage\\n<{{side}}.pfb>\\nHere is how much of TeX's memory {{side}}"
)
Path(job + ".aux").write_text(side if "aux" in text else "same")
if side + " extra" in text:
    Path(job + ".toc").write_text("")
if side + " last" in text and len(runs.read_text()) == 3:
    sys.exit(1)
if side + " empty" in text:
    Path(job + ".pdf").write_bytes(b"")
    sys.exit()
if side + " fails" not in text:
    shift = " shifted" if "different" in text and side == "engine" else ""
    Path(job + ".pdf").write_text(Path(job + ".bbl").read_text() + shift)
"""
BIBTEX = "#!{python}\nimport sys\nfrom pathlib import Path\nPath(sys.argv[1] + '.bbl').write_text('references')\n"


def raster(pixels: list[int], width: int = 4) -> GrayscaleRaster:
    return GrayscaleRaster(width, len(pixels) // width, bytes(pixels))


class PictureTests(unittest.TestCase):
    def test_rounding_is_allowed_and_lost_ink_is_not(self):
        blank, dot, near, far = [255] * 16, [255] * 16, [255] * 16, [255] * 16
        dot[5] = near[6] = far[15] = 0
        self.assertTrue(comparison.same_picture(raster(dot), raster(dot)))
        self.assertTrue(comparison.same_picture(raster(dot), raster(near)))
        self.assertFalse(comparison.same_picture(raster(dot), raster(far)))
        self.assertFalse(comparison.same_picture(raster(dot), raster(blank)))
        self.assertFalse(comparison.same_picture(raster(blank), raster(dot)))
        self.assertFalse(comparison.same_picture(raster(blank), raster(blank, 8)))

    def test_ink_at_the_edge_has_no_neighbours_on_the_next_row(self):
        end, start = [255] * 16, [255] * 16
        end[3], start[4] = 0, 0  # Next to each other in memory only.
        self.assertFalse(comparison.same_picture(raster(end), raster(start)))

    def decode(self, count, numbers, *, broken=False, diagnostic=b"", fail=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def run(command, **options):
                self.assertTrue(options["check"] and options["capture_output"])
                self.assertGreater(options["timeout"], 0)
                if command[0] == "pdftoppm":
                    for number in numbers:
                        pixels = b"" if broken else bytes([int(number)])
                        Path(f"{command[-1]}-{number}.pgm").write_bytes(b"P5\n1 1\n255\n" + pixels)
                if fail == command[0]:
                    raise subprocess.CalledProcessError(1, command)
                info = f"Pages: {count}\n".encode() if command[0] == "pdfinfo" else b""
                return subprocess.CompletedProcess(command, 0, info, diagnostic)

            with patch.object(subprocess, "run", side_effect=run):
                return comparison.pictures(root / "paper.pdf", root / "pages")

    def test_every_page_has_to_decode_in_numeric_order(self):
        pages = self.decode(11, [*range(11, 1, -1), "01"])
        self.assertEqual([page.pixels[0] for page in pages], list(range(1, 12)))
        for count, numbers in (
            (0, []), ("?", [1]), (2, []), (2, [1]), (2, [2, 3]), (2, [1, 3]),
            (2, [1, "01"]), (2, [1, 2, 3]),
        ):
            with self.subTest(count=count, numbers=numbers), self.assertRaises(RuntimeError):
                self.decode(count, numbers)
        with self.assertRaises(ValueError):
            self.decode(2, [1, 2], broken=True)
        with self.assertRaises(RuntimeError):
            self.decode(2, [1, 2], diagnostic=b"Syntax Error")
        for program in ("pdfinfo", "pdftoppm"):
            with self.subTest(program=program), self.assertRaises(subprocess.CalledProcessError):
                self.decode(2, [1, 2], fail=program)

    def test_only_matching_redundant_path_closes_are_comparable(self):
        def compare(*diagnostics):
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                errors = iter(diagnostics)

                def run(command, **options):
                    if command[0] == "pdfinfo":
                        return subprocess.CompletedProcess(command, 0, b"Pages: 1\n", b"")
                    Path(f"{command[-1]}-1.pgm").write_bytes(b"P5\n1 1\n255\n\0")
                    return subprocess.CompletedProcess(command, 0, b"", next(errors))

                with patch.object(subprocess, "run", side_effect=run):
                    return comparison.compare_pages(root / "a.pdf", root / "b.pdf", root)

        error = b"Syntax Error (1): No current point in closepath\n"
        result = compare(error, error.replace(b"(1)", b"(42)"))
        self.assertEqual((result["shared_path_errors"], result["different_pages"]), (1, 0))
        warning = b"Syntax Warning: font type"
        broken = b"Syntax Error: invalid stream"
        with patch.object(comparison, "second_render", return_value=[raster([0] * 16)]):
            self.assertEqual(compare(warning, warning)["second_render_pages"], 1)
            self.assertEqual(compare(b"", broken)["reference_stream_errors"], 1)
        with patch.object(comparison, "second_render", return_value=[raster([255] * 16)]):
            with self.assertRaises(RuntimeError):
                compare(b"", broken)
        with patch.object(comparison, "second_render", side_effect=[[raster([255] * 16)], [raster([0] * 16)]]):
            self.assertEqual(compare(warning, warning)["different_pages"], 1)
        with self.assertRaises(RuntimeError):
            compare(broken, broken)
        for other in (b"", error * 2, error + warning):
            with self.assertRaises(RuntimeError):
                compare(error, other)

    @unittest.skipUnless(shutil.which("pdftoppm") and shutil.which("pdfinfo"), "requires Poppler")
    def test_clean_pdfs_and_an_unpaired_page(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pages = ["20 20 20 20 re f", "100 100 20 20 re f"]
            engine = write_pdf(root / "engine.pdf", pages)
            reference = write_pdf(root / "reference.pdf", pages)
            self.assertEqual(comparison.compare_pages(engine, reference, root), {
                "pages": 2, "reference_pages": 2, "different_pages": 0,
            })
            write_pdf(reference, pages[:1])
            (root / "again").mkdir()
            self.assertEqual(comparison.compare_pages(engine, reference, root / "again"), {
                "pages": 2, "reference_pages": 1, "different_pages": 1,
            })


class TranscriptTests(unittest.TestCase):
    def test_only_the_program_and_the_files_may_differ(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "paper.log")

            def read(text: str) -> str:
                path.write_text(text)
                return comparison.transcript(path)

            self.assertEqual(
                read("This is pdfTeX, Version 3\n[1{/usr/pdftex.map}] text</usr/cmr10.\npfb>\nHere is how much of TeX's memory 1"),
                read("This is another TeX\n[1] te\nxt\nHere is how much of TeX's memory 2"),
            )
            self.assertNotEqual(read("! Undefined control sequence."), read("! Missing number."))


class ComparisonTests(unittest.TestCase):
    def run_script(self, texts: dict[str, str], manifest: dict | None = None, extra: tuple[str, ...] = ()):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, side in (("pdflatex", "reference"), ("texrun", "engine"), ("editrun", "engine")):
                (root / name).write_text(PROGRAM.format(python=sys.executable, side=side))
            (root / "bibtex").write_text(BIBTEX.format(python=sys.executable))
            for name in ("pdflatex", "texrun", "editrun", "bibtex"):
                (root / name).chmod(0o755)
            manifest = manifest or read_manifest(DEFAULT_MANIFEST)
            cases = manifest["cases"][:len(texts)] if len(manifest["cases"]) > 30 else manifest["cases"]
            default = next(iter(texts.values()))
            for case, text in zip(cases, [*texts.values(), *[default] * len(cases)]):
                path = root / "corpus" / "sources" / case["arxiv_id"] / case["toplevel"]
                path.parent.mkdir(parents=True)
                path.write_text(text)
                if "stale" in text:
                    path.with_suffix(".pdf").write_text("old result")
            (root / "manifest.json").write_text(json.dumps(manifest))
            selection = [] if manifest.get("purpose") == "holdout" else [
                word for case in cases for word in ("--case", case["arxiv_id"])
            ]
            command = [
                "run_engine_comparison.py", "--latexd", str(root), "--manifest", str(root / "manifest.json"),
                "--corpus", str(root / "corpus"), "--texrun", str(root / "texrun"),
                "--editrun", str(root / "editrun"), "--pdflatex", str(root / "pdflatex"),
                "--output", str(root / "result.json"), "--no-fetch", *selection, *extra,
            ]

            def picture(pdf: Path, _directory: Path, _diagnostics: list[bytes]) -> list[GrayscaleRaster]:
                ink = [255] * 16
                ink[15 if "shifted" in pdf.read_text() else 0] = 0
                return [raster([255] * 16), raster(ink)]

            output = io.StringIO()
            with (
                patch.object(sys, "argv", command), patch.object(comparison, "pictures", picture),
                patch.object(comparison, "checkout_revision", return_value="a" * 40),
                patch.dict("os.environ", PATH=f"{root}:/usr/bin:/bin"), redirect_stdout(output),
            ):
                status = comparison.main()
            return status, json.loads((root / "result.json").read_text()), output.getvalue()

    def test_each_paper_gets_one_result(self):
        status, result, output = self.run_script({
            "equal": "text", "different": "different", "both": "reference fails, engine fails",
            "reference": "reference fails", "engine": "engine fails and aux",
        })
        self.assertEqual(status, 1)
        self.assertEqual(
            [row["result"] for row in result["papers"]],
            ["equal", "different", "both_failed", "reference_failed", "engine_failed"],
        )
        total = result["totals"]
        self.assertEqual((total["pages"], total["different_pages"]), (4, 1))
        self.assertEqual((total["same_transcript"], total["same_files"]), (5, 4))
        self.assertEqual(len(result["papers"][0]["engine"]["seconds"]), comparison.PASSES)
        self.assertIn("5 papers: equal 1, different 1", output)
        self.assertNotIn("edits", total)

    def test_equal_papers_and_edits_pass(self):
        status, result, output = self.run_script({"one": "text", "two": "text"}, extra=("--edits", "2"))
        self.assertEqual(status, 0)
        self.assertEqual(result["totals"]["edits"]["equal"], 4)
        self.assertIn("4 of 4 edits in 2 papers", output)

    def test_an_edit_with_another_result_fails(self):
        status, result, _ = self.run_script({"one": "bad edit"}, extra=("--edits", "2"))
        self.assertEqual(status, 1)
        self.assertEqual((result["totals"]["edits"]["compared"], result["totals"]["edits"]["equal"]), (2, 0))

    def test_only_fresh_nonempty_pdfs_count(self):
        status, result, _ = self.run_script({
            "stale": "stale reference fails engine fails",
            "old": "engine last", "empty": "reference empty",
        })
        self.assertEqual(status, 1)
        self.assertEqual(
            [row["result"] for row in result["papers"]],
            ["both_failed", "engine_failed", "reference_failed"],
        )
        self.assertEqual(result["totals"]["pages"], 0)

    def test_extra_files_differ_in_either_direction(self):
        _, result, _ = self.run_script({"one": "engine extra", "two": "reference extra"})
        self.assertEqual(result["totals"]["same_files"], 0)
        self.assertEqual([row["different_files"] for row in result["papers"]], [1, 1])

    def test_no_pages_cannot_pass(self):
        status, result, _ = self.run_script({"one": "reference fails engine fails"})
        self.assertEqual(result["totals"]["pages"], 0)
        self.assertEqual(status, 1)

    def test_uneditable_text_is_counted_separately_and_never_a_successful_edit(self):
        status, result, _ = self.run_script({"one": "no text", "two": "text"}, extra=("--edits", "2"))
        self.assertEqual(status, 0)
        edits = result["totals"]["edits"]
        self.assertEqual((edits["no_text"], edits["papers"], edits["compared"]), (1, 1, 2))
        status, _, _ = self.run_script({"one": "no text"}, extra=("--edits", "2"))
        self.assertNotEqual(status, 0)

    def test_missing_partial_or_crashed_edit_runs_cannot_pass(self):
        for failure in ("no edits", "partial", "crash"):
            with self.subTest(failure=failure):
                status, result, _ = self.run_script({"one": failure}, extra=("--edits", "2"))
                self.assertEqual(result["totals"]["edits"]["incomplete"], 1)
                self.assertEqual(status, 1)

    def test_the_holdout_gives_totals_only(self):
        manifest = as_holdout()
        status, result, output = self.run_script({"one": "different"}, manifest)
        self.assertEqual(status, 0)
        self.assertNotIn("papers", result)
        self.assertEqual(result["totals"]["results"]["different"], 30)
        for case in manifest["cases"]:
            for field in ("arxiv_id", "title", "toplevel"):
                self.assertNotIn(case[field], json.dumps(result) + output)

    def test_the_holdout_requires_the_whole_draw(self):
        manifest = as_holdout()
        for selection in (
            ("--case", manifest["cases"][0]["arxiv_id"]),
            ("--shard-count", "2"), ("--shard-index", "1"),
        ):
            with self.subTest(selection=selection), self.assertRaisesRegex(SystemExit, "never measured alone"):
                self.run_script({"one": "text"}, manifest, selection)
        with self.assertRaisesRegex(SystemExit, "never measured alone"):
            self.run_script({"one": "text"}, as_holdout(1))

    def test_holdout_checks_fetch_and_worker_errors_are_private(self):
        manifest = as_holdout()
        private = manifest["cases"][0]["arxiv_id"]
        for stage in ("validation", "revision", "fetch", "worker"):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as directory:
                report = Path(directory, "report.json")
                command = ["compare", "--latexd", directory, "--texrun", "texrun", "--output", str(report)]
                logs = io.StringIO()
                with (
                    patch.object(sys, "argv", command), redirect_stdout(logs), redirect_stderr(logs),
                    patch.object(comparison, "read_manifest", return_value=manifest) as read,
                    patch.object(comparison, "checkout_revision", return_value="a" * 40) as revision,
                    patch.object(subprocess, "run") as fetch,
                    patch.object(comparison, "make_format", return_value=Path("test.fmt")),
                    patch.object(comparison, "run_case", side_effect=OSError(private)) as worker,
                    self.assertRaises(SystemExit) as caught,
                ):
                    if stage == "validation":
                        read.side_effect = ValueError(private)
                    elif stage == "revision":
                        revision.return_value = None
                    elif stage == "fetch":
                        fetch.side_effect = subprocess.CalledProcessError(1, [private], stderr=private.encode())
                    comparison.main()
                self.assertNotIn(private, logs.getvalue() + str(caught.exception))
                self.assertFalse(report.exists())
                if stage in {"validation", "revision"}:
                    fetch.assert_not_called()
                else:
                    fetch.assert_called_once()
                    self.assertTrue(fetch.call_args.kwargs["capture_output"])
                    self.assertTrue(fetch.call_args.kwargs["check"])
                    self.assertIn("full", fetch.call_args.args[0])
                self.assertEqual(worker.called, stage == "worker")


if __name__ == "__main__":
    unittest.main()
