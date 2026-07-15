# latexd-tests

External, license-aware corpus tests for
[`seo-rii/latexd`](https://github.com/seo-rii/latexd). The suite exercises
real, well-known arXiv papers without vendoring their source, PDF, extracted
text, or raster derivatives.

## Corpus

[`corpus/famous-arxiv-non-cc0.json`](./corpus/famous-arxiv-non-cc0.json)
currently pins seven papers:

- Attention Is All You Need
- BERT
- Deep Residual Learning for Image Recognition
- Generative Adversarial Networks
- Adam
- Learning Transferable Visual Models From Natural Language Supervision (CLIP)
- Language Models are Few-Shot Learners (GPT-3)

These entries are not CC0. See [`PAPER_LICENSES.md`](./PAPER_LICENSES.md) before
running or extending the suite. The repository's MIT license applies to the
harness and metadata only.

## Local use

Prerequisites are Python 3.11+, a stable Rust toolchain, and Poppler utilities
(`pdftotext`, `pdfinfo`, and `pdftoppm`). The smoke tier downloads three fixed
paper versions and runs latexd's PDF text, page-count, all-page raster, and
resource-bound oracle:

```bash
python3 scripts/validate_manifest.py
python3 scripts/run_suite.py --latexd ../latexd --tier smoke
```

Use `--tier full` for all papers. Downloads default to
`~/.cache/latexd-tests/corpus`; override this with `--corpus`. The harness
checks SHA-256 before extracting anything and never uploads paper artifacts.
Each paper runs in a separate process with time and memory limits. The manifest
requires every pinned paper to build and pass its text, page-count, raster, and
resource checks without an allowed finding; any new finding fails CI.
The fidelity pass rasterizes every common page at 36 DPI by default; use
`--raster-dpi` to change that local/CI tradeoff. Reports distinguish semantic
layout, included-PDF passthrough, and mixed render paths by inspecting the
generated Document IR. See
[`docs/licensed-corpus-fidelity.md`](./docs/licensed-corpus-fidelity.md) for the
metric definitions, measured baselines, and calibrated per-paper gates.
CI also audits every Git-tracked path and rejects paper-like extensions, binary
signatures, and files larger than 1 MiB.

## Component PDF diff

The repository also vendors 17 small, MIT-licensed fixtures for isolated text,
front matter, headings, formatting, lists, math, tables, citations, references,
links, columns, page and line breaks, and minipages. Unlike the downloaded paper
corpus, these owned fixtures may be retained with their complete render output:

```bash
python3 scripts/validate_component_manifest.py
python3 scripts/run_component_suite.py \
  --latexd ../latexd \
  --tier full
```

Each case checks the RenderEvent stream, Document IR, PageDisplayList, extracted
PDF text, page count, and every rasterized page. Reports include both PDFs and
color-coded PNG diffs, which makes syntax-level regressions substantially easier
to diagnose than a whole-paper score. See
[`docs/component-diff.md`](./docs/component-diff.md) for the artifact layout,
threshold policy, and fixture contribution rules.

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
requests. Trusted pushes run the licensed smoke corpus, scheduled runs use its
full tier, and `workflow_dispatch` can select either corpus tier. The repository
also accepts a `latexd-push` `repository_dispatch` event for installations that
provide a cross-repository GitHub App or fine-grained token.

Trusted pushes, weekly runs, manual runs, and `latexd-push` dispatches also run
the renderer benchmark with three measured samples per renderer and paper.
Results appear in the Actions job summary and in a 30-day
`renderer-benchmark-summary` artifact containing metrics-only JSON and
Markdown.

The default `latexd` integration does not need a cross-repository secret.
`latexd/.github/workflows/ci.yml` calls this repository's reusable licensed
corpus, component diff, and renderer benchmark workflows, passing the exact
latexd commit SHA. The implementations stay here while all resulting jobs are
attached to the triggering latexd workflow run.

For a separate run visible in this repository's Actions tab, create a
fine-grained token with Actions write access only to `seo-rii/latexd-tests`,
store it in the latexd repository as `LATEXD_TESTS_DISPATCH_TOKEN`, and add a
dispatch step as documented in
[`docs/cross-repository-trigger.md`](./docs/cross-repository-trigger.md).
