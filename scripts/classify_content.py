#!/usr/bin/env python3
"""Assign the manifest's content class from the pinned reference PDF and TeX source.

The class never depends on latexd's output, so a renderer change cannot move a
paper to a class with a lower budget.
"""
from __future__ import annotations

import argparse
import html
import json
import re
from collections.abc import Iterable
from pathlib import Path

from fetch_corpus import sha256
from pdf_diff import pdf_page_count, run_pdf_tool


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = ROOT / "corpus" / "famous-arxiv-non-cc0.json"
DEFAULT_CORPUS = Path.home() / ".cache" / "latexd-tests" / "corpus"
SOURCE_SUFFIXES = (".tex", ".ltx", ".bbl")
# The class of a paper is the feature that exceeds its limit by the largest factor.
LIMITS = {
    # Share of the glyphs that are set in a math font.
    "math_heavy": 0.04,
    # Numbered figure captions per page.
    "figure_heavy": 0.6,
    # Bibliography entries per page.
    "bibliography_heavy": 5.0,
}
FONT = re.compile(r'<fontspec id="([0-9]+)" size="-?[0-9]+" family="([^"]*)"')
TEXT = re.compile(r'<text [^>]*font="([0-9]+)">(.*)</text>')
TAG = re.compile(r"<[^>]*>")
MATH_FONT = re.compile(
    r"CMMI|CMSY|CMEX|CMBSY|CMMIB|MSAM|MSBM|EUFM|EURM|EUSM|RSFS|WASY|MTMI|MTSY|MTEX|TXMI|TXSY|TXEX"
    r"|PXMI|PXSY|PXEX|LMMI|LMSY|LMEX|STMARY|BBOLD|DSROM|DSFONT|ZPTM|ZPSY|ESINT|SYMBOL|MATH|FOURIERM"
    r"|MNSYMBOL|NEWTXM|BBM|LASY|FML|FMS|FMX|SFMI",
    re.IGNORECASE,
)
CAPTION = re.compile(
    r"^\s*(?:figure|fig\.?)\s*([0-9]+(?:\.[0-9]+)*|[ivx]+)\b", re.IGNORECASE | re.MULTILINE
)
COMMENT = re.compile(rb"(?<!\\)%[^\n]*")
BIBLIOGRAPHY_ENTRY = re.compile(rb"\\bibitem\b|\\entry\{")


def math_glyph_share(xml: str) -> float:
    fonts: dict[str, bool] = {}
    glyphs = math = 0
    for line in xml.splitlines():
        if font := FONT.search(line):
            fonts[font[1]] = MATH_FONT.search(font[2]) is not None
        elif text := TEXT.match(line):
            count = len("".join(html.unescape(TAG.sub("", text[2])).split()))
            glyphs += count
            math += count if fonts.get(text[1]) else 0
    return math / glyphs if glyphs else 0.0


def figure_count(text: str) -> int:
    return len({match[1].lower() for match in CAPTION.finditer(text)})


def bibliography_entry_count(sources: Iterable[bytes]) -> int:
    # Archives often repeat the list, once in the paper and once in the .bbl file.
    return max((len(BIBLIOGRAPHY_ENTRY.findall(COMMENT.sub(b"", data))) for data in sources), default=0)


def choose_class(features: dict[str, float]) -> str:
    excess = {name: features[name] / limit for name, limit in LIMITS.items()}
    name = max(excess, key=excess.__getitem__)
    return name if excess[name] >= 1 else "text_heavy"


def measure_features(pdf: Path, sources: Iterable[bytes]) -> dict[str, float]:
    pages = pdf_page_count(pdf)
    xml = run_pdf_tool(["pdftohtml", "-xml", "-i", "-stdout", "-q", "-zoom", "1", str(pdf)])
    text = run_pdf_tool(["pdftotext", "-enc", "UTF-8", str(pdf), "-"])
    return {
        "math_heavy": math_glyph_share(xml.decode("utf-8", errors="replace")),
        "figure_heavy": figure_count(text.decode("utf-8", errors="replace")) / pages,
        "bibliography_heavy": bibliography_entry_count(sources) / pages,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare or update the content classes of a manifest.")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()

    payload = json.loads(args.manifest.read_text(encoding="utf-8"))
    changed = 0
    for index, case in enumerate(payload["cases"]):
        arxiv_id = case["arxiv_id"]
        pdf = args.corpus / "pdfs" / f"{arxiv_id}.pdf"
        source_root = args.corpus / "sources" / arxiv_id
        # Without its source a paper has no bibliography entries and gets a wrong class.
        if not (source_root / case["toplevel"]).is_file() or not pdf.is_file():
            parser.error(f"{arxiv_id} is not in {args.corpus}, run fetch_corpus.py --tier full first")
        if sha256(pdf) != case["pdf_sha256"]:
            parser.error(f"{arxiv_id}: the PDF is not the pinned version")
        sources = [
            path.read_bytes() for path in sorted(source_root.rglob("*"))
            if path.is_file() and path.suffix.lower() in SOURCE_SUFFIXES
        ]
        features = measure_features(pdf, sources)
        name = choose_class(features)
        values = ", ".join(f"{key} {value:.3f}" for key, value in features.items())
        marker = "" if name == case.get("content_class") else f" (manifest: {case.get('content_class')})"
        print(f"{arxiv_id} {name}{marker}: {values}")
        if marker:
            changed += 1
            # Keep the class next to the other fields that describe the paper.
            case.pop("content_class", None)
            updated: dict[str, object] = {}
            for key, value in case.items():
                updated[key] = value
                if key == "primary_category":
                    updated["content_class"] = name
            payload["cases"][index] = {**updated, "content_class": name}
    print(f"{changed} of {len(payload['cases'])} classes differ from the manifest")
    if args.write:
        args.manifest.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
