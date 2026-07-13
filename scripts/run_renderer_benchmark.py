#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from manifest import read_manifest, select_cases
from pdf_diff import REQUIRED_PDF_TOOLS, compare_pdfs, evaluate_pdf_comparison


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = ROOT / "corpus" / "render-benchmarks-cc0.json"
DEFAULT_CORPUS = Path.home() / ".cache" / "latexd-tests" / "benchmark-corpus"
DEFAULT_REPORTS = ROOT / "benchmark-artifacts"
RENDERERS = ("latexd", "pdflatex")


def sample_statistics(samples_ms: list[float]) -> dict[str, object]:
    if not samples_ms:
        raise ValueError("at least one timing sample is required")
    return {
        "samples_ms": [round(sample, 3) for sample in samples_ms],
        "mean_ms": round(statistics.fmean(samples_ms), 3),
        "median_ms": round(statistics.median(samples_ms), 3),
        "min_ms": round(min(samples_ms), 3),
        "max_ms": round(max(samples_ms), 3),
        "stddev_ms": round(statistics.pstdev(samples_ms), 3),
    }


def render_markdown(report: dict[str, object]) -> str:
    methodology = report["methodology"]
    assert isinstance(methodology, dict)
    lines = [
        "# Renderer benchmark",
        "",
        f"Status: **{report['status']}**",
        "",
        (
            f"Each renderer ran {methodology['iterations']} measured fresh-project samples "
            f"after {methodology['warmups']} warmup sample(s). Rust compilation and source "
            "copying were excluded from timing."
        ),
        "",
        (
            "| Paper | Status | latexd mean | pdflatex mean | latexd speedup | "
            "Page delta | Text coverage | Mean ink IoU | Min ink IoU | Samples |"
        ),
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    cases = report["cases"]
    assert isinstance(cases, list)
    for case in cases:
        assert isinstance(case, dict)
        title = str(case["title"]).replace("|", "\\|")
        if "renderers" not in case or "pdf_comparison" not in case:
            lines.append(
                f"| {title} | failed | n/a | n/a | n/a | n/a | n/a | n/a | n/a | 0 |"
            )
            continue
        renderers = case["renderers"]
        comparison = case["pdf_comparison"]
        assert isinstance(renderers, dict) and isinstance(comparison, dict)
        latexd = renderers["latexd"]
        pdflatex = renderers["pdflatex"]
        assert isinstance(latexd, dict) and isinstance(pdflatex, dict)
        page_count = comparison["page_count"]
        text = comparison["text"]
        raster = comparison["all_pages_raster"]
        assert isinstance(page_count, dict) and isinstance(text, dict) and isinstance(raster, dict)
        lines.append(
            f"| {title} | {case['status']} | {latexd['mean_ms']:.3f} ms | "
            f"{pdflatex['mean_ms']:.3f} ms | {case['latexd_speedup_vs_pdflatex']:.3f}x | "
            f"{page_count['absolute_delta']} | "
            f"{text['pdflatex_unique_token_coverage']:.3f} | "
            f"{raster['mean_ink_iou']:.3f} | {raster['min_ink_iou']:.3f} | "
            f"{len(latexd['samples_ms'])} |"
        )
    suite = report["suite"]
    assert isinstance(suite, dict)
    if suite.get("latexd_speedup_vs_pdflatex") is not None:
        lines.extend(
            [
                "",
                (
                    "Suite result: latexd was "
                    f"**{suite['latexd_speedup_vs_pdflatex']:.3f}x** the speed of pdflatex "
                    "for the summed per-paper means."
                ),
            ]
        )
    lines.extend(
        [
            "",
            "PDF comparison uses an additional untimed render after all measured samples. "
            "Only numeric page, text, and raster metrics are retained.",
            "",
            "This is a runtime regression signal, not a claim of equivalent rendering fidelity. "
            "Hosted-runner results are noisy; compare trends across runs rather than one value.",
            "",
        ]
    )
    return "\n".join(lines)


def write_benchmark_reports(report: dict[str, object], report_dir: Path) -> None:
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "summary.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    (report_dir / "summary.md").write_text(render_markdown(report), encoding="utf-8")


def run_cold_renderer(
    renderer: str,
    binary: Path,
    source_root: Path,
    toplevel: str,
    case_id: str,
    timeout_seconds: int,
    copy_pdf_to: Path | None = None,
) -> tuple[float, int]:
    if renderer not in RENDERERS:
        raise ValueError(f"unknown renderer: {renderer}")
    with tempfile.TemporaryDirectory(prefix=f"latexd-benchmark-{case_id}-{renderer}-") as temporary:
        temporary_root = Path(temporary)
        project_root = temporary_root / "project"
        output_dir = temporary_root / "output"
        shutil.copytree(source_root, project_root)
        output_dir.mkdir()
        if renderer == "latexd":
            command = [
                str(binary),
                "render-ir",
                "--root",
                str(project_root),
                "--input",
                toplevel,
                "--output-dir",
                str(output_dir),
            ]
            pdf_path = output_dir / "display-list.pdf"
        else:
            command = [
                str(binary),
                "-interaction=nonstopmode",
                "-halt-on-error",
                "-file-line-error",
                "-no-shell-escape",
                "-output-directory",
                str(output_dir),
                toplevel,
            ]
            pdf_path = output_dir / f"{Path(toplevel).stem}.pdf"
        environment = os.environ.copy()
        environment.update({"LC_ALL": "C.UTF-8", "TZ": "UTC"})
        log_path = temporary_root / "renderer.log"
        started = time.perf_counter_ns()
        try:
            with log_path.open("wb") as log:
                process = subprocess.run(
                    command,
                    cwd=project_root,
                    env=environment,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    timeout=timeout_seconds,
                    check=False,
                )
        except subprocess.TimeoutExpired as error:
            raise RuntimeError(
                f"{renderer} timed out for {case_id} after {timeout_seconds}s"
            ) from error
        elapsed_ms = (time.perf_counter_ns() - started) / 1_000_000
        if process.returncode != 0:
            log_tail = log_path.read_bytes()[-4096:].decode("utf-8", errors="replace")
            print(f"{renderer} failure log tail for {case_id}:\n{log_tail}", file=sys.stderr)
            raise RuntimeError(f"{renderer} exited with status {process.returncode} for {case_id}")
        if not pdf_path.is_file() or pdf_path.stat().st_size == 0:
            raise RuntimeError(f"{renderer} did not produce a PDF for {case_id}")
        if not pdf_path.read_bytes()[:5].startswith(b"%PDF-"):
            raise RuntimeError(f"{renderer} produced an invalid PDF for {case_id}")
        if copy_pdf_to is not None:
            copy_pdf_to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(pdf_path, copy_pdf_to)
        return elapsed_ms, pdf_path.stat().st_size


def warm_renderer(
    renderer: str,
    binary: Path,
    source_root: Path,
    toplevel: str,
    case_id: str,
    timeout_seconds: int,
) -> None:
    run_cold_renderer(renderer, binary, source_root, toplevel, case_id, timeout_seconds)


def measure_renderer(
    renderer: str,
    binary: Path,
    source_root: Path,
    toplevel: str,
    case_id: str,
    timeout_seconds: int,
) -> tuple[float, int]:
    return run_cold_renderer(renderer, binary, source_root, toplevel, case_id, timeout_seconds)


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare latexd and pdflatex render times.")
    parser.add_argument("--latexd", type=Path, required=True)
    parser.add_argument("--latexd-bin", type=Path)
    parser.add_argument("--latex-bin", default="pdflatex")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    parser.add_argument("--report-dir", type=Path, default=DEFAULT_REPORTS)
    parser.add_argument("--tier", choices=("smoke", "full"), default="smoke")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--iterations", type=int, default=5)
    parser.add_argument("--warmups", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--no-fetch", action="store_true")
    args = parser.parse_args()

    if args.iterations < 1:
        raise SystemExit("--iterations must be at least 1")
    if args.warmups < 0:
        raise SystemExit("--warmups must be non-negative")
    if args.timeout < 1:
        raise SystemExit("--timeout must be at least 1")
    latexd_checkout = args.latexd.resolve()
    if not (latexd_checkout / "Cargo.toml").is_file():
        raise SystemExit(f"latexd checkout not found: {latexd_checkout}")
    for program in REQUIRED_PDF_TOOLS:
        if shutil.which(program) is None:
            raise SystemExit(f"required PDF comparison program is missing: {program}")

    payload = read_manifest(args.manifest)
    if payload.get("purpose") != "renderer_benchmark":
        raise SystemExit("benchmark manifest purpose must be renderer_benchmark")
    selected = select_cases(payload, args.tier, set(args.case))
    if not args.no_fetch:
        fetch_command = [
            sys.executable,
            str(ROOT / "scripts" / "fetch_corpus.py"),
            "--manifest",
            str(args.manifest),
            "--output",
            str(args.corpus),
            "--tier",
            args.tier,
            "--source-only",
        ]
        for arxiv_id in args.case:
            fetch_command.extend(("--case", arxiv_id))
        subprocess.run(fetch_command, check=True)

    if args.latexd_bin is None:
        subprocess.run(
            ["cargo", "build", "--locked", "--release", "-p", "latexd"],
            cwd=latexd_checkout,
            check=True,
        )
        latexd_binary = latexd_checkout / "target" / "release" / "latexd"
    else:
        latexd_binary = args.latexd_bin.resolve()
    latex_resolved = shutil.which(args.latex_bin)
    latex_binary = (
        Path(latex_resolved).absolute() if latex_resolved else Path(args.latex_bin).absolute()
    )
    for name, binary in (("latexd", latexd_binary), ("pdflatex", latex_binary)):
        if not binary.is_file() or not os.access(binary, os.X_OK):
            raise SystemExit(f"{name} executable not found: {binary}")

    renderer_versions: dict[str, str] = {}
    for name, binary in (("latexd", latexd_binary), ("pdflatex", latex_binary)):
        version = subprocess.run(
            [str(binary), "--version"], capture_output=True, text=True, check=True
        ).stdout.splitlines()
        renderer_versions[name] = version[0] if version else "unknown"
    commit_process = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=latexd_checkout,
        capture_output=True,
        text=True,
        check=False,
    )
    latexd_commit = commit_process.stdout.strip() if commit_process.returncode == 0 else "unknown"
    cpu_model = platform.processor() or "unknown"
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.is_file():
        for line in cpuinfo.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("model name") and ":" in line:
                cpu_model = line.split(":", 1)[1].strip()
                break

    case_reports: list[dict[str, object]] = []
    failures: list[str] = []
    binaries = {"latexd": latexd_binary, "pdflatex": latex_binary}
    for case_index, case in enumerate(selected):
        case_id = str(case["arxiv_id"])
        source_root = args.corpus / "sources" / case_id
        toplevel = str(case["toplevel"])
        case_report: dict[str, object] = {
            "arxiv_id": case_id,
            "version": case["version"],
            "title": case["title"],
            "license": case["license"],
            "status": "passed",
        }
        try:
            if not (source_root / toplevel).is_file():
                raise RuntimeError(f"benchmark source is missing for {case_id}")
            for warmup_index in range(args.warmups):
                order = (
                    RENDERERS
                    if (case_index + warmup_index) % 2 == 0
                    else tuple(reversed(RENDERERS))
                )
                for renderer in order:
                    print(f"warming {renderer} for {case_id}", flush=True)
                    warm_renderer(
                        renderer,
                        binaries[renderer],
                        source_root,
                        toplevel,
                        case_id,
                        args.timeout,
                    )
            samples: dict[str, list[float]] = {renderer: [] for renderer in RENDERERS}
            pdf_sizes: dict[str, int] = {}
            for iteration in range(args.iterations):
                order = (
                    RENDERERS
                    if (case_index + iteration) % 2 == 0
                    else tuple(reversed(RENDERERS))
                )
                for renderer in order:
                    elapsed_ms, pdf_size = measure_renderer(
                        renderer,
                        binaries[renderer],
                        source_root,
                        toplevel,
                        case_id,
                        args.timeout,
                    )
                    samples[renderer].append(elapsed_ms)
                    pdf_sizes[renderer] = pdf_size
                    print(
                        f"{case_id} iteration {iteration + 1}/{args.iterations} "
                        f"{renderer}: {elapsed_ms:.3f} ms",
                        flush=True,
                    )
            renderer_reports = {
                renderer: {
                    **sample_statistics(samples[renderer]),
                    "output_pdf_bytes": pdf_sizes[renderer],
                }
                for renderer in RENDERERS
            }
            latexd_mean = float(renderer_reports["latexd"]["mean_ms"])
            pdflatex_mean = float(renderer_reports["pdflatex"]["mean_ms"])
            case_report["renderers"] = renderer_reports
            case_report["latexd_speedup_vs_pdflatex"] = round(pdflatex_mean / latexd_mean, 6)
            with tempfile.TemporaryDirectory(
                prefix=f"latexd-benchmark-comparison-{case_id}-"
            ) as comparison_temporary:
                comparison_root = Path(comparison_temporary)
                comparison_pdfs: dict[str, Path] = {}
                for renderer in RENDERERS:
                    destination = comparison_root / f"{renderer}.pdf"
                    print(f"capturing untimed {renderer} PDF for {case_id}", flush=True)
                    run_cold_renderer(
                        renderer,
                        binaries[renderer],
                        source_root,
                        toplevel,
                        case_id,
                        args.timeout,
                        destination,
                    )
                    comparison_pdfs[renderer] = destination
                comparison = compare_pdfs(
                    comparison_pdfs["latexd"], comparison_pdfs["pdflatex"]
                )
            thresholds = {
                "max_page_count_delta": case["max_page_count_delta"],
                "min_text_token_coverage": case["min_text_token_coverage"],
                "min_page_ink_iou": case["min_page_ink_iou"],
                "min_mean_page_ink_iou": case["min_mean_page_ink_iou"],
            }
            findings = evaluate_pdf_comparison(comparison, thresholds)
            comparison["thresholds"] = thresholds
            comparison["findings"] = findings
            comparison["passed"] = not findings
            case_report["pdf_comparison"] = comparison
            print(
                f"{case_id} PDF comparison: pages={comparison['page_count']['absolute_delta']} "
                f"text={comparison['text']['pdflatex_unique_token_coverage']:.3f} "
                f"mean_ink_iou={comparison['all_pages_raster']['mean_ink_iou']:.3f} "
                f"min_ink_iou={comparison['all_pages_raster']['min_ink_iou']:.3f}",
                flush=True,
            )
            if findings:
                case_report["status"] = "failed"
                case_report["failure"] = "pdf_comparison_failed"
                failures.append(f"{case_id}: {', '.join(findings)}")
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            case_report["status"] = "failed"
            case_report["failure"] = type(error).__name__
            failures.append(f"{case_id}: {error}")
        case_reports.append(case_report)

    passed_cases = [case for case in case_reports if case["status"] == "passed"]
    suite_speedup: float | None = None
    if passed_cases:
        latexd_total = sum(float(case["renderers"]["latexd"]["mean_ms"]) for case in passed_cases)
        pdflatex_total = sum(
            float(case["renderers"]["pdflatex"]["mean_ms"]) for case in passed_cases
        )
        suite_speedup = round(pdflatex_total / latexd_total, 6)
    report: dict[str, object] = {
        "schema_version": 1,
        "status": "failed" if failures else "passed",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "latexd_commit": latexd_commit,
        "renderers": renderer_versions,
        "machine": {
            "platform": platform.platform(),
            "cpu_model": cpu_model,
            "cpu_count": os.cpu_count(),
            "github_runner_os": os.environ.get("RUNNER_OS"),
        },
        "methodology": {
            "iterations": args.iterations,
            "warmups": args.warmups,
            "project_state": "fresh_copy_per_sample",
            "latex_passes_per_sample": 1,
            "timing_excludes": [
                "latexd_release_build",
                "source_download",
                "source_copy",
                "pdf_comparison",
            ],
            "speed_gate": False,
            "correctness_gate": True,
            "pdf_comparison": "additional_untimed_fresh_render",
        },
        "suite": {
            "passed_cases": len(passed_cases),
            "total_cases": len(case_reports),
            "latexd_speedup_vs_pdflatex": suite_speedup,
        },
        "cases": case_reports,
    }
    write_benchmark_reports(report, args.report_dir)
    print(render_markdown(report))
    if failures:
        raise SystemExit("renderer benchmark failures:\n" + "\n".join(f"- {item}" for item in failures))


if __name__ == "__main__":
    main()
