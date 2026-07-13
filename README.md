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
paper versions and runs latexd's PDF text, page-count, first-page raster, and
resource-bound oracle:

```bash
python3 scripts/validate_manifest.py
python3 scripts/run_suite.py --latexd ../latexd --tier smoke
```

Use `--tier full` for all papers. Downloads default to
`~/.cache/latexd-tests/corpus`; override this with `--corpus`. The harness
checks SHA-256 before extracting anything and never uploads paper artifacts.
Each paper runs in a separate process with time and memory limits. The manifest
records narrowly allowed findings for current incompatibilities; a new finding
fails CI, while removal of an old finding is accepted as an improvement.
CI also audits every Git-tracked path and rejects paper-like extensions, binary
signatures, and files larger than 1 MiB.

## CI integration

This repository runs the smoke tier on pushes and pull requests, the full tier
weekly, and either tier through `workflow_dispatch`. It also accepts a
`latexd-push` `repository_dispatch` event for installations that provide a
cross-repository GitHub App or fine-grained token.

The default `latexd` integration does not need a cross-repository secret.
`latexd/.github/workflows/ci.yml` calls this repository's reusable workflow and
passes the exact latexd commit SHA. The test implementation stays here while
the resulting job is attached to the triggering latexd workflow run.

For a separate run visible in this repository's Actions tab, create a
fine-grained token with Actions write access only to `seo-rii/latexd-tests`,
store it in the latexd repository as `LATEXD_TESTS_DISPATCH_TOKEN`, and add a
dispatch step as documented in
[`docs/cross-repository-trigger.md`](./docs/cross-repository-trigger.md).
