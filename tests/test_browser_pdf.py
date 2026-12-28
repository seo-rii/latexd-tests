from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from browser_pdf import ink_grid, page_scores, pdf_rasters, wrapper_pages  # noqa: E402
from pdf_diff import GrayscaleRaster  # noqa: E402
from run_browser_suite import (  # noqa: E402
    CASE_TIMEOUT, DEFAULT_MANIFEST, case_metrics, check_wrapper, inspect_project, main,
    measure, read_manifest, select_projects, start_worker, stop_worker,
)


POPPLER = shutil.which("pdfinfo") and shutil.which("pdftoppm")
VIEWER = os.environ.get("LATEXD_BROWSER_VIEWER")


def panel_pdf():
    """Three owned Letter pages with a black square in different positions."""
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Count 3 /Kids [3 0 R 5 0 R 7 0 R] >>",
    ]
    for x in (90, 250, 410):
        paint = f"{x} 300 112 112 re f\n"
        objects.extend([
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << >> /Contents {len(objects) + 2} 0 R >>",
            f"<< /Length {len(paint)} >>\nstream\n{paint}endstream",
        ])
    pdf = "%PDF-1.4\n"
    xref = "xref\n0 9\n0000000000 65535 f \n"
    for i, entry in enumerate(objects, 1):
        xref += f"{len(pdf):010} 00000 n \n"
        pdf += f"{i} 0 obj\n{entry}\nendobj\n"
    pdf += xref + f"trailer\n<< /Root 1 0 R /Size 9 >>\nstartxref\n{len(pdf)}\n%%EOF\n"
    return pdf.encode("ascii")


class IncludedPdfTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.wrapper = next(p for p in read_manifest(DEFAULT_MANIFEST)["cases"] if wrapper_pages(p))

    def test_alignment_and_ink_checks_reject_stale_or_missing_pages(self):
        def square(x, color=0, w=612, h=792):
            data = bytearray(b"\xff" * (w * h))
            for y in range(h // 2 - 56, h // 2 + 56):
                start = y * w + x
                data[start:start + 112] = bytes([color]) * 112
            return GrayscaleRaster(w, h, bytes(data))

        first, second = square(100), square(400)
        refs = [ink_grid(first), ink_grid(second)]
        a4 = square(97, w=596, h=842)
        scores = page_scores(refs, [a4, second, second], [1, 2, 2])
        self.assertTrue(all(p["ok"] for p in scores))
        self.assertEqual([p["source_page"] for p in scores], [1, 2, 2])
        for pages in ([second, first], [first, first], [square(100, 180), second]):
            self.assertFalse(all(p["ok"] for p in page_scores(refs, pages, [1, 2])))
        self.assertFalse(page_scores([refs[0], refs[0]], [first], [1])[0]["ok"])
        with self.assertRaises(ValueError):
            page_scores(refs, [first], [1, 2])
        with self.assertRaisesRegex(ValueError, "empty"):
            ink_grid(square(100, 255))
        with self.assertRaisesRegex(ValueError, "geometry"):
            ink_grid(square(100, w=512))

    def test_only_the_pinned_wrapper_requires_all_images_and_a_real_range_edit(self):
        self.assertEqual(wrapper_pages(self.wrapper), 15)
        self.assertIsNone(wrapper_pages(dict(self.wrapper, version="v10")))
        data = b"owned input"
        project = dict(self.wrapper, source_sha256=hashlib.sha256(data).hexdigest())
        archive = self.root / "raw" / "1412.6980v9.src"
        archive.parent.mkdir()
        archive.write_bytes(data)
        reply = dict(
            automatic=True, manual=False, pages=15, pdf=True, pdf_bytes=1000,
            painted_pages=3, page_errors=0, diagnostics=0, elapsed_ms=20, included_images=15,
        )
        with patch("run_browser_suite.exchange", return_value=reply) as send:
            self.assertTrue(measure(None, self.root, project)["ok"])
            self.assertEqual(send.call_args.args[1]["includedPages"], 15)
            self.assertNotIn("proof", send.call_args.args[1])
            for fields, reason in [
                (dict(pages=1, painted_pages=1), "page_count"), (dict(included_images=14), "image"),
            ]:
                send.return_value = dict(reply, **fields)
                self.assertEqual(measure(None, self.root, project)["category"], reason)

            send.return_value = reply
            with self.assertRaisesRegex(ValueError, "missing visible edit"):
                measure(None, self.root, project, edits=1)
            edit = dict(pages=14, pdf_bytes=900, images=14, diagnostics=0, path="private")
            send.return_value = dict(reply, samples=[[3, 1, 2, 3, 6]], range_edits=[edit], text="private excerpt")
            with patch("run_browser_suite.verify_wrapper", side_effect=ValueError("private path")):
                failed = measure(None, self.root, project, edits=1)
                self.assertEqual((failed["category"], failed["samples"]), ("raster", []))
                self.assertNotIn("private", json.dumps(failed))
            scores = [
                {kind: [{"ok": True} for _ in range(pages)] for kind in ("preview", "export")}
                for pages in (15, 14)
            ]
            with patch("run_browser_suite.verify_wrapper", return_value=scores):
                for item in (send.return_value, edit):
                    item["diagnostics"] = 1
                    failed = measure(None, self.root, project, edits=1)
                    self.assertEqual((failed["category"], failed["samples"]), ("diagnostics", []))
                    item["diagnostics"] = 0
                scores[1]["export"][-1]["ok"] = False
                failed = measure(None, self.root, project, verify_included_pdf=True)
                self.assertEqual((failed["category"], failed["range_samples"]), ("edited_export", []))
                scores[1]["export"][-1]["ok"] = True
                for edits, field in [(0, "range_samples"), (1, "samples")]:
                    row = measure(None, self.root, project, edits=edits, verify_included_pdf=not edits)
                    self.assertTrue(row["ok"])
                    self.assertEqual(row["edit_kind"], "pdf_range")
                    self.assertEqual(row["edited_pages"], 14)
                    self.assertEqual(row["edited_images"], 14)
                    self.assertEqual(row["edited_pdf_bytes"], 900)
                    self.assertEqual(row["edited_diagnostics"], 0)
                    self.assertNotIn("range_edits", row)
                    self.assertEqual(row[field], [[3, 1, 2, 3, 6]])
                    self.assertNotIn("private", json.dumps(row))
            request = send.call_args.args[1]
            self.assertEqual(Path(request["folder"]).parent, Path(request["proof"]))
            self.assertFalse(Path(request["proof"]).exists())

    def test_multiple_ranges_require_every_revision_and_keep_only_verified_samples(self):
        data = b"owned input"
        project = dict(self.wrapper, source_sha256=hashlib.sha256(data).hexdigest())
        archive = self.root / "raw" / "1412.6980v9.src"
        archive.parent.mkdir()
        archive.write_bytes(data)
        samples = [[i + 3, 1, 2, 3, 6] for i in range(10)]
        counts = [14, 15] * 5
        edits = [
            dict(pages=p, images=p, diagnostics=0, pdf_bytes=900, path="private",
                 page_geometry={"pages": p, "max_error_pt": 0})
            for p in counts
        ]
        scores = [
            {kind: [{"ok": True} for _ in range(p)] for kind in ("preview", "export")}
            for p in [15, *counts]
        ]
        reply = dict(
            automatic=True, manual=False, pages=15, pdf=True, pdf_bytes=1000,
            painted_pages=3, page_errors=0, diagnostics=0, elapsed_ms=20, included_images=15,
            page_geometry={"pages": 15, "max_error_pt": 0}, range_edits=edits, samples=samples,
        )
        manifest = read_manifest(DEFAULT_MANIFEST)
        report = {"visible_edits": 10, "verify_page_geometry": True}
        with (
            patch("run_browser_suite.exchange", return_value=reply) as send,
            patch("run_browser_suite.verify_wrapper", return_value=scores) as verify,
        ):
            row = measure(None, self.root, project, edits=10, verify_page_geometry=True)
            self.assertTrue(row["ok"])
            self.assertEqual(send.call_args.args[1]["edits"], 10)
            self.assertEqual(row["samples"], samples)
            self.assertNotIn("private", json.dumps(row))
            self.assertEqual([r["pages"] for r in row["range_edits"]], counts)
            report["cases"] = [row]
            select_projects(manifest, "full", ["1412.6980"], report, False, edits=10)
            row["range_edits"][4]["revision"] += 1
            with self.assertRaisesRegex(ValueError, "range edit baseline"):
                select_projects(manifest, "full", ["1412.6980"], report, False, edits=10)

            edits[4]["page_geometry"]["max_error_pt"] = 0.1
            with self.assertRaisesRegex(ValueError, "page geometry"):
                measure(None, self.root, project, edits=10, verify_page_geometry=True)
            edits[4]["page_geometry"]["max_error_pt"] = 0
            scores[3]["preview"][-1]["ok"] = False
            failed = measure(None, self.root, project, edits=10, verify_included_pdf=True)
            self.assertEqual((failed["category"], failed["samples"]), ("edited_preview", samples[:2]))
            scores[3]["preview"][-1]["ok"] = True

            send.return_value = dict(reply, stage="included_pdf", category="range_excluded",
                                     samples=samples[:2], range_edits=edits[:2])
            verify.return_value = scores[:3]
            failed = measure(None, self.root, project, edits=10, verify_page_geometry=True)
            self.assertEqual((failed["category"], failed["samples"]), ("range_excluded", samples[:2]))
            report["cases"] = [failed]
            selected, _ = select_projects(manifest, "full", [], report, True, edits=10)
            self.assertEqual(selected, [self.wrapper])

    def test_proof_requires_the_wrapper(self):
        flags = ["suite", "--verify-included-pdf", "--tier", "full", "--case", "1703.03400"]
        with patch.object(sys, "argv", flags), patch.object(sys, "stderr"), self.assertRaises(SystemExit) as error:
            main()
        self.assertEqual(error.exception.code, 2)

    @unittest.skipUnless(POPPLER, "requires Poppler")
    def test_downloaded_page_count_is_measured_independently(self):
        pdf = self.root / "panels.pdf"
        pdf.write_bytes(panel_pdf())
        self.assertEqual(len(list(pdf_rasters(pdf, self.root, "test", 3))), 3)
        with self.assertRaisesRegex(ValueError, "page count"):
            list(pdf_rasters(pdf, self.root, "test", 2))

    @unittest.skipUnless(POPPLER and VIEWER, "requires Poppler and a local viewer build")
    def test_owned_range_edit_reaches_a_new_visible_revision_and_changes_download(self):
        viewer = Path(VIEWER).resolve()
        project = self.root / "project"
        project.mkdir()
        (project / "panels.pdf").write_bytes(panel_pdf())
        source = (
            r"\documentclass[a4paper]{article}\usepackage{pdfpages}\begin{document}"
            r"\includepdf[pages=1-last]{panels.pdf}\end{document}"
        )
        (project / "main.tex").write_text(source, encoding="ascii")
        worker, _ = start_worker({"viewer": str(viewer), "build": str(viewer / "build")}, None)
        try:
            for attempts in (1, 3):
                directory = self.root / f"proof-{attempts}"
                message = dict(
                    folder=str(project), entry="main.tex", includedPages=3, proof=str(directory),
                    verifyPageGeometry=True, edits=attempts,
                )
                result = inspect_project(worker, message, CASE_TIMEOUT)
                row = case_metrics(self.wrapper, result, edits=attempts)
                self.assertTrue(row["automatic"] and row["ok"], row)
                self.assertEqual(result["included_images"], 3)
                self.assertEqual(result["page_geometry"]["pages"], 3)
                check_wrapper(row, result, project, directory, 3, attempts, verify_page_geometry=True)
                self.assertTrue(row["ok"], row)
                self.assertEqual([sample[0] for sample in row["samples"]], list(range(3, 3 + attempts)))
                for kind, scores in row["included_pdf"].items():
                    expected = [3, 3] if kind.startswith("edited_") else [1, 2, 3]
                    self.assertEqual([page["source_page"] for page in scores], expected)
                if attempts == 1:
                    self.assertEqual(row["edited_page_geometry"]["pages"], 2)
                    self.assertEqual(row["edited_images"], 2)
                else:
                    for i, record in enumerate(row["range_edits"]):
                        expected = [2, 2, 3] if i % 2 else [3, 3]
                        self.assertEqual(record["page_geometry"]["pages"], len(expected))
                        self.assertEqual(record["revision"], 3 + i)
                        for kind in ("preview", "export"):
                            self.assertEqual([page["source_page"] for page in record[kind]], expected)
                self.assertNotIn("panels", json.dumps(row))
            self.assertEqual((project / "main.tex").read_text(encoding="ascii"), source)
        finally:
            stop_worker(worker, force=False)

    @unittest.skipUnless(shutil.which("pdfinfo") and VIEWER, "requires pdfinfo and Chromium")
    def test_geometry_checks_every_svg_and_downloaded_page(self):
        viewer = Path(VIEWER).resolve()
        project = self.root / "project"
        project.mkdir()
        (self.root / "wasi").mkdir()
        (self.root / "wasi/test.wasm").write_bytes(b"module")
        # The temporary viewer switches one sheet at a time and still presents
        # an apparently valid PDF blob even in the malformed-download case.
        markup = """
            <input type="file" webkitdirectory>
            <select aria-label="LaTeX file"><option>main.tex</option></select>
            <div class="editor-status__badge--saved">Saved</div>
            <div aria-label="WebAssembly document preview">
              <a download="private.pdf" href="#">Download PDF</a>
              <div id="panels"></div>
            </div>
            <script>
              const preview = document.querySelector("[aria-label='WebAssembly document preview']");
              function render(widths, declared) {
                preview.dataset.pageIds = widths.map((_, i) => i + 1).join(",");
                preview.dataset.pageSizes = declared;
                document.querySelector("#panels").innerHTML = widths.map((w, i) =>
                  '<article class="display-list-page" data-page-id="' + (i + 1) + '">' +
                  '<svg viewBox="0 0 ' + w + ' 792" width="60" height="72">' +
                  '<rect width="30" height="30"/></svg></article>').join("");
              }
              fetch("wasi/test.wasm").then(() => {
                render([612], "612x792");
                preview.dataset.buildRevision = "1";
              });
              document.querySelector("input").onchange = async event => {
                const { widths, declared, invalid } = JSON.parse(await event.target.files[0].text());
                render(widths, declared);
                const bytes = invalid ? "%PDF-" + "a".repeat(300) + "%%EOF" : OWNED_PDF;
                const blob = new Blob([bytes], { type: "application/pdf" });
                preview.querySelector("a").href = URL.createObjectURL(blob);
                preview.dataset.buildRevision = "2";
              };
            </script>
        """.replace("OWNED_PDF", json.dumps(panel_pdf().decode("ascii")))
        (self.root / "index.html").write_text(markup, encoding="ascii")
        worker, _ = start_worker({"viewer": str(viewer), "build": str(self.root)}, None)
        try:
            message = dict(folder=str(project), entry="main.tex", verifyPageGeometry=True)
            sizes = "612x792,612x792,612x792"
            for widths, declared, category in [
                ([612] * 3, sizes, None),
                ([612, 612.03, 612], sizes, None),
                ([612, 612.06, 612], sizes, "dimensions"),
                ([612, 611.96, 612], "612x792,612.04x792,612x792", "dimensions"),
                ([612, 700, 612], "612x792,700x792,612x792", "dimensions"),
                ([612] * 3, "612x792,NaNx792,612x792", "metadata"),
                ([612] * 3, "612x792,612x792", "metadata"),
                ([612] * 2, "612x792,612x792", "page_count"),
                ([612] * 3, sizes, "pdfinfo"),
            ]:
                payload = dict(widths=widths, declared=declared, invalid=category == "pdfinfo")
                (project / "main.tex").write_text(json.dumps(payload), encoding="ascii")
                result = inspect_project(worker, message, CASE_TIMEOUT)
                self.assertNotIn("private", json.dumps(result))
                if category:
                    self.assertEqual((result.get("stage"), result.get("category")), ("page_geometry", category))
                else:
                    self.assertEqual(result["page_geometry"]["pages"], 3)
                    self.assertLessEqual(result["page_geometry"]["max_error_pt"], 0.05)
        finally:
            stop_worker(worker, force=False)
