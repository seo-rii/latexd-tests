#!/usr/bin/env python3
"""Check a complete licensed tier and combine its metrics without reading paper files."""
from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter
from pathlib import Path

from manifest import (
    CONTENT_CLASSES, FINDINGS, RENDER_MODES, case_budget, read_manifest, select_cases, select_shard,
)
from oracle_details import (
    METHOD as ORACLE_DETAILS, RASTER_STATUSES, checked_first_page_raster, checked_text_regions,
    raster_status_matches, region_totals,
)
from page_alignment import (
    MAX_PAGES, MAX_TOKENS, METHOD, MIN_COMMON, MIN_DICE, UNAVAILABLE, alignment_metrics,
)
from page_checks import (
    METHOD as PAGE_CHECKS, PAGE_FINDINGS, PAGE_KINDS, SIDES, checked_page_checks, page_check_findings,
    page_check_metrics,
)
from pdf_diff import CITATION_METHOD, evaluate_pdf_comparison
from run_suite import DEFAULT_MANIFEST, REVISION, manifest_digest


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def ratio(value: object) -> float:
    require(type(value) in (int, float) and 0 <= value <= 1, "invalid metric ratio")
    return float(value)


def require_positive(value: object) -> None:
    require(type(value) is int and value > 0, "expected a positive integer")


def checked_alignment(comparison: dict, actual: int, reference: int, indexed: list[float]) -> dict:
    data = comparison.get("page_alignment")
    require(isinstance(data, dict), "missing page alignment")
    status = data.get("status")
    require(status == "ok" or status in UNAVAILABLE, "invalid alignment status")
    require((status == "page_limit") == (max(actual, reference) > MAX_PAGES), "wrong page limit")
    if status not in ("page_limit", "text_page_count_mismatch"):
        text = comparison["text"]
        counts = [text["latexd_token_count"], text["pdflatex_token_count"]]
        require(all(type(v) is int and v >= 0 for v in counts), "invalid token count")
        require((status == "token_limit") == (max(counts) > MAX_TOKENS), "wrong token limit")
    if status != "ok":
        require(data == {"status": status}, "unexpected metrics for unavailable alignment")
        return {"status": status}
    pairs = data["pairs"]
    require(isinstance(pairs, list) and 0 < len(pairs) <= min(actual, reference), "invalid pairs")
    last_i = last_j = 0
    remaining_left, remaining_right = counts
    for pair in pairs:
        i, j = pair["latexd_page"], pair["pdflatex_page"]
        require(
            type(i) is int and type(j) is int and last_i < i <= actual and last_j < j <= reference,
            "invalid alignment order or page number",
        )
        left, right = pair["latexd_word_pairs"], pair["pdflatex_word_pairs"]
        shared = pair["shared_word_pairs"]
        require(
            all(type(v) is int for v in (left, right, shared))
            and MIN_COMMON <= shared <= min(left, right)
            and left < remaining_left and right < remaining_right,
            "invalid alignment word counts",
        )
        # Each page with k distinct adjacent pairs needs at least k+1 tokens.
        remaining_left -= left + 1
        remaining_right -= right + 1
        dice = 2 * shared / (left + right)
        require(
            dice >= MIN_DICE and ratio(pair["text_dice"]) == round(dice, 6),
            "invalid alignment text score",
        )
        ink = ratio(pair["ink_iou"])
        require(i != j or ink == indexed[i - 1], "alignment contradicts indexed ink IoU")
        last_i, last_j = i, j
    metrics = alignment_metrics(pairs, actual, reference)
    require(
        all(type(data[key]) is type(value) and data[key] == value for key, value in metrics.items()),
        "inconsistent alignment metrics",
    )
    return {"status": status, **metrics}


def checked_page_metrics(comparison: dict, actual: int, reference: int) -> dict:
    checks = checked_page_checks(comparison.get("page_checks"), actual, reference)
    for page in comparison["all_pages_raster"]["pages"]:
        require(
            all(page[f"{side}_ink_pixel_count"] == checks[side]["ink_pixel_counts"][page["page_number"] - 1]
                for side in SIDES),
            "page checks contradict the page rasters",
        )
    counts = [comparison["text"][f"{side}_token_count"] for side in SIDES]
    require(all(type(value) is int and value >= 0 for value in counts), "invalid token count")
    ratio(comparison["text"]["pdflatex_unique_token_coverage"])
    return page_check_metrics(comparison)


def checked_citation_numbers(comparison: dict) -> dict:
    """The raw metric stays the gate. This one only shows what the numbers contribute."""
    data = comparison["citation_numbers"]
    raw, text = comparison["text"], data["text_without_numbers"]
    counts = {side: data[f"{side}_citation_count"] for side in SIDES}
    for side in SIDES:
        require(type(counts[side]) is int and counts[side] >= 0, "invalid citation count")
        for key in (f"{side}_token_count", f"{side}_unique_token_count"):
            require(type(text[key]) is int and 0 <= text[key], "invalid token count")
        # Each citation has a number, and nothing else is removed.
        removed = raw[f"{side}_token_count"] - text[f"{side}_token_count"]
        require(removed >= counts[side] and (removed == 0) == (counts[side] == 0), "inconsistent citation count")
    return {
        **{f"{side}_citations": counts[side] for side in SIDES},
        "text_recall": ratio(text["pdflatex_unique_token_coverage"]),
        "text_precision": ratio(text["latexd_unique_token_coverage"]),
        "text_jaccard": ratio(text["unique_token_jaccard"]),
    }


def checked_raster_cause(case: dict, report: dict) -> dict:
    """The status must explain the first-page finding, or its absence."""
    data = checked_first_page_raster(report["first_page_raster"])
    require(
        raster_status_matches(data, case["min_first_page_ink_ratio"])
        and (data["status"] != "pass") == ("first_page_raster_gross_failure" in report["metric_findings"]),
        "first-page raster status contradicts the findings",
    )
    return data


def checked_case(case: dict, report: dict, run: dict, budget: dict) -> dict:
    """Only copy validated identifiers, enumerated findings and numeric metrics."""
    name = case["arxiv_id"]
    require(
        (name, case["version"]) == (report["arxiv_id"], report["version"]),
        f"wrong paper or version at {name}",
    )
    findings = report["metric_findings"]
    require(isinstance(findings, list) and set(findings) <= FINDINGS, f"{name}: invalid findings")
    unexpected = set(findings) - (set(case.get("allowed_findings", [])) - {"process_failed"})
    # Only the runner has raw diagnostics for an allowed build failure. Preserve
    # its fingerprint change verdict without putting diagnostics into this file.
    if "build_failed" in findings and "build_failure_fingerprint_changed" in report["unexpected_findings"]:
        unexpected.add("build_failure_fingerprint_changed")
    require(report["unexpected_findings"] == sorted(unexpected), f"{name}: inconsistent verdict")
    row = {
        "arxiv_id": name,
        "version": case["version"],
        "field": case.get("field"),
        "content_class": case.get("content_class"),
        "latexd_revision": run["latexd_revision"],
        "metric_findings": sorted(set(findings)),
        "unexpected_findings": sorted(unexpected),
    }
    comparison = report["pdf_comparison"]
    incomplete = {
        "process_failed", "resource_exhausted", "timed_out", "build_failed",
        "fidelity_evaluation_failed",
    }
    if set(findings) & incomplete:
        require(comparison is None, f"{name}: unexpected metrics for an incomplete run")
        return row
    require(isinstance(comparison, dict), f"{name}: missing PDF comparison")
    mode = report["render_mode"]
    require(mode in RENDER_MODES, f"{name}: invalid render mode")
    actual = report["internal_page_count"]
    reference = report["oracle_page_count"]
    require_positive(actual)
    require_positive(reference)
    counts = comparison["page_count"]
    require(
        counts["latexd"] == actual and counts["pdflatex"] == reference
        and counts["absolute_delta"] == abs(actual - reference),
        f"{name}: inconsistent page counts",
    )
    raster = comparison["all_pages_raster"]
    common = min(actual, reference)
    pages = raster["pages"]
    require(
        raster["dpi"] == run["raster_dpi"] and raster["common_page_count"] == common
        and len(pages) == common
        and all(p["page_number"] == i for i, p in enumerate(pages, 1)),
        f"{name}: invalid raster coverage",
    )
    ious = [ratio(page["ink_iou"]) for page in pages]
    mean = round(statistics.fmean(ious), 6)
    penalized = round(sum(ious) / max(actual, reference), 6)
    require(
        mean == raster["mean_ink_iou"] and min(ious) == raster["min_ink_iou"]
        and raster["unmatched_page_count"] == abs(actual - reference)
        and raster["mean_ink_iou_including_unmatched"] == penalized,
        f"{name}: inconsistent raster metrics",
    )
    gates = set(evaluate_pdf_comparison(comparison, case))
    if "page_count_delta_exceeded" in gates:
        gates.remove("page_count_delta_exceeded")
        gates.add("page_count_out_of_tolerance")
    if case.get("expected_render_mode", mode) != mode:
        gates.add("render_mode_mismatch")
    require(gates <= set(findings), f"{name}: missing comparison findings")
    text = comparison["text"]
    if "page_alignment" in run:
        row["page_alignment"] = checked_alignment(comparison, actual, reference, ious)
    else:
        require("page_alignment" not in comparison, "undeclared page alignment")
    if "page_checks" in run:
        row["page_checks"] = checked_page_metrics(comparison, actual, reference)
        require(
            set(page_check_findings(row["page_checks"], budget)) == PAGE_FINDINGS & set(findings),
            f"{name}: page findings contradict the budget",
        )
    else:
        require("page_checks" not in comparison, "undeclared page checks")
        require(not budget, "the class budgets need the page checks")
    if "citation_numbers" in run:
        row["without_citation_numbers"] = checked_citation_numbers(comparison)
    else:
        require("citation_numbers" not in comparison, "undeclared citation numbers")
    if "oracle_details" in run:
        row["first_page_raster"] = checked_raster_cause(case, report)
        row["text_regions"] = checked_text_regions(report["text_regions"])
    else:
        details = [report.get("first_page_raster"), report.get("text_regions")]
        require(details == [None, None], "undeclared oracle details")
    row.update(
        render_mode=mode, internal_page_count=actual, oracle_page_count=reference,
        common_pages=common, unmatched_pages=abs(actual - reference),
        min_ink_iou=min(ious), mean_ink_iou=mean, mean_ink_iou_including_unmatched=penalized,
        text_recall=ratio(text["pdflatex_unique_token_coverage"]),
        text_precision=ratio(text["latexd_unique_token_coverage"]),
        text_jaccard=ratio(text["unique_token_jaccard"]),
    )
    return row


def page_check_totals(entries: list[dict]) -> dict:
    result = {"papers": len(entries)}
    for kind in PAGE_KINDS:
        counts = [entry[f"extra_{kind}_pages"] for entry in entries]
        result[f"papers_with_extra_{kind}_pages"] = sum(count > 0 for count in counts)
        result[f"extra_{kind}_pages"] = sum(counts)
    for key in ("first_page_ink_share", "token_count_ratio", "unique_token_coverage"):
        result[f"min_{key}"] = min((e[key] for e in entries if e[key] is not None), default=None)
    return result


def citation_totals(rows: list[dict]) -> dict:
    result = {f"{side}_citations": sum(r["without_citation_numbers"][f"{side}_citations"] for r in rows) for side in SIDES}
    for key in ("text_recall", "text_precision", "text_jaccard"):
        for prefix, values in (("raw", rows), ("without_numbers", [r["without_citation_numbers"] for r in rows])):
            result[f"median_{prefix}_{key}"] = statistics.median(v[key] for v in values) if values else None
    return result


def totals(rows: list[dict]) -> dict:
    measured = [row for row in rows if "common_pages" in row]
    result = {
        "checked": len(rows),
        "compared": len(measured),
        "clean": sum(not row["metric_findings"] for row in measured),
        "known_only": sum(bool(row["metric_findings"]) and not row["unexpected_findings"] for row in rows),
        "unexpected": sum(bool(row["unexpected_findings"]) for row in rows),
        "matching_page_counts": sum(row["unmatched_pages"] == 0 for row in measured),
        "common_pages": sum(row["common_pages"] for row in measured),
        "unmatched_pages": sum(row["unmatched_pages"] for row in measured),
    }
    for key in ("text_jaccard", "mean_ink_iou", "mean_ink_iou_including_unmatched"):
        result[f"median_{key}"] = statistics.median(row[key] for row in measured) if measured else None
    diagnostics = [row["page_alignment"] for row in measured if "page_alignment" in row]
    aligned = [entry for entry in diagnostics if entry["status"] == "ok"]
    result["page_alignment"] = {
        "scored": len(aligned),
        "unavailable": len(diagnostics) - len(aligned),
        **{
            key: sum(entry[key] for entry in aligned)
            for key in ("paired_pages", "shifted_pages", "unpaired_latexd_pages", "unpaired_pdflatex_pages")
        },
        "median_ink_iou_including_gaps": statistics.median(
            entry["mean_ink_iou_including_gaps"] for entry in aligned
        ) if aligned else None,
    }
    result["page_checks"] = page_check_totals([row["page_checks"] for row in measured if "page_checks" in row])
    result["citation_numbers"] = citation_totals([row for row in measured if "without_citation_numbers" in row])
    causes = [row["first_page_raster"]["status"] for row in measured if "first_page_raster" in row]
    result["first_page_raster"] = {status: causes.count(status) for status in RASTER_STATUSES}
    result["text_regions"] = region_totals([row["text_regions"] for row in measured if "text_regions" in row])
    return result


def without_papers(result: dict) -> dict:
    """Publish a holdout as totals. Even a small group could point to one paper."""
    groups = [key for key in result if key.startswith("by_")]
    findings = Counter(name for row in result["cases"] for name in row["metric_findings"])
    return {
        **result, "purpose": "holdout", "findings": dict(sorted(findings.items())),
        **dict.fromkeys(groups, {}), "cases": [],
    }


def aggregate(manifest: dict, tier: str, shards: list[dict], rechecks: list[dict]) -> dict:
    """A recheck can annotate a complete run, never fill a missing shard."""
    holdout = manifest.get("purpose") == "holdout"
    require(not (holdout and rechecks), "holdout papers are not rechecked one by one")
    cases = select_cases(manifest, tier, set())
    digest = manifest_digest(manifest)
    require(bool(shards), "no shards supplied")
    run = shards[0]["run"]
    require(isinstance(run, dict), "missing run metadata")
    require(run.get("page_alignment", METHOD) == METHOD, "unsupported page alignment")
    require(run.get("page_checks", PAGE_CHECKS) == PAGE_CHECKS, "unsupported page checks")
    require(run.get("citation_numbers", CITATION_METHOD) == CITATION_METHOD, "unsupported citation numbers")
    require(run.get("oracle_details", ORACLE_DETAILS) == ORACLE_DETAILS, "unsupported oracle details")
    for key in ("latexd_revision", "suite_revision"):
        require(isinstance(run[key], str) and REVISION.fullmatch(run[key]), f"invalid {key}")
    require(run["tier"] == tier and run["manifest_sha256"] == digest, "tier or manifest mismatch")
    for key in ("case_timeout_seconds", "raster_dpi"):
        require_positive(run[key])
    if run["memory_limit_mib"] is not None:
        require_positive(run["memory_limit_mib"])
    ordered = [None] * len(cases)
    for shard in shards:
        require(shard["schema_version"] == 1 and shard["run"] == run, "incompatible shard settings")
        index = shard["shard_index"]
        count = shard["shard_count"]
        require(count == len(shards), "incomplete shard set")
        expected = select_shard(cases, index, count)
        require(ordered[index] is None, "duplicate shard")
        require(len(shard["cases"]) == len(expected), "incomplete shard")
        ordered[index::count] = [
            checked_case(case, report, run, case_budget(manifest, case))
            for case, report in zip(expected, shard["cases"], strict=True)
        ]

    rows = ordered.copy()
    positions = {(c["arxiv_id"], c["version"]): i for i, c in enumerate(cases)}
    history = []
    for repeat in rechecks:
        revision = repeat["run"]["latexd_revision"]
        require(isinstance(revision, str) and REVISION.fullmatch(revision), "invalid recheck revision")
        require(
            repeat["schema_version"] == 1 and repeat["shard_index"] == 0
            and repeat["shard_count"] == 1 and repeat["cases"]
            and repeat["run"] == {**run, "latexd_revision": revision},
            "incompatible recheck settings",
        )
        for report in repeat["cases"]:
            i = positions.get((report["arxiv_id"], report["version"]))
            require(i is not None, "recheck not in this tier")
            require(rows[i] is ordered[i], "duplicate recheck")
            require(bool(ordered[i]["metric_findings"]), "recheck of a clean case")
            rows[i] = checked_case(cases[i], report, repeat["run"], case_budget(manifest, cases[i]))
            history.append({"initial": ordered[i], "recheck": rows[i]})
    result = {
        "schema_version": 1,
        "tier": tier,
        "manifest_sha256": digest,
        "suite_revision": run["suite_revision"],
        "initial_latexd_revision": run["latexd_revision"],
        "raster_dpi": run["raster_dpi"],
        "page_alignment": run.get("page_alignment"),
        "page_checks": run.get("page_checks"),
        "citation_numbers": run.get("citation_numbers"),
        "oracle_details": run.get("oracle_details"),
        "case_timeout_seconds": run["case_timeout_seconds"],
        "memory_limit_mib": run["memory_limit_mib"],
        "initial": totals(ordered),
        "summary": totals(rows),
        "by_render_mode": {
            mode: totals([r for r in rows if r.get("render_mode") == mode])
            for mode in sorted(RENDER_MODES)
        },
        "by_content_class": {
            name: totals([row for row in rows if row["content_class"] == name]) for name in CONTENT_CLASSES
        } if "content_class_budgets" in manifest else {},
        "cases": rows,
        "rechecks": history,
    }
    return without_papers(result) if holdout else result


def content_class_markdown(result: dict) -> list[str]:
    lines = [
        "### Content classes",
        "",
        "| Class | Papers | PDFs compared | Clean | Known only | Unexpected |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, entry in result["by_content_class"].items():
        lines.append(
            f"| {name} | {entry['checked']} | {entry['compared']} | {entry['clean']} "
            f"| {entry['known_only']} | {entry['unexpected']} |"
        )
    return [*lines, ""]


def page_check_markdown(scopes: dict) -> list[str]:
    lines = [
        "### Page checks",
        "",
        "| Scope | Papers | Extra blank pages | Extra sparse pages | Extra pages with cut-off text "
        "| Lowest first-page ink share | Lowest token count ratio | Lowest token coverage |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for label, entry in scopes.items():
        data = entry["page_checks"]
        counts = [
            f"{data[f'extra_{kind}_pages']} in {data[f'papers_with_extra_{kind}_pages']}" for kind in PAGE_KINDS
        ]
        lowest = [
            data[f"min_{key}"] for key in ("first_page_ink_share", "token_count_ratio", "unique_token_coverage")
        ]
        cells = counts + ["n/a" if value is None else f"{value:.3f}" for value in lowest]
        lines.append(f"| {label} | {data['papers']} | " + " | ".join(cells) + " |")
    return [*lines, "", "Page counts are pages more than the oracle has, followed by the number of papers.", ""]


def citation_markdown(scopes: dict) -> list[str]:
    lines = [
        "### Text metrics with and without citation numbers",
        "",
        "| Scope | Citations latexd | Citations oracle | Median recall | Without numbers "
        "| Median precision | Without numbers | Median Jaccard | Without numbers |",
        "| --- |" + " ---: |" * 8,
    ]
    for label, entry in scopes.items():
        data = entry["citation_numbers"]
        medians = [
            data[f"median_{prefix}_{key}"] for key in ("text_recall", "text_precision", "text_jaccard")
            for prefix in ("raw", "without_numbers")
        ]
        cells = ["n/a" if value is None else f"{value:.4f}" for value in medians]
        counts = " | ".join(str(data[f"{side}_citations"]) for side in SIDES)
        lines.append(f"| {label} | {counts} | " + " | ".join(cells) + " |")
    return [*lines, "", "Gates use the raw metrics.", ""]


def raster_markdown(result: dict, groups: dict) -> list[str]:
    lines = [
        "### First-page raster of the oracle",
        "",
        "| Scope | " + " | ".join(status.replace("_", " ") for status in RASTER_STATUSES) + " |",
        "| --- |" + " ---: |" * len(RASTER_STATUSES),
    ]
    for label, entry in {**groups, **result["by_render_mode"]}.items():
        counts = entry["first_page_raster"]
        lines.append(f"| {label} | " + " | ".join(str(counts[status]) for status in RASTER_STATUSES) + " |")
    lines.append("")
    for case in result["cases"]:
        cause = case.get("first_page_raster", {"status": "pass"})
        if cause["status"] != "pass":
            sizes = [f"{cause[side + '_width_pt']}x{cause[side + '_height_pt']}" for side in ("latexd", "oracle")]
            ratios = [
                "n/a" if cause[key] is None else f"{cause[key]:.3f}"
                for key in ("ink_bbox_ratio", "ink_pixel_ratio")
            ]
            lines.append(
                f"- {case['arxiv_id']}{case['version']} {cause['status']}, latexd page {sizes[0]} pt, "
                f"oracle page {sizes[1]} pt, ink box ratio {ratios[0]}, ink ratio {ratios[1]}"
            )
    if lines[-1]:
        lines.append("")
    return lines


def region_markdown(groups: dict) -> list[str]:
    lines = [
        "### Text by region of the Document IR",
        "",
        "| Scope | Region | Papers | Tokens | Unique tokens | Found in the oracle | Found after normalization |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for label, entry in groups.items():
        for region, data in entry["text_regions"].items():
            ratios = [data["found_ratio"], data["normalized_found_ratio"]]
            shares = " | ".join("n/a" if value is None else f"{value:.3f}" for value in ratios)
            lines.append(
                f"| {label} | {region.replace('_', ' ')} | {data['papers']} | {data['token_count']} "
                f"| {data['unique_token_count']} | {shares} |"
            )
    return [*lines, ""]


def markdown(result: dict) -> str:
    lines = [
        f"## {'Holdout' if result.get('purpose') == 'holdout' else 'Licensed'} corpus ({result['tier']})",
        "",
        f"Initial latexd commit `{result['initial_latexd_revision']}`",
        "",
        "| Scope | Cases | PDFs compared | Clean | Known only | Unexpected | Exact page count | Common pages | Unmatched pages |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    groups = {"Initial": result["initial"]}
    if result["rechecks"]:
        groups["Including rechecks"] = result["summary"]
    for label, entry in {**groups, **result["by_render_mode"]}.items():
        lines.append(
            f"| {label} | {entry['checked']} | {entry['compared']} | {entry['clean']} "
            f"| {entry['known_only']} | {entry['unexpected']} | {entry['matching_page_counts']} "
            f"| {entry['common_pages']} | {entry['unmatched_pages']} |"
        )
    if result["by_render_mode"]:
        lines.extend(["", "Mode rows cover compared PDFs only and include any rechecks."])
    lines.append("")
    if result["page_alignment"]:
        lines.extend([
            "### Page correspondence diagnostics",
            "",
            "| Scope | PDFs scored | Unavailable | Paired pages | Shifted pairs | Unpaired latexd | Unpaired oracle | Median IoU with gaps |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        for label, entry in {**groups, **result["by_render_mode"]}.items():
            data = entry["page_alignment"]
            median = data["median_ink_iou_including_gaps"]
            score = f"{median:.4f}" if median is not None else "n/a"
            lines.append(
                f"| {label} | {data['scored']} | {data['unavailable']} | {data['paired_pages']} "
                f"| {data['shifted_pages']} | {data['unpaired_latexd_pages']} "
                f"| {data['unpaired_pdflatex_pages']} | {score} |"
            )
        lines.extend(["", "Page totals and medians cover scored PDFs only. Gates use the original page indices.", ""])
    if result["by_content_class"]:
        lines.extend(content_class_markdown(result))
    if result["page_checks"]:
        lines.extend(page_check_markdown({**groups, **result["by_render_mode"], **result["by_content_class"]}))
    if result["citation_numbers"]:
        lines.extend(citation_markdown({**groups, **result["by_content_class"]}))
    if result["oracle_details"]:
        lines.extend(raster_markdown(result, groups))
        lines.extend(region_markdown(groups))
    for change in result["rechecks"]:
        updated = change["recheck"]
        lines.append(f"- Rechecked {updated['arxiv_id']}{updated['version']} at `{updated['latexd_revision']}`")
    for case in result["cases"]:
        if case["unexpected_findings"]:
            lines.append(f"- {case['arxiv_id']}{case['version']} failed with {', '.join(case['unexpected_findings'])}")
    for name, count in result.get("findings", {}).items():
        lines.append(f"- {count} with {name}")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--tier", required=True, choices=("full", "smoke"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--recheck", type=Path, action="append", default=[])
    parser.add_argument("summaries", type=Path, nargs="+")
    args = parser.parse_args()
    if args.output.resolve() in {
        path.resolve() for path in [args.manifest, *args.summaries, *args.recheck]
    }:
        parser.error("--output must differ from the manifest and input summaries")
    try:
        result = aggregate(
            read_manifest(args.manifest), args.tier,
            [json.loads(p.read_text(encoding="utf-8")) for p in args.summaries],
            [json.loads(p.read_text(encoding="utf-8")) for p in args.recheck],
        )
    except (KeyError, TypeError, ValueError, OSError) as error:
        parser.error(f"invalid corpus inputs ({error})")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(markdown(result), end="")
    if result["initial"]["unexpected"] or result["summary"]["unexpected"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
