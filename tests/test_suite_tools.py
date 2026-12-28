from __future__ import annotations

import io
import itertools
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from audit_repository import audit_repository  # noqa: E402
from baseline_known_findings import (  # noqa: E402
    apply_known_findings,
    choose_fingerprints,
    load_report_cases,
    stable_diagnostic_fingerprint,
)
from fetch_corpus import safe_extract, sha256  # noqa: E402
from manifest import (  # noqa: E402
    ManifestError,
    read_manifest,
    select_cases,
    select_shard,
    validate_manifest,
)
from oracle_details import first_page_raster, text_regions  # noqa: E402
from pdf_diff import (  # noqa: E402
    CITATION_NUMBERS,
    citation_number_metrics,
    GrayscaleRaster,
    compare_pdfs,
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
from run_suite import (  # noqa: E402
    classify_render_mode,
    evaluate_case_fidelity,
    main as run_suite,
    unexpected_findings,
    write_summary,
)


class ManifestTests(unittest.TestCase):
    def test_repository_manifest_is_valid_and_separates_smoke_tier(self) -> None:
        payload = read_manifest(ROOT / "corpus" / "famous-arxiv-non-cc0.json")
        smoke = select_cases(payload, "smoke", set())
        full = select_cases(payload, "full", set())
        self.assertEqual(len(full), 100)
        self.assertEqual(len(smoke), 10)
        self.assertLess(len(smoke), len(full))
        self.assertEqual(
            payload["coverage_contract"]["field_counts"],
            {
                field: sum(case["field"] == field for case in full)
                for field in payload["coverage_contract"]["field_counts"]
            },
        )
        self.assertGreaterEqual(len({case["field"] for case in full}), 14)
        self.assertGreaterEqual(len({case["field"] for case in smoke}), 8)
        self.assertTrue(all(case["redistribution"] == "remote_only" for case in full))

    def test_repository_manifest_has_no_execution_failure_baselines(self) -> None:
        payload = read_manifest(ROOT / "corpus" / "famous-arxiv-non-cc0.json")
        forbidden_findings = {
            "build_failed",
            "process_failed",
            "resource_exhausted",
            "timed_out",
        }

        for case in payload["cases"]:
            with self.subTest(arxiv_id=case["arxiv_id"]):
                self.assertTrue(
                    forbidden_findings.isdisjoint(case.get("allowed_findings", []))
                )
                self.assertNotIn("allowed_build_failure_diagnostics", case)

    def test_repository_manifest_gates_render_mode_and_measured_fidelity(self) -> None:
        payload = read_manifest(ROOT / "corpus" / "famous-arxiv-non-cc0.json")
        cases = payload["cases"]
        calibrated = [case for case in cases if case["fidelity_profile"] == "calibrated"]
        self.assertGreaterEqual(len(calibrated), 7)
        self.assertTrue(all("expected_render_mode" in case for case in calibrated))
        self.assertTrue(
            all(
                all(
                    field in case
                    for field in (
                        "min_pdflatex_unique_token_coverage",
                        "min_latexd_unique_token_coverage",
                        "min_unique_token_jaccard",
                        "min_mean_page_ink_iou",
                    )
                )
                for case in calibrated
            )
        )
        # The single-page floor exists only where a reviewer set it by hand.
        self.assertEqual(
            [case["arxiv_id"] for case in cases if "min_page_ink_iou" in case],
            ["1406.2661", "1412.6980", "1512.03385", "1706.03762", "1810.04805"],
        )

    def test_full_corpus_partitions_into_ten_stable_equal_shards(self) -> None:
        payload = read_manifest(ROOT / "corpus" / "famous-arxiv-non-cc0.json")
        full = select_cases(payload, "full", set())
        shards = [select_shard(full, index, 10) for index in range(10)]
        self.assertTrue(all(len(shard) == 10 for shard in shards))
        flattened = [case["arxiv_id"] for shard in shards for case in shard]
        self.assertCountEqual(flattened, [case["arxiv_id"] for case in full])
        self.assertEqual(
            [case["arxiv_id"] for case in select_shard(full, 0, 10)],
            [case["arxiv_id"] for case in full[::10]],
        )

    def test_sharding_rejects_invalid_or_empty_partition(self) -> None:
        cases = [{"arxiv_id": "one"}, {"arxiv_id": "two"}]
        with self.assertRaisesRegex(ManifestError, "shard_count"):
            select_shard(cases, 0, 0)
        with self.assertRaisesRegex(ManifestError, "shard_index"):
            select_shard(cases, 2, 2)
        with self.assertRaisesRegex(ManifestError, "contains no cases"):
            select_shard(cases, 2, 3)

    def test_manifest_rejects_unpinned_or_redistributable_artifact(self) -> None:
        payload = json.loads(
            (ROOT / "corpus" / "famous-arxiv-non-cc0.json").read_text(encoding="utf-8")
        )
        payload["cases"][0]["redistribution"] = "vendored"
        payload["cases"][0]["source_url"] = "https://arxiv.org/e-print/1706.03762"
        with self.assertRaises(ManifestError):
            validate_manifest(payload)

    def test_manifest_rejects_coverage_contract_drift(self) -> None:
        payload = json.loads(
            (ROOT / "corpus" / "famous-arxiv-non-cc0.json").read_text(encoding="utf-8")
        )
        payload["cases"].pop()
        with self.assertRaisesRegex(ManifestError, "requires exactly 100 cases"):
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

    def test_licensed_manifest_accepts_optional_fidelity_contract(self) -> None:
        payload = json.loads(
            (ROOT / "corpus" / "famous-arxiv-non-cc0.json").read_text(encoding="utf-8")
        )
        payload["cases"][0].update(
            {
                "expected_render_mode": "semantic_layout",
                "min_pdflatex_unique_token_coverage": 0.8,
                "min_latexd_unique_token_coverage": 0.7,
                "min_unique_token_jaccard": 0.6,
                "min_page_ink_iou": 0.05,
                "min_mean_page_ink_iou": 0.1,
            }
        )
        validate_manifest(payload)

    def test_licensed_manifest_rejects_invalid_optional_fidelity_threshold(self) -> None:
        payload = json.loads(
            (ROOT / "corpus" / "famous-arxiv-non-cc0.json").read_text(encoding="utf-8")
        )
        payload["cases"][0]["min_latexd_unique_token_coverage"] = 1.01
        with self.assertRaisesRegex(
            ManifestError, "min_latexd_unique_token_coverage must be between 0 and 1"
        ):
            validate_manifest(payload)

    def test_licensed_manifest_rejects_unknown_expected_render_mode(self) -> None:
        payload = json.loads(
            (ROOT / "corpus" / "famous-arxiv-non-cc0.json").read_text(encoding="utf-8")
        )
        payload["cases"][0]["expected_render_mode"] = "looks_close_enough"
        with self.assertRaisesRegex(ManifestError, "unexpected expected_render_mode"):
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


def raw_raster(**changes) -> dict[str, object]:
    """The first-page part of a raw oracle report, with a path that must not be exported."""
    return {
        "oracle_first_page_raster": "/private/oracle.png",
        "oracle_first_page_raster_smoke": {
            "width_px": 612, "height_px": 792, "non_white_pixel_count": 90, "non_white_bbox": None,
        },
        "internal_first_page_raster_smoke": {
            "width_px": 612, "height_px": 792, "non_white_pixel_count": 45, "non_white_bbox": None,
        },
        "first_page_raster_gross": {
            "status": "pass", "page_size_matches": True,
            "internal_to_oracle_ink_bbox_ratio": 0.75, "internal_to_oracle_ink_pixel_ratio": 0.5,
            **changes,
        },
    }


def raw_regions(**changes) -> dict[str, object]:
    """The region part of a raw oracle report, with text samples that must not be exported."""
    entry = {
        "kind": "caption", "token_count": 7, "unique_token_count": 5, "common_unique_token_count": 4,
        "normalized_token_count": 7, "normalized_unique_token_count": 6,
        "normalized_common_unique_token_count": 6, "common_unique_token_ratio": 0.8,
        "extra_token_sample": ["secret"], **changes,
    }
    return {
        "internal_document_ir": "/private/document-ir.json", "ir_structure_slices": [entry],
        "oracle_unique_token_count": 20, "oracle_normalized_unique_token_count": 18,
    }


class OracleReportTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "Cargo.toml").touch()
        self.case = {"arxiv_id": "1406.2661", "version": "v1", "metric_findings": []}
        self.report = self.root / "raw" / self.case["arxiv_id"] / "report.json"
        self.report.parent.mkdir(parents=True)
        self.previous = json.dumps({"cases": [self.case]}).encode()
        self.report.write_bytes(self.previous)

    def invoke(self, payload: bytes | None, *, return_code: int = 0) -> None:
        argv = [
            "run_suite.py", "--latexd", str(self.root), "--report-dir", str(self.root),
            "--no-fetch", "--case", self.case["arxiv_id"],
        ]
        with (
            patch.object(sys, "argv", argv),
            patch("run_suite.shutil.which", return_value="poppler"),
            patch("run_suite.subprocess.run"),
            patch("run_suite.subprocess.Popen") as start,
            patch("run_suite.evaluate_case_fidelity", side_effect=AssertionError("unexpected PDF read")),
            patch("builtins.print"),
        ):
            def finish(timeout):
                env = start.call_args.kwargs["env"]
                path = Path(env["LATEXD_ARXIV_ORACLE_REPORT_DIR"]) / env["LATEXD_ARXIV_ORACLE_REPORT_FILE"]
                self.assertFalse(path.exists())
                if payload is not None:
                    path.write_bytes(payload)
                return return_code

            start.return_value.wait.side_effect = finish
            run_suite()

    def test_zero_tests_or_invalid_report_cannot_pass_using_previous_success(self) -> None:
        case = self.case
        identity = {"arxiv_id": case["arxiv_id"], "version": case["version"]}
        invalid = [
            None, b"{", b"\xff", b"[]", b"{}", b'{"cases":[]}', b'{"cases":[null]}',
            json.dumps({"cases": [case, case]}).encode(),
        ]
        for entry in (
            {**case, "arxiv_id": "1706.03762"}, {**case, "version": "v2"},
            identity, {**case, "metric_findings": "build_failed"},
            {**case, "metric_findings": [None]}, {**case, "internal_diagnostics": {}},
            {**case, "metric_findings": ["/private/source.tex"]},
            {**case, "oracle_page_count": "/private/source.tex"},
            {**case, "normalized_common_unique_token_ratio": ["/private/source.tex"]},
            {**case, "page_count_within_tolerance": "/private/source.tex"},
            {**case, **raw_raster(status="/private/source.tex")},
            {**case, **raw_raster(status="page_size_mismatch")},
            {**case, **raw_raster(internal_to_oracle_ink_pixel_ratio="/private/source.tex")},
            {**case, **raw_raster(), "internal_first_page_raster_smoke": None},
            {**case, **raw_regions(kind="/private/source.tex")},
            {**case, **raw_regions(unique_token_count="/private/source.tex")},
            {**case, **raw_regions(), "oracle_unique_token_count": None},
        ):
            invalid.append(json.dumps({"cases": [entry]}).encode())
        for payload in invalid:
            with self.subTest(payload=payload):
                with self.assertRaisesRegex(SystemExit, "1406.2661: process_failed"):
                    self.invoke(payload)
                summaries, _ = load_report_cases(self.root)
                self.assertEqual(summaries[case["arxiv_id"]]["metric_findings"], ["process_failed"])
                self.assertEqual(self.report.read_bytes(), self.previous)
        self.assertEqual(
            unexpected_findings({"allowed_findings": ["process_failed"]}, summaries[case["arxiv_id"]]),
            {"process_failed"},
        )

    def test_raster_cause_keeps_status_sizes_and_ratios_only(self) -> None:
        self.assertEqual(
            first_page_raster(raw_raster()),
            {
                "status": "pass", "latexd_width_pt": 612, "latexd_height_pt": 792,
                "oracle_width_pt": 612, "oracle_height_pt": 792,
                "ink_bbox_ratio": 0.75, "ink_pixel_ratio": 0.5,
            },
        )
        # A failed build has no raster. The key stays, so that a reader sees the gap.
        self.assertIsNone(first_page_raster({**raw_raster(), "first_page_raster_gross": None}))

    def test_region_counts_leave_the_text_samples_behind(self) -> None:
        self.assertEqual(
            text_regions(raw_regions()),
            {
                "oracle_unique_token_count": 20, "oracle_normalized_unique_token_count": 18,
                "regions": {
                    "caption": {
                        "token_count": 7, "unique_token_count": 5, "common_unique_token_count": 4,
                        "normalized_token_count": 7, "normalized_unique_token_count": 6,
                        "normalized_common_unique_token_count": 6,
                    }
                },
            },
        )
        # An included PDF is a Document IR without text. A failed build has no Document IR.
        self.assertEqual(text_regions({**raw_regions(), "ir_structure_slices": []})["regions"], {})
        self.assertIsNone(text_regions({"internal_document_ir": None, "ir_structure_slices": []}))
        repeated = raw_regions()
        repeated["ir_structure_slices"] *= 2
        with self.assertRaisesRegex(ValueError, "duplicate"):
            text_regions(repeated)

    def test_only_successful_invocation_publishes_matching_raw_diagnostics(self) -> None:
        failure = {**self.case, "metric_findings": ["build_failed"], "internal_diagnostics": ["missing.sty"]}
        fresh = json.dumps({"cases": [failure]}).encode()
        with self.assertRaisesRegex(SystemExit, "1406.2661: process_failed"):
            self.invoke(fresh, return_code=1)
        self.assertEqual(self.report.read_bytes(), self.previous)
        with self.assertRaisesRegex(SystemExit, "1406.2661: build_failed"):
            self.invoke(fresh)
        self.assertEqual(self.report.read_bytes(), fresh)
        self.assertEqual(list(self.root.rglob("report.json")), [self.report])
        _, diagnostics = load_report_cases(self.root)
        self.assertEqual(diagnostics, {"1406.2661": ["missing.sty"]})

    def test_failed_build_cannot_supply_harness_metrics_or_metadata(self) -> None:
        failure = {
            **self.case, "metric_findings": ["build_failed"], "title": "secret",
            "pdf_comparison": {"text": {"excerpt": "secret"}}, "render_mode": "secret",
            "unexpected_findings": [],
        }
        with self.assertRaisesRegex(SystemExit, "1406.2661: build_failed"):
            self.invoke(json.dumps({"cases": [failure]}).encode())
        text = (self.root / "summary.json").read_text(encoding="utf-8")
        self.assertNotIn("secret", text)
        case = json.loads(text)["cases"][0]
        self.assertIsNone(case["pdf_comparison"])
        self.assertEqual(case["unexpected_findings"], ["build_failed"])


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
                            "field": "natural_language_processing",
                            "primary_category": "cs.CL",
                            "fidelity_profile": "calibrated",
                            "internal_text": "/private/article.txt",
                            "missing_token_sample": ["copyrighted", "sample"],
                            "render_mode": "semantic_layout",
                            "expected_render_mode": "semantic_layout",
                            "first_page_raster": first_page_raster(raw_raster()),
                            "pdf_comparison": {
                                "text": {
                                    "pdflatex_unique_token_coverage": 0.8,
                                    "latexd_unique_token_coverage": 0.7,
                                    "unique_token_jaccard": 0.6,
                                },
                                "all_pages_raster": {
                                    "dpi": 36,
                                    "mean_ink_iou": 0.15,
                                    "min_ink_iou": 0.1,
                                    "pages": [{"page_number": 1, "ink_iou": 0.1}],
                                },
                            },
                            "metric_findings": [],
                        }
                    ],
                },
                output,
            )
            summary = output.read_text(encoding="utf-8")
            self.assertNotIn("/private/article.txt", summary)
            self.assertNotIn("copyrighted", summary)
            parsed = json.loads(summary)
            summary_case = parsed["cases"][0]
            self.assertEqual(summary_case["render_mode"], "semantic_layout")
            self.assertEqual(summary_case["field"], "natural_language_processing")
            self.assertEqual(summary_case["first_page_raster"]["ink_pixel_ratio"], 0.5)
            self.assertEqual(
                summary_case["pdf_comparison"]["text"]["latexd_unique_token_coverage"],
                0.7,
            )
            self.assertEqual(
                summary_case["pdf_comparison"]["all_pages_raster"]["pages"][0]["ink_iou"],
                0.1,
            )

    def test_known_findings_allow_improvements_but_reject_new_regressions(self) -> None:
        case = {"allowed_findings": ["build_failed"]}
        self.assertEqual(unexpected_findings(case, {"metric_findings": []}), set())
        self.assertEqual(
            unexpected_findings(case, {"metric_findings": ["timed_out"]}), {"timed_out"}
        )

    def test_known_finding_baseline_uses_rarest_build_diagnostic(self) -> None:
        diagnostics = {
            "one": ["font", "package common.sty", "unique-one"],
            "two": ["font", "package common.sty", "unique-two-longer"],
        }
        self.assertEqual(
            choose_fingerprints(diagnostics),
            {"one": "unique-one", "two": "unique-two-longer"},
        )

    def test_known_finding_fingerprint_removes_run_specific_values(self) -> None:
        self.assertEqual(
            stable_diagnostic_fingerprint(
                "failed to read /tmp/.tmpAbCd/project/main.tex: invalid UTF-8"
            ),
            "main.tex: invalid UTF-8",
        )
        self.assertEqual(
            stable_diagnostic_fingerprint(
                "TeX expansion resource limit exceeded after 123 tokens with 456 pending items"
            ),
            "TeX expansion resource limit exceeded",
        )

    def test_known_finding_baseline_rejects_calibrated_regressions(self) -> None:
        payload = json.loads(
            (ROOT / "corpus" / "famous-arxiv-non-cc0.json").read_text(encoding="utf-8")
        )
        reports = {
            case["arxiv_id"]: {"metric_findings": []} for case in payload["cases"]
        }
        calibrated = next(
            case for case in payload["cases"] if case["fidelity_profile"] == "calibrated"
        )
        reports[calibrated["arxiv_id"]]["metric_findings"] = ["timed_out"]
        with self.assertRaisesRegex(ValueError, "calibrated case has findings"):
            apply_known_findings(payload, reports, {})
        calibrated["allowed_findings"] = ["sparse_page"]
        reports[calibrated["arxiv_id"]]["metric_findings"] = ["sparse_page", "timed_out"]
        with self.assertRaisesRegex(ValueError, r"calibrated case has findings \['timed_out'\]"):
            apply_known_findings(payload, reports, {})

    def test_known_finding_baseline_preserves_calibrated_contract(self) -> None:
        payload = json.loads(
            (ROOT / "corpus" / "famous-arxiv-non-cc0.json").read_text(encoding="utf-8")
        )
        calibrated = next(
            case for case in payload["cases"] if case["fidelity_profile"] == "calibrated"
        )
        calibrated["allowed_findings"] = ["sparse_page", "timed_out"]
        for findings in ([], ["sparse_page"]):
            reports = {
                case["arxiv_id"]: {"metric_findings": []} for case in payload["cases"]
            }
            reports[calibrated["arxiv_id"]]["metric_findings"] = findings
            apply_known_findings(payload, reports, {})
            self.assertEqual(calibrated["allowed_findings"], ["sparse_page", "timed_out"])

    def test_render_mode_classification_uses_document_ir_blocks(self) -> None:
        fixtures = {
            "semantic_layout": [{"kind": "paragraph"}, {"kind": "graphic"}],
            "included_pdf_passthrough": [
                {"kind": "included_pdf_page"},
                {"kind": "included_pdf_page"},
            ],
            "mixed": [{"kind": "paragraph"}, {"kind": "included_pdf_page"}],
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for expected, blocks in fixtures.items():
                with self.subTest(expected=expected):
                    path = root / f"{expected}.json"
                    path.write_text(json.dumps({"schema_version": 1, "blocks": blocks}))
                    self.assertEqual(classify_render_mode(path), expected)

    def test_case_fidelity_runs_low_dpi_diff_and_gates_expected_mode(self) -> None:
        comparison = {
            "page_count": {"absolute_delta": 0},
            "text": {
                "pdflatex_unique_token_coverage": 0.8,
                "latexd_unique_token_coverage": 0.7,
                "unique_token_jaccard": 0.6,
            },
            "all_pages_raster": {"mean_ink_iou": 0.1, "min_ink_iou": 0.05},
        }
        case = {
            "expected_render_mode": "semantic_layout",
            "min_pdflatex_unique_token_coverage": 0.9,
            "min_latexd_unique_token_coverage": 0.8,
            "min_unique_token_jaccard": 0.7,
            "min_page_ink_iou": 0.06,
            "min_mean_page_ink_iou": 0.11,
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            internal_pdf = root / "internal.pdf"
            oracle_pdf = root / "oracle.pdf"
            internal_pdf.touch()
            oracle_pdf.touch()
            document_ir = root / "document-ir.json"
            document_ir.write_text(json.dumps({"blocks": [{"kind": "paragraph"}]}))
            report = {
                "internal_pdf": str(internal_pdf),
                "oracle_pdf": str(oracle_pdf),
                "internal_document_ir": str(document_ir),
                "metric_findings": ["existing_finding"],
            }
            with patch("run_suite.compare_pdfs", return_value=comparison) as compare:
                result = evaluate_case_fidelity(case, report, raster_dpi=36)

        compare.assert_called_once_with(
            internal_pdf, oracle_pdf, raster_dpi=36, page_alignment=True, page_checks=True,
            citation_numbers=True,
        )
        self.assertEqual(result["render_mode"], "semantic_layout")
        self.assertEqual(result["expected_render_mode"], "semantic_layout")
        self.assertEqual(
            result["metric_findings"],
            [
                "existing_finding",
                "pdflatex_unique_token_coverage_below_threshold",
                "latexd_unique_token_coverage_below_threshold",
                "unique_token_jaccard_below_threshold",
                "page_ink_iou_below_threshold",
                "mean_page_ink_iou_below_threshold",
            ],
        )

    def test_case_fidelity_reports_passthrough_as_render_mode_mismatch(self) -> None:
        comparison = {
            "page_count": {"absolute_delta": 0},
            "text": {
                "pdflatex_unique_token_coverage": 1.0,
                "latexd_unique_token_coverage": 1.0,
                "unique_token_jaccard": 1.0,
            },
            "all_pages_raster": {"mean_ink_iou": 1.0, "min_ink_iou": 1.0},
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            internal_pdf = root / "internal.pdf"
            oracle_pdf = root / "oracle.pdf"
            internal_pdf.touch()
            oracle_pdf.touch()
            document_ir = root / "document-ir.json"
            document_ir.write_text(
                json.dumps({"blocks": [{"kind": "included_pdf_page"}]})
            )
            report = {
                "internal_pdf": str(internal_pdf),
                "oracle_pdf": str(oracle_pdf),
                "internal_document_ir": str(document_ir),
                "metric_findings": [],
            }
            with patch("run_suite.compare_pdfs", return_value=comparison):
                result = evaluate_case_fidelity(
                    {"expected_render_mode": "semantic_layout"}, report, raster_dpi=24
                )

        self.assertEqual(result["render_mode"], "included_pdf_passthrough")
        self.assertEqual(result["metric_findings"], ["render_mode_mismatch"])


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
            # Run real child processes without relying on POSIX shebang execution.
            run = subprocess.run

            def run_python(command, **kwargs):
                return run([sys.executable, *command], **kwargs)

            for renderer, flag, filename in (
                ("latexd", "--output-dir", "display-list.pdf"),
                ("pdflatex", "-output-directory", "main.pdf"),
            ):
                with (
                    self.subTest(renderer=renderer),
                    patch("run_renderer_benchmark.subprocess.run", side_effect=run_python),
                ):
                    binary = root / f"{renderer}.py"
                    binary.write_text(
                        "import pathlib, sys\n"
                        f"output = pathlib.Path(sys.argv[sys.argv.index({flag!r}) + 1])\n"
                        f"(output / {filename!r}).write_bytes(b'%PDF-1.4\\n')\n",
                        encoding="utf-8",
                    )
                    copy = root / f"{renderer}-captured.pdf"
                    elapsed_ms, pdf_bytes = run_cold_renderer(
                        renderer, binary, source, "main.tex", "test-case", 10, copy
                    )
                    self.assertGreater(elapsed_ms, 0)
                    self.assertEqual(pdf_bytes, 9)
                    self.assertEqual(copy.read_bytes(), b"%PDF-1.4\n")
                    binary.write_text("pass\n", encoding="utf-8")
                    with self.assertRaisesRegex(RuntimeError, "did not produce a PDF"):
                        run_cold_renderer(renderer, binary, source, "main.tex", "test-case", 10)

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
                pages = list(rasterize_pages(Path("paper.pdf"), prefix, 72))

            self.assertEqual([page.pixels for page in pages], [b"\x01", b"\x02", b"\x0a"])

    def test_citation_numbers_are_removed_from_both_sides_and_counted(self) -> None:
        cases = {
            "as shown [12]. next": ("as shown  . next", 1),
            "[1, 2] and [3\u20135,\n11] and [7;8]": ("  and   and  ", 3),
            # Years, intervals from zero, sizes and author-year labels are text.
            "in [2019] on [0, 1] with [1024] by [smith 20] and [a1]": (None, 0),
        }
        for text, (expected, count) in cases.items():
            with self.subTest(text=text):
                changed, found = CITATION_NUMBERS.subn(" ", text)
                self.assertEqual(found, count)
                self.assertEqual(changed, text if expected is None else expected)

        metrics = citation_number_metrics("alpha [1] beta 7 [9]", "alpha [2, 3] beta 7")
        self.assertEqual((metrics["latexd_citation_count"], metrics["pdflatex_citation_count"]), (2, 1))
        self.assertEqual(metrics["text_without_numbers"]["unique_token_jaccard"], 1.0)
        self.assertEqual(metrics["text_without_numbers"]["latexd_token_count"], 3)
        raw = text_overlap_metrics(["alpha", "1", "beta", "7", "9"], ["alpha", "2", "3", "beta", "7"])
        self.assertLess(raw["unique_token_jaccard"], 0.5)

    def test_text_overlap_metrics_uses_pdflatex_as_coverage_baseline(self) -> None:
        metrics = text_overlap_metrics(["a", "b", "extra"], ["a", "b", "c", "d"])
        self.assertEqual(metrics["common_unique_token_count"], 2)
        self.assertEqual(metrics["pdflatex_unique_token_coverage"], 0.5)
        self.assertEqual(metrics["latexd_unique_token_coverage"], 0.666667)
        self.assertEqual(metrics["unique_token_jaccard"], 0.4)

    def test_compare_pdfs_uses_requested_dpi_for_every_common_page(self) -> None:
        latexd_pages = [GrayscaleRaster(1, 1, bytes([0])) for _ in range(3)]
        pdflatex_pages = [GrayscaleRaster(1, 1, bytes([0])) for _ in range(2)]
        with (
            patch("pdf_diff.pdf_page_count", side_effect=[3, 2]),
            patch(
                "pdf_diff.rasterize_pages", side_effect=[latexd_pages, pdflatex_pages]
            ) as rasterize,
            patch("pdf_diff.normalized_pdf_tokens", side_effect=[["same"], ["same"]]),
        ):
            comparison = compare_pdfs(
                Path("latexd.pdf"), Path("pdflatex.pdf"), raster_dpi=24
            )

        self.assertEqual(rasterize.call_args_list[0].args[2], 24)
        self.assertEqual(rasterize.call_args_list[1].args[2], 24)
        self.assertEqual(comparison["all_pages_raster"]["common_page_count"], 2)
        self.assertEqual(comparison["all_pages_raster"]["unmatched_page_count"], 1)
        self.assertEqual(comparison["all_pages_raster"]["mean_ink_iou_including_unmatched"], 0.666667)
        self.assertEqual(len(comparison["all_pages_raster"]["pages"]), 2)

    def test_raster_overlap_metrics_reports_binary_ink_iou(self) -> None:
        latexd = GrayscaleRaster(2, 2, bytes([0, 255, 0, 255]))
        pdflatex = GrayscaleRaster(2, 2, bytes([0, 0, 255, 255]))
        metrics = raster_overlap_metrics(latexd, pdflatex, 245)
        self.assertEqual(metrics["intersection_ink_pixel_count"], 1)
        self.assertEqual(metrics["union_ink_pixel_count"], 3)
        self.assertEqual(metrics["ink_iou"], 0.333333)
        self.assertEqual(metrics["binary_differing_pixel_ratio"], 0.5)

    def test_binary_metrics_match_white_padded_pixel_sets(self) -> None:
        def page(width, height):
            values = bytes([0, 244, 245, 255, 77, 23, 40])
            return GrayscaleRaster(width, height, (values * 4)[: width * height])

        def ink(raster, threshold):
            return {
                (i % raster.width, i // raster.width)
                for i, pixel in enumerate(raster.pixels)
                if pixel < threshold
            }

        for a, b, c, d in itertools.product(range(1, 5), repeat=4):
            left, right = page(a, b), page(c, d)
            for threshold in (0, 1, 245, 255):
                u, v = ink(left, threshold), ink(right, threshold)
                metrics = raster_overlap_metrics(left, right, threshold)
                self.assertEqual(metrics["latexd_ink_pixel_count"], len(u))
                self.assertEqual(metrics["pdflatex_ink_pixel_count"], len(v))
                self.assertEqual(metrics["intersection_ink_pixel_count"], len(u & v))
                self.assertEqual(metrics["union_ink_pixel_count"], len(u | v))
                self.assertEqual(metrics["binary_differing_pixel_count"], len(u ^ v))

    def test_missing_or_duplicate_raster_index_fails_even_when_total_matches(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for i, names in enumerate((("1", "3"), ("1", "01"))):
                prefix = root / f"doc{i}"
                for name in names:
                    (root / f"doc{i}-{name}.pgm").write_bytes(b"P5\n1 1\n255\nX")
                with (
                    patch("pdf_diff.run_pdf_tool"),
                    self.assertRaisesRegex(RuntimeError, "page numbers"),
                ):
                    list(rasterize_pages(Path("paper.pdf"), prefix, 72, expected_pages=2))

    def test_unmatched_tail_is_decoded_and_old_artifacts_cannot_fill_a_gap(self) -> None:
        def render(command):
            prefix = Path(command[-1])
            prefix.with_name(prefix.name + "-1.pgm").write_bytes(b"P5\n1 1\n255\nX")
            if prefix.name == "latexd" and broken_tail:
                prefix.with_name("latexd-2.pgm").write_bytes(b"P5\n1 1\n255\n")

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            stale = output / "latexd-2.pgm"
            stale.write_bytes(b"P5\n1 1\n255\nX")
            for broken_tail, error in ((False, RuntimeError), (True, ValueError)):
                with (
                    patch("pdf_diff.pdf_page_count", side_effect=[2, 1]),
                    patch("pdf_diff.run_pdf_tool", side_effect=render),
                    self.assertRaises(error),
                ):
                    compare_pdfs(Path("a.pdf"), Path("b.pdf"), artifact_dir=output)
                self.assertEqual(stale.read_bytes(), b"P5\n1 1\n255\nX")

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

    def test_pdf_comparison_gate_reports_precision_recall_and_jaccard_separately(self) -> None:
        comparison = {
            "page_count": {"absolute_delta": 0},
            "text": {
                "pdflatex_unique_token_coverage": 0.79,
                "latexd_unique_token_coverage": 0.69,
                "unique_token_jaccard": 0.59,
            },
            "all_pages_raster": {"mean_ink_iou": 1.0, "min_ink_iou": 1.0},
        }
        thresholds = {
            "min_pdflatex_unique_token_coverage": 0.8,
            "min_latexd_unique_token_coverage": 0.7,
            "min_unique_token_jaccard": 0.6,
        }
        self.assertEqual(
            evaluate_pdf_comparison(comparison, thresholds),
            [
                "pdflatex_unique_token_coverage_below_threshold",
                "latexd_unique_token_coverage_below_threshold",
                "unique_token_jaccard_below_threshold",
            ],
        )


if __name__ == "__main__":
    unittest.main()
