#!/usr/bin/env python3
"""Join the shards of a browser run into the report that one unsharded run would write."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from fetch_corpus import DEFAULT_MANIFEST
from manifest import read_manifest, select_cases, select_shard
from run_browser_suite import case_metrics, failed, select_projects, summarize
from run_suite import manifest_digest


# Everything except the rows must agree, including the module and the browser.
OWN_FIELDS = {"shard_index", "selected", "cases", "summary"}


def merge(manifest: dict, tier: str, shards: list[dict]) -> dict:
    projects = select_cases(manifest, tier, set())
    if not shards:
        raise ValueError("no shards supplied")
    if not all(isinstance(shard, dict) for shard in shards):
        raise ValueError("a browser report must be an object")
    common = {key: value for key, value in shards[0].items() if key not in OWN_FIELDS}
    if common.get("schema_version") != 1:
        raise ValueError("unsupported browser report")
    if common.get("manifest_sha256") != manifest_digest(manifest):
        raise ValueError("the shards were measured with a different manifest")
    count = common.pop("shard_count", 1)
    if count != len(shards):
        raise ValueError(f"expected {count} shards, got {len(shards)}")
    rows: list[dict | None] = [None] * len(projects)
    for shard in shards:
        settings = {key: value for key, value in shard.items() if key not in OWN_FIELDS}
        if settings.pop("shard_count", 1) != count or settings != common:
            raise ValueError("the shards differ in build, browser or options")
        index = shard.get("shard_index", 0)
        expected = [project["arxiv_id"] for project in select_shard(projects, index, count)]
        if rows[index] is not None:
            raise ValueError(f"duplicate shard {index}")
        if (not isinstance(shard.get("cases"), list)
                or type(shard.get("selected")) is not int or shard["selected"] != len(expected)
                or [row["id"] for row in shard["cases"]] != expected):
            raise ValueError(f"shard {index} did not finish its projects")
        rows[index::count] = shard["cases"]
    edits, geometry = common.get("visible_edits", 0), common.get("verify_page_geometry", False)
    report = {**common, "selected": len(rows), "cases": rows}
    # The baseline check validates every row, so the result can be a baseline.
    select_projects(manifest, tier, [], report, False, edits)
    # Older baselines can omit measurements. New shards must carry the
    # same evidence the live browser worker supplies before a pass.
    for project, row in zip(projects, rows, strict=True):
        if case_metrics(project, row, edits)["ok"] != row["ok"]:
            raise ValueError("browser verdict disagrees with measured result")
    report["summary"] = summarize(rows, {}, edits, geometry)
    return report


def prior_failures(manifest: dict, tier: str, report: dict, prior: dict) -> dict:
    """Measure a previous failure set under the current run's checks.

    The full current tier has already been checked by merge(). Validate the
    prior tier separately, since it may have run a different edit workload.
    Do not trust either report's summary or compare timings across workloads.
    """
    if not isinstance(prior, dict):
        raise ValueError("invalid prior browser report")
    _, previous = select_projects(manifest, tier, [], prior, False, prior.get("visible_edits", 0))
    rows = [row for row in report["cases"] if not previous[row["id"]]["ok"]]
    summary = summarize(
        rows, {}, report.get("visible_edits", 0), report.get("verify_page_geometry", False),
    )
    return {
        "total": summary["total"],
        "passed": summary["passed"],
        "automatic": summary["automatic"],
        "page_errors": sum(row["page_errors"] for row in rows),
        "painted_pages": sum(row["painted_pages"] for row in rows),
        **{key: summary[key] for key in ("edit_to_visible", "page_geometry") if key in summary},
    }


def markdown(report: dict) -> str:
    summary = report["summary"]
    lines = [
        "## Browser corpus", "",
        f"WASI module `{report['sha']}`, Chromium {report['browser']}", "",
        f"- {summary['passed']} of {summary['total']} projects passed",
        f"- {summary['automatic']} opened without a manual entry selection",
    ]
    if "prior_failures" in summary:
        retry = summary["prior_failures"]
        lines.append(
            f"- {retry['passed']} of {retry['total']} previous failures passed the current checks"
            f" ({retry['automatic']} opened automatically)"
        )
        if "edit_to_visible" in retry:
            edits = retry["edit_to_visible"]
            lines.append(f"- {edits['completed']} of {edits['requested']} edits on previous failures became visible")
    if "page_geometry" in summary:
        geometry = summary["page_geometry"]
        lines.append(f"- {geometry['pages']} page sizes agree in {geometry['documents']} documents")
    if "edit_to_visible" in summary:
        edits = summary["edit_to_visible"]
        lines.append(f"- {edits['completed']} of {edits['requested']} edits became visible")
        if edits["completed"]:
            lines.append(
                f"- edit to visible p50 {edits['p50_us'] / 1000:.1f} ms, p95 {edits['p95_us'] / 1000:.1f} ms"
            )
    lines += [
        f"- {row['id']}{row['version']} failed with {row['stage']}/{row['category']}"
        for row in report["cases"] if not row["ok"]
    ]
    lines += [
        f"- {row['id']}{row['version']} needed a manual entry selection"
        for row in report["cases"] if row["ok"] and not row["automatic"]
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--tier", required=True, choices=("full", "smoke"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--require-automatic", action="store_true")
    parser.add_argument(
        "--prior-run", type=Path,
        help="Summarize the current results for all failures of a previous complete tier",
    )
    parser.add_argument("reports", type=Path, nargs="+")
    args = parser.parse_args()
    inputs = [args.manifest, *args.reports]
    if args.prior_run is not None:
        inputs.append(args.prior_run)
    if args.output.resolve() in {path.resolve() for path in inputs}:
        parser.error("--output must differ from the manifest and all input reports")
    try:
        manifest = read_manifest(args.manifest)
        report = merge(
            manifest, args.tier,
            [json.loads(path.read_text(encoding="utf-8")) for path in args.reports],
        )
        if args.prior_run is not None:
            prior = json.loads(args.prior_run.read_text(encoding="utf-8"))
            report["summary"]["prior_failures"] = prior_failures(manifest, args.tier, report, prior)
    except (KeyError, TypeError, ValueError, OSError) as error:
        parser.error(f"invalid browser reports ({error})")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(markdown(report), end="")
    if failed(report["summary"], True, args.require_automatic):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
