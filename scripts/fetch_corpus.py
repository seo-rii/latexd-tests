#!/usr/bin/env python3
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import shutil
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath

from manifest import read_manifest, select_cases, select_shard


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = ROOT / "corpus" / "famous-arxiv-non-cc0.json"
DEFAULT_OUTPUT = Path.home() / ".cache" / "latexd-tests" / "corpus"
USER_AGENT = "latexd-tests/0.1 (+https://github.com/seo-rii/latexd-tests)"
MAX_DOWNLOAD_BYTES = 128 * 1024 * 1024
MAX_EXTRACTED_BYTES = 256 * 1024 * 1024
MAX_MEMBER_BYTES = 64 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 10_000


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_download(url: str, target: Path, expected_sha256: str, force: bool) -> bool:
    if target.exists() and not force:
        if sha256(target) == expected_sha256:
            return False
        target.unlink()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.unlink(missing_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    last_error: Exception | None = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=120) as response, temporary.open("wb") as output:
                copied = 0
                while chunk := response.read(1024 * 1024):
                    copied += len(chunk)
                    if copied > MAX_DOWNLOAD_BYTES:
                        raise ValueError(f"download exceeds {MAX_DOWNLOAD_BYTES} bytes: {url}")
                    output.write(chunk)
            break
        except (OSError, urllib.error.URLError) as error:
            last_error = error
            temporary.unlink(missing_ok=True)
            if attempt == 3:
                raise RuntimeError(f"failed to download {url}: {last_error}") from last_error
            time.sleep(3 * (attempt + 1))
    actual = sha256(temporary)
    if actual != expected_sha256:
        temporary.unlink(missing_ok=True)
        raise ValueError(f"SHA-256 mismatch for {url}: expected {expected_sha256}, got {actual}")
    temporary.replace(target)
    return True


def safe_extract(source: Path, target: Path, toplevel: str, force: bool) -> None:
    marker = target / ".latexd-tests-source-sha256"
    source_digest = sha256(source)
    if target.exists() and marker.exists() and marker.read_text(encoding="ascii").strip() == source_digest and not force:
        if (target / toplevel).is_file():
            return
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)

    try:
        archive = tarfile.open(source, mode="r:*")
    except tarfile.TarError:
        archive = None
    if archive is None:
        try:
            with gzip.open(source, "rb") as compressed:
                payload = compressed.read(MAX_MEMBER_BYTES + 1)
        except (gzip.BadGzipFile, EOFError, OSError):
            with source.open("rb") as raw:
                payload = raw.read(MAX_MEMBER_BYTES + 1)
        if len(payload) > MAX_MEMBER_BYTES:
            raise ValueError("single-file source exceeds extraction limit")
        output = target / Path(toplevel).name
        output.write_bytes(payload)
    else:
        with archive:
            total = 0
            for index, member in enumerate(archive):
                if index >= MAX_ARCHIVE_MEMBERS:
                    raise ValueError("archive exceeds member-count limit")
                relative = PurePosixPath(member.name)
                if relative.is_absolute() or ".." in relative.parts:
                    raise ValueError(f"unsafe archive member path: {member.name}")
                if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                    raise ValueError(f"unsupported archive member type: {member.name}")
                if member.size > MAX_MEMBER_BYTES:
                    raise ValueError(f"archive member exceeds size limit: {member.name}")
                total += member.size
                if total > MAX_EXTRACTED_BYTES:
                    raise ValueError("archive exceeds total extraction limit")
                destination = target.joinpath(*relative.parts)
                if member.isdir():
                    destination.mkdir(parents=True, exist_ok=True)
                    continue
                if not member.isfile():
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                extracted = archive.extractfile(member)
                if extracted is None:
                    raise ValueError(f"failed to read archive member: {member.name}")
                with extracted, destination.open("wb") as output:
                    shutil.copyfileobj(extracted, output)
    if not (target / toplevel).is_file():
        raise ValueError(f"declared toplevel was not extracted: {toplevel}")
    marker.write_text(source_digest + "\n", encoding="ascii")


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch and verify remote-only paper artifacts.")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--tier", choices=("smoke", "full"), default="smoke")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--shard-index", type=int, default=0)
    parser.add_argument("--shard-count", type=int, default=1)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--source-only", action="store_true")
    parser.add_argument("--delay", type=float, default=3.0)
    args = parser.parse_args()

    payload = read_manifest(args.manifest)
    cases = select_cases(payload, args.tier, set(args.case))
    cases = select_shard(cases, args.shard_index, args.shard_count)
    args.output.mkdir(parents=True, exist_ok=True)
    for index, case in enumerate(cases):
        arxiv_id = str(case["arxiv_id"])
        version = str(case["version"])
        pinned = f"{arxiv_id}{version}"
        print(f"fetching {pinned}: {case['title']}", flush=True)
        raw_source = args.output / "raw" / f"{pinned}.src"
        downloaded_source = ensure_download(
            str(case["source_url"]), raw_source, str(case["source_sha256"]), args.force
        )
        if downloaded_source and args.delay:
            time.sleep(args.delay)
        downloaded_pdf = False
        pdf: Path | None = None
        if not args.source_only:
            if "pdf_url" not in case or "pdf_sha256" not in case:
                raise ValueError(
                    "selected manifest does not declare PDF artifacts; use --source-only"
                )
            pdf = args.output / "pdfs" / f"{arxiv_id}.pdf"
            downloaded_pdf = ensure_download(
                str(case["pdf_url"]), pdf, str(case["pdf_sha256"]), args.force
            )
        safe_extract(raw_source, args.output / "sources" / arxiv_id, str(case["toplevel"]), args.force)
        receipt = {
            "arxiv_id": arxiv_id,
            "version": version,
            "source_sha256": sha256(raw_source),
            "redistribution": "remote_only",
        }
        if pdf is not None:
            receipt["pdf_sha256"] = sha256(pdf)
        receipt_path = args.output / "receipts" / f"{pinned}.json"
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        receipt_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        if downloaded_pdf and args.delay and index + 1 < len(cases):
            time.sleep(args.delay)
    print(f"verified {len(cases)} cases in {args.output}")


if __name__ == "__main__":
    main()
