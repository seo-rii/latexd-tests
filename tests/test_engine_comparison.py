from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]

import run_engine_comparison as comparison  # noqa: E402
from manifest import read_manifest  # noqa: E402
from pdf_diff import GrayscaleRaster  # noqa: E402
from run_suite import DEFAULT_MANIFEST  # noqa: E402
from test_holdout import as_holdout  # noqa: E402


# Both programs are this one. It writes what the source tells it to write.
PROGRAM = """#!{python}
import re, sys
from pathlib import Path
side, name = {side!r}, sys.argv[-1]
if name == "pdflatex.ini":
    Path("pdflatex.fmt").write_text("format")
    sys.exit()
if "--edits" in sys.argv:
    print("1 insert paper.tex:9 first 0.050 all 0.100 [2 pages, 1 + 0]")
    print("   clean 1.000 settled true true " + ("page 1" if "bad edit" in Path(name).read_text() else "equal"))
    sys.exit()
job = Path(name).stem
text = Path(name).read_text()
runs = Path(job + ".runs")
runs.write_text(runs.read_text() + "x" if runs.exists() else "x")
Path(job + ".log").write_text(
    f"This is {{side}}TeX, version of {{side}}\\nl.3 a mess\\nage\\n<{{side}}.pfb>\\nHere is how much of TeX's memory {{side}}"
)
Path(job + ".aux").write_text(side if "aux" in text else "same")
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

            def picture(pdf: Path, _directory: Path) -> list[GrayscaleRaster]:
                ink = [255] * 16
                ink[15 if "shifted" in pdf.read_text() else 0] = 0
                return [raster([255] * 16), raster(ink)]

            output = io.StringIO()
            with (
                patch.object(sys, "argv", command), patch.object(comparison, "pictures", picture),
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
        self.assertEqual(result["totals"]["edits"]["equal"], 2)
        self.assertIn("2 of 2 edits in 2 papers", output)

    def test_an_edit_with_another_result_fails(self):
        status, result, _ = self.run_script({"one": "bad edit"}, extra=("--edits", "2"))
        self.assertEqual(status, 1)
        self.assertEqual((result["totals"]["edits"]["compared"], result["totals"]["edits"]["equal"]), (1, 0))

    def test_the_holdout_gives_totals_only(self):
        manifest = as_holdout()
        status, result, output = self.run_script({"one": "different"}, manifest)
        self.assertEqual(status, 0)
        self.assertNotIn("papers", result)
        self.assertEqual(result["totals"]["results"]["different"], 30)
        for case in manifest["cases"]:
            self.assertNotIn(case["arxiv_id"], json.dumps(result) + output)
        with self.assertRaisesRegex(SystemExit, "never measured alone"):
            self.run_script({"one": "text"}, manifest, ("--case", manifest["cases"][0]["arxiv_id"]))


if __name__ == "__main__":
    unittest.main()
