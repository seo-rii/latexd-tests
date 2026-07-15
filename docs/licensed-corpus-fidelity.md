# Licensed corpus fidelity contract

The licensed corpus runner treats a successful PDF build as necessary but not
sufficient. After latexd produces an internal PDF and Document IR, the harness
compares that PDF with the pinned official arXiv PDF and records the render path
that produced it. Generated PDFs, extracted text, rasters, and IR remain local;
the uploaded summary contains numeric metrics only.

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

## Render modes

The runner reads the internal Document IR and classifies its top-level blocks:

- `semantic_layout`: no top-level `included_pdf_page` blocks;
- `included_pdf_passthrough`: every top-level block is an included PDF page;
- `mixed`: included PDF pages and semantic blocks are both present.

This prevents a high-fidelity PDF passthrough case from being presented as
evidence of semantic layout fidelity. A case may set `expected_render_mode`; a
mismatch adds `render_mode_mismatch` and fails unless explicitly allowed.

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

The checked-in cases use measured regression floors rather than claims of TeX
page fidelity. The calibration run at 36 DPI produced:

| Paper | Mode | Pages (latexd/reference) | Recall | Precision | Jaccard | Mean IoU | Min IoU |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Attention | semantic | 16/15 | 0.950 | 0.969 | 0.921 | 0.142 | 0.059 |
| BERT | semantic | 24/16 | 0.967 | 0.949 | 0.919 | 0.196 | 0.111 |
| GAN | semantic | 9/9 | 0.951 | 0.958 | 0.912 | 0.199 | 0.153 |
| ResNet | semantic | 14/12 | 0.974 | 0.950 | 0.926 | 0.180 | 0.112 |
| Adam | PDF passthrough | 15/15 | 0.995 | 1.000 | 0.995 | 0.960 | 0.921 |
| CLIP | semantic | 65/48 | 0.930 | 0.970 | 0.904 | 0.191 | 0.028 |
| GPT-3 | semantic | 104/75 | 0.953 | 0.942 | 0.900 | 0.123 | 0.000 |

Every case gates the expected render mode, both directional text coverages,
Jaccard, mean all-page IoU, and page-count delta. Six cases also gate minimum
per-page IoU. GPT-3 deliberately omits only that minimum: cumulative pagination
drift makes one same-index page nearly disjoint, so a nonzero floor would be
noise rather than a stable quality contract. Its per-page values remain in the
artifact, while its mean IoU and 35-page delta limit still fail gross visual or
pagination regressions. Adam's high passthrough scores are kept separate from
semantic-layout evidence by its required render mode.

Thresholds include headroom below these observations for toolchain and raster
variation. Raising them requires a fresh full-suite calibration; lowering or
removing them should be treated as a reviewed contract change.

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
