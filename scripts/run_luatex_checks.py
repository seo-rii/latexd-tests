#!/usr/bin/env python3
"""Compare LuaTeX and texrun on INITEX jobs, local Lua modules and TeX formats."""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pdf_diff import GrayscaleRaster
from run_engine_comparison import DARK, EPOCH, call, decode, pictures, same_picture


# Bare LuaTeX needs its extended primitives enabled. Use the same source on
# engines where they are already available.
PRIMITIVES = r"""\catcode123=1
\catcode125=2
\ifx\outputmode\undefined
  \directlua{tex.enableprimitives('',tex.extraprimitives())}
\fi
"""
PDF_SETUP = r"""\outputmode=1
\pagewidth=240bp \pageheight=180bp
\font\rm=cmr10 at 18pt \rm
\immediate\openout1=result.txt
"""


@dataclass(frozen=True)
class Case:
    name: str
    body: str
    lines: tuple[str, ...]
    markers: tuple[str, ...]
    format_input: str | None = None
    files: tuple[tuple[str, str], ...] = ()


CASES = (
    Case(
        "product",
        r"""\def\factor{6}
\count17=7
\count18=\directlua{
  local n=\factor*\the\count17
  texio.write_nl("LUA-CHECK["..n.."]")
  tex.sprint(tostring(n))
}\relax
\immediate\write1{Product \the\count18}
\shipout\hbox{Product \the\count18}
""",
        ("Product 42",), ("42",),
    ),
    Case(
        "state",
        r"""\count17=\directlua{
  total=11
  texio.write_nl("LUA-CHECK["..total.."]")
  tex.sprint(tostring(total))
}\relax
\immediate\write1{Total \the\count17}
\shipout\hbox{Total \the\count17}
\count17=\directlua{
  total=total*3+1
  texio.write_nl("LUA-CHECK["..total.."]")
  tex.sprint(tostring(total))
}\relax
\immediate\write1{Total \the\count17}
\shipout\hbox{\kern24pt Total \the\count17}
""",
        ("Total 11", "Total 34"), ("11", "34"),
    ),
    Case(
        "registers",
        r"""\count2=4 \dimen3=2pt
{\hsize=12pt \language=3
\directlua{
  local last=font.max()
  local path=assert(kpse.lookup("cmr10",{format="tfm"}))
  assert(string.sub(path,-9)=="cmr10.tfm")
  local face=font.read_tfm("cmr10",tex.get("hsize"))
  local a=face.characters[65]
  assert(font.max()==last and tex.get("language")==3)
  texio.write_nl("LUA-CHECK[metrics "..face.size.." "..a.width.." "..a.height.." "..face.parameters.quad.."]")
}}
{\directlua{
  tex.count[2]=tex.count[2]*3
  tex.dimen[3]=tex.dimen[3]+3*65536
  texio.write_nl("LUA-CHECK["..tex.count[2]..","..tex.dimen[3].."]")
}
\immediate\write1{Local \the\count2, \the\dimen3}
\shipout\hbox{Local \the\count2, \the\dimen3}}
{\directlua{
  tex.setcount("global",2,tex.count[2]+9)
  tex.setdimen("global",3,tex.dimen[3]*2)
}}
\directlua{texio.write_nl("LUA-CHECK["..tex.count[2]..","..tex.dimen[3].."]")}
\immediate\write1{Global \the\count2, \the\dimen3}
\shipout\hbox{Global \the\count2, \the\dimen3}
""",
        ("Local 12, 5.0pt", "Global 13, 4.0pt"),
        ("metrics 786432 589825 537394 786434", "12,327680", "13,262144"),
    ),
    Case(
        "nodes",
        r"""\setbox0=\hbox{\directlua{
  local f=font.current()
  texio.write_nl("LUA-CHECK[font "..f.."]")
  local function letter(c)
    local g=node.new("glyph")
    g.font=f
    g.char=c
    node.write(g)
  end
  letter(65)
  local k=node.new("kern")
  k.kern=8*65536
  node.write(k)
  letter(66)
  local s=node.new("glue")
  s.width=8*65536
  node.write(s)
  letter(67)
  local p=node.new("penalty")
  p.penalty=123
  node.write(p)
}\global\count17=\lastpenalty}
\immediate\write1{A B C \the\count17}
\shipout\hbox{\box0\kern8pt \the\count17}
""",
        ("A B C 123",), ("font 1",),
    ),
    Case(
        "functions",
        r"""\directlua name {setup} {
  lua.get_functions_table()[27]=function(n)
    texio.write_nl("term","LUA-CHECK[terminal only]")
    texio.write_nl("log","LUA-CHECK[함수 "..n.."]")
    tex.print("Counter")
    tex.sprint(n)
  end
}
\edef\caption{\luafunction27}
\immediate\write1{\caption}
\shipout\hbox{\caption}
""",
        ("Counter 27",), ("함수 27",),
    ),
    Case(
        "deferred",
        r"""\directlua{
  local f=lua.get_functions_table()
  f[7]=function(n) tex.sprint("Slot "..n) end
  f[9]=function(n) tex.count[17]=n end
  copies=0
}
\luadef\label=7
{\global\protected\luadef\setnumber=9}
\edef\invoke{\setnumber}
\edef\text{\label}
\edef\offset{\pdfvariable horigin}
\offset=8pt
\count17=3
\setbox1=\hbox{\text\latelua{
  copies=copies+1
  texio.write_nl("LUA-CHECK[copy "..copies.." "..(\the\count17).."]")
}}
\setbox2=\hbox{\latelua{error("unshipped")}}
\invoke
\immediate\write1{\text}
\shipout\copy1
\count17=13
\immediate\write1{\text}
\shipout\box1
\directlua{texio.write_nl("LUA-CHECK[total "..copies.."]")}
""",
        ("Slot 7", "Slot 7"), ("copy 1 9", "copy 2 13", "total 2"),
    ),
    Case(
        "filters",
        r"""\setbox0=\hbox{AB}
\directlua{
  callback.register("hpack_filter",function(head,group,size,packing,direction)
    assert(group=="hbox" and packing=="additional" and direction=="TLT")
    local k=head.next
    assert(head.char==65 and k.next.char==66 and k.id==node.id("kern"))
    assert(k.subtype==1 and k.kern==65536)
    k.kern=0
    texio.write_nl("LUA-CHECK[kern removed]")
    return head
  end)
}
\setbox1=\hbox{A\kern1pt B}
\ifdim\wd0=\wd1\else\errmessage{kern change missing}\fi
\directlua{
  callback.register("hpack_filter",nil)
  callback.register("pre_linebreak_filter",function(head,group)
    assert(group=="" and head.id==node.id("local_par"))
    for p in node.traverse_id(node.id("penalty"),head) do
      if p.penalty==123 then
        p.penalty=-10000
        texio.write_nl("LUA-CHECK[forced break]")
      end
    end
    return head
  end)
}
\hsize=60pt \rightskip=0pt plus 1fil \parfillskip=0pt plus 1fil
\setbox2=\vbox{\noindent A\penalty123 B\par\global\count5=\prevgraf}
\directlua{texio.write_nl("LUA-CHECK[lines "..tex.count[5].."]")}
\immediate\write1{AB}
\shipout\box1
""",
        ("AB",),
        ("kern removed", "forced break", "lines 2"),
    ),
    Case(
        "callbacks",
        r"""\directlua{
  local n=0
  callback.register("start_page_number",function()
    n=n+1
    texio.write_nl("LUA-CHECK[start "..n.."]")
  end)
  callback.register("finish_pdfpage",function(ispage)
    texio.write_nl("LUA-CHECK[finish "..n.." "..tostring(ispage).."]")
  end)
  callback.register("stop_page_number",function()
    texio.write_nl("LUA-CHECK[stop "..n.."]")
  end)
  callback.register("stop_run",function()
    texio.write_nl("LUA-CHECK[done "..n.."]")
  end)
}
\immediate\write1{Page 1}
\shipout\hbox{Page 1}
\immediate\write1{Page 2}
\shipout\hbox{Page 2}
""",
        ("Page 1", "Page 2"),
        ("start 1", "finish 1 true", "stop 1", "start 2", "finish 2 true", "stop 2", "done 2"),
    ),
)


SCANNERS = Case(
    "scanners",
    r"""\catcode35=6
\def\drop#1{}
\edef\pushed{\directlua{
  token.put_next(token.create("drop"))
  token.put_next({token.create("expandafter"),token.create("relax")})
  assert(token.scan_token().csname=="relax")
  token.put_next(token.new(55,12))
  token.put_next(token.new(51,12))
  tex.sprint(token.scan_int())
}{ignored}X}
\directlua{texio.write_nl("LUA-CHECK[pushed \pushed]")}
\countdef\total=17
\dimendef\offset=18
\total=5 \offset=2pt
\def\space{ }
\def\word{Score}
\def\factor{7}
\directlua{
  lua.get_functions_table()[27]=function()
    local miss=token.scan_keyword("length")
    local hit=token.scan_keyword("label")
    local label=token.scan_string()
    local factor=token.scan_int()
    texio.write_nl("LUA-CHECK["..tostring(miss)..","..tostring(hit)..","..label..","..factor.."]")
    tex.setcount("global","total",tex.count["total"]*factor)
    tex.dimen["offset"]=tex.getdimen("offset")+65536
    tex.sprint(label)
  end
}
\luadef\readargs=27
{\edef\caption{\readargs LaBeL{\word}+\factor}
\directlua{texio.write_nl("LUA-CHECK["..tex.getcount("total")..","..tex.dimen["offset"].."]")}
\immediate\write1{\caption\space\the\total, \the\offset}
\shipout\hbox{\caption\space\the\total, \the\offset}}
\directlua{texio.write_nl("LUA-CHECK["..tex.count["total"]..","..tex.getdimen("offset").."]")}
""",
    ("Score 35, 3.0pt",), ("pushed 37X", "false,true,Score,7", "35,196608", "35,131072"),
)


MODULES = Case(
    "modules",
    r"""\edef\first{\directlua{
  assert(package.loaded.helper==nil and package.loaded["localpkg.nested"]==nil)
  saved=require("helper")
  tex.sprint(saved.label())
}}
\immediate\write1{\first}
\shipout\hbox{\first}
\edef\second{\directlua{
  local helper=require("helper")
  local nested=require("localpkg.nested")
  assert(helper==saved and nested==saved.counter)
  assert(package.loaded.helper==helper)
  assert(package.loaded["localpkg.nested"]==nested)
  texio.write_nl("LUA-CHECK[shared "..nested.value.."]")
  tex.sprint(helper.label())
}}
\immediate\write1{\second}
\shipout\hbox{\second}
""",
    ("Module 21", "Module 22"), ("nested", "helper", "shared 21"),
    files=(
        ("helper.lua", """local counter = require("localpkg.nested")
texio.write_nl("LUA-CHECK[helper]")
local function label()
  counter.value = counter.value + 1
  return "Module " .. counter.value
end
return { counter = counter, label = label }
"""),
        ("localpkg/nested.lua", """texio.write_nl("LUA-CHECK[nested]")
return { value = 20 }
"""),
    ),
)


PLAIN = Case(
    "plain",
    r"""\storednumber=\directlua{
  texio.write_nl("LUA-CHECK[global "..tostring(dumpvalue).."]")
  local f=assert(lua.getbytecode(7))
  local factor=f()
  assert(factor==4)
  tex.sprint(tostring(factor*\the\storednumber))
}\relax
\immediate\write1{\storedlabel}
\shipout\hbox{\storedlabel}
""",
    ("Restored 36",), ("global nil",),
    format_input="plaincheck.tex",
    files=(("plaincheck.tex", PRIMITIVES + r"""\input plain
\newcount\storednumber
\storednumber=\directlua{dumpvalue=9 tex.sprint(tostring(dumpvalue))}\relax
\def\storedlabel{Restored \the\storednumber}
\directlua{
  callback.register("pre_dump",function()
    local f=assert(load("return 4"))
    lua.setbytecode(7,f)
  end)
}
\dump
"""),),
)


LUATEX_FORMAT = Case(
    "luatex-format",
    r"""\newcount\answer
\answer=\directlua{tex.sprint(6*7)}\relax
\directlua{texio.write_nl("LUA-CHECK[\fmtname\space\the\answer]")}
\immediate\write1{Format \the\answer}
\shipout\hbox{Format \the\answer}
""",
    ("Format 42",), ("plain 42",),
    format_input="luatex.ini",
)


LTLUATEX = Case(
    "ltluatex",
    r"""\input ltluatex.tex
\newattribute\myattr
\myattr=42
\directlua{
  assert(type(luatexbase)=="table")
  local attr=token.create("myattr")
  assert(attr.cmdname=="assign_attr")
  texio.write_nl("LUA-CHECK["..attr.cmdname.."]")
  lua.get_functions_table()[27]=function(n) tex.sprint(n) end
  token.set_lua("fromlua",27,"global")
}
\immediate\write1{Attribute \the\myattr, slot \fromlua}
\shipout\hbox{Attribute \the\myattr, slot \fromlua}
""",
    ("Attribute 42, slot 27",), ("assign_attr",),
    format_input="luatex.ini",
)


EXPL3 = Case(
    "expl3",
    r"""\input ltluatex.tex
\directlua{
  require("expl3")
  assert(token.is_defined("tex_strcmp:D"))
  texio.write_nl("LUA-CHECK[comparison ready]")
}
\expandafter\let\expandafter\compare\csname tex_strcmp:D\endcsname
\def\word{same}
\edef\answers{\compare{x}{z}, \compare{ab}{a}, \compare{same}{\word}}
\immediate\write1{Order \answers}
\shipout\hbox{Order \answers}
""",
    ("Order -1, 1, 0",), ("comparison ready",),
    format_input="luatex.ini",
)


# This job exercises the installed LPeg grammar, independently of format
# loading and font selection. The module entry point is not invoked.
LUAOTFLOAD = r"""\catcode123=1
\catcode125=2
\directlua{
  assert(require("luaotfload"))
  assert(require("luaotfload-main"))
  assert(require("lualibs"))
  assert(require("luaotfload-parsers")())
  local p=luaotfload.parsers.font_request
  local r=lpeg.match(p,"file:lmroman10-regular.otf:mode=node;script=latn;+liga")
  assert(r.lookup=="file" and r.name=="lmroman10-regular.otf")
  assert(r.features.mode=="node" and r.features.script=="latn" and r.features.liga==true)
  texio.write_nl("LUA-CHECK["..r.lookup.." "..r.name.." "..r.features.mode.." "..r.features.script.." "..tostring(r.features.liga).."]")
  r=lpeg.match(p,"name:Latin Modern Roman:mode=harf")
  assert(r.lookup=="name" and r.name=="Latin Modern Roman" and r.features.mode=="harf")
  local fold=require("lua-uni-case").casefold
  assert(fold(r.name)=="latin modern roman")
  assert(fold(utf8.char(931,972,962))==utf8.char(963,972,963))
  texio.write_nl("LUA-CHECK["..r.lookup.." "..r.name.." "..r.features.mode.."]")
  r=lpeg.match(p,"[demo.otf]:+kern")
  assert(r.lookup=="path" and r.name=="demo.otf" and r.features.kern==true)
  texio.write_nl("LUA-CHECK["..r.lookup.." "..r.name.." "..tostring(r.features.kern).."]")
}
\end
"""


def run_tex(command: list[str], directory: Path, filename: str, timeout: int) -> bytes:
    status, _, output = call([*command, filename], directory, timeout)
    transcript = (directory / filename).with_suffix(".log")
    if status is None:
        raise RuntimeError(f"{filename} timed out after {timeout}s")
    if status != 0:
        if transcript.is_file():
            # A failed dump can still print a long list of fonts after the first error.
            output += b"\n" + transcript.read_bytes()
        error = re.search(rb"^! ", output, re.MULTILINE)
        excerpt = output[error.start():error.start() + 512] if error else output[-512:]
        raise RuntimeError(f"exit {status} in {filename}: {excerpt.decode(errors='replace').strip()}")
    return output


def dump_format(command: list[str], directory: Path, filename: str, timeout: int) -> tuple[Path, bytes]:
    output = run_tex(command, directory, filename, timeout)
    fmt = (directory / filename).with_suffix(".fmt")
    if not fmt.is_file() or not fmt.stat().st_size:
        raise RuntimeError(f"missing or empty {fmt.name}")
    return fmt, output


LUALATEX_BOOT = r"""\makeatletter
\message{LUA-CHECK[LaTeX \fmtversion]}
\directlua{texio.write_nl("LUA-CHECK[answer "..tostring(6*7).."]")}
\@@end
"""


# Probe the format's own startup hooks without requiring the package in
# the test body or typesetting an article through its font callbacks.
LUAOTFLOAD_BOOT = r"""\makeatletter
\directlua{
  texio.write_nl("LUA-CHECK[fonts "..type(fonts).." "..type(luaotfload).." "..type(luaotfload.parsers).."]")
  for _,n in ipairs({"pre_linebreak_filter","hpack_filter","glyph_stream_provider","define_font"}) do
    texio.write_nl("LUA-CHECK["..n.." "..type(callback.find(n)).."]")
  end
  local r=lpeg.match(luaotfload.parsers.font_request,"file:lmroman10-regular.otf:mode=node;script=latn;+liga")
  texio.write_nl("LUA-CHECK["..r.lookup.." "..r.name.." "..r.features.mode.."]")
}
\font\metricface=cmr10 at 12pt\relax
\directlua{
  local face=font.getfont(font.id("metricface"))
  local a=face.characters[65]
  texio.write_nl("LUA-CHECK[metrics "..face.name.." "..face.size.." "..a.width.." "..a.height.." "..face.parameters.quad.."]")
}
\metricface
\setbox0=\hbox{AV office}
\directlua{texio.write_nl("LUA-CHECK[box \number\wd0]")}
\everypar{}\let\par\@@par
\hsize=64pt \rightskip=0pt plus 1fil
\setbox1=\vbox{\noindent AV office AV office AV office\par\global\count10=\prevgraf}
\directlua{texio.write_nl("LUA-CHECK[paragraph \the\count10,\number\ht1,\number\dp1]")}
"""

# Ask the installed package to read the face, independently of the
# engine's native shaper. The font is not installed in TeX by this call.
LUAOTFLOAD_FACE = r"""\directlua{
  local request="file:lmroman10-regular.otf:mode=node;script=latn;+liga"
  local loader=assert(callback.find("define_font"))
  local face=assert(loader(request,655360,font.max()+1))
  if type(face)=="number" then face=font.getfont(face) end
  local count=0
  for c,g in pairs(face.characters) do count=count+1 end
  texio.write_nl("LUA-CHECK[otf "..face.psname.." "..face.format.." "..face.size.." "..count.."]")
  local function sp(n) return math.floor((n or 0)+0.5) end
  for _,code in ipairs({65,86,233,64259}) do
    local g=assert(face.characters[code])
    texio.write_nl("LUA-CHECK[glyph "..code.." "..g.index.." "..sp(g.width).." "..sp(g.height).." "..sp(g.depth).."]")
  end
}
"""


LUALATEX_ARTICLE = r"""\documentclass{article}
\begin{document}
\directlua{texio.write_nl("LUA-CHECK[article 42]")}
Hello, LuaLaTeX! Answer \directlua{tex.sprint(6*7)}.
\end{document}
"""


LUALATEX_TWOPAGE = r"""\documentclass{article}
\begin{document}
\section{Second pass}\label{sec:test}
A local module returns \directlua{tex.sprint(require("localmod").value())}.
The equation is \(x^2 + y^2 = z^2\).
\newpage
\section{References}
See Section~\ref{sec:test} on page~\pageref{sec:test}.
The module now returns \directlua{tex.sprint(require("localmod").value())}.
\end{document}
"""

LOCAL_MODULE = """local count=0
return {value=function() count=count+1 return 40+count end}
"""


def lualatex_log(path: Path, output: bytes, *, engine: bool, expect_pages: bool = False) -> str:
    if engine and re.findall(rb"\bhistory (\d+)\s*$", output, re.MULTILINE) != [b"0"]:
        raise RuntimeError(f"expected a spotless texrun job for {path.name} (history 0)")
    log = path.read_text(encoding="utf-8", errors="replace")
    if re.search(r"^! ", log, re.MULTILINE):
        raise RuntimeError(f"TeX error in {path.name}")
    if expect_pages:
        if "no pages of output" in log.lower():
            raise RuntimeError(f"expected a page for {path.name}")
    elif "no pages of output" not in log.lower() or any(path.parent.glob("*.pdf")) or any(path.parent.glob("*.dvi")):
        raise RuntimeError(f"expected no pages for {path.name}")
    return log


def luaotfload_requests(init: list[str], directory: Path, timeout: int, *, engine: bool) -> None:
    directory.mkdir()
    (directory / "requests.tex").write_text(LUAOTFLOAD, encoding="ascii")
    command = [*init, "--lua-large-modules"] if engine else init
    output = run_tex(command, directory, "requests.tex", timeout)
    log = lualatex_log(directory / "requests.log", output, engine=engine)
    markers = re.findall(r"^LUA-CHECK\[([^\]\n]*)\]", log, re.MULTILINE)
    expected = ["file lmroman10-regular.otf node latn true", "name Latin Modern Roman harf", "path demo.otf true"]
    if markers != expected:
        raise RuntimeError(f"expected luaotfload requests {expected}, got {markers}")


def luaotfload_boot(
    restore: list[str], directory: Path, timeout: int, *, engine: bool, opentype: bool = False,
) -> None:
    command = restore.copy()
    if engine:
        command.insert(command.index("--"), "--lua-large-modules")
    source = LUAOTFLOAD_BOOT + (LUAOTFLOAD_FACE if opentype else "") + "\\@@end\n"
    (directory / "fontboot.tex").write_text(source, encoding="ascii")
    output = run_tex(command, directory, "fontboot.tex", timeout)
    log = lualatex_log(directory / "fontboot.log", output, engine=engine)
    markers = re.findall(r"^LUA-CHECK\[([^\]\n]*)\]", log, re.MULTILINE)
    expected = [
        "fonts table table table", "pre_linebreak_filter function", "hpack_filter function",
        "glyph_stream_provider function", "define_font function", "file lmroman10-regular.otf node",
        "metrics cmr10 786432 589825 537394 786434", "box 3102043",
        "paragraph 3,1638399,0",
    ]
    if opentype:
        expected.extend([
            "otf LMRoman10-Regular opentype 655360 821",
            "glyph 65 27 491520 469238 0",
            "glyph 86 111 491520 447611 14418",
            "glyph 233 251 290980 457441 7209",
            "glyph 64259 123 545915 462029 0",
        ])
    if markers != expected:
        raise RuntimeError(f"expected luaotfload startup {expected}, got {markers}")


def lualatex_format(
    init: list[str], restore: list[str], directory: Path, timeout: int, *, engine: bool,
) -> str:
    """Build the installed LaTeX kernel and check its release in a fresh process."""
    directory.mkdir()
    fmt, output = dump_format(init, directory, "lualatex.ini", timeout)
    log = lualatex_log(fmt.with_suffix(".log"), output, engine=engine)
    kernel = re.search(r"^LaTeX2e <(\d{4}-\d\d-\d\d)>", log, re.MULTILINE)
    if not kernel or "L3 programming layer" not in log:
        raise RuntimeError("missing LaTeX kernel or L3 programming layer")
    if "Beginning to dump on file lualatex.fmt" not in log:
        raise RuntimeError("missing lualatex.fmt dump message")

    (directory / "boot.tex").write_text(LUALATEX_BOOT, encoding="ascii")
    output = run_tex(restore, directory, "boot.tex", timeout)
    boot = lualatex_log(directory / "boot.log", output, engine=engine)
    # A TeX message can follow other text and wrap anywhere at max_print_line.
    markers = re.findall(r"LUA-CHECK\[([^\]]*)\]", boot.replace("\n", ""))
    if markers != [f"LaTeX {kernel[1]}", "answer 42"]:
        raise RuntimeError(f"expected restored LaTeX {kernel[1]} and answer 42, got {markers}")
    return kernel[1]


def lualatex_article(restore: list[str], directory: Path, timeout: int, *, engine: bool) -> GrayscaleRaster:
    (directory / "article.tex").write_text(LUALATEX_ARTICLE, encoding="ascii")
    output = run_tex(restore, directory, "article.tex", timeout)
    log = lualatex_log(directory / "article.log", output, engine=engine, expect_pages=True)
    markers = re.findall(r"LUA-CHECK\[([^\]]*)\]", log.replace("\n", ""))
    if markers != ["article 42"]:
        raise RuntimeError(f"expected article 42, got {markers}")
    return check_pdf(directory / "article.pdf", ("Hello, LuaLaTeX! Answer 42. 1",), normalize=article_words)[0]


LUALATEX_OPENTYPE = r"""\documentclass{article}
\begin{document}
\pagestyle{empty}
\font\demo="file:lmroman10-regular.otf:mode=node;script=latn;+liga;+kern" at 16pt
\demo\relax
\directlua{
  local id=font.id("demo")
  local f=font.getfont(id)
  local c=f.characters[65]
  texio.write_nl("LUA-CHECK["..tostring(id==font.current()).." "..f.size.." "..math.floor(c.width).." "..c.index.." "..math.floor(f.parameters.quad).."]")
}
AV office café ffi
\par
\font\other="name:LMRoman10-Regular:mode=node;script=latn;+tlig" at 16pt
\other Test---yes
\end{document}
"""


def check_opentype_fonts(output: str) -> None:
    """Both requests must select the exact design, with embedded Unicode data."""
    rows = [line.split() for line in output.splitlines()[2:] if line.strip()]
    if not rows:
        raise RuntimeError("missing OpenType font")
    for row in rows:
        if (len(row) != 10 or not re.fullmatch(r"[A-Z]{6}\+LMRoman10-Regular", row[0])
                or row[1:8] != ["CID", "Type", "0C", "Identity-H", "yes", "yes", "yes"]):
            raise RuntimeError(f"unexpected OpenType font or embedding: {row}")


# Make the first request in a fresh job. Loading a TFM or calling the
# callback first can hide problems with the first definition.
LUAOTFLOAD_NATIVE = r"""\makeatletter
\font\otface="file:lmroman10-regular.otf:mode=node;script=latn;+liga" at 10pt\relax
\otface
\directlua{
  assert(type(callback.find("define_font"))=="function")
  local id=font.current()
  local face=assert(font.getfont(id))
  assert(id==font.id("otface"))
  local function sp(n) return math.floor((n or 0)+0.5) end
  local count=0
  for code,g in pairs(face.characters) do
    count=count+1
    texio.write_nl("LUA-METRIC["..code.." "..g.index.." "..sp(g.width).." "..sp(g.height).." "..sp(g.depth).."]")
  end
  texio.write_nl("LUA-CHECK[face "..face.size.." "..sp(face.parameters.quad).." "..count.."]")
}
\setbox0=\hbox{AV ffi Café}
\typeout{LUA-CHECK[box \number\wd0,\number\ht0,\number\dp0]}
\shipout\box0
\@@end
"""


def luaotfload_native(
    restore: list[str], directory: Path, timeout: int, *, engine: bool,
) -> tuple[dict[int, tuple[int, ...]], GrayscaleRaster]:
    command = restore.copy()
    if engine:
        command.insert(command.index("--"), "--lua-large-modules")
    (directory / "native.tex").write_text(LUAOTFLOAD_NATIVE, encoding="utf-8")
    output = run_tex(command, directory, "native.tex", timeout)
    log = lualatex_log(directory / "native.log", output, engine=engine, expect_pages=True)
    events = re.findall(r"^LUA-CHECK\[([^\]\n]*)\]", log, re.MULTILINE)
    if events != ["face 655360 655360 821", "box 3185050,469238,14418"]:
        raise RuntimeError(f"unexpected loaded face or box dimensions {events}")
    glyphs = {}
    for row in re.findall(r"^LUA-METRIC\[([^\]\n]*)\]", log, re.MULTILINE):
        code, index, width, height, depth = map(int, row.split())
        if code in glyphs:
            raise RuntimeError(f"duplicate character U+{code:04X}")
        glyphs[code] = index, width, height, depth
    if len(glyphs) != 821:
        raise RuntimeError(f"expected 821 characters, got {len(glyphs)}")
    pdf = directory / "native.pdf"
    page = check_pdf(pdf, ("AV ffi Café",), normalize=article_words)[0]
    check_opentype_fonts(decode(["pdffonts", str(pdf)]).decode())
    return glyphs, page


def compare_native(
    reference: tuple[dict[int, tuple[int, ...]], GrayscaleRaster],
    engine: tuple[dict[int, tuple[int, ...]], GrayscaleRaster],
) -> None:
    for code in sorted(reference[0].keys() | engine[0].keys()):
        a, b = reference[0].get(code), engine[0].get(code)
        if a != b:
            raise RuntimeError(f"glyph or dimensions at U+{code:04X} differ: {a} vs {b}")
    if not same_picture(reference[1], engine[1]):
        raise RuntimeError("page size or ink differs")


def lualatex_opentype(restore: list[str], directory: Path, timeout: int, *, engine: bool) -> GrayscaleRaster:
    (directory / "opentype.tex").write_text(LUALATEX_OPENTYPE, encoding="utf-8")
    output = run_tex(restore, directory, "opentype.tex", timeout)
    log = lualatex_log(directory / "opentype.log", output, engine=engine, expect_pages=True)
    markers = re.findall(r"LUA-CHECK\[([^\]]*)\]", log.replace("\n", ""))
    # Current font, size, capital A width, glyph index and em size in Latin Modern.
    if markers != ["true 1048576 786432 27 1048576"]:
        raise RuntimeError(f"unexpected OpenType font metrics {markers}")
    pdf = directory / "opentype.pdf"
    page = check_pdf(pdf, ("AV office café ffi Test—yes",), normalize=article_words)[0]
    check_opentype_fonts(decode(["pdffonts", str(pdf)]).decode())
    return page


def article_words(page: str) -> str:
    # Poppler may separate the superscripts from their bases with spaces.
    words = " ".join(page.split())
    return re.sub(r"x\s*2\s*\+\s*y\s*2\s*=\s*z\s*2\s*\.", "x2+y2=z2.", words)


def lualatex_twopage(
    restore: list[str], directory: Path, timeout: int, *, engine: bool,
) -> tuple[bytes, list[GrayscaleRaster]]:
    (directory / "twopage.tex").write_text(LUALATEX_TWOPAGE, encoding="ascii")
    (directory / "localmod.lua").write_text(LOCAL_MODULE, encoding="ascii")
    aux = directory / "twopage.aux"
    log_path = directory / "twopage.log"
    pdf = directory / "twopage.pdf"
    for number in (1, 2):
        # Only the auxiliary file should carry state between these processes.
        log_path.unlink(missing_ok=True)
        pdf.unlink(missing_ok=True)
        output = run_tex(restore, directory, "twopage.tex", timeout)
        log = lualatex_log(log_path, output, engine=engine, expect_pages=True)
        if not aux.is_file() or not aux.stat().st_size:
            raise RuntimeError(f"missing or empty twopage.aux on pass {number}")
        if number == 2 and re.search(r"undefined references?|reference\b.*?\bundefined", log, re.I):
            raise RuntimeError("undefined reference on the second pass")
    expected = (
        "1 Second pass A local module returns 41. The equation is x2+y2=z2. 1",
        "2 References See Section 1 on page 1. The module now returns 42. 2",
    )
    return aux.read_bytes(), check_pdf(pdf, expected, normalize=article_words)


def typeset(
    case: Case, init: list[str], restore: Callable[[str], list[str]], directory: Path, timeout: int,
) -> list[GrayscaleRaster]:
    directory.mkdir()
    for name, content in case.files:
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    source = PDF_SETUP + case.body + "\\immediate\\closeout1\n\\end\n"
    if case.format_input is None:
        source = PRIMITIVES + source
        command = init
    else:
        fmt, _ = dump_format(init, directory, case.format_input, timeout)
        command = restore(fmt.name)
    (directory / "check.tex").write_text(source, encoding="utf-8")
    run_tex(command, directory, "check.tex", timeout)

    # Identical missing files, empty pages or incorrect numbers must not pass.
    lines = (directory / "result.txt").read_text(encoding="ascii").splitlines()
    if tuple(lines) != case.lines:
        raise RuntimeError(f"expected writes {case.lines}, got {lines}")
    log = (directory / "check.log").read_text(encoding="utf-8", errors="replace")
    markers = re.findall(r"^LUA-CHECK\[(.*?)\]", log, re.MULTILINE)
    if tuple(markers) != case.markers:
        raise RuntimeError(f"expected log markers {case.markers}, got {markers}")

    return check_pdf(directory / "check.pdf", case.lines)


def check_pdf(
    pdf: Path, expected: tuple[str, ...], *, normalize: Callable[[str], str] = str.strip,
) -> list[GrayscaleRaster]:
    if not pdf.is_file() or not pdf.stat().st_size:
        raise RuntimeError(f"missing or empty {pdf.name}")
    pages = pictures(pdf, pdf.parent / f"{pdf.stem}-pages")
    if len(pages) != len(expected):
        raise RuntimeError(f"expected {len(expected)} pages, got {len(pages)}")
    if any(not page.pixels or min(page.pixels) >= DARK for page in pages):
        raise RuntimeError("blank page")
    text = decode(["pdftotext", "-enc", "UTF-8", str(pdf), "-"]).decode()
    labels = tuple(normalize(page) for page in text.removesuffix("\f").split("\f"))
    if labels != expected:
        raise RuntimeError(f"expected PDF text {expected}, got {labels}")
    return pages


DVI_SOURCE = PRIMITIVES + r"""\outputmode=0
\font\rm=cmr10 \rm
\shipout\hbox{Hello \directlua{tex.sprint(42)}}
\end
"""


def dvi_output(command: list[str], directory: Path, timeout: int) -> bytes:
    directory.mkdir()
    (directory / "dvi.tex").write_text(DVI_SOURCE, encoding="utf-8")
    run_tex(command, directory, "dvi.tex", timeout)
    data = (directory / "dvi.dvi").read_bytes()
    # Require a standard DVI preamble, LuaTeX banner, one page and a postamble.
    if (not data.startswith(b"\xf7\x02") or not data[15:].startswith(b" LuaTeX output ")
            or len(data) < 16 + data[14] or data[15 + data[14]] != 139
            or not data.endswith(b"\xdf" * 4) or not data.rstrip(b"\xdf").endswith(b"\x02")):
        raise RuntimeError("expected a LuaTeX DVI file")
    trailer = data.rstrip(b"\xdf")
    post = int.from_bytes(trailer[-5:-1], "big")
    if (trailer[-6] != 249 or post < 15 + data[14] + 46 or post + 29 > len(trailer) - 6
            or data[post] != 248 or data[post + 27:post + 29] != b"\x00\x01"):
        raise RuntimeError("expected one DVI page")
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--texrun", required=True, type=Path, help="texrun built with the luatex feature")
    parser.add_argument("--luatex", default="luatex", help="reference executable on PATH or by path")
    parser.add_argument("--dvi", action="store_true", help="also compare a standard DVI file byte for byte")
    parser.add_argument("--plain", action="store_true", help="also dump and reload installed plain.tex")
    parser.add_argument("--luatex-format", action="store_true", help="also build and restore the installed luatex.ini")
    parser.add_argument("--lualatex-format", action="store_true", help="also build LuaLaTeX and compare two articles")
    parser.add_argument("--opentype", action="store_true",
                        help="also compare explicit OpenType requests (implies --lualatex-format)")
    parser.add_argument("--luahbtex", default="luahbtex", help="reference executable for --lualatex-format")
    parser.add_argument("--ltluatex", action="store_true", help="load the LaTeX base module over luatex.ini")
    parser.add_argument("--expl3", action="store_true", help="run an installed expl3 Lua command on plain TeX")
    parser.add_argument("--luaotfload", action="store_true",
                        help="check installed request parsing in INITEX and startup with --lualatex-format")
    parser.add_argument("--bare", action="store_true", help="let INITEX inputs enable their own extension commands")
    parser.add_argument("--modules", action="store_true", help="also load and reuse local Lua modules")
    parser.add_argument("--scanners", action="store_true", help="also scan TeX arguments from a Lua function")
    parser.add_argument("--timeout", type=int, help="seconds per invocation (default 30, 600 for LuaLaTeX)")
    args = parser.parse_args()
    if args.opentype:
        args.lualatex_format = True
    reference = shutil.which(args.luatex)
    if not reference or not args.texrun.is_file() or (args.timeout is not None and args.timeout <= 0):
        parser.error("supply an installed luatex, an existing texrun binary and a positive timeout")
    luahbtex = shutil.which(args.luahbtex) if args.lualatex_format else None
    if args.lualatex_format and not luahbtex:
        parser.error("--lualatex-format requires an installed luahbtex")
    luatex = [
        str(Path(reference).resolve()), "-progname=luatex", "-no-shell-escape",
        "-interaction=nonstopmode", "-halt-on-error",
    ]
    texrun = str(args.texrun.resolve())
    commands = {
        "reference": ([*luatex, "-ini"], lambda name: [*luatex, f"-fmt=./{name}"]),
        "engine": (
            [texrun, "--program", "luatex", "--ini", "--epoch", EPOCH],
            lambda name: [texrun, "--fmt", name, "--epoch", EPOCH],
        ),
    }
    if args.bare:
        commands["engine"][0].append("--lua-bare")
    failed = False
    cases = (*CASES, PLAIN) if args.plain else CASES
    if args.modules:
        cases = (*cases, MODULES)
    if args.scanners:
        cases = (*cases, SCANNERS)
    if args.luatex_format:
        cases = (*cases, LUATEX_FORMAT)
    if args.ltluatex:
        cases = (*cases, LTLUATEX)
    if args.expl3:
        cases = (*cases, EXPL3)
    for case in cases:
        with tempfile.TemporaryDirectory(prefix="luatex-") as tmp:
            results = {}
            for side, (init, restore) in commands.items():
                try:
                    results[side] = typeset(case, init, restore, Path(tmp) / side, args.timeout or 30)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                    print(f"{case.name} ({side}): {error}", file=sys.stderr)
                    failed = True
            if len(results) != 2:
                continue
            for number, (left, right) in enumerate(zip(results["reference"], results["engine"]), 1):
                if not same_picture(left, right):
                    print(f"{case.name}: page {number} size or ink differs", file=sys.stderr)
                    failed = True
                    break
            else:
                print(f"{case.name}: matched {len(case.lines)} page(s), writes and log markers")
    if args.luaotfload:
        with tempfile.TemporaryDirectory(prefix="luatex-requests-") as tmp:
            matched = True
            for side, (init, _) in commands.items():
                try:
                    luaotfload_requests(init, Path(tmp) / side, args.timeout or 30, engine=side == "engine")
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                    print(f"luaotfload ({side}): {error}", file=sys.stderr)
                    failed = True
                    matched = False
            if matched:
                print("luaotfload: matched file, name and path requests with the installed parser")
    if args.dvi:
        with tempfile.TemporaryDirectory(prefix="luatex-dvi-") as tmp:
            documents = {}
            for side, (init, _) in commands.items():
                try:
                    documents[side] = dvi_output(init, Path(tmp) / side, args.timeout or 30)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                    print(f"dvi ({side}): {error}", file=sys.stderr)
                    failed = True
            if len(documents) == 2:
                if documents["reference"] != documents["engine"]:
                    print("dvi: bytes differ", file=sys.stderr)
                    failed = True
                else:
                    print(f"dvi: matched {len(documents['engine'])} bytes")
    if luahbtex:
        binary = str(Path(luahbtex).resolve())
        options = ["--progname=lualatex", "--no-shell-escape", "--interaction=nonstopmode", "--halt-on-error"]
        builders = {
            "reference": (
                [binary, "--ini", *options],
                [binary, "--fmt=./lualatex.fmt", *options],
            ),
            "engine": (
                [texrun, "--ini", "--program", "luatex", "--lua-bare", "--epoch", EPOCH, "--"],
                [texrun, "--fmt", "lualatex.fmt", "--epoch", EPOCH, "--"],
            ),
        }
        with tempfile.TemporaryDirectory(prefix="lualatex-") as tmp:
            releases = {}
            font_boots = set()
            native_fonts = {}
            articles = {}
            auxiliary = {}
            twopage = {}
            opentype = {}
            for side, (init, restore) in builders.items():
                directory = Path(tmp) / side
                timeout = args.timeout or 600
                try:
                    releases[side] = lualatex_format(init, restore, directory, timeout, engine=side == "engine")
                    if args.luaotfload:
                        try:
                            luaotfload_boot(restore, directory, timeout, engine=side == "engine", opentype=args.opentype)
                            font_boots.add(side)
                        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                            print(f"luaotfload startup ({side}): {error}", file=sys.stderr)
                            failed = True
                        if args.opentype:
                            try:
                                native_fonts[side] = luaotfload_native(
                                    restore, directory, timeout, engine=side == "engine",
                                )
                            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                                print(f"luaotfload native ({side}): {error}", file=sys.stderr)
                                failed = True
                    articles[side] = lualatex_article(restore, directory, timeout, engine=side == "engine")
                    if args.opentype:
                        opentype[side] = lualatex_opentype(restore, directory, timeout, engine=side == "engine")
                    auxiliary[side], twopage[side] = lualatex_twopage(
                        restore, directory, timeout, engine=side == "engine",
                    )
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                    print(f"lualatex-format ({side}): {error}", file=sys.stderr)
                    failed = True
            if len(font_boots) == 2:
                print("luaotfload: matched restored kernel startup, four font callbacks, file request, TFM selection, box width and paragraph dimensions")
                if args.opentype:
                    print("luaotfload: matched Latin Modern OpenType face, character count and four glyphs")
            if len(native_fonts) == 2:
                try:
                    compare_native(native_fonts["reference"], native_fonts["engine"])
                    print("luaotfload: matched first font request, 821 glyphs, box dimensions, text and page ink")
                except RuntimeError as error:
                    print(f"luaotfload native: {error}", file=sys.stderr)
                    failed = True
            if len(opentype) == 2:
                if same_picture(opentype["reference"], opentype["engine"]):
                    print("opentype: matched file and name requests, Unicode text, embedded design and page ink")
                else:
                    print("opentype: page size or ink differs", file=sys.stderr)
                    failed = True
            if len(twopage) == 2:
                if releases["reference"] != releases["engine"]:
                    print(f"lualatex-format: kernel releases differ {releases}", file=sys.stderr)
                    failed = True
                elif not same_picture(articles["reference"], articles["engine"]):
                    print("lualatex-format: article page size or ink differs", file=sys.stderr)
                    failed = True
                elif auxiliary["reference"] != auxiliary["engine"]:
                    print("lualatex-format: twopage.aux bytes differ", file=sys.stderr)
                    failed = True
                else:
                    for number, (left, right) in enumerate(zip(twopage["reference"], twopage["engine"]), 1):
                        if not same_picture(left, right):
                            print(f"lualatex-format: twopage page {number} size or ink differs", file=sys.stderr)
                            failed = True
                            break
                    else:
                        print(f"lualatex-format: restored LaTeX2e <{releases['engine']}>, matched 3 pages and .aux")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
