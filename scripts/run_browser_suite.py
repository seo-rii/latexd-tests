#!/usr/bin/env python3
"""Import pinned projects into isolated, offline Chromium viewer sessions."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from queue import Empty, Queue
from threading import Thread

from browser_pdf import verify_wrapper, wrapper_pages
from fetch_corpus import DEFAULT_MANIFEST, DEFAULT_OUTPUT, ROOT, safe_extract, sha256
from manifest import SHA256, read_manifest, select_cases, select_shard
from page_alignment import MAX_PAGES
from run_suite import manifest_digest, stop_case


WORKER = ROOT / "scripts" / "browser_worker.mjs"
WORKER_COMMAND = ["node", str(WORKER)]
BOOT_TIMEOUT = 90
CASE_TIMEOUT = 180
STAGES = {"folder", "entry", "compile", "preview", "pdf", "page_error", "worker"}
FAILURES = {
    "renewcommand", "newcommand", "failed to read", "unreachable", "missing",
    "timeout", "worker_exit", "renderer_crash", "memory", "stack", "other",
}
EDIT_FAILURES = {"no_target", "ambiguous", "excluded", "not_visible", "timeout", "other"}
EDIT_EXCLUSIONS = {"failed", "superseded", "unchanged", "notVisible", "timedOut"}


def check_exclusion(data):
    if "edit_exclusion" not in data:
        return
    reason = data["edit_exclusion"]
    kind = (data.get("stage"), data.get("category"))
    if (data.get("ok") or kind not in (("edit", "excluded"), ("included_pdf", "range_excluded"))
            or not isinstance(reason, str) or reason not in EDIT_EXCLUSIONS):
        raise ValueError("invalid edit exclusion")


def known_failure(stage, category, edits):
    if stage == "page_geometry":
        return category in {"page_count", "dimensions", "metadata", "limit", "download", "pdfinfo", "timeout", "other"}
    if stage == "included_pdf":
        return category in {
            "page_count", "image", "raster", "preview", "export", "timeout", "other", "diagnostics",
            "range_target", "range_excluded", "range_visibility", "edited_export", "edited_preview",
        }
    if stage == "edit":
        return edits > 0 and category in EDIT_FAILURES
    return stage in STAGES and category in FAILURES


def geometry_metrics(data, pages):
    if not isinstance(data, dict):
        raise ValueError("missing page geometry")
    measured, error = data.get("pages"), data.get("max_error_pt")
    if (type(pages) is not int or type(measured) is not int or not 1 <= measured <= MAX_PAGES or measured != pages
            or type(error) not in (int, float) or not 0 <= error <= 0.05):
        raise ValueError("invalid page geometry")
    return {"pages": measured, "max_error_pt": error}


def check_samples(samples, edits, stage, range_edit=False):
    """Validate bounded numeric evidence, including prefixes of failed runs."""
    if not isinstance(samples, list) or len(samples) > edits:
        raise ValueError("invalid visible edit sample count")
    if stage is None and len(samples) != edits:
        raise ValueError("missing visible edit samples")
    range_failure = range_edit and stage in ("included_pdf", "page_geometry")
    if stage not in (None, "edit", "page_error") and samples and not range_failure:
        raise ValueError("unexpected visible edit samples")
    previous = 2  # startup and the initial project import precede typing
    for sample in samples:
        if (not isinstance(sample, list) or len(sample) != 5
                or any(type(n) is not int or not 0 <= n < 2**53 for n in sample)):
            raise ValueError("invalid visible edit sample")
        revision, submit, commit, paint, total = sample
        if revision <= previous or not paint or not total or abs(submit + commit + paint - total) > 2:
            raise ValueError("inconsistent visible edit sample")
        previous = revision


def select_projects(manifest, tier, ids, baseline, failed_only, edits=0):
    if type(edits) is not int or not 0 <= edits <= 10:
        raise ValueError("invalid visible edit count")
    projects = select_cases(manifest, tier, set(ids))
    if baseline is None:
        if failed_only:
            raise ValueError("--failed-only requires --baseline")
        return projects, {}

    if not isinstance(baseline, dict) or not isinstance(baseline.get("cases"), list):
        raise ValueError("invalid browser baseline")
    count = baseline.get("visible_edits", 0)
    if type(count) is not int or count != edits:
        raise ValueError("baseline uses a different visible edit count")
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
        if baseline.get("verify_page_geometry") and row["ok"]:
            geometry_metrics(row.get("page_geometry"), row["pages"])
            if "edited_pages" in row:
                geometry_metrics(row.get("edited_page_geometry"), row["edited_pages"])
        category = row.get("reason", row.get("category"))
        if not row["ok"] and not known_failure(row.get("stage"), category, edits):
            raise ValueError(f"invalid baseline failure for {key}")
        check_exclusion(row)
        if "range_samples" in row:
            if edits or row.get("edit_kind") != "pdf_range":
                raise ValueError("invalid standalone range edit")
            check_samples(row["range_samples"], 1, None if row["ok"] else row["stage"])
        if edits or "samples" in row:
            samples = row.get("samples", [])
            ranges = row.get("edit_kind") == "pdf_range"
            check_samples(samples, edits, None if row["ok"] else row["stage"], ranges)
            if ranges and edits > 1 and samples:
                records = row.get("range_edits")
                if not isinstance(records, list) or len(records) < len(samples) or len(records) > edits:
                    raise ValueError("incomplete range edit baseline")
                for i, (record, sample) in enumerate(zip(records, samples)):
                    if (not isinstance(record, dict) or record.get("revision") != sample[0]
                            or record.get("pages") != row["pages"] - 1 + i % 2):
                        raise ValueError("invalid range edit baseline")
                    if baseline.get("verify_page_geometry"):
                        geometry_metrics(record.get("page_geometry"), record["pages"])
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


def case_metrics(project, result, edits=0):
    """Allow only fixed labels and measured values out of the browser."""
    if not isinstance(result, dict):
        raise ValueError("invalid browser metrics")
    row = {"id": project["arxiv_id"], "version": project["version"]}
    for field in ("automatic", "manual", "pdf"):
        if not isinstance(result.get(field), bool):
            raise ValueError(f"invalid {field} flag")
        row[field] = result[field]
    for field in ("pages", "painted_pages", "pdf_bytes", "diagnostics", "page_errors", "elapsed_ms"):
        if type(result.get(field)) is not int or result[field] < 0:
            raise ValueError(f"invalid {field} count")
        row[field] = result[field]
    if row["painted_pages"] > min(3, row["pages"]):
        raise ValueError("invalid painted_pages count")
    check_exclusion(result)
    if "edit_exclusion" in result:
        row["edit_exclusion"] = result["edit_exclusion"]
    samples = result.get("samples", [])
    check_samples(samples, edits, result.get("stage"), bool(wrapper_pages(project)))
    if edits:
        row["samples"] = samples
    if result.get("stage") is not None:
        if not known_failure(result["stage"], result.get("category"), edits):
            raise ValueError("unknown failure class")
        row.update(ok=False, stage=result["stage"], category=result["category"])
    else:
        if (
            row["automatic"] == row["manual"] or not row["pdf"] or row["pdf_bytes"] <= 256
            or not row["painted_pages"] or row["page_errors"]
        ):
            raise ValueError("incomplete browser success")
        row["ok"] = True
    return row


def edit_summary(rows, edits):
    # Include completed edits before a failure. Report both counts so that
    # incomplete workloads cannot masquerade as full latency measurements.
    times = sorted(sample[-1] for row in rows for sample in row["samples"])
    return {
        "requested": edits * len(rows),
        "completed": len(times),
        "p50_us": times[(len(times) * 50 - 1) // 100] if times else None,
        "p95_us": times[(len(times) * 95 - 1) // 100] if times else None,
    }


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


def summarize(rows, previous, edits=0, geometry=False):
    summary = compare(rows, previous)
    if geometry:
        checks = [row["page_geometry"] for row in rows if row["ok"]]
        summary["page_geometry"] = {
            "documents": len(checks),
            "pages": sum(check["pages"] for check in checks),
            "max_error_pt": max((check["max_error_pt"] for check in checks), default=None),
        }
    if edits:
        summary["edit_to_visible"] = edit_summary(rows, edits)
        if any(row.get("edit_kind") == "pdf_range" for row in rows):
            summary["edit_to_visible_by_kind"] = {
                kind: edit_summary([row for row in rows if row.get("edit_kind", "word") == kind], edits)
                for kind in ("word", "pdf_range")
            }
    return summary


def failed(summary, strict, require_automatic=False):
    return (
        bool(summary["regressions"])
        or (strict and summary["passed"] != summary["total"])
        or (require_automatic and summary["automatic"] != summary["total"])
    )


def bounded(operation, seconds):
    # Windows pipes cannot be polled with select(). A stalled pipe must
    # neither hold up the main loop nor keep Python alive on interpreter exit.
    replies = Queue(maxsize=1)

    def invoke():
        try:
            replies.put(operation())
        except Exception as error:
            replies.put(error)

    Thread(target=invoke, daemon=True).start()
    try:
        reply = replies.get(timeout=seconds)
    except Empty:
        raise TimeoutError("browser worker deadline exceeded") from None
    if isinstance(reply, Exception):
        raise reply
    return reply


class RendererCrash(EOFError):
    """Chromium lost the page without necessarily losing its control pipe."""


def read_reply(worker):
    line = worker.stdout.readline(4097)
    if not line or (len(line) <= 4096 and not line.endswith("\n")):
        raise EOFError("browser worker exited")
    if len(line) > 4096:
        raise ValueError("invalid browser worker response")
    reply = json.loads(line)
    if reply == {"event": "renderer_crash"}:
        raise RendererCrash("browser page crashed")
    if reply == {"event": "disconnected"}:
        raise EOFError("browser disconnected")
    return reply


def exchange(worker, message, timeout=CASE_TIMEOUT):
    def send():
        worker.stdin.write(json.dumps(message) + "\n")
        worker.stdin.flush()
        return read_reply(worker)

    return bounded(send, timeout)


def stop_worker(worker, force):
    # Bound shutdown too. Chromium may have disappeared while Playwright
    # still holds the pipes or waits for a context to close.
    def shutdown():
        try:
            if not force:
                worker.stdin.close()
                try:
                    return worker.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            return stop_case(worker)
        finally:
            with suppress(OSError):
                worker.stdin.close()
            worker.stdout.close()

    try:
        code = bounded(shutdown, 20)
    except TimeoutError:
        worker.kill()
        try:
            code = worker.wait(timeout=5)
        except subprocess.TimeoutExpired:
            raise RuntimeError("browser worker did not stop") from None
    if code and not force:
        raise RuntimeError("browser worker exited with an error")


def start_worker(config, expected_sha, expected_viewer_sha=None):
    worker = subprocess.Popen(
        WORKER_COMMAND, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        encoding="utf-8", start_new_session=True,
    )
    try:
        boot = exchange(worker, config, BOOT_TIMEOUT)
        if (
            not isinstance(boot, dict) or not isinstance(boot.get("sha"), str)
            or not SHA256.fullmatch(boot["sha"])
            or not isinstance(boot.get("viewer_sha256"), str)
            or not SHA256.fullmatch(boot["viewer_sha256"])
            or not isinstance(boot.get("browser"), str)
            or not re.fullmatch(r"\d+(\.\d+)+", boot["browser"])
            or not isinstance(boot.get("viewport"), dict)
            or any(type(boot["viewport"].get(axis)) is not int for axis in ("width", "height"))
        ):
            raise ValueError("invalid browser metadata")
        if expected_sha is not None and expected_sha != boot["sha"]:
            raise ValueError("unexpected WASI SHA-256")
        if expected_viewer_sha is not None and expected_viewer_sha != boot["viewer_sha256"]:
            raise ValueError("unexpected viewer SHA-256")
        return worker, {
            "sha": boot["sha"],
            "viewer_sha256": boot["viewer_sha256"],
            "browser": boot["browser"],
            "viewport": {axis: boot["viewport"][axis] for axis in ("width", "height")},
        }
    except BaseException:
        stop_worker(worker, force=True)
        raise


def inspect_project(worker, message, timeout):
    manual = False
    start = time.monotonic()
    try:
        result = exchange(worker, message, timeout)
        if result == {"event": "manual"}:
            manual = True
            # A second compile gets its own window. Never renew a deadline
            # on repeated messages from a malfunctioning worker.
            result = bounded(lambda: read_reply(worker), timeout)
        if isinstance(result, dict) and result.get("stage") == "worker":
            raise ValueError("unexpected worker status")
        return result
    except (OSError, EOFError) as error:
        elapsed = round((time.monotonic() - start) * 1000)
        stop_worker(worker, force=True)
        category = "worker_exit"
        if isinstance(error, RendererCrash):
            category = "renderer_crash"
        elif isinstance(error, TimeoutError):
            category = "timeout"
        return {
            "stage": "worker", "category": category,
            "automatic": False, "manual": manual, "pdf": False, "pages": 0, "pdf_bytes": 0,
            "painted_pages": 0, "diagnostics": 0, "page_errors": 0, "elapsed_ms": elapsed,
        }


def measure(worker, corpus, project, timeout=CASE_TIMEOUT, edits=0,
            verify_included_pdf=False, verify_page_geometry=False):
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
        message = {"folder": str(folder), "entry": project["toplevel"]}
        if edits:
            message["edits"] = edits
        if verify_page_geometry:
            message["verifyPageGeometry"] = True
        included = wrapper_pages(project)
        proof = included and (verify_included_pdf or edits > 0)
        if included:
            message["includedPages"] = included
            if proof:
                message["proof"] = directory
        result = inspect_project(worker, message, timeout)
        attempts = max(edits, 1) if proof else edits
        row = case_metrics(project, result, attempts)
        if included and (row["ok"] or row.get("samples")):
            if row["pages"] != included:
                row.update(ok=False, stage="included_pdf", category="page_count")
            elif type(result.get("included_images")) is not int or result["included_images"] != included:
                row.update(ok=False, stage="included_pdf", category="image")
            else:
                row["included_images"] = result["included_images"]
        if proof:
            row["edit_kind"] = "pdf_range"
            if "included_images" in row:
                check_wrapper(row, result, folder, Path(directory), included, attempts, verify_page_geometry)
            else:
                row["samples"] = []
            # Verifying an earlier range can reveal a failure before the
            # browser's exclusion. Keep the reason only with its own verdict.
            if row.get("category") != "range_excluded":
                row.pop("edit_exclusion", None)
            if not edits:
                row["range_samples"] = row.pop("samples")
        if verify_page_geometry and row["ok"]:
            row["page_geometry"] = geometry_metrics(result.get("page_geometry"), row["pages"])
    return row


def check_wrapper(row, result, folder, directory, included, attempts=1, verify_page_geometry=False):
    # Keep a completed prefix only after both outputs have passed the oracle.
    samples, row["samples"] = row["samples"], []
    edits = result.get("range_edits")
    if not isinstance(edits, list) or len(edits) != len(samples):
        raise ValueError("incomplete PDF range edit")
    if row["diagnostics"]:
        row.update(ok=False, stage="included_pdf", category="diagnostics")
        return
    records, sizes = [], [row["pdf_bytes"]]
    for i, (edit, sample) in enumerate(zip(edits, samples)):
        if not isinstance(edit, dict):
            raise ValueError("invalid PDF range edit")
        record = {"revision": sample[0]}
        for key in ("pages", "images", "diagnostics", "pdf_bytes"):
            if type(edit.get(key)) is not int or edit[key] < 0:
                raise ValueError("invalid PDF range metric")
            record[key] = edit[key]
        if record["pages"] != included - 1 + i % 2 or record["pdf_bytes"] <= 256:
            raise ValueError("incomplete PDF range edit")
        if verify_page_geometry:
            record["page_geometry"] = geometry_metrics(edit.get("page_geometry"), record["pages"])
        records.append(record)
        sizes.append(record["pdf_bytes"])
    if attempts > 1:
        row["range_edits"] = []
    try:
        scores = verify_wrapper(folder, directory, included, sizes)
        for step, checks in zip(range(len(sizes)), scores, strict=True):
            if not step:
                row["included_pdf"] = checks
            else:
                record = records[step - 1]
                if record["diagnostics"] or record["images"] != record["pages"]:
                    category = "diagnostics" if record["diagnostics"] else "image"
                    row.update(ok=False, stage="included_pdf", category=category)
                    return
                if attempts == 1:
                    # Keep the original one-edit report schema.
                    row.update({"edited_" + k: v for k, v in record.items() if k != "revision"})
                    row["included_pdf"].update({"edited_" + k: v for k, v in checks.items()})
                else:
                    row["range_edits"].append({**record, **checks})
            for lane, pages in checks.items():
                if not all(page["ok"] for page in pages):
                    row.update(ok=False, stage="included_pdf", category=("edited_" if step else "") + lane)
                    return
            if step:
                row["samples"].append(samples[step - 1])
    except (OSError, ValueError, subprocess.SubprocessError):
        row.update(ok=False, stage="included_pdf", category="raster")


def run(args):
    if args.verify_page_geometry or args.verify_included_pdf or args.visible_edits:
        # The parent also owns Chromium's staging directory. A forced worker
        # exit can bypass both Download.delete() and context.close().
        with tempfile.TemporaryDirectory() as downloads:
            return run_projects(args, downloads)
    return run_projects(args)


def run_projects(args, downloads=None):
    manifest = read_manifest(DEFAULT_MANIFEST)
    baseline = None
    if args.baseline is not None:
        if args.baseline.resolve() == args.output.resolve():
            raise ValueError("choose a separate output to preserve the baseline")
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    edits = args.visible_edits
    projects, previous = select_projects(manifest, args.tier, args.case, baseline, args.failed_only, edits)
    if args.verify_included_pdf and not any(wrapper_pages(project) for project in projects):
        raise ValueError("--verify-included-pdf requires the pinned full-tier PDF wrapper")
    # Shards after all checks of the selection, so that every shard can use the same options.
    projects = select_shard(projects, args.shard_index, args.shard_count)
    viewer = args.latexd.resolve() / "web" / "apps" / "viewer"
    build = args.build or viewer / "build"
    config = {
        "viewer": str(viewer),
        "url": args.url,
        "build": None if args.url else str(build.resolve()),
    }
    if downloads:
        config["downloadsPath"] = downloads
    args.output.parent.mkdir(parents=True, exist_ok=True)
    worker, boot = start_worker(config, args.expected_sha256, args.expected_viewer_sha256)
    try:
        report = {
            "schema_version": 1,
            "manifest_sha256": manifest_digest(manifest),
            **boot,
            "selected": len(projects),
            "cases": [],
        }
        if args.verify_included_pdf:
            report["verify_included_pdf"] = True
        if args.verify_page_geometry:
            report["verify_page_geometry"] = True
        if edits:
            report["visible_edits"] = edits
        if args.shard_count > 1:
            report.update(shard_index=args.shard_index, shard_count=args.shard_count)
        print(f"Chromium {boot['browser']}, WASI {boot['sha']}, viewer {boot['viewer_sha256']}", flush=True)
        for index, project in enumerate(projects, 1):
            if worker is None:
                worker, replacement = start_worker(config, boot["sha"], boot["viewer_sha256"])
                if replacement != boot:
                    raise ValueError("browser configuration changed after restart")
            row = measure(
                worker, args.corpus, project, args.case_timeout, edits,
                args.verify_included_pdf, args.verify_page_geometry,
            )
            if row.get("stage") == "worker":
                worker = None
            report["cases"].append(row)
            summary = summarize(report["cases"], previous, edits, args.verify_page_geometry)
            report["summary"] = summary
            temporary = args.output.with_suffix(args.output.suffix + ".tmp")
            temporary.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            temporary.replace(args.output)
            verdict = "ok" if row["ok"] else f"{row['stage']}/{row['category']}"
            print(f"{index}/{len(projects)} {row['id']} {verdict} {row['elapsed_ms']}ms", flush=True)
    except BaseException:
        if worker is not None:
            stop_worker(worker, force=True)
        raise
    if worker is not None:
        stop_worker(worker, force=False)
    print(json.dumps(summary))
    strict = args.strict or baseline is None or edits > 0 or args.verify_included_pdf or args.verify_page_geometry
    return failed(summary, strict, args.require_automatic)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--latexd", type=Path, default=ROOT.parent / "latexd")
    parser.add_argument("--corpus", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--tier", choices=("smoke", "full"), default="smoke")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--shard-index", type=int, default=0)
    parser.add_argument("--shard-count", type=int, default=1, help="Run every Nth project of the selection")
    parser.add_argument(
        "--case-timeout", type=int, default=CASE_TIMEOUT,
        help="Maximum seconds per browser attempt, including context cleanup (default 180)",
    )
    parser.add_argument(
        "--visible-edits", type=int, default=0, choices=range(1, 11), metavar="N",
        help="Require 1 to 10 sequential visible edits per project after import (default off)",
    )
    parser.add_argument(
        "--verify-included-pdf", action="store_true",
        help="Check wrapper preview and PDF against source before and after each range edit (default one)",
    )
    parser.add_argument(
        "--verify-page-geometry", action="store_true",
        help="Check every imported SVG and declared page size against the downloaded PDF using pdfinfo",
    )
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--url", help="Published viewer base URL")
    target.add_argument("--build", type=Path, help="Local static viewer directory")
    parser.add_argument("--expected-sha256", help="Require this decompressed WASI module SHA-256")
    parser.add_argument("--expected-viewer-sha256", help="Require this viewer asset SHA-256")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts" / "browser.json")
    parser.add_argument("--baseline", type=Path, help="Compare against a previous browser report")
    parser.add_argument("--failed-only", action="store_true", help="Rerun baseline failures only")
    parser.add_argument(
        "--require-automatic", action="store_true",
        help="Fail if any project needs a manual entry selection",
    )
    parser.add_argument("--strict", action="store_true", help="Fail on any remaining failure")
    args = parser.parse_args()
    if args.case_timeout < 1:
        parser.error("--case-timeout must be positive")
    try:
        return int(run(args))
    except (EOFError, OSError, RuntimeError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
