"""Order-preserving PDF diagnostics. Only page indices and metrics leave this module."""
from __future__ import annotations

import statistics
from collections import Counter
from collections.abc import Callable
from itertools import pairwise


METHOD = "unique_word_pairs_v1"
MAX_PAGES = 1024
MAX_TOKENS = 500_000
MIN_COMMON = 4
MIN_DICE = 0.2
UNAVAILABLE = {"page_limit", "token_limit", "text_page_count_mismatch", "insufficient_evidence"}


def _locations(pages: list[list[str]]) -> dict[tuple[str, str], int]:
    """Zero identifies a phrase repeated on more than one page of this PDF."""
    locations = {}
    for page, tokens in enumerate(pages, 1):
        words = (word for word in tokens if not word.isdecimal())
        for phrase in pairwise(words):
            if locations.setdefault(phrase, page) != page:
                locations[phrase] = 0
    return locations


def _matches(left: list[list[str]], right: list[list[str]]) -> list[dict]:
    # Each distinctive phrase votes for at most one page pair. Repeated headers,
    # footers and whole duplicated pages provide no evidence of correspondence.
    a, b = _locations(left), _locations(right)
    a_sizes, b_sizes = Counter(a.values()), Counter(b.values())
    votes = [Counter() for _ in range(len(left) + 1)]
    for phrase, i in a.items():
        if i and (j := b.get(phrase)):
            votes[i][j] += 1

    # Weighted longest common subsequence. Maximize the sum of text Dice
    # scores, never the ink scores being measured. One byte of traceback per
    # cell, two rows of scores. A tie keeps the earlier match.
    previous = [0] * (len(right) + 1)
    trace = [bytearray(len(right) + 1) for _ in range(len(left) + 1)]
    for i in range(1, len(left) + 1):
        row = [0]
        for j in range(1, len(right) + 1):
            best = previous[j]
            if row[-1] > best:
                best = row[-1]
                trace[i][j] = 1
            shared = votes[i].get(j, 0)
            if shared >= MIN_COMMON:
                dice = 2 * shared / (a_sizes[i] + b_sizes[j])
                candidate = previous[j - 1] + round(dice * 1_000_000)
                if dice >= MIN_DICE and candidate > best:
                    best = candidate
                    trace[i][j] = 2
            row.append(best)
        previous = row

    result = []
    i, j = len(left), len(right)
    while i and j:
        if trace[i][j] == 2:
            result.append({
                "latexd_page": i,
                "pdflatex_page": j,
                "latexd_word_pairs": a_sizes[i],
                "pdflatex_word_pairs": b_sizes[j],
                "shared_word_pairs": votes[i][j],
                "text_dice": round(2 * votes[i][j] / (a_sizes[i] + b_sizes[j]), 6),
            })
            i -= 1
            j -= 1
        elif trace[i][j] == 1:
            j -= 1
        else:
            i -= 1
    return result[::-1]


def alignment_metrics(pairs: list[dict], actual: int, reference: int) -> dict:
    shifts = [abs(p["latexd_page"] - p["pdflatex_page"]) for p in pairs]
    ious = [p["ink_iou"] for p in pairs]
    return {
        "paired_pages": len(pairs),
        "shifted_pages": sum(shift > 0 for shift in shifts),
        "max_page_shift": max(shifts),
        "unpaired_latexd_pages": actual - len(pairs),
        "unpaired_pdflatex_pages": reference - len(pairs),
        "mean_paired_ink_iou": round(statistics.fmean(ious), 6),
        "mean_ink_iou_including_gaps": round(sum(ious) / (actual + reference - len(pairs)), 6),
    }


def align_pages(
    latexd: list[list[str]],
    pdflatex: list[list[str]],
    actual: int,
    reference: int,
    ink_iou: Callable[[int, int], float],
) -> dict:
    if max(actual, reference) > MAX_PAGES:
        return {"status": "page_limit"}
    if (len(latexd), len(pdflatex)) != (actual, reference):
        return {"status": "text_page_count_mismatch"}
    if any(sum(map(len, pages)) > MAX_TOKENS for pages in (latexd, pdflatex)):
        return {"status": "token_limit"}
    pairs = _matches(latexd, pdflatex)
    if not pairs:
        return {"status": "insufficient_evidence"}
    for pair in pairs:
        pair["ink_iou"] = ink_iou(pair["latexd_page"], pair["pdflatex_page"])
    return {"status": "ok", **alignment_metrics(pairs, actual, reference), "pairs": pairs}
