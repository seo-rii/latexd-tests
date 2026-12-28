from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse


ARXIV_LICENSE = "https://arxiv.org/licenses/nonexclusive-distrib/1.0/"
ARXIV_ASSUMED_LICENSE = "https://arxiv.org/licenses/assumed-1991-2003/"
CC0_LICENSE = "http://creativecommons.org/publicdomain/zero/1.0/"
CC_BY_3_LICENSE = "http://creativecommons.org/licenses/by/3.0/"
CC_BY_LICENSE = "http://creativecommons.org/licenses/by/4.0/"
CC_BY_SA_LICENSE = "http://creativecommons.org/licenses/by-sa/4.0/"
CC_BY_NC_SA_LICENSE = "http://creativecommons.org/licenses/by-nc-sa/4.0/"
CC_BY_NC_ND_LICENSE = "http://creativecommons.org/licenses/by-nc-nd/4.0/"
ARXIV_ID = re.compile(r"(?:[0-9]{4}\.[0-9]{4,5}|[a-z][a-z0-9.-]*/[0-9]{7})$")
VERSION = re.compile(r"^v[1-9][0-9]*$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
FIELD = re.compile(r"^[a-z][a-z0-9_]*$")
ARXIV_CATEGORY = re.compile(r"^[a-z-]+(?:\.[A-Za-z-]+)?$")
TIERS = {"smoke", "full"}
PURPOSES = {"compatibility_oracle", "holdout", "renderer_benchmark"}
RENDER_MODES = {"semantic_layout", "included_pdf_passthrough", "mixed"}
FIDELITY_PROFILES = {"calibrated", "discovery"}
OPTIONAL_FIDELITY_THRESHOLDS = (
    "min_pdflatex_unique_token_coverage",
    "min_latexd_unique_token_coverage",
    "min_unique_token_jaccard",
    "min_page_ink_iou",
    "min_mean_page_ink_iou",
)
CONTENT_CLASSES = ("text_heavy", "figure_heavy", "math_heavy", "bibliography_heavy")
# Every budget is relative to the reference PDF. See docs/licensed-corpus-fidelity.md.
CLASS_BUDGET_RATIOS = (
    "min_token_count_ratio",
    "min_first_page_ink_share",
    "min_pdflatex_unique_token_coverage",
)
CLASS_BUDGET_COUNTS = (
    "max_extra_blank_pages",
    "max_extra_sparse_pages",
    "max_extra_overflow_pages",
)
LICENSE_RIGHTS = {
    ARXIV_LICENSE: "arxiv_nonexclusive_distribution",
    ARXIV_ASSUMED_LICENSE: "arxiv_assumed_1991_2003",
    CC0_LICENSE: "cc0_1_0",
    CC_BY_3_LICENSE: "cc_by_3_0",
    CC_BY_LICENSE: "cc_by_4_0",
    CC_BY_SA_LICENSE: "cc_by_sa_4_0",
    CC_BY_NC_SA_LICENSE: "cc_by_nc_sa_4_0",
    CC_BY_NC_ND_LICENSE: "cc_by_nc_nd_4_0",
}
FINDINGS = {
    "build_failed",
    "internal_token_count_below_budget",
    "raw_overlap_below_budget",
    "normalized_overlap_below_budget",
    "normalization_sensitive_overlap",
    "page_count_out_of_tolerance",
    "first_page_raster_gross_failure",
    "timed_out",
    "resource_exhausted",
    "process_failed",
    "build_failure_fingerprint_changed",
    "fidelity_evaluation_failed",
    "render_mode_mismatch",
    "pdflatex_unique_token_coverage_below_threshold",
    "latexd_unique_token_coverage_below_threshold",
    "unique_token_jaccard_below_threshold",
    "page_ink_iou_below_threshold",
    "mean_page_ink_iou_below_threshold",
    "blank_page",
    "sparse_first_page",
    "sparse_page",
    "page_overflow",
    "token_count_ratio_below_budget",
}


class ManifestError(ValueError):
    pass


def read_manifest(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    validate_manifest(payload)
    return payload


def validate_manifest(payload: object) -> None:
    if not isinstance(payload, dict):
        raise ManifestError("manifest root must be an object")
    if payload.get("schema_version") != 1:
        raise ManifestError("schema_version must be 1")
    if payload.get("suite_license") != "MIT":
        raise ManifestError("suite_license must be MIT")
    if payload.get("artifact_policy") != "remote_only":
        raise ManifestError("artifact_policy must be remote_only")
    purpose = payload.get("purpose", "compatibility_oracle")
    if purpose not in PURPOSES:
        raise ManifestError("purpose must be compatibility_oracle, holdout or renderer_benchmark")
    if purpose == "renderer_benchmark":
        if payload.get("latex_engine") != "pdflatex":
            raise ManifestError("renderer benchmark latex_engine must be pdflatex")
        if payload.get("measurement") != "cold_single_pass":
            raise ManifestError("renderer benchmark measurement must be cold_single_pass")
    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ManifestError("cases must be a non-empty array")

    coverage_contract = payload.get("coverage_contract")
    if purpose == "holdout" and coverage_contract is None:
        raise ManifestError("a holdout needs a coverage_contract")
    required_field_counts: dict[str, int] | None = None
    if coverage_contract is not None:
        if purpose == "renderer_benchmark" or not isinstance(coverage_contract, dict):
            raise ManifestError("coverage_contract is only valid for corpus oracles")
        exact_case_count = coverage_contract.get("exact_case_count")
        if (
            not isinstance(exact_case_count, int)
            or isinstance(exact_case_count, bool)
            or exact_case_count <= 0
        ):
            raise ManifestError("coverage_contract.exact_case_count must be positive")
        raw_field_counts = coverage_contract.get("field_counts")
        if not isinstance(raw_field_counts, dict) or not raw_field_counts:
            raise ManifestError("coverage_contract.field_counts must be a non-empty object")
        required_field_counts = {}
        for field, count in raw_field_counts.items():
            if not isinstance(field, str) or not FIELD.fullmatch(field):
                raise ManifestError("coverage_contract contains an invalid field name")
            if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
                raise ManifestError(f"coverage_contract field {field} must have a positive count")
            required_field_counts[field] = count
        if sum(required_field_counts.values()) != exact_case_count:
            raise ManifestError("coverage_contract field counts must sum to exact_case_count")

    has_class_budgets = "content_class_budgets" in payload
    if has_class_budgets:
        _validate_class_budgets(payload["content_class_budgets"], purpose)

    seen: set[tuple[str, str]] = set()
    actual_field_counts: dict[str, int] = {}
    for index, case in enumerate(cases):
        if not isinstance(case, dict):
            raise ManifestError(f"case {index} must be an object")
        label = f"case {index}"
        arxiv_id = case.get("arxiv_id")
        version = case.get("version")
        if not isinstance(arxiv_id, str) or not ARXIV_ID.fullmatch(arxiv_id):
            raise ManifestError(f"{label}: invalid arxiv_id")
        if not isinstance(version, str) or not VERSION.fullmatch(version):
            raise ManifestError(f"{label}: invalid version")
        key = (arxiv_id, version)
        if key in seen:
            raise ManifestError(f"{label}: duplicate {arxiv_id}{version}")
        seen.add(key)
        label = f"{arxiv_id}{version}"

        for field in ("title", "toplevel"):
            if not isinstance(case.get(field), str) or not case[field].strip():
                raise ManifestError(f"{label}: {field} must be non-empty")
        toplevel = PurePosixPath(case["toplevel"])
        if toplevel.is_absolute() or ".." in toplevel.parts:
            raise ManifestError(f"{label}: toplevel must be a safe relative path")
        license_url = case.get("license")
        if license_url not in LICENSE_RIGHTS:
            raise ManifestError(f"{label}: unexpected license URL")
        if case.get("rights") != LICENSE_RIGHTS[license_url]:
            raise ManifestError(f"{label}: unexpected rights classification")
        if purpose == "renderer_benchmark" and license_url != CC0_LICENSE:
            raise ManifestError(f"{label}: renderer benchmark cases must be CC0")
        if case.get("redistribution") != "remote_only":
            raise ManifestError(f"{label}: paper artifacts must be remote_only")
        if case.get("ci_tier") not in TIERS:
            raise ManifestError(f"{label}: ci_tier must be smoke or full")
        if required_field_counts is not None:
            field = case.get("field")
            if not isinstance(field, str) or not FIELD.fullmatch(field):
                raise ManifestError(f"{label}: field must be a lowercase slug")
            if field not in required_field_counts:
                raise ManifestError(f"{label}: field is not declared by coverage_contract")
            actual_field_counts[field] = actual_field_counts.get(field, 0) + 1
            primary_category = case.get("primary_category")
            if (
                not isinstance(primary_category, str)
                or not ARXIV_CATEGORY.fullmatch(primary_category)
            ):
                raise ManifestError(f"{label}: invalid primary_category")
            if case.get("fidelity_profile") not in FIDELITY_PROFILES:
                raise ManifestError(
                    f"{label}: fidelity_profile must be calibrated or discovery"
                )

        if has_class_budgets or "content_class" in case:
            if case.get("content_class") not in CONTENT_CLASSES:
                raise ManifestError(f"{label}: content_class must be one of {', '.join(CONTENT_CLASSES)}")

        pinned = f"{arxiv_id}{version}"
        _validate_arxiv_url(case.get("source_url"), pinned, "e-print", label)
        for field in ("source_sha256",):
            digest = case.get(field)
            if not isinstance(digest, str) or not SHA256.fullmatch(digest):
                raise ManifestError(f"{label}: {field} must be lowercase SHA-256")
        if purpose == "renderer_benchmark":
            max_page_count_delta = case.get("max_page_count_delta")
            if (
                not isinstance(max_page_count_delta, int)
                or isinstance(max_page_count_delta, bool)
                or max_page_count_delta < 0
            ):
                raise ManifestError(f"{label}: max_page_count_delta must be non-negative")
            for field in (
                "min_text_token_coverage",
                "min_page_ink_iou",
                "min_mean_page_ink_iou",
            ):
                value = case.get(field)
                if (
                    not isinstance(value, (int, float))
                    or isinstance(value, bool)
                    or not 0 <= value <= 1
                ):
                    raise ManifestError(f"{label}: {field} must be between 0 and 1")
            continue

        if purpose == "holdout":
            _validate_holdout_case(case, cases[0], label)
        _validate_arxiv_url(case.get("pdf_url"), pinned, "pdf", label)
        for field in ("pdf_sha256",):
            digest = case.get(field)
            if not isinstance(digest, str) or not SHA256.fullmatch(digest):
                raise ManifestError(f"{label}: {field} must be lowercase SHA-256")
        for field in ("min_oracle_tokens", "min_internal_tokens", "max_page_count_delta"):
            value = case.get(field)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ManifestError(f"{label}: {field} must be a non-negative integer")
        for field in ("min_common_token_ratio", "min_first_page_ink_ratio"):
            value = case.get(field)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value <= 1:
                raise ManifestError(f"{label}: {field} must be between 0 and 1")
        expected_render_mode = case.get("expected_render_mode")
        if expected_render_mode is not None and expected_render_mode not in RENDER_MODES:
            raise ManifestError(f"{label}: unexpected expected_render_mode")
        for field in OPTIONAL_FIDELITY_THRESHOLDS:
            value = case.get(field)
            if value is not None and (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not 0 <= value <= 1
            ):
                raise ManifestError(f"{label}: {field} must be between 0 and 1")
        allowed_findings = case.get("allowed_findings", [])
        if not isinstance(allowed_findings, list) or any(
            not isinstance(finding, str) or finding not in FINDINGS for finding in allowed_findings
        ):
            raise ManifestError(f"{label}: allowed_findings contains an unknown finding")
        fingerprints = case.get("allowed_build_failure_diagnostics", [])
        if not isinstance(fingerprints, list) or any(
            not isinstance(fingerprint, str) or not fingerprint for fingerprint in fingerprints
        ):
            raise ManifestError(
                f"{label}: allowed_build_failure_diagnostics must contain non-empty strings"
            )
        if "build_failed" in allowed_findings and not fingerprints:
            raise ManifestError(f"{label}: allowed build failures require a diagnostic fingerprint")

    if required_field_counts is not None:
        exact_case_count = coverage_contract["exact_case_count"]
        if len(cases) != exact_case_count:
            raise ManifestError(
                f"coverage_contract requires exactly {exact_case_count} cases, got {len(cases)}"
            )
        if actual_field_counts != required_field_counts:
            raise ManifestError(
                "coverage_contract field counts do not match cases: "
                f"expected {required_field_counts}, got {actual_field_counts}"
            )


def case_budget(payload: dict[str, object], case: dict[str, object]) -> dict[str, object]:
    """Return the budget of the paper's class. A threshold of the paper can only be stricter."""
    budgets = payload.get("content_class_budgets")
    if budgets is None:
        return {}
    assert isinstance(budgets, dict)
    budget = budgets[case["content_class"]]
    return {
        field: max(value, case.get(field) or 0) if field in CLASS_BUDGET_RATIOS else value
        for field, value in budget.items()
    }


def select_cases(payload: dict[str, object], tier: str, selected_ids: set[str]) -> list[dict[str, object]]:
    if tier not in TIERS:
        raise ManifestError(f"unknown tier: {tier}")
    cases = payload["cases"]
    assert isinstance(cases, list)
    selected = [
        case
        for case in cases
        if isinstance(case, dict)
        and (tier == "full" or case["ci_tier"] == "smoke")
        and (not selected_ids or case["arxiv_id"] in selected_ids)
    ]
    if not selected:
        raise ManifestError("selection contains no cases")
    missing = selected_ids - {str(case["arxiv_id"]) for case in selected}
    if missing:
        raise ManifestError(f"unknown or tier-excluded cases: {', '.join(sorted(missing))}")
    return selected


def select_shard(
    cases: list[dict[str, object]], shard_index: int, shard_count: int
) -> list[dict[str, object]]:
    if (
        not isinstance(shard_count, int)
        or isinstance(shard_count, bool)
        or shard_count <= 0
    ):
        raise ManifestError("shard_count must be a positive integer")
    if (
        not isinstance(shard_index, int)
        or isinstance(shard_index, bool)
        or not 0 <= shard_index < shard_count
    ):
        raise ManifestError("shard_index must be between zero and shard_count - 1")
    selected = [case for index, case in enumerate(cases) if index % shard_count == shard_index]
    if not selected:
        raise ManifestError("shard contains no cases")
    return selected


def _validate_class_budgets(budgets: object, purpose: object) -> None:
    if purpose == "renderer_benchmark":
        raise ManifestError("content_class_budgets are not valid for renderer benchmarks")
    if not isinstance(budgets, dict) or set(budgets) != set(CONTENT_CLASSES):
        raise ManifestError(f"content_class_budgets must cover exactly {', '.join(CONTENT_CLASSES)}")
    for name, budget in budgets.items():
        label = f"content_class_budgets.{name}"
        if not isinstance(budget, dict) or set(budget) != {*CLASS_BUDGET_RATIOS, *CLASS_BUDGET_COUNTS}:
            raise ManifestError(f"{label} must set every class budget")
        for field in CLASS_BUDGET_RATIOS:
            value = budget[field]
            if type(value) not in (int, float) or not 0 < value <= 1:
                raise ManifestError(f"{label}.{field} must be greater than 0 and at most 1")
        for field in CLASS_BUDGET_COUNTS:
            if type(budget[field]) is not int or budget[field] < 0:
                raise ManifestError(f"{label}.{field} must be a non-negative integer")


def _validate_arxiv_url(value: object, pinned: str, endpoint: str, label: str) -> None:
    if not isinstance(value, str):
        raise ManifestError(f"{label}: {endpoint} URL must be a string")
    parsed = urlparse(value)
    if parsed.scheme != "https" or parsed.hostname not in {"arxiv.org", "export.arxiv.org"}:
        raise ManifestError(f"{label}: {endpoint} URL must use the official arXiv HTTPS host")
    expected = f"/{endpoint}/{pinned}"
    if parsed.path.rstrip("/") != expected:
        raise ManifestError(f"{label}: {endpoint} URL must pin {pinned}")
    if parsed.params or parsed.query or parsed.fragment:
        raise ManifestError(f"{label}: {endpoint} URL must not contain parameters")


def _validate_holdout_case(case: dict[str, object], first: dict[str, object], label: str) -> None:
    """A floor or a reviewed finding for one paper means that somebody looked at it."""
    if case.get("fidelity_profile") != "discovery":
        raise ManifestError(f"{label}: a holdout paper must stay a discovery case")
    tuned = {
        *OPTIONAL_FIDELITY_THRESHOLDS,
        "expected_render_mode",
        "allowed_findings",
        "allowed_build_failure_diagnostics",
    }
    shared = (
        "min_oracle_tokens", "min_internal_tokens", "max_page_count_delta",
        "min_common_token_ratio", "min_first_page_ink_ratio",
    )
    if tuned & set(case) or any(case.get(field) != first.get(field) for field in shared):
        raise ManifestError(f"{label}: a holdout paper cannot have its own gates")
