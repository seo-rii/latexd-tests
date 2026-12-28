#!/usr/bin/env python3
"""Import pinned projects into isolated, offline Chromium viewer sessions."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import tempfile
from pathlib import Path

from fetch_corpus import DEFAULT_MANIFEST, DEFAULT_OUTPUT, ROOT, safe_extract, sha256
from manifest import SHA256, read_manifest, select_cases
from run_suite import manifest_digest


WORKER = ROOT / "scripts" / "browser_worker.mjs"
STAGES = {"folder", "entry", "compile", "preview", "pdf", "page_error"}
FAILURES = {
    "renewcommand", "newcommand", "failed to read", "unreachable", "missing",
    "timeout", "memory", "stack", "other",
}


def select_projects(manifest, tier, ids, baseline, failed_only):
    projects = select_cases(manifest, tier, set(ids))
    if baseline is None:
        if failed_only:
            raise ValueError("--failed-only requires --baseline")
        return projects, {}

    if not isinstance(baseline, dict) or not isinstance(baseline.get("cases"), list):
        raise ValueError("invalid browser baseline")
    if "selected" in baseline and baseline["selected"] != len(baseline["cases"]):
        raise ValueError("incomplete browser baseline")
    if "manifest_sha256" in baseline and baseline["manifest_sha256"] != manifest_digest(manifest):
        raise ValueError("baseline manifest changed")
    # Older deployment reports have the versioned IDs but no manifest digest.
    pins = {case["arxiv_id"]: case["version"] for case in manifest["cases"]}
    previous = {}
    for row in baseline["cases"]:
        if not isinstance(row, dict):
            raise ValueError("invalid baseline row")
        key = row.get("id")
        if not isinstance(key, str) or key not in pins or pins[key] != row.get("version"):
            raise ValueError("baseline contains an unknown or differently versioned project")
        if key in previous:
            raise ValueError(f"duplicate baseline project {key}")
        if not all(isinstance(row.get(field), bool) for field in ("ok", "automatic")):
            raise ValueError(f"invalid baseline verdict for {key}")
        if row["ok"] and (
            row.get("pdf") is not True or type(row.get("pages")) is not int or row["pages"] <= 0
        ):
            raise ValueError(f"invalid baseline success for {key}")
        category = row.get("reason", row.get("category"))
        if not row["ok"] and (category not in FAILURES or row.get("stage") not in STAGES):
            raise ValueError(f"invalid baseline failure for {key}")
        previous[key] = dict(row, category=category, legacy="manifest_sha256" not in baseline)
    if failed_only and not ids:
        # A completed targeted rerun can itself be the next retry list.
        projects = [p for p in projects if p["arxiv_id"] in previous]
    else:
        for project in projects:
            if project["arxiv_id"] not in previous:
                raise ValueError(f"baseline missing {project['arxiv_id']}")
    if failed_only:
        projects = [p for p in projects if not previous[p["arxiv_id"]]["ok"]]
        if not projects:
            raise ValueError("no failed cases in selection")
    return projects, previous


def case_metrics(project, result):
    """Allow only fixed labels and measured values out of the browser."""
    row = {"id": project["arxiv_id"], "version": project["version"]}
    for field in ("automatic", "manual", "pdf"):
        if not isinstance(result.get(field), bool):
            raise ValueError(f"invalid {field} flag")
        row[field] = result[field]
    for field in ("pages", "pdf_bytes", "diagnostics", "page_errors", "elapsed_ms"):
        if type(result.get(field)) is not int or result[field] < 0:
            raise ValueError(f"invalid {field} count")
        row[field] = result[field]
    if result.get("stage") is not None:
        if result["stage"] not in STAGES or result.get("category") not in FAILURES:
            raise ValueError("unknown failure class")
        row.update(ok=False, stage=result["stage"], category=result["category"])
    else:
        if (
            row["automatic"] == row["manual"] or not row["pdf"] or row["pdf_bytes"] <= 256
            or not row["pages"] or row["page_errors"]
        ):
            raise ValueError("incomplete browser success")
        row["ok"] = True
    return row


def compare(rows, previous):
    regressions, recovered = [], []
    for row in rows:
        key = row["id"]
        if key not in previous:
            continue
        before = previous[key]
        if before["ok"] and not row["ok"]:
            regressions.append(key)
        elif before["automatic"] and not row["automatic"]:
            regressions.append(key)
        elif not before["ok"] and not row["ok"]:
            category = before["category"]
            # Earlier reports grouped these two diagnostics as "other".
            refined = (
                before["legacy"] and category == "other"
                and row["category"] in {"newcommand", "failed to read"}
            )
            if before.get("stage") != row["stage"] or (category != row["category"] and not refined):
                regressions.append(key)
        if row["ok"] and not before["ok"]:
            recovered.append(key)
    return {
        "total": len(rows),
        "passed": sum(row["ok"] for row in rows),
        "automatic": sum(row["automatic"] for row in rows),
        "regressions": regressions,
        "recovered": recovered,
    }


def failed(summary, strict, require_automatic=False):
    return (
        bool(summary["regressions"])
        or (strict and summary["passed"] != summary["total"])
        or (require_automatic and summary["automatic"] != summary["total"])
    )


def exchange(worker, message):
    worker.stdin.write(json.dumps(message) + "\n")
    worker.stdin.flush()
    response = worker.stdout.readline()
    if not response:
        raise RuntimeError("browser worker stopped before returning metrics")
    return json.loads(response)


def measure(worker, corpus, project):
    key = project["arxiv_id"]
    archive = corpus / "raw" / f"{key}{project['version']}.src"
    if not archive.is_file():
        raise ValueError(f"missing source archive for {key}, run fetch_corpus.py --source-only")
    if sha256(archive) != project["source_sha256"]:
        raise ValueError(f"source SHA-256 mismatch for {key}")
    # Always extract the verified bytes. Changes to a developer's working copy,
    # including the fetcher's cache marker, must never enter the file picker.
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory) / "project"
        safe_extract(archive, folder, project["toplevel"], force=False)
        (folder / ".latexd-tests-source-sha256").unlink()
        result = exchange(worker, {"folder": str(folder), "entry": project["toplevel"]})
    return case_metrics(project, result)


def run(args):
    manifest = read_manifest(DEFAULT_MANIFEST)
    baseline = None
    if args.baseline is not None:
        if args.baseline.resolve() == args.output.resolve():
            raise ValueError("choose a separate output to preserve the baseline")
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    projects, previous = select_projects(manifest, args.tier, args.case, baseline, args.failed_only)
    viewer = args.latexd.resolve() / "web" / "apps" / "viewer"
    build = args.build or viewer / "build"
    config = {
        "viewer": str(viewer),
        "url": args.url,
        "build": None if args.url else str(build.resolve()),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with subprocess.Popen(
        ["node", str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        encoding="utf-8",
    ) as worker:
        try:
            boot = exchange(worker, config)
            if not SHA256.fullmatch(boot["sha"]) or not re.fullmatch(r"\d+(\.\d+)+", boot["browser"]):
                raise ValueError("invalid browser metadata")
            if any(type(boot["viewport"][axis]) is not int for axis in ("width", "height")):
                raise ValueError("invalid browser viewport")
            if args.expected_sha256 is not None and args.expected_sha256 != boot["sha"]:
                raise ValueError("unexpected WASI SHA-256")
            report = {
                "schema_version": 1,
                "manifest_sha256": manifest_digest(manifest),
                "sha": boot["sha"],
                "browser": boot["browser"],
                "viewport": {axis: boot["viewport"][axis] for axis in ("width", "height")},
                "selected": len(projects),
                "cases": [],
            }
            print(f"Chromium {boot['browser']}, WASI {boot['sha']}", flush=True)
            for index, project in enumerate(projects, 1):
                row = measure(worker, args.corpus, project)
                report["cases"].append(row)
                summary = compare(report["cases"], previous)
                report["summary"] = summary
                temporary = args.output.with_suffix(args.output.suffix + ".tmp")
                temporary.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
                temporary.replace(args.output)
                verdict = "ok" if row["ok"] else f"{row['stage']}/{row['category']}"
                print(f"{index}/{len(projects)} {row['id']} {verdict} {row['elapsed_ms']}ms", flush=True)
        finally:
            worker.stdin.close()
        if worker.wait():
            raise RuntimeError("browser worker exited with an error")
    print(json.dumps(summary))
    return failed(summary, args.strict or baseline is None, args.require_automatic)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--latexd", type=Path, default=ROOT.parent / "latexd")
    parser.add_argument("--corpus", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--tier", choices=("smoke", "full"), default="smoke")
    parser.add_argument("--case", action="append", default=[])
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--url", help="Published viewer base URL")
    target.add_argument("--build", type=Path, help="Local static viewer directory")
    parser.add_argument("--expected-sha256", help="Require this decompressed WASI module SHA-256")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts" / "browser.json")
    parser.add_argument("--baseline", type=Path, help="Compare against a previous browser report")
    parser.add_argument("--failed-only", action="store_true", help="Rerun baseline failures only")
    parser.add_argument(
        "--require-automatic", action="store_true",
        help="Fail if any project needs a manual entry selection",
    )
    parser.add_argument("--strict", action="store_true", help="Fail on any remaining failure")
    try:
        return int(run(parser.parse_args()))
    except (OSError, RuntimeError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
