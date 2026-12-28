from __future__ import annotations

import copy
import hashlib
import io
import json
import shutil
import sys
import tarfile
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import classify_content  # noqa: E402
import refresh_licensed_manifest  # noqa: E402
from classify_content import (  # noqa: E402
    LIMITS,
    bibliography_entry_count,
    choose_class,
    figure_count,
    math_glyph_share,
    measure_features,
)
from manifest import (  # noqa: E402
    CLASS_BUDGET_COUNTS,
    CLASS_BUDGET_RATIOS,
    CONTENT_CLASSES,
    OPTIONAL_FIDELITY_THRESHOLDS,
    ManifestError,
    case_budget,
    read_manifest,
    validate_manifest,
)
from page_checks import PAGE_FINDINGS, page_check_findings  # noqa: E402
from test_page_checks import text, write_pdf  # noqa: E402

MANIFEST = ROOT / "corpus" / "famous-arxiv-non-cc0.json"


class ClassificationTests(unittest.TestCase):
    def test_math_share_counts_glyphs_of_math_fonts_without_markup(self) -> None:
        xml = "\n".join([
            '\t<fontspec id="0" size="10" family="ABCDEF+CMR10" color="#000000"/>',
            '\t<fontspec id="1" size="10" family="ABCDEF+CMMI10" color="#000000"/>',
            '<text top="1" left="1" width="9" height="9" font="0"><b>six</b> let</text>',
            '<text top="1" left="1" width="9" height="9" font="1">&lt; x</text>',
        ])
        self.assertEqual(math_glyph_share(xml), 0.25)
        self.assertEqual(math_glyph_share(""), 0.0)

    def test_figures_are_counted_once_and_only_at_the_start_of_a_line(self) -> None:
        body = "Figure 1: a\nFig. 2.1. b\nFig. 2.2. c\nsee Figure 9\n  FIGURE 1 again\nFig. iv d\n"
        self.assertEqual(figure_count(body), 4)

    def test_bibliography_uses_the_longest_list_and_ignores_comments(self) -> None:
        paper = b"\\bibitem{a}\n% \\bibitem{b}\n\\bibitem{c} 5\\% \\bibitem{d}\n"
        self.assertEqual(bibliography_entry_count([paper, b"\\entry{a}{book}{}\n\\entry{b}{book}{}"]), 3)
        self.assertEqual(bibliography_entry_count([]), 0)

    def test_largest_excess_decides_and_text_is_the_default(self) -> None:
        none = dict.fromkeys(LIMITS, 0.0)
        self.assertEqual(choose_class(none), "text_heavy")
        for name, limit in LIMITS.items():
            self.assertEqual(choose_class({**none, name: limit}), name)
            self.assertEqual(choose_class({**none, name: limit * 0.99}), "text_heavy")
        both = {**none, "math_heavy": LIMITS["math_heavy"] * 1.5, "figure_heavy": LIMITS["figure_heavy"] * 2}
        self.assertEqual(choose_class(both), "figure_heavy")

    @unittest.skipUnless(all(map(shutil.which, ("pdfinfo", "pdftotext", "pdftohtml"))), "needs Poppler")
    def test_features_are_counted_per_page_of_a_real_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            pdf = write_pdf(Path(temporary) / "paper.pdf", [text(20, 100, "Figure 1: a"), text(20, 100, "b")])
            features = measure_features(pdf, [b"\\bibitem{a}" * 12])
        self.assertEqual(features, {"math_heavy": 0.0, "figure_heavy": 0.5, "bibliography_heavy": 6.0})
        self.assertEqual(choose_class(features), "bibliography_heavy")


@unittest.skipUnless(all(map(shutil.which, ("pdfinfo", "pdftotext", "pdftohtml"))), "needs Poppler")
class ClassCommandTests(unittest.TestCase):
    """Run both commands that write a class on one paper whose source lists many references."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.paper = b"\\documentclass{article}\n\\begin{document}\n\\input{refs.bbl}\n\\end{document}\n"
        self.references = b"\\bibitem{a}\n" * 12
        payload = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.case = next(case for case in payload["cases"] if case["content_class"] == "text_heavy")
        payload["cases"] = [self.case]
        payload["coverage_contract"] = {"exact_case_count": 1, "field_counts": {self.case["field"]: 1}}
        self.budgets = payload["content_class_budgets"]
        self.payload = payload
        self.manifest = self.root / "manifest.json"

    def write_manifest(self) -> None:
        self.manifest.write_text(json.dumps(self.payload), encoding="utf-8")

    def run_main(self, module, *arguments: object) -> dict:
        command = [module.__name__, "--manifest", self.manifest, *arguments]
        with patch.object(sys, "argv", [str(item) for item in command]), redirect_stdout(io.StringIO()):
            module.main()
        return json.loads(self.manifest.read_text(encoding="utf-8"))

    def test_classification_needs_the_source_and_the_pinned_pdf(self) -> None:
        name = self.case["arxiv_id"]
        pdf = self.root / "pdfs" / f"{name}.pdf"
        source = self.root / "sources" / name / self.case["toplevel"]
        for path in (pdf, source):
            path.parent.mkdir(parents=True)
        write_pdf(pdf, [text(20, 100, "a")])
        self.write_manifest()
        for message in ("is not in", "not the pinned version"):
            errors = io.StringIO()
            with redirect_stderr(errors), self.assertRaises(SystemExit):
                self.run_main(classify_content, "--corpus", self.root, "--write")
            self.assertIn(message, errors.getvalue())
            self.assertEqual(json.loads(self.manifest.read_text(encoding="utf-8")), self.payload)
            source.write_bytes(self.paper)
        (source.parent / "refs.bbl").write_bytes(self.references)
        self.case["pdf_sha256"] = hashlib.sha256(pdf.read_bytes()).hexdigest()
        self.write_manifest()
        changed = self.run_main(classify_content, "--corpus", self.root, "--write")["cases"][0]
        self.assertEqual(changed, {**self.case, "content_class": "bibliography_heavy"})

    def test_refresh_keeps_the_budgets_and_classifies_a_new_version(self) -> None:
        def fetch(url: str, target: Path, **_) -> bool:
            target.parent.mkdir(parents=True, exist_ok=True)
            if "/pdf/" in url:
                write_pdf(target, [text(20, 100, "a")])
            elif "/e-print/" in url:
                with tarfile.open(target, "w") as archive:
                    for name, data in (("main.tex", self.paper), ("refs.bbl", self.references)):
                        member = tarfile.TarInfo(name)
                        member.size = len(data)
                        archive.addfile(member, io.BytesIO(data))
            return False

        name = self.case["arxiv_id"]
        seed = self.root / "seed.json"
        seed.write_text(json.dumps({
            "schema_version": 1, "target_case_count": 1, "fields": {self.case["field"]: [name]},
            "smoke_ids": [name], "overrides": {name: {"version": "v99"}},
        }), encoding="utf-8")
        metadata = {key: self.case[key] for key in ("title", "primary_category", "license")}
        self.write_manifest()
        with (
            patch.object(refresh_licensed_manifest, "fetch_file", fetch),
            patch.object(
                refresh_licensed_manifest, "read_metadata", return_value={**metadata, "latest_version": "v99"}
            ),
        ):
            result = self.run_main(refresh_licensed_manifest, "--seed", seed, "--cache", self.root / "cache")
        self.assertEqual(result["content_class_budgets"], self.budgets)
        self.assertEqual(result["cases"][0]["version"], "v99")
        self.assertEqual(result["cases"][0]["content_class"], "bibliography_heavy")


class ClassBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.payload = read_manifest(MANIFEST)

    def test_repository_manifest_has_a_budget_and_papers_for_every_class(self) -> None:
        classes = [case["content_class"] for case in self.payload["cases"]]
        for name in CONTENT_CLASSES:
            with self.subTest(name=name):
                self.assertGreaterEqual(classes.count(name), 5)
                budget = self.payload["content_class_budgets"][name]
                # A page that the reference does not lose is a defect in any class.
                self.assertEqual([budget[field] for field in CLASS_BUDGET_COUNTS], [0, 0, 0])
                self.assertGreaterEqual(min(budget[field] for field in CLASS_BUDGET_RATIOS), 0.2)

    def test_budgets_and_classes_are_validated_together(self) -> None:
        def broken(change):
            payload = copy.deepcopy(self.payload)
            change(payload, payload["content_class_budgets"]["math_heavy"], payload["cases"][0])
            with self.assertRaises(ManifestError):
                validate_manifest(payload)

        broken(lambda payload, budget, case: payload["content_class_budgets"].pop("text_heavy"))
        broken(lambda payload, budget, case: payload["content_class_budgets"].update(other=budget))
        broken(lambda payload, budget, case: payload.update(content_class_budgets=None))
        broken(lambda payload, budget, case: case.pop("content_class"))
        broken(lambda payload, budget, case: case.update(content_class="other"))
        broken(lambda payload, budget, case: case.update(content_class=["text_heavy"]))
        broken(lambda payload, budget, case: budget.pop("max_extra_blank_pages"))
        broken(lambda payload, budget, case: budget.update(max_extra_pages=0))
        for value in (0, 1.01, True, "0.8", None, float("nan")):
            broken(lambda payload, budget, case: budget.update(min_token_count_ratio=value))
        for value in (-1, 0.5, False, None):
            broken(lambda payload, budget, case: budget.update(max_extra_sparse_pages=value))

    def test_a_manifest_without_budgets_has_no_page_gates(self) -> None:
        del self.payload["content_class_budgets"]
        for case in self.payload["cases"]:
            del case["content_class"]
        validate_manifest(self.payload)
        self.assertEqual(case_budget(self.payload, self.payload["cases"][0]), {})
        self.payload["cases"][0]["content_class"] = "other"
        with self.assertRaisesRegex(ManifestError, "content_class"):
            validate_manifest(self.payload)

    def test_thresholds_of_a_paper_do_not_change_its_class_budget(self) -> None:
        case = self.payload["cases"][0]
        budget = dict(self.payload["content_class_budgets"][case["content_class"]])
        for field in CLASS_BUDGET_RATIOS:
            self.assertNotIn(field, OPTIONAL_FIDELITY_THRESHOLDS)
            case[field] = 0.01
        self.assertEqual(case_budget(self.payload, case), budget)

    def test_each_page_budget_has_its_own_finding(self) -> None:
        budget = {
            "min_token_count_ratio": 0.8, "min_first_page_ink_share": 0.3, "min_unique_token_coverage": 0.7,
            **dict.fromkeys(CLASS_BUDGET_COUNTS, 1),
        }
        good = {
            "first_page_ink_share": 0.3, "token_count_ratio": 0.8, "extra_blank_pages": 1,
            "extra_sparse_pages": 1, "extra_overflow_pages": 1, "max_text_overflow_pt": 900,
            "unique_token_coverage": 0.7,
        }
        self.assertEqual(page_check_findings(good, budget), [])
        found = set()
        for change, finding in (
            ({"extra_blank_pages": 2}, "blank_page"),
            ({"extra_sparse_pages": 2}, "sparse_page"),
            ({"extra_overflow_pages": 2}, "page_overflow"),
            ({"first_page_ink_share": 0.29}, "sparse_first_page"),
            ({"token_count_ratio": 0.79}, "token_count_ratio_below_budget"),
            ({"unique_token_coverage": 0.69}, "token_coverage_below_budget"),
        ):
            self.assertEqual(page_check_findings({**good, **change}, budget), [finding])
            self.assertEqual(page_check_findings({**good, **change}, {}), [])
            found.add(finding)
        self.assertEqual(found, PAGE_FINDINGS)
        # A reference without text or without ink on page one cannot be compared.
        self.assertEqual(
            page_check_findings({**good, "first_page_ink_share": None, "token_count_ratio": None}, budget), []
        )


if __name__ == "__main__":
    unittest.main()
