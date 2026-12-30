#!/usr/bin/env python3
"""Compare the browser METAFONT interpreter against installed mf on synthetic programs."""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

from run_pk_checks import RESOLUTIONS, run

DRIVER = Path("web/apps/viewer/scripts/metafont-check.mts")

# The first two drawings use device coordinates. The frame and loop use
# physical units, so their raster changes with resolution while metrics stay put.
PROGRAMS = {
    "block": (1, """mode_setup;
font_size 10pt#;
beginchar("A",8pt#,7pt#,2pt#);
  fill (1,-2)--(6,-2)--(6,4)--(1,4)--cycle;
endchar;
end
"""),
    "mixed": (4, """mode_setup;
font_size 10pt#;
beginchar("G",8pt#,7pt#,2pt#);
  fill (-1,-2)--(6,-2)--(6,4)--(-1,4)--cycle;
  unfill (0,0)--(5,0)--(5,3)--(0,3)--cycle;
endchar;
beginchar("A",6pt#,5pt#,1pt#);
  pickup pencircle scaled 2;
  draw (0,0)--(5,0);
endchar;
beginchar("Z",0pt#,0pt#,0pt#); endchar;
beginchar("C",3.5pt#,2pt#,0pt#);
  italcorr 1.5pt#;
  fill (0,0)--(3,0)--(3,3)--cycle;
endchar;
end
"""),
    "frame": (1, """mode_setup;
font_size 10pt#;
u#:=1pt#; v#:=.5pt#;
define_pixels(u);
define_whole_pixels(v);
beginchar("A",6u#,4u#,2u#);
  z1=(0,-d); z2=(w,-d); x3=w; y3=h; z4=(0,h);
  fill z1--z2--z3--z4--cycle;
  unfill (v,0)--(w-v,0)--(w-v,h-v)--(v,h-v)--cycle;
  italcorr .25pt#;
endchar;
end
"""),
    "loop": (4, """mode_setup;
font_size 9.25pt#;
for c=68 downto 65:
  beginchar(c,(c-62)*1.25pt#,1.2pt#,0);
    for i=0 step 2 until 4:
      fill (i,0)--(i+1,0)--(i+1,h)--(i,h)--cycle;
    endfor
    fill (0,0)--(w,0)--(w,1)--(0,1)--cycle;
  endchar;
endfor
end
"""),
    "macros": (2, """mode_setup;
font_size 10pt#;
vardef padded(expr a) = a + 1pt# enddef;
def quadfill(expr a,b,c,e) = fill a--b--c--e--cycle; enddef;
def frame = quadfill(origin,(w,0),(w,h),(0,h)); enddef;
def stripe(expr p)(expr breadth) =
  quadfill(p,p+(breadth,0),p+(breadth,h),p+(0,h))
enddef;
beginchar(65,2padded(2pt#),padded(3pt#),0);
  frame;
endchar;
beginchar(66,padded(5pt#),padded(3pt#),0);
  for i=0 upto 2:
    stripe((3i,0))(i+1);
  endfor
endchar;
end
"""),
    "pen": (16, """mode_setup;
font_size 10pt#;
for i=1 upto 8:
  beginchar(i,8pt#,7pt#,2pt#);
    pickup pencircle scaled i;
    drawdot (0,0);
  endchar;
endfor
for i=1 upto 4:
  beginchar(i+10,8pt#,7pt#,2pt#);
    pickup pencircle scaled i;
    draw (1,3)--(1,-2);
  endchar;
  beginchar(i+20,8pt#,7pt#,2pt#);
    pickup pencircle scaled i;
    draw (-2,1)--(3,1);
  endchar;
endfor
end
"""),
    "curves": (4, """mode_setup;
font_size 10pt#;
beginchar("A",8pt#,7pt#,2pt#);
  fill origin..controls (2,2) and (4,4)..(6,6)--(0,6)--cycle;
endchar;
beginchar("B",8pt#,7pt#,2pt#);
  fill origin..controls (0,8) and (8,8)..(8,0)--cycle;
endchar;
beginchar("C",8pt#,7pt#,2pt#);
  fill origin--(8,0)..controls (4,8)..cycle;
endchar;
beginchar("D",8pt#,7pt#,2pt#);
  fill origin..controls (0,8) and (8,8)..(8,0)..controls (8,-8) and (0,-8)..cycle;
endchar;
end
"""),
    "smooth": (4, """mode_setup;
font_size 10pt#;
beginchar("A",8pt#,7pt#,2pt#);
  fill origin..(4,4)..(8,0)--cycle;
endchar;
beginchar("B",8pt#,7pt#,2pt#);
  fill origin..(4,6)..(8,0)--cycle;
endchar;
beginchar("C",8pt#,7pt#,2pt#);
  fill origin..(4,4)..(8,0)..(4,-4)..cycle;
endchar;
beginchar("D",8pt#,7pt#,2pt#);
  fill origin..(4,6)..(8,0)..(4,-6)..cycle;
endchar;
end
"""),
    "tension": (4, """mode_setup;
font_size 10pt#;
beginchar("A",8pt#,7pt#,2pt#);
  fill origin..tension 1.5..(4,4)..tension 1.5..(8,0)--cycle;
endchar;
beginchar("B",8pt#,7pt#,2pt#);
  fill origin..tension 2..(4,4)..tension 2..(8,0)--cycle;
endchar;
beginchar("C",8pt#,7pt#,2pt#);
  fill origin..tension 1.5..(4,4)..tension 1.5..(8,0)
    ..tension 1.5..(4,-4)..tension 1.5..cycle;
endchar;
beginchar("D",8pt#,7pt#,2pt#);
  fill origin..tension 1 and 2..(4,6)..tension 2 and 1..(8,0)--cycle;
endchar;
end
"""),
    "parameters": (2, """mode_setup;
font_size 10pt#;
def locate(suffix $)(expr coordinate) = z$=coordinate enddef;
def corners(suffix a,b)(expr delta) = b:=a+delta enddef;
def polygondemo(text edge) = fill edge--cycle enddef;
def install(expr amount) =
  vardef offsetpoint(expr v) = v+amount enddef;
enddef;
install(2);
beginchar("A",8pt#,7pt#,2pt#);
  locate(1)(origin); locate([1+1])((offsetpoint(4),0));
  locate(tip)((6,4));
  x4:=0; corners(x4,y4)(4);
  polygondemo(z1--z2--z.tip--z4);
endchar;
install(4);
beginchar("B",8pt#,7pt#,2pt#);
  polygondemo(origin--(8,0)--(8,offsetpoint(1))--(0,5));
endchar;
end
"""),
    "directions": (4, """mode_setup;
font_size 10pt#;
beginchar("A",8pt#,7pt#,2pt#);
  fill origin{up}..{right}(4,4)..{down}(8,0)--cycle;
endchar;
beginchar("B",8pt#,7pt#,2pt#);
  fill origin{dir 90}..(4,4){1,0}..(8,0)..(4,-4)..cycle;
endchar;
beginchar("C",8pt#,7pt#,2pt#);
  fill origin{curl 1}..(4,6)..{curl 1}(8,0)--cycle;
endchar;
beginchar("D",8pt#,7pt#,2pt#);
  fill origin..(4,4){curl 0}..(8,0)--cycle;
endchar;
end
"""),
    "slopes": (128, """mode_setup;
font_size 10pt#;
for a=1 upto 8:
  for b=1 upto 8:
    beginchar((a-1)*8+b,8pt#,7pt#,2pt#);
      fill (0,0)--(a,0)--(a,b)--cycle;
    endchar;
    beginchar(64+(a-1)*8+b,8pt#,7pt#,2pt#);
      fill (0,0)--(a,0)--(0,b)--cycle;
    endchar;
  endfor
endfor
end
"""),
}


def check(driver: Path, pkcheck: Path, root: Path, name: str, dpi: int, timeout: int) -> None:
    expected, source = PROGRAMS[name]
    (root / "probe.mf").write_text(source, encoding="ascii")
    # Run the browser code before mf creates a TFM or GF.
    run(["node", "--experimental-strip-types", str(driver), "probe.mf", str(dpi), "browser"],
        root, timeout)
    run(["mf", "-interaction=nonstopmode", "-halt-on-error",
         rf"\mode:=ljfour; mag:={dpi}/600; nonstopmode; input probe.mf"], root, timeout)
    reference = (root / "probe.tfm").read_bytes()
    generated = (root / "browser.tfm").read_bytes()
    if not reference or generated != reference:
        offset = next((i for i, (a, b) in enumerate(zip(reference, generated)) if a != b),
                      min(len(reference), len(generated)))
        raise RuntimeError(f"TFM mismatch at byte {offset} (mf {len(reference)}, browser {len(generated)})")
    gf, pk = f"probe.{dpi}gf", f"browser.{dpi}pk"
    for file in (gf, pk):
        if not (root / file).stat().st_size:
            raise RuntimeError(f"empty {file}")
    count = run([str(pkcheck), gf, pk], root, timeout)
    if count != str(expected):
        raise RuntimeError(f"expected {expected} matching glyphs, got {count!r}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--latexd", type=Path, required=True, help="path to a latexd checkout")
    parser.add_argument("--pkcheck", type=Path, required=True, help="the tex-engine-wasi pkcheck example")
    parser.add_argument("--timeout", type=int, default=30, help="seconds per command")
    parser.add_argument("--slopes", action="store_true", help="also compare 128 small integer triangles per dpi")
    args = parser.parse_args()
    driver = (args.latexd / DRIVER).resolve()
    if not driver.is_file() or not args.pkcheck.is_file() or args.timeout <= 0:
        parser.error("supply a latexd checkout, a pkcheck executable and a positive timeout")
    passed = glyphs = 0
    jobs = [name for name in PROGRAMS if args.slopes or name != "slopes"]
    total = len(jobs) * len(RESOLUTIONS)
    for name in jobs:
        expected, _ = PROGRAMS[name]
        for dpi in RESOLUTIONS:
            try:
                with tempfile.TemporaryDirectory(prefix="browser-mf-") as temp:
                    check(driver, args.pkcheck.resolve(), Path(temp), name, dpi, args.timeout)
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                print(f"{name} at {dpi} dpi: {error}", file=sys.stderr)
            else:
                passed += 1
                glyphs += expected
    print(f"{passed}/{total} fonts matched TFM bytes and decoded PK, {glyphs} glyphs")
    return int(passed != total)


if __name__ == "__main__":
    sys.exit(main())
