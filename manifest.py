"""
W8 Manifest Builder — coloring_manifest.json (spec §6)
=======================================================

Doc 11 + Manus FINAL ruling: per-image sha256 / acquisition class /
rights basis (the Amendment 1 triple), DPI-at-size, validation
verdicts, layout params, versions — and the derived KDP AI-content
declaration, because THE MANIFEST IS THE DECLARATION'S SOURCE OF
TRUTH (Manus clarification 2026-07-19). A stranger audits the build
— and fills in the KDP AI checkbox — from this file alone.

Author: Pronto Publishing
"""

from typing import Dict, List

from images import ImageVerdict, derive_ai_declaration

SPEC_VERSION = "W8_Coloring_WorkOrder_v0 rev 1 (Manus ruling folded, GO 2026-07-19)"
MANIFEST_SCHEMA_VERSION = "coloring_manifest.v1.0"


def image_entry(v: ImageVerdict) -> Dict:
    return {
        "file": v.file,
        "sha256": v.sha256,
        "acquisition_class": v.acquisition_class,
        "rights_basis": v.rights_basis,
        "format": v.fmt,
        "px": list(v.px) if v.px else None,
        "placed_in": [round(x, 4) for x in v.placed_in] if v.placed_in else None,
        "effective_dpi": round(v.effective_dpi, 1) if v.effective_dpi else None,
        "ok": v.ok,
        "holds": v.holds,
        "warnings": v.warnings,
    }


def build_coloring_manifest(
    *,
    worker_version: str,
    inputs: Dict,
    verdicts: List[ImageVerdict],
    params: Dict,
    validation: List[dict],
    warnings: List[str],
    warranty: Dict,
    interior_sha256: str,
) -> Dict:
    return {
        "manifest_schema": MANIFEST_SCHEMA_VERSION,
        "spec_version": SPEC_VERSION,
        "worker_version": worker_version,
        "inputs": inputs,
        "images": [image_entry(v) for v in verdicts],
        "ai_content_declaration": derive_ai_declaration(verdicts),
        "rights_warranty": warranty,
        "layout": params,
        "validation": validation,
        "warnings": warnings,
        "artifacts": {
            "interior_pdf_sha256": interior_sha256,
            "determinism": ("byte-identical PDF on identical inputs: "
                            "ReportLab invariant=1, vendored Lora "
                            "statics, normalized deterministic image "
                            "embedding, art never resampled"),
        },
        "art_posture": (
            "Art is NEVER altered (Doc 12): placement and scaling only, "
            "centered in the gutter-aware art box, embedded from source "
            "pixels. Alpha channels are flattened onto paper-white for "
            "print embedding only — source bytes and shas are the "
            "originals."
        ),
    }
