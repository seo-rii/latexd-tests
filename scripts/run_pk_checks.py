#!/usr/bin/env python3
"""Check browser PK generation with installed METAFONT and gftopk."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# Exercise short and long bounds, overhangs, descenders, white rows and holes.
PROBE = """mode_setup;
font_size 10pt#;
beginchar(1,6pt#,7pt#,0pt#);
  fill (0,0)--(w,0)--(w,h)--(0,h)--cycle;
endchar;
beginchar(65,8pt#,7pt#,2pt#);
  pickup pencircle scaled 1pt;
  draw (-w/4,-d)--(w/2,h)--(w,-d);
endchar;
beginchar(150,18pt#,6pt#,1pt#);
  fill (0,0)--(w,0)--(w,h)--(0,h)--cycle;
  unfill (w/4,h/4)--(3w/4,h/4)--(3w/4,3h/4)--(w/4,3h/4)--cycle;
endchar;
beginchar(255,8pt#,7pt#,2pt#);
  pickup pensquare scaled 1pt;
  draw (0,-d)--(w,-d);
  draw (0,h)--(w,h);
endchar;
end
"""
RESOLUTIONS = (300, 600, 720, 1200)
STANDARD = (
    ("cmr10", 128), ("cmss10", 128), ("cmbx10", 128), ("cmti10", 128),
    ("cmmi10", 128), ("cmsy10", 128), ("cmex10", 128), ("ecrm1000", 256),
    ("line10", 94), ("lasy10", 16),
)


def cases(installed: bool) -> list[tuple[str, int, int]]:
    jobs = [("pkprobe", dpi, 4) for dpi in RESOLUTIONS]
    if installed:
        jobs.extend((font, dpi, count) for font, count in STANDARD for dpi in (300, 600, 1200))
        jobs.extend(("cmtt10", dpi, 128) for dpi in (600, 720))
    return jobs


def run(command: list[str], root: Path, timeout: int) -> str:
    result = subprocess.run(
        command, cwd=root, timeout=timeout, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        env={
            **os.environ, "SOURCE_DATE_EPOCH": "946684800", "FORCE_SOURCE_DATE": "1",
            "MKTEXMF": "0", "openin_any": "p", "openout_any": "p",
        },
    )
    output = result.stdout.decode(errors="replace").strip()
    if result.returncode:
        raise RuntimeError(f"{Path(command[0]).name} exited with {result.returncode}: {output[-512:]}")
    return output


def check(pkcheck: Path, root: Path, font: str, dpi: int, expected: int, timeout: int) -> None:
    if font == "pkprobe":
        (root / "pkprobe.mf").write_text(PROBE, encoding="ascii")
    gf, pk = (f"{font}.{dpi}{suffix}" for suffix in ("gf", "pk"))
    run(["mf", "-interaction=nonstopmode", "-halt-on-error",
         rf"\mode:=ljfour; mag:={dpi}/600; nonstopmode; input {font}.mf"], root, timeout)
    if not (root / gf).stat().st_size:
        raise RuntimeError(f"empty {gf}")
    run(["gftopk", gf, pk], root, timeout)
    if not (root / pk).stat().st_size:
        raise RuntimeError(f"empty {pk}")
    count = run([str(pkcheck), gf, pk], root, timeout)
    if count != str(expected):
        raise RuntimeError(f"expected {expected} matching glyphs, got {count!r}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pkcheck", type=Path, required=True, help="the tex-engine-wasi pkcheck example")
    parser.add_argument("--installed", action="store_true", help="also check 32 installed font sizes")
    parser.add_argument("--timeout", type=int, default=30, help="seconds per command")
    args = parser.parse_args()
    if not args.pkcheck.is_file() or args.timeout <= 0:
        parser.error("supply a pkcheck executable and a positive timeout")
    jobs = cases(args.installed)
    passed = glyphs = 0
    for font, dpi, expected in jobs:
        try:
            with tempfile.TemporaryDirectory(prefix="browser-pk-") as temp:
                check(args.pkcheck.resolve(), Path(temp), font, dpi, expected, args.timeout)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            print(f"{font} at {dpi} dpi: {error}", file=sys.stderr)
        else:
            passed += 1
            glyphs += expected
    print(f"{passed}/{len(jobs)} fonts matched, {glyphs} glyphs")
    return int(passed != len(jobs))


if __name__ == "__main__":
    sys.exit(main())
