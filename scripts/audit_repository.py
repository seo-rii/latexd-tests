#!/usr/bin/env python3
from __future__ import annotations

import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MAX_TRACKED_FILE_BYTES = 1024 * 1024
MAX_COMPONENT_FIXTURE_BYTES = 16 * 1024
PROHIBITED_SUFFIXES = {
    ".bbl",
    ".cls",
    ".eps",
    ".gz",
    ".jpeg",
    ".jpg",
    ".pdf",
    ".png",
    ".ppm",
    ".ps",
    ".src",
    ".sty",
    ".svg",
    ".tar",
    ".tex",
    ".tgz",
}
PROHIBITED_MAGIC = {
    b"%PDF-": "PDF",
    b"\x1f\x8b": "gzip",
    b"\x89PNG\r\n\x1a\n": "PNG",
    b"\xff\xd8\xff": "JPEG",
}


def audit_repository(root: Path, tracked_paths: list[Path]) -> list[str]:
    findings: list[str] = []
    for relative in tracked_paths:
        path = root / relative
        if not path.is_file():
            continue
        with path.open("rb") as handle:
            prefix = handle.read(512)
        owned_component_source = (
            relative.suffix.lower() == ".tex"
            and relative.parent == Path("fixtures/components")
            and path.stat().st_size <= MAX_COMPONENT_FIXTURE_BYTES
            and b"SPDX-License-Identifier: MIT" in prefix
        )
        if relative.suffix.lower() in PROHIBITED_SUFFIXES and not owned_component_source:
            findings.append(f"paper-like artifact extension: {relative.as_posix()}")
        size = path.stat().st_size
        if size > MAX_TRACKED_FILE_BYTES:
            findings.append(f"tracked file exceeds {MAX_TRACKED_FILE_BYTES} bytes: {relative.as_posix()}")
        for magic, kind in PROHIBITED_MAGIC.items():
            if prefix.startswith(magic):
                findings.append(f"tracked {kind} artifact: {relative.as_posix()}")
        if len(prefix) >= 262 and prefix[257:262] == b"ustar":
            findings.append(f"tracked tar artifact: {relative.as_posix()}")
    return findings


def main() -> None:
    output = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=ROOT,
        check=True,
        stdout=subprocess.PIPE,
    ).stdout
    tracked = [Path(item.decode("utf-8")) for item in output.split(b"\0") if item]
    findings = audit_repository(ROOT, tracked)
    if findings:
        raise SystemExit("repository contains prohibited paper artifacts:\n" + "\n".join(findings))
    print(f"audited {len(tracked)} tracked files: no paper artifacts")


if __name__ == "__main__":
    main()
