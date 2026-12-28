#!/usr/bin/env python3
"""Measure the holdout corpus and publish totals only. See docs/holdout.md."""
from __future__ import annotations

import argparse
import io
import json
import statistics
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr
from pathlib import Path

from aggregate_corpus import aggregate, markdown
from manifest import read_manifest, select_cases
from run_renderer_benchmark import run_cold_renderer
from run_suite import ROOT, checkout_revision


DEFAULT_MANIFEST = ROOT / "corpus" / "holdout.json"
DEFAULT_CORPUS = Path.home() / ".cache" / "latexd-tests" / "holdout"
SCRIPTS = ROOT / "scripts"


def nearest_rank(values: list[float], percent: int) -> float:
    return sorted(values)[(len(values) * percent + 99) // 100 - 1]


def measure_fidelity(args: argparse.Namespace, manifest: dict) -> dict:
    """Run the normal suite. Its log and its per-paper report never leave this function."""
    with tempfile.TemporaryDirectory(prefix="holdout-") as directory:
        reports = Path(directory)
        command = [
            sys.executable, str(SCRIPTS / "run_suite.py"), "--latexd", str(args.latexd),
            "--manifest", str(args.manifest), "--corpus", str(args.corpus), "--tier", "full",
            "--report-dir", str(reports), "--case-timeout", str(args.case_timeout),
            "--no-fetch", "--report-only",
        ]
        for option in ("latexd_revision", "suite_revision"):
            if getattr(args, option):
                command += ["--" + option.replace("_", "-"), getattr(args, option)]
        with (reports / "suite.log").open("w+b") as log:
            code = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT).returncode
            if code:
                # Findings do not fail a report-only run, so this is a harness error.
                log.seek(0)
                lines = log.read().decode("utf-8", errors="replace").split("\n")
                last = next((line for line in reversed(lines) if line.strip()), "no output")
                raise RuntimeError(f"run_suite.py failed with status {code}: {last[:500]}")
        summary = json.loads((reports / "summary.json").read_text(encoding="utf-8"))
    return aggregate(manifest, "full", [summary], [])


def measure_latency(binary: Path, corpus: Path, cases: list[dict], samples: int, timeout: int) -> dict:
    """Time fresh processes on fresh project copies, one median per paper."""
    medians = []
    for index, case in enumerate(cases):
        try:
            # A failure prints the paper's log tail.
            with redirect_stderr(io.StringIO()):
                times = [
                    run_cold_renderer(
                        "latexd", binary, corpus / "sources" / case["arxiv_id"], case["toplevel"],
                        f"holdout-{index}", timeout,
                    )[0]
                    for _ in range(samples + 1)
                ]
        except RuntimeError:
            continue
        medians.append(statistics.median(times[1:]))  # The first run warms the file cache.
    return {
        "metric": "render_ir_process_ms", "samples_per_paper": samples, "papers": len(cases),
        "failed": len(cases) - len(medians),
        "p50_ms": round(nearest_rank(medians, 50), 1) if medians else None,
        "p95_ms": round(nearest_rank(medians, 95), 1) if medians else None,
    }


def latency_markdown(latency: dict) -> str:
    if latency["p50_ms"] is None:
        return "No paper rendered, so there is no latency.\n"
    return (
        f"Fresh `latexd render-ir` process: p50 {latency['p50_ms']} ms, p95 {latency['p95_ms']} ms over "
        f"{latency['papers'] - latency['failed']} of {latency['papers']} papers "
        f"(median of {latency['samples_per_paper']} runs each).\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--latexd", type=Path, required=True)
    parser.add_argument("--latexd-bin", type=Path, help="Release binary (default: build it)")
    parser.add_argument("--latexd-revision", help="full latexd commit SHA for a Git archive")
    parser.add_argument("--suite-revision", help="full suite commit SHA for a Git archive")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts" / "holdout.json")
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--case-timeout", type=int, default=300)
    parser.add_argument("--no-fetch", action="store_true")
    args = parser.parse_args()
    if args.samples < 1 or args.case_timeout < 1:
        parser.error("--samples and --case-timeout must be positive")
    try:
        manifest = read_manifest(args.manifest)
        if manifest.get("purpose") != "holdout":
            raise ValueError("this command only runs a holdout manifest")
        # The totals need both commits. Find that out before a run of hours.
        for name, root in (("latexd", args.latexd), ("suite", ROOT)):
            if checkout_revision(root, getattr(args, f"{name}_revision")) is None:
                raise ValueError(f"the {name} checkout has changes or no commit, see --{name}-revision for archives")
        if not args.no_fetch:
            subprocess.run(
                [sys.executable, str(SCRIPTS / "fetch_corpus.py"), "--manifest", str(args.manifest),
                 "--output", str(args.corpus), "--tier", "full"],
                check=True,
            )
        binary = args.latexd_bin
        if binary is None:
            # Build outside the captured suite log, so that a compiler error is visible.
            cargo = ["--locked", "--manifest-path", str(args.latexd / "Cargo.toml"), "-p", "latexd"]
            subprocess.run(["cargo", "build", "--release", *cargo], check=True)
            subprocess.run(["cargo", "test", *cargo, "--test", "arxiv_oracle", "--no-run"], check=True)
            binary = args.latexd / "target" / "release" / "latexd"
        result = measure_fidelity(args, manifest)
        result["latency"] = measure_latency(
            binary.resolve(), args.corpus, select_cases(manifest, "full", set()), args.samples,
            args.case_timeout,
        )
    except (KeyError, TypeError, ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        parser.error(str(error))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(markdown(result) + "\n" + latency_markdown(result["latency"]), end="")


if __name__ == "__main__":
    main()
