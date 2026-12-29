from __future__ import annotations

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

import aggregate_browser  # noqa: E402
from aggregate_browser import markdown, merge  # noqa: E402
from run_browser_suite import (  # noqa: E402
    DEFAULT_MANIFEST, case_metrics, manifest_digest, read_manifest, select_projects, summarize,
)
from test_browser_suite import success  # noqa: E402


class BrowserAggregateTests(unittest.TestCase):
    def setUp(self):
        self.manifest = read_manifest(DEFAULT_MANIFEST)
        self.common = {
            "schema_version": 1, "manifest_sha256": manifest_digest(self.manifest),
            "sha": "a" * 64, "viewer_sha256": "c" * 64, "browser": "145.0",
            "viewport": {"width": 1440, "height": 1000}, "verify_page_geometry": True, "visible_edits": 2,
        }
        self.rows = []
        for index, project in enumerate(self.manifest["cases"]):
            samples = [[3, 5, 7, 10, 22 + index % 2], [4, 5, 7, 10, 22]]
            row = case_metrics(project, dict(success(), samples=samples), 2)
            row["page_geometry"] = {"pages": 2, "max_error_pt": 0.001 * (index % 5)}
            self.rows.append(row)
        self.shards = [
            {
                **self.common, "shard_index": index, "shard_count": 10, "selected": 10,
                "cases": self.rows[index::10], "summary": {},
            }
            for index in range(10)
        ]

    def merge(self):
        return merge(self.manifest, "full", self.shards)

    def test_merged_shards_equal_one_complete_run_and_can_be_a_baseline(self):
        self.shards.reverse()
        report = self.merge()
        self.assertEqual(report, {
            **self.common, "selected": 100, "cases": self.rows,
            "summary": summarize(self.rows, {}, 2, True),
        })
        self.assertEqual(report["summary"]["passed"], 100)
        self.assertEqual(report["summary"]["edit_to_visible"]["completed"], 200)
        self.assertEqual(report["summary"]["page_geometry"]["pages"], 200)
        select_projects(self.manifest, "full", [], report, False, 2)

    def test_missing_repeated_or_interrupted_shards_are_rejected(self):
        complete = self.shards
        for shards, message in (
            ([], "no shards"),
            ([*complete[:-1], []], "must be an object"),
            (complete[:-1], "expected 10 shards, got 9"),
            ([dict(complete[0], selected=9), *complete[1:]], "did not finish"),
            ([dict(complete[0], selected=True), *complete[1:]], "did not finish"),
            ([*complete[:-1], complete[0]], "duplicate shard 0"),
            ([dict(complete[0], cases=self.rows[:90:10]), *complete[1:]], "did not finish"),
            ([dict(complete[0], cases=self.rows[1::10]), *complete[1:]], "did not finish"),
        ):
            self.shards = shards
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.merge()

    def test_shards_of_different_builds_or_options_are_rejected(self):
        for change in (
            {"sha": "b" * 64}, {"viewer_sha256": "b" * 64}, {"browser": "146.0"}, {"visible_edits": 1},
            {"verify_page_geometry": False}, {"shard_count": 9}, {"viewport": {"width": 1, "height": 1}},
        ):
            with self.subTest(change=change), patch.dict(self.shards[3], change):
                with self.assertRaisesRegex(ValueError, "differ"):
                    self.merge()
        for shard in self.shards:
            shard["manifest_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "different manifest"):
            self.merge()

    def test_invalid_rows_cannot_enter_the_report(self):
        for change in (
            {"pages": 0}, {"version": "v999"}, {"samples": []}, {"page_geometry": None},
            {"page_errors": 1}, {"painted_pages": 0}, {"manual": True}, {"pdf_bytes": 0},
            {"stage": "edit", "category": "not_visible"},
        ):
            with self.subTest(change=change), patch.dict(self.rows[17], change):
                with self.assertRaises(ValueError):
                    self.merge()

    def run_command(self, shards):
        output, errors, code = io.StringIO(), io.StringIO(), 0
        with tempfile.TemporaryDirectory() as directory:
            paths = []
            for index, shard in enumerate(shards):
                paths.append(Path(directory) / f"shard-{index}.json")
                paths[-1].write_text(json.dumps(shard), encoding="utf-8")
            target = Path(directory) / "browser.json"
            argv = ["aggregate_browser.py", "--tier", "full", "--output", str(target), *map(str, paths)]
            with patch.object(sys, "argv", argv), redirect_stdout(output), redirect_stderr(errors):
                try:
                    aggregate_browser.main()
                except SystemExit as error:
                    code = error.code
            written = json.loads(target.read_text(encoding="utf-8")) if target.exists() else None
        return code, written, output.getvalue(), errors.getvalue()

    def test_command_fails_on_a_failed_project_and_still_writes_the_report(self):
        code, report, output, _ = self.run_command(self.shards)
        self.assertEqual((code, report["summary"]["passed"]), (0, 100))
        self.assertIn("100 of 100 projects passed", output)
        self.rows[17].update(ok=False, stage="edit", category="not_visible", samples=self.rows[17]["samples"][:1])
        code, report, output, _ = self.run_command(self.shards)
        self.assertEqual((code, report["summary"]["passed"]), (1, 99))
        self.assertIn(f"{self.rows[17]['id']}{self.rows[17]['version']} failed with edit/not_visible", output)
        self.assertIn("199 of 200 edits", markdown(report))
        self.rows[18].update(automatic=False, manual=True)
        _, _, output, _ = self.run_command(self.shards)
        self.assertIn(f"{self.rows[18]['id']}{self.rows[18]['version']} needed a manual entry", output)
        code, report, _, errors = self.run_command(self.shards[1:])
        self.assertEqual((code, report), (2, None))
        self.assertIn("expected 10 shards, got 9", errors)


if __name__ == "__main__":
    unittest.main()
