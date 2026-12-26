# Component PDF diff suite

The component suite isolates small LaTeX syntax and layout contracts before a
full paper makes a failure difficult to localize. Every fixture is authored for
this repository, carries an MIT SPDX header, and may therefore be retained as a
complete CI artifact with both renderer outputs.

## What is compared

Each case runs the same source through `latexd render-ir` and TeX Live
`pdflatex`. The harness checks four independent layers:

1. Required and forbidden `RenderEvent` kinds.
2. Required and forbidden Document IR block kinds.
3. Required `PageDisplayList` operations.
4. PDF page count, normalized extracted text, and per-page raster ink overlap.

The report keeps `events.json`, `document-ir.json`, `page-display-list.json`,
both PDFs, renderer logs, and three PNGs per page. A diff PNG uses black for
shared ink, blue for latexd-only ink, and red for pdflatex-only ink.

The fixtures explicitly synchronize pdfTeX's media box with the document paper
size. Some TeX installations otherwise retain a system-default A4 media box
while the `article` class computes letter-paper text geometry, which makes a
pixel comparison machine-dependent.

## Navigation fixtures

`forced-break-labels` compares the ordered page-break kinds in both the event
stream and Document IR. It also checks the destination and text on each of
four pages. `included-navigation` checks a jump from the entry file into a
second source file and back. The manifest lists companion files in `inputs`.
The runner copies only declared files into each project. Across all cases
with navigation checks, display page IDs must be nonempty and distinct. The
number of display pages must match the exported latexd PDF.

For each expected anchor, a single matching draw operation must occur on the
specified page, within its bounds. Its primary source span must also occur in
the page's source spans. The referenced UTF-8 byte slice must match the text
or destination name.

The runner also calls Poppler's `pdfinfo -dests` on the exported latexd PDF.
Each expected label must resolve exactly once and point to its declared page.
The exported XYZ position must match the source-validated display point, even
when labels share a page. The report records this point in PDF coordinates
as `(x, height_pt - y)`. The runner allows 0.501 pt per axis for Poppler's
whole-point rounding and floating-point subtraction at half-point boundaries.
The heading must appear on that page in both PDFs according to `pdftotext`,
which catches swapped headings even when the document-wide tokens match.
These checks cover `render-ir` provenance and PDF export. Stateful edits and
publication require the separate daemon test.

## Run locally

Install Python 3.11+, stable Rust, TeX Live `pdflatex`, and Poppler utilities,
then run:

```bash
python3 scripts/validate_component_manifest.py
python3 scripts/run_component_suite.py \
  --latexd ../latexd \
  --tier full \
  --report-dir reports/component-diff
```

Use one or more `--case <id>` arguments while fixing a localized failure. The
runner builds the `latexd` release binary unless `--latexd-bin` names an
existing executable.

## Regression gates

Text recall measures how much unique `pdflatex` text is present in latexd.
Text precision measures how much latexd text is also present in `pdflatex`.
Jaccard overlap penalizes either missing or extra tokens. Raster ink IoU is the
intersection-over-union of thresholded page pixels at 72 DPI.

Raster thresholds are per component because current fidelity differs by
feature. They are conservative floors below measured Linux baselines, not a
claim of pixel equivalence. A lower score must be explained and fixed or
reviewed explicitly; the runner never silently updates a baseline.

## Add a component

Add a small source under `fixtures/components`, include
`SPDX-License-Identifier: MIT` in its first 512 bytes, and register it in
`fixtures/components/manifest.json`. Keep one primary syntax or layout concern
per case. Declare the expected event, IR, and draw-operation boundaries before
calibrating PDF thresholds from a successful local run.

Repository audit rejects non-TeX files in the component fixture directory,
missing MIT headers, fixtures larger than 16 KiB, and paper-like files outside
the licensed corpus policy.

## CI

`_component-diff.yml` is a reusable workflow. `latexd-tests` calls it for every
push and pull request. The `latexd` repository also pins and calls the same
workflow with its exact commit SHA, so each renderer commit receives a
component result without a cross-repository write token. The complete report is
uploaded as the `component-pdf-diff-*` artifact for 30 days and its Markdown
table is appended to the Actions job summary.
