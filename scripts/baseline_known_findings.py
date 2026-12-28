#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from manifest import read_manifest, validate_manifest


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = ROOT / "corpus" / "famous-arxiv-non-cc0.json"
NON_BASELINEABLE_FINDINGS = {
    "build_failure_fingerprint_changed",
    "fidelity_evaluation_failed",
    "process_failed",
}


def load_report_cases(report_root: Path) -> tuple[dict[str, dict[str, object]], dict[str, list[str]]]:
    summary_cases: dict[str, dict[str, object]] = {}
    for summary_path in sorted(report_root.rglob("summary.json")):
        payload = json.loads(summary_path.read_text(encoding="utf-8"))
        cases = payload.get("cases")
        if not isinstance(cases, list):
            raise ValueError(f"{summary_path}: cases must be an array")
        for case in cases:
            if not isinstance(case, dict) or not isinstance(case.get("arxiv_id"), str):
                raise ValueError(f"{summary_path}: invalid case entry")
            arxiv_id = case["arxiv_id"]
            if arxiv_id in summary_cases:
                raise ValueError(f"duplicate summary for {arxiv_id}")
            summary_cases[arxiv_id] = case

    diagnostics: dict[str, list[str]] = {}
    for report_path in sorted(report_root.rglob("report.json")):
        payload = json.loads(report_path.read_text(encoding="utf-8"))
        cases = payload.get("cases")
        if not isinstance(cases, list):
            continue
        for case in cases:
            if not isinstance(case, dict) or "build_failed" not in case.get(
                "metric_findings", []
            ):
                continue
            arxiv_id = case.get("arxiv_id")
            raw_diagnostics = case.get("internal_diagnostics")
            if not isinstance(arxiv_id, str) or not isinstance(raw_diagnostics, list):
                raise ValueError(f"{report_path}: invalid build failure report")
            current = summary_cases.get(arxiv_id)
            if current is None or "build_failed" not in current.get("metric_findings", []):
                continue
            entries = [
                str(item).strip()[:160]
                for item in raw_diagnostics
                if str(item).strip()
            ]
            if not entries:
                raise ValueError(f"{report_path}: build failure has no diagnostic fingerprint")
            diagnostics[arxiv_id] = entries

    if not summary_cases:
        raise ValueError(f"no summary.json files found below {report_root}")
    return summary_cases, diagnostics


def choose_fingerprints(diagnostics: dict[str, list[str]]) -> dict[str, str]:
    candidates = {
        arxiv_id: [stable_diagnostic_fingerprint(entry) for entry in entries]
        for arxiv_id, entries in diagnostics.items()
    }
    frequency = Counter(entry for entries in candidates.values() for entry in set(entries))
    return {
        arxiv_id: min(
            entries,
            key=lambda entry: (frequency[entry], -len(entry), entry),
        )
        for arxiv_id, entries in candidates.items()
    }


def stable_diagnostic_fingerprint(diagnostic: str) -> str:
    if diagnostic.startswith("TeX expansion resource limit exceeded"):
        return "TeX expansion resource limit exceeded"
    project_marker = "/project/"
    if project_marker in diagnostic:
        return diagnostic.split(project_marker, 1)[1]
    return diagnostic


def apply_known_findings(
    payload: dict[str, object],
    reports: dict[str, dict[str, object]],
    diagnostics: dict[str, list[str]],
) -> dict[str, int]:
    cases = payload["cases"]
    assert isinstance(cases, list)
    expected_ids = {str(case["arxiv_id"]) for case in cases}
    report_ids = set(reports)
    if expected_ids != report_ids:
        missing = sorted(expected_ids - report_ids)
        extra = sorted(report_ids - expected_ids)
        raise ValueError(f"report set does not match manifest; missing={missing}, extra={extra}")

    fingerprints = choose_fingerprints(diagnostics)
    baseline_counts: Counter[str] = Counter()
    clean_cases = 0
    for case in cases:
        assert isinstance(case, dict)
        arxiv_id = str(case["arxiv_id"])
        findings = reports[arxiv_id].get("metric_findings", [])
        if not isinstance(findings, list) or any(not isinstance(item, str) for item in findings):
            raise ValueError(f"{arxiv_id}: metric_findings must be an array of strings")
        unsupported = set(findings) & NON_BASELINEABLE_FINDINGS
        if unsupported:
            raise ValueError(f"{arxiv_id}: refusing to baseline {sorted(unsupported)}")
        if not findings:
            clean_cases += 1
        unreviewed = set(findings) - set(case.get("allowed_findings", []))
        if case.get("fidelity_profile") == "calibrated" and unreviewed:
            raise ValueError(f"{arxiv_id}: calibrated case has findings {sorted(unreviewed)}")
        if case.get("fidelity_profile") == "calibrated":
            continue

        case.pop("allowed_findings", None)
        case.pop("allowed_build_failure_diagnostics", None)
        if not findings:
            continue

        unique_findings = sorted(set(findings))
        case["allowed_findings"] = unique_findings
        baseline_counts.update(unique_findings)
        if "build_failed" in unique_findings:
            fingerprint = fingerprints.get(arxiv_id)
            if fingerprint is None:
                raise ValueError(f"{arxiv_id}: missing build failure diagnostic report")
            case["allowed_build_failure_diagnostics"] = [fingerprint]

    validate_manifest(payload)
    return {
        "cases": len(cases),
        "clean_cases": clean_cases,
        **{f"allowed_{finding}": count for finding, count in sorted(baseline_counts.items())},
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Update discovery-case known findings from a complete sharded suite run."
    )
    parser.add_argument("report_root", type=Path)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()

    payload = read_manifest(args.manifest)
    reports, diagnostics = load_report_cases(args.report_root)
    statistics = apply_known_findings(payload, reports, diagnostics)
    print(json.dumps(statistics, indent=2, sort_keys=True))
    if args.write:
        args.manifest.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    else:
        print("dry run; pass --write to update the manifest")


if __name__ == "__main__":
    main()
