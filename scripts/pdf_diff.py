from __future__ import annotations

import re
import statistics
import struct
import subprocess
import tempfile
import unicodedata
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import chain, zip_longest
from pathlib import Path

from page_alignment import MAX_PAGES, align_pages
from page_checks import page_checks as check_pages, text_overflow_by_page


TOKEN = re.compile(r"[^\W_]+(?:['’-][^\W_]+)*", re.UNICODE)
CITATION_METHOD = "bracketed_citation_numbers_v1"
# [7], [2, 5] or [3-6, 11]. Superscript numbers and author-year labels are not recognized.
CITATION_NUMBERS = re.compile(
    r"\[\s*[1-9][0-9]{0,2}(?:\s*[,;\u2013-]\s*[1-9][0-9]{0,2})*\s*\]"
)
REQUIRED_PDF_TOOLS = ("pdfinfo", "pdftotext", "pdftoppm")


@dataclass(frozen=True)
class GrayscaleRaster:
    width: int
    height: int
    pixels: bytes


def run_pdf_tool(command: list[str]) -> bytes:
    process = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if process.returncode != 0:
        detail = process.stderr[-2048:].decode("utf-8", errors="replace")
        raise RuntimeError(f"{command[0]} exited with status {process.returncode}: {detail}")
    return process.stdout


def pdf_page_count(pdf: Path) -> int:
    output = run_pdf_tool(["pdfinfo", str(pdf)]).decode("utf-8", errors="replace")
    match = re.search(r"^Pages:\s+([0-9]+)\s*$", output, re.MULTILINE)
    if match is None:
        raise RuntimeError("pdfinfo output does not contain a page count")
    return int(match.group(1))


def _normalized_text(pdf: Path) -> str:
    output = run_pdf_tool(["pdftotext", "-enc", "UTF-8", str(pdf), "-"])
    return unicodedata.normalize("NFKC", output.decode("utf-8", errors="replace")).casefold()


def normalized_pdf_tokens(pdf: Path) -> list[str]:
    return TOKEN.findall(_normalized_text(pdf))


def _tokens_by_page(pdf: Path) -> list[list[str]]:
    return _split_pages(_normalized_text(pdf))


def _split_pages(text: str) -> list[list[str]]:
    # Leave excess separators in the last string. They remain token boundaries
    # for global metrics, and the page limit prevents an oversized alignment.
    pages = text.split("\f", MAX_PAGES + 1)
    # Poppler terminates even the last page with a form feed. Preserve any
    # blank pages preceding that terminator, including a final blank page.
    if len(pages) > 1 and not pages[-1].strip():
        pages.pop()
    return [TOKEN.findall(page) for page in pages]


def _text_overflow(pdf: Path, expected_pages: int) -> list[int]:
    # pdftotext drops characters outside the page. pdftohtml reports every line.
    xml = run_pdf_tool(["pdftohtml", "-xml", "-i", "-stdout", "-q", "-zoom", "1", str(pdf)])
    overflow = text_overflow_by_page(xml.decode("utf-8", errors="replace"))
    if len(overflow) != expected_pages:
        raise RuntimeError("pdftohtml page count does not match pdfinfo")
    return overflow


def rasterize_pages(
    pdf: Path, output_prefix: Path, dpi: int, *, expected_pages: int | None = None
) -> Iterator[GrayscaleRaster]:
    run_pdf_tool(
        [
            "pdftoppm",
            "-r",
            str(dpi),
            "-gray",
            str(pdf),
            str(output_prefix),
        ]
    )
    for page in _raster_paths(output_prefix, expected_pages):
        yield read_pgm(page)


def _raster_paths(output_prefix: Path, expected_pages: int | None) -> list[Path]:
    page_pattern = re.compile(rf"^{re.escape(output_prefix.name)}-([0-9]+)\.pgm$")
    pages = []
    for path in output_prefix.parent.glob(f"{output_prefix.name}-*.pgm"):
        match = page_pattern.fullmatch(path.name)
        if match is not None:
            pages.append((int(match.group(1)), path))
    pages.sort(key=lambda item: item[0])
    if not pages:
        raise RuntimeError("pdftoppm did not produce any page rasters")
    if expected_pages is not None and (
        len(pages) != expected_pages
        or any(number != index for index, (number, _) in enumerate(pages, start=1))
    ):
        raise RuntimeError("rasterized page numbers do not match pdfinfo")
    return [path for _, path in pages]


def read_pgm(path: Path) -> GrayscaleRaster:
    data = path.read_bytes()
    if not data.startswith(b"P5"):
        raise ValueError("raster output is not a binary PGM")
    position = 2
    values: list[int] = []
    while len(values) < 3:
        while position < len(data) and data[position] in b" \t\r\n":
            position += 1
        if position < len(data) and data[position] == ord("#"):
            newline = data.find(b"\n", position)
            if newline < 0:
                raise ValueError("unterminated PGM comment")
            position = newline + 1
            continue
        end = position
        while end < len(data) and data[end] not in b" \t\r\n":
            end += 1
        if end == position:
            raise ValueError("truncated PGM header")
        values.append(int(data[position:end]))
        position = end
    width, height, maximum = values
    if maximum != 255:
        raise ValueError(f"unsupported PGM maximum value: {maximum}")
    if position >= len(data) or data[position] not in b" \t\r\n":
        raise ValueError("PGM header is missing the pixel separator")
    if data[position : position + 2] == b"\r\n":
        position += 2
    else:
        position += 1
    expected = width * height
    pixels = data[position : position + expected]
    if width <= 0 or height <= 0 or len(pixels) != expected:
        raise ValueError("PGM pixel payload has the wrong size")
    return GrayscaleRaster(width=width, height=height, pixels=pixels)


def text_overlap_metrics(latexd_tokens: list[str], pdflatex_tokens: list[str]) -> dict[str, object]:
    latexd_unique = set(latexd_tokens)
    pdflatex_unique = set(pdflatex_tokens)
    common = latexd_unique & pdflatex_unique
    union = latexd_unique | pdflatex_unique
    return {
        "latexd_token_count": len(latexd_tokens),
        "pdflatex_token_count": len(pdflatex_tokens),
        "latexd_unique_token_count": len(latexd_unique),
        "pdflatex_unique_token_count": len(pdflatex_unique),
        "common_unique_token_count": len(common),
        "pdflatex_unique_token_coverage": round(
            len(common) / max(len(pdflatex_unique), 1), 6
        ),
        "latexd_unique_token_coverage": round(len(common) / max(len(latexd_unique), 1), 6),
        "unique_token_jaccard": round(len(common) / max(len(union), 1), 6),
    }


def citation_number_metrics(latexd_text: str, pdflatex_text: str) -> dict[str, object]:
    """Repeat the text metrics without bracketed citation numbers on either side."""
    latexd, latexd_count = CITATION_NUMBERS.subn(" ", latexd_text)
    pdflatex, pdflatex_count = CITATION_NUMBERS.subn(" ", pdflatex_text)
    return {
        "latexd_citation_count": latexd_count,
        "pdflatex_citation_count": pdflatex_count,
        "text_without_numbers": text_overlap_metrics(TOKEN.findall(latexd), TOKEN.findall(pdflatex)),
    }


def ink_pixel_count(raster: GrayscaleRaster, ink_threshold: int) -> int:
    # Deleting the ink bytes counts them without a Python loop over the pixels.
    return len(raster.pixels) - len(raster.pixels.translate(None, bytes(range(ink_threshold))))


def raster_overlap_metrics(
    latexd: GrayscaleRaster, pdflatex: GrayscaleRaster, ink_threshold: int
) -> dict[str, object]:
    if not 0 <= ink_threshold <= 255:
        raise ValueError("ink threshold must be between 0 and 255")
    width = max(latexd.width, pdflatex.width)
    height = max(latexd.height, pdflatex.height)
    # A thresholded byte has exactly one set bit for ink. Compare the shared
    # rectangle at the top left, with white outside either page's bounds.
    table = b"\x01" * ink_threshold + b"\x00" * (256 - ink_threshold)
    left = latexd.pixels.translate(table)
    right = pdflatex.pixels.translate(table)
    latexd_ink = left.count(1)
    pdflatex_ink = right.count(1)
    if latexd.width == pdflatex.width:
        intersection = (int.from_bytes(left, "little") & int.from_bytes(right, "little")).bit_count()
    else:
        shared = min(latexd.width, pdflatex.width)
        intersection = 0
        for y in range(min(latexd.height, pdflatex.height)):
            a, b = y * latexd.width, y * pdflatex.width
            intersection += (
                int.from_bytes(left[a : a + shared], "little")
                & int.from_bytes(right[b : b + shared], "little")
            ).bit_count()
    union = latexd_ink + pdflatex_ink - intersection
    differing = union - intersection
    return {
        "ink_threshold": ink_threshold,
        "latexd_width_px": latexd.width,
        "latexd_height_px": latexd.height,
        "pdflatex_width_px": pdflatex.width,
        "pdflatex_height_px": pdflatex.height,
        "latexd_ink_pixel_count": latexd_ink,
        "pdflatex_ink_pixel_count": pdflatex_ink,
        "intersection_ink_pixel_count": intersection,
        "union_ink_pixel_count": union,
        "ink_iou": round(intersection / max(union, 1), 6),
        "pdflatex_ink_coverage": round(intersection / max(pdflatex_ink, 1), 6),
        "latexd_ink_coverage": round(intersection / max(latexd_ink, 1), 6),
        "binary_differing_pixel_count": differing,
        "binary_differing_pixel_ratio": round(differing / max(width * height, 1), 6),
    }


def write_raster_png(path: Path, raster: GrayscaleRaster) -> None:
    _write_png(path, raster.width, raster.height, 0, raster.pixels)


def write_raster_diff_png(
    path: Path,
    latexd: GrayscaleRaster,
    pdflatex: GrayscaleRaster,
    ink_threshold: int,
) -> None:
    if not 0 <= ink_threshold <= 255:
        raise ValueError("ink threshold must be between 0 and 255")
    width = max(latexd.width, pdflatex.width)
    height = max(latexd.height, pdflatex.height)
    pixels = bytearray()
    for y in range(height):
        for x in range(width):
            latexd_has_ink = (
                x < latexd.width
                and y < latexd.height
                and latexd.pixels[y * latexd.width + x] < ink_threshold
            )
            pdflatex_has_ink = (
                x < pdflatex.width
                and y < pdflatex.height
                and pdflatex.pixels[y * pdflatex.width + x] < ink_threshold
            )
            if latexd_has_ink and pdflatex_has_ink:
                pixels.extend((0, 0, 0))
            elif latexd_has_ink:
                pixels.extend((30, 100, 255))
            elif pdflatex_has_ink:
                pixels.extend((255, 55, 45))
            else:
                pixels.extend((255, 255, 255))
    _write_png(path, width, height, 2, bytes(pixels))


def _write_png(path: Path, width: int, height: int, color_type: int, pixels: bytes) -> None:
    channels = 1 if color_type == 0 else 3
    if width <= 0 or height <= 0 or len(pixels) != width * height * channels:
        raise ValueError("PNG pixel payload has the wrong size")
    rows = b"".join(
        b"\0" + pixels[row * width * channels : (row + 1) * width * channels]
        for row in range(height)
    )
    payload = bytearray(b"\x89PNG\r\n\x1a\n")
    payload.extend(
        _png_chunk(
            b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
        )
    )
    payload.extend(_png_chunk(b"IDAT", zlib.compress(rows, level=9)))
    payload.extend(_png_chunk(b"IEND", b""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    checksum = zlib.crc32(kind)
    checksum = zlib.crc32(data, checksum) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", checksum)


def compare_pdfs(
    latexd_pdf: Path,
    pdflatex_pdf: Path,
    *,
    raster_dpi: int = 72,
    ink_threshold: int = 245,
    artifact_dir: Path | None = None,
    page_alignment: bool = False,
    page_checks: bool = False,
    citation_numbers: bool = False,
) -> dict[str, object]:
    latexd_pages = pdf_page_count(latexd_pdf)
    pdflatex_pages = pdf_page_count(pdflatex_pdf)
    # Each invocation owns its PGM files. Existing pages in an artifact
    # directory must never fill a missing page or be deleted as scratch data.
    with tempfile.TemporaryDirectory(prefix="latexd-pdf-diff-") as temporary:
        return _compare_pdf_rasters(
            latexd_pdf,
            pdflatex_pdf,
            latexd_pages,
            pdflatex_pages,
            Path(temporary),
            raster_dpi,
            ink_threshold,
            artifact_dir,
            page_alignment,
            page_checks,
            citation_numbers,
        )


def _compare_pdf_rasters(
    latexd_pdf: Path,
    pdflatex_pdf: Path,
    latexd_page_count: int,
    pdflatex_page_count: int,
    raster_dir: Path,
    raster_dpi: int,
    ink_threshold: int,
    artifact_dir: Path | None,
    page_alignment: bool,
    page_checks: bool,
    citation_numbers: bool,
) -> dict[str, object]:
    latexd_rasters = rasterize_pages(
        latexd_pdf, raster_dir / "latexd", raster_dpi, expected_pages=latexd_page_count
    )
    pdflatex_rasters = rasterize_pages(
        pdflatex_pdf, raster_dir / "pdflatex", raster_dpi, expected_pages=pdflatex_page_count
    )
    page_rasters = []
    ink: dict[str, list[int]] = {"latexd": [], "pdflatex": []}
    for page_number, (latexd, pdflatex) in enumerate(
        zip_longest(latexd_rasters, pdflatex_rasters), start=1
    ):
        for side, raster in (("latexd", latexd), ("pdflatex", pdflatex)):
            if raster is not None:
                ink[side].append(ink_pixel_count(raster, ink_threshold))
        # Still decode unmatched tail pages so malformed output fails the run.
        if latexd is None or pdflatex is None:
            continue
        page_report = {
            "page_number": page_number,
            **raster_overlap_metrics(latexd, pdflatex, ink_threshold),
        }
        if artifact_dir is not None:
            latexd_name = f"page-{page_number:03}-latexd.png"
            pdflatex_name = f"page-{page_number:03}-pdflatex.png"
            diff_name = f"page-{page_number:03}-diff.png"
            write_raster_png(artifact_dir / latexd_name, latexd)
            write_raster_png(artifact_dir / pdflatex_name, pdflatex)
            write_raster_diff_png(artifact_dir / diff_name, latexd, pdflatex, ink_threshold)
            page_report["artifacts"] = {
                "latexd": latexd_name,
                "pdflatex": pdflatex_name,
                "diff": diff_name,
            }
        page_rasters.append(page_report)
    ink_ious = [float(page["ink_iou"]) for page in page_rasters]
    all_pages_raster = {
        "dpi": raster_dpi,
        "common_page_count": len(page_rasters),
        "unmatched_page_count": abs(latexd_page_count - pdflatex_page_count),
        "mean_ink_iou_including_unmatched": round(
            sum(ink_ious) / max(latexd_page_count, pdflatex_page_count), 6
        ),
        "mean_ink_iou": round(statistics.fmean(ink_ious), 6),
        "min_ink_iou": round(min(ink_ious), 6),
        "pages": page_rasters,
    }
    comparison = {
        "page_count": {
            "latexd": latexd_page_count,
            "pdflatex": pdflatex_page_count,
            "absolute_delta": abs(latexd_page_count - pdflatex_page_count),
        },
        "first_page_raster": {"dpi": raster_dpi, **page_rasters[0]},
        "all_pages_raster": all_pages_raster,
    }
    if page_alignment:
        del latexd, pdflatex  # Release the final indexed pair before reading shifted pages.
        texts = _normalized_text(latexd_pdf), _normalized_text(pdflatex_pdf)
        left, right = map(_split_pages, texts)
        comparison["text"] = text_overlap_metrics(
            list(chain.from_iterable(left)), list(chain.from_iterable(right))
        )
        # Reuse this invocation's verified PGM files. Only shifted pairs need
        # another decode, and at most one pair is loaded at a time.
        a = _raster_paths(raster_dir / "latexd", latexd_page_count)
        b = _raster_paths(raster_dir / "pdflatex", pdflatex_page_count)

        def ink_iou(i: int, j: int) -> float:
            if i == j:
                return ink_ious[i - 1]
            metrics = raster_overlap_metrics(read_pgm(a[i - 1]), read_pgm(b[j - 1]), ink_threshold)
            return float(metrics["ink_iou"])

        comparison["page_alignment"] = align_pages(
            left, right, latexd_page_count, pdflatex_page_count, ink_iou
        )
    else:
        comparison["text"] = text_overlap_metrics(
            normalized_pdf_tokens(latexd_pdf), normalized_pdf_tokens(pdflatex_pdf)
        )
    if citation_numbers:
        if not page_alignment:
            texts = _normalized_text(latexd_pdf), _normalized_text(pdflatex_pdf)
        comparison["citation_numbers"] = citation_number_metrics(*texts)
    if page_checks:
        comparison["page_checks"] = check_pages(ink, {
            "latexd": _text_overflow(latexd_pdf, latexd_page_count),
            "pdflatex": _text_overflow(pdflatex_pdf, pdflatex_page_count),
        })
    return comparison


def evaluate_pdf_comparison(
    comparison: dict[str, object], thresholds: dict[str, object]
) -> list[str]:
    page_count = comparison["page_count"]
    text = comparison["text"]
    raster = comparison["all_pages_raster"]
    assert isinstance(page_count, dict) and isinstance(text, dict) and isinstance(raster, dict)
    findings: list[str] = []
    if "max_page_count_delta" in thresholds and int(page_count["absolute_delta"]) > int(
        thresholds["max_page_count_delta"]
    ):
        findings.append("page_count_delta_exceeded")
    if "min_text_token_coverage" in thresholds and float(
        text["pdflatex_unique_token_coverage"]
    ) < float(thresholds["min_text_token_coverage"]):
        findings.append("text_token_coverage_below_threshold")
    if "min_pdflatex_unique_token_coverage" in thresholds and float(
        text["pdflatex_unique_token_coverage"]
    ) < float(thresholds["min_pdflatex_unique_token_coverage"]):
        findings.append("pdflatex_unique_token_coverage_below_threshold")
    if "min_latexd_unique_token_coverage" in thresholds and float(
        text["latexd_unique_token_coverage"]
    ) < float(thresholds["min_latexd_unique_token_coverage"]):
        findings.append("latexd_unique_token_coverage_below_threshold")
    if "min_unique_token_jaccard" in thresholds and float(
        text["unique_token_jaccard"]
    ) < float(thresholds["min_unique_token_jaccard"]):
        findings.append("unique_token_jaccard_below_threshold")
    if "min_page_ink_iou" in thresholds and float(raster["min_ink_iou"]) < float(
        thresholds["min_page_ink_iou"]
    ):
        findings.append("page_ink_iou_below_threshold")
    if "min_mean_page_ink_iou" in thresholds and float(raster["mean_ink_iou"]) < float(
        thresholds["min_mean_page_ink_iou"]
    ):
        findings.append("mean_page_ink_iou_below_threshold")
    return findings
