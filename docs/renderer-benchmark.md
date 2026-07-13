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

`latexd_speedup_vs_pdflatex` is calculated as:

```text
pdflatex mean time / latexd mean time
```

A value above `1.0` means latexd was faster. The suite value uses the sum of
the per-paper means, so each paper contributes one document render to the
comparison.

## Interpretation

The benchmark fails when a renderer does not finish or does not produce a PDF.
It deliberately has no speed threshold because shared GitHub runners are
noisy. The JSON and Markdown reports are regression evidence, not a claim that
the two PDFs have equivalent visual or semantic fidelity. Compatibility and
render-diff tests remain separate gates.

Run it locally with:

```bash
python3 scripts/run_renderer_benchmark.py \
  --latexd ../latexd \
  --iterations 5 \
  --warmups 1
```

GitHub Actions writes the Markdown report to the job summary and uploads only
`summary.json` and `summary.md` as the `renderer-benchmark-summary` artifact.
