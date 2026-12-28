"""Whole-document page checks. Only page numbers, counts and distances leave this module."""
from __future__ import annotations

import re
import statistics


METHOD = "page_checks_v1"
SIDES = ("latexd", "pdflatex")
PAGE_KINDS = ("blank", "sparse", "overflow")
# A page with less ink than this share of the reference's median page is sparse.
SPARSE_INK_SHARE = 0.1
# Room for rounded coordinates and for ascenders that Poppler estimates from the font.
OVERFLOW_TOLERANCE_PT = 5
XML_PAGE = re.compile(r'<page number="([0-9]+)"[^>]* height="([0-9]+)" width="([0-9]+)"')
XML_TEXT = re.compile(r'<text top="(-?[0-9]+)" left="(-?[0-9]+)" width="(-?[0-9]+)" height="(-?[0-9]+)"[^>]*>(.*)')
XML_TAG = re.compile(r"<[^>]*>")


def text_overflow_by_page(xml: str) -> list[int]:
    """Measure in points how far a text line reaches out of each page of `pdftohtml -xml -zoom 1`.

    pdftotext and the page rasters drop everything outside the media box. Poppler
    gives rotated text no length, so only the start of such a line counts.
    """
    overflow: list[int] = []
    width = height = 0
    for line in xml.splitlines():
        if page := XML_PAGE.match(line):
            number, height, width = map(int, page.groups())
            if number != len(overflow) + 1:
                raise RuntimeError("pdftohtml page numbers are not contiguous")
            overflow.append(0)
        elif line.startswith("<text "):
            text = XML_TEXT.match(line)
            if text is None or not overflow:
                raise RuntimeError("pdftohtml wrote an unknown text line")
            if set(XML_TAG.sub("", text[5])) == {" "}:
                continue
            top, left, w, h = map(int, text.groups()[:4])
            overflow[-1] = max(overflow[-1], -top, -left, top + h - height, left + w - width)
    return overflow


def page_checks(ink: dict[str, list[int]], overflow: dict[str, list[int]]) -> dict[str, object]:
    """Derive the page lists from the ink count and text overflow of every page of both PDFs."""
    for values in (*ink.values(), *overflow.values()):
        if any(type(value) is not int or value < 0 for value in values):
            raise ValueError("page checks need non-negative integers")
    if any(not ink[side] or len(ink[side]) != len(overflow[side]) for side in SIDES):
        raise ValueError("page checks do not cover every page")
    typical = statistics.median([value for value in ink["pdflatex"] if value] or [0])
    result: dict[str, object] = {
        "first_page_ink_share": (
            round(ink["latexd"][0] / ink["pdflatex"][0], 6) if ink["pdflatex"][0] else None
        ),
    }
    for side in SIDES:
        numbered = list(enumerate(ink[side], 1))
        result[side] = {
            "ink_pixel_counts": list(ink[side]),
            "text_overflow_pt": list(overflow[side]),
            "blank_pages": [page for page, value in numbered if not value],
            # The first page has its own check, and the last one may end early.
            "sparse_pages": [
                page for page, value in numbered[1:-1] if 0 < value < SPARSE_INK_SHARE * typical
            ],
            "overflow_pages": [
                page for page, value in enumerate(overflow[side], 1) if value > OVERFLOW_TOLERANCE_PT
            ],
        }
    return result


def checked_page_checks(data: object, actual: int, reference: int) -> dict[str, object]:
    """Recompute a stored result, so that a summary cannot disagree with its own counts."""
    try:
        ink = {side: data[side]["ink_pixel_counts"] for side in SIDES}
        overflow = {side: data[side]["text_overflow_pt"] for side in SIDES}
        consistent = data == page_checks(ink, overflow)
        pages = [len(ink[side]) for side in SIDES]
    except (KeyError, TypeError) as error:
        raise ValueError("incomplete page checks") from error
    if not consistent or pages != [actual, reference]:
        raise ValueError("inconsistent page checks")
    return data


def page_check_metrics(comparison: dict[str, object]) -> dict[str, object]:
    """Compare the two sides. Blank or cut-off pages of the reference are not latexd's fault."""
    checks, text = comparison["page_checks"], comparison["text"]
    reference = text["pdflatex_token_count"]
    return {
        "first_page_ink_share": checks["first_page_ink_share"],
        "token_count_ratio": round(text["latexd_token_count"] / reference, 6) if reference else None,
        "unique_token_coverage": text["pdflatex_unique_token_coverage"],
        **{
            f"extra_{kind}_pages": max(
                0, len(checks["latexd"][f"{kind}_pages"]) - len(checks["pdflatex"][f"{kind}_pages"])
            )
            for kind in PAGE_KINDS
        },
        "max_text_overflow_pt": max(checks["latexd"]["text_overflow_pt"]),
    }


PAGE_FINDINGS = {
    "blank_page", "sparse_page", "page_overflow", "sparse_first_page", "token_count_ratio_below_budget",
    "token_coverage_below_budget",
}


def page_check_findings(metrics: dict[str, object], budget: dict[str, object]) -> list[str]:
    """Name each exceeded page budget on its own. Without a budget nothing is checked."""
    findings = [
        finding for finding, metric, limit in (
            ("blank_page", "extra_blank_pages", "max_extra_blank_pages"),
            ("sparse_page", "extra_sparse_pages", "max_extra_sparse_pages"),
            ("page_overflow", "extra_overflow_pages", "max_extra_overflow_pages"),
        ) if limit in budget and metrics[metric] > budget[limit]
    ]
    for finding, metric, limit in (
        ("sparse_first_page", "first_page_ink_share", "min_first_page_ink_share"),
        ("token_count_ratio_below_budget", "token_count_ratio", "min_token_count_ratio"),
        ("token_coverage_below_budget", "unique_token_coverage", "min_unique_token_coverage"),
    ):
        value = metrics[metric]
        if limit in budget and value is not None and value < budget[limit]:
            findings.append(finding)
    return findings
