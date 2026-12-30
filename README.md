# latexd-tests

External, license-aware corpus tests for
[`seo-rii/latexd`](https://github.com/seo-rii/latexd). The suite exercises
real, well-known arXiv papers without vendoring their source, PDF, extracted
text, or raster derivatives.

## Corpus

[`corpus/famous-arxiv-non-cc0.json`](./corpus/famous-arxiv-non-cc0.json)
pins 100 papers across 14 fields:

| Field | Papers |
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

These entries are not CC0. See [`PAPER_LICENSES.md`](./PAPER_LICENSES.md) before
running or extending the suite. The repository's MIT license applies to the
harness and metadata only. The human-reviewed selection and reproducible pinning
process are documented in
[`docs/licensed-corpus-curation.md`](./docs/licensed-corpus-curation.md).

A second set of 30 randomly drawn papers, [`corpus/holdout.json`](./corpus/holdout.json),
is reported only as totals and is never used to debug. See
[`docs/holdout.md`](./docs/holdout.md) for the selection and handling rules.

## Local use

Prerequisites are Python 3.11+, a stable Rust toolchain, and Poppler utilities
(`pdftotext`, `pdfinfo`, `pdftoppm`, and `pdftohtml`). The smoke tier downloads
ten fixed, cross-domain paper versions and runs latexd's PDF text, page-count,
all-page raster, and resource-bound oracle:

```bash
python3 scripts/validate_manifest.py
python3 scripts/run_suite.py --latexd ../latexd --tier smoke
```

Use `--tier full` for all 100 papers. A local run can use the same deterministic
ten-way partition as CI:

```bash
python3 scripts/run_suite.py \
  --latexd ../latexd \
  --tier full \
  --shard-index 0 \
  --shard-count 10 \
  --report-dir artifacts/shard-0
```

Repeat for indices 1 through 9, giving each shard its own report directory.
Use clean checkouts of both repositories. Combine the ten summaries and check
the full manifest with

```bash
python3 scripts/aggregate_corpus.py --tier full \
  --output artifacts/coverage.json artifacts/shard-*/summary.json
```

The report separates clean cases, known limitations and new findings. It
counts exact page matches and unmatched pages, and groups measured PDFs by
render mode. A separate [page correspondence diagnostic](./docs/licensed-corpus-fidelity.md#page-correspondence)
uses distinctive text to detect page shifts and measures ink overlap on the
matched pages. Regression gates keep comparing the original page indices.
An explicit `--recheck` can annotate a previous finding while
preserving the original result, commit and exit status. See the
[coverage contract](./docs/licensed-corpus-fidelity.md#combining-shards-and-rechecks)
for archive inputs and reruns.

Downloads default to
`~/.cache/latexd-tests/corpus`; override this with `--corpus`. The harness
checks SHA-256 before extracting anything and never uploads paper artifacts.
Each paper runs in a separate process with a wall-clock timeout. Linux and
other hosts with POSIX resource limits also apply an address-space cap.
On Windows the timeout uses `taskkill /T` to include the Cargo test child.
The manifest requires every case without a reviewed `allowed_findings` entry to build and
pass its text, page-count, raster, and resource checks. Discovery cases may pin
a current limitation by finding class and, for build failures, a stable
diagnostic fingerprint. This is a regression baseline rather than a claim that
the paper renders successfully: any new or changed finding still fails CI, and
an improvement that removes a finding passes.
The fidelity pass rasterizes every common page at 36 DPI by default; use
`--raster-dpi` to change that local/CI tradeoff. It also fails a paper that has
blank, sparse or cut-off pages beyond the reference, a sparse first page or lost
text, each with its own finding and with a budget for the paper's
[content class](./docs/licensed-corpus-fidelity.md#content-class-budgets). Reports distinguish semantic
layout, included-PDF passthrough, and mixed render paths by inspecting the
generated Document IR. See
[`docs/licensed-corpus-fidelity.md`](./docs/licensed-corpus-fidelity.md) for the
metric definitions, measured baselines, and calibrated per-paper gates.
CI also audits every Git-tracked path and rejects paper-like extensions, binary
signatures, and files larger than 1 MiB.

## Browser compatibility

Use Python 3.11+, Node.js, and the viewer's Playwright installation with
Chromium. Prepare the [viewer](https://github.com/seo-rii/latexd/tree/main/web/apps/viewer)
in a sibling `../latexd` checkout or pass `--latexd`. The runner defaults to
its static `web/apps/viewer/build` directory. Use `--build` for a different
build directory or `--url` for a trusted HTTPS deployment.

```bash
python3 scripts/fetch_corpus.py --tier full --source-only
python3 scripts/run_browser_suite.py --tier full --output artifacts/local.json
python3 scripts/run_browser_suite.py --tier full \
  --url https://seorii.page/latexd/ \
  --baseline artifacts/local.json --output artifacts/deployed.json
```

The default tier is `smoke`. Use `--tier full --case 1703.03400` for an individual
project, repeat `--case` for more, or add `--failed-only` to rerun failures
from a baseline. A regular comparison requires baseline coverage of every
selected project. A failed-only run can use a completed partial report.
The runner reads pinned archives from `--corpus` (the fetcher's `--output`),
checks each SHA-256, and extracts one temporary project at a time. Set
`--expected-sha256` to require a specific decompressed WASI module digest.
Use `--expected-viewer-sha256` to pin the frontend separately. The reported
`viewer_sha256` covers fetched HTML, JavaScript, CSS and auxiliary WebAssembly
outside `wasi/`. It hashes a sorted JSON array of deployment-relative URL
and SHA-256 pairs.

At startup the runner imports an owned one-page PDF wrapper to cache lazy
decoder assets before opening any corpus project. Each import uses a fresh
offline context with service workers and WebSockets blocked. Only cached
GETs can be replayed, including after a compiler worker restart. The runner
records automatic entry selection separately and retries a different pinned
entry through **Compile from**. Success requires a newer saved revision,
rendered SVG pages matching the preview's page IDs, a fresh local PDF blob
with a header and end marker, and no uncaught page errors. The harness checks
every SVG viewport and visits the distinct first, middle and last pages.
Each must intersect the clipped preview and finish mounting. The report's
`painted_pages` counts sampled pages with a visible, nonzero-size glyph path,
text, image or rule element. At least one sampled page must have such content.
This allows individual blank pages and rejects a preview of empty SVG shells.
This checks output availability. Use the native suite above to measure content
and visual fidelity.

The report contains versioned IDs, fixed failure classes, build and browser
metadata, counts and timings. It excludes source text, local paths and PDFs.
Without a baseline, any failure returns a nonzero status. With a baseline,
the gate catches lost successes, lost automatic selections and changed failure
stages or classes per project. Use `--strict` to also fail on unchanged failures.
Add `--require-automatic` to fail when any entry needs manual selection, even
if the retry produces a PDF. Combine both flags to require a fully automatic
build of every selected project. The report is updated after each project.
Interrupted runs with fewer rows than `selected` cannot be used as baselines.

Python allows 90 seconds for worker startup. A separate `--case-timeout`
defaults to 180 seconds for each automatic entry attempt, including opening
and closing its browser context. If the viewer needs a manual entry change,
that attempt gets one fresh window. The parent process enforces these limits
even when Chromium stops responding. A stalled worker records `worker/timeout`.
An unexpected exit records `worker/worker_exit`. A page crash records
`worker/renderer_crash` even when the browser remains connected.
The failed project stays in the report. Before the next project the runner
starts a clean worker and verifies the original frontend and WASI digests,
Chromium version and viewport. Startup failures, changed builds and invalid
replies stop the run without overwriting the last valid report.

Set `LATEXD_BROWSER_VIEWER=../latexd/web/apps/viewer` when running
`python3 -m unittest discover -s tests` to exercise the local build with
the repository's own fixtures, including an intentional compile failure.

### Split a run into shards

`--shard-index` and `--shard-count` split the selection in manifest order, as
in the native suite. Join the reports afterwards with

```bash
python3 scripts/aggregate_browser.py --tier full \
  --output artifacts/browser.json artifacts/browser-shard-*.json
```

The command refuses missing, repeated or interrupted shards, and shards with
different modules, browsers or options. The result has the format of one
unsharded report and can serve as a `--baseline`.

To recheck all previous failures with a stronger workload, run the full
tier with the desired checks and pass the earlier full report to the
aggregator. A single complete report also works in place of the shards.

```bash
python3 scripts/aggregate_browser.py --tier full --require-automatic \
  --prior-run artifacts/previous.json --output artifacts/recheck.json \
  artifacts/browser-shard-*.json
```

The aggregator verifies both sets of versioned projects and recomputes
`summary.prior_failures` from the current measurements. The full tier
still determines the exit code. An earlier import-only run can identify
the projects for an edit trial. Timing comparisons using `--baseline`
still require the same edit count.

To check reproducibility, run the import-only retry independently
on the same viewer as the current shards. For a previous import-only
report and current shards measured with page geometry enabled, run

```bash
python3 scripts/run_browser_suite.py --tier full --strict --require-automatic \
  --verify-page-geometry --case-timeout 300 --baseline artifacts/previous.json \
  --failed-only --output artifacts/retry.json
python3 scripts/aggregate_browser.py --tier full --require-automatic \
  --prior-run artifacts/previous.json --retry-run artifacts/retry.json \
  --output artifacts/recheck.json artifacts/browser-shard-*.json
```

`--retry-run` requires exactly the failed versions in the selected tier,
a successful independent import of each and the same manifest, build,
browser, viewport and geometry setting. Initial entry selection, page
counts, painted samples, PDF lengths, diagnostics, page errors and page
sizes must agree. The aggregator ignores timings, records the count in
`summary.prior_failures.standalone_matches` and exits with an error on
missing or inconsistent evidence.

### Compare every browser page size

With Poppler's `pdfinfo` on the path, run the following after fetching
the full source tier.

```bash
python3 scripts/run_browser_suite.py --tier full --verify-page-geometry \
  --require-automatic --output artifacts/geometry.json
```

The runner downloads each new PDF and compares its page count and every
sheet's dimensions with `data-page-sizes` and the corresponding SVG
`viewBox`. All three measurements must agree within 0.05 PDF points on
each axis. The check fails on missing data, more than 1,024 pages,
downloads over 128 MiB or a `pdfinfo` failure. Any failure returns nonzero
even with a baseline.

`summary.page_geometry` counts successful imports and their pages and
records the largest difference in points. The downloads are temporary.
This check precedes timed edits. With the PDF wrapper check below, it
also verifies each edited download. The one-edit report uses
`edited_page_geometry`. Longer runs record `page_geometry` for each edit.

### Verify the PDF wrapper

The default browser check for `1412.6980v9` requires all 15 sheets.
The worker scrolls to each one, waits for the SVG to mount and checks for
one visible, decodable Letter image covering the sheet. `included_images`
counts those images. The general three-page sample stays in `painted_pages`.

After fetching the pinned sources, use Poppler's `pdfinfo` and `pdftoppm`
for a stricter check of both outputs before and after one keyboard edit.

```bash
python3 scripts/run_browser_suite.py --tier full --case 1412.6980 \
  --verify-included-pdf --require-automatic --output artifacts/wrapper.json
```

The worker captures every SVG at one CSS pixel per PDF point and clicks
**Download PDF**. It then replaces the wrapper's `pages=1-last` selection
with `pages={3,3-last}`. This changes the second visible sheet from page 2
to a new occurrence of page 3. The viewer must record a fresh revision
and a visible edit sample. The worker repeats the captures and download
for all 14 sheets in the new sequence.

For a longer trial add `--visible-edits N` (1–10). The second edit changes
the selection to `pages={2,2-last}`, producing 15 sheets with a new second
occurrence of page 2. Later edits alternate these two ranges. Each edit
must change the second visible sheet, advance the revision and publish
a fresh download. Every build must have zero compiler, asset and page-renderer
diagnostics. To verify all ten revisions and their physical page sizes, run

```bash
python3 scripts/run_browser_suite.py --tier full --case 1412.6980 \
  --visible-edits 10 --verify-page-geometry --case-timeout 300 \
  --require-automatic --output artifacts/wrapper-edits.json
```

The reference is the single PDF inside the SHA-256-verified source archive.
Poppler checks page counts and renders the reference and each download
at 72 dpi. The runner maps centered Letter content on Letter or A4 sheets
to a common grid of four-point cells. It compares ink below grayscale 240
in each screenshot and downloaded page against every source page.
The intended source page must have cosine similarity at least 0.80,
beat every other page by at least 0.03 and have an area-adjusted ink ratio
between 0.60 and 1.40. Blank, missing and reordered sheets fail.
For one edit the report keeps four lists of page numbers, scores and
verdicts under `included_pdf`. For longer trials `included_pdf` contains
the initial preview and export scores, and `range_edits` lists each
revision with its own scores and counts. Only the consecutive edits that
pass both comparisons count toward the completed samples. All screenshots,
rasters and downloads are temporary.
The check returns nonzero on any failure even with a baseline.

### Optional edit-to-visible measurements

`--visible-edits N` adds 1–10 sequential keyboard edits per project after
the import and PDF checks. By default the runner stops at import. For example,

```bash
python3 scripts/run_browser_suite.py --tier smoke --visible-edits 2 \
  --require-automatic --output artifacts/edits.json
```

For `1412.6980v9`, `--visible-edits N` runs the Poppler checks and N
range edits described above. Its row has `edit_kind: pdf_range`. The report
splits latency by `word` and `pdf_range` in `summary.edit_to_visible_by_kind`.
The standalone `--verify-included-pdf` check performs one edit and records
`range_samples`. Combining both flags adds no extra edit.

For the word workload the worker looks for a 4–24 letter ASCII word on the first,
middle and last pages in order. If these have no eligible text, it checks
pages two and three, the penultimate page and the two quarter points.
It skips duplicates and checks at most 32 candidates per page. The selected
text must match the rendered word in the entry file or an included TeX file.
A PDF-only project may have no eligible word and fails this trial.
Each new revision must produce one latency sample and show the replacement
in the clipped preview before the next edit. Missing targets, ambiguous
markers, excluded edits, timeouts and offscreen results fail the project.
No edit is retried to fill the sample.
An edit run returns a nonzero status on any failure, even with a baseline.
Use the same edit count for both runs when comparing reports.
`--case-timeout` includes all edits in the attempt.

Long documents can still be compiling when the previous 32-second wait
expires. The harness now waits up to 152 seconds for a pending measurement,
covering the viewer's 120-second WASI compile limit, 30 seconds for commit
and paint, and two seconds for polling. The outer attempt deadline still
applies. This wait does not change measured durations or performance limits.

For `edit/excluded` and `included_pdf/range_excluded`, the optional
`edit_exclusion` field identifies a single viewer reason (`timedOut`,
`failed`, `superseded`, `unchanged` or `notVisible`). These failures retain
their original categories for baseline comparison. A polling timeout and
a whole-attempt `worker/timeout` remain distinct from a viewer exclusion.

Each `samples` row holds the revision followed by four integer durations in
microseconds, in order from edit to submit, submit to commit, commit to visible
and edit to visible. The runner checks revision order and allows two
microseconds of rounding error in the sum. The worker can return a completed
prefix on an edit failure. `summary.edit_to_visible` includes those samples in
its nearest-rank `p50_us` and `p95_us` and reports `requested` and `completed`
counts across recorded projects. The timings reflect browser paint opportunities.
They exclude initial import and do not measure physical display latency.

### Deployment verification on latexd dec2ef20

The [deployed viewer](https://github.com/seo-rii/latexd/commit/dec2ef20b7a72c4f8c32353af7a084432b1da752)
automatically selected the entry and produced a new PDF on all 100 projects.
A separate Chromium run checked all 4,108 initial page sizes against the
SVG view boxes and the downloaded PDFs. The largest deviation was 0.000015 pt.
This measures agreement between two outputs of latexd. The original paper
page counts matched 10 of the 100 browser builds.

On `1412.6980v9` the initial project displayed 15 sheets. Ten consecutive
keyboard edits then alternated between 14 and 15 sheets. All 160 preview
captures and all 160 exported pages matched the requested source pages
under the thresholds above. No compiler, asset or page diagnostics appeared.
The PDF-only range edits took 545.9 ms at p50 and 669.2 ms at p95 on this
Chromium 145 run. This small sample is specific to the machine and workload.

With the full source corpus available locally, repeat the range trial against
these exact deployed assets using

```bash
python3 scripts/run_browser_suite.py --tier full --case 1412.6980 \
  --verify-included-pdf --verify-page-geometry --visible-edits 10 \
  --strict --require-automatic --case-timeout 300 --url https://seorii.page/latexd/ \
  --expected-sha256 774d6fb8b6b03438bfdd5ac839f2d5bb65a75542ecb4ead420636bbc5234423e \
  --expected-viewer-sha256 c9ebf7c82ef1f846997e4d5b0a996035cbb78d8e85a177e28005c1048d49677a \
  --output artifacts/wrapper-edits.json
```

### Local Chromium recheck on latexd 4985da52

After support for multiple bibliography files landed, the browser-only
build of `4985da5243b7fa0951d19c561ae78590052a855e` passed the full tier
and the independent retry with the suite at `fb8ba40`. The Chromium
version, viewport, WASI digest and checks were the same as below. The
new viewer digest was
`d9cec866e1feb8ca9b33de7da34b59a46042a9cc4986a569090a5792b43b08e8`.

| Check | Previous failures | Full development tier |
| --- | ---: | ---: |
| Automatic import and PDF export | 29/29 | 100/100 |
| Visible edits | 58/58 | 200/200 |
| Page sizes matching the downloaded PDF | 2,026/2,026 | 4,160/4,160 |
| Sampled pages displaying content | 87/87 | 300/300 |
| Compiler diagnostics | 122,430 in 29 projects | 223,513 in 99 projects |
| Edit to visible, median | 2,234.1 ms | 1,606.7 ms |
| Edit to visible, p95 | 29,032.9 ms | 11,136.3 ms |

All 29 initial results agreed between the independent and full runs.
No uncaught page errors occurred. The maximum page size difference was
0.000015 pt. The 10-edit `1412.6980v9` trial passed all 160 preview and
160 export checks, with a median of 363.3 ms and p95 of 459.9 ms.
Timings include concurrent work on the same host.

### Local Chromium recheck on latexd 3207330d

The browser-only build of `3207330da1903d0d0f8765d3d38ede373a5f9814`
used Chromium 145.0.7632.6 at 1440 × 1000. The runner from `4d4c8a6`
and aggregator `9ceac4c` checked three full-tier shards, the original
71/100 import baseline and a separate import-only retry. The initial
measurements agreed for all 29 previous failures. Even across the two
viewer builds in this section and the next, all 100 projects retained
their page counts, PDF lengths, painted page counts, page sizes and
diagnostic counts.

| Check | Previous failures | Full development tier |
| --- | ---: | ---: |
| Automatic import and PDF export | 29/29 | 100/100 |
| Sampled pages displaying content | 87/87 | 300/300 |
| Page sizes matching the downloaded PDF | 2,026/2,026 | 4,160/4,160 |
| Uncaught page errors | 0 | 0 |
| Projects with compiler diagnostics | 29 | 99 |
| Visible edits | 58/58 | 200/200 |
| Edit to visible, median | 2,547.4 ms | 1,776.0 ms |
| Edit to visible, p95 | 39,857.9 ms | 14,333.5 ms |

The maximum size error was 0.000015 pt. These timings include contention
with concurrent builds. The counts check viewer behavior. They do not
establish typesetting agreement with the original papers.

In a separate `1412.6980v9` trial, 15 pages appeared first and 10 range
edits alternated between 14 and 15 pages. All 160 preview and 160 export
comparisons passed the source-page checks without diagnostics. Median
time to visible was 536.6 ms and p95 was 976.9 ms.

The WASI digest was
`9da78f90a9b9d6c63f153290f6ee5499603a76f552b48378e7f93c48f38ee1ec`
and the viewer digest was
`41ed8ccddbc552609585c95740489185c918a779b19558bef216d377f651d428`.

### Local Chromium recheck on latexd 33ceaf77

The browser-only build of `33ceaf777753e7081b109c59e1081ee62978c836`
used Rust 1.94.0 and Chromium 145.0.7632.6 at 1440 × 1000. The runner
was `aa652c0963fe679b50e7aa4638fee4a37646b364`. The aggregator in
`4d4c8a6` checked three complete shards against the versioned IDs in the
original 71/100 import report. An independent `--baseline … --failed-only`
run on the same assets tested all 29 previous failures without edits.

| Check | Previous failures | Full development tier |
| --- | ---: | ---: |
| Automatic import and PDF export | 29/29 | 100/100 |
| Sampled pages displaying content | 87/87 | 300/300 |
| Page sizes matching the downloaded PDF | 2,026/2,026 | 4,160/4,160 |
| Uncaught page errors | 0 | 0 |
| Projects with compiler diagnostics | 29 | 99 |
| Visible edits | 58/58 | 200/200 |
| Edit to visible, median | 2,283.1 ms | 1,412.7 ms |
| Edit to visible, p95 | 21,206.9 ms | 8,805.0 ms |

The two runs agreed on the page counts, PDF lengths, painted samples,
page size measurements and diagnostic counts for all 29 projects. The
maximum page size error was 0.000015 pt. The full workload included 198
word edits and two PDF range edits. These timings reflect concurrent
shards and other local work. The checks measure viewer consistency.
Comparison with the original papers and with pdfTeX uses separate tests.

The local WASI digest was
`9da78f90a9b9d6c63f153290f6ee5499603a76f552b48378e7f93c48f38ee1ec`
and the viewer digest was
`b11872255fe4a35d25fccdb2cec9222884544e1a8db354c3d9a2ec018cdd3ff4`.
The latter includes build-specific assets.

### Full browser measurements on latexd 848998f8

The [deployed viewer](https://github.com/seo-rii/latexd/commit/848998f83819f58d20a764ff334211cec4214fe2)
opened all 100 pinned projects automatically in Chromium 145.0.7632.6 at
1440 × 1000. The d680c732 deployment opened 71. All 29 previous failures
produced a new PDF and displayed content on the sampled pages. All 100
projects still emitted compiler diagnostics.

The separate one-edit workload initially located eligible text on 98
projects. Looking beyond the three sampled pages found a word on
page two of `2006.11239`. A full rerun verified all 100 imports and 99
visible edits. The command exited nonzero for `1412.6980`, a PDF wrapper
with no selectable source word. The native renderer included 15 pages
there and the browser emitted one. The current runner rejects that one-page
output during import and measures the range edit on compatible builds.

To repeat the edit workload against these assets, fetch the full source
tier first, then run the following from this repository. A newer deployment
with different assets will fail the digest check.

```bash
python3 scripts/run_browser_suite.py --tier full --require-automatic \
  --visible-edits 1 --case-timeout 300 --url https://seorii.page/latexd/ \
  --expected-sha256 f0af015d08075ef03b7932cb32261b0c9ef41a85694356afc065d206cea79708 \
  --expected-viewer-sha256 77374ceb93ea82ec5655ac37d3b119c2d0b03d0d3fb1a3b4f9737a321d14a46c \
  --output artifacts/full-edits.json
```

## Component PDF diff

The repository also vendors 19 small, MIT-licensed cases for isolated text,
front matter, headings, formatting, lists, math, tables, citations, references,
links, columns, page and line breaks, source navigation, and minipages. These
owned fixtures may be retained with their complete render output:

```bash
python3 scripts/validate_component_manifest.py
python3 scripts/run_component_suite.py \
  --latexd ../latexd \
  --tier full
```

Each case checks the RenderEvent stream, Document IR, PageDisplayList, extracted
PDF text, page count, and every rasterized page. Navigation cases also verify
display page identities, the page and XYZ coordinates of each expected latexd
PDF destination, and the corresponding heading on that page in both PDFs. Reports include both
PDFs and color-coded PNG diffs to help diagnose syntax-level regressions. See
[`docs/component-diff.md`](./docs/component-diff.md) for the artifact layout,
threshold policy, and fixture contribution rules.

## Browser PK checks

With a sibling latexd checkout and TeX Live's `mf` and `gftopk` on PATH, run

```bash
cargo build --locked --manifest-path ../latexd/Cargo.toml -p tex-engine-wasi --example pkcheck
python3 scripts/run_pk_checks.py --pkcheck ../latexd/target/debug/examples/pkcheck
```

The check creates a temporary four-glyph font at 300, 600, 720 and 1200 dpi.
The native example supplies only the GF to the browser's file handler and
requests a PK. It compares each glyph's dimensions, offsets and pixels with
the installed converter's result. Different PK compression is allowed.

Add `--installed` for 32 more font sizes using locally installed Computer
Modern, EC and LaTeX fonts. The full comparison expects 36 fonts and 4,058
glyphs. Missing fonts, incomplete conversions and mismatches fail the run.
All generated files stay in temporary directories.

### Run METAFONT source in the viewer

Use Node 22.24 or another release with TypeScript stripping, the same
`pkcheck` binary and TeX Live's `mf`. No browser bundle is required.

```sh
python3 scripts/run_metafont_checks.py --latexd ../latexd --pkcheck ../latexd/target/debug/examples/pkcheck --slopes
```

The harness runs the viewer's TypeScript interpreter before invoking `mf`
in a new directory for each program and resolution. The TFM files must
match byte for byte. `pkcheck` compares the decoded PK with the glyphs
from the reference GF. Eleven programs cover fills, erasing, pens, loops,
macros, dimensions and cubic contours with explicit or automatic control points.
The macro program uses a single-expression `vardef` for dimensions and
nested `def` calls with numeric and pair `expr` arguments for filled shapes.
A second program passes variable names and subscripts as `suffix`, replays
a contour as `text` and redefines a nested expression macro between glyphs.
The automatic cases include two arches closed by a straight edge and
two smooth cycles. A further four glyphs vary tension on open and cyclic
paths, including different tensions at the two ends of a segment. Directed
curves specify tangents by name, angle or vector and set the endpoint curl.
At four resolutions these programs yield 44 fonts and 184 glyphs. `--slopes` adds
128 small triangles per resolution for a total of 48 fonts and 696 glyphs.
Other slopes, curved fills and pen strokes can still produce pixel differences
from METAFONT.

## LuaTeX INITEX checks

Run eight small synthetic jobs locally with installed LuaTeX, Computer Modern
(`cmr10`), Poppler (`pdfinfo`, `pdftoppm`, `pdftotext`) and Python 3.11+.
The jobs need no format files, paper sources or downloads. From this checkout
with a sibling latexd checkout, build the optional native LuaTeX profile and run

```bash
cargo build --locked --manifest-path ../latexd/Cargo.toml -p tex-engine --features luatex --example texrun
python3 scripts/run_luatex_checks.py --texrun ../latexd/target/debug/examples/texrun
```

Add `--dvi` to compare a one-page DVI file byte for byte, including its
engine label and the date set by the test environment.
Pass `--luatex /path/to/luatex` to select a reference installation and
`--timeout 60` to override the per-invocation limit (30 seconds by default,
600 for each LuaLaTeX job). If texrun
cannot discover the installation, set `TEXMFROOTS` to its TeX tree paths.

The jobs exercise macro expansion and integer arithmetic, Lua state across
pages, and local and global count and dimension assignments. The register
job uses `kpse.lookup` to find the TFM, reads a local `\hsize` via `tex.get`,
then checks `font.read_tfm` metrics at 12 pt and the unchanged font count.
A node test
places glyphs in the current font with explicit kern, glue and penalty nodes.
Another calls a registered Lua function in an expanded definition and verifies
that terminal-only output stays out of the log while a Korean marker appears
there intact. A protected Lua command and a copied box test that deferred
code reads the register values at each shipout. The horizontal packing
filter removes a one-point kern before the box width is measured. The
paragraph filter forces a break at a penalty and the document must report
two lines. The final job checks page
and end-of-run callbacks.
Each run must exit successfully and produce the expected immediate writes,
Lua log markers, page count and per-page PDF text.
The check rejects blank pages and compares page size and ink at 50 DPI with
the engine suite's one-pixel tolerance. Temporary outputs are discarded.

Add `--scanners` to call a Lua function during `\edef`. A failed
`token.scan_keyword` must leave the input available for a second,
case-insensitive match. The function then expands a braced label with
`token.scan_string` and a signed integer with `token.scan_int`. It updates
a global count and a local dimension by name. The check compares their
values inside and outside the group and verifies the rendered label.
A second definition checks that `token.scan_token` and `token.scan_int`
consume earlier `token.put_next` batches during the same Lua call.

Add `--modules` to create `helper.lua` and `localpkg/nested.lua` in each engine's
working directory. A two-page job loads the second module through the first,
then calls `require` again on both names after the first shipout. It checks
table identity in `package.loaded`, one log marker per module initialization
and a shared counter in the rendered text. This runs with shell escape disabled.

Add `--plain` to run a separate job with the installed `plain.tex`, its fonts
and hyphenation patterns. Each engine builds its own format and loads it in a
fresh process. The check verifies that the TeX macro and count register survive
the round trip and that an ordinary Lua global is unset. A `pre_dump` callback
installs a function compiled by `load` in slot 7. Both restored jobs must call
the stored function to compute the number rendered on the page.

Use `--bare` to start texrun with `--lua-bare` on INITEX jobs. The document
or distribution format must enable its own extended primitives. The switch
does not affect the reference program or jobs restored from a dump.

Add `--luatex-format` to exercise the distribution's `luatex.ini` with its
Lua modules and generated language data (`language.dat.lua`). In separate
empty directories, each engine builds `luatex.fmt` and starts a new process
that explicitly loads its local file. The job allocates a register with
plain TeX's `\newcount` and stores a value computed by Lua. The check reads
`\fmtname` and the value from the log and verifies the value in the output
file and on the rendered page. Both format checks can run together.
Neither requires a LuaLaTeX format.

Pass `--ltluatex` with the LaTeX base files installed to build another
`luatex.ini` format and load `ltluatex.tex` in the restored job. The page
must contain both the value of an allocated attribute and the result of
calling a Lua function through a control sequence. This tests the kernel's
Lua support on plain TeX. It does not build `lualatex.ini`.

Add `--expl3` to load the installed `expl3.lua` over the same plain format.
The test invokes its `tex_strcmp:D` command from an expanded definition
and checks the three comparison results in both a file and the PDF. This
isolates Lua module initialization and argument scanning from the rest of
the LuaLaTeX format build.

Use `--lualatex-format` to build the installed `lualatex.ini` in two empty
directories with LuaHBTeX and texrun. Select the reference binary with
`--luahbtex /path/to/luahbtex`. The test requires matching LaTeX kernel
dates, the L3 programming layer and nonempty format files. Each engine then
loads its own local format in a fresh process. The restored kernel must
report the same `\fmtversion`, and Lua must compute 42. Both steps require
a spotless texrun history and no pages.

A second fresh process loads the same format and typesets a one-page
`article`. The checker verifies the Lua log marker, the calculated answer
in the PDF, the page number and matching page size and ink at 50 DPI.
Font fallback warnings are allowed. A job may use OT1 Computer Modern
when the OpenType font loader is unavailable.

The final job runs a two-page article twice with the same format and
working directory. A local Lua module increments a private counter across
pages. Its two calls must print 41 and 42. The second pass must resolve
the section and page references, and both engines must write identical
final `twopage.aux` bytes. The checker compares both rendered pages and
their text, including an equation and the page numbers. It allows spacing
differences around extracted superscripts.

### Installed luaotfload request parser and startup

```sh
python3 scripts/run_luatex_checks.py --texrun ../latexd/target/debug/examples/texrun --luaotfload
```

With TeX Live 2023's `luaotfload`, `lualibs` and `lua-uni-case` installed, this adds a separate
INITEX job to the default checks. The extra texrun process receives
`--lua-large-modules`. Both engines must load the installed Lua modules and
match three requests using the package's LPeg grammar. The checker verifies
the file lookup with node mode, Latin script and ligatures, a family name
with HarfBuzz mode, and a bracketed path with kerning enabled. The installed
case-folding module normalizes the family name and Greek sigma forms. Both jobs
must report all three results in order and produce no pages. The texrun
job must also report history zero.

Combine `--luaotfload` with `--lualatex-format` or `--opentype` to also check
the installed package's startup during a fresh format restore. Each side
must expose the font and parser tables, register `pre_linebreak_filter`,
`hpack_filter`, `glyph_stream_provider` and `define_font`, and parse a file
request in node mode. The probe depends on the kernel to initialize the
package. With the hooks installed it selects `cmr10` at 12 pt using `\font`
and checks the loaded size, width and height of A, and quad. It packs
`AV office` into a horizontal box, exercises the installed `hpack_filter`
and checks the exact width in scaled points. A separate paragraph uses
TeX's paragraph primitive before any class is loaded. The test compares
the line count, height and depth after `pre_linebreak_filter`. It produces
no pages and requires texrun history zero.

With `--opentype` as well, the probe then calls the installed `define_font`
on an explicit Latin Modern OpenType file. Both engines must produce the
expected PostScript name, format, size and 821 character entries. It
compares glyph numbers and rounded widths, heights and depths for A, V,
U+00E9 and U+FB03. This inspects the returned font table without installing
it.

A second job with both options selects the same file at 10 pt with
`\font` as its first font request, before any TFM lookup or direct call to
the callback. It reads back all 821 character slots from `font.getfont`,
including private-use slots. It compares glyph indices and widths, heights
and depths in scaled points by character number. It also checks the box
dimensions of `AV ffi Café`, PDF text, font embedding and page ink.
A failed callback or a nonzero texrun history fails the check.

The extra texrun restores use `--lua-large-modules`. The regular article
jobs keep their original settings. Font database creation and automatic
selection of an OpenType family remain outside this probe. Use
`--opentype` for the native rendering check.

### OpenType in LuaLaTeX

```sh
cargo build --locked --manifest-path ../latexd/Cargo.toml -p tex-engine --features luatex,opentype --example texrun
python3 scripts/run_luatex_checks.py --texrun ../latexd/target/debug/examples/texrun --bare --opentype
```

`--opentype` includes `--lualatex-format` and requires Latin Modern and
`pdffonts`. The extra article requests LMRoman10-Regular at 16pt by
filename and PostScript name. Both outputs must embed that design with
Unicode maps. The harness checks the current font, the width and glyph
index of A, the em size, extracted text including an accent, ligatures
and an em dash, and the rendered page. This tests explicit requests.
The reference uses `luaotfload`. The target uses its native shaper and
can still report an OT1 fallback during kernel initialization.

## Renderer benchmark

[`corpus/render-benchmarks-cc0.json`](./corpus/render-benchmarks-cc0.json)
pins two CC0 papers that both renderers must complete. The benchmark builds
latexd in release mode, then compares repeated fresh-project `latexd render-ir`
runs with single-pass TeX Live `pdflatex` runs:

```bash
python3 scripts/run_renderer_benchmark.py \
  --latexd ../latexd \
  --iterations 5 \
  --warmups 1
```

The runner reports every sample plus mean, median, range, standard deviation,
and `pdflatex mean / latexd mean` speedup. Compilation, downloads, and source
copying are excluded. After timing, an additional render compares page count,
normalized extracted-text recall, precision, Jaccard overlap, and per-page
raster ink overlap across every page index produced by both renderers. Those
correctness metrics are gated but excluded from timing. A renderer or diff
failure fails CI, but there is no speed threshold because hosted runners are
noisy. See
[`docs/renderer-benchmark.md`](./docs/renderer-benchmark.md) for the exact
measurement contract and fidelity caveat.

## CI integration

This repository runs harness and component-diff checks on pushes and pull
requests. Trusted pushes run the ten-paper licensed smoke corpus. Scheduled
runs execute all 100 papers as ten stable shards, with at most two corpus jobs
fetching from arXiv concurrently. Full runs publish a metrics-only
`licensed-corpus-full-coverage` artifact and check completeness across shards.
`workflow_dispatch` can select either corpus
tier. The component diff uses its full tier in scheduled runs. The repository
also accepts a `latexd-push` `repository_dispatch` event
for installations that provide a cross-repository GitHub App or fine-grained
token.

A second weekly workflow, [`browser-corpus.yml`](./.github/workflows/browser-corpus.yml),
builds the static viewer of latexd's main branch once and imports all 100
papers in ten shards. Every paper must open without a manual entry selection,
show two visible edits and agree with its PDF on all page sizes. The combined
report is the `browser-corpus-coverage` artifact. The same run checks the
published viewer: it must serve the WASI module with the digest of that build
and import the smoke tier. A mismatch means that the last deployment failed or
is older than main, or that the Rust release has changed since then. In the
last case a new deployment resolves it.

[`engine-comparison.yml`](./.github/workflows/engine-comparison.yml), also on
manual request, typesets the papers with latexd's TeX-compatible engine and with
pdfTeX and compares the results. See
[`docs/engine-comparison.md`](./docs/engine-comparison.md).

The holdout corpus runs only on manual request through
[`holdout.yml`](./.github/workflows/holdout.yml) and reports totals without
paper rows.

Trusted pushes, weekly runs, manual runs, and `latexd-push` dispatches also run
the renderer benchmark with three measured samples per renderer and paper.
Results appear in the Actions job summary and in a 30-day
`renderer-benchmark-summary` artifact containing metrics-only JSON and
Markdown.

The default `latexd` integration does not need a cross-repository secret.
`latexd/.github/workflows/ci.yml` calls this repository's reusable licensed
corpus, component diff, and renderer benchmark workflows, passing the exact
latexd commit SHA. Its web job also checks out this repository and runs the
browser smoke tier. The implementations stay here while all resulting jobs are
attached to the triggering latexd workflow run.

For a separate run visible in this repository's Actions tab, create a
fine-grained token with Actions write access only to `seo-rii/latexd-tests`,
store it in the latexd repository as `LATEXD_TESTS_DISPATCH_TOKEN`, and add a
dispatch step as documented in
[`docs/cross-repository-trigger.md`](./docs/cross-repository-trigger.md).
