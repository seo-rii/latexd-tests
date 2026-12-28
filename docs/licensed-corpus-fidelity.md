# Licensed corpus fidelity contract

The licensed corpus runner treats a successful PDF build as necessary but not
sufficient. After latexd produces an internal PDF and Document IR, the harness
compares that PDF with the pinned official arXiv PDF and records the render path
that produced it. Generated PDFs, extracted text, rasters, and IR remain local;
the uploaded summary contains numeric metrics only.

Each oracle invocation writes its report into a fresh directory. After a
successful exit the runner requires exactly one case matching the selected
arXiv ID and version, with a list of string findings. Only a validated report
replaces `raw/<arxiv_id>/report.json`. A zero-test run or a missing, malformed,
or mismatched report records `process_failed` in the current summary, even if
an earlier raw report still exists. This finding cannot be baselined.

## Text metrics

Poppler extracts UTF-8 text from both PDFs. The harness applies Unicode NFKC,
case folding, and unique-token comparison, then reports three directional
metrics:

- `pdflatex_unique_token_coverage` is intersection divided by reference unique
  tokens. It is recall: low values indicate reference content missing from the
  latexd PDF.
- `latexd_unique_token_coverage` is intersection divided by latexd unique
  tokens. It is precision: low values indicate extra, leaked, or invented text
  in the latexd PDF.
- `unique_token_jaccard` is intersection divided by union. It penalizes both
  missing and extra unique tokens.

The shared `pdf_diff` schema calls the reference side `pdflatex` because it is
also used by the renderer benchmark. In the licensed corpus runner that side is
the pinned official arXiv PDF, not a new local pdflatex invocation.

## Raster metrics

`pdftoppm` rasterizes every page from both PDFs in grayscale. The licensed
runner defaults to 36 DPI to keep large-paper CI costs bounded and accepts
`--raster-dpi N` for explicit overrides. Pixels below `245` are ink.

For every common page index, the report includes binary ink IoU, directional
ink coverage, and differing-pixel ratio. It also includes minimum and mean ink
IoU across common pages. Page-count delta is reported separately, so extra or
missing pages cannot be hidden by comparing only the shared prefix. These are
low-resolution gross-layout metrics, not pixel-equivalence claims.

`unmatched_page_count` is the absolute page-count difference.
`mean_ink_iou_including_unmatched` divides the sum of the common pages' IoUs
by the larger page count. For example, two perfectly matching pages followed by
a missing third page give a mean of 1.0 over the common pages and 0.666667 over
all page indices. The original calibrated gates still use the common-page
mean. The new measurement exposes drift in the tail without recalibrating the
existing thresholds.

Each invocation writes PGM files in a fresh temporary directory. The comparison
checks for contiguous page numbers starting at one, verifies counts against
`pdfinfo` and decodes one pair at a time. It also decodes unmatched tail pages
so an incomplete raster fails evaluation. Page dimensions use top-left
alignment and white padding. A page with no ink on either side has IoU zero.

## First-page raster of the oracle

The Rust oracle makes its own check of page one at 72 DPI and reports it as
`first_page_raster_gross_failure`. The summary explains each result under
`first_page_raster`: the oracle's status, both page sizes in points, and the ink
of latexd divided by the ink of the reference, once for the bounding box and
once for the pixels. The status is one of `pass`, `page_size_mismatch`,
`blank_oracle_page`, `blank_internal_page`, `missing_major_ink_bounding_box`
and `missing_major_ink_pixels`. The ratios are `null` if a page has no ink.

The aggregator rejects a status that does not follow from the sizes, the ratios
and the paper's `min_first_page_ink_ratio`, or that contradicts the finding. It
counts the statuses and lists the numbers of every paper that did not pass.

## Text by region

`text_regions` holds the token counts that the oracle takes from the Document IR
for front matter, abstract, body, captions, tables, references and fallback
text. For each region it gives all tokens, unique tokens and the unique tokens
that also occur anywhere in the reference PDF, raw and after the oracle's own
normalization. The numbers of unique tokens in the reference are next to them.
A region with few common tokens shows where wrong text comes from. It does not
show missing text, because the reference PDF has no regions. The aggregate adds
the counts of all papers up and prints them by region.

## Page checks

`page_checks` looks at every page of both PDFs, also at pages without a partner.
It stores the ink pixels of each page and how far text reaches out of the media
box, and derives these page lists for each side:

- `blank_pages` have no ink.
- `sparse_pages` have some ink, but less than a tenth of the median page of the
  reference. The first and the last page are left out.
- `overflow_pages` have a line of text that reaches more than 5 pt out of the
  page. Poppler's `pdftohtml` supplies the positions, because `pdftotext` and
  the page rasters drop everything outside the page.

`first_page_ink_share` is the ink of page one divided by the ink of the
reference page. The aggregate counts only pages that latexd has in excess of the
reference: some references have blank pages or text in clipped figures too.

The checks see what is in the PDF. They miss images and rules outside the page,
and symbols that latexd replaces when it writes the PDF. Poppler also reports
text that an embedded figure clips. Such labels count as overflow although a
reader does not see them. A line of spaces does not count, but spaces at the end
of a line do. Poppler gives no length for rotated text, so only its start counts.

## Citation numbers

A renderer that numbers its references differently changes many tokens at once.
`citation_numbers` therefore repeats the text metrics without bracketed numbers
such as `[7]`, `[2, 5]` or `[3-6]` on either side, and counts the brackets of
each PDF. A large difference between the raw metric and this one means that the
numbers are wrong, not the prose. Superscript numbers and author-year citations
are not recognized. An interval such as `[1, 2]` is removed too. The raw metric
is still the gate, and the aggregate prints both side by side.

## Content class budgets

The manifest gives every paper a [`content_class`](licensed-corpus-curation.md#content-classes)
and `content_class_budgets` a budget for every class. The budget applies to
calibrated and discovery papers alike. All values are relative to the reference
PDF:

| Budget | Finding | Text | Figures | Math | Bibliography |
| --- | --- | ---: | ---: | ---: | ---: |
| `min_token_count_ratio` | `token_count_ratio_below_budget` | 0.90 | 0.85 | 0.90 | 0.90 |
| `min_first_page_ink_share` | `sparse_first_page` | 0.35 | 0.35 | 0.50 | 0.50 |
| `min_unique_token_coverage` | `token_coverage_below_budget` | 0.80 | 0.85 | 0.80 | 0.85 |
| `max_extra_blank_pages` | `blank_page` | 0 | 0 | 0 | 0 |
| `max_extra_sparse_pages` | `sparse_page` | 0 | 0 | 0 | 0 |
| `max_extra_overflow_pages` | `page_overflow` | 0 | 0 | 0 | 0 |

The token count ratio is all tokens of latexd divided by all tokens of the
reference. It finds lost text whose words also occur elsewhere, which the
unique-token metrics miss. It has no upper limit, so leaked text can hide a
loss.

`token_coverage_below_budget` compares `pdflatex_unique_token_coverage` with the
class budget. A paper's own `min_pdflatex_unique_token_coverage` is a second
gate with its own finding, so allowing one of them does not switch off the
other. A paper that misses a budget needs a reviewed `allowed_findings` entry. A
manifest without `content_class_budgets` has no page gates. The aggregate
recomputes every finding from the numbers and prints totals by class.

### Reviewed findings of these gates

43 of the 100 papers missed a budget when the gates were added, and carry the
finding in `allowed_findings`:

| Finding | Papers |
| --- | ---: |
| `page_overflow` | 28 |
| `token_coverage_below_budget` | 11 |
| `sparse_page` | 10 |
| `token_count_ratio_below_budget` | 4 |
| `sparse_first_page` | 3 |
| `blank_page` | 0 |

In 1506.02640 and 1704.05018 the overflow consists of labels in embedded
figures. In the other 26 papers it is text that latexd set itself. The entry
only names the finding, so a paper with one cut-off page may get more of them
unnoticed. The number of pages is in the summary.

These numbers come from a release build of latexd's main branch of 2026-12-28.
The PDFs were exported by the preview daemon, which runs the same compiler
driver as the oracle. 2005.14165 exceeds the size limit of that export, so its
page PDFs were joined. The numbers are not from a run of this harness, so the
next full run should refresh them.

### Older entries that these measurements contradict

Seven older entries should be obsolete. Page one of the six papers with
`first_page_raster_gross_failure` has the right size, and its ink is far above
the limit of 0.01 for both ratios at 72 DPI. 1805.04405 is within its limit of
100 pages.

| Paper | Ink box ratio | Ink ratio | Pages (latexd/reference) |
| --- | ---: | ---: | ---: |
| 2302.13971 | 0.853 | 0.873 | 32/27 |
| math/0609766 | 0.785 | 1.208 | 22/22 |
| 1807.06209 | 0.810 | 0.641 | 87/73 |
| 1207.7214 | 0.848 | 1.433 | 50/38 |
| 1303.3997 | 0.832 | 0.982 | 3/3 |
| 1012.2098 | 1.181 | 0.886 | 28/34 |
| 1805.04405 | 0.874 | 1.159 | 92/81 |

The entries stay until a full run of the harness confirms this.

## Page correspondence

An inserted page can lower the ink overlap of every later page. The licensed
runner reports a second comparison under `pdf_comparison.page_alignment`.
All thresholds and findings continue to use the original page indices.

The method `unique_word_pairs_v1` uses the form feeds in the same Poppler
text output as the global metrics. For each PDF it drops decimal-only tokens
and collects distinct pairs of consecutive words per page. A pair appearing
on several pages of that PDF is discarded to limit the influence of running
headers and repeated content. The text Dice score is twice the number of
shared word pairs divided by the sum of the two pages' set sizes. A candidate
needs at least four shared pairs and a score of at least 0.2.

Dynamic programming selects one-to-one matches in page order, maximizing
the sum of text scores rounded to six decimal places. Ink overlap plays no
role in selection. The runner reuses the indexed IoU when page numbers agree.
For shifted pairs it reads the corresponding temporary rasters again. No extra
Poppler invocation is needed. Each match records two one-based page numbers,
distinct and shared word-pair counts, text Dice and ink IoU. Text and word
pairs stay out of the report.

For `status: ok`, `mean_paired_ink_iou` averages matched pairs.
`mean_ink_iou_including_gaps` also counts every unpaired page on each side
as zero. For example, when pages A, X, B, C replace A, B, C and the three
corresponding pages have identical nonempty ink, the paired mean is 1.0.
Two pairs have shifted by one page and the extra page X reduces the mean
with gaps to 0.75. A deletion and an insertion can cancel in the page count
and still contribute two gaps.

The diagnostic is conservative. Repeated pages, short pages, figure-only
pages and substantial reflow may leave pages unpaired. A gap alone does not
prove that a page is missing. With no reliable pairs the status is
`insufficient_evidence`. A discrepancy between text page boundaries and
`pdfinfo` yields `text_page_count_mismatch`. The runner skips alignment if
either PDF exceeds 1,024 pages (`page_limit`) or 500,000 normalized tokens
(`token_limit`). This bounds the alignment table to 1,048,576 page pairs.
These statuses have no score and leave the global and indexed comparisons intact.

## Render modes

The runner reads the internal Document IR and classifies its top-level blocks:

- `semantic_layout`: no top-level `included_pdf_page` blocks;
- `included_pdf_passthrough`: every top-level block is an included PDF page;
- `mixed`: included PDF pages and semantic blocks are both present.

This prevents a high-fidelity PDF passthrough case from being presented as
evidence of semantic layout fidelity. A case may set `expected_render_mode`; a
mismatch adds `render_mode_mismatch` and fails unless explicitly allowed.

## Combining shards and rechecks

Run `scripts/aggregate_corpus.py` on the runner's metrics-only summary files.
The command needs neither Poppler nor local paper files. Supply one summary
from a complete unsharded run or every shard of one tier. The inputs must
identify the same manifest, suite commit, latexd commit, raster DPI and resource
limits. The command checks each paper's ID, version and position in the
deterministic partition. It checks page counts, raster indices, IoU summaries
and comparison gates before counting a measured PDF.

When `run.page_alignment` identifies the method, every measured PDF must
include that diagnostic. The aggregator checks page order and range, verifies
the Dice score from word-pair counts, checks indexed IoU for unshifted pairs,
and recomputes gap counts
and averages. It reports how many PDFs had a score and how many did not.
Pair totals and the median of per-paper means with gaps use scored PDFs only.
The aggregate keeps per-paper status and totals. The individual page numbers
remain in the shard summaries. Earlier summaries without alignment still
aggregate with one another.

Use a clean Git checkout for each repository. For exported trees without Git
metadata, provide the exact 40-character lowercase commit IDs to
`run_suite.py` using `--suite-revision` and `--latexd-revision` as needed.
These are caller declarations for archives. A missing or dirty checkout can
still run local tests, but summaries without revision metadata cannot be
aggregated. The manifest digest covers the parsed manifest with sorted keys,
so line endings and indentation do not affect it.

After a full run, repeat one or more cases with findings in a separate
directory. Use the original tier, suite revision, manifest and limits. The
latexd revision may change. For example, for a failed full-tier paper run

```bash
python3 scripts/run_suite.py --latexd ../latexd --tier full \
  --case hep-ph/0603175 --report-dir artifacts/repeat
python3 scripts/aggregate_corpus.py --tier full \
  --output artifacts/coverage.json --recheck artifacts/repeat/summary.json \
  artifacts/shard-*/summary.json
```

The output includes initial totals, totals including rechecks, per-mode
totals, per-case latexd revisions and both results for each rechecked case.
Each paper may be rechecked once in one aggregate. A recheck cannot fill a
missing shard or replace a clean case. The initial result and any recheck
failure both count toward the command's exit status. A mixed result cannot
certify a new commit. Run the full tier on that commit to do so.

The `clean` count requires a PDF comparison with no findings. `known_only`
counts cases with only reviewed findings, and `unexpected` counts cases
with new findings. All three groups contribute to `checked`. Only actual
comparisons contribute to `compared`, per-mode totals, page matches and
medians. Median IoUs give each compared paper equal weight. Exact page counts
do not imply that lines or glyphs match.

Smoke CI checks its sole shard in the licensed job. Full CI downloads the
ten metrics artifacts into separate directories and writes the combined
coverage artifact even when the complete set reports new findings. Missing
or inconsistent inputs fail validation.

## Calibrated gates

Licensed cases may add any of these thresholds, each in the inclusive range
`0..1`:

- `min_pdflatex_unique_token_coverage`
- `min_latexd_unique_token_coverage`
- `min_unique_token_jaccard`
- `min_page_ink_iou`
- `min_mean_page_ink_iou`

Omitted thresholds are reported but not gated. Existing build, resource,
token-budget, first-page smoke, and page-count gates remain active
independently. A missing or invalid successful-render artifact, Poppler failure,
or malformed Document IR adds `fidelity_evaluation_failed`.

The original seven cases use measured regression floors rather than claims of
TeX page fidelity. They have `fidelity_profile: calibrated`; the calibration
run at 36 DPI produced:

| Paper | Mode | Pages (latexd/reference) | Recall | Precision | Jaccard | Mean IoU | Min IoU |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Attention | semantic | 14/15 | 0.937 | 0.948 | 0.891 | 0.163 | 0.083 |
| BERT | semantic | 21/16 | 0.952 | 0.934 | 0.892 | 0.213 | 0.094 |
| GAN | semantic | 8/9 | 0.933 | 0.944 | 0.885 | 0.190 | 0.088 |
| ResNet | semantic | 14/12 | 0.964 | 0.938 | 0.906 | 0.198 | 0.155 |
| Adam | PDF passthrough | 15/15 | 0.995 | 0.999 | 0.994 | 0.959 | 0.920 |
| CLIP | semantic | 56/48 | 0.924 | 0.953 | 0.884 | 0.199 | 0.012 |
| GPT-3 | semantic | 58/75 | 0.945 | 0.950 | 0.900 | 0.163 | 0.000 |

Every case gates the expected render mode, both directional text coverages,
Jaccard, mean all-page IoU, and page-count delta. Five cases also gate minimum
per-page IoU. CLIP and GPT-3 omit that minimum: cumulative pagination drift can
make one same-index page nearly disjoint, so a nonzero floor is not a stable
cross-run quality contract. In particular, CLIP's minimum was `0.012` locally
but `0.002` on GitHub Actions while its mean IoU remained `0.201`. Per-page
values remain in the artifact, while mean IoU and page-count limits still fail
gross visual or pagination regressions. Adam's high passthrough scores are kept
separate from semantic-layout evidence by its required render mode.

The table was recorded on 2026-07-17 in latexd-tests commit `3cedd6f`. The
latexd commit was not written down, and the layout code has changed since, so
do not compare new runs with it. The next calibration replaces the table and
names its latexd commit. The seven `allowed_findings` entries that existed
before the page gates also predate the current layout code and need a new full
run.

### Calibration from recorded runs

`scripts/calibrate_fidelity.py` derives the floors of every paper from two or
more aggregates. Run the full tier at least twice on one latexd commit, write
each run's `aggregate_corpus.py` output to its own file and pass them all.

```bash
python3 scripts/calibrate_fidelity.py artifacts/run-1.json artifacts/run-2.json
python3 scripts/calibrate_fidelity.py artifacts/run-1.json artifacts/run-2.json --write
```

The first command only prints a summary. For each paper the script takes the
worst value of all runs and leaves a fixed headroom of 0.02 for the ratios and
one page for the page-count difference. Ratios are rounded down to three
decimals. It writes the page limit, both text coverages, Jaccard, mean IoU and
the measured render mode, and moves the paper to `calibrated`. It adjusts
`min_page_ink_iou` where a reviewer has set it and never adds it. Papers with
an `allowed_findings` entry also get floors but stay `discovery`. Refresh the
known findings first, so that a fixed limitation does not keep a paper there.

The script changes nothing in these cases:

- The aggregates differ in latexd commit, suite commit, manifest, tier or DPI,
  or one of them contains rechecks.
- A run has a finding that no one has reviewed, apart from a missed floor of
  the paper.
- The render mode of a paper changed.
- A run misses an existing floor. After a review, name the paper with
  `--loosen ARXIV_ID` to lower only the floors that it misses.
- A new ratio floor would be 0. Such a floor can never fail.

If a loosened `min_page_ink_iou` would be 0, the script removes the field and
prints `null` for it.

A floor that still holds is kept even if the measured value with headroom would
allow a lower one, so repeated calibration only tightens. Fix known defects
first. A floor measured on wrong output protects that output. State the latexd
commit printed by the script in the commit message. The script warns when two
files are identical, because it cannot tell a second run from a copy.

The other 93 papers have `fidelity_profile: discovery`. A case without a known
finding requires a successful isolated process, a nontrivial internal text
result, reference-text overlap, bounded page-count drift, and a nonblank
first-page raster. A case beyond current compatibility instead records the
exact allowed finding and a stable build-diagnostic fingerprint where
applicable. These entries make the limitation visible while rejecting new or
changed failures; they are not successful-render claims. Full text and
all-page raster metrics are recorded whenever a build reaches comparison. The
script above adds per-paper Jaccard and IoU floors once two full runs of the
harness on the same commit exist.

Example optional contract:

```json
{
  "expected_render_mode": "semantic_layout",
  "min_pdflatex_unique_token_coverage": 0.85,
  "min_latexd_unique_token_coverage": 0.80,
  "min_unique_token_jaccard": 0.75,
  "min_page_ink_iou": 0.08,
  "min_mean_page_ink_iou": 0.15
}
```
