#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import signal
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from manifest import FINDINGS, case_budget, read_manifest, select_cases, select_shard
from oracle_details import METHOD as ORACLE_DETAILS, first_page_raster, text_regions
from page_alignment import METHOD
from page_checks import METHOD as PAGE_CHECKS, page_check_findings, page_check_metrics
from pdf_diff import CITATION_METHOD, compare_pdfs, evaluate_pdf_comparison


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = ROOT / "corpus" / "famous-arxiv-non-cc0.json"
DEFAULT_CORPUS = Path.home() / ".cache" / "latexd-tests" / "corpus"
DEFAULT_REPORTS = ROOT / "artifacts"
MAX_PRINTED_LOG_BYTES = 1024 * 1024
DEFAULT_RASTER_DPI = 36
FIDELITY_THRESHOLD_FIELDS = (
    "min_pdflatex_unique_token_coverage",
    "min_latexd_unique_token_coverage",
    "min_unique_token_jaccard",
    "min_page_ink_iou",
    "min_mean_page_ink_iou",
)
REVISION = re.compile("[0-9a-f]{40}")


def checkout_revision(root: Path, supplied: str | None) -> str | None:
    """Record a clean Git checkout or a caller-identified archive, never a branch name."""
    if supplied is not None and not REVISION.fullmatch(supplied):
        raise ValueError("revision must be a full lowercase Git commit SHA")
    if not (root / ".git").exists() or shutil.which("git") is None:
        return supplied
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True
    )
    if head.returncode != 0:
        return None
    revision = head.stdout.strip()
    if supplied is not None and supplied != revision:
        raise ValueError("supplied revision does not match the checkout")
    status = subprocess.run(
        ["git", "--no-optional-locks", "status", "--porcelain"],
        cwd=root, capture_output=True, text=True,
    )
    if status.returncode or status.stdout or not REVISION.fullmatch(revision):
        return None
    return revision


def manifest_digest(payload: dict[str, object]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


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
                    "field",
                    "primary_category",
                    "content_class",
                    "fidelity_profile",
                    "license",
                    "oracle_page_count",
                    "internal_page_count",
                    "page_count_delta",
                    "page_count_within_tolerance",
                    "oracle_token_count",
                    "internal_token_count",
                    "common_unique_token_ratio",
                    "normalized_common_unique_token_ratio",
                    "render_mode",
                    "expected_render_mode",
                    "first_page_raster",
                    "text_regions",
                    "pdf_comparison",
                    "metric_findings",
                    "unexpected_findings",
                )
            }
        )
    output.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "run": report.get("run"),
                "strict": report.get("strict"),
                "shard_index": report.get("shard_index"),
                "shard_count": report.get("shard_count"),
                "cases": summary_cases,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def classify_render_mode(document_ir_path: Path) -> str:
    payload = json.loads(document_ir_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Document IR root must be an object")
    blocks = payload.get("blocks")
    if not isinstance(blocks, list):
        raise ValueError("Document IR blocks must be an array")
    block_kinds: list[str] = []
    for index, block in enumerate(blocks):
        if not isinstance(block, dict) or not isinstance(block.get("kind"), str):
            raise ValueError(f"Document IR block {index} must have a string kind")
        block_kinds.append(str(block["kind"]))
    included_pdf_pages = sum(kind == "included_pdf_page" for kind in block_kinds)
    if included_pdf_pages == 0:
        return "semantic_layout"
    if included_pdf_pages == len(block_kinds):
        return "included_pdf_passthrough"
    return "mixed"


def evaluate_case_fidelity(
    case: dict[str, object], case_report: dict[str, object], *, raster_dpi: int,
    budget: dict[str, object] | None = None,
) -> dict[str, object]:
    artifact_paths: dict[str, Path] = {}
    for field in ("internal_pdf", "oracle_pdf", "internal_document_ir"):
        value = case_report.get(field)
        if not isinstance(value, str) or not value:
            raise ValueError(f"successful render report is missing {field}")
        path = Path(value)
        if not path.is_file():
            raise ValueError(f"successful render report {field} does not exist")
        artifact_paths[field] = path

    render_mode = classify_render_mode(artifact_paths["internal_document_ir"])
    comparison = compare_pdfs(
        artifact_paths["internal_pdf"], artifact_paths["oracle_pdf"],
        raster_dpi=raster_dpi, page_alignment=True, page_checks=True, citation_numbers=True,
    )
    thresholds = {
        field: case[field] for field in FIDELITY_THRESHOLD_FIELDS if field in case
    }
    comparison_findings = evaluate_pdf_comparison(comparison, thresholds)
    if budget:
        comparison_findings += page_check_findings(page_check_metrics(comparison), budget)
        comparison["class_budget"] = budget
    comparison["thresholds"] = thresholds
    comparison["findings"] = comparison_findings

    result = dict(case_report)
    result["render_mode"] = render_mode
    result["pdf_comparison"] = comparison
    findings = [str(finding) for finding in result.get("metric_findings", [])]
    for finding in comparison_findings:
        if finding not in findings:
            findings.append(finding)
    expected_render_mode = case.get("expected_render_mode")
    if expected_render_mode is not None:
        result["expected_render_mode"] = expected_render_mode
        if render_mode != expected_render_mode and "render_mode_mismatch" not in findings:
            findings.append("render_mode_mismatch")
    result["metric_findings"] = findings
    return result


def read_oracle_case(path: Path, case: dict[str, object]) -> dict[str, object]:
    if path.is_symlink() or not path.is_file():
        raise ValueError("no fresh oracle report")
    payload = json.loads(path.read_text(encoding="utf-8"))
    cases = payload.get("cases") if isinstance(payload, dict) else None
    if not isinstance(cases, list) or len(cases) != 1 or not isinstance(cases[0], dict):
        raise ValueError("oracle report must contain exactly one case object")
    report = cases[0]
    for key in ("arxiv_id", "version"):
        if report.get(key) != case[key]:
            raise ValueError(f"oracle report does not match the selected {key}")
    findings = report.get("metric_findings")
    if not isinstance(findings, list) or any(
        not isinstance(item, str) or item not in FINDINGS for item in findings
    ):
        raise ValueError("oracle metric_findings must be an array of recognized findings")
    diagnostics = report.get("internal_diagnostics", [])
    if not isinstance(diagnostics, list) or any(not isinstance(item, str) for item in diagnostics):
        raise ValueError("oracle internal_diagnostics must be an array of strings")
    for field in ("internal_page_count", "oracle_page_count", "internal_token_count",
                  "oracle_token_count", "page_count_delta"):
        if report.get(field) is not None and type(report[field]) is not int:
            raise ValueError(f"oracle {field} must be an integer")
    for field in ("common_unique_token_ratio", "normalized_common_unique_token_ratio"):
        value = report.get(field)
        if value is not None and (type(value) not in (int, float) or not 0 <= value <= 1):
            raise ValueError(f"invalid oracle {field}")
    if report.get("page_count_within_tolerance") is not None and type(report["page_count_within_tolerance"]) is not bool:
        raise ValueError("invalid oracle page_count_within_tolerance")
    first_page_raster(report)
    text_regions(report)
    return report


def unexpected_findings(case: dict[str, object], report: dict[str, object]) -> set[str]:
    actual = set(report.get("metric_findings", []))
    allowed = set(case.get("allowed_findings", []))
    allowed.discard("process_failed")
    unexpected = actual - allowed
    if "build_failed" in actual and "build_failed" in allowed:
        diagnostics = "\n".join(str(item) for item in report.get("internal_diagnostics", []))
        fingerprints = case.get("allowed_build_failure_diagnostics", [])
        if not isinstance(fingerprints, list) or not any(
            str(fingerprint) in diagnostics for fingerprint in fingerprints
        ):
            unexpected.add("build_failure_fingerprint_changed")
    return unexpected


def stop_case(process: subprocess.Popen[bytes]) -> int:
    """Stop this case's Cargo process and its test children after a timeout."""
    if process.poll() is not None:
        return process.returncode
    if sys.platform == "win32":
        # Cargo starts the actual oracle as a child. Killing Cargo alone leaks it.
        tool = Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"
        try:
            subprocess.run(
                [str(tool), "/PID", str(process.pid), "/T", "/F"],
                check=True,
                timeout=10,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass  # Exited between poll and killpg.
    return process.wait()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run latexd against the external paper corpus.")
    parser.add_argument("--latexd", type=Path, required=True)
    parser.add_argument("--latexd-revision", help="full latexd commit SHA for a Git archive")
    parser.add_argument("--suite-revision", help="full suite commit SHA for a Git archive")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    parser.add_argument("--report-dir", type=Path, default=DEFAULT_REPORTS)
    parser.add_argument("--tier", choices=("smoke", "full"), default="smoke")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--shard-index", type=int, default=0)
    parser.add_argument("--shard-count", type=int, default=1)
    parser.add_argument("--no-fetch", action="store_true")
    parser.add_argument("--case-timeout", type=int, default=300)
    parser.add_argument("--memory-limit-mib", type=int, default=3072)
    parser.add_argument(
        "--raster-dpi",
        type=int,
        default=DEFAULT_RASTER_DPI,
        help=f"all-page fidelity raster DPI (default: {DEFAULT_RASTER_DPI})",
    )
    parser.add_argument("--report-only", action="store_true")
    args = parser.parse_args()
    if args.case_timeout <= 0 or args.memory_limit_mib <= 0:
        parser.error("--case-timeout and --memory-limit-mib must be positive")
    if args.raster_dpi <= 0:
        parser.error("--raster-dpi must be positive")

    latexd = args.latexd.resolve()
    if not (latexd / "Cargo.toml").is_file():
        raise SystemExit(f"latexd checkout not found: {latexd}")
    for program in ("pdftotext", "pdfinfo", "pdftoppm", "pdftohtml"):
        if shutil.which(program) is None:
            raise SystemExit(f"required Poppler program is missing: {program}")

    payload = read_manifest(args.manifest)
    selected = select_cases(payload, args.tier, set(args.case))
    selected = select_shard(selected, args.shard_index, args.shard_count)
    run = {
        "latexd_revision": checkout_revision(latexd, args.latexd_revision),
        "suite_revision": checkout_revision(ROOT, args.suite_revision),
        "manifest_sha256": manifest_digest(payload),
        "tier": args.tier,
        "case_timeout_seconds": args.case_timeout,
        "memory_limit_mib": args.memory_limit_mib if sys.platform != "win32" else None,
        "raster_dpi": args.raster_dpi,
        "page_alignment": METHOD,
        "page_checks": PAGE_CHECKS,
        "citation_numbers": CITATION_METHOD,
        "oracle_details": ORACLE_DETAILS,
    }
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
            "--shard-index",
            str(args.shard_index),
            "--shard-count",
            str(args.shard_count),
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
        environment = os.environ.copy()
        environment.update(
            {
                "LATEXD_ARXIV_ORACLE_CORPUS": str(args.corpus.resolve()),
                "LATEXD_ARXIV_ORACLE_MANIFEST": str(case_manifest.resolve()),
                "LATEXD_ARXIV_ORACLE_REPORT_DIR": str(case_dir.resolve()),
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
        # Cargo can succeed when --exact matches zero tests. Only accept a report
        # written into this invocation's empty directory, never a prior report.json.
        with (
            tempfile.TemporaryDirectory(prefix=".oracle-", dir=case_dir) as staging,
            log_path.open("wb") as log,
        ):
            report_path = Path(staging) / "candidate.json"
            environment["LATEXD_ARXIV_ORACLE_REPORT_FILE"] = (
                f"{report_path.parent.name}/{report_path.name}"
            )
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
                return_code = stop_case(process)
                synthetic_finding = "timed_out"
            if return_code == 0 and synthetic_finding is None:
                try:
                    case_report = read_oracle_case(report_path, case)
                    report_path.replace(case_dir / "report.json")
                except (OSError, ValueError, RecursionError) as error:
                    print(f"{arxiv_id} oracle report rejected: {error}")
                    synthetic_finding = "process_failed"
        with log_path.open("rb") as log:
            if log_path.stat().st_size > MAX_PRINTED_LOG_BYTES:
                log.seek(-MAX_PRINTED_LOG_BYTES, os.SEEK_END)
            process_log = log.read().decode("utf-8", errors="replace")
        if process_log:
            print(process_log, end="" if process_log.endswith("\n") else "\n")
        if synthetic_finding is None and return_code != 0:
            synthetic_finding = (
                "resource_exhausted" if "memory allocation of" in process_log else "process_failed"
            )
        if synthetic_finding is not None:
            case_report = {
                "arxiv_id": arxiv_id,
                "version": case["version"],
                "title": case["title"],
                "license": case["license"],
                "metric_findings": [synthetic_finding],
                "internal_diagnostics": [],
            }
        else:
            # Only comparison data computed by the harness may enter summary.json,
            # including when a failed render skipped the PDF comparison.
            for key in ("pdf_comparison", "render_mode", "expected_render_mode"):
                case_report.pop(key, None)
            if "build_failed" not in case_report["metric_findings"]:
                try:
                    case_report = evaluate_case_fidelity(
                        case, case_report, raster_dpi=args.raster_dpi,
                        budget=case_budget(payload, case),
                    )
                except (OSError, RuntimeError, ValueError) as error:
                    print(f"{arxiv_id} fidelity evaluation failed: {error}")
                    findings = [
                        str(finding) for finding in case_report.get("metric_findings", [])
                    ]
                    if "fidelity_evaluation_failed" not in findings:
                        findings.append("fidelity_evaluation_failed")
                    case_report["metric_findings"] = findings
                else:
                    text = case_report["pdf_comparison"]["text"]
                    raster = case_report["pdf_comparison"]["all_pages_raster"]
                    print(
                        f"{arxiv_id} fidelity: mode={case_report['render_mode']} "
                        f"recall={text['pdflatex_unique_token_coverage']:.3f} "
                        f"precision={text['latexd_unique_token_coverage']:.3f} "
                        f"jaccard={text['unique_token_jaccard']:.3f} "
                        f"mean_ink_iou={raster['mean_ink_iou']:.3f} "
                        f"min_ink_iou={raster['min_ink_iou']:.3f}"
                    )
        for field in ("title", "license", "field", "primary_category", "content_class", "fidelity_profile"):
            case_report[field] = case.get(field)
        case_report["first_page_raster"] = first_page_raster(case_report)
        case_report["text_regions"] = text_regions(case_report)
        unexpected = unexpected_findings(case, case_report)
        case_report["unexpected_findings"] = sorted(unexpected)
        reports.append(case_report)
        if unexpected:
            failures.append(f"{arxiv_id}: {', '.join(sorted(unexpected))}")

    # A long sweep may outlive the checkout it started from. A local dirty
    # run remains useful on its own, but cannot identify a reproducible shard.
    for key, root in (("latexd_revision", latexd), ("suite_revision", ROOT)):
        if run[key] is not None and (root / ".git").exists() and checkout_revision(root, None) != run[key]:
            run[key] = None
    report = {
        "run": run,
        "strict": False,
        "shard_index": args.shard_index,
        "shard_count": args.shard_count,
        "cases": reports,
    }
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
