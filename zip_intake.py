"""
W8 Zip Intake (§2b) — LowContent_ChainCompletion_WorkOrder_v0
==============================================================

The v3 form delivers ONE .zip (<=200MB) per coloring submission; the
runbook wants unpacked images + image_set.json at
projects/<Intake Submission ID>/images/. Zapier cannot unzip at that
size, so W8 gains this intake mode. It changes how images ARRIVE,
never what is ENFORCED — every Manus rule (per-image triple, sha256,
DPI floor, licensed-stock hold, manifest-as-declaration-truth) runs
on the unpacked set exactly as on a pre-staged one.

Sources, per the engine's persistence (Zap 1 v3 REV 2):
- The project carries an "Image Set - " Manuscripts row whose Notes
  hold the warranty attestation (affirmed_by / affirmed_date). The
  warranty itself is structural — the D4Pa8X coloring path REQUIRES
  the WARRANTY_TEXT_V1 checkbox (block eb6cd16d), so a submission
  cannot exist without affirming it.
- The zip URL is fetched fresh from the Tally API by the project's
  Intake Submission ID (TALLY_API_KEY env; the Zapier input-mapping
  UI proved automation-hostile, ledgered 2026-07-19).

Postures (extends R7):
- W8-006 zip-intake holds: bad/unreadable zip, no images inside,
  duplicate basenames, missing/blank warranty attestation (hold, NOT
  synthesize-empty), submission with no .zip answer.
- Missing TALLY_API_KEY / unreachable Tally API -> FAIL (config, not
  human-actionable on the order).

Author: Pronto Publishing
"""

import io
import json
import zipfile
from typing import Dict, List, Optional, Tuple

import requests

TALLY_API_BASE = "https://api.tally.so"
ZIP_MAX_BYTES = 220 * 1024 * 1024      # form caps uploads at 200MB
IMAGE_EXTS = (".png", ".tif", ".tiff", ".jpg", ".jpeg")
IMAGE_SET_SCHEMA = "image_set.v1"


class ZipIntakeError(Exception):
    """Config / API failure -> worker FAIL."""


class ZipIntakeHold(Exception):
    """Human-actionable intake defect -> worker hold (W8-006)."""


# ---------------------------------------------------------------------------
# Attestation (from the engine's "Image Set - " Manuscripts row Notes)
# ---------------------------------------------------------------------------

def parse_attestation(notes: Optional[str]) -> Dict[str, str]:
    """Parse the engine-written attestation block. Missing/blank
    attestation HOLDS — the manifest is never synthesized around an
    absent warranty (order §B)."""
    fields: Dict[str, str] = {}
    for ln in (notes or "").splitlines():
        if ":" in ln:
            k, v = ln.split(":", 1)
            fields[k.strip().lower()] = v.strip()
    affirmed = fields.get("warranty_affirmed", "")
    if (not affirmed) or affirmed.upper().startswith("MISSING") \
            or affirmed.lower().startswith(("false", "no")):
        raise ZipIntakeHold(
            "image-set row carries no warranty attestation "
            "(warranty_affirmed absent/negative) — hold, never "
            "synthesize an empty warranty")
    by = fields.get("affirmed_by", "").strip(" ·")
    if not by:
        raise ZipIntakeHold(
            "warranty attestation has no affirmed_by — the affirming "
            "customer must be named")
    return {"affirmed_by": fields.get("affirmed_by", ""),
            "date": fields.get("affirmed_date", "")}


# ---------------------------------------------------------------------------
# Tally submission -> zip URL
# ---------------------------------------------------------------------------

def _find_zip_url(obj) -> Optional[str]:
    """Recursive scan for an http(s) URL pointing at a .zip — robust
    to Tally payload shape drift."""
    if isinstance(obj, str):
        low = obj.lower()
        if low.startswith("http") and ".zip" in low:
            return obj
    elif isinstance(obj, dict):
        for v in obj.values():
            found = _find_zip_url(v)
            if found:
                return found
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            found = _find_zip_url(v)
            if found:
                return found
    return None


def fetch_submission_zip_url(submission_id: str, api_key: str,
                             form_id: str = "D4Pa8X") -> str:
    if not api_key:
        raise ZipIntakeError(
            "TALLY_API_KEY is not set — zip intake cannot reach the "
            "Tally API (set it on the Railway service)")
    headers = {"Authorization": f"Bearer {api_key}"}
    attempts: List[str] = []
    for url in (f"{TALLY_API_BASE}/forms/{form_id}/submissions/{submission_id}",
                f"{TALLY_API_BASE}/submissions/{submission_id}"):
        try:
            resp = requests.get(url, headers=headers, timeout=30)
        except requests.RequestException as e:
            attempts.append(f"{url} -> {e.__class__.__name__}")
            continue
        if resp.status_code == 200:
            zip_url = _find_zip_url(resp.json())
            if zip_url:
                return zip_url
            raise ZipIntakeHold(
                f"Tally submission {submission_id} carries no .zip "
                f"file answer — the image-set upload is missing")
        attempts.append(f"{url} -> HTTP {resp.status_code}")
    raise ZipIntakeError(
        "Tally API returned no submission "
        f"({'; '.join(attempts)}) — check TALLY_API_KEY and form id")


def download_zip(zip_url: str) -> bytes:
    try:
        resp = requests.get(zip_url, timeout=300)
        resp.raise_for_status()
    except requests.RequestException as e:
        raise ZipIntakeError(f"zip download failed: {e}")
    data = resp.content
    if len(data) > ZIP_MAX_BYTES:
        raise ZipIntakeHold(
            f"zip is {len(data) // (1024*1024)}MB — beyond the "
            f"{ZIP_MAX_BYTES // (1024*1024)}MB intake ceiling")
    return data


# ---------------------------------------------------------------------------
# Unpack (page order = filename sort; runbook naming)
# ---------------------------------------------------------------------------

def unpack_zip(zip_bytes: bytes) -> List[Tuple[str, bytes]]:
    """Zip bytes -> [(basename, bytes)] sorted by basename (page
    order = filename sort, runbook §2). Nested folders flatten to
    basenames; macOS metadata skipped; duplicate basenames hold
    (ambiguous page order is a human decision)."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
        names = zf.namelist()
    except Exception as e:
        raise ZipIntakeHold(
            f"zip does not open cleanly ({e.__class__.__name__}: {e}) "
            f"— bad or truncated archive")
    picked: Dict[str, bytes] = {}
    for name in names:
        if name.endswith("/") or "__MACOSX" in name:
            continue
        base = name.replace("\\", "/").split("/")[-1]
        if not base or base.startswith("."):
            continue
        if not base.lower().endswith(IMAGE_EXTS):
            continue
        if base in picked:
            raise ZipIntakeHold(
                f"duplicate image basename {base!r} in the zip — page "
                f"order would be ambiguous; rename and resubmit")
        try:
            picked[base] = zf.read(name)
        except Exception as e:
            raise ZipIntakeHold(
                f"{base}: unreadable inside the zip "
                f"({e.__class__.__name__}) — bad archive")
    if not picked:
        raise ZipIntakeHold(
            "zip contains no images (accepted: PNG/TIFF preferred, "
            "JPEG with warning) — nothing to build")
    return sorted(picked.items(), key=lambda kv: kv[0])


# ---------------------------------------------------------------------------
# image_set.json synthesis (schema image_set.v1)
# ---------------------------------------------------------------------------

def synthesize_image_set(entries: List[Tuple[str, bytes]],
                         attestation: Dict[str, str],
                         warranty_text: str) -> Dict:
    """The runbook manifest, synthesized. warranty.text MUST be the
    worker's WARRANTY_TEXT_V1 constant VERBATIM (Manus condition —
    identical or it is a second, weaker standard); every image is
    customer_supplied with the warranty as rights basis."""
    return {
        "schema": IMAGE_SET_SCHEMA,
        "source": "tally-zip-intake (W8 §2b)",
        "warranty": {
            "text": warranty_text,
            "affirmed_by": attestation.get("affirmed_by", ""),
            "date": attestation.get("date", ""),
        },
        "images": [
            {"file": base,
             "acquisition_class": "customer_supplied",
             "rights_basis": "warranty:image_set.json#warranty"}
            for base, _ in entries
        ],
    }


CONTENT_TYPES = {".png": "image/png", ".tif": "image/tiff",
                 ".tiff": "image/tiff", ".jpg": "image/jpeg",
                 ".jpeg": "image/jpeg"}


def content_type_for(name: str) -> str:
    dot = name[name.rfind("."):].lower()
    return CONTENT_TYPES.get(dot, "application/octet-stream")
