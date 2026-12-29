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


def markdown(report: dict) -> str:
    summary = report["summary"]
    lines = [
        "## Browser corpus", "",
        f"WASI module `{report['sha']}`, Chromium {report['browser']}", "",
        f"- {summary['passed']} of {summary['total']} projects passed",
        f"- {summary['automatic']} opened without a manual entry selection",
    ]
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
    parser.add_argument("reports", type=Path, nargs="+")
    args = parser.parse_args()
    if args.output.resolve() in {path.resolve() for path in [args.manifest, *args.reports]}:
        parser.error("--output must differ from the manifest and the shard reports")
    try:
        report = merge(
            read_manifest(args.manifest), args.tier,
            [json.loads(path.read_text(encoding="utf-8")) for path in args.reports],
        )
    except (KeyError, TypeError, ValueError, OSError) as error:
        parser.error(f"invalid browser reports ({error})")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(markdown(report), end="")
    if failed(report["summary"], True, args.require_automatic):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
