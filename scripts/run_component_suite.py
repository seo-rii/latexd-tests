#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from component_manifest import (
    ROOT,
    THRESHOLD_FIELDS,
    read_component_manifest,
    select_component_cases,
)
from pdf_diff import REQUIRED_PDF_TOOLS, compare_pdfs, evaluate_pdf_comparison, run_pdf_tool


DEFAULT_MANIFEST = ROOT / "fixtures" / "components" / "manifest.json"
DEFAULT_REPORTS = ROOT / "component-artifacts"
# pdfinfo rounds XYZ coordinates to whole points. Allow for f32 subtraction
# when flipping the display list's vertical axis at a half-point boundary.
DESTINATION_TOLERANCE_PT = 0.501


def source_anchors(
    pages: list[dict], sources: dict[str, bytes], *, destination_points: list[dict] | None = None
) -> list[dict]:
    """Collect navigable display operations using only declared fixture bytes."""
    anchors = []
    for number, page in enumerate(pages, 1):
        for op in page["ops"]:
            if not isinstance(op, dict):
                continue
            if op.get("kind") == "text_run":
                value, point, field = op.get("text"), op.get("origin"), "text"
            elif op.get("kind") == "named_destination":
                value, point, field = op.get("name"), op.get("point"), "label"
            else:
                continue
            if not isinstance(value, str) or not value.strip() or not isinstance(point, dict):
                continue
            if not all(
                type(point.get(axis)) in (float, int)
                and 0 <= point[axis] <= page[dimension]
                for axis, dimension in (("x", "width_pt"), ("y", "height_pt"))
            ):
                continue
            primary = op.get("source", {}).get("primary", {})
            if primary.get("kind") != "file":
                continue
            name = primary.get("path")
            start, end = primary.get("start_utf8"), primary.get("end_utf8")
            span = {"path": name, "start_utf8": start, "end_utf8": end}
            if (
                name in sources
                and type(start) is int
                and type(end) is int
                and 0 <= start < end <= len(sources[name])
                and sources[name][start:end] == value.encode("utf-8")
                and span in page.get("source_spans", [])
            ):
                anchor = {"page": number, "file": name, field: value}
                anchors.append(anchor)
                if field == "label" and destination_points is not None:
                    destination_points.append(
                        {**anchor, "pdf_x": point["x"], "pdf_y": page["height_pt"] - point["y"]}
                    )
    return anchors


def observed_render_layers(
    output_dir: Path, *, sources: dict[str, bytes] | None = None
) -> dict[str, list]:
    events_payload = json.loads((output_dir / "events.json").read_text(encoding="utf-8"))
    document_ir = json.loads((output_dir / "document-ir.json").read_text(encoding="utf-8"))
    display_lists = json.loads(
        (output_dir / "page-display-list.json").read_text(encoding="utf-8")
    )
    events = events_payload.get("events")
    blocks = document_ir.get("blocks")
    if not isinstance(events, list):
        raise ValueError("events.json does not contain an events array")
    if not isinstance(blocks, list):
        raise ValueError("document-ir.json does not contain a blocks array")
    if not isinstance(display_lists, list):
        raise ValueError("page-display-list.json root is not an array")

    event_kinds = {
        str(event["event"]["kind"])
        for event in events
        if isinstance(event, dict)
        and isinstance(event.get("event"), dict)
        and isinstance(event["event"].get("kind"), str)
    }
    block_kinds = {
        str(block["kind"])
        for block in blocks
        if isinstance(block, dict) and isinstance(block.get("kind"), str)
    }
    draw_ops: set[str] = set()
    for page in display_lists:
        if not isinstance(page, dict) or not isinstance(page.get("ops"), list):
            raise ValueError("page display list does not contain an ops array")
        for op in page["ops"]:
            if isinstance(op, dict) and isinstance(op.get("kind"), str):
                draw_ops.add(str(op["kind"]))
            elif isinstance(op, str):
                draw_ops.add(op)
    observed = {
        "event_kinds": sorted(event_kinds),
        "ir_block_kinds": sorted(block_kinds),
        "draw_ops": sorted(draw_ops),
    }
    if sources is not None:
        observed["page_ids"] = [page.get("page_id") for page in display_lists]
        observed["event_page_breaks"] = [
            event["event"].get("break_kind") for event in events
            if event["event"]["kind"] == "page_break"
        ]
        observed["ir_page_breaks"] = [
            block.get("break_kind") for block in blocks if block["kind"] == "page_break"
        ]
        observed["destination_points"] = []
        observed["source_anchors"] = source_anchors(
            display_lists, sources, destination_points=observed["destination_points"]
        )
    return observed


def evaluate_render_layers(
    case: dict[str, object], observed: dict[str, list]
) -> list[str]:
    findings: list[str] = []
    contracts = (
        ("expected_event_kinds", "event_kinds", "missing_event_kind"),
        ("expected_ir_block_kinds", "ir_block_kinds", "missing_ir_block_kind"),
        ("expected_draw_ops", "draw_ops", "missing_draw_op"),
    )
    for expected_field, observed_field, finding in contracts:
        expected = {str(value) for value in case.get(expected_field, [])}
        actual = set(observed[observed_field])
        findings.extend(f"{finding}:{kind}" for kind in sorted(expected - actual))
    forbidden_contracts = (
        ("forbidden_event_kinds", "event_kinds", "forbidden_event_kind"),
        ("forbidden_ir_block_kinds", "ir_block_kinds", "forbidden_ir_block_kind"),
    )
    for forbidden_field, observed_field, finding in forbidden_contracts:
        forbidden = {str(value) for value in case.get(forbidden_field, [])}
        actual = set(observed[observed_field])
        findings.extend(f"{finding}:{kind}" for kind in sorted(forbidden & actual))
    if "expected_page_breaks" in case:
        for layer in ("event_page_breaks", "ir_page_breaks"):
            if observed[layer] != case["expected_page_breaks"]:
                findings.append(f"{layer}_mismatch")
    if "page_ids" in observed:
        ids = observed["page_ids"]
        if (
            not ids
            or any(not isinstance(key, str) or not key.strip() for key in ids)
            or len(set(ids)) != len(ids)
        ):
            findings.append("invalid_display_page_ids")
    for anchor in case.get("expected_source_anchors", []):
        for field in ("text", "label"):
            expected = {"page": anchor["page"], "file": anchor["file"], field: anchor[field]}
            if observed["source_anchors"].count(expected) != 1:
                findings.append(
                    f"source_anchor_mismatch:{anchor['file']}:{anchor['page']}:{anchor[field]}"
                )
    return findings


def matches_pdf_destination(spec: str, point: dict) -> bool:
    fields = spec.split()
    if len(fields) != 4 or fields[0] != "XYZ":
        return False
    try:
        x, y = float(fields[1]), float(fields[2])
    except ValueError:
        return False
    return (
        x >= 0 and y >= 0
        and abs(x - point["pdf_x"]) <= DESTINATION_TOLERANCE_PT
        and abs(y - point["pdf_y"]) <= DESTINATION_TOLERANCE_PT
    )


def evaluate_pdf_navigation(
    case: dict, observed: dict, latexd_pdf: Path, pdflatex_pdf: Path, latexd_pages: int
) -> list[str]:
    """Verify the declared pages and compare exported XYZ positions to display points."""
    findings = []
    if len(observed["page_ids"]) != latexd_pages:
        findings.append("display_pdf_page_count_mismatch")
    anchors = case.get("expected_source_anchors", [])
    if not anchors:
        return findings

    # pdfinfo prints one destination per line, e.g. 2 [ XYZ 75 623 null ] "sec:south".
    destinations: dict[str, list[tuple[int, str]]] = {}
    listing = run_pdf_tool(["pdfinfo", "-dests", str(latexd_pdf)]).decode("utf-8")
    for line in listing.splitlines():
        match = re.fullmatch(r'\s*(\d+)\s+\[([^\]]+)\]\s+"(.+)"\s*', line)
        if match:
            destinations.setdefault(match[3], []).append((int(match[1]), match[2].strip()))
    for anchor in anchors:
        page, label = anchor["page"], anchor["label"]
        targets = destinations.get(label, [])
        if len(targets) != 1 or targets[0][0] != page:
            findings.append(f"pdf_destination_mismatch:{page}:{label}")
            continue
        points = [
            point for point in observed["destination_points"]
            if point["label"] == label and point["page"] == page and point["file"] == anchor["file"]
        ]
        if len(points) != 1:
            findings.append(f"display_destination_point_mismatch:{page}:{label}")
            continue
        spec = targets[0][1]
        point = points[0]
        if not matches_pdf_destination(spec, point):
            findings.append(
                f"pdf_destination_xyz_mismatch:{page}:{label}:"
                f"expected=({point['pdf_x']:.3f},{point['pdf_y']:.3f}):actual=[{spec}]"
            )

    # Global token overlap cannot detect headings exchanged between pages.
    for renderer, pdf in (("latexd", latexd_pdf), ("pdflatex", pdflatex_pdf)):
        text = run_pdf_tool(["pdftotext", "-enc", "UTF-8", str(pdf), "-"]).decode("utf-8")
        pages = [" ".join(part.split()) for part in text.split("\f")]
        for anchor in anchors:
            page, heading = anchor["page"], anchor["text"]
            phrase = re.escape(" ".join(heading.split()))
            if page > len(pages) or not re.search(rf"(?<!\w){phrase}(?!\w)", pages[page - 1]):
                findings.append(f"pdf_heading_mismatch:{renderer}:{page}:{heading}")
    return findings


def run_logged(
    command: list[str], *, cwd: Path, log_path: Path, timeout: int, append: bool = False
) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    environment = os.environ.copy()
    environment.update({"LC_ALL": "C.UTF-8", "TZ": "UTC"})
    mode = "ab" if append else "wb"
    with log_path.open(mode) as log:
        if append:
            log.write(("\n$ " + " ".join(command) + "\n").encode("utf-8"))
        process = subprocess.run(
            command,
            cwd=cwd,
            env=environment,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            check=False,
        )
    if process.returncode != 0:
        detail = log_path.read_bytes()[-4096:].decode("utf-8", errors="replace")
        raise RuntimeError(
            f"{Path(command[0]).name} exited with status {process.returncode}:\n{detail}"
        )


def render_component_case(
    case: dict[str, object],
    *,
    latexd_binary: Path,
    pdflatex_binary: Path,
    report_dir: Path,
    raster_dpi: int,
    pdflatex_passes: int,
    timeout: int,
) -> dict[str, object]:
    case_id = str(case["id"])
    case_dir = report_dir / "cases" / case_id
    if case_dir.exists():
        shutil.rmtree(case_dir)
    case_dir.mkdir(parents=True)
    source = ROOT / str(case["source"])
    shutil.copyfile(source, case_dir / "source.tex")
    sources = {"main.tex": source.read_bytes()}
    for value in case.get("inputs", []):
        companion = ROOT / value
        sources[companion.name] = companion.read_bytes()
        (case_dir / "inputs").mkdir(exist_ok=True)
        (case_dir / "inputs" / companion.name).write_bytes(sources[companion.name])

    with tempfile.TemporaryDirectory(prefix=f"latexd-component-{case_id}-") as temporary:
        project_root = Path(temporary) / "project"
        project_root.mkdir()
        for name, contents in sources.items():
            (project_root / name).write_bytes(contents)
        latexd_output = case_dir / "latexd"
        pdflatex_output = case_dir / "pdflatex"
        latexd_output.mkdir()
        pdflatex_output.mkdir()

        run_logged(
            [
                str(latexd_binary),
                "render-ir",
                "--root",
                str(project_root),
                "--input",
                "main.tex",
                "--output-dir",
                str(latexd_output),
            ],
            cwd=project_root,
            log_path=case_dir / "latexd.log",
            timeout=timeout,
        )
        pdflatex_command = [
            str(pdflatex_binary),
            "-interaction=nonstopmode",
            "-halt-on-error",
            "-file-line-error",
            "-no-shell-escape",
            "-output-directory",
            str(pdflatex_output),
            "main.tex",
        ]
        for pass_index in range(pdflatex_passes):
            run_logged(
                pdflatex_command,
                cwd=project_root,
                log_path=case_dir / "pdflatex.log",
                timeout=timeout,
                append=pass_index > 0,
            )

    latexd_pdf = case_dir / "latexd" / "display-list.pdf"
    pdflatex_pdf = case_dir / "pdflatex" / "main.pdf"
    if not latexd_pdf.is_file() or not pdflatex_pdf.is_file():
        raise RuntimeError("renderer did not produce the expected PDF artifact")
    navigation = "expected_page_breaks" in case or "expected_source_anchors" in case
    observed = observed_render_layers(
        case_dir / "latexd", sources=sources if navigation else None
    )
    comparison = compare_pdfs(
        latexd_pdf,
        pdflatex_pdf,
        raster_dpi=raster_dpi,
        artifact_dir=case_dir / "raster",
    )
    thresholds = {
        "max_page_count_delta": case["max_page_count_delta"],
        **{field: case[field] for field in THRESHOLD_FIELDS},
    }
    findings = evaluate_render_layers(case, observed)
    if navigation:
        page_count = comparison["page_count"]
        assert isinstance(page_count, dict)
        findings.extend(
            evaluate_pdf_navigation(
                case, observed, latexd_pdf, pdflatex_pdf, page_count["latexd"]
            )
        )
    findings.extend(evaluate_pdf_comparison(comparison, thresholds))
    comparison["thresholds"] = thresholds
    comparison["findings"] = findings
    report = {
        "id": case_id,
        "title": case["title"],
        "category": case["category"],
        "status": "passed" if not findings else "failed",
        "observed_layers": observed,
        "pdf_comparison": comparison,
        "findings": findings,
        "artifacts": {
            "source": "source.tex",
            "inputs": [f"inputs/{name}" for name in sources if name != "main.tex"],
            "events": "latexd/events.json",
            "document_ir": "latexd/document-ir.json",
            "page_display_list": "latexd/page-display-list.json",
            "latexd_pdf": "latexd/display-list.pdf",
            "pdflatex_pdf": "pdflatex/main.pdf",
            "raster_dir": "raster",
        },
    }
    (case_dir / "report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    return report


def render_markdown(report: dict[str, object]) -> str:
    lines = [
        "# Component PDF diff",
        "",
        f"Status: **{report['status']}**",
        "",
        (
            "| Component | Category | Status | Pages | Text recall | Text precision | "
            "Jaccard | Mean ink IoU | Min ink IoU |"
        ),
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    cases = report["cases"]
    assert isinstance(cases, list)
    for case in cases:
        assert isinstance(case, dict)
        comparison = case.get("pdf_comparison")
        if not isinstance(comparison, dict):
            lines.append(
                f"| {case['title']} | {case['category']} | failed | n/a | n/a | n/a | n/a | n/a | n/a |"
            )
            continue
        page_count = comparison["page_count"]
        text = comparison["text"]
        raster = comparison["all_pages_raster"]
        assert isinstance(page_count, dict)
        assert isinstance(text, dict)
        assert isinstance(raster, dict)
        lines.append(
            f"| {case['title']} | {case['category']} | {case['status']} | "
            f"{page_count['latexd']}/{page_count['pdflatex']} | "
            f"{text['pdflatex_unique_token_coverage']:.3f} | "
            f"{text['latexd_unique_token_coverage']:.3f} | "
            f"{text['unique_token_jaccard']:.3f} | "
            f"{raster['mean_ink_iou']:.3f} | {raster['min_ink_iou']:.3f} |"
        )
    lines.extend(
        [
            "",
            "Diff colors: black is shared ink, blue is latexd-only ink, and red is pdflatex-only ink.",
            "Each case artifact also contains render events, Document IR, PageDisplayList, both PDFs, and logs.",
            "",
        ]
    )
    return "\n".join(lines)


def resolve_latexd_binary(latexd: Path, explicit_binary: Path | None) -> Path:
    if explicit_binary is not None:
        binary = explicit_binary.resolve()
    else:
        subprocess.run(
            ["cargo", "build", "--locked", "--release", "-p", "latexd"],
            cwd=latexd,
            check=True,
        )
        binary = latexd / "target" / "release" / "latexd"
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise SystemExit(f"latexd executable not found: {binary}")
    return binary


def resolve_named_executable(command: str) -> Path:
    resolved = shutil.which(command)
    if resolved is None:
        raise SystemExit(f"executable not found: {command}")
    # TeX selects its format from argv[0], so retain names such as `pdflatex`
    # instead of resolving their symlink to the generic `pdftex` binary.
    return Path(resolved).absolute()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compare owned LaTeX component fixtures with pdflatex."
    )
    parser.add_argument("--latexd", type=Path, required=True)
    parser.add_argument("--latexd-bin", type=Path)
    parser.add_argument("--latex-bin", default="pdflatex")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--report-dir", type=Path, default=DEFAULT_REPORTS)
    parser.add_argument("--tier", choices=("smoke", "full"), default="smoke")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--raster-dpi", type=int, default=72)
    parser.add_argument("--pdflatex-passes", type=int, default=2)
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args()
    if args.raster_dpi <= 0:
        parser.error("--raster-dpi must be positive")
    if args.pdflatex_passes <= 0:
        parser.error("--pdflatex-passes must be positive")
    if args.timeout <= 0:
        parser.error("--timeout must be positive")

    latexd_checkout = args.latexd.resolve()
    if not (latexd_checkout / "Cargo.toml").is_file():
        raise SystemExit(f"latexd checkout not found: {latexd_checkout}")
    for program in REQUIRED_PDF_TOOLS:
        if shutil.which(program) is None:
            raise SystemExit(f"required PDF comparison program is missing: {program}")
    pdflatex_binary = resolve_named_executable(args.latex_bin)
    latexd_binary = resolve_latexd_binary(latexd_checkout, args.latexd_bin)

    payload = read_component_manifest(args.manifest)
    selected = select_component_cases(payload, args.tier, set(args.case))
    args.report_dir.mkdir(parents=True, exist_ok=True)
    reports: list[dict[str, object]] = []
    failures: list[str] = []
    for case in selected:
        case_id = str(case["id"])
        print(f"running component diff {case_id}", flush=True)
        try:
            case_report = render_component_case(
                case,
                latexd_binary=latexd_binary,
                pdflatex_binary=pdflatex_binary,
                report_dir=args.report_dir,
                raster_dpi=args.raster_dpi,
                pdflatex_passes=args.pdflatex_passes,
                timeout=args.timeout,
            )
            findings = case_report["findings"]
            assert isinstance(findings, list)
            if findings:
                failures.append(f"{case_id}: {', '.join(str(item) for item in findings)}")
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            case_report = {
                "id": case_id,
                "title": case["title"],
                "category": case["category"],
                "status": "failed",
                "failure": str(error),
            }
            failures.append(f"{case_id}: {error}")
        reports.append(case_report)

    summary: dict[str, object] = {
        "schema_version": 1,
        "status": "failed" if failures else "passed",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "latexd_commit": subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=latexd_checkout,
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip(),
        "suite": {
            "passed_cases": sum(case["status"] == "passed" for case in reports),
            "total_cases": len(reports),
            "raster_dpi": args.raster_dpi,
            "pdflatex_passes": args.pdflatex_passes,
        },
        "cases": reports,
    }
    (args.report_dir / "summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    markdown = render_markdown(summary)
    (args.report_dir / "summary.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    if failures:
        raise SystemExit("component diff failures:\n" + "\n".join(f"- {item}" for item in failures))


if __name__ == "__main__":
    main()
