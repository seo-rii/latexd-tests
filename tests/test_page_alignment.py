from __future__ import annotations

import json
import sys
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from page_alignment import MAX_PAGES, MAX_TOKENS, align_pages  # noqa: E402
from pdf_diff import compare_pdfs, evaluate_pdf_comparison  # noqa: E402


def words(name: str) -> list[str]:
    return [f"{name}{i}" for i in range(8)]


def match(actual: str, reference: str) -> dict:
    return align_pages(
        [words(name) for name in actual], [words(name) for name in reference],
        len(actual), len(reference), lambda i, j: 1.0,
    )


class PageAlignmentTests(unittest.TestCase):
    def test_middle_gap_in_either_direction_and_equal_counts(self):
        for actual, reference, pairs, penalized in (
            ("axbcd", "abcd", [(1, 1), (3, 2), (4, 3), (5, 4)], 0.8),
            ("abcd", "axbcd", [(1, 1), (2, 3), (3, 4), (4, 5)], 0.8),
            ("axbc", "abcd", [(1, 1), (3, 2), (4, 3)], 0.6),
            ("abcd", "abcd", [(1, 1), (2, 2), (3, 3), (4, 4)], 1.0),
        ):
            with self.subTest(actual=actual, reference=reference):
                diagnostic = match(actual, reference)
                self.assertEqual(
                    [(p["latexd_page"], p["pdflatex_page"]) for p in diagnostic["pairs"]], pairs
                )
                self.assertEqual(diagnostic["unpaired_latexd_pages"], len(actual) - len(pairs))
                self.assertEqual(diagnostic["unpaired_pdflatex_pages"], len(reference) - len(pairs))
                self.assertEqual(diagnostic["mean_ink_iou_including_gaps"], penalized)
                self.assertEqual(diagnostic["shifted_pages"], sum(i != j for i, j in pairs))

    def test_global_order_outweighs_a_locally_perfect_match(self):
        a, b, c = words("a"), words("b"), words("c")
        scorer = Mock(return_value=0.0)
        result = align_pages([a, b, c], [b[:-1], c[:-1], a], 3, 3, scorer)
        self.assertEqual([(p["latexd_page"], p["pdflatex_page"]) for p in result["pairs"]],
                         [(2, 1), (3, 2)])
        self.assertEqual(result["pairs"][0]["text_dice"], 0.923077)
        self.assertEqual(result["mean_paired_ink_iou"], 0.0)
        self.assertEqual(scorer.call_count, 2)

    def test_duplicates_running_headers_and_sparse_content_do_not_anchor(self):
        scorer = Mock()
        header, a, b = words("header"), words("a"), words("b")
        for left, right in (
            ([[], ["2"]], [[], ["2"]]),
            ([a, a], [a]),
            ([a[:4]], [a[:4]]),
            ([a + words("x") * 2 + words("y")], [a + words(str(i)) for i in range(2)]),
            ([header + ["1"] + a, header + ["2"] + b], [header + ["1"], header + ["2"]]),
            ([a + [f"x{i}" for i in range(80)]], [a + [f"y{i}" for i in range(80)]]),
        ):
            with self.subTest(pages=(len(left), len(right))):
                self.assertEqual(align_pages(left, right, len(left), len(right), scorer),
                                 {"status": "insufficient_evidence"})
        scorer.assert_not_called()

    def test_page_limit_token_limit_and_incomplete_text_are_explicit(self):
        scorer = Mock()
        for left, actual, reason in (
            ([[]], 2, "text_page_count_mismatch"),
            ([[]] * (MAX_PAGES + 1), MAX_PAGES + 1, "page_limit"),
            ([["a"] * (MAX_TOKENS + 1)], 1, "token_limit"),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(align_pages(left, [[]], actual, 1, scorer), {"status": reason})
        scorer.assert_not_called()

    def test_shifted_pairs_reuse_poppler_output_and_never_change_index_gates(self):
        # Four different locations of a single black pixel make the two
        # index comparisons after the insertion score zero, unambiguously.
        documents = {"actual.pdf": "axbc", "oracle.pdf": "abc"}
        calls = Counter()
        roots = set()

        def poppler(command):
            tool = command[0]
            calls[tool] += 1
            if tool == "pdfinfo":
                return f"Pages: {len(documents[command[1]])}\n".encode()
            pages = documents[command[-2]]
            if tool == "pdftotext":
                return "".join(" ".join(words("sensitive" + p)) + "\n\f" for p in pages).encode()
            self.assertEqual(tool, "pdftoppm")
            prefix = Path(command[-1])
            roots.add(prefix.parent)
            for number, name in enumerate(pages, 1):
                pixels = bytes(0 if name == p else 255 for p in "axbc")
                Path(f"{prefix}-{number:02}.pgm").write_bytes(b"P5\n4 1\n255\n" + pixels)
            return b""

        with patch("pdf_diff.run_pdf_tool", side_effect=poppler):
            result = compare_pdfs(Path("actual.pdf"), Path("oracle.pdf"), page_alignment=True)
            self.assertEqual(calls, {"pdfinfo": 2, "pdftoppm": 2, "pdftotext": 2})
            original = compare_pdfs(Path("actual.pdf"), Path("oracle.pdf"))
        self.assertFalse(any(path.exists() for path in roots))
        self.assertNotIn("sensitive", json.dumps(result))
        diagnostic = result.pop("page_alignment")
        self.assertEqual(original, result)
        self.assertEqual(result["all_pages_raster"]["mean_ink_iou"], 0.333333)
        self.assertEqual(diagnostic["mean_paired_ink_iou"], 1.0)
        self.assertEqual(diagnostic["mean_ink_iou_including_gaps"], 0.75)
        self.assertEqual(
            evaluate_pdf_comparison(
                {**result, "page_alignment": diagnostic},
                {"max_page_count_delta": 0, "min_page_ink_iou": 0.1, "min_mean_page_ink_iou": 0.7},
            ),
            ["page_count_delta_exceeded", "page_ink_iou_below_threshold", "mean_page_ink_iou_below_threshold"],
        )

    def test_blank_last_page_and_malformed_page_boundaries_keep_global_metrics(self):
        from pdf_diff import _normalized_text, _split_pages, normalized_pdf_tokens

        for text, page_count in (("Été ﬁne\n\f\f", 2), ("\fÉté ﬁne\n\f", 2), ("Été ﬁne", 1)):
            with patch("pdf_diff.run_pdf_tool", return_value=text.encode()):
                pages = _split_pages(_normalized_text(Path("paper.pdf")))
                self.assertEqual(len(pages), page_count)
                self.assertEqual([t for page in pages for t in page], normalized_pdf_tokens(Path("paper.pdf")))
