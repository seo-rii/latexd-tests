"""Page-by-page visual oracle for the pinned all-pages PDF wrapper."""
from __future__ import annotations

import os
import re
import subprocess
from math import sqrt
from pathlib import Path

from pdf_diff import GrayscaleRaster, read_pgm


# The outer archive SHA-256 pins both the wrapper and its only PDF.
# Counts belong to specific versions and do not change the native manifest.
WRAPPER_PAGES = {("1412.6980", "v9"): 15}


def wrapper_pages(project):
    return WRAPPER_PAGES.get((project["arxiv_id"], project["version"]))


def pdf_rasters(pdf: Path, directory: Path, prefix: str, count: int):
    # Bound local work independently of the Chromium worker timeout. Never
    # print tool errors, PDF metadata or extracted text in browser reports.
    info = subprocess.run(
        ["pdfinfo", "-f", "1", "-l", str(count), str(pdf)],
        env={**os.environ, "LC_ALL": "C"}, capture_output=True, timeout=10, check=True,
    ).stdout
    pages = re.search(rb"^Pages:\s+(\d+)", info, re.MULTILINE)
    if not pages or int(pages[1]) != count:
        raise ValueError("unexpected PDF page count")
    sizes = re.findall(rb"^Page\s+\d+ size:\s+([\d.]+) x ([\d.]+) pts", info, re.MULTILINE)
    if len(sizes) != count or any(
        not (590 <= float(width) <= 615 and 790 <= float(height) <= 845)
        for width, height in sizes
    ):
        raise ValueError("unexpected PDF page geometry")
    subprocess.run(
        ["pdftoppm", "-r", "72", "-gray", "-l", str(count), str(pdf), str(directory / prefix)],
        capture_output=True, timeout=30, check=True,
    )
    for number in range(1, count + 1):
        yield read_pgm(directory / f"{prefix}-{number:0{len(str(count))}d}.pgm")


def ink_grid(raster: GrayscaleRaster):
    """Map a fitted Letter sheet to a common grid of 4-point ink masses."""
    w, h = raster.width, raster.height
    if not any(abs(w - x) <= 2 and abs(h - y) <= 2 for x, y in [(612, 792), (596, 842)]):
        raise ValueError("unexpected raster geometry")
    scale = min(w / 612, h / 792)
    left, top = (w - 612 * scale) / 2, (h - 792 * scale) / 2
    # Pool nearby pixels to absorb font hinting and CSS capture rounding.
    # The padding includes A4 margins and up to two pixels of capture rounding.
    pad_x, pad_y = 1, 12
    columns, rows = 612 // 4 + 2 * pad_x, 792 // 4 + 2 * pad_y
    grid = [0] * (columns * rows)
    xs = [pad_x + int((x + 0.5 - left) // (4 * scale)) for x in range(w)]
    for y in range(h):
        row = pad_y + int((y + 0.5 - top) // (4 * scale))
        for col, gray in zip(xs, raster.pixels[y * w : (y + 1) * w]):
            if gray < 240:
                grid[row * columns + col] += 240 - gray
    mass = sum(grid) / scale**2
    if not mass:
        raise ValueError("empty page")
    norm = sqrt(sum(x * x for x in grid))
    return mass, [x / norm for x in grid]


def page_scores(references, pages, order):
    """Compare against every source page, requiring the right page to win."""
    scores = []
    for number, actual in zip(order, pages, strict=True):
        index = number - 1
        mass, grid = ink_grid(actual)
        similarities = [sum(a * b for a, b in zip(grid, other)) for _, other in references]
        same = similarities.pop(index)
        margin = same - max(similarities, default=0)
        ratio = mass / references[index][0]
        scores.append({
            "source_page": number,
            "similarity": round(same, 6),
            "margin": round(margin, 6),
            "ink_ratio": round(ratio, 6),
            "ok": same >= 0.80 and margin >= 0.03 and 0.60 <= ratio <= 1.40,
        })
    return scores


def verify_wrapper(project_dir, directory, count, sizes):
    """Verify the import and each range edit in order against the same source."""
    (source,) = project_dir.rglob("*.pdf")
    refs = [ink_grid(r) for r in pdf_rasters(source, directory, "reference", count)]
    for step, size in enumerate(sizes):
        folder = directory
        order = range(1, count + 1)
        if step:
            folder = directory / f"edit-{step}"
            first = 3 if step % 2 else 2
            order = [first, *range(first, count + 1)]
        download = folder / "download.pdf"
        if download.stat().st_size != size:
            raise ValueError("download size changed")
        preview = (read_pgm(folder / f"preview-{i}.pgm") for i in range(1, len(order) + 1))
        exported = pdf_rasters(download, folder, "export", len(order))
        yield {
            "preview": page_scores(refs, preview, order),
            "export": page_scores(refs, exported, order),
        }
