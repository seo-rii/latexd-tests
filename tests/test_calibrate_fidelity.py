from __future__ import annotations

import copy
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]

import calibrate_fidelity  # noqa: E402
from aggregate_corpus import aggregate  # noqa: E402
from calibrate_fidelity import calibrate  # noqa: E402
from manifest import (  # noqa: E402
    OPTIONAL_FIDELITY_THRESHOLDS, read_manifest, select_cases, validate_manifest,
)
from refresh_licensed_manifest import DEFAULT_CASE_CONTRACT  # noqa: E402
from run_suite import DEFAULT_MANIFEST, manifest_digest  # noqa: E402
import test_corpus_coverage  # noqa: E402
from test_corpus_coverage import measured  # noqa: E402


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        self.manifest = read_manifest(DEFAULT_MANIFEST)
        self.cases = {case["arxiv_id"]: case for case in self.manifest["cases"]}
        # The floors of the repository change with each calibration. Fix the
        # two papers that the tests look at.
        self.discovery = "1312.6114"
        self.cases[self.discovery].update(DEFAULT_CASE_CONTRACT)
        for field in (*OPTIONAL_FIDELITY_THRESHOLDS, "expected_render_mode", "allowed_findings"):
            self.cases[self.discovery].pop(field, None)
        self.cases["1406.2661"].update(
            fidelity_profile="calibrated", max_page_count_delta=3, min_pdflatex_unique_token_coverage=0.92,
            min_latexd_unique_token_coverage=0.92, min_unique_token_jaccard=0.88, min_page_ink_iou=0.08,
            min_mean_page_ink_iou=0.14,
        )
        self.before = copy.deepcopy(self.manifest)
        cases = select_cases(self.manifest, "full", set())
        # Take the settings that belong to the rows of measured().
        corpus = test_corpus_coverage.CorpusCoverageTests()
        corpus.setUp()
        shard = {
            "schema_version": 1, "shard_index": 0, "shard_count": 1,
            "cases": [measured(case) for case in cases],
            "run": dict(corpus.run, manifest_sha256=manifest_digest(self.manifest)),
        }
        # Start from the real aggregator, so that a renamed metric fails here.
        self.runs = [aggregate(self.manifest, "full", [shard], []) for _ in range(2)]

    def row(self, run, name):
        return next(row for row in self.runs[run]["cases"] if row["arxiv_id"] == name)

    def calibrate(self, *loosen):
        return calibrate(self.manifest, self.runs, set(loosen))

    def test_worst_run_with_fixed_headroom_sets_every_floor(self):
        self.row(0, self.discovery).update(
            unmatched_pages=4, text_recall=0.9, text_precision=0.95, text_jaccard=0.8515, mean_ink_iou=0.2,
        )
        self.row(1, self.discovery).update(
            unmatched_pages=6, text_recall=0.91, text_precision=0.94, text_jaccard=0.86, mean_ink_iou=0.1999,
        )
        summary = self.calibrate()
        case = self.cases[self.discovery]
        self.assertEqual(case["fidelity_profile"], "calibrated")
        self.assertEqual(case["expected_render_mode"], "semantic_layout")
        self.assertEqual(case["max_page_count_delta"], 7)
        self.assertEqual(case["min_pdflatex_unique_token_coverage"], 0.88)
        self.assertEqual(case["min_latexd_unique_token_coverage"], 0.92)
        self.assertEqual(case["min_unique_token_jaccard"], 0.831)
        self.assertEqual(case["min_mean_page_ink_iou"], 0.179)
        self.assertNotIn("min_page_ink_iou", case)
        self.assertIn(self.discovery, summary["calibrated"])
        self.assertEqual((summary["runs"], summary["latexd_revision"]), (2, "a" * 40))
        validate_manifest(self.manifest)

    def test_a_floor_that_holds_is_never_lowered_to_the_measured_value(self):
        # 0.93 supports only 0.91, but the present floor of 0.92 still holds.
        name = "1406.2661"
        for run in (0, 1):
            self.row(run, name).update(text_recall=0.93, unmatched_pages=3, min_ink_iou=0.09)
        summary = self.calibrate()
        case = self.cases[name]
        self.assertEqual(case["min_pdflatex_unique_token_coverage"], 0.92)
        self.assertEqual(case["max_page_count_delta"], 3)
        self.assertEqual(case["min_page_ink_iou"], 0.08)
        self.assertEqual(case["min_unique_token_jaccard"], 0.98)
        self.assertEqual(summary["loosened"], {})
        self.assertEqual(self.cases["1412.6980"]["max_page_count_delta"], 0)

    def test_every_missed_floor_needs_a_named_paper(self):
        name = "1406.2661"
        for key, value, finding in (
            ("text_recall", 0.5, "pdflatex_unique_token_coverage_below_threshold"),
            ("text_precision", 0.5, "latexd_unique_token_coverage_below_threshold"),
            ("text_jaccard", 0.5, "unique_token_jaccard_below_threshold"),
            ("mean_ink_iou", 0.05, "mean_page_ink_iou_below_threshold"),
            ("min_ink_iou", 0.05, "page_ink_iou_below_threshold"),
            ("unmatched_pages", 9, "page_count_out_of_tolerance"),
        ):
            changed = {key: value, "metric_findings": [finding], "unexpected_findings": [finding]}
            with self.subTest(key=key), patch.dict(self.row(1, name), changed):
                with self.assertRaisesRegex(ValueError, f"{name}: .* measured {value}"):
                    self.calibrate()
                self.assertEqual(self.manifest, self.before)
                with self.assertRaisesRegex(ValueError, "measured"):
                    self.calibrate(self.discovery)
                self.assertEqual(self.manifest, self.before)
        self.row(1, name).update(changed)
        self.assertEqual(self.calibrate(name)["loosened"], {name: {"max_page_count_delta": 10}})
        self.assertEqual(self.cases[name]["max_page_count_delta"], 10)
        self.assertEqual(self.cases[name]["min_unique_token_jaccard"], 0.98)

    def test_a_floor_that_could_never_fail_is_not_written(self):
        with patch.dict(self.row(0, self.discovery), mean_ink_iou=0.015):
            with self.assertRaisesRegex(ValueError, "min_mean_page_ink_iou would be 0"):
                self.calibrate()
            self.assertEqual(self.manifest, self.before)
        name, findings = "1406.2661", ["page_ink_iou_below_threshold"]
        self.row(1, name).update(min_ink_iou=0.009, metric_findings=findings, unexpected_findings=findings)
        self.assertEqual(self.calibrate(name)["loosened"], {name: {"min_page_ink_iou": None}})
        self.assertNotIn("min_page_ink_iou", self.cases[name])

    def test_a_loosening_flag_must_be_needed_and_name_a_paper_of_the_tier(self):
        with self.assertRaisesRegex(ValueError, "nothing to loosen"):
            self.calibrate("1406.2661")
        with self.assertRaisesRegex(ValueError, "unknown papers"):
            self.calibrate("9999.99999")
        self.assertEqual(self.manifest, self.before)

    def test_runs_must_measure_the_same_commits_settings_and_papers(self):
        with self.assertRaisesRegex(ValueError, "at least two"):
            calibrate(self.manifest, self.runs[:1], set())
        for key, value in {
            "initial_latexd_revision": "c" * 40, "suite_revision": "c" * 40, "raster_dpi": 72,
            "manifest_sha256": "0" * 64, "tier": "smoke",
        }.items():
            with self.subTest(key=key), patch.dict(self.runs[1], {key: value}):
                with self.assertRaisesRegex(ValueError, f"differ in {key}"):
                    self.calibrate()
        with patch.dict(self.runs[1], rechecks=[{}]), self.assertRaisesRegex(ValueError, "mixes commits"):
            self.calibrate()
        with patch.dict(self.row(0, self.discovery), latexd_revision="c" * 40):
            with self.assertRaisesRegex(ValueError, "mixes commits"):
                self.calibrate()
        with patch.dict(self.runs[0], cases=self.runs[0]["cases"][1:]):
            with self.assertRaisesRegex(ValueError, "complete tier"):
                self.calibrate()
        self.manifest["cases"][0]["max_page_count_delta"] = 9
        with self.assertRaisesRegex(ValueError, "different manifest"):
            self.calibrate()

    def test_new_findings_and_unstable_modes_block_the_calibration(self):
        for change in (
            {"metric_findings": ["timed_out"], "unexpected_findings": ["timed_out"]},
            {"metric_findings": ["process_failed"], "unexpected_findings": ["process_failed"]},
            {"render_mode": "mixed"}, {"render_mode": "unknown"}, {"text_recall": 1.5}, {"unmatched_pages": -1},
        ):
            with self.subTest(change=change), patch.dict(self.row(0, self.discovery), change):
                with self.assertRaises(ValueError):
                    self.calibrate()
                self.assertEqual(self.manifest, self.before)

    def test_a_floor_finding_needs_a_missed_floor_of_the_paper(self):
        # The discovery paper has no Jaccard floor, so something else failed.
        findings = ["unique_token_jaccard_below_threshold"]
        self.row(0, self.discovery).update(metric_findings=findings, unexpected_findings=findings)
        for loosen in ((), (self.discovery,)):
            with self.assertRaisesRegex(ValueError, f"{self.discovery}: unreviewed unique_token_jaccard"):
                self.calibrate(*loosen)
            self.assertEqual(self.manifest, self.before)

    def test_reviewed_limitations_get_floors_but_stay_discovery_cases(self):
        name, allowed = self.discovery, ["first_page_raster_gross_failure"]
        self.cases[name]["allowed_findings"] = allowed
        for run in (0, 1):
            self.runs[run]["manifest_sha256"] = manifest_digest(self.manifest)
            self.row(run, name)["metric_findings"] = list(allowed)
        summary = self.calibrate()
        self.assertIn(name, summary["still_discovery"])
        self.assertEqual(self.cases[name]["fidelity_profile"], "discovery")
        self.assertEqual(self.cases[name]["allowed_findings"], allowed)
        self.assertEqual(self.cases[name]["min_unique_token_jaccard"], 0.98)

    def test_a_reviewed_build_failure_has_nothing_to_measure(self):
        for run in (0, 1):
            row = self.row(run, self.discovery)
            row["metric_findings"] = ["build_failed"]
            del row["common_pages"]
        self.assertEqual(self.calibrate()["not_measured"], [self.discovery])
        self.assertEqual(
            self.cases[self.discovery],
            next(c for c in self.before["cases"] if c["arxiv_id"] == self.discovery),
        )

    def test_only_the_development_corpus_can_be_calibrated(self):
        self.manifest["purpose"] = "holdout"
        with self.assertRaisesRegex(ValueError, "development corpus"):
            self.calibrate()

    def run_command(self, directory, *flags, repeat_first=False):
        paths = []
        for index, run in enumerate(self.runs):
            path = Path(directory) / f"run-{index}.json"
            path.write_text(json.dumps(run), encoding="utf-8")
            paths.append(str(path))
        target = Path(directory) / "manifest.json"
        target.write_text(json.dumps(self.before), encoding="utf-8")
        output, errors = io.StringIO(), io.StringIO()
        if repeat_first:
            paths[1] = paths[0]
        argv = ["calibrate_fidelity.py", "--manifest", str(target), *flags, *paths]
        with patch.object(sys, "argv", argv), redirect_stdout(output), redirect_stderr(errors):
            try:
                calibrate_fidelity.main()
            except SystemExit as error:
                self.assertTrue(error.code)
        return json.loads(target.read_text(encoding="utf-8")), output.getvalue(), errors.getvalue()

    def test_command_defaults_to_a_dry_run_and_cannot_apply_the_same_runs_twice(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest, output, _ = self.run_command(directory)
            self.assertEqual(manifest, self.before)
            self.assertIn("dry run", output)
            self.assertIn("aggregates are identical", output)
            manifest, output, _ = self.run_command(directory, "--write")
            self.assertNotEqual(manifest, self.before)
            self.before = manifest
            unchanged, _, errors = self.run_command(directory, "--write")
            self.assertEqual(unchanged, manifest)
            self.assertIn("different manifest", errors)
            _, _, errors = self.run_command(directory, repeat_first=True)
            self.assertIn("given twice", errors)


if __name__ == "__main__":
    unittest.main()
