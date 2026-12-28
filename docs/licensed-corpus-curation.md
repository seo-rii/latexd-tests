# Licensed corpus curation

The compatibility corpus is a human-reviewed, metadata-only inventory of 100
well-known arXiv papers. It is designed to exercise different document classes,
macro styles, mathematical notation, figures, tables, bibliographies, and
publication eras without committing paper artifacts to this repository.

## Coverage contract

[`famous-arxiv-non-cc0.seed.json`](../corpus/famous-arxiv-non-cc0.seed.json) is
the review surface for paper selection. It defines an exact 100-paper target,
ten cross-domain smoke cases, and these 14 field buckets:

| Field | Count |
| --- | ---: |
| Artificial intelligence | 10 |
| Computer vision | 8 |
| Natural language processing | 8 |
| Computer systems and security | 8 |
| Mathematics | 8 |
| Statistics | 6 |
| Astrophysics and gravity | 8 |
| High-energy and nuclear physics | 8 |
| Condensed matter | 8 |
| Quantum science | 8 |
| Quantitative biology | 6 |
| Electrical engineering and control | 6 |
| Quantitative finance | 4 |
| Economics | 4 |

The generated manifest repeats this distribution as `coverage_contract`.
Validation fails on a missing paper, duplicate ID, undeclared field, count
drift, missing primary category, or malformed modern or legacy arXiv ID.

Selection requires:

- a stable official arXiv record and a non-CC0 paper license;
- an official `TeX Source` link, not a PDF-only submission;
- enough influence or domain relevance to represent real authoring practice;
- a pinned version, source archive hash, PDF hash, and deterministic top-level
  TeX file;
- remote-only handling for source, PDF, extracted text, and raster output.

The field is a suite-level coverage label. `primary_category` separately records
arXiv's classification, so cross-listed papers do not hide category surprises.

## Content classes

`content_class` tells which part of a paper dominates: `text_heavy`,
`math_heavy`, `figure_heavy` or `bibliography_heavy`. The class selects the
[budget](licensed-corpus-fidelity.md#content-class-budgets) of the paper.
`scripts/classify_content.py` derives it from the pinned reference PDF and TeX
source, never from latexd's output:

| Class | Feature | Limit |
| --- | --- | ---: |
| `math_heavy` | Share of glyphs in math fonts | 0.04 |
| `figure_heavy` | Numbered figure captions per page | 0.6 |
| `bibliography_heavy` | Bibliography entries per page | 5 |

The feature that exceeds its limit by the largest factor decides. A paper below
every limit is `text_heavy`. The limits are a convention that splits this corpus
into usable groups. They are not a property of the papers.

```bash
python3 scripts/classify_content.py          # compare with the manifest
python3 scripts/classify_content.py --write  # update it
```

The command needs Poppler and the full corpus of `fetch_corpus.py --tier full`.
It stops if a paper is missing or its PDF is not the pinned one. The refresh
below classifies new versions and verified artifacts itself.

## Refreshing pins

The curation tool uses Python's standard library and official arXiv pages. It
needs Poppler only to classify a new or verified PDF:

```bash
python3 scripts/refresh_licensed_manifest.py --check-selection --force-metadata
python3 scripts/refresh_licensed_manifest.py
```

The first command validates metadata, licenses, versions, categories, and TeX
source availability without downloading paper artifacts. The second command
downloads source and PDF files into `~/.cache/latexd-tests/curation`, computes
SHA-256 digests, detects the root document, validates the complete manifest, and
writes only metadata to the repository.

Existing versions remain pinned by default. `--update-versions` is an explicit
review action. Ambiguous source archives must receive a `toplevel` override in
the seed; the tool does not silently guess between equally ranked documents.
Requests use an identifying User-Agent, retry/backoff, and a default
three-second delay.

To reuse verified downloads for a local full-suite run without a second
network fetch:

```bash
python3 scripts/refresh_licensed_manifest.py \
  --verify-existing-artifacts \
  --materialize-corpus ~/.cache/latexd-tests/corpus
```

Materialization hash-checks each source and PDF, links or copies it into the
runner layout, safely extracts the source, and writes a local receipt. It does
not place any paper artifact in the Git repository.

## CI execution

The smoke tier contains ten papers spanning ten fields. The full tier is
partitioned by manifest order into ten deterministic shards of ten papers. The
reusable workflow sets `fail-fast: false` and `max-parallel: 2`, so one failure
does not hide other fields and arXiv is not hit by ten simultaneous jobs. Each
isolated paper has a five-minute wall-clock limit and a 3 GiB address-space
limit. The wall-clock allowance accounts for contention between the two
concurrent shards while still terminating pathological inputs.

Each shard uploads only its metrics summary. Downloaded archives, PDFs,
extracted text, rasters, and internal render artifacts remain in the ephemeral
runner and are never uploaded.

## Known-finding baselines

The discovery set intentionally reaches beyond latexd's current compatibility.
A complete local run can update its reviewed baseline after all ten shard
summaries have been collected:

```bash
python3 scripts/baseline_known_findings.py /tmp/latexd-tests-full --write
```

The tool refuses incomplete report sets, calibrated-case regressions, process
failures, and fidelity-evaluation failures. It never changes the
`allowed_findings` of a calibrated case. Those are edited by hand after a
review, and any other finding of the case is a regression. For a known build
failure it stores one corpus-wide rare diagnostic fingerprint in addition to the
finding name. Consequently, a new failure, changed failure class, or changed
build diagnostic still fails CI. A case that starts passing is accepted
automatically and its obsolete baseline can be removed by the next reviewed
refresh.
