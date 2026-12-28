from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from run_browser_suite import (  # noqa: E402
    CASE_TIMEOUT, DEFAULT_MANIFEST, case_metrics, compare, edit_summary, failed, inspect_project,
    main, manifest_digest, measure, read_manifest, run, select_projects, start_worker, stop_worker,
)


def success():
    return {
        "automatic": True, "manual": False, "pages": 2, "pdf": True, "pdf_bytes": 4096,
        "painted_pages": 2, "page_errors": 0, "diagnostics": 3, "elapsed_ms": 1234,
    }


class BrowserSuiteTests(unittest.TestCase):
    def setUp(self):
        self.manifest = read_manifest(DEFAULT_MANIFEST)
        self.projects = self.manifest["cases"]
        self.first = self.projects[0]
        self.key = self.first["arxiv_id"]
        self.rows = [case_metrics(project, success()) for project in self.projects]
        self.rows[0].update(ok=False, stage="compile", category="other", pages=0, painted_pages=0, pdf=False)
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
        self.assertTrue(case_metrics(self.first, dict(result, painted_pages=1))["ok"])
        del result["painted_pages"]
        with self.assertRaisesRegex(ValueError, "painted_pages"):
            case_metrics(self.first, result)
        for change in (
            {"pages": 0}, {"pdf": False}, {"pdf_bytes": 256}, {"page_errors": 1},
            {"painted_pages": 0}, {"painted_pages": True}, {"painted_pages": 3},
            {"painted_pages": -1}, {"pages": 120, "painted_pages": 4},
            {"pages": True}, {"manual": True}, {"automatic": False}, {"diagnostics": "secret"},
            {"stage": "compile", "category": "private excerpt"},
        ):
            with self.assertRaises(ValueError):
                case_metrics(self.first, dict(result, **change))

    def test_visible_edit_mode_is_opt_in_and_bounded(self):
        for flags, expected in (([], 0), (["--visible-edits", "1"], 1), (["--visible-edits", "10"], 10)):
            with patch.object(sys, "argv", ["suite", *flags]), patch("run_browser_suite.run") as execute:
                main()
                self.assertEqual(execute.call_args.args[0].visible_edits, expected)
        for invalid in ("0", "-1", "11", "1.5"):
            with (
                patch.object(sys, "argv", ["suite", "--visible-edits", invalid]),
                patch.object(sys, "stderr"),
                self.assertRaises(SystemExit) as exit_code,
            ):
                main()
            self.assertEqual(exit_code.exception.code, 2)

    def test_sample_contract_and_privacy(self):
        first, second = [3, 50, 150, 10, 209], [4, 20, 100, 7, 129]
        result = dict(success(), samples=[first, second], selected_text="private excerpt")
        row = case_metrics(self.first, result, edits=2)
        self.assertEqual(row["samples"], [first, second])
        self.assertNotIn("private", json.dumps(row))
        for invalid in (
            [], [first], [first, second, second], [first, first], [second, first],
            [first, [4, 1, 2, "private", 4]], [first, [4, True, 2, 3, 6]],
            [first, [4, 1, 2, 3, 6, 7]], [first, [4, 1, -2, 3, 2]],
            [first, [4, 1, 2, 0, 3]], [first, [4, 1, 2, 3, 9]],
            [first, [4, 1, 2, 3, 0]], [first, [2**53, 1, 2, 3, 6]],
            [first, [4, 1.2, 2, 3, 6]], [first, None], "secret",
        ):
            with self.assertRaises(ValueError):
                case_metrics(self.first, dict(result, samples=invalid), edits=2)
        with self.assertRaises(ValueError):
            case_metrics(self.first, result)
        with self.assertRaises(ValueError):
            case_metrics(self.first, dict(result, stage="compile", category="other"), edits=2)
        with self.assertRaises(ValueError):
            case_metrics(self.first, dict(result, stage="edit", category="private"), edits=2)

    @unittest.skipUnless(shutil.which("node"), "requires Node")
    def test_pending_edit_wait_rejects_timeouts_and_stale_samples(self):
        subprocess.run(["node", str(ROOT / "tests/browser_edits.mjs")], timeout=10, check=True)

    def test_edit_exclusion_is_allowlisted_and_preserves_previous_baseline_categories(self):
        for stage, category in (("edit", "excluded"), ("included_pdf", "range_excluded")):
            failure = dict(success(), stage=stage, category=category)
            old = case_metrics(self.first, failure, edits=1)
            baseline = {"cases": [old], "visible_edits": 1}
            _, previous = select_projects(self.manifest, "full", [], baseline, True, edits=1)
            for reason in ("failed", "superseded", "unchanged", "notVisible", "timedOut"):
                row = case_metrics(self.first, dict(failure, edit_exclusion=reason), edits=1)
                self.assertEqual(row["edit_exclusion"], reason)
                self.assertEqual(compare([row], previous)["regressions"], [])
                self.assertFalse(row["ok"])
            for invalid in ("private text", True, [], None):
                with self.assertRaisesRegex(ValueError, "invalid edit exclusion"):
                    case_metrics(self.first, dict(failure, edit_exclusion=invalid), edits=1)
                baseline["cases"] = [dict(old, edit_exclusion=invalid)]
                with self.assertRaisesRegex(ValueError, "invalid edit exclusion"):
                    select_projects(self.manifest, "full", [], baseline, True, edits=1)
        for invalid in (success(), dict(success(), stage="edit", category="timeout")):
            with self.assertRaisesRegex(ValueError, "invalid edit exclusion"):
                case_metrics(self.first, dict(invalid, edit_exclusion="timedOut"), edits=1)

    def test_edit_failure_preserves_completed_prefix_and_requires_same_workload(self):
        single = [3, 7, 8, 5, 20]
        for category in ("no_target", "ambiguous", "not_visible", "excluded", "timeout", "other"):
            error = dict(success(), samples=[single], stage="edit", category=category)
            row = case_metrics(self.first, error, edits=2)
            self.assertFalse(row["ok"])
            self.assertEqual(row["samples"], [single])
            report = {"cases": [row], "visible_edits": 2}
            selected, _ = select_projects(self.manifest, "full", [], report, True, edits=2)
            self.assertEqual(selected, [self.first])
            with self.assertRaisesRegex(ValueError, "different visible edit count"):
                select_projects(self.manifest, "full", [], report, True)
            with self.assertRaisesRegex(ValueError, "missing visible edit samples"):
                report["cases"] = [dict(row, ok=True)]
                select_projects(self.manifest, "full", [], report, True, edits=2)
        rows = [row, {"samples": [[3, 1, 2, 7, 10], [4, 8, 7, 15, 30]]}]
        self.assertEqual(edit_summary(rows, 2), {"requested": 4, "completed": 3, "p50_us": 20, "p95_us": 30})
        self.assertIsNone(edit_summary([{"samples": []}], 2)["p95_us"])

    def test_files_are_reextracted_without_cache_marker_and_hash_mismatch_never_reaches_browser(self):
        source = b"owned test input"
        project = dict(self.first, source_sha256=hashlib.sha256(source).hexdigest(), toplevel="main.tex")
        with tempfile.TemporaryDirectory() as directory:
            corpus = Path(directory)
            archive = corpus / "raw" / f"{self.key}{project['version']}.src"
            archive.parent.mkdir()
            archive.write_bytes(source)

            def observe(_, payload, timeout):
                self.assertEqual(timeout, CASE_TIMEOUT)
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
                self.assertNotIn("edits", send.call_args.args[1])
                self.assertNotIn("verifyPageGeometry", send.call_args.args[1])
                archive.write_bytes(source)
                send.side_effect = None
                send.return_value = dict(success(), samples=[[3, 1, 2, 3, 6]])
                self.assertTrue(measure(None, corpus, project, edits=1)["ok"])
                self.assertEqual(send.call_args.args[1]["edits"], 1)

    @unittest.skipUnless(os.environ.get("LATEXD_BROWSER_VIEWER"), "requires a local viewer build")
    def test_owned_visible_edits_reach_two_successive_revisions(self):
        viewer = Path(os.environ["LATEXD_BROWSER_VIEWER"]).resolve()
        config = {"viewer": str(viewer), "build": str(viewer / "build")}
        with tempfile.TemporaryDirectory() as directory:
            main = Path(directory) / "main.tex"
            source = "\\documentclass{article}\n\\begin{document}\nUniqueproject sample wording.\n\\end{document}"
            main.write_text(source, encoding="ascii")
            worker, _ = start_worker(config, None)
            try:
                assigned = {"folder": directory, "entry": "main.tex", "edits": 2}
                row = case_metrics(self.first, inspect_project(worker, assigned, CASE_TIMEOUT), edits=2)
                self.assertTrue(row["automatic"] and row["ok"], row)
                self.assertEqual(len(row["samples"]), 2)
                self.assertGreater(row["samples"][1][0], row["samples"][0][0])
                self.assertNotIn("Uniqueproject", json.dumps(row))
                self.assertEqual(main.read_text(encoding="ascii"), source)

                # Only page two has a word. The first, middle and last have
                # no eligible target. The word belongs to an
                # included file whose raw CRLF byte offsets differ in the UI.
                child = main.with_name("child.tex")
                child.write_bytes(b"% intro\r\nUniqueproject sample wording.")
                main.write_text(
                    r"\documentclass{article}\begin{document}123\newpage"
                    r"\input{child}\newpage 456\newpage 789\newpage 123\end{document}", encoding="ascii",
                )
                row = case_metrics(self.first, inspect_project(worker, assigned, CASE_TIMEOUT), edits=2)
                self.assertTrue(row["ok"], row)
                self.assertEqual(row["pages"], 5)
                self.assertEqual(len(row["samples"]), 2)
                self.assertEqual(child.read_bytes(), b"% intro\r\nUniqueproject sample wording.")

                child.write_bytes(b"123")
                row = case_metrics(self.first, inspect_project(worker, assigned, CASE_TIMEOUT), edits=2)
                self.assertFalse(row["ok"])
                self.assertEqual((row["stage"], row["category"], row["samples"]), ("edit", "no_target", []))
            finally:
                stop_worker(worker, force=False)

    @unittest.skipUnless(os.environ.get("LATEXD_BROWSER_VIEWER"), "requires Chromium")
    def test_hollow_svg_cannot_pass_and_frontend_hash_covers_lazy_modules(self):
        viewer = Path(os.environ["LATEXD_BROWSER_VIEWER"]).resolve()
        with tempfile.TemporaryDirectory() as directory:
            build = Path(directory)
            (build / "wasi").mkdir()
            (build / "wasi/test.wasm").write_bytes(b"test module")
            (build / "decoder.mjs").write_text('export default fetch("decoder.wasm");', encoding="ascii")
            (build / "decoder.wasm").write_bytes(b"test decoder")
            project = build / "project"
            project.mkdir()
            (project / "main.tex").write_text("sample", encoding="ascii")
            (build / "index.html").write_text("""
                <link rel="stylesheet" href="style.css">
                <input type="file" webkitdirectory>
                <select aria-label="LaTeX file"><option>main.tex</option></select>
                <div class="editor-status__badge--saved">Saved</div>
                <div aria-label="WebAssembly document preview" data-page-ids="a,b">
                  <a href="#">Download PDF</a>
                  <article class="display-list-page" data-page-id="a" data-page-rendered="true">
                    <svg viewBox="0 0 20 20" width="60" height="60">
                      <defs><clipPath><rect width="4" height="4"/></clipPath></defs>
                      <g id="destination"><circle cx="5" cy="5" r="1" fill="none"/></g>
                      <a><rect width="9" height="9" fill="transparent"/></a>
                    </svg>
                  </article>
                  <article class="display-list-page" data-page-id="b" data-page-rendered="true">
                    <svg viewBox="0 0 20 20" width="60" height="60">
                      <defs></defs><a><path d="M2 2 H16 V16 Z"/></a>
                    </svg>
                  </article>
                </div>
                <script src="preview.js"></script>
            """, encoding="ascii")
            (build / "preview.js").write_text("""
                const preview = document.querySelector("[data-page-ids]");
                Promise.all([fetch("wasi/test.wasm"), import("./decoder.mjs").then(m => m.default)])
                  .then(() => preview.dataset.buildRevision = "1");
                document.querySelector("input").onchange = () => {
                  const blob = new Blob(["%PDF-", "a".repeat(300), "%%EOF"], { type: "application/pdf" });
                  preview.querySelector("a").href = URL.createObjectURL(blob);
                  preview.dataset.buildRevision = "2";
                };
            """, encoding="ascii")
            config = {"viewer": str(viewer), "build": str(build)}
            assigned = {"folder": str(project), "entry": "main.tex"}
            fingerprints = set()
            for css, expected in (("path { visibility: hidden }", 0), ("", 1)):
                (build / "style.css").write_text(css, encoding="ascii")
                worker, boot = start_worker(config, None)
                try:
                    files = [
                        [url, hashlib.sha256((build / (url or "index.html")).read_bytes()).hexdigest()]
                        for url in ("", "decoder.mjs", "decoder.wasm", "preview.js", "style.css")
                    ]
                    encoded = json.dumps(files, separators=(",", ":")).encode()
                    self.assertEqual(boot["viewer_sha256"], hashlib.sha256(encoded).hexdigest())
                    fingerprints.add(boot["viewer_sha256"])
                    row = case_metrics(self.first, inspect_project(worker, assigned, CASE_TIMEOUT))
                    self.assertEqual(row["painted_pages"], expected)
                    self.assertEqual(row["ok"], bool(expected))
                    if not expected:
                        self.assertEqual(row["stage"], "preview")
                finally:
                    stop_worker(worker, force=False)
            self.assertEqual(len(fingerprints), 2)

    @unittest.skipUnless(os.environ.get("LATEXD_BROWSER_VIEWER"), "requires a local viewer build")
    def test_local_viewer_imports_owned_fixtures_and_rejects_a_stale_preview(self):
        viewer = Path(os.environ["LATEXD_BROWSER_VIEWER"]).resolve()
        config = {"viewer": str(viewer), "build": str(viewer / "build")}
        with tempfile.TemporaryDirectory() as directory:
            worker, boot = start_worker(config, None)
            try:
                self.assertRegex(boot["sha"], r"^[0-9a-f]{64}$")
                self.assertRegex(boot["viewer_sha256"], r"^[0-9a-f]{64}$")
                project = Path(directory)
                main = project / "main.tex"
                main.write_bytes((ROOT / "fixtures/components/page-breaks.tex").read_bytes())
                assigned = {"folder": directory, "entry": "main.tex"}
                initial = case_metrics(self.first, inspect_project(worker, assigned, CASE_TIMEOUT))
                self.assertTrue(initial["automatic"] and initial["ok"])
                self.assertGreater(initial["pages"], 1)
                many_pages = (
                    r"\documentclass{article}\begin{document}"
                    + "\n\\newpage\n".join(f"Section {i}" for i in range(120))
                    + r"\end{document}"
                )
                main.write_text(many_pages, encoding="ascii")
                long = case_metrics(self.first, inspect_project(worker, assigned, CASE_TIMEOUT))
                self.assertTrue(long["ok"])
                self.assertEqual(long["pages"], 120)
                self.assertEqual(long["painted_pages"], 3)
                main.write_text(r"\errmessage{private excerpt}", encoding="ascii")
                error = case_metrics(self.first, inspect_project(worker, assigned, CASE_TIMEOUT))
                self.assertFalse(error["ok"] or error["pdf"])
                self.assertEqual(error["stage"], "compile")
                self.assertNotIn("private excerpt", json.dumps(error))
                main.write_text(r"\documentclass{article}\errmessage{expected failure}", encoding="ascii")
                (project / "second.tex").write_bytes((ROOT / "fixtures/components/paragraphs.tex").read_bytes())
                manual = case_metrics(self.first, inspect_project(
                    worker, dict(assigned, entry="second.tex"), CASE_TIMEOUT
                ))
                self.assertTrue(manual["ok"] and manual["manual"])
            finally:
                stop_worker(worker, force=False)


class WorkerDeadlineTests(unittest.TestCase):
    """Exercise actual pipe stalls and EOF with tiny stand-in worker processes."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.args = SimpleNamespace(
            output=root / "browser.json", baseline=None, expected_sha256=None, tier="full",
            case=[], failed_only=False, case_timeout=0.4, latexd=root, build=None, url=None,
            strict=True, require_automatic=False, corpus=root, expected_viewer_sha256=None,
            verify_included_pdf=False, verify_page_geometry=False, visible_edits=0,
            shard_index=0, shard_count=1,
        )
        self.boot = {
            "sha": "a" * 64, "viewer_sha256": "c" * 64,
            "browser": "145.0", "viewport": {"width": 10, "height": 10},
        }
        source = b"owned test project"
        (root / "raw").mkdir()
        self.manifest = {"cases": []}
        for key in ("1001.0010", "1001.0020"):
            (root / "raw" / f"{key}v1.src").write_bytes(source)
            self.manifest["cases"].append({
                "arxiv_id": key, "version": "v1", "source_sha256": hashlib.sha256(source).hexdigest(),
                "toplevel": "main.tex",
            })

    def launch(self, first, replacement=None):
        def start(config, expected_sha, expected_viewer_sha):
            if "downloadsPath" in config:
                self.downloads = Path(config["downloadsPath"])
                (self.downloads / "staging").write_bytes(b"owned")
            if expected_sha is None:
                boot, action = self.boot, first
            else:
                self.assertEqual(expected_sha, self.boot["sha"])
                boot, action = replacement or self.boot, f"print({json.dumps(success())!r})"
            script = (
                "import sys, time\n"
                "sys.stdin.readline()\n"
                f"print({json.dumps(boot)!r})\n"
                "sys.stdin.readline()\n"
                f"{action}\n"
                "sys.stdin.read()\n"
            )
            with patch("run_browser_suite.WORKER_COMMAND", [sys.executable, "-u", "-c", script]):
                return start_worker(config, expected_sha, expected_viewer_sha)

        with (
            patch("run_browser_suite.read_manifest", return_value=self.manifest),
            patch("run_browser_suite.start_worker", side_effect=start),
            patch("builtins.print"),
        ):
            return run(self.args)

    def test_stalled_and_exited_workers_are_recorded_and_replaced(self):
        for action, category, manual in [
            ("time.sleep(30)", "timeout", False),
            ("print('{\"event\":\"manual\"}'); time.sleep(30)", "timeout", True),
            ("sys.exit(2)", "worker_exit", False),
            ("sys.stdout.write('{'); sys.exit(2)", "worker_exit", False),
            ("print('{\"event\":\"disconnected\"}')", "worker_exit", False),
            ("print('{\"event\":\"renderer_crash\"}')", "renderer_crash", False),
        ]:
            with self.subTest(action=action):
                self.assertTrue(self.launch(action))
                report = json.loads(self.args.output.read_text(encoding="utf-8"))
                first, second = report["cases"]
                self.assertFalse(first["ok"])
                self.assertEqual((first["stage"], first["category"]), ("worker", category))
                self.assertEqual(first["manual"], manual)
                self.assertTrue(second["ok"])
                self.assertEqual(report["viewer_sha256"], self.boot["viewer_sha256"])
                self.assertEqual(first["painted_pages"], 0)
                self.assertEqual(report["summary"]["passed"], 1)
                select_projects(self.manifest, "full", [], report, False)

    def test_shards_split_the_selection_and_identify_themselves(self):
        self.args.shard_count = 2
        for index, key in enumerate(("1001.0010", "1001.0020")):
            self.args.shard_index = index
            self.assertFalse(self.launch(f"print({json.dumps(success())!r})"))
            report = json.loads(self.args.output.read_bytes())
            self.assertEqual([row["id"] for row in report["cases"]], [key])
            self.assertEqual((report["shard_index"], report["shard_count"]), (index, 2))
            self.assertEqual(report["selected"], 1)
        self.args.shard_index = 2
        with self.assertRaisesRegex(ValueError, "shard_index"):
            self.launch("sys.exit(2)")

    def test_case_deadline_still_bounds_the_entire_visible_edit_attempt(self):
        self.args.visible_edits = 1
        self.manifest["cases"] = self.manifest["cases"][:1]
        self.assertTrue(self.launch("time.sleep(30)"))
        row = json.loads(self.args.output.read_bytes())["cases"][0]
        self.assertEqual((row["stage"], row["category"], row["samples"]), ("worker", "timeout", []))
        self.assertNotIn("edit_exclusion", row)

    def test_geometry_proof_is_strict_bounded_and_reports_only_numeric_evidence(self):
        self.args.verify_page_geometry = True
        self.args.strict = False
        self.manifest["cases"] = self.manifest["cases"][:1]
        self.assertTrue(self.launch("sys.exit(2)"))
        self.assertFalse(self.downloads.exists())
        evidence = {"pages": 2, "max_error_pt": 0.012, "name": "private"}
        result = dict(success(), page_geometry=evidence)
        self.assertFalse(self.launch(f"print({json.dumps(result)!r})"))
        report = json.loads(self.args.output.read_bytes())
        self.assertTrue(report["verify_page_geometry"])
        self.assertNotIn("private", json.dumps(report))
        self.assertEqual(report["summary"]["page_geometry"], {
            "documents": 1, "pages": 2, "max_error_pt": 0.012,
        })
        select_projects(self.manifest, "full", [], report, False)
        for invalid in (
            None, {}, dict(evidence, pages=1), dict(evidence, pages=True),
            dict(evidence, max_error_pt="private"), dict(evidence, max_error_pt=-1),
            dict(evidence, max_error_pt=0.051), dict(evidence, max_error_pt=float("nan")),
        ):
            report["cases"][0]["page_geometry"] = invalid
            with self.assertRaisesRegex(ValueError, "page geometry"):
                select_projects(self.manifest, "full", [], report, False)
        with self.assertRaisesRegex(ValueError, "page geometry"):
            self.launch(f"print({json.dumps(success())!r})")
        oversized = dict(success(), pages=1025, page_geometry=dict(evidence, pages=1025))
        with self.assertRaisesRegex(ValueError, "page geometry"):
            self.launch(f"print({json.dumps(oversized)!r})")

        error = dict(success(), stage="page_geometry", category="dimensions")
        self.assertTrue(self.launch(f"print({json.dumps(error)!r})"))
        self.args.baseline = self.args.output
        self.args.output = self.args.output.with_name("retry.json")
        self.assertTrue(self.launch(f"print({json.dumps(error)!r})"))
        summary = json.loads(self.args.output.read_bytes())["summary"]
        self.assertEqual(summary["regressions"], [])
        self.assertEqual(summary["page_geometry"], {"documents": 0, "pages": 0, "max_error_pt": None})

    def test_edit_mode_fails_even_on_unchanged_baseline_failure(self):
        self.args.visible_edits = 2
        self.args.strict = False
        self.manifest["cases"] = self.manifest["cases"][:1]
        error = dict(success(), stage="edit", category="excluded", samples=[[3, 5, 7, 10, 22]])
        command = f"print({json.dumps(error)!r})"
        self.assertTrue(self.launch(command))
        report = json.loads(self.args.output.read_bytes())
        self.assertEqual(report["visible_edits"], 2)
        self.assertEqual(report["summary"]["edit_to_visible"], {
            "requested": 2, "completed": 1, "p50_us": 22, "p95_us": 22,
        })
        self.args.baseline = self.args.output
        self.args.output = self.args.output.with_name("retry.json")
        self.assertTrue(self.launch(command))
        self.assertEqual(json.loads(self.args.output.read_bytes())["summary"]["regressions"], [])

    def test_different_replacement_digest_keeps_the_recorded_failure(self):
        with self.assertRaisesRegex(ValueError, "WASI SHA-256"):
            self.launch("sys.exit(2)", dict(self.boot, sha="b" * 64))
        report = json.loads(self.args.output.read_text(encoding="utf-8"))
        self.assertEqual(report["selected"], 2)
        self.assertEqual(len(report["cases"]), 1)
        self.assertEqual(report["cases"][0]["category"], "worker_exit")

    def test_viewer_digest_checked_at_boot_and_on_restart_with_same_wasi(self):
        self.args.expected_viewer_sha256 = "d" * 64
        with self.assertRaisesRegex(ValueError, "viewer SHA-256"):
            self.launch("sys.exit(2)")
        self.assertFalse(self.args.output.exists())
        self.args.expected_viewer_sha256 = None
        with self.assertRaisesRegex(ValueError, "viewer SHA-256"):
            self.launch("sys.exit(2)", dict(self.boot, viewer_sha256="d" * 64))
        report = json.loads(self.args.output.read_text(encoding="utf-8"))
        self.assertEqual(report["viewer_sha256"], self.boot["viewer_sha256"])
        self.assertEqual(len(report["cases"]), 1)
        self.boot["viewer_sha256"] = "invalid"
        with self.assertRaisesRegex(ValueError, "invalid browser metadata"):
            self.launch("sys.exit(2)")

    def test_invalid_metrics_and_stalled_boot_do_not_fabricate_rows(self):
        self.args.output.write_text("prior report", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.launch("print('{}')")
        with (
            patch("run_browser_suite.BOOT_TIMEOUT", 0.2),
            patch("run_browser_suite.WORKER_COMMAND", [sys.executable, "-c", "import time; time.sleep(30)"]),
            self.assertRaises(TimeoutError),
        ):
            start_worker({}, None)
        self.assertEqual(self.args.output.read_text(encoding="utf-8"), "prior report")
