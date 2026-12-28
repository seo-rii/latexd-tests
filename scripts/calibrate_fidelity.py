#!/usr/bin/env python3
"""Derive per-paper fidelity floors from repeated runs of one latexd commit."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from manifest import RENDER_MODES, read_manifest, select_cases, validate_manifest
from run_suite import DEFAULT_MANIFEST, manifest_digest


# Room for font, Poppler and runner differences. Fixed on purpose: a paper that
# needs more room needs a review, not another number on the command line.
RATIO_HEADROOM = 0.02
PAGE_HEADROOM = 1
PAGE_FIELD = "max_page_count_delta"
RATIO_FIELDS = {
    "min_pdflatex_unique_token_coverage": "text_recall",
    "min_latexd_unique_token_coverage": "text_precision",
    "min_unique_token_jaccard": "text_jaccard",
    "min_mean_page_ink_iou": "mean_ink_iou",
}
# A single page can move a lot between two runners. Follow this floor where a
# reviewer set one and never add it.
OPTIONAL_FIELDS = {"min_page_ink_iou": "min_ink_iou"}
# Findings of the floors above. Any other new finding blocks the calibration.
FLOOR_FINDINGS = {
    "page_count_out_of_tolerance": PAGE_FIELD,
    "pdflatex_unique_token_coverage_below_threshold": "min_pdflatex_unique_token_coverage",
    "latexd_unique_token_coverage_below_threshold": "min_latexd_unique_token_coverage",
    "unique_token_jaccard_below_threshold": "min_unique_token_jaccard",
    "mean_page_ink_iou_below_threshold": "min_mean_page_ink_iou",
    "page_ink_iou_below_threshold": "min_page_ink_iou",
}
SAME_RUN = (
    "schema_version", "tier", "manifest_sha256", "suite_revision", "initial_latexd_revision", "raster_dpi",
)


def check_runs(manifest: dict, runs: list[dict]) -> list[dict]:
    """Return the cases of the tier after proving that all runs measured the same thing."""
    if manifest.get("purpose", "compatibility_oracle") != "compatibility_oracle":
        raise ValueError("only the development corpus has floors")
    if len(runs) < 2:
        raise ValueError("calibration needs at least two aggregates of the same commit")
    first = runs[0]
    for run in runs:
        for key in SAME_RUN:
            if run[key] != first[key]:
                raise ValueError(f"the aggregates differ in {key}")
        if run["rechecks"] or any(
            row["latexd_revision"] != first["initial_latexd_revision"] for row in run["cases"]
        ):
            raise ValueError("an aggregate with rechecks mixes commits, run the full tier again")
    if first["schema_version"] != 1:
        raise ValueError("unsupported aggregate version")
    if first["manifest_sha256"] != manifest_digest(manifest):
        raise ValueError("the aggregates were measured with a different manifest")
    cases = select_cases(manifest, first["tier"], set())
    pins = [(case["arxiv_id"], case["version"]) for case in cases]
    for run in runs:
        if [(row["arxiv_id"], row["version"]) for row in run["cases"]] != pins:
            raise ValueError("an aggregate does not cover the complete tier")
    return cases


def checked_ratio(value: object) -> float:
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise ValueError("invalid ratio in an aggregate")
    return value


def measured_floors(case: dict, rows: list[dict]) -> dict[str, tuple[float, float]]:
    """Map each field to the worst measured value and the floor that it supports."""
    deltas = [row["unmatched_pages"] for row in rows]
    if any(type(delta) is not int or delta < 0 for delta in deltas):
        raise ValueError("invalid page count in an aggregate")
    result = {PAGE_FIELD: (max(deltas), max(deltas) + PAGE_HEADROOM)}
    fields = {**RATIO_FIELDS, **{k: v for k, v in OPTIONAL_FIELDS.items() if k in case}}
    for field, metric in fields.items():
        worst = min(checked_ratio(row[metric]) for row in rows)
        # Round down, so that rounding never uses up a part of the headroom.
        result[field] = worst, max(0.0, math.floor(round((worst - RATIO_HEADROOM) * 1000, 6)) / 1000)
    return result


def calibrate(manifest: dict, runs: list[dict], loosen: set[str]) -> dict:
    """Update the manifest in place. Raise before any change if a floor would have to give way."""
    cases = check_runs(manifest, runs)
    unknown = loosen - {case["arxiv_id"] for case in cases}
    if unknown:
        raise ValueError(f"unknown papers to loosen: {', '.join(sorted(unknown))}")
    blocked, changes = [], []
    summary = {
        "latexd_revision": runs[0]["initial_latexd_revision"], "runs": len(runs), "cases": len(cases),
        "calibrated": [], "still_discovery": [], "not_measured": [], "tightened": 0, "loosened": {},
    }
    for case, *rows in zip(cases, *(run["cases"] for run in runs), strict=True):
        name = case["arxiv_id"]
        findings = {finding for row in rows for finding in row["metric_findings"]}
        unexpected = {finding for row in rows for finding in row["unexpected_findings"]}
        unreviewed = unexpected - FLOOR_FINDINGS.keys()
        if unreviewed:
            blocked.append(f"{name}: unreviewed {', '.join(sorted(unreviewed))}")
            continue
        if any("common_pages" not in row for row in rows):
            summary["not_measured"].append(name)
            continue
        modes = {row["render_mode"] for row in rows}
        if len(modes) != 1 or not modes <= RENDER_MODES or case.get("expected_render_mode", *modes) not in modes:
            blocked.append(f"{name}: the render mode changed")
            continue
        update = {"expected_render_mode": modes.pop()}
        missed = {}
        for field, (worst, floor) in measured_floors(case, rows).items():
            current = case.get(field)
            tighter = min if field == PAGE_FIELD else max
            if current is None or tighter(worst, current) == worst:
                update[field] = floor if current is None else tighter(floor, current)
                summary["tightened"] += update[field] != current
            else:
                # Remove a page floor of 0, so that nobody takes it for a gate.
                missed[field] = update[field] = floor or None
                if name not in loosen:
                    blocked.append(f"{name}: {field} is {current}, measured {worst}")
            if field in RATIO_FIELDS and not update[field]:
                blocked.append(f"{name}: {field} would be 0 and never fail, measured {worst}")
        # A floor finding without a missed floor of the paper has another cause.
        unexplained = {finding for finding in unexpected if FLOOR_FINDINGS[finding] not in missed}
        if unexplained:
            blocked.append(f"{name}: unreviewed {', '.join(sorted(unexplained))}")
        if name in loosen and not missed:
            blocked.append(f"{name}: all floors hold, nothing to loosen")
        if missed:
            summary["loosened"][name] = missed
        # A reviewed limitation stays visible as a discovery case, with floors.
        if case.get("allowed_findings") or findings - FLOOR_FINDINGS.keys():
            summary["still_discovery"].append(name)
        else:
            update["fidelity_profile"] = "calibrated"
            if case["fidelity_profile"] != "calibrated":
                summary["calibrated"].append(name)
        changes.append((case, update))
    if blocked:
        raise ValueError("refusing to calibrate:\n" + "\n".join(f"- {line}" for line in blocked))
    for case, update in changes:
        case.update(update)
        for field in [field for field, value in update.items() if value is None]:
            del case[field]
    validate_manifest(manifest)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "aggregates", type=Path, nargs="+",
        help="Two or more aggregate_corpus.py outputs from separate runs of one commit",
    )
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument(
        "--loosen", action="append", default=[], metavar="ARXIV_ID",
        help="Lower the floors that this paper misses, after a review (repeatable)",
    )
    parser.add_argument("--write", action="store_true", help="Update the manifest (default: dry run)")
    args = parser.parse_args()
    if len({path.resolve() for path in args.aggregates}) != len(args.aggregates):
        parser.error("the same aggregate was given twice")
    try:
        manifest = read_manifest(args.manifest)
        texts = [path.read_text(encoding="utf-8") for path in args.aggregates]
        summary = calibrate(manifest, [json.loads(text) for text in texts], set(args.loosen))
    except (KeyError, TypeError, ValueError, OSError) as error:
        parser.error(str(error) if isinstance(error, ValueError) else f"invalid input ({error!r})")
    print(json.dumps(summary, indent=2))
    if len(set(texts)) != len(texts):
        print("some aggregates are identical: make sure that they are separate runs, not copies")
    if args.write:
        args.manifest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        print(f"updated {args.manifest}")
    else:
        print("dry run; pass --write to update the manifest")


if __name__ == "__main__":
    main()
