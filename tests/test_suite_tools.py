from __future__ import annotations

import io
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from audit_repository import audit_repository  # noqa: E402
from fetch_corpus import safe_extract, sha256  # noqa: E402
from manifest import ManifestError, read_manifest, select_cases, validate_manifest  # noqa: E402
from pdf_diff import (  # noqa: E402
    GrayscaleRaster,
    evaluate_pdf_comparison,
    raster_overlap_metrics,
    rasterize_pages,
    read_pgm,
    text_overlap_metrics,
)
from run_renderer_benchmark import (  # noqa: E402
    run_cold_renderer,
    sample_statistics,
    write_benchmark_reports,
)
from run_suite import unexpected_findings, write_summary  # noqa: E402


class ManifestTests(unittest.TestCase):
    def test_repository_manifest_is_valid_and_separates_smoke_tier(self) -> None:
        payload = read_manifest(ROOT / "corpus" / "famous-arxiv-non-cc0.json")
        smoke = select_cases(payload, "smoke", set())
        full = select_cases(payload, "full", set())
        self.assertGreaterEqual(len(full), 7)
        self.assertGreaterEqual(len(smoke), 3)
        self.assertLess(len(smoke), len(full))
        self.assertTrue(all(case["redistribution"] == "remote_only" for case in full))

    def test_manifest_rejects_unpinned_or_redistributable_artifact(self) -> None:
        payload = json.loads(
            (ROOT / "corpus" / "famous-arxiv-non-cc0.json").read_text(encoding="utf-8")
        )
        payload["cases"][0]["redistribution"] = "vendored"
        payload["cases"][0]["source_url"] = "https://arxiv.org/e-print/1706.03762"
        with self.assertRaises(ManifestError):
            validate_manifest(payload)

    def test_renderer_benchmark_manifest_is_valid_and_cc0(self) -> None:
        payload = read_manifest(ROOT / "corpus" / "render-benchmarks-cc0.json")
        cases = select_cases(payload, "smoke", set())
        self.assertGreaterEqual(len(cases), 2)
        self.assertEqual(payload["measurement"], "cold_single_pass")
        self.assertTrue(all(case["rights"] == "cc0_1_0" for case in cases))

    def test_renderer_benchmark_manifest_rejects_non_cc0_papers(self) -> None:
        payload = json.loads(
            (ROOT / "corpus" / "render-benchmarks-cc0.json").read_text(encoding="utf-8")
        )
        payload["cases"][0]["license"] = "https://arxiv.org/licenses/nonexclusive-distrib/1.0/"
        payload["cases"][0]["rights"] = "arxiv_nonexclusive_distribution"
        with self.assertRaisesRegex(ManifestError, "must be CC0"):
            validate_manifest(payload)

    def test_renderer_benchmark_manifest_rejects_invalid_diff_threshold(self) -> None:
        payload = json.loads(
            (ROOT / "corpus" / "render-benchmarks-cc0.json").read_text(encoding="utf-8")
        )
        payload["cases"][0]["min_page_ink_iou"] = 1.1
        with self.assertRaisesRegex(ManifestError, "must be between 0 and 1"):
            validate_manifest(payload)


class RepositoryAuditTests(unittest.TestCase):
    def test_audit_rejects_disguised_and_named_paper_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "paper.tex").write_text("paper", encoding="utf-8")
            (root / "payload.bin").write_bytes(b"%PDF-1.7\n")
            findings = audit_repository(root, [Path("paper.tex"), Path("payload.bin")])
            self.assertTrue(any("paper.tex" in finding for finding in findings))
            self.assertTrue(any("tracked PDF artifact" in finding for finding in findings))

    def test_audit_accepts_harness_source_and_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "manifest.json").write_text("{}", encoding="utf-8")
            (root / "harness.py").write_text("pass\n", encoding="utf-8")
            self.assertEqual(
                audit_repository(root, [Path("manifest.json"), Path("harness.py")]), []
            )


class ExtractionTests(unittest.TestCase):
    def test_safe_extract_writes_regular_files_and_marker(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "source.tar"
            content = b"\\documentclass{article}\n"
            with tarfile.open(archive, "w") as output:
                member = tarfile.TarInfo("main.tex")
                member.size = len(content)
                output.addfile(member, io.BytesIO(content))
            target = root / "source"
            safe_extract(archive, target, "main.tex", False)
            self.assertEqual((target / "main.tex").read_bytes(), content)
            self.assertEqual(
                (target / ".latexd-tests-source-sha256").read_text(encoding="ascii").strip(),
                sha256(archive),
            )

    def test_safe_extract_rejects_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "source.tar"
            with tarfile.open(archive, "w") as output:
                member = tarfile.TarInfo("../escape.tex")
                member.size = 1
                output.addfile(member, io.BytesIO(b"x"))
            with self.assertRaisesRegex(ValueError, "unsafe archive member path"):
                safe_extract(archive, root / "source", "main.tex", False)

    def test_safe_extract_rejects_symbolic_links(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "source.tar"
            with tarfile.open(archive, "w") as output:
                member = tarfile.TarInfo("main.tex")
                member.type = tarfile.SYMTYPE
                member.linkname = "/etc/passwd"
                output.addfile(member)
            with self.assertRaisesRegex(ValueError, "unsupported archive member type"):
                safe_extract(archive, root / "source", "main.tex", False)


class SummaryTests(unittest.TestCase):
    def test_summary_does_not_copy_paths_or_extracted_text(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "summary.json"
            write_summary(
                {
                    "strict": True,
                    "cases": [
                        {
                            "arxiv_id": "1706.03762",
                            "title": "Attention Is All You Need",
                            "internal_text": "/private/article.txt",
                            "missing_token_sample": ["copyrighted", "sample"],
                            "metric_findings": [],
                        }
                    ],
                },
                output,
            )
            summary = output.read_text(encoding="utf-8")
            self.assertNotIn("/private/article.txt", summary)
            self.assertNotIn("copyrighted", summary)

    def test_known_findings_allow_improvements_but_reject_new_regressions(self) -> None:
        case = {"allowed_findings": ["build_failed"]}
        self.assertEqual(unexpected_findings(case, {"metric_findings": []}), set())
        self.assertEqual(
            unexpected_findings(case, {"metric_findings": ["timed_out"]}), {"timed_out"}
        )


class RendererBenchmarkTests(unittest.TestCase):
    def test_sample_statistics_reports_average_median_and_spread(self) -> None:
        summary = sample_statistics([10.0, 20.0, 30.0])
        self.assertEqual(summary["mean_ms"], 20.0)
        self.assertEqual(summary["median_ms"], 20.0)
        self.assertEqual(summary["min_ms"], 10.0)
        self.assertEqual(summary["max_ms"], 30.0)
        self.assertAlmostEqual(summary["stddev_ms"], 8.165, places=3)

    def test_cold_runner_requires_each_renderer_to_write_a_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()
            (source / "main.tex").write_text("\\documentclass{article}\n", encoding="utf-8")
            latexd = root / "latexd"
            latexd.write_text(
                """#!/usr/bin/env python3
import pathlib
import sys
if "--version" in sys.argv:
    print("latexd fake")
    raise SystemExit(0)
output = pathlib.Path(sys.argv[sys.argv.index("--output-dir") + 1])
output.mkdir(parents=True, exist_ok=True)
(output / "display-list.pdf").write_bytes(b"%PDF-1.4\\n")
""",
                encoding="utf-8",
            )
            pdflatex = root / "pdflatex"
            pdflatex.write_text(
                """#!/usr/bin/env python3
import pathlib
import sys
if "--version" in sys.argv:
    print("pdfTeX fake")
    raise SystemExit(0)
output = pathlib.Path(sys.argv[sys.argv.index("-output-directory") + 1])
output.mkdir(parents=True, exist_ok=True)
(output / "main.pdf").write_bytes(b"%PDF-1.4\\n")
""",
                encoding="utf-8",
            )
            latexd.chmod(0o755)
            pdflatex.chmod(0o755)
            for renderer, binary in (("latexd", latexd), ("pdflatex", pdflatex)):
                copy = root / f"{renderer}-captured.pdf"
                elapsed_ms, pdf_bytes = run_cold_renderer(
                    renderer, binary, source, "main.tex", "test-case", 10, copy
                )
                self.assertGreater(elapsed_ms, 0)
                self.assertEqual(pdf_bytes, 9)
                self.assertEqual(copy.read_bytes(), b"%PDF-1.4\n")

    def test_benchmark_artifact_contains_metrics_but_not_local_paths_or_text(self) -> None:
        report = {
            "status": "passed",
            "methodology": {"iterations": 3, "warmups": 1},
            "suite": {"latexd_speedup_vs_pdflatex": 2.0},
            "cases": [
                {
                    "title": "A Paper",
                    "status": "passed",
                    "latexd_speedup_vs_pdflatex": 2.0,
                    "renderers": {
                        "latexd": {"mean_ms": 10.0, "samples_ms": [9.0, 10.0, 11.0]},
                        "pdflatex": {"mean_ms": 20.0, "samples_ms": [19.0, 20.0, 21.0]},
                    },
                    "pdf_comparison": {
                        "page_count": {"absolute_delta": 0},
                        "text": {"pdflatex_unique_token_coverage": 0.95},
                        "all_pages_raster": {
                            "mean_ink_iou": 0.1,
                            "min_ink_iou": 0.08,
                        },
                    },
                }
            ],
        }
        with tempfile.TemporaryDirectory() as temporary:
            report_dir = Path(temporary)
            write_benchmark_reports(report, report_dir)
            artifact = (report_dir / "summary.json").read_text(encoding="utf-8")
            markdown = (report_dir / "summary.md").read_text(encoding="utf-8")
            self.assertNotIn("/home/", artifact)
            self.assertNotIn("\\documentclass", artifact)
            self.assertIn("2.000x", markdown)


class PdfDiffTests(unittest.TestCase):
    def test_read_pgm_preserves_whitespace_valued_first_pixel(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "page.pgm"
            path.write_bytes(b"P5\n# generated\n2 1\n255\n" + bytes([32, 255]))
            raster = read_pgm(path)
            self.assertEqual((raster.width, raster.height), (2, 1))
            self.assertEqual(raster.pixels, bytes([32, 255]))

    def test_rasterize_pages_sorts_padded_page_numbers_numerically(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            prefix = Path(temporary) / "paper"
            for page_number, pixel in ((10, 10), (2, 2), (1, 1)):
                (prefix.parent / f"{prefix.name}-{page_number:02}.pgm").write_bytes(
                    b"P5\n1 1\n255\n" + bytes([pixel])
                )
            with patch("pdf_diff.run_pdf_tool", return_value=b""):
                pages = rasterize_pages(Path("paper.pdf"), prefix, 72)

            self.assertEqual([page.pixels for page in pages], [b"\x01", b"\x02", b"\x0a"])

    def test_text_overlap_metrics_uses_pdflatex_as_coverage_baseline(self) -> None:
        metrics = text_overlap_metrics(["a", "b", "b"], ["a", "b", "c"])
        self.assertEqual(metrics["common_unique_token_count"], 2)
        self.assertEqual(metrics["pdflatex_unique_token_coverage"], 0.666667)
        self.assertEqual(metrics["unique_token_jaccard"], 0.666667)

    def test_raster_overlap_metrics_reports_binary_ink_iou(self) -> None:
        latexd = GrayscaleRaster(2, 2, bytes([0, 255, 0, 255]))
        pdflatex = GrayscaleRaster(2, 2, bytes([0, 0, 255, 255]))
        metrics = raster_overlap_metrics(latexd, pdflatex, 245)
        self.assertEqual(metrics["intersection_ink_pixel_count"], 1)
        self.assertEqual(metrics["union_ink_pixel_count"], 3)
        self.assertEqual(metrics["ink_iou"], 0.333333)
        self.assertEqual(metrics["binary_differing_pixel_ratio"], 0.5)

    def test_pdf_comparison_gate_reports_each_failed_threshold(self) -> None:
        comparison = {
            "page_count": {"absolute_delta": 3},
            "text": {"pdflatex_unique_token_coverage": 0.8},
            "all_pages_raster": {"mean_ink_iou": 0.04, "min_ink_iou": 0.04},
        }
        thresholds = {
            "max_page_count_delta": 2,
            "min_text_token_coverage": 0.9,
            "min_page_ink_iou": 0.05,
            "min_mean_page_ink_iou": 0.06,
        }
        self.assertEqual(
            evaluate_pdf_comparison(comparison, thresholds),
            [
                "page_count_delta_exceeded",
                "text_token_coverage_below_threshold",
                "page_ink_iou_below_threshold",
                "mean_page_ink_iou_below_threshold",
            ],
        )


if __name__ == "__main__":
    unittest.main()
