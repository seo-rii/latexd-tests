#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import signal
import shutil
import subprocess
import sys
from pathlib import Path

from manifest import read_manifest, select_cases


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = ROOT / "corpus" / "famous-arxiv-non-cc0.json"
DEFAULT_CORPUS = Path.home() / ".cache" / "latexd-tests" / "corpus"
DEFAULT_REPORTS = ROOT / "artifacts"
MAX_PRINTED_LOG_BYTES = 1024 * 1024


def write_summary(report: dict[str, object], output: Path) -> None:
    cases = report.get("cases")
    if not isinstance(cases, list):
        raise ValueError("latexd report does not contain cases")
    summary_cases = []
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("latexd report case is not an object")
        summary_cases.append(
            {
                key: case.get(key)
                for key in (
                    "arxiv_id",
                    "version",
                    "title",
                    "license",
                    "oracle_page_count",
                    "internal_page_count",
                    "page_count_delta",
                    "page_count_within_tolerance",
                    "oracle_token_count",
                    "internal_token_count",
                    "common_unique_token_ratio",
                    "normalized_common_unique_token_ratio",
                    "metric_findings",
                )
            }
        )
    output.write_text(
        json.dumps({"schema_version": 1, "strict": report.get("strict"), "cases": summary_cases}, indent=2)
        + "\n",
        encoding="utf-8",
    )


def unexpected_findings(case: dict[str, object], report: dict[str, object]) -> set[str]:
    actual = set(report.get("metric_findings", []))
    allowed = set(case.get("allowed_findings", []))
    unexpected = actual - allowed
    if "build_failed" in actual and "build_failed" in allowed:
        diagnostics = "\n".join(str(item) for item in report.get("internal_diagnostics", []))
        fingerprints = case.get("allowed_build_failure_diagnostics", [])
        if not isinstance(fingerprints, list) or not any(
            str(fingerprint) in diagnostics for fingerprint in fingerprints
        ):
            unexpected.add("build_failure_fingerprint_changed")
    return unexpected


def main() -> None:
    parser = argparse.ArgumentParser(description="Run latexd against the external paper corpus.")
    parser.add_argument("--latexd", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    parser.add_argument("--report-dir", type=Path, default=DEFAULT_REPORTS)
    parser.add_argument("--tier", choices=("smoke", "full"), default="smoke")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--no-fetch", action="store_true")
    parser.add_argument("--case-timeout", type=int, default=120)
    parser.add_argument("--memory-limit-mib", type=int, default=3072)
    parser.add_argument("--report-only", action="store_true")
    args = parser.parse_args()

    latexd = args.latexd.resolve()
    if not (latexd / "Cargo.toml").is_file():
        raise SystemExit(f"latexd checkout not found: {latexd}")
    for program in ("pdftotext", "pdfinfo", "pdftoppm"):
        if shutil.which(program) is None:
            raise SystemExit(f"required Poppler program is missing: {program}")

    payload = read_manifest(args.manifest)
    selected = select_cases(payload, args.tier, set(args.case))
    args.report_dir.mkdir(parents=True, exist_ok=True)
    if not args.no_fetch:
        command = [
            sys.executable,
            str(ROOT / "scripts" / "fetch_corpus.py"),
            "--manifest",
            str(args.manifest),
            "--output",
            str(args.corpus),
            "--tier",
            args.tier,
        ]
        for arxiv_id in args.case:
            command.extend(("--case", arxiv_id))
        subprocess.run(command, check=True)

    subprocess.run(
        [
            "cargo",
            "test",
            "--locked",
            "--manifest-path",
            str(latexd / "Cargo.toml"),
            "-p",
            "latexd",
            "--test",
            "arxiv_oracle",
            "--no-run",
        ],
        cwd=latexd,
        check=True,
    )

    reports: list[dict[str, object]] = []
    failures: list[str] = []
    for case in selected:
        arxiv_id = str(case["arxiv_id"])
        case_dir = args.report_dir / "raw" / arxiv_id
        case_dir.mkdir(parents=True, exist_ok=True)
        case_manifest = case_dir / "manifest.json"
        case_manifest.write_text(
            json.dumps({**payload, "cases": [case]}, indent=2) + "\n", encoding="utf-8"
        )
        report_name = "report.json"
        environment = os.environ.copy()
        environment.update(
            {
                "LATEXD_ARXIV_ORACLE_CORPUS": str(args.corpus.resolve()),
                "LATEXD_ARXIV_ORACLE_MANIFEST": str(case_manifest.resolve()),
                "LATEXD_ARXIV_ORACLE_REPORT_DIR": str(case_dir.resolve()),
                "LATEXD_ARXIV_ORACLE_REPORT_FILE": report_name,
            }
        )
        environment.pop("LATEXD_ARXIV_ORACLE_STRICT", None)
        command = [
            "cargo",
            "test",
            "--manifest-path",
            str(latexd / "Cargo.toml"),
            "-p",
            "latexd",
            "--test",
            "arxiv_oracle",
            "arxiv_cc0_local_corpus_compares_internal_pdf_text_to_official_pdf",
            "--",
            "--ignored",
            "--exact",
            "--nocapture",
        ]

        def limit_resources() -> None:
            import resource

            limit = args.memory_limit_mib * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))

        print(f"running isolated oracle case {arxiv_id}", flush=True)
        log_path = case_dir / "process.log"
        synthetic_finding: str | None = None
        with log_path.open("wb") as log:
            process = subprocess.Popen(
                command,
                cwd=latexd,
                env=environment,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                preexec_fn=limit_resources if sys.platform != "win32" else None,
            )
            try:
                return_code = process.wait(timeout=args.case_timeout)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
                return_code = -signal.SIGKILL
                synthetic_finding = "timed_out"
        with log_path.open("rb") as log:
            if log_path.stat().st_size > MAX_PRINTED_LOG_BYTES:
                log.seek(-MAX_PRINTED_LOG_BYTES, os.SEEK_END)
            process_log = log.read().decode("utf-8", errors="replace")
        if process_log:
            print(process_log, end="" if process_log.endswith("\n") else "\n")
        if synthetic_finding is None and return_code != 0 and "memory allocation of" in process_log:
            synthetic_finding = "resource_exhausted"
        report_path = case_dir / report_name
        if synthetic_finding is not None:
            case_report: dict[str, object] = {
                "arxiv_id": arxiv_id,
                "version": case["version"],
                "title": case["title"],
                "license": case["license"],
                "metric_findings": [synthetic_finding],
                "internal_diagnostics": [],
            }
        elif return_code != 0 or not report_path.is_file():
            case_report = {
                "arxiv_id": arxiv_id,
                "version": case["version"],
                "title": case["title"],
                "license": case["license"],
                "metric_findings": ["process_failed"],
                "internal_diagnostics": [],
            }
        else:
            raw_report = json.loads(report_path.read_text(encoding="utf-8"))
            report_cases = raw_report.get("cases")
            if not isinstance(report_cases, list) or len(report_cases) != 1:
                raise SystemExit(f"oracle report for {arxiv_id} must contain exactly one case")
            case_report = report_cases[0]
        reports.append(case_report)
        unexpected = unexpected_findings(case, case_report)
        if unexpected:
            failures.append(f"{arxiv_id}: {', '.join(sorted(unexpected))}")

    report = {"strict": False, "cases": reports}
    summary = args.report_dir / "summary.json"
    write_summary(report, summary)
    print(f"wrote metrics-only summary to {summary}")
    if failures:
        message = "unexpected corpus findings:\n" + "\n".join(f"- {failure}" for failure in failures)
        if args.report_only:
            print(message)
        else:
            raise SystemExit(message)


if __name__ == "__main__":
    main()
