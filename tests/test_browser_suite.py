from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from run_browser_suite import (  # noqa: E402
    DEFAULT_MANIFEST, WORKER, case_metrics, compare, exchange, failed, manifest_digest, measure,
    read_manifest, select_projects,
)


def success():
    return {
        "automatic": True, "manual": False, "pages": 2, "pdf": True, "pdf_bytes": 4096,
        "page_errors": 0, "diagnostics": 3, "elapsed_ms": 1234,
    }


class BrowserSuiteTests(unittest.TestCase):
    def setUp(self):
        self.manifest = read_manifest(DEFAULT_MANIFEST)
        self.projects = self.manifest["cases"]
        self.first = self.projects[0]
        self.key = self.first["arxiv_id"]
        self.rows = [case_metrics(project, success()) for project in self.projects]
        self.rows[0].update(ok=False, stage="compile", category="other", pages=0, pdf=False)
        self.baseline = {"cases": self.rows}

    def select(self, ids=(), failed_only=False):
        return select_projects(self.manifest, "full", ids, self.baseline, failed_only)

    def test_selection_intersects_named_cases_and_failures_in_manifest_order(self):
        self.assertEqual(len(self.select()[0]), 100)
        self.assertEqual(self.select(failed_only=True)[0], [self.first])
        old_id = next(p["arxiv_id"] for p in self.projects if "/" in p["arxiv_id"])
        self.assertEqual([p["arxiv_id"] for p in self.select([old_id, self.key])[0]], [self.key, old_id])
        with self.assertRaisesRegex(ValueError, "no failed"):
            self.select([old_id], failed_only=True)
        with self.assertRaisesRegex(ValueError, "unknown"):
            self.select([self.key, "unlisted"])
        with self.assertRaisesRegex(ValueError, "requires"):
            select_projects(self.manifest, "full", [], None, True)

    def test_baseline_requires_complete_and_unambiguous_pins(self):
        for invalid in (
            {"cases": self.rows[1:]},
            {"cases": [*self.rows, self.rows[0]]},
            {"cases": [dict(self.rows[0], version="v999"), *self.rows[1:]]},
            {"cases": [dict(self.rows[0], automatic=1), *self.rows[1:]]},
            {"cases": [self.rows[0], dict(self.rows[1], pages=0), *self.rows[2:]]},
            {"cases": self.rows, "manifest_sha256": "0" * 64},
            {"cases": self.rows, "selected": 101},
        ):
            self.baseline = invalid
            with self.assertRaises(ValueError):
                self.select()

    def test_failed_only_can_retry_a_completed_targeted_report(self):
        self.baseline = {
            "manifest_sha256": manifest_digest(self.manifest),
            "selected": 1, "cases": self.rows[:1],
        }
        self.assertEqual(self.select(failed_only=True)[0], [self.first])
        with self.assertRaisesRegex(ValueError, "baseline missing"):
            self.select()
        with self.assertRaisesRegex(ValueError, "baseline missing"):
            self.select([self.rows[1]["id"]], failed_only=True)

    def test_gate_compares_each_pin_even_when_total_successes_do_not_change(self):
        _, previous = self.select()
        improved = case_metrics(self.first, success())
        lost = dict(self.rows[1], ok=False, category="other", stage="pdf", pdf=False)
        manual = dict(self.rows[2], automatic=False, manual=True)
        result = compare([improved, lost, manual], previous)
        self.assertEqual(result["recovered"], [self.key])
        self.assertEqual(result["regressions"], [lost["id"], manual["id"]])
        self.assertTrue(failed(result, strict=False))
        unchanged = compare(self.rows, previous)
        self.assertFalse(failed(unchanged, strict=False))
        self.assertTrue(failed(unchanged, strict=True))

    def test_automatic_gate_counts_manual_recovery_even_without_a_baseline(self):
        manual = dict(self.rows[1], automatic=False, manual=True)
        summary = compare([manual], {})
        self.assertFalse(failed(summary, strict=True))
        self.assertTrue(failed(summary, strict=True, require_automatic=True))
        automatic = compare([self.rows[1]], {})
        self.assertFalse(failed(automatic, strict=True, require_automatic=True))

    def test_only_legacy_reports_allow_refined_classification(self):
        _, previous = self.select()
        refined = dict(self.rows[0], category="failed to read")
        self.assertFalse(compare([refined], previous)["regressions"])
        self.baseline["manifest_sha256"] = manifest_digest(self.manifest)
        _, previous = self.select()
        self.assertEqual(compare([refined], previous)["regressions"], [self.key])
        different = dict(self.rows[0], stage="folder")
        self.assertEqual(compare([different], previous)["regressions"], [self.key])

    def test_metrics_discard_untrusted_text_and_reject_impossible_success(self):
        result = dict(success(), path="private path", message="private excerpt")
        self.assertNotIn("private", json.dumps(case_metrics(self.first, result)))
        for change in (
            {"pages": 0}, {"pdf": False}, {"pdf_bytes": 256}, {"page_errors": 1},
            {"pages": True}, {"manual": True}, {"automatic": False}, {"diagnostics": "secret"},
            {"stage": "compile", "category": "private excerpt"},
        ):
            with self.assertRaises(ValueError):
                case_metrics(self.first, dict(result, **change))

    def test_files_are_reextracted_without_cache_marker_and_hash_mismatch_never_reaches_browser(self):
        source = b"owned test input"
        project = dict(self.first, source_sha256=hashlib.sha256(source).hexdigest(), toplevel="main.tex")
        with tempfile.TemporaryDirectory() as directory:
            corpus = Path(directory)
            archive = corpus / "raw" / f"{self.key}{project['version']}.src"
            archive.parent.mkdir()
            archive.write_bytes(source)

            def observe(_, payload):
                project_dir = Path(payload["folder"])
                self.assertEqual(list(project_dir.iterdir()), [project_dir / "main.tex"])
                self.assertEqual((project_dir / payload["entry"]).read_bytes(), source)
                return success()

            with patch("run_browser_suite.exchange", side_effect=observe) as send:
                self.assertTrue(measure(None, corpus, project)["ok"])
                self.assertFalse(Path(send.call_args.args[1]["folder"]).exists())
                archive.write_bytes(b"modified")
                with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                    measure(None, corpus, project)
                send.assert_called_once()

    @unittest.skipUnless(os.environ.get("LATEXD_BROWSER_VIEWER"), "requires a local viewer build")
    def test_local_viewer_imports_owned_fixtures_and_rejects_a_stale_preview(self):
        viewer = Path(os.environ["LATEXD_BROWSER_VIEWER"]).resolve()
        config = {"viewer": str(viewer), "build": str(viewer / "build")}
        with subprocess.Popen(
            ["node", str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8"
        ) as worker, tempfile.TemporaryDirectory() as directory:
            try:
                boot = exchange(worker, config)
                self.assertRegex(boot["sha"], r"^[0-9a-f]{64}$")
                project = Path(directory)
                main = project / "main.tex"
                main.write_bytes((ROOT / "fixtures/components/page-breaks.tex").read_bytes())
                assigned = {"folder": directory, "entry": "main.tex"}
                initial = case_metrics(self.first, exchange(worker, assigned))
                self.assertTrue(initial["automatic"] and initial["ok"])
                self.assertGreater(initial["pages"], 1)
                main.write_text(r"\errmessage{private excerpt}", encoding="ascii")
                error = case_metrics(self.first, exchange(worker, assigned))
                self.assertFalse(error["ok"] or error["pdf"])
                self.assertEqual(error["stage"], "compile")
                self.assertNotIn("private excerpt", json.dumps(error))
                main.write_text(r"\documentclass{article}\errmessage{expected failure}", encoding="ascii")
                (project / "second.tex").write_bytes((ROOT / "fixtures/components/paragraphs.tex").read_bytes())
                manual = case_metrics(self.first, exchange(worker, dict(assigned, entry="second.tex")))
                self.assertTrue(manual["ok"] and manual["manual"])
            finally:
                worker.stdin.close()
            self.assertEqual(worker.wait(timeout=10), 0)
