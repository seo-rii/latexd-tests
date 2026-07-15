from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse


ARXIV_LICENSE = "https://arxiv.org/licenses/nonexclusive-distrib/1.0/"
CC0_LICENSE = "http://creativecommons.org/publicdomain/zero/1.0/"
ARXIV_ID = re.compile(r"^[0-9]{4}\.[0-9]{4,5}$")
VERSION = re.compile(r"^v[1-9][0-9]*$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
TIERS = {"smoke", "full"}
PURPOSES = {"compatibility_oracle", "renderer_benchmark"}
RENDER_MODES = {"semantic_layout", "included_pdf_passthrough", "mixed"}
OPTIONAL_FIDELITY_THRESHOLDS = (
    "min_pdflatex_unique_token_coverage",
    "min_latexd_unique_token_coverage",
    "min_unique_token_jaccard",
    "min_page_ink_iou",
    "min_mean_page_ink_iou",
)
LICENSE_RIGHTS = {
    ARXIV_LICENSE: "arxiv_nonexclusive_distribution",
    CC0_LICENSE: "cc0_1_0",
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
        raise ManifestError("purpose must be compatibility_oracle or renderer_benchmark")
    if purpose == "renderer_benchmark":
        if payload.get("latex_engine") != "pdflatex":
            raise ManifestError("renderer benchmark latex_engine must be pdflatex")
        if payload.get("measurement") != "cold_single_pass":
            raise ManifestError("renderer benchmark measurement must be cold_single_pass")
    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ManifestError("cases must be a non-empty array")

    seen: set[tuple[str, str]] = set()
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
