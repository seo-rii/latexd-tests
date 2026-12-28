# Holdout corpus

All 100 papers of the [development corpus](./licensed-corpus-curation.md) have
been used to find and fix defects. A good score there can mean that latexd
fits those papers. The holdout is a second set of 30 papers that nobody
debugs. Its numbers show whether a fix also helps documents that nobody has
looked at.

The selection and handling rules were committed before the first paper was
drawn and before any holdout result existed.

## Selection rule

`scripts/draw_holdout.py` draws the papers. No person picks one.

1. The strata are the 14 fields of the development corpus. The 30 places are
   shared out in proportion to the development counts by the largest
   remainder. Equal remainders go to the field listed first.
2. Each field has a list of primary arXiv categories and a first year, both in
   the script. The months from that year to December 2025 are split into as
   many equal parts as the field has places, so the set covers old and new
   sources.
3. For each place and attempt the script takes the SHA-256 of
   `latexd-tests holdout v1|field|place|attempt`. The first 16 hexadecimal
   digits choose a month in the place's part. The next 16 choose a position
   among the submissions of that month in the field's categories, sorted by
   submission date.
4. The first candidate that passes the checks below takes the place. A
   rejected candidate is logged with the reason, and the next attempt follows.

A candidate must pass these checks, in this order. None of them uses latexd.

| Logged result | Requirement |
| --- | --- |
| `empty_month` | The month has at least one submission in these categories |
| `duplicate` | Not in the development corpus, the renderer benchmark or the holdout |
| `primary_category` | The primary category belongs to the field |
| `metadata` | A license from the manifest's list other than CC0, and a TeX source link |
| `source` | An archive within the harness limits with one clear LaTeX main file |
| `pdf_pages` | An official PDF of 3 to 100 pages |
| `pdf_text` | At least 200 words of extractable text in that PDF |

A paper stays in the set however badly latexd renders it. The 100-page limit
keeps one run within a CI job, so the holdout says nothing about books.

[`corpus/holdout.seed.json`](../corpus/holdout.seed.json) keeps the complete
draw log, including rejected candidates.
[`corpus/holdout.json`](../corpus/holdout.json) pins version, source digest
and PDF digest of each paper. A repeated draw can differ when arXiv changes its
index. The pinned manifest is what counts.

The set was drawn on 2026-12-28 with 56 attempts. Twelve candidates had their
primary category outside the field, nine lacked a TeX source or a license, two
had no usable main file and three months were empty.

## Handling rule

- Only totals over the whole set are published. Reports have no row, title or
  identifier for a single paper.
- Nobody opens the source, log or output of a holdout paper to find a defect.
  Find the defect in a development paper or a small fixture.
- A holdout paper has no floor, no expected render mode and no reviewed
  finding of its own. The basic limits are equal for all papers. The manifest
  check rejects anything else.
- Run the set for a release or a milestone. Do not run it after each change to
  pick the variant with the better number.
- A paper that has been used for debugging anyway leaves the holdout. Move it
  to the development corpus, continue the draw for its place with the next
  attempt and state this in the commit.
- An error of the harness itself, such as a failed download or a wrong digest,
  may name the paper. It says nothing about fidelity.

Thirty papers give a rough estimate. One paper moves a count by more than
three percentage points, so read small differences between two runs as noise.

## Running it

Start the manual workflow [`holdout.yml`](../.github/workflows/holdout.yml)
with the latexd release or commit, or run it locally from clean checkouts:

```bash
python3 scripts/run_holdout.py --latexd ../latexd --output artifacts/holdout.json
```

The command fetches the papers, runs the normal suite with the log captured and
times three fresh `latexd render-ir` processes per paper after one warm-up. It
then deletes the logs and the per-paper reports. The result has the same totals
and medians as the full development run, so the two can be compared. It adds the
number of papers per finding and the p50 and p95 of the per-paper median time.
Findings do not make the command fail, because the holdout is a measurement and
not a gate. The result names both commits, so the command refuses a checkout
with changes before it starts.

The pins were made with

```bash
python3 scripts/draw_holdout.py
python3 scripts/refresh_licensed_manifest.py \
  --seed corpus/holdout.seed.json --manifest corpus/holdout.json
```

`draw_holdout.py` refuses to replace an existing draw. It sends one request
every three seconds.
