#!/usr/bin/env python3
from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import re
import shutil
import tarfile
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath

from classify_content import SOURCE_SUFFIXES, choose_class, measure_features
from fetch_corpus import (
    MAX_ARCHIVE_MEMBERS,
    MAX_DOWNLOAD_BYTES,
    MAX_EXTRACTED_BYTES,
    MAX_MEMBER_BYTES,
    safe_extract,
    sha256,
)
from manifest import (
    ARXIV_ASSUMED_LICENSE,
    ARXIV_LICENSE,
    CC0_LICENSE,
    CC_BY_3_LICENSE,
    CC_BY_LICENSE,
    CC_BY_NC_ND_LICENSE,
    CC_BY_NC_SA_LICENSE,
    CC_BY_SA_LICENSE,
    LICENSE_RIGHTS,
    VERSION,
    validate_manifest,
)


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SEED = ROOT / "corpus" / "famous-arxiv-non-cc0.seed.json"
DEFAULT_MANIFEST = ROOT / "corpus" / "famous-arxiv-non-cc0.json"
DEFAULT_CACHE = Path.home() / ".cache" / "latexd-tests" / "curation"
USER_AGENT = "latexd-tests/0.1 (https://github.com/seo-rii/latexd-tests)"
LATEX_ROOT = re.compile(r"\\document(?:class|style)(?:\s*\[[^\]]*\])?\s*\{")
BEGIN_DOCUMENT = re.compile(r"\\begin\s*\{\s*document\s*\}")
TITLE_VALUE = re.compile(
    r"\\[A-Za-z@]*title[A-Za-z@]*(?:\s*\[[^\]]*\])?\s*\{([^{}]{1,500})\}",
    re.IGNORECASE,
)
LICENSE_ALIASES = {
    "http://arxiv.org/licenses/nonexclusive-distrib/1.0/": ARXIV_LICENSE,
    ARXIV_LICENSE: ARXIV_LICENSE,
    "http://arxiv.org/licenses/assumed-1991-2003/": ARXIV_ASSUMED_LICENSE,
    ARXIV_ASSUMED_LICENSE: ARXIV_ASSUMED_LICENSE,
    "https://creativecommons.org/publicdomain/zero/1.0/": CC0_LICENSE,
    CC0_LICENSE: CC0_LICENSE,
    "https://creativecommons.org/licenses/by/3.0/": CC_BY_3_LICENSE,
    CC_BY_3_LICENSE: CC_BY_3_LICENSE,
    "https://creativecommons.org/licenses/by/4.0/": CC_BY_LICENSE,
    CC_BY_LICENSE: CC_BY_LICENSE,
    "https://creativecommons.org/licenses/by-sa/4.0/": CC_BY_SA_LICENSE,
    CC_BY_SA_LICENSE: CC_BY_SA_LICENSE,
    "https://creativecommons.org/licenses/by-nc-sa/4.0/": CC_BY_NC_SA_LICENSE,
    CC_BY_NC_SA_LICENSE: CC_BY_NC_SA_LICENSE,
    "https://creativecommons.org/licenses/by-nc-nd/4.0/": CC_BY_NC_ND_LICENSE,
    CC_BY_NC_ND_LICENSE: CC_BY_NC_ND_LICENSE,
}
PREFERRED_TOPLEVELS = {
    "main.tex": 100,
    "ms.tex": 95,
    "manuscript.tex": 90,
    "paper.tex": 85,
    "article.tex": 80,
    "arxiv.tex": 75,
}
DEFAULT_CASE_CONTRACT = {
    "min_oracle_tokens": 50,
    "min_internal_tokens": 20,
    "min_common_token_ratio": 0.01,
    "max_page_count_delta": 100,
    "min_first_page_ink_ratio": 0.01,
    "fidelity_profile": "discovery",
}


class ArxivPageParser(HTMLParser):
    def __init__(self, arxiv_id: str) -> None:
        super().__init__()
        self.arxiv_id = arxiv_id
        self.title: str | None = None
        self.primary_subject_text = ""
        self.license_url: str | None = None
        self.has_source = False
        self.versions: list[int] = []
        self._in_primary_subject = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value or "" for key, value in attrs}
        classes = set(values.get("class", "").split())
        if tag == "meta" and values.get("name") == "citation_title":
            self.title = values.get("content")
        if tag == "span" and "primary-subject" in classes:
            self._in_primary_subject = True
        if tag == "a":
            href = values.get("href", "")
            if "download-eprint" in classes:
                self.has_source = True
            if "/licenses/" in href or "creativecommons.org/" in href:
                self.license_url = href
            match = re.search(rf"/abs/{re.escape(self.arxiv_id)}v([1-9][0-9]*)$", href)
            if match:
                self.versions.append(int(match.group(1)))

    def handle_endtag(self, tag: str) -> None:
        if tag == "span" and self._in_primary_subject:
            self._in_primary_subject = False

    def handle_data(self, data: str) -> None:
        if self._in_primary_subject:
            self.primary_subject_text += data


def safe_key(arxiv_id: str) -> str:
    return arxiv_id.replace("/", "__")


def fetch_file(
    url: str, target: Path, *, force: bool, user_agent: str = USER_AGENT
) -> bool:
    if target.is_file() and not force:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.unlink(missing_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(request, timeout=180) as response, temporary.open("wb") as output:
                copied = 0
                while chunk := response.read(1024 * 1024):
                    copied += len(chunk)
                    if copied > MAX_DOWNLOAD_BYTES:
                        raise ValueError(f"download exceeds {MAX_DOWNLOAD_BYTES} bytes: {url}")
                    output.write(chunk)
            temporary.replace(target)
            return True
        except urllib.error.HTTPError as error:
            temporary.unlink(missing_ok=True)
            if attempt == 4 or error.code not in {429, 500, 502, 503, 504}:
                raise
            retry_after = error.headers.get("Retry-After")
            wait_seconds = int(retry_after) if retry_after and retry_after.isdigit() else 15 * (attempt + 1)
            print(f"retrying {url} after HTTP {error.code} in {wait_seconds}s", flush=True)
            time.sleep(wait_seconds)
        except (OSError, urllib.error.URLError):
            temporary.unlink(missing_ok=True)
            if attempt == 4:
                raise
            time.sleep(5 * (attempt + 1))
    raise AssertionError("unreachable")


def read_metadata(arxiv_id: str, path: Path) -> dict[str, str]:
    parser = ArxivPageParser(arxiv_id)
    parser.feed(path.read_text(encoding="utf-8"))
    if not parser.title:
        raise ValueError(f"{arxiv_id}: abstract page has no citation title")
    if not parser.versions:
        raise ValueError(f"{arxiv_id}: abstract page has no pinned version")
    category_match = re.search(r"\(([^()]+)\)\s*$", parser.primary_subject_text.strip())
    if not category_match:
        raise ValueError(f"{arxiv_id}: abstract page has no primary category")
    if not parser.license_url:
        raise ValueError(f"{arxiv_id}: abstract page has no paper license")
    license_url = LICENSE_ALIASES.get(parser.license_url)
    if license_url is None:
        raise ValueError(f"{arxiv_id}: unsupported paper license {parser.license_url}")
    if license_url == CC0_LICENSE:
        raise ValueError(f"{arxiv_id}: CC0 papers belong in the vendorable benchmark corpus")
    if not parser.has_source:
        raise ValueError(f"{arxiv_id}: abstract page does not expose TeX Source")
    return {
        "title": " ".join(parser.title.split()),
        "latest_version": f"v{max(parser.versions)}",
        "primary_category": category_match.group(1),
        "license": license_url,
    }


def _tex_candidates(source: Path, suffixes: tuple[str, ...] = (".tex",)) -> dict[str, bytes]:
    try:
        archive = tarfile.open(source, mode="r:*")
    except tarfile.TarError:
        archive = None
    if archive is None:
        try:
            with gzip.open(source, "rb") as compressed:
                payload = compressed.read(MAX_MEMBER_BYTES + 1)
        except (gzip.BadGzipFile, EOFError, OSError):
            payload = source.read_bytes()
        if len(payload) > MAX_MEMBER_BYTES:
            raise ValueError("single-file source exceeds inspection limit")
        if payload.startswith(b"%PDF-"):
            raise ValueError("source endpoint returned a PDF instead of TeX")
        return {"main.tex": payload}

    candidates: dict[str, bytes] = {}
    with archive:
        total = 0
        for index, member in enumerate(archive):
            if index >= MAX_ARCHIVE_MEMBERS:
                raise ValueError("source archive exceeds member-count limit")
            relative = PurePosixPath(member.name)
            if (
                not member.isfile()
                or relative.is_absolute()
                or ".." in relative.parts
                or relative.suffix.lower() not in suffixes
                or member.size > MAX_MEMBER_BYTES
            ):
                continue
            total += member.size
            if total > MAX_EXTRACTED_BYTES:
                raise ValueError("TeX sources exceed aggregate inspection limit")
            extracted = archive.extractfile(member)
            if extracted is not None:
                candidates[relative.as_posix()] = extracted.read()
    return candidates


def detect_toplevel(
    source: Path, override: str | None, expected_title: str | None = None
) -> str:
    candidates = _tex_candidates(source)
    if override is not None:
        if override not in candidates:
            raise ValueError(f"declared toplevel is absent from source archive: {override}")
        return override

    scored: list[tuple[int, str]] = []
    expected_title_tokens = (
        set(re.findall(r"[a-z0-9]+", expected_title.casefold()))
        if expected_title is not None
        else set()
    )
    for name, payload in candidates.items():
        text = payload.decode("utf-8", errors="replace")
        visible = re.sub(r"(?<!\\)%[^\n]*", "", text)
        if not LATEX_ROOT.search(visible):
            continue
        path = PurePosixPath(name)
        score = PREFERRED_TOPLEVELS.get(path.name.lower(), 0)
        score += max(0, 30 - 5 * (len(path.parts) - 1))
        score += 40 if BEGIN_DOCUMENT.search(visible) else 0
        title_values = TITLE_VALUE.findall(visible)
        score += 10 if title_values else 0
        if expected_title_tokens and title_values:
            title_overlap = max(
                len(
                    expected_title_tokens
                    & set(re.findall(r"[a-z0-9]+", value.casefold()))
                )
                / len(expected_title_tokens)
                for value in title_values
            )
            score += round(200 * title_overlap)
        lowered_name = path.name.casefold()
        if any(
            marker in lowered_name
            for marker in ("old", "note", "supp", "appendix", "response", "cover")
        ):
            score -= 100
        score += min(20, int(math.log2(max(1, len(payload)))))
        scored.append((score, name))
    if not scored:
        names = ", ".join(sorted(candidates)[:10])
        raise ValueError(
            "no LaTeX file with documentclass or documentstyle found; "
            f"candidates: {names}"
        )
    scored.sort(key=lambda item: (-item[0], item[1]))
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        tied = ", ".join(name for score, name in scored if score == scored[0][0])
        raise ValueError(f"ambiguous toplevel candidates; add an override: {tied}")
    return scored[0][1]


def read_seed(path: Path) -> tuple[dict[str, object], list[tuple[str, str]]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema_version") != 1:
        raise ValueError("seed schema_version must be 1")
    target = payload.get("target_case_count")
    fields = payload.get("fields")
    smoke_ids = payload.get("smoke_ids")
    overrides = payload.get("overrides")
    if not isinstance(target, int) or isinstance(target, bool) or target <= 0:
        raise ValueError("target_case_count must be positive")
    if not isinstance(fields, dict) or not fields:
        raise ValueError("fields must be a non-empty object")
    if not isinstance(smoke_ids, list) or any(not isinstance(item, str) for item in smoke_ids):
        raise ValueError("smoke_ids must be an array of IDs")
    if not isinstance(overrides, dict):
        raise ValueError("overrides must be an object")

    selected: list[tuple[str, str]] = []
    seen: set[str] = set()
    for field, ids in fields.items():
        if not isinstance(field, str) or not isinstance(ids, list) or not ids:
            raise ValueError("each field must contain a non-empty ID array")
        for arxiv_id in ids:
            if not isinstance(arxiv_id, str) or arxiv_id in seen:
                raise ValueError(f"invalid or duplicate seed ID: {arxiv_id}")
            seen.add(arxiv_id)
            selected.append((field, arxiv_id))
    if len(selected) != target:
        raise ValueError(f"seed declares {target} cases but contains {len(selected)}")
    if not set(smoke_ids).issubset(seen):
        raise ValueError("smoke_ids contains an ID outside fields")
    if not set(overrides).issubset(seen):
        raise ValueError("overrides contains an ID outside fields")
    for arxiv_id, override in overrides.items():
        if not isinstance(override, dict) or set(override) - {"version", "toplevel"}:
            raise ValueError(f"{arxiv_id}: override has unsupported fields")
        version = override.get("version")
        if version is not None and (
            not isinstance(version, str) or not VERSION.fullmatch(version)
        ):
            raise ValueError(f"{arxiv_id}: override version is invalid")
        toplevel = override.get("toplevel")
        if toplevel is not None:
            if not isinstance(toplevel, str) or not toplevel:
                raise ValueError(f"{arxiv_id}: override toplevel must be non-empty")
            path = PurePosixPath(toplevel)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError(f"{arxiv_id}: override toplevel must be a safe path")
    return payload, selected


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Pin metadata and artifacts for the curated licensed arXiv corpus."
    )
    parser.add_argument("--seed", type=Path, default=DEFAULT_SEED)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    parser.add_argument(
        "--materialize-corpus",
        type=Path,
        help="also verify, extract, and link artifacts into a run_suite corpus",
    )
    parser.add_argument("--delay", type=float, default=3.0)
    parser.add_argument("--force-metadata", action="store_true")
    parser.add_argument("--update-versions", action="store_true")
    parser.add_argument("--verify-existing-artifacts", action="store_true")
    parser.add_argument(
        "--redetect-toplevels",
        action="store_true",
        help="redetect discovery-case roots while preserving calibrated entrypoints",
    )
    parser.add_argument("--check-selection", action="store_true")
    args = parser.parse_args()
    if args.delay < 0:
        parser.error("--delay must be non-negative")
    if args.update_versions and not args.force_metadata:
        parser.error("--update-versions requires --force-metadata")

    seed, selected = read_seed(args.seed)
    smoke_ids = set(seed["smoke_ids"])
    overrides = seed["overrides"]
    assert isinstance(overrides, dict)
    existing_cases: dict[str, dict[str, object]] = {}
    class_budgets: object = None
    if args.manifest.is_file():
        existing_payload = json.loads(args.manifest.read_text(encoding="utf-8"))
        class_budgets = existing_payload.get("content_class_budgets")
        raw_existing_cases = existing_payload.get("cases", [])
        if isinstance(raw_existing_cases, list):
            existing_cases = {
                str(case["arxiv_id"]): case
                for case in raw_existing_cases
                if isinstance(case, dict) and isinstance(case.get("arxiv_id"), str)
            }

    cases: list[dict[str, object]] = []
    field_counts: dict[str, int] = {}
    for ordinal, (field, arxiv_id) in enumerate(selected, start=1):
        print(f"[{ordinal:03}/{len(selected)}] curating {arxiv_id} ({field})", flush=True)
        key = safe_key(arxiv_id)
        metadata_path = args.cache / "metadata" / f"{key}.html"
        downloaded = fetch_file(
            f"https://arxiv.org/abs/{arxiv_id}",
            metadata_path,
            force=args.force_metadata,
        )
        if downloaded and args.delay:
            time.sleep(args.delay)
        metadata = read_metadata(arxiv_id, metadata_path)
        print(
            f"  {metadata['latest_version']} {metadata['primary_category']} "
            f"{LICENSE_RIGHTS[metadata['license']]}: {metadata['title']}",
            flush=True,
        )
        if args.check_selection:
            continue

        override = overrides.get(arxiv_id, {})
        if not isinstance(override, dict):
            raise ValueError(f"{arxiv_id}: override must be an object")
        existing = existing_cases.get(arxiv_id)
        existing_version = existing.get("version") if existing else None
        version = str(
            override.get("version")
            or (None if args.update_versions else existing_version)
            or metadata["latest_version"]
        )
        preserve_existing = existing is not None and existing_version == version
        reuse_existing_artifacts = preserve_existing and not args.verify_existing_artifacts
        case = dict(existing) if preserve_existing else dict(DEFAULT_CASE_CONTRACT)
        pinned = f"{arxiv_id}{version}"
        source_path = args.cache / "sources" / f"{safe_key(pinned)}.src"
        pdf_path = args.cache / "pdfs" / f"{safe_key(pinned)}.pdf"
        if reuse_existing_artifacts:
            toplevel = str(override.get("toplevel") or existing["toplevel"])
            source_digest = str(existing["source_sha256"])
            pdf_digest = str(existing["pdf_sha256"])
        else:
            source_downloaded = fetch_file(
                f"https://arxiv.org/e-print/{pinned}", source_path, force=False
            )
            if source_downloaded and args.delay:
                time.sleep(args.delay)
            pdf_downloaded = fetch_file(
                f"https://arxiv.org/pdf/{pinned}", pdf_path, force=False
            )
            if pdf_downloaded and args.delay and ordinal < len(selected):
                time.sleep(args.delay)
            toplevel_override = override.get("toplevel")
            if (
                toplevel_override is None
                and preserve_existing
                and (
                    not args.redetect_toplevels
                    or existing.get("fidelity_profile") == "calibrated"
                )
            ):
                toplevel_override = existing["toplevel"]
            toplevel = detect_toplevel(
                source_path, toplevel_override, metadata["title"]
            )
            source_digest = sha256(source_path)
            pdf_digest = sha256(pdf_path)
            if class_budgets is not None:
                sources = _tex_candidates(source_path, SOURCE_SUFFIXES).values()
                case["content_class"] = choose_class(measure_features(pdf_path, sources))

        case.update(
            {
                "arxiv_id": arxiv_id,
                "version": version,
                "title": metadata["title"],
                "field": field,
                "primary_category": metadata["primary_category"],
                "toplevel": toplevel,
                "license": metadata["license"],
                "rights": LICENSE_RIGHTS[metadata["license"]],
                "redistribution": "remote_only",
                "ci_tier": "smoke" if arxiv_id in smoke_ids else "full",
                "source_url": f"https://arxiv.org/e-print/{pinned}",
                "pdf_url": f"https://arxiv.org/pdf/{pinned}",
                "source_sha256": source_digest,
                "pdf_sha256": pdf_digest,
            }
        )
        if case.get("fidelity_profile") is None:
            case["fidelity_profile"] = (
                "calibrated"
                if "min_mean_page_ink_iou" in case
                else "discovery"
            )
        if args.materialize_corpus is not None:
            raw_target = args.materialize_corpus / "raw" / f"{pinned}.src"
            pdf_target = args.materialize_corpus / "pdfs" / f"{arxiv_id}.pdf"
            for cached, target, digest in (
                (source_path, raw_target, source_digest),
                (pdf_path, pdf_target, pdf_digest),
            ):
                if target.is_file() and sha256(target) == digest:
                    continue
                if not cached.is_file():
                    raise ValueError(
                        f"{arxiv_id}: cached artifact is unavailable; "
                        "rerun with --verify-existing-artifacts"
                    )
                target.parent.mkdir(parents=True, exist_ok=True)
                target.unlink(missing_ok=True)
                try:
                    os.link(cached, target)
                except OSError:
                    shutil.copy2(cached, target)
                if sha256(target) != digest:
                    target.unlink(missing_ok=True)
                    raise ValueError(f"{arxiv_id}: materialized artifact hash mismatch")
            source_root = args.materialize_corpus / "sources" / arxiv_id
            safe_extract(raw_target, source_root, toplevel, False)
            receipt = {
                "arxiv_id": arxiv_id,
                "version": version,
                "source_sha256": source_digest,
                "pdf_sha256": pdf_digest,
                "redistribution": "remote_only",
            }
            receipt_path = args.materialize_corpus / "receipts" / f"{pinned}.json"
            receipt_path.parent.mkdir(parents=True, exist_ok=True)
            receipt_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        cases.append(case)
        field_counts[field] = field_counts.get(field, 0) + 1

    if args.check_selection:
        print(f"validated metadata for {len(selected)} selected papers")
        return

    payload = {
        "schema_version": 1,
        "suite_license": "MIT",
        "artifact_policy": "remote_only",
        "purpose": seed.get("purpose", "compatibility_oracle"),
        "coverage_contract": {
            "exact_case_count": seed["target_case_count"],
            "field_counts": field_counts,
        },
        **({} if class_budgets is None else {"content_class_budgets": class_budgets}),
        "cases": cases,
    }
    validate_manifest(payload)
    args.manifest.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(cases)} pinned cases to {args.manifest}")


if __name__ == "__main__":
    main()
