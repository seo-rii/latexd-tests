"""Numbers that explain an oracle verdict. Only known names and counts leave this module."""
from __future__ import annotations

import math


METHOD = "oracle_details_v1"
# RasterGrossStatus in latexd's arxiv_oracle.rs.
RASTER_STATUSES = (
    "pass",
    "page_size_mismatch",
    "blank_oracle_page",
    "blank_internal_page",
    "missing_major_ink_bounding_box",
    "missing_major_ink_pixels",
)
# The oracle rasterizes page one at 72 DPI, so a pixel is a PDF point.
RASTER_SIZES = ("latexd_width_pt", "latexd_height_pt", "oracle_width_pt", "oracle_height_pt")
RASTER_RATIOS = ("ink_bbox_ratio", "ink_pixel_ratio")


def first_page_raster(report: dict[str, object]) -> dict[str, object] | None:
    """Reduce the oracle's raster reports to the status, both page sizes and both ink ratios."""
    gross = report.get("first_page_raster_gross")
    if gross is None:
        return None
    try:
        latexd = report["internal_first_page_raster_smoke"]
        oracle = report["oracle_first_page_raster_smoke"]
        return checked_first_page_raster({
            "status": gross["status"],
            "latexd_width_pt": latexd["width_px"],
            "latexd_height_pt": latexd["height_px"],
            "oracle_width_pt": oracle["width_px"],
            "oracle_height_pt": oracle["height_px"],
            "ink_bbox_ratio": gross["internal_to_oracle_ink_bbox_ratio"],
            "ink_pixel_ratio": gross["internal_to_oracle_ink_pixel_ratio"],
        })
    except (KeyError, TypeError) as error:
        raise ValueError("incomplete oracle first-page raster") from error


def checked_first_page_raster(data: object) -> dict[str, object]:
    """Accept a status only together with sizes and ratios that can produce it."""
    if not isinstance(data, dict) or set(data) != {"status", *RASTER_SIZES, *RASTER_RATIOS}:
        raise ValueError("invalid first-page raster fields")
    status = data["status"]
    if not isinstance(status, str) or status not in RASTER_STATUSES:
        raise ValueError("unknown first-page raster status")
    if any(type(data[key]) is not int or data[key] <= 0 for key in RASTER_SIZES):
        raise ValueError("invalid first-page size")
    ratios = [data[key] for key in RASTER_RATIOS]
    for value in ratios:
        # More ink than the reference is possible, so there is no upper bound.
        if value is not None and (
            type(value) not in (int, float) or not math.isfinite(value) or value <= 0
        ):
            raise ValueError("invalid first-page ink ratio")
    if (ratios[0] is None) != (ratios[1] is None):
        raise ValueError("first-page ink ratios do not match")
    same_size = [data[key] for key in RASTER_SIZES[:2]] == [data[key] for key in RASTER_SIZES[2:]]
    if same_size == (status == "page_size_mismatch"):
        raise ValueError("first-page raster status contradicts the page sizes")
    if same_size and (ratios[0] is None) != status.startswith("blank_"):
        raise ValueError("first-page raster status contradicts the ink ratios")
    return dict(data)


def raster_status_matches(data: dict[str, object], minimum: float) -> bool:
    """Repeat the oracle's decision for a page of the right size that has ink on both sides."""
    status = data["status"]
    if status == "page_size_mismatch" or status.startswith("blank_"):
        return True
    if data["ink_bbox_ratio"] < minimum:
        return status == "missing_major_ink_bounding_box"
    if data["ink_pixel_ratio"] < minimum:
        return status == "missing_major_ink_pixels"
    return status == "pass"
