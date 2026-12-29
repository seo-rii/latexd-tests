# Comparing the TeX-compatible engine with pdfTeX

latexd has a second, opt-in path: the crate `tex-engine`, which runs the installed
LaTeX kernel, classes and packages. The oracle suite measures the default path
against the PDF of arXiv, which was made years ago with other package versions.
The engine reads the same files as the installed pdfTeX, so the two must give the
same pages.

```bash
python3 scripts/run_engine_comparison.py --latexd ../latexd --tier full --edits 5
```

This needs a TeX Live installation with `pdflatex`, BibTeX and the packages of the
papers, a Rust toolchain and Poppler. `--case`, `--shard-index`, `--shard-count` and
`--jobs` select the work and share it out.

## What is compared

Both programs typeset a copy of the sources three times without shell escape and
with the same date. If the sources have no `.bbl` file, BibTeX makes one after the
first pdfTeX run and both programs use it.

- **Pages.** `pdftoppm` draws both PDF files at 50 dpi. A page differs if its size
  differs or if a dark pixel has no ink within one pixel on the other page.
- **Transcript.** The `.log` files without the banner, the memory statistics, the
  names of font and map files and the object numbers. The report counts papers with
  equal transcripts.
- **Written files.** `.aux`, `.toc`, `.out`, `.lof` and `.lot`, byte for byte.
- **Edits.** With `--edits N`, one session of the engine gets N random edits of the
  text, each followed by one more key. Pages, source positions, transcript and
  written files must equal those of a clean run each time.

| Result | Meaning |
| --- | --- |
| `equal` | Same number of pages and no page differs |
| `different` | Both made a PDF, and a page or the number of pages differs |
| `both_failed` | No PDF from either program, usually a class that is not installed |
| `reference_failed` | A PDF from the engine only. It goes on after errors that end pdfTeX |
| `engine_failed` | A PDF from pdfTeX only |
| `timeout` | One of the programs took longer than `--case-timeout` for one run |

The command fails for `different`, `engine_failed` and an edit that gives another
result than a clean run. A random edit can make a document that never ends, in
pdfTeX as well. The report counts these papers as `not_ended`, and they do not fail.

The report contains counts, times and both commits. Sources, logs and pages stay in
temporary directories that are deleted.

## Holdout

With `--manifest corpus/holdout.json` the report has totals only, and the command
does not fail. The [handling rules](./holdout.md#handling-rule) apply. Differences
have to be found with development papers or small fixtures.

## Results of December 2026

Three passes, 50 dpi, three edits per paper with seed 11, TeX Live 2023 of Ubuntu
24.04. The corpus ran with latexd `3a6cdfd`, the holdout with a later build of the
same day. The runs shared four cores with other work, so the times are upper limits.

| | Development corpus | Holdout |
| --- | ---: | ---: |
| Papers | 100 | 30 |
| `equal` | 88 | 24 |
| `different`, `engine_failed` or `timeout` | 0 | 0 |
| `both_failed` | 10 | 6 |
| `reference_failed` | 2 | 0 |
| Compared pages | 2881 | 438 |
| Pages that differ | 0 | 0 |
| Papers with equal transcripts | 99 | 30 |
| Papers with equal written files | 99 | 30 |
| Papers with edits | 93 | 29 |
| Edits equal to a clean run | 279 of 279 | 87 of 87 |
| pdfTeX, all passes | 533 s | 65 s |
| Engine, all passes | 541 s | 86 s |

The two `reference_failed` papers are 1912.01703, which needs `minted` with shell
escape and ends after 100 errors, and hep-ph/0603175, where pdfTeX ends with a fatal
error about a link. The transcript and the written files of the latter are also the
ones that differ.

`both_failed` depends on the machine. These papers need a class or a package that is
not installed there.
