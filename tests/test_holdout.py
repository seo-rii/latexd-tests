from __future__ import annotations

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import draw_holdout  # noqa: E402
from draw_holdout import (  # noqa: E402
    MAX_ATTEMPTS, STRATA, Arxiv, belongs, draw, draw_place, months, places,
    query_url, read_feed,
)
from manifest import ManifestError, read_manifest, validate_manifest  # noqa: E402
from run_suite import DEFAULT_MANIFEST  # noqa: E402


FEED = """<feed xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/"
 xmlns:arxiv="http://arxiv.org/schemas/atom" xmlns="http://www.w3.org/2005/Atom">
<opensearch:totalResults>{total}</opensearch:totalResults>{entry}</feed>"""
ENTRY = """<entry><id>http://arxiv.org/abs/{id}</id><category term="cs.DM"/>
<arxiv:primary_category term="cs.CL"/></entry>"""


def as_holdout(count: int = 30) -> dict:
    """Turn development papers into a holdout with one uniform contract."""
    manifest = read_manifest(DEFAULT_MANIFEST)
    cases = [case for case in manifest["cases"] if case["fidelity_profile"] == "discovery"][:count]
    fields: dict[str, int] = {}
    for case in cases:
        case.pop("allowed_findings", None)
        case["ci_tier"] = "full"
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


if __name__ == "__main__":
    unittest.main()
