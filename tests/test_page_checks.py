from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from page_checks import page_check_metrics, page_checks, text_overflow_by_page  # noqa: E402
from pdf_diff import compare_pdfs  # noqa: E402
from run_suite import evaluate_case_fidelity  # noqa: E402


def text(x: int, y: int, words: str) -> str:
    return f"BT /F1 12 Tf {x} {y} Td ({words}) Tj ET"


FULL_PAGE = "\n".join(text(20, y, "several plain words of body text") for y in range(20, 190, 15))


def write_pdf(path: Path, pages: list[str]) -> Path:
    """Write a 200 x 200 pt text PDF. The tests need no checked-in PDF."""
    kids = b" ".join(b"%d 0 R" % (5 + 2 * index) for index in range(len(pages)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count %d /Kids [%s] >>" % (len(pages), kids),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for page in pages:
        content = page.encode("ascii")
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content))
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] "
            b"/Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % len(objects)
        )
    output, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(output))
        output += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table = b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    size = len(objects) + 1
    trailer = b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (size, len(output))
    path.write_bytes(output + b"xref\n0 %d\n0000000000 65535 f \n" % size + table + trailer)
    return path


def ink_checks(latexd: list[int], pdflatex: list[int]) -> dict[str, object]:
    return page_checks(
        {"latexd": latexd, "pdflatex": pdflatex},
        {"latexd": [0] * len(latexd), "pdflatex": [0] * len(pdflatex)},
    )


class PageCheckTests(unittest.TestCase):
    def test_overflow_is_the_largest_distance_past_any_edge(self) -> None:
        def page(number: int, *lines: tuple[int, int, int, int]) -> str:
            return "\n".join([
                f'<page number="{number}" position="absolute" top="0" left="0" height="100" width="200">',
                *(f'<text top="{t}" left="{x}" width="{w}" height="{h}" font="0"><b>private</b></text>'
                  for t, x, w, h in lines),
                "</page>",
            ])

        xml = "\n".join([
            page(1, (10, 10, 180, 12)), page(2), page(3, (10, 150, 90, 12), (10, 10, 5, 12)),
            page(4, (95, 10, 5, 12)), page(5, (-30, 10, 5, 12)), page(6, (10, -80, 16, 12)),
            page(7, (10, 190, 90, 12)).replace("private", "  "),
        ])
        self.assertEqual(text_overflow_by_page(xml), [0, 0, 40, 7, 30, 80, 0])
        self.assertEqual(text_overflow_by_page(""), [])
        with self.assertRaisesRegex(RuntimeError, "contiguous"):
            text_overflow_by_page(page(2))
        # Another Poppler format must fail instead of hiding every overflow.
        with self.assertRaisesRegex(RuntimeError, "unknown text line"):
            text_overflow_by_page(xml.replace('left="150"', 'left="150.5"'))

    def test_sparse_pages_exclude_blank_first_and_last_pages(self) -> None:
        checks = ink_checks([5, 9, 10, 0, 100, 3], [100, 100, 0, 9, 100, 4])
        # The median of the reference pages with ink is 100.
        self.assertEqual(checks["latexd"]["sparse_pages"], [2])
        self.assertEqual(checks["latexd"]["blank_pages"], [4])
        self.assertEqual(checks["pdflatex"]["sparse_pages"], [4])
        self.assertEqual(checks["pdflatex"]["blank_pages"], [3])
        self.assertEqual(checks["first_page_ink_share"], 0.05)

    def test_metrics_compare_with_the_reference(self) -> None:
        comparison = {
            "page_checks": ink_checks([50, 0, 0, 5, 50], [100, 0, 100]),
            "text": {
                "latexd_token_count": 30, "pdflatex_token_count": 40, "pdflatex_unique_token_coverage": 0.6,
            },
        }
        self.assertEqual(page_check_metrics(comparison), {
            "first_page_ink_share": 0.5, "token_count_ratio": 0.75, "extra_blank_pages": 1,
            "extra_sparse_pages": 1, "extra_overflow_pages": 0, "max_text_overflow_pt": 0,
            "unique_token_coverage": 0.6,
        })
        comparison = {
            "page_checks": ink_checks([50], [0]),
            "text": {"latexd_token_count": 30, "pdflatex_token_count": 0, "pdflatex_unique_token_coverage": 0.0},
        }
        metrics = page_check_metrics(comparison)
        self.assertIsNone(metrics["first_page_ink_share"])
        self.assertIsNone(metrics["token_count_ratio"])

    @unittest.skipUnless(
        all(map(shutil.which, ("pdfinfo", "pdftotext", "pdftoppm", "pdftohtml"))), "needs Poppler"
    )
    def test_poppler_finds_blank_sparse_and_cut_off_pages(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            latexd = write_pdf(root / "latexd.pdf", [
                text(20, 100, "alone"),
                "",
                text(90, 10, "2"),
                FULL_PAGE + "\n" + text(150, 5, "a line that leaves the page"),
                FULL_PAGE + "\n" + text(260, 100, "never visible"),
                FULL_PAGE + "\n" + text(20, -30, "below"),
                FULL_PAGE + "\n" + text(195, 100, "          "),
                FULL_PAGE,
            ])
            reference = write_pdf(root / "pdflatex.pdf", [FULL_PAGE] * 5)
            result = compare_pdfs(latexd, reference, raster_dpi=36, page_checks=True)
            swapped = compare_pdfs(reference, latexd, raster_dpi=36, page_checks=True)
            plain = compare_pdfs(latexd, reference, raster_dpi=36)
            cited = write_pdf(root / "cited.pdf", [text(20, 100, "shown before [12, 13]")])
            for aligned in (False, True):
                numbers = compare_pdfs(
                    cited, reference, raster_dpi=36, page_alignment=aligned, citation_numbers=True
                )["citation_numbers"]
                self.assertEqual((numbers["latexd_citation_count"], numbers["pdflatex_citation_count"]), (1, 0))
                self.assertEqual(numbers["text_without_numbers"]["latexd_token_count"], 2)
        self.assertNotIn("page_checks", plain)
        self.assertNotIn("words", json.dumps(result))
        checks = result.pop("page_checks")
        self.assertEqual(result, plain)
        self.assertEqual(checks["latexd"]["blank_pages"], [2])
        self.assertEqual(checks["latexd"]["sparse_pages"], [3])
        self.assertEqual(checks["latexd"]["overflow_pages"], [4, 5, 6])
        self.assertEqual(checks["pdflatex"]["overflow_pages"], [])
        self.assertLess(checks["first_page_ink_share"], 0.1)
        self.assertEqual(len(checks["latexd"]["ink_pixel_counts"]), 8)
        # The same defects in the reference are no findings against latexd.
        metrics = page_check_metrics(swapped)
        self.assertEqual([metrics[f"extra_{kind}_pages"] for kind in ("blank", "sparse", "overflow")], [0, 0, 0])

    @unittest.skipUnless(
        all(map(shutil.which, ("pdfinfo", "pdftotext", "pdftoppm", "pdftohtml"))), "needs Poppler"
    )
    def test_harness_reports_each_defect_as_its_own_finding(self) -> None:
        budget = {
            "min_token_count_ratio": 0.8, "min_first_page_ink_share": 0.3,
            "min_unique_token_coverage": 0.5, "max_extra_blank_pages": 0,
            "max_extra_sparse_pages": 0, "max_extra_overflow_pages": 0,
        }
        off_page = FULL_PAGE + "\n" + text(150, 5, "a line that leaves the page")
        cases = {
            (): [FULL_PAGE] * 4,
            ("blank_page",): [FULL_PAGE, "", FULL_PAGE, FULL_PAGE, FULL_PAGE],
            ("sparse_page",): [FULL_PAGE, text(90, 10, "2"), FULL_PAGE, FULL_PAGE, FULL_PAGE],
            ("sparse_first_page",): [text(20, 100, "alone"), *[FULL_PAGE] * 4],
            ("page_overflow",): [FULL_PAGE, off_page, FULL_PAGE, FULL_PAGE],
            ("token_count_ratio_below_budget",): [FULL_PAGE] * 3,
            ("token_coverage_below_budget",): [FULL_PAGE.replace("s", "z").replace("o", "q")] * 4,
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            document_ir = root / "document-ir.json"
            document_ir.write_text(json.dumps({"blocks": [{"kind": "paragraph"}]}), encoding="utf-8")
            report = {
                "internal_pdf": str(root / "latexd.pdf"), "internal_document_ir": str(document_ir),
                "oracle_pdf": str(write_pdf(root / "pdflatex.pdf", [FULL_PAGE] * 4)), "metric_findings": [],
            }
            for expected, pages in cases.items():
                with self.subTest(expected=expected):
                    write_pdf(root / "latexd.pdf", pages)
                    result = evaluate_case_fidelity({}, report, raster_dpi=36, budget=budget)
                    self.assertEqual(result["metric_findings"], list(expected))
                    self.assertEqual(result["pdf_comparison"]["class_budget"], budget)
                    self.assertEqual(
                        evaluate_case_fidelity({}, report, raster_dpi=36)["metric_findings"], []
                    )


if __name__ == "__main__":
    unittest.main()
