from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]

import draw_holdout  # noqa: E402
import run_holdout  # noqa: E402
from aggregate_corpus import aggregate, markdown, without_papers  # noqa: E402
from draw_holdout import (  # noqa: E402
    BENCHMARK_MANIFEST, DEFAULT_SEED, MAX_ATTEMPTS, STRATA, Arxiv, belongs, draw, draw_place, months, places,
    query_url, read_feed,
)
from manifest import (  # noqa: E402
    OPTIONAL_FIDELITY_THRESHOLDS, ManifestError, read_manifest, validate_manifest,
)
from refresh_licensed_manifest import DEFAULT_CASE_CONTRACT, read_seed  # noqa: E402
from run_suite import DEFAULT_MANIFEST, manifest_digest  # noqa: E402
import test_corpus_coverage  # noqa: E402
from test_corpus_coverage import measured  # noqa: E402


FEED = """<feed xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/"
 xmlns:arxiv="http://arxiv.org/schemas/atom" xmlns="http://www.w3.org/2005/Atom">
<opensearch:totalResults>{total}</opensearch:totalResults>{entry}</feed>"""
ENTRY = """<entry><id>http://arxiv.org/abs/{id}</id><category term="cs.DM"/>
<arxiv:primary_category term="cs.CL"/></entry>"""


def as_holdout(count: int = 30) -> dict:
    """Turn development papers into a holdout with one uniform contract."""
    manifest = read_manifest(DEFAULT_MANIFEST)
    cases = manifest["cases"][:count]
    fields: dict[str, int] = {}
    for case in cases:
        for field in (*OPTIONAL_FIDELITY_THRESHOLDS, "expected_render_mode", "allowed_findings"):
            case.pop(field, None)
        case.update(DEFAULT_CASE_CONTRACT, ci_tier="full")
        fields[case["field"]] = fields.get(case["field"], 0) + 1
    return {
        **manifest, "purpose": "holdout", "cases": cases,
        "coverage_contract": {"exact_case_count": count, "field_counts": fields},
    }


class HoldoutManifestTests(unittest.TestCase):
    def test_holdout_has_one_contract_for_all_papers(self):
        validate_manifest(as_holdout())
        for change in (
            {"fidelity_profile": "calibrated"}, {"min_unique_token_jaccard": 0.5},
            {"expected_render_mode": "semantic_layout"}, {"allowed_findings": []},
            {"allowed_build_failure_diagnostics": ["error"]},
            {"max_page_count_delta": 2}, {"min_common_token_ratio": 0.5}, {"min_first_page_ink_ratio": 0.5},
            {"min_oracle_tokens": 51}, {"min_internal_tokens": 21},
        ):
            payload = as_holdout()
            payload["cases"][3].update(change)
            with self.subTest(change=change), self.assertRaisesRegex(ManifestError, "holdout paper"):
                validate_manifest(payload)

    def test_holdout_needs_declared_strata(self):
        payload = as_holdout()
        del payload["coverage_contract"]
        with self.assertRaisesRegex(ManifestError, "needs a coverage_contract"):
            validate_manifest(payload)


class HoldoutDrawTests(unittest.TestCase):
    def test_places_follow_the_development_counts(self):
        counts = read_manifest(DEFAULT_MANIFEST)["coverage_contract"]["field_counts"]
        self.assertEqual(set(STRATA), set(counts))
        result = places(counts, 30)
        self.assertEqual(sum(result.values()), 30)
        self.assertTrue(all(result.values()))
        self.assertEqual(places({"a": 5, "b": 5, "c": 5}, 4), {"a": 2, "b": 1, "c": 1})

    def test_parts_cover_every_month_once(self):
        for first_year in (2000, 2008, 2018):
            for count in (1, 2, 3):
                parts = [month for place in range(count) for month in months(first_year, place, count)]
                self.assertEqual(parts[0], f"{first_year}-01")
                self.assertEqual(parts[-1], "2025-12")
                self.assertEqual(len(set(parts)), len(parts))
                self.assertEqual(len(parts), 12 * (2026 - first_year))

    def test_draw_is_fixed_by_the_written_rule(self):
        self.assertEqual(draw("economics", 0, 0), draw("economics", 0, 0))
        self.assertEqual(
            len({draw(field, place, attempt) for field in STRATA for place in range(3) for attempt in range(5)}),
            len(STRATA) * 15,
        )

    def test_category_patterns_and_month_window(self):
        self.assertTrue(belongs("astro-ph", ("astro-ph", "astro-ph.*")))
        self.assertTrue(belongs("astro-ph.CO", ("astro-ph", "astro-ph.*")))
        self.assertFalse(belongs("cs.CLX", ("cs.CL",)))
        self.assertFalse(belongs("math.ST", STRATA["mathematics"][1]))
        url = query_url(("cs.CL", "stat.*"), "2012-02", 7)
        self.assertIn("201202010000+TO+201202292359", url)
        self.assertIn("start=7", url)

    def test_feed_reports_versionless_ids_and_primary_category(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "feed.xml"
            for name in ("1304.4086", "math/0211159"):
                path.write_text(FEED.format(total=17, entry=ENTRY.format(id=name + "v12")))
                self.assertEqual(read_feed(path), (17, name, "cs.CL"))
            path.write_text(FEED.format(total=0, entry=""))
            self.assertEqual(read_feed(path), (0, None, None))
            for broken in (FEED.format(total="", entry=""), FEED.format(total=1, entry=ENTRY.format(id="x"))):
                path.write_text(broken)
                with self.assertRaises(ValueError):
                    read_feed(path)

    def test_first_eligible_candidate_wins_and_every_rejection_is_logged(self):
        found = [
            ("1101.0001", "cs.CL"), ("1101.0002", "cs.CV"), ("1101.0003", "cs.CL"), ("1101.0004", "cs.CL"),
        ]
        # One request counts the month and a second one fetches the position.
        answers = [(0, None, None), *((1, *entry) for entry in found for _ in range(2))]
        index = Mock()
        index.query.side_effect = answers
        log = []
        with patch("draw_holdout.reject_reason", side_effect=["pdf_pages", None]):
            chosen = draw_place(
                index, "natural_language_processing", 1, 3, {"1101.0001"}, log
            )
        self.assertEqual(chosen, "1101.0004")
        self.assertEqual(
            [entry["result"] for entry in log],
            ["empty_month", "duplicate", "primary_category", "pdf_pages", "selected"],
        )
        self.assertEqual(index.query.call_count, len(answers))
        self.assertTrue({call.args[1] for call in index.query.call_args_list} <= set(months(2000, 1, 3)))
        self.assertEqual([entry["attempt"] for entry in log], list(range(5)))

    def test_draw_gives_up_instead_of_relaxing_the_rule(self):
        index = Mock()
        index.query.return_value = (0, None, None)
        log = []
        with self.assertRaisesRegex(ValueError, "no eligible paper"):
            draw_place(index, "economics", 0, 1, set(), log)
        self.assertEqual(len(log), MAX_ATTEMPTS)

    def test_requests_are_cached_spaced_and_anonymous(self):
        now = [100.0]
        waits = []

        def fetch(url, target, *, force, user_agent):
            self.assertNotIn("latexd", user_agent)
            target.write_text(url)

        def sleep(seconds):
            waits.append(seconds)
            now[0] += seconds

        with (
            tempfile.TemporaryDirectory() as directory,
            patch("draw_holdout.fetch_file", side_effect=fetch) as fetched,
            patch("draw_holdout.time.monotonic", side_effect=lambda: now[0]),
            patch("draw_holdout.time.sleep", side_effect=sleep),
        ):
            arxiv = Arxiv(Path(directory), 3.0)
            arxiv.get("https://arxiv.org/abs/a", "a")
            now[0] += 1
            arxiv.get("https://arxiv.org/abs/b", "b")
            arxiv.get("https://arxiv.org/abs/a", "a")
        self.assertEqual(waits, [2.0])
        self.assertEqual(fetched.call_count, 2)

    def test_command_refuses_a_second_draw_and_a_shorter_delay(self):
        with tempfile.TemporaryDirectory() as directory:
            existing = Path(directory) / "seed.json"
            existing.write_text("{}")
            for arguments, message in (
                (["--output", str(existing)], "never drawn again"),
                (["--output", str(existing) + ".new", "--delay", "1"], "at least"),
            ):
                errors = io.StringIO()
                with (
                    patch.object(sys, "argv", ["draw_holdout.py", *arguments]),
                    redirect_stderr(errors), self.assertRaises(SystemExit),
                ):
                    draw_holdout.main()
                self.assertIn(message, errors.getvalue())


class PinnedHoldoutTests(unittest.TestCase):
    """Check the committed draw against the rule that was committed before it."""

    def setUp(self):
        self.seed, self.selected = read_seed(DEFAULT_SEED)
        self.manifest = read_manifest(run_holdout.DEFAULT_MANIFEST)

    def test_manifest_pins_the_drawn_papers_outside_the_other_corpora(self):
        self.assertEqual(self.manifest["purpose"], "holdout")
        cases = self.manifest["cases"]
        self.assertEqual([(case["field"], case["arxiv_id"]) for case in cases], self.selected)
        self.assertEqual(len(cases), 30)
        known = {
            case["arxiv_id"]
            for path in (DEFAULT_MANIFEST, BENCHMARK_MANIFEST) for case in read_manifest(path)["cases"]
        }
        self.assertFalse(known & {case["arxiv_id"] for case in cases})
        for case in cases:
            self.assertEqual({key: case[key] for key in DEFAULT_CASE_CONTRACT}, DEFAULT_CASE_CONTRACT)
            self.assertTrue(belongs(case["primary_category"], STRATA[case["field"]][1]))

    def test_log_follows_the_written_rule_without_gaps(self):
        development = read_manifest(DEFAULT_MANIFEST)["coverage_contract"]["field_counts"]
        counts = places(development, 30)
        self.assertEqual({field: len(ids) for field, ids in self.seed["fields"].items()}, counts)
        expected = iter(self.seed["draws"])
        for field, count in counts.items():
            for place in range(count):
                span = months(STRATA[field][0], place, count)
                for attempt in range(MAX_ATTEMPTS):
                    entry = next(expected)
                    self.assertEqual((entry["field"], entry["place"], entry["attempt"]), (field, place, attempt))
                    by_month, by_position = draw(field, place, attempt)
                    self.assertEqual(entry["month"], span[by_month % len(span)])
                    if entry["result"] != "empty_month":
                        self.assertEqual(entry["position"], by_position % entry["submissions"])
                    if entry["result"] == "selected":
                        self.assertEqual(entry["arxiv_id"], self.seed["fields"][field][place])
                        break
        self.assertIsNone(next(expected, None))


class HoldoutReportTests(unittest.TestCase):
    def setUp(self):
        self.manifest = as_holdout()
        # Take the settings that belong to the rows of measured().
        corpus = test_corpus_coverage.CorpusCoverageTests()
        corpus.setUp()
        self.shard = {
            "schema_version": 1, "shard_index": 0, "shard_count": 1,
            "cases": [measured(case) for case in self.manifest["cases"]],
            "run": dict(corpus.run, manifest_sha256=manifest_digest(self.manifest)),
        }
        self.shard["cases"][4].update(
            metric_findings=["build_failed"], unexpected_findings=["build_failed"], pdf_comparison=None,
        )

    def assert_anonymous(self, text):
        for case in self.manifest["cases"]:
            for key in ("arxiv_id", "title", "source_sha256", "pdf_sha256"):
                self.assertNotIn(case[key], text)

    def test_a_new_group_of_the_aggregate_is_not_published(self):
        groups = {"by_field": {case["field"]: {"checked": 1} for case in self.manifest["cases"]}}
        result = without_papers({"cases": [], "by_render_mode": {"mixed": {}}, **groups})
        self.assertEqual((result["by_field"], result["by_render_mode"]), ({}, {}))

    def test_aggregate_has_totals_and_findings_but_no_papers(self):
        result = aggregate(self.manifest, "full", [self.shard], [])
        self.assertEqual(result["cases"], [])
        self.assertEqual(result["by_render_mode"], {})
        self.assertEqual(result["findings"], {"build_failed": 1})
        self.assertEqual((result["summary"]["checked"], result["summary"]["clean"]), (30, 29))
        report = markdown(result)
        self.assertIn("## Holdout corpus", report)
        self.assertIn("1 with build_failed", report)
        self.assertNotIn("Mode rows", report)
        self.assert_anonymous(json.dumps(result) + report)
        with self.assertRaisesRegex(ValueError, "one by one"):
            aggregate(self.manifest, "full", [self.shard], [self.shard])

    def run_command(self, suite, render, revisions=("a" * 40, "b" * 40)):
        def execute(command, **options):
            self.assertIn("run_suite.py", command[1])
            self.assertIn("--report-only", command)
            reports = Path(command[command.index("--report-dir") + 1])
            self.reports.append(reports)
            return suite(reports, options["stdout"])

        self.reports = []
        output, errors = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "holdout.json"
            manifest.write_text(json.dumps(self.manifest), encoding="utf-8")
            target = Path(directory) / "result.json"
            argv = [
                "run_holdout.py", "--latexd", directory, "--latexd-bin", "latexd", "--no-fetch",
                "--manifest", str(manifest), "--output", str(target), "--samples", "2",
            ]
            with (
                patch.object(sys, "argv", argv), patch("run_holdout.subprocess.run", side_effect=execute),
                patch("run_holdout.run_cold_renderer", side_effect=render),
                patch("run_holdout.checkout_revision", side_effect=revisions),
                redirect_stdout(output), redirect_stderr(errors),
            ):
                try:
                    run_holdout.main()
                except SystemExit as error:
                    self.assertTrue(error.code)
            result = json.loads(target.read_text(encoding="utf-8")) if target.exists() else None
        self.assertFalse(any(path.exists() for path in self.reports))
        return result, output.getvalue(), errors.getvalue()

    def test_command_publishes_totals_and_removes_everything_else(self):
        calls = []

        def suite(reports, log):
            log.write(b"running isolated oracle case " + self.manifest["cases"][0]["arxiv_id"].encode())
            (reports / "summary.json").write_text(json.dumps(self.shard), encoding="utf-8")
            return subprocess.CompletedProcess([], 0)

        def render(renderer, binary, source, toplevel, name, timeout):
            calls.append(name)
            index = int(name.removeprefix("holdout-"))
            if index == 4:
                print(self.manifest["cases"][4]["arxiv_id"], file=sys.stderr)
                raise RuntimeError(f"failed for {name}")
            # The slow first run must not count.
            return (9000.0 if calls.count(name) == 1 else 100.0 + index, 1)

        result, output, errors = self.run_command(suite, render)
        self.assert_anonymous(json.dumps(result) + output + errors)
        self.assertEqual(result["findings"], {"build_failed": 1})
        self.assertEqual(result["latency"], {
            "metric": "render_ir_process_ms", "samples_per_paper": 2, "papers": 30, "failed": 1,
            "p50_ms": 115.0, "p95_ms": 128.0,
        })
        self.assertIn("29 of 30 papers", output)

    def test_harness_error_shows_only_its_last_line(self):
        def suite(reports, log):
            log.write(b"paper fidelity: jaccard=0.1\nValueError: oracle is missing\n\n")
            return subprocess.CompletedProcess([], 1)

        result, output, errors = self.run_command(suite, None)
        self.assertIsNone(result)
        self.assertIn("oracle is missing", errors)
        self.assertNotIn("jaccard", output + errors)

    def test_unidentified_commits_stop_the_command_before_the_run(self):
        for revisions, message in ((("a" * 40, None), "suite checkout"), ((None,), "latexd checkout")):
            with self.subTest(message=message):
                result, _, errors = self.run_command(None, None, revisions)
                self.assertIsNone(result)
                self.assertEqual(self.reports, [])
                self.assertIn(message, errors)

    def test_development_corpus_cannot_use_the_holdout_command(self):
        errors = io.StringIO()
        argv = ["run_holdout.py", "--latexd", ".", "--no-fetch", "--manifest", str(DEFAULT_MANIFEST)]
        with patch.object(sys, "argv", argv), redirect_stderr(errors), self.assertRaises(SystemExit):
            run_holdout.main()
        self.assertIn("only runs a holdout", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
