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
papers, a Rust toolchain, Poppler and MuPDF tools. Use `--case`, `--shard-index` and
`--shard-count` to select development papers. `--jobs` sets the number of workers.

On Ubuntu 24.04 include the `feynmf` package and check that
`kpsewhich feynmp.sty` succeeds. This lets the two programs typeset all
33 pages of the public case `1803.09742`. In an isolated TeX Live 2023
comparison the pages, logs and auxiliary files agreed and all three edit
trials matched fresh runs. The test does not run an external drawing tool.

## What is compared

Both programs typeset a copy of the sources three times without shell escape and
with the same date. If the sources have no `.bbl` file, BibTeX makes one after the
first pdfTeX run and both programs use it. Each pass starts with the job PDF
removed from the working copy. Only a nonempty PDF from the last pass counts.
TeX can still produce a usable PDF after a recoverable error.

- **Pages.** `pdfinfo` must report a positive page count for each PDF. `pdftoppm`
  draws it at 50 dpi. The harness requires exactly one readable raster for each
  page from 1 through that count, in numeric order. Decoder failure, timeout or an
  incomplete raster set stops the comparison. Poppler warnings and redundant
  path closures must match on both sides, ignoring byte offsets. Other engine
  syntax errors stop the comparison. For warnings or a syntax error confined
  to the reference, MuPDF must also render every page of both documents.
  The report counts the union of pages that differ in either renderer, with
  separate counts for shared path errors, reference errors and pages checked
  twice. An all-blank independent reference render is rejected.
  A page differs if its size differs or if a dark pixel has no ink within one
  pixel on the other page. An unpaired page on either side also counts as a
  difference. The total uses the larger page count of each pair.
- **Transcript.** The `.log` files without the banner, the memory statistics, the
  names of font and map files and the object numbers. The report counts papers with
  equal transcripts.
- **Written files.** `.aux`, `.toc`, `.out`, `.lof` and `.lot`, byte for byte.
  A file on just one side counts as a difference even when it is empty.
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

The development command requires at least one compared page. It fails for
`different`, `engine_failed` or `timeout`. With `--edits N` greater than zero,
at least one edit must be compared and all completed edits must agree with a
clean run. A process failure, a partial result or extra trials fail the check
and count as `incomplete`. A random edit can make TeX run forever. Such timeouts
(`not_ended`) and documents where editrun explicitly found no editable text
(`no_text`) are reported separately and do not in themselves fail the check.

The development report includes counts and times per paper. Transcripts and
auxiliary files are separate measurements. They do not change the page result.
The harness removes working copies, logs and rasters when the run ends.

## Holdout

Use `--manifest corpus/holdout.json` only for a release or milestone. Run from
two clean checkouts or supply the full Git commit IDs for archives. The command
always uses all 30 papers. It refuses case selection, sharding and smaller sets.
Only totals, run settings, the manifest digest and the two commits are published.
The command suppresses individual results, download messages and tool errors.
Findings do not fail a holdout run. A harness failure stops it without a partial
report. Follow the [handling rules](./holdout.md#handling-rule) and investigate
differences with development papers or small fixtures.

## Milestone with complete page sets and independent rendering

TeX Live 2023, 50 dpi, three passes and three edits with seed 11. Both runs used
the same versions of latexd (`80458255e7b6ec796d8d5ba762bf05df4dcf52b7`) and
latexd-tests (`b787c10c8c3cb8ce135ac8b7b227a54c8bd10918`).

| Measurement | Development | Holdout |
| --- | ---: | ---: |
| Papers | 100 | 30 |
| Equal page sets | 88 | 24 |
| No PDF on either side | 10 | 6 |
| Only the reference failed | 2 | 0 |
| Only the engine failed, page differences or timeouts | 0 | 0 |
| Different / compared pages | 0 / 2881 | 0 / 438 |
| Shared path errors | 16 | 0 |
| Reference stream errors | 2 | 0 |
| Pages also checked with MuPDF | 92 | 0 |
| Matching transcripts | 80 | 29 |
| Matching written file sets | 89 | 27 |
| Papers with edits | 93 | 29 |
| Edits agreeing with clean runs | 279 / 279 | 87 / 87 |
| No editable text | 7 | 1 |
| Incomplete or timed-out edit trials | 0 | 0 |

The page result uses the ink-distance test above. Transcript and file counts
include runs without a PDF. The earlier table used an older harness, a different
installation and earlier binaries. The totals alone cannot attribute differences
to any one change.

### Follow-up runs

The paired check at latexd commit `8a8f37a65cc058eaa49f9c0eb3fb1d784f8e03f3`
reproduced the counts in both columns. The development corpus alone was
run again at `e475df55b5b7a0c9119f8b65bdf1ed772608a0e0`. The 88 comparisons
still covered 2,881 pages with zero differing pages and all 279 edits
agreed with clean runs. Transcript and auxiliary file matches remained
at 80 and 89. Both checks used the same suite revision and settings as
the table. No holdout result is attributed to the later build.

## Earlier results of December 2026

These measurements predate the completeness checks above. They used three
passes, 50 dpi, three edits per paper with seed 11, TeX Live 2023 of Ubuntu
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
