#!/usr/bin/env python3
"""Typeset the papers with latexd's TeX-compatible engine and an installed pdfTeX.

Only the development report has per-paper results. Sources, logs and pages stay
in a temporary directory that is deleted. See docs/engine-comparison.md.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from draw_holdout import PAPERS as HOLDOUT_SIZE
from manifest import read_manifest, select_cases, select_shard
from pdf_diff import GrayscaleRaster, _raster_paths, read_pgm
from run_suite import DEFAULT_MANIFEST, ROOT, checkout_revision, manifest_digest


SCRIPTS = ROOT / "scripts"
CACHE = Path.home() / ".cache" / "latexd-tests"
EPOCH = "1000000000"
PASSES = 3
RESOLUTION = 50
DARK, LIGHT = 110, 215
AUXILIARY = (".aux", ".toc", ".out", ".lof", ".lot")
RESULTS = (
    "equal", "different", "both_failed", "reference_failed", "engine_failed", "timeout",
)


def call(command: list[str], directory: Path, timeout: int) -> tuple[int | None, float, bytes]:
    """Run a program without a terminal. The status is None when it took too long."""
    environment = {
        **os.environ, "SOURCE_DATE_EPOCH": EPOCH, "FORCE_SOURCE_DATE": "1", "max_print_line": "79",
    }
    start = time.monotonic()
    try:
        done = subprocess.run(
            command, cwd=directory, env=environment, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        return None, time.monotonic() - start, error.stdout or b""
    return done.returncode, time.monotonic() - start, done.stdout


def transcript(path: Path) -> str:
    """The transcript without what belongs to the program, the time or the installation."""
    text = path.read_bytes().decode("latin-1") if path.exists() else ""
    text = text.split("Here is how much of TeX's memory")[0]
    names = r"(?m)^(This is .*TeX.*|entering extended.*| restricted.*|.*write18.*|\s*%&-line.*)$"
    text = re.sub(names, "", text)
    # The number of an output stream depends on the files that are open.
    text = re.sub(r"\\openout\d+ = `[^']*'\.", "", text)
    # Lines are broken after 79 characters, also within the names of files.
    text = re.sub(r"\s+", "", text)
    text = re.sub(r"\{/[^{}<>]*?\.(map|enc)\}", "", text)
    text = re.sub(r"<[^<>{}]*?\.(pfb|pfa|ttf|otf|enc)>", "", text)
    return re.sub(r"id=\d+,", "", text)


def decode(command: list[str], diagnostics: list[bytes] | None = None) -> bytes:
    # Poppler can exit successfully after reporting a decoding error and
    # substituting a blank page. Never copy its diagnostics into the report.
    done = subprocess.run(
        command, env={**os.environ, "LC_ALL": "C"}, capture_output=True, timeout=600, check=True,
    )
    for line in done.stderr.strip().splitlines():
        if diagnostics is None or not line.startswith((b"Syntax Error", b"Syntax Warning")):
            raise RuntimeError(f"{command[0]} reported a PDF diagnostic")
        # The same drawing can start at different offsets in the two PDFs.
        diagnostics.append(re.sub(rb"^(Syntax (?:Error|Warning)) \([0-9]+\):", rb"\1:", line))
    return done.stdout


def pictures(pdf: Path, directory: Path, diagnostics: list[bytes] | None = None) -> list[GrayscaleRaster]:
    directory.mkdir()
    info = decode(["pdfinfo", str(pdf)])
    counts = re.findall(rb"^Pages:[ \t]*([0-9]+)[ \t\r]*$", info, re.MULTILINE)
    if len(counts) != 1 or int(counts[0]) < 1:
        raise RuntimeError("pdfinfo did not give a positive page count")
    prefix = directory / "page"
    decode(["pdftoppm", "-r", str(RESOLUTION), "-gray", str(pdf), str(prefix)], diagnostics)
    return [read_pgm(path) for path in _raster_paths(prefix, int(counts[0]))]


def ink_is_near(one: bytes, two: bytes, width: int) -> bool:
    """Whether each dark pixel of one page has ink within one pixel on the other."""
    for at, (value, other) in enumerate(zip(one, two)):
        if value < DARK and other > LIGHT:
            column = at % width
            left, right = at - (column > 0), at + (column < width - 1)
            rows = (row for row in (-width, 0, width) if 0 <= at + row < len(two))
            if all(min(two[left + row:right + row + 1]) > LIGHT for row in rows):
                return False
    return True


def same_picture(one: GrayscaleRaster, two: GrayscaleRaster) -> bool:
    if (one.width, one.height) != (two.width, two.height):
        return False
    pairs = ((one.pixels, two.pixels), (two.pixels, one.pixels))
    return one.pixels == two.pixels or all(ink_is_near(*pair, one.width) for pair in pairs)


def second_render(pdf: Path, directory: Path, count: int) -> list[GrayscaleRaster]:
    """Cross-check PDF pairs that Poppler could read only with diagnostics."""
    directory.mkdir()
    prefix = directory / "page"
    subprocess.run(
        ["mutool", "draw", "-q", "-r", str(RESOLUTION), "-c", "gray", "-F", "pnm",
         "-o", f"{prefix}-%d.pgm", str(pdf)],
        capture_output=True, check=True, timeout=600,
    )
    return [read_pgm(path) for path in _raster_paths(prefix, count)]


def compare_pages(engine: Path, reference: Path, directory: Path) -> dict:
    left: list[bytes] = []
    right: list[bytes] = []
    ours = pictures(engine, directory / "ours", left)
    theirs = pictures(reference, directory / "theirs", right)
    if not ours or not theirs:
        raise RuntimeError("cannot compare empty page sets")
    different = {i for i, pair in enumerate(zip(ours, theirs)) if not same_picture(*pair)}
    redundant = b"Syntax Error: No current point in closepath"
    counts = {}
    if left or right:
        if left.count(redundant) != right.count(redundant):
            raise RuntimeError("the two documents have different PDF path diagnostics")
        if redundant in left:
            counts["shared_path_errors"] = left.count(redundant)
        if any(item != redundant and not item.startswith(b"Syntax Warning:") for item in left):
            raise RuntimeError("the engine PDF has a decoding error")
        if sorted(item for item in left if item.startswith(b"Syntax Warning:")) != sorted(
            item for item in right if item.startswith(b"Syntax Warning:")
        ):
            raise RuntimeError("the two documents have different PDF warnings")
        if any(item != redundant for item in right):
            # A damaged imported stream can survive in the reference. A complete
            # second render is required in addition to the original Poppler check.
            check = second_render(engine, directory / "check-engine", len(ours))
            oracle = second_render(reference, directory / "check-reference", len(theirs))
            if not any(min(page.pixels) < LIGHT for page in oracle):
                raise RuntimeError("the independent reference render was blank")
            different.update(i for i, pair in enumerate(zip(check, oracle)) if not same_picture(*pair))
            counts["second_render_pages"] = max(len(ours), len(theirs))
            counts["reference_stream_errors"] = sum(
                item.startswith(b"Syntax Error") and item != redundant for item in right
            )
    return {
        **counts,
        "pages": len(ours), "reference_pages": len(theirs),
        "different_pages": len(different) + abs(len(ours) - len(theirs)),
    }


def different_files(engine: Path, reference: Path, job: str) -> int:
    def content(path: Path) -> bytes | None:
        return path.read_bytes() if path.exists() else None

    return sum(content(reference / (job + suffix)) != content(engine / (job + suffix)) for suffix in AUXILIARY)


def typeset(command: list[str], directory: Path, name: str, timeout: int, bibliography: Path) -> dict:
    """Typeset a paper as often as its references need it.

    Both programs use the bibliography that BibTeX made after the first reference run.
    """
    job = name.removesuffix(".tex")
    bbl = directory / f"{job}.bbl"
    pdf = directory / f"{job}.pdf"
    seconds = []
    for number in range(PASSES):
        # A source archive or an earlier pass can already contain this file.
        pdf.unlink(missing_ok=True)
        status, elapsed, _ = call([*command, name], directory, timeout)
        seconds.append(round(elapsed, 2))
        if status is None:
            return {"status": "timeout", "seconds": seconds}
        if number == 0 and bibliography.exists():
            shutil.copy(bibliography, bbl)
        elif number == 0 and not bbl.exists() and (directory / f"{job}.aux").exists():
            call(["bibtex", job], directory, timeout)
            if bbl.exists():
                shutil.copy(bbl, bibliography)
    made_pdf = pdf.is_file() and pdf.stat().st_size > 0
    return {"status": "pdf" if made_pdf else "no_pdf", "seconds": seconds}


def edits(program: Path, form: Path, directory: Path, name: str, args: argparse.Namespace) -> dict:
    """Edit the paper at random places and compare each result with a clean run."""
    command = [
        str(program), "--fmt", str(form), "--edits", str(args.edits), "--typing", "1",
        "--seed", str(args.seed), name,
    ]
    status, _, output = call(command, directory, args.case_timeout * (args.edits + 1))
    text = output.decode("utf-8", errors="replace")
    trials = re.findall(r"(?m)^ +clean [0-9.]+ settled (?:true|false) (?:true|false) (.+?)\r?$", text)
    first = [float(value) for value in re.findall(r" first ([\d.]+) all ", text)]
    no_text = status == 0 and not trials and "no text to edit" in text.splitlines()
    return {
        "compared": len(trials), "equal": trials.count("equal"), "no_text": no_text,
        "complete": status == 0 and len(trials) == args.edits,
        "ended": status is not None, "first_page_seconds": first,
    }


def run_case(case: dict, args: argparse.Namespace, form: Path) -> dict:
    source = args.corpus / "sources" / case["arxiv_id"]
    folder, name = os.path.split(case["toplevel"])
    job = name.removesuffix(".tex")
    row: dict = {}
    with tempfile.TemporaryDirectory(prefix="engine-") as temporary:
        root = Path(temporary)
        for side in ("reference", "engine"):
            shutil.copytree(source, root / side)
        reference, engine = root / "reference" / folder, root / "engine" / folder
        bibliography = root / "made.bbl"
        row["reference"] = typeset(
            [args.pdflatex, "-no-shell-escape", "-interaction=nonstopmode"], reference, name,
            args.case_timeout, bibliography,
        )
        row["engine"] = typeset(
            [str(args.texrun), "--fmt", str(form), "--epoch", EPOCH], engine, name,
            args.case_timeout, bibliography,
        )
        status = (row["reference"]["status"], row["engine"]["status"])
        row["same_transcript"] = transcript(engine / f"{job}.log") == transcript(reference / f"{job}.log")
        row["different_files"] = different_files(engine, reference, job)
        if status == ("pdf", "pdf"):
            row.update(compare_pages(engine / f"{job}.pdf", reference / f"{job}.pdf", root))
            same = row["pages"] == row["reference_pages"] and not row["different_pages"]
            row["result"] = "equal" if same else "different"
        elif "timeout" in status:
            row["result"] = "timeout"
        elif status == ("no_pdf", "no_pdf"):
            row["result"] = "both_failed"
        else:
            row["result"] = "engine_failed" if status[1] == "no_pdf" else "reference_failed"
        if args.edits:
            shutil.rmtree(root / "engine")
            shutil.copytree(source, root / "engine")
            row["edits"] = edits(args.editrun, form, engine, name, args)
    return row


def totals(rows: list[dict]) -> dict:
    ran = [row for row in rows if row["result"] in ("equal", "different")]
    result = {
        "papers": len(rows),
        "results": {name: sum(row["result"] == name for row in rows) for name in RESULTS},
        "pages": sum(max(row["reference_pages"], row["pages"]) for row in ran),
        "different_pages": sum(row["different_pages"] for row in ran),
        "shared_path_errors": sum(row.get("shared_path_errors", 0) for row in ran),
        "second_render_pages": sum(row.get("second_render_pages", 0) for row in ran),
        "reference_stream_errors": sum(row.get("reference_stream_errors", 0) for row in ran),
        "same_transcript": sum(row["same_transcript"] for row in rows),
        "same_files": sum(not row["different_files"] for row in rows),
        "seconds": {
            side: round(sum(sum(row[side]["seconds"]) for row in rows), 1) for side in ("reference", "engine")
        },
    }
    edited = [row["edits"] for row in rows if "edits" in row]
    if edited:
        first = [value for entry in edited for value in entry["first_page_seconds"]]
        result["edits"] = {
            "papers": sum(entry["compared"] > 0 for entry in edited),
            "compared": sum(entry["compared"] for entry in edited),
            "equal": sum(entry["equal"] for entry in edited),
            "not_ended": sum(not entry["ended"] for entry in edited),
            "no_text": sum(entry["no_text"] for entry in edited),
            "incomplete": sum(entry["ended"] and not entry["complete"] and not entry["no_text"]
                              for entry in edited),
            "median_first_page_seconds": round(statistics.median(first), 3) if first else None,
        }
    return result


def markdown(result: dict) -> str:
    total = result["totals"]
    counts = ", ".join(f"{name.replace('_', ' ')} {count}" for name, count in total["results"].items() if count)
    lines = [
        "## TeX-compatible engine and pdfTeX", "",
        f"{total['papers']} papers: {counts}.",
        f"{total['different_pages']} of {total['pages']} compared pages differ. "
        f"The transcripts of {total['same_transcript']} papers and the auxiliary files of "
        f"{total['same_files']} are equal.",
        f"pdfTeX took {total['seconds']['reference']} s and the engine {total['seconds']['engine']} s.",
    ]
    if total.get("second_render_pages"):
        lines.append(
            f"MuPDF also checked {total['second_render_pages']} pages. "
            f"Reference PDF syntax errors beyond shared path diagnostics: {total['reference_stream_errors']}."
        )
    if "edits" in total:
        edited = total["edits"]
        lines.append(
            f"{edited['equal']} of {edited['compared']} edits in {edited['papers']} papers gave the result "
            f"of a clean run. {edited['incomplete']} edit runs were incomplete or failed. "
            f"{edited['not_ended']} timed out and {edited['no_text']} had no text to edit."
        )
    return "\n".join(lines) + "\n"


def failed(total: dict) -> bool:
    if not total["pages"] or any(total["results"][name] for name in ("different", "engine_failed", "timeout")):
        return True
    if "edits" in total:
        trials = total["edits"]
        return bool(trials["incomplete"] or not trials["compared"] or trials["equal"] != trials["compared"])
    return False


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--latexd", type=Path, required=True)
    parser.add_argument("--latexd-revision", help="full latexd commit SHA for a Git archive")
    parser.add_argument("--suite-revision", help="full suite commit SHA for a Git archive")
    parser.add_argument("--texrun", type=Path, help="example program of tex-engine (default: build it)")
    parser.add_argument("--editrun", type=Path, help="example program of tex-engine (default: build it)")
    parser.add_argument("--pdflatex", default="pdflatex")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--corpus", type=Path, help="fetched papers (default: the cache of the manifest)")
    parser.add_argument("--tier", choices=("smoke", "full"), default="smoke")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--shard-index", type=int, default=0)
    parser.add_argument("--shard-count", type=int, default=1)
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    parser.add_argument("--case-timeout", type=int, default=300, help="seconds for one run of one program")
    parser.add_argument("--edits", type=int, default=0, help="random edits of each paper")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts" / "engine-comparison.json")
    parser.add_argument("--no-fetch", action="store_true")
    args = parser.parse_args()
    if min(args.jobs, args.case_timeout) < 1 or args.edits < 0:
        parser.error("--jobs and --case-timeout must be positive, --edits must not be negative")
    return args


def make_format(texrun: Path, directory: Path) -> Path:
    status, _, output = call(
        [str(texrun), "--ini", "--epoch", EPOCH, "pdflatex.ini"], directory, 600
    )
    form = directory / "pdflatex.fmt"
    if status != 0 or not form.is_file() or not form.stat().st_size:
        raise RuntimeError(f"the engine made no LaTeX format: {output[-500:].decode(errors='replace')}")
    return form


def main() -> int:
    args = parse_arguments()
    try:
        manifest = read_manifest(args.manifest)
    except (OSError, ValueError, TypeError):
        # Validation itself can identify a paper, even before we know the purpose.
        raise SystemExit("Cannot read or validate the comparison manifest.") from None
    if manifest.get("purpose") != "holdout":
        return compare(args, manifest, holdout=False)

    if args.case or args.shard_index != 0 or args.shard_count != 1 or len(manifest["cases"]) != HOLDOUT_SIZE:
        sys.exit("A holdout paper is never measured alone. Use the entire set, see docs/holdout.md.")
    try:
        return compare(args, manifest, holdout=True)
    except Exception:
        # Worker exceptions and tool errors can include IDs, file names and text.
        raise SystemExit("Holdout comparison failed. Check the setup with development fixtures.") from None


def compare(args: argparse.Namespace, manifest: dict, *, holdout: bool) -> int:
    if holdout or args.case:
        args.tier = "full"
    args.corpus = (args.corpus or CACHE / ("holdout" if holdout else "corpus")).resolve()
    revisions = {
        "latexd": checkout_revision(args.latexd, args.latexd_revision),
        "suite": checkout_revision(ROOT, args.suite_revision),
    }
    if holdout and not all(revisions.values()):
        sys.exit("The holdout requires two clean checkouts or identified Git archives.")
    cases = select_shard(
        select_cases(manifest, args.tier, set(args.case)),
        args.shard_index, args.shard_count,
    )
    if not args.no_fetch:
        command = [
            sys.executable, str(SCRIPTS / "fetch_corpus.py"), "--manifest", str(args.manifest),
            "--output", str(args.corpus), "--tier", args.tier,
        ]
        for case in cases if args.case else ():
            command += ["--case", case["arxiv_id"]]
        subprocess.run(command, check=True, capture_output=holdout)
    if not args.texrun or (args.edits and not args.editrun):
        subprocess.run(
            ["cargo", "build", "--release", "--locked", "--manifest-path", str(args.latexd / "Cargo.toml"),
             "-p", "tex-engine", "--examples"],
            check=True, capture_output=holdout,
        )
    built = Path(os.environ.get("CARGO_TARGET_DIR", args.latexd / "target")) / "release" / "examples"
    args.texrun = (args.texrun or built / "texrun").resolve()
    args.editrun = (args.editrun or built / "editrun").resolve()
    with tempfile.TemporaryDirectory(prefix="engine-format-") as directory:
        form = make_format(args.texrun, Path(directory))

        def measure(case: dict) -> dict:
            row = run_case(case, args, form)
            if not holdout:
                row["arxiv_id"] = case["arxiv_id"]
                print(f"{row['arxiv_id']}: {row['result']}", flush=True)
            return row

        with ThreadPoolExecutor(args.jobs) as pool:
            rows = list(pool.map(measure, cases))
    result = {
        "schema": 1, "manifest_sha256": manifest_digest(manifest), "revisions": revisions,
        "passes": PASSES, "resolution": RESOLUTION, "totals": totals(rows),
    }
    if args.edits:
        result["edits"] = {"per_paper": args.edits, "seed": args.seed}
    if not holdout:
        result["papers"] = rows
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(markdown(result), end="")
    # The holdout is a measurement and not a gate.
    return int(not holdout and failed(result["totals"]))


if __name__ == "__main__":
    sys.exit(main())
