from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath


ROOT = Path(__file__).resolve().parents[1]
CASE_ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
TIERS = {"smoke", "full"}
THRESHOLD_FIELDS = (
    "min_pdflatex_unique_token_coverage",
    "min_latexd_unique_token_coverage",
    "min_unique_token_jaccard",
    "min_page_ink_iou",
    "min_mean_page_ink_iou",
)
LAYER_FIELDS = (
    "expected_event_kinds",
    "expected_ir_block_kinds",
    "expected_draw_ops",
    "forbidden_event_kinds",
    "forbidden_ir_block_kinds",
)


class ComponentManifestError(ValueError):
    pass


def owned_source(root: Path, case_id: str, value: object) -> PurePosixPath:
    source = PurePosixPath(value) if isinstance(value, str) else None
    if (
        source is None
        or source.parent != PurePosixPath("fixtures/components")
        or source.suffix != ".tex"
        or "\\" in source.name
    ):
        raise ComponentManifestError(
            f"{case_id}: source must be a safe fixtures/components/*.tex path"
        )
    path = root / source
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 16 * 1024:
        raise ComponentManifestError(f"{case_id}: missing or unsafe fixture: {source}")
    if b"SPDX-License-Identifier: MIT" not in path.read_bytes()[:512]:
        raise ComponentManifestError(f"{case_id}: source is missing the MIT SPDX header")
    return source


def validate_navigation(case: dict, available: set[str]) -> None:
    breaks = case.get("expected_page_breaks", [])
    if not isinstance(breaks, list) or any(
        kind not in ("new_page", "clear_page", "clear_double_page") for kind in breaks
    ):
        raise ComponentManifestError(f"{case['id']}: invalid expected_page_breaks")
    anchors = case.get("expected_source_anchors", [])
    if not isinstance(anchors, list):
        raise ComponentManifestError(f"{case['id']}: expected_source_anchors must be a list")
    labels: set[str] = set()
    for anchor in anchors:
        if (
            not isinstance(anchor, dict)
            or set(anchor) != {"page", "file", "text", "label"}
            or type(anchor["page"]) is not int
            or anchor["page"] < 1
            or any(not isinstance(anchor[k], str) or not anchor[k] for k in ("file", "text", "label"))
            or anchor["file"] not in available
            or anchor["label"] in labels
        ):
            raise ComponentManifestError(f"{case['id']}: invalid source anchor: {anchor}")
        labels.add(anchor["label"])


def read_component_manifest(
    path: Path, *, repository_root: Path = ROOT
) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    validate_component_manifest(payload, repository_root=repository_root)
    return payload


def validate_component_manifest(
    payload: object, *, repository_root: Path = ROOT
) -> None:
    if not isinstance(payload, dict):
        raise ComponentManifestError("manifest root must be an object")
    if payload.get("schema_version") != 1:
        raise ComponentManifestError("schema_version must be 1")
    if payload.get("suite_license") != "MIT":
        raise ComponentManifestError("suite_license must be MIT")
    if payload.get("fixture_policy") != "vendored_mit_sources":
        raise ComponentManifestError("fixture_policy must be vendored_mit_sources")
    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ComponentManifestError("cases must be a non-empty array")

    seen_ids: set[str] = set()
    seen_sources: set[str] = set()
    for index, case in enumerate(cases):
        if not isinstance(case, dict):
            raise ComponentManifestError(f"case {index} must be an object")
        case_id = case.get("id")
        if not isinstance(case_id, str) or not CASE_ID.fullmatch(case_id):
            raise ComponentManifestError(f"case {index}: invalid id")
        if case_id in seen_ids:
            raise ComponentManifestError(f"duplicate case id: {case_id}")
        seen_ids.add(case_id)

        for field in ("title", "category", "source"):
            if not isinstance(case.get(field), str) or not case[field].strip():
                raise ComponentManifestError(f"{case_id}: {field} must be non-empty")
        source = owned_source(repository_root, case_id, case["source"])
        source_text = source.as_posix()
        if source_text in seen_sources:
            raise ComponentManifestError(f"duplicate component source: {source_text}")
        seen_sources.add(source_text)
        inputs = case.get("inputs", [])
        if not isinstance(inputs, list):
            raise ComponentManifestError(f"{case_id}: inputs must be a list")
        available = {"main.tex"}
        for value in inputs:
            companion = owned_source(repository_root, case_id, value)
            if companion == source or companion.name in available:
                raise ComponentManifestError(f"{case_id}: duplicate input: {companion}")
            available.add(companion.name)
        validate_navigation(case, available)

        if case.get("ci_tier") not in TIERS:
            raise ComponentManifestError(f"{case_id}: ci_tier must be smoke or full")
        max_page_count_delta = case.get("max_page_count_delta")
        if (
            not isinstance(max_page_count_delta, int)
            or isinstance(max_page_count_delta, bool)
            or max_page_count_delta < 0
        ):
            raise ComponentManifestError(
                f"{case_id}: max_page_count_delta must be non-negative"
            )
        for field in THRESHOLD_FIELDS:
            value = case.get(field)
            if (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not 0 <= value <= 1
            ):
                raise ComponentManifestError(f"{case_id}: {field} must be between 0 and 1")
        for field in LAYER_FIELDS:
            values = case.get(field, [])
            if not isinstance(values, list) or any(
                not isinstance(value, str) or not value for value in values
            ):
                raise ComponentManifestError(
                    f"{case_id}: {field} must contain non-empty strings"
                )
        if not case.get("expected_event_kinds"):
            raise ComponentManifestError(f"{case_id}: expected_event_kinds must not be empty")
        if not case.get("expected_ir_block_kinds"):
            raise ComponentManifestError(
                f"{case_id}: expected_ir_block_kinds must not be empty"
            )
        if not case.get("expected_draw_ops"):
            raise ComponentManifestError(f"{case_id}: expected_draw_ops must not be empty")


def select_component_cases(
    payload: dict[str, object], tier: str, selected_ids: set[str]
) -> list[dict[str, object]]:
    if tier not in TIERS:
        raise ComponentManifestError(f"unknown tier: {tier}")
    cases = payload["cases"]
    assert isinstance(cases, list)
    selected = [
        case
        for case in cases
        if isinstance(case, dict)
        and (tier == "full" or case["ci_tier"] == "smoke")
        and (not selected_ids or case["id"] in selected_ids)
    ]
    if not selected:
        raise ComponentManifestError("selection contains no cases")
    missing = selected_ids - {str(case["id"]) for case in selected}
    if missing:
        raise ComponentManifestError(
            f"unknown or tier-excluded cases: {', '.join(sorted(missing))}"
        )
    return selected
