# Renderer benchmark methodology

The renderer benchmark compares the release build of `latexd render-ir` with
the `pdflatex` command provided by TeX Live. It uses the two pinned CC0 source
archives in [`corpus/render-benchmarks-cc0.json`](../corpus/render-benchmarks-cc0.json).
Paper source and generated PDFs remain in an ephemeral runner directory.

## Measurement contract

Each sample starts from a fresh copy of the extracted source tree and an empty
output directory. Copy time, source download time, and the one-time Rust
release build are outside the timer. A sample includes process startup and all
work needed to produce and validate one PDF:

- `latexd render-ir` executes the internal VM, builds render events, Document
  IR and display lists, then writes its PDF and debug artifacts;
- `pdflatex` performs one noninteractive, no-shell-escape engine pass and
  writes a PDF.

One warmup sample per renderer is discarded. Measured samples alternate
renderer order to reduce drift from always running one implementation first.
CI currently records three samples per renderer and paper. The report includes
raw sample durations, mean, median, minimum, maximum, population standard
deviation, output size, renderer versions, the exact latexd commit, and machine
metadata.

After all timed samples, the harness performs one additional fresh-project
render per renderer. These validation renders are not timing samples. Poppler
derives three comparison layers:

- `pdfinfo` reports the absolute page-count delta;
- `pdftotext` output is normalized with Unicode NFKC and case folding, then
  compared as unique tokens. `pdflatex_unique_token_coverage` uses pdflatex's
  set as the denominator (recall), `latexd_unique_token_coverage` uses latexd's
  set (precision), and `unique_token_jaccard` uses the union. The current
  benchmark threshold gates recall while all three values remain in JSON;
- `pdftoppm` rasterizes every page at 72 DPI in grayscale. Pixels below `245`
  are ink and the report records per-page binary ink intersection-over-union,
  directional coverage, and differing-pixel ratio, plus suite mean and minimum
  IoU. A page-count mismatch is reported separately; raster metrics cover each
  page index present in both outputs.

The current manifest requires a page-count delta no greater than `2`, text
coverage of at least `0.90`, mean ink IoU of at least `0.08` across every
common page, and per-page ink IoU above `0.01` to reject blank or wholly
unrelated page output. These are gross-regression gates, not pixel-equivalence
claims. The thresholds live beside each pinned case so changes remain
reviewable.

`latexd_speedup_vs_pdflatex` is calculated as:

```text
pdflatex mean time / latexd mean time
```

A value above `1.0` means latexd was faster. The suite value uses the sum of
the per-paper means, so each paper contributes one document render to the
comparison.

## Interpretation

The benchmark fails when a renderer does not finish, does not produce a PDF,
or violates a comparison threshold. It deliberately has no speed threshold
because shared GitHub runners are noisy. The JSON and Markdown reports are
regression evidence, not a claim that the two PDFs have equivalent visual or
semantic fidelity. More exact compatibility and oracle tests remain separate
gates.

Run it locally with:

```bash
python3 scripts/run_renderer_benchmark.py \
  --latexd ../latexd \
  --iterations 5 \
  --warmups 1
```

GitHub Actions writes the Markdown report to the job summary and uploads only
`summary.json` and `summary.md` as the `renderer-benchmark-summary` artifact.
No generated PDF, extracted text, PGM, or diff image is retained.
