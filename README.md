# Pronto Worker 8 — Coloring Book Builder

Validated image set (R2 folder per project) + Book Metadata →
`interior.pdf` + `coloring_manifest.json`. Spec:
`W8_Coloring_WorkOrder_v0` rev 1 (Manus FINAL ruling folded,
GO 2026-07-19). Zero dependencies; chain COLORBOOK → COVER (E1) →
KDPPREP (E5). **Art is never altered** — placement and scaling only
(Doc 12).

## The Manus ruling, encoded

- **Amendment 1 — the provenance triple**: every image needs
  acquisition class + sha256 + rights basis in the manifest. Missing
  ANY → hold. house_ai rights carry Doc 14's model/prompt_hash/seed.
- **Amendment 2 — licensed stock**: not accepted in v0; a stock
  claim routes to hold (ruled doors, not silent ones).
- **Clarification**: `coloring_manifest.json` is the SOURCE OF TRUTH
  for the KDP AI-content declaration — derived from per-image
  classes, never from memory.
- **Warranty condition**: customer-supplied sets need the canonical
  `WARRANTY_TEXT_V1` recorded per-project BEFORE the run — identical
  wording to the future Tally v3 checkbox.

## Image-set convention (front-door runbook)

R2: `projects/<Intake Submission ID>/images/` — image files (PNG/TIFF
preferred, JPEG warned) ordered by filename, plus `image_set.json`:

```json
{"schema": "image_set.v1",
 "warranty": {"text": "<WARRANTY_TEXT_V1 verbatim>",
              "affirmed_by": "...", "date": "..."},
 "test_colors_page": true,
 "images": [{"file": "001.png", "acquisition_class": "house_ai",
             "rights_basis": {"model": "...", "prompt_hash": "...",
                              "seed": "..."}}]}
```

## Battery (§4) and tripwires

decode → DPI-at-placed-size ≥300 → line-art heuristic → ink-coverage
warnings → aspect/fit (never crop) → count sanity on TOTAL (24–828,
gutter bracket by TOTAL — the W7 discipline).

- **W8-001** image folder / image_set.json missing → FAIL
- **W8-002** battery holds, each failing image named → hold
- **W8-003** provenance triple / stock / warranty → hold
- **W8-004** TOTAL out of bounds → hold
- **W8-005** page size/count self-check → FAIL

## Test

```
bash test.sh
```

Fixture #1 (the After Dark set) is not in the Drive — synthetic
fixtures cover the battery until the real set lands in R2 per the
convention above.

---
Pronto Publishing
