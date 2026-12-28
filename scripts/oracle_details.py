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
# OracleStructureSliceKind in arxiv_oracle.rs.
REGIONS = ("front_matter", "abstract", "body", "caption", "table", "references", "fallback")
REGION_COUNTS = (
    "token_count",
    "unique_token_count",
    "common_unique_token_count",
    "normalized_token_count",
    "normalized_unique_token_count",
    "normalized_common_unique_token_count",
)
ORACLE_COUNTS = ("oracle_unique_token_count", "oracle_normalized_unique_token_count")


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


def text_regions(report: dict[str, object]) -> dict[str, object] | None:
    """Reduce the oracle's Document IR slices to token counts by region."""
    slices = report.get("ir_structure_slices")
    # An empty list is valid. An included PDF has no text in the Document IR.
    if not slices and report.get("internal_document_ir") is None:
        return None
    try:
        regions = {entry["kind"]: {key: entry[key] for key in REGION_COUNTS} for entry in slices}
        if len(regions) != len(slices):
            raise ValueError("duplicate oracle text region")
        return checked_text_regions({**{key: report[key] for key in ORACLE_COUNTS}, "regions": regions})
    except (KeyError, TypeError) as error:
        raise ValueError("incomplete oracle text regions") from error


def checked_text_regions(data: object) -> dict[str, object]:
    if not isinstance(data, dict) or set(data) != {*ORACLE_COUNTS, "regions"}:
        raise ValueError("invalid text region fields")
    regions = data["regions"]
    if not isinstance(regions, dict) or not set(regions) <= set(REGIONS):
        raise ValueError("unknown text region")
    if any(type(data[key]) is not int or data[key] < 0 for key in ORACLE_COUNTS):
        raise ValueError("invalid oracle token count")
    for counts in regions.values():
        if not isinstance(counts, dict) or set(counts) != set(REGION_COUNTS):
            raise ValueError("invalid text region counts")
        if any(type(value) is not int or value < 0 for value in counts.values()):
            raise ValueError("invalid text region counts")
        for prefix, oracle in zip(("", "normalized_"), ORACLE_COUNTS, strict=True):
            unique = counts[f"{prefix}unique_token_count"]
            common = counts[f"{prefix}common_unique_token_count"]
            if not common <= unique <= counts[f"{prefix}token_count"] or common > data[oracle]:
                raise ValueError("inconsistent text region counts")
    return {
        **{key: data[key] for key in ORACLE_COUNTS},
        "regions": {name: dict(regions[name]) for name in REGIONS if name in regions},
    }


def region_totals(entries: list[dict[str, object]]) -> dict[str, dict[str, object]]:
    """Pool the counts of several papers. The ratios are the share also found in the reference."""
    result = {}
    for name in REGIONS:
        counts = [entry["regions"][name] for entry in entries if name in entry["regions"]]
        pooled = {key: sum(entry[key] for entry in counts) for key in REGION_COUNTS}
        for prefix in ("", "normalized_"):
            unique = pooled[f"{prefix}unique_token_count"]
            common = pooled[f"{prefix}common_unique_token_count"]
            pooled[f"{prefix}found_ratio"] = round(common / unique, 6) if unique else None
        result[name] = {"papers": len(counts), **pooled}
    return result
