from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from aggregate_corpus import aggregate, main, markdown  # noqa: E402
from manifest import read_manifest, select_cases  # noqa: E402
from oracle_details import METHOD as ORACLE_DETAILS  # noqa: E402
from page_alignment import METHOD, alignment_metrics  # noqa: E402
from page_checks import METHOD as PAGE_CHECKS, page_checks  # noqa: E402
from pdf_diff import CITATION_METHOD  # noqa: E402
from run_suite import DEFAULT_MANIFEST, checkout_revision, manifest_digest, write_summary  # noqa: E402


def region(tokens: int, unique: int, common: int) -> dict:
    return {
        f"{prefix}{name}_count": value for prefix in ("", "normalized_")
        for name, value in (("token", tokens), ("unique_token", unique), ("common_unique_token", common))
    }


def checks(latexd: list[int], pdflatex: list[int], overflow: list[int] | None = None) -> dict:
    return page_checks(
        {"latexd": latexd, "pdflatex": pdflatex},
        {"latexd": overflow or [0] * len(latexd), "pdflatex": [0] * len(pdflatex)},
    )


def measured(case: dict) -> dict:
    return {
        "arxiv_id": case["arxiv_id"],
        "version": case["version"],
        "internal_page_count": 2,
        "oracle_page_count": 2,
        "render_mode": case.get("expected_render_mode", "semantic_layout"),
        "metric_findings": [],
        "unexpected_findings": [],
        "first_page_raster": {
            "status": "pass", "latexd_width_pt": 612, "latexd_height_pt": 792,
            "oracle_width_pt": 612, "oracle_height_pt": 792,
            "ink_bbox_ratio": 0.98, "ink_pixel_ratio": 1.25,
        },
        "text_regions": {
            "oracle_unique_token_count": 10, "oracle_normalized_unique_token_count": 9,
            "regions": {"body": region(12, 8, 6), "references": region(4, 4, 1)},
        },
        "pdf_comparison": {
            "page_count": {"latexd": 2, "pdflatex": 2, "absolute_delta": 0},
            "text": {
                "pdflatex_unique_token_coverage": 1.0,
                "latexd_unique_token_coverage": 1.0,
                "unique_token_jaccard": 1.0,
                "latexd_token_count": 18, "pdflatex_token_count": 18,
                "latexd_unique_token_count": 9, "pdflatex_unique_token_count": 9,
            },
            "citation_numbers": {
                "latexd_citation_count": 2, "pdflatex_citation_count": 1,
                "text_without_numbers": {
                    "pdflatex_unique_token_coverage": 1.0,
                    "latexd_unique_token_coverage": 1.0,
                    "unique_token_jaccard": 1.0,
                    "latexd_token_count": 15, "pdflatex_token_count": 17,
                    "latexd_unique_token_count": 9, "pdflatex_unique_token_count": 9,
                },
            },
            "page_checks": checks([50, 50], [50, 50]),
            "all_pages_raster": {
                "dpi": 36, "common_page_count": 2, "unmatched_page_count": 0,
                "min_ink_iou": 1.0, "mean_ink_iou": 1.0, "mean_ink_iou_including_unmatched": 1.0,
                "pages": [
                    {"page_number": number, "ink_iou": 1.0,
                     "latexd_ink_pixel_count": 50, "pdflatex_ink_pixel_count": 50}
                    for number in (1, 2)
                ],
            },
        },
    }


class CorpusCoverageTests(unittest.TestCase):
    def setUp(self):
        self.manifest = read_manifest(DEFAULT_MANIFEST)
        self.cases = select_cases(self.manifest, "full", set())
        self.run = {
            "tier": "full",
            "latexd_revision": "a" * 40,
            "suite_revision": "b" * 40,
            "manifest_sha256": manifest_digest(self.manifest),
            "raster_dpi": 36,
            "page_checks": PAGE_CHECKS,
            "citation_numbers": CITATION_METHOD,
            "oracle_details": ORACLE_DETAILS,
            "case_timeout_seconds": 300,
            "memory_limit_mib": 3072,
        }
        self.shards = [
            {
                "schema_version": 1, "run": dict(self.run), "shard_count": 10, "shard_index": index,
                "cases": [measured(case) for case in self.cases[index::10]],
            }
            for index in range(10)
        ]
        self.first = self.shards[0]["cases"][0]

    def merge(self, *rechecks):
        return aggregate(self.manifest, "full", self.shards, list(rechecks))

    def enable_alignment(self):
        for shard in self.shards:
            shard["run"]["page_alignment"] = METHOD
            for row in shard["cases"]:
                comparison = row["pdf_comparison"]
                comparison["page_alignment"] = {"status": "insufficient_evidence"}
        case = self.first["pdf_comparison"]
        pairs = [{
            "latexd_page": 1, "pdflatex_page": 2, "text_dice": 0.8, "ink_iou": 0.6,
            "latexd_word_pairs": 5, "pdflatex_word_pairs": 5, "shared_word_pairs": 4,
        }]
        case["page_alignment"] = {"status": "ok", "pairs": pairs, **alignment_metrics(pairs, 2, 2)}
        return case["page_alignment"]

    def test_alignment_statistics_separate_unscored_papers_and_count_both_gaps(self):
        diagnostic = self.enable_alignment()
        diagnostic["pairs"][0]["debug"] = "private excerpt"
        result = self.merge()
        totals = result["summary"]["page_alignment"]
        self.assertEqual(totals["scored"], 1)
        self.assertEqual(totals["unavailable"], 99)
        self.assertEqual(totals["paired_pages"], 1)
        self.assertEqual(totals["shifted_pages"], 1)
        self.assertEqual(totals["unpaired_latexd_pages"], 1)
        self.assertEqual(totals["unpaired_pdflatex_pages"], 1)
        self.assertEqual(totals["median_ink_iou_including_gaps"], 0.2)
        self.assertEqual(result["summary"]["matching_page_counts"], 100)
        self.assertEqual(result["summary"]["clean"], 100)
        self.assertNotIn("private excerpt", json.dumps(result))
        self.assertIn("Shifted pairs", markdown(result))

    def test_malformed_alignment_cannot_enter_coverage(self):
        diagnostic = self.enable_alignment()
        pair = diagnostic["pairs"][0]
        for change in (
            {"shifted_pages": 0}, {"mean_ink_iou_including_gaps": 0.6}, {"pairs": []},
            {"pairs": [pair, pair]}, {"pairs": [pair, dict(pair, latexd_page=2, pdflatex_page=1)]},
            {"pairs": [dict(pair, pdflatex_page=3)]}, {"pairs": [dict(pair, text_dice=0.01)]},
            {"pairs": [dict(pair, shared_word_pairs=3, text_dice=0.6)]},
            {"pairs": [dict(pair, latexd_word_pairs=20, text_dice=0.32)]},
            {"pairs": [dict(pair, shared_word_pairs=5)]},
            {"pairs": [dict(pair, ink_iou=1.2)]}, {"pairs": [dict(pair, pdflatex_page=1)]},
            {"status": "token_limit"}, {"status": "insufficient_evidence"},
        ):
            with self.subTest(change=change), patch.dict(diagnostic, change):
                with self.assertRaises(ValueError):
                    self.merge()
        with patch.dict(self.first["pdf_comparison"], page_alignment=None):
            with self.assertRaisesRegex(ValueError, "missing page alignment"):
                self.merge()
        for shard in self.shards:
            del shard["run"]["page_alignment"]
        with self.assertRaisesRegex(ValueError, "undeclared"):
            self.merge()

    def test_complete_shards_are_ordered_and_exclude_paths_and_diagnostics(self):
        self.first["internal_diagnostics"] = ["/private/compiler.log"]
        self.first["pdf_comparison"]["text"]["excerpts"] = ["protected"]
        self.shards.reverse()
        result = self.merge()
        self.assertEqual(result["summary"]["clean"], 100)
        self.assertEqual(result["summary"]["matching_page_counts"], 100)
        self.assertEqual(result["summary"]["common_pages"], 200)
        self.assertEqual(result["by_render_mode"]["included_pdf_passthrough"]["compared"], 1)
        self.assertEqual([row["arxiv_id"] for row in result["cases"]], [c["arxiv_id"] for c in self.cases])
        self.assertNotIn("/private", json.dumps(result))
        self.assertNotIn("protected", json.dumps(result))

    def test_full_run_cannot_be_assembled_from_missing_duplicate_or_wrong_shards(self):
        with self.assertRaisesRegex(ValueError, "incomplete shard set"):
            aggregate(self.manifest, "full", self.shards[:-1], [])
        with self.assertRaisesRegex(ValueError, "duplicate shard"):
            aggregate(self.manifest, "full", self.shards[:-1] + self.shards[:1], [])
        self.first["version"] = "v99999"
        with self.assertRaisesRegex(ValueError, "wrong paper or version"):
            self.merge()
        self.shards[0]["cases"].pop()
        with self.assertRaisesRegex(ValueError, "incomplete shard"):
            self.merge()

    def test_rejects_different_revisions_settings_and_changed_manifest(self):
        for key, value in {
            "raster_dpi": 72, "memory_limit_mib": None, "case_timeout_seconds": 999,
            "suite_revision": "c" * 40, "latexd_revision": "d" * 40,
        }.items():
            with self.subTest(key=key), patch.dict(self.shards[2]["run"], {key: value}):
                with self.assertRaisesRegex(ValueError, "incompatible shard"):
                    self.merge()
        self.cases[0]["max_page_count_delta"] += 1
        with self.assertRaisesRegex(ValueError, "manifest mismatch"):
            self.merge()

    def test_comparison_must_cover_every_common_page_and_report_regressions(self):
        comparison = self.first["pdf_comparison"]
        raster = comparison["all_pages_raster"]
        for key, value in (
            ("dpi", 24), ("pages", raster["pages"][:1]), ("pages", raster["pages"][:1] * 2),
            ("mean_ink_iou", 0.2), ("unmatched_page_count", 1),
        ):
            with self.subTest(key=key), patch.dict(raster, {key: value}):
                with self.assertRaisesRegex(ValueError, "raster"):
                    self.merge()
        with patch.dict(comparison["text"], unique_token_jaccard=0):
            with self.assertRaisesRegex(ValueError, "missing comparison findings"):
                self.merge()
        with patch.dict(self.first, pdf_comparison=None):
            with self.assertRaisesRegex(ValueError, "missing PDF comparison"):
                self.merge()

    def test_first_page_finding_is_explained_by_status_sizes_and_ink_ratios(self):
        finding = "first_page_raster_gross_failure"
        self.allow(finding)
        self.first["metric_findings"] = [finding]
        cause = self.first["first_page_raster"]
        for change in (
            {"status": "page_size_mismatch", "latexd_width_pt": 595, "latexd_height_pt": 842},
            {"status": "blank_internal_page", "ink_bbox_ratio": None, "ink_pixel_ratio": None},
            {"status": "missing_major_ink_bounding_box", "ink_bbox_ratio": 0.001},
            {"status": "missing_major_ink_pixels", "ink_pixel_ratio": 0.002},
        ):
            with self.subTest(status=change["status"]), patch.dict(cause, change):
                result = self.merge()
                self.assertEqual(result["cases"][0]["first_page_raster"], cause)
                counts = result["summary"]["first_page_raster"]
                self.assertEqual((counts["pass"], counts[change["status"]]), (99, 1))
                size = f"{cause['latexd_width_pt']}x{cause['latexd_height_pt']}"
                self.assertIn(
                    f"{change['status']}, latexd page {size} pt, oracle page 612x792 pt, ink box ratio ",
                    markdown(result),
                )

    def test_inconsistent_or_missing_raster_causes_are_rejected(self):
        cause = self.first["first_page_raster"]
        for change in (
            {"status": "looks_fine"}, {"status": None}, {"ink_pixel_ratio": float("nan")},
            {"ink_pixel_ratio": float("inf")}, {"ink_bbox_ratio": "0.9"}, {"ink_bbox_ratio": -1},
            {"ink_bbox_ratio": True}, {"ink_bbox_ratio": None}, {"latexd_width_pt": "612"},
            {"latexd_width_pt": 0}, {"latexd_width_pt": 595}, {"note": "private excerpt"},
            # Consistent on their own, but the case reports no first-page finding.
            {"status": "page_size_mismatch", "latexd_width_pt": 595},
            {"status": "missing_major_ink_pixels", "ink_pixel_ratio": 0.002},
            {"ink_pixel_ratio": 0.002},
        ):
            with self.subTest(change=change), patch.dict(cause, change):
                with self.assertRaises(ValueError):
                    self.merge()
        self.allow("first_page_raster_gross_failure")
        with patch.dict(self.first, metric_findings=["first_page_raster_gross_failure"]):
            with self.assertRaisesRegex(ValueError, "contradicts the findings"):
                self.merge()
        with patch.dict(self.first, first_page_raster=None), self.assertRaises(ValueError):
            self.merge()
        for shard in self.shards:
            del shard["run"]["oracle_details"]
        with self.assertRaisesRegex(ValueError, "undeclared"):
            self.merge()

    def test_page_checks_count_only_pages_beyond_the_reference(self):
        comparison = self.first["pdf_comparison"]
        comparison["text"]["latexd_token_count"] = 9
        comparison["citation_numbers"]["text_without_numbers"]["latexd_token_count"] = 6
        for page, ink in zip(comparison["all_pages_raster"]["pages"], (10, 0)):
            page["latexd_ink_pixel_count"] = ink
        comparison["page_checks"] = checks([10, 0], [50, 50], [6, 300])
        findings = ["blank_page", "page_overflow", "sparse_first_page", "token_count_ratio_below_budget"]
        with self.assertRaisesRegex(ValueError, "page findings contradict the budget"):
            self.merge()
        self.first.update(metric_findings=findings, unexpected_findings=findings)
        result = self.merge()
        self.assertEqual(result["summary"]["unexpected"], 1)
        self.assertEqual(result["cases"][0]["page_checks"], {
            "first_page_ink_share": 0.2, "token_count_ratio": 0.5, "extra_blank_pages": 1,
            "extra_sparse_pages": 0, "extra_overflow_pages": 2, "max_text_overflow_pt": 300,
            "unique_token_coverage": 1.0,
        })
        totals = result["summary"]["page_checks"]
        self.assertEqual((totals["papers"], totals["papers_with_extra_overflow_pages"]), (100, 1))
        self.assertEqual((totals["extra_blank_pages"], totals["min_token_count_ratio"]), (1, 0.5))
        self.assertIn("| Initial | 100 | 1 in 1 | 0 in 0 | 2 in 1 | 0.200 | 0.500 | 1.000 |", markdown(result))
        # A finding that the numbers do not support is rejected too.
        findings = sorted([*findings, "sparse_page"])
        self.first.update(metric_findings=findings, unexpected_findings=findings)
        with self.assertRaisesRegex(ValueError, "page findings contradict the budget"):
            self.merge()

    def test_results_are_split_by_content_class(self):
        self.first.update(metric_findings=["timed_out"], unexpected_findings=["timed_out"], pdf_comparison=None)
        result = self.merge()
        name = self.cases[0]["content_class"]
        papers = [case for case in self.cases if case["content_class"] == name]
        entry = result["by_content_class"][name]
        self.assertEqual((entry["checked"], entry["compared"]), (len(papers), len(papers) - 1))
        self.assertEqual(sum(entry["checked"] for entry in result["by_content_class"].values()), 100)
        self.assertEqual(result["cases"][0]["content_class"], name)
        self.assertIn(
            f"| {name} | {len(papers)} | {len(papers) - 1} | {len(papers) - 1} | 0 | 1 |", markdown(result)
        )

    def test_allowing_the_class_coverage_finding_keeps_the_floor_of_the_paper(self):
        case = self.cases[0]
        case["min_pdflatex_unique_token_coverage"] = 0.6
        self.allow("token_coverage_below_budget")
        text = self.first["pdf_comparison"]["text"]
        text["pdflatex_unique_token_coverage"] = 0.65
        with self.assertRaisesRegex(ValueError, "contradict the budget"):
            self.merge()
        self.first["metric_findings"] = ["token_coverage_below_budget"]
        self.assertEqual(self.merge()["summary"]["known_only"], 1)
        text["pdflatex_unique_token_coverage"] = 0.55
        with self.assertRaisesRegex(ValueError, "missing comparison findings"):
            self.merge()
        floor = "pdflatex_unique_token_coverage_below_threshold"
        self.first.update(
            metric_findings=[floor, "token_coverage_below_budget"], unexpected_findings=[floor]
        )
        self.assertEqual(self.merge()["summary"]["unexpected"], 1)

    def test_class_budgets_cannot_be_skipped_by_leaving_the_page_checks_out(self):
        for shard in self.shards:
            del shard["run"]["page_checks"]
            for row in shard["cases"]:
                del row["pdf_comparison"]["page_checks"]
        with self.assertRaisesRegex(ValueError, "budgets need the page checks"):
            self.merge()

    def test_page_checks_must_agree_with_their_counts_and_the_rasters(self):
        comparison = self.first["pdf_comparison"]
        good = comparison["page_checks"]
        for bad in (
            None, {}, {**good, "excerpt": "private excerpt"}, {**good, "first_page_ink_share": 0.9},
            {**good, "latexd": {**good["latexd"], "blank_pages": [1]}},
            {**good, "latexd": {**good["latexd"], "text_overflow_pt": [0, "9"]}},
            checks([50], [50, 50]), checks([50, 40], [50, 50]),
        ):
            with self.subTest(bad=bad), patch.dict(comparison, page_checks=bad):
                with self.assertRaises(ValueError):
                    self.merge()
        with patch.dict(comparison["text"], latexd_token_count=None), self.assertRaises(ValueError):
            self.merge()
        for shard in self.shards:
            del shard["run"]["page_checks"]
        with self.assertRaisesRegex(ValueError, "undeclared page checks"):
            self.merge()

    def test_metrics_without_citation_numbers_stay_next_to_the_raw_ones(self):
        for shard in self.shards:
            for row in shard["cases"]:
                row["pdf_comparison"]["citation_numbers"]["text_without_numbers"].update(
                    pdflatex_unique_token_coverage=0.9
                )
        result = self.merge()
        self.assertEqual(result["cases"][0]["text_recall"], 1.0)
        self.assertEqual(result["cases"][0]["without_citation_numbers"], {
            "latexd_citations": 2, "pdflatex_citations": 1,
            "text_recall": 0.9, "text_precision": 1.0, "text_jaccard": 1.0,
        })
        self.assertIn("| Initial | 200 | 100 | 1.0000 | 0.9000 | 1.0000 |", markdown(result))

    def test_metrics_without_citation_numbers_cannot_replace_a_raw_gate(self):
        case = self.cases[0]
        self.first["pdf_comparison"]["text"]["pdflatex_unique_token_coverage"] = 0.1
        self.assertGreater(case["min_pdflatex_unique_token_coverage"], 0.1)
        with self.assertRaisesRegex(ValueError, "missing comparison findings"):
            self.merge()

    def test_malformed_citation_numbers_are_rejected(self):
        data = self.first["pdf_comparison"]["citation_numbers"]
        text = data["text_without_numbers"]
        for target, change in (
            (data, {"latexd_citation_count": -1}), (data, {"latexd_citation_count": True}),
            (data, {"latexd_citation_count": 0}), (data, {"latexd_citation_count": 4}),
            (data, {"pdflatex_citation_count": "private"}), (text, {"latexd_token_count": 19}),
            (text, {"unique_token_jaccard": 1.5}), (text, {"latexd_unique_token_count": None}),
        ):
            with self.subTest(change=change), patch.dict(target, change), self.assertRaises(ValueError):
                self.merge()
        for shard in self.shards:
            del shard["run"]["citation_numbers"]
        with self.assertRaisesRegex(ValueError, "undeclared citation numbers"):
            self.merge()

    def test_region_counts_are_pooled_and_name_the_weak_part(self):
        self.first["text_regions"]["regions"]["fallback"] = region(3, 2, 0)
        result = self.merge()
        self.assertEqual(result["cases"][0]["text_regions"], self.first["text_regions"])
        totals = result["summary"]["text_regions"]
        self.assertEqual(totals["body"]["papers"], 100)
        self.assertEqual(totals["body"]["token_count"], 1200)
        self.assertEqual(totals["body"]["found_ratio"], 0.75)
        self.assertEqual(totals["references"]["normalized_found_ratio"], 0.25)
        self.assertEqual((totals["fallback"]["papers"], totals["fallback"]["found_ratio"]), (1, 0.0))
        self.assertEqual((totals["table"]["papers"], totals["table"]["found_ratio"]), (0, None))
        self.assertIn("| Initial | references | 100 | 400 | 400 | 0.250 | 0.250 |", markdown(result))

    def test_malformed_region_counts_are_rejected(self):
        data = self.first["text_regions"]
        body = data["regions"]["body"]
        for target, change in (
            (data, {"regions": {"secret heading": body}}), (data, {"regions": []}),
            (data, {"oracle_unique_token_count": 5}), (data, {"oracle_unique_token_count": None}),
            (data, {"excerpt": "private excerpt"}), (data["regions"], {"body": None}),
            (body, {"common_unique_token_count": 9}), (body, {"unique_token_count": 13}),
            (body, {"token_count": 12.0}), (body, {"normalized_token_count": -1}),
            (body, {"extra_token_sample": ["private"]}),
        ):
            with self.subTest(change=change), patch.dict(target, change), self.assertRaises(ValueError):
                self.merge()
        with patch.dict(self.first, text_regions=None), self.assertRaises(ValueError):
            self.merge()

    def test_summaries_from_before_the_added_details_still_combine(self):
        del self.manifest["content_class_budgets"]
        self.update_digest()
        for shard in self.shards:
            for key in ("oracle_details", "page_checks", "citation_numbers"):
                del shard["run"][key]
            for row in shard["cases"]:
                del row["first_page_raster"], row["text_regions"]
                del row["pdf_comparison"]["page_checks"], row["pdf_comparison"]["citation_numbers"]
        result = self.merge()
        self.assertEqual(result["summary"]["clean"], 100)
        self.assertNotIn("First-page raster", markdown(result))
        self.assertNotIn("Page checks", markdown(result))
        self.assertNotIn("Content classes", markdown(result))
        self.assertNotIn("citation numbers", markdown(result))

    def allow(self, *findings):
        """Review findings of the first paper, whatever the committed manifest allows."""
        self.cases[0]["allowed_findings"] = list(findings)
        self.update_digest()

    def update_digest(self):
        for shard in self.shards:
            shard["run"]["manifest_sha256"] = manifest_digest(self.manifest)

    def test_known_only_and_unmatched_pages_do_not_count_as_clean_or_exact(self):
        self.allow("first_page_raster_gross_failure")
        row = self.first
        row.update(metric_findings=["first_page_raster_gross_failure"], oracle_page_count=3)
        row["first_page_raster"].update(status="missing_major_ink_pixels", ink_pixel_ratio=0.001)
        comparison = row["pdf_comparison"]
        comparison["page_count"].update(pdflatex=3, absolute_delta=1)
        comparison["all_pages_raster"].update(
            unmatched_page_count=1, mean_ink_iou_including_unmatched=0.666667
        )
        comparison["page_checks"] = checks([50, 50], [50, 50, 50])
        totals = self.merge()["summary"]
        self.assertEqual(totals["known_only"], 1)
        self.assertEqual(totals["clean"], 99)
        self.assertEqual(totals["matching_page_counts"], 99)
        self.assertEqual(totals["unmatched_pages"], 1)

    def recheck(self):
        return {
            "schema_version": 1, "shard_index": 0, "shard_count": 1,
            "run": dict(self.run, latexd_revision="f" * 40),
            "cases": [measured(self.cases[0])],
        }

    def timeout(self):
        self.first.update(
            metric_findings=["timed_out"], unexpected_findings=["timed_out"],
            pdf_comparison=None, render_mode=None,
        )

    def test_rechecks_preserve_incomplete_initial_measurements_and_provenance(self):
        self.timeout()
        result = self.merge(self.recheck())
        self.assertEqual(result["initial"]["unexpected"], 1)
        self.assertEqual(result["initial"]["clean"], 99)
        self.assertEqual(result["initial"]["compared"], 99)
        self.assertEqual(result["summary"]["clean"], 100)
        self.assertEqual(result["cases"][0]["latexd_revision"], "f" * 40)
        original = result["rechecks"][0]["initial"]
        self.assertEqual(original["latexd_revision"], "a" * 40)
        self.assertEqual(original["unexpected_findings"], ["timed_out"])
        self.assertNotIn("text_jaccard", original)
        self.assertIn("Including rechecks", markdown(result))

    def test_rechecks_cannot_silently_replace_successes_or_change_settings(self):
        check = self.recheck()
        with self.assertRaisesRegex(ValueError, "clean case"):
            self.merge(check)
        self.timeout()
        with self.assertRaisesRegex(ValueError, "duplicate recheck"):
            self.merge(check, check)
        check["run"]["case_timeout_seconds"] += 1
        with self.assertRaisesRegex(ValueError, "incompatible recheck"):
            self.merge(check)
        self.first["unexpected_findings"] = []
        with self.assertRaisesRegex(ValueError, "inconsistent verdict"):
            self.merge()

    def test_command_preserves_initial_gate_failure_after_a_successful_recheck(self):
        self.timeout()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            inputs = []
            for i, shard in enumerate(self.shards):
                path = root / f"shard-{i}.json"
                write_summary(shard, path)
                inputs.append(str(path))
            write_summary(self.recheck(), root / "repeat.json")
            output = root / "coverage.json"
            argv = ["aggregate_corpus.py", "--tier", "full", "--output", str(output),
                    "--recheck", str(root / "repeat.json"), *inputs]
            with patch.object(sys, "argv", argv), patch("builtins.print"), self.assertRaises(SystemExit) as exit:
                main()
            self.assertEqual(exit.exception.code, 1)
            self.assertEqual(json.loads(output.read_text())["initial"]["unexpected"], 1)

    def test_unknown_dirty_or_mismatched_checkout_is_never_reported_as_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNone(checkout_revision(root, None))
            self.assertEqual(checkout_revision(root, "b" * 40), "b" * 40)
            with self.assertRaises(ValueError):
                checkout_revision(root, "main")
            (root / ".git").mkdir()
            head = subprocess.CompletedProcess([], 0, "a" * 40 + "\n")
            dirty = subprocess.CompletedProcess([], 0, " M Cargo.toml")
            with (
                patch("run_suite.shutil.which", return_value="git"),
                patch("run_suite.subprocess.run", side_effect=[head, dirty, head]),
            ):
                self.assertIsNone(checkout_revision(root, None))
                with self.assertRaisesRegex(ValueError, "does not match"):
                    checkout_revision(root, "b" * 40)
