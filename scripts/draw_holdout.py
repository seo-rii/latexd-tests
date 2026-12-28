#!/usr/bin/env python3
"""Draw the holdout papers by the rule in docs/holdout.md, without running latexd."""
from __future__ import annotations

import argparse
import calendar
import hashlib
import json
import tarfile
import tempfile
import time
import urllib.parse
import xml.etree.ElementTree as ElementTree
from pathlib import Path

from fetch_corpus import safe_extract
from manifest import ARXIV_ID, read_manifest
from pdf_diff import normalized_pdf_tokens, pdf_page_count
from refresh_licensed_manifest import (
    DEFAULT_CACHE, DEFAULT_MANIFEST, ROOT, detect_toplevel, fetch_file, read_metadata, safe_key,
)


DEFAULT_SEED = ROOT / "corpus" / "holdout.seed.json"
BENCHMARK_MANIFEST = ROOT / "corpus" / "render-benchmarks-cc0.json"
USER_AGENT = "Mozilla/5.0 (compatible; manifest-check/1.0)"
API = "https://export.arxiv.org/api/query"
MIN_DELAY = 3.0  # arXiv allows one request every three seconds.
RULE = "latexd-tests holdout v1"
PAPERS = 30
LAST_YEAR = 2025
MAX_ATTEMPTS = 40
PAGES = range(3, 101)
MIN_WORDS = 200
# First year and primary categories of each field. "x.*" covers all subcategories.
STRATA = {
    "artificial_intelligence": (2000, ("cs.LG", "cs.AI", "cs.NE", "stat.ML")),
    "computer_vision": (2000, ("cs.CV",)),
    "natural_language_processing": (2000, ("cs.CL",)),
    "computer_systems_and_security": (
        2000, ("cs.CR", "cs.DB", "cs.DC", "cs.NI", "cs.OS", "cs.PL", "cs.SE"),
    ),
    "mathematics": (
        2000,
        ("math.AG", "math.AP", "math.CA", "math.CO", "math.DG", "math.FA", "math.GT", "math.NA",
         "math.NT", "math.PR", "math.RT"),
    ),
    "statistics": (2008, ("math.ST", "stat.AP", "stat.CO", "stat.ME")),
    "astrophysics_and_gravity": (2000, ("astro-ph", "astro-ph.*", "gr-qc")),
    "high_energy_and_nuclear_physics": (
        2000, ("hep-ex", "hep-lat", "hep-ph", "hep-th", "nucl-ex", "nucl-th"),
    ),
    "condensed_matter": (2000, ("cond-mat", "cond-mat.*")),
    "quantum_science": (2000, ("quant-ph",)),
    "quantitative_biology": (2004, ("q-bio.*",)),
    "electrical_engineering_and_control": (
        2000, ("cs.IT", "cs.SY", "eess.*", "math.OC"),
    ),
    "quantitative_finance": (2009, ("q-fin.*",)),
    "economics": (2018, ("econ.*",)),
}


def places(counts: dict[str, int], papers: int) -> dict[str, int]:
    """Share out the papers by largest remainder. The first field wins a tie."""
    total = sum(counts.values())
    result = {field: count * papers // total for field, count in counts.items()}
    by_remainder = sorted(counts, key=lambda field: -(counts[field] * papers % total))
    for field in by_remainder[: papers - sum(result.values())]:
        result[field] += 1
    return result


def months(first_year: int, place: int, count: int) -> list[str]:
    every = [f"{year}-{month:02}" for year in range(first_year, LAST_YEAR + 1) for month in range(1, 13)]
    return every[len(every) * place // count : len(every) * (place + 1) // count]


def draw(field: str, place: int, attempt: int) -> tuple[int, int]:
    digest = hashlib.sha256(f"{RULE}|{field}|{place}|{attempt}".encode()).hexdigest()
    return int(digest[:16], 16), int(digest[16:32], 16)


def belongs(category: str, categories: tuple[str, ...]) -> bool:
    return any(
        category.startswith(entry[:-1]) if entry.endswith(".*") else category == entry
        for entry in categories
    )


def query_url(categories: tuple[str, ...], month: str, start: int) -> str:
    year, number = map(int, month.split("-"))
    last = calendar.monthrange(year, number)[1]
    terms = " OR ".join(f"cat:{category}" for category in categories)
    window = f"[{year}{number:02}010000 TO {year}{number:02}{last}2359]"
    return API + "?" + urllib.parse.urlencode({
        "search_query": f"({terms}) AND submittedDate:{window}",
        "sortBy": "submittedDate", "sortOrder": "ascending", "start": start, "max_results": 1,
    })


def read_feed(path: Path) -> tuple[int, str | None, str | None]:
    """Return the number of matches and the ID and primary category of the entry."""
    feed = ElementTree.parse(path).getroot()
    atom, arxiv = "{http://www.w3.org/2005/Atom}", "{http://arxiv.org/schemas/atom}"
    total = feed.findtext("{http://a9.com/-/spec/opensearch/1.1/}totalResults")
    if total is None or not total.isdigit():
        raise ValueError("arXiv answer has no result count")
    entry = feed.find(atom + "entry")
    if entry is None:
        return int(total), None, None
    identifier = (entry.findtext(atom + "id") or "").partition("/abs/")[2].rpartition("v")[0]
    primary = entry.find(arxiv + "primary_category")
    if not ARXIV_ID.fullmatch(identifier) or primary is None:
        raise ValueError("arXiv answer has no usable entry")
    return int(total), identifier, primary.get("term", "")


class Arxiv:
    """Fetch into the curation cache, one request at a time and never faster than allowed."""

    def __init__(self, cache: Path, delay: float) -> None:
        self.cache = cache
        self.delay = delay
        self.last = None

    def get(self, url: str, name: str) -> Path:
        target = self.cache / name
        if not target.is_file():
            if self.last is not None:
                time.sleep(max(0.0, self.last + self.delay - time.monotonic()))
            try:
                fetch_file(url, target, force=False, user_agent=USER_AGENT)
            finally:
                self.last = time.monotonic()
        return target

    def query(self, categories: tuple[str, ...], month: str, start: int):
        url = query_url(categories, month, start)
        return read_feed(self.get(url, f"queries/{hashlib.sha256(url.encode()).hexdigest()}.xml"))


def reject_reason(arxiv: Arxiv, identifier: str) -> str | None:
    """Apply the checks that need the paper itself. The caches match refresh_licensed_manifest.py."""
    key = safe_key(identifier)
    page = arxiv.get(f"https://arxiv.org/abs/{identifier}", f"metadata/{key}.html")
    try:
        metadata = read_metadata(identifier, page)
    except ValueError:
        return "metadata"
    pinned = identifier + metadata["latest_version"]
    try:
        source = arxiv.get(f"https://arxiv.org/e-print/{pinned}", f"sources/{safe_key(pinned)}.src")
        toplevel = detect_toplevel(source, None, metadata["title"])
        with tempfile.TemporaryDirectory() as directory:
            safe_extract(source, Path(directory) / "project", toplevel, False)
    except (ValueError, tarfile.TarError, EOFError):
        return "source"
    pdf = arxiv.get(f"https://arxiv.org/pdf/{pinned}", f"pdfs/{safe_key(pinned)}.pdf")
    if pdf_page_count(pdf) not in PAGES:
        return "pdf_pages"
    if len(normalized_pdf_tokens(pdf)) < MIN_WORDS:
        return "pdf_text"
    return None


def draw_place(arxiv: Arxiv, field: str, place: int, count: int, used: set[str], log: list) -> str:
    first_year, categories = STRATA[field]
    span = months(first_year, place, count)
    for attempt in range(MAX_ATTEMPTS):
        by_month, by_position = draw(field, place, attempt)
        month = span[by_month % len(span)]
        entry = {"field": field, "place": place, "attempt": attempt, "month": month}
        log.append(entry)
        total = arxiv.query(categories, month, 0)[0]
        if not total:
            entry["result"] = "empty_month"
            continue
        position = by_position % total
        identifier, primary = arxiv.query(categories, month, position)[1:]
        if identifier is None:
            raise ValueError(f"arXiv returned no entry at position {position} of {total}")
        entry.update(submissions=total, position=position, arxiv_id=identifier)
        if identifier in used:
            entry["result"] = "duplicate"
        elif not belongs(primary, categories):
            entry["result"] = "primary_category"
        else:
            entry["result"] = reject_reason(arxiv, identifier) or "selected"
        if entry["result"] == "selected":
            used.add(identifier)
            return identifier
    raise ValueError(f"no eligible paper for {field} {place} in {MAX_ATTEMPTS} attempts")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_SEED)
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--delay", type=float, default=MIN_DELAY)
    args = parser.parse_args()
    if args.delay < MIN_DELAY:
        parser.error(f"--delay must be at least {MIN_DELAY} seconds")
    if args.output.exists():
        parser.error(f"{args.output} exists, and a drawn holdout is never drawn again")

    development = read_manifest(DEFAULT_MANIFEST)
    used = {
        str(case["arxiv_id"])
        for manifest in (development, read_manifest(BENCHMARK_MANIFEST))
        for case in manifest["cases"]
    }
    counts = places(development["coverage_contract"]["field_counts"], PAPERS)
    arxiv = Arxiv(args.cache, args.delay)
    log: list[dict[str, object]] = []
    fields: dict[str, list[str]] = {}
    for field, count in counts.items():
        fields[field] = [
            draw_place(arxiv, field, place, count, used, log) for place in range(count)
        ]
        print(f"{field}: {count} drawn after {len(log)} attempts in total", flush=True)
    seed = {
        "schema_version": 1, "purpose": "holdout", "rule": RULE, "target_case_count": PAPERS,
        "smoke_ids": [], "fields": fields, "overrides": {}, "draws": log,
    }
    args.output.write_text(json.dumps(seed, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {PAPERS} papers to {args.output}")


if __name__ == "__main__":
    main()
