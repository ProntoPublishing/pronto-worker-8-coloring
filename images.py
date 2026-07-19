"""
W8 Image Battery + Provenance — pure functions (spec §3/§4)
============================================================

The heart of the coloring worker: ruthless validation, zero art
alteration. Every function here is pure — bytes and dicts in,
verdicts out. R7 postures throughout: human-actionable defects hold
with the failing image NAMED; unrecoverable inputs fail.

Manus ruling (FINAL 2026-07-19), encoded:
- Amendment 1: per-image manifest TRIPLE — acquisition class + sha256
  + rights basis. Missing ANY of the three -> hold. The sha extends
  W4's chain-of-custody pattern to interior images.
- Amendment 2: licensed stock NOT accepted in v0 — a stock-license
  claim routes to hold (ruled doors, not silent ones).
- Clarification: the manifest is the SOURCE OF TRUTH for the KDP
  AI-content declaration. It must therefore be honest per image, and
  the declaration is DERIVED (any house_ai image -> declare).

Author: Pronto Publishing
"""

import hashlib
import io
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from PIL import Image

# Pillow decompression-bomb guard stays ON (default ~178 MP) — a
# hostile image should hold, not OOM the worker.

MIN_EFFECTIVE_DPI = 300.0
PREFERRED_FORMATS = ("PNG", "TIFF")
ACCEPTED_FORMATS = ("PNG", "TIFF", "JPEG")

# Line-art heuristic thresholds (configurable; §4.3). Drafted against
# the synthetic battery; retune against the After Dark set when it
# lands as fixture #1.
LINE_ART_MAX_COLOR_FRACTION = 0.05    # pixels with saturation > SAT_CUTOFF
LINE_ART_SAT_CUTOFF = 0.25
LINE_ART_MAX_MIDTONE_FRACTION = 0.40  # luminance in (0.15, 0.85)

# Ink-coverage sanity (§4.4) — warnings, never holds.
INK_NEAR_BLACK_FRACTION = 0.60        # dark pixels above this -> warn
INK_NEAR_BLANK_FRACTION = 0.005      # dark pixels below this -> warn
INK_DARK_LUMINANCE = 0.5

# Fit rules (§4.5): auto-fit within limits, beyond = hold. The limit
# is aspect mismatch — art that would letterbox into a thin band is a
# human decision, never a silent crop.
MAX_ASPECT_MISMATCH = 1.8

ACQUISITION_CLASSES = ("customer_supplied", "house_ai")
HOLD_CLASSES = ("licensed_stock",)     # Amendment 2: ruled door, holds
DOC14_AI_FIELDS = ("model", "prompt_hash", "seed")


@dataclass
class ImageVerdict:
    """One image's full §3+§4 outcome."""
    file: str
    sha256: Optional[str] = None
    ok: bool = True
    holds: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    px: Optional[Tuple[int, int]] = None
    fmt: Optional[str] = None
    acquisition_class: Optional[str] = None
    rights_basis: Optional[object] = None
    placed_in: Optional[Tuple[float, float]] = None
    effective_dpi: Optional[float] = None

    def hold(self, msg: str) -> None:
        self.ok = False
        self.holds.append(f"{self.file}: {msg}")


# ---------------------------------------------------------------------------
# Provenance (§3) — the Manus triple
# ---------------------------------------------------------------------------

def check_provenance(v: ImageVerdict, entry: Optional[Dict]) -> None:
    """Enforce the Amendment 1 triple for one image. `entry` is this
    file's record from image_set.json (None = not listed at all)."""
    if entry is None:
        v.hold("no image_set.json entry — acquisition class and rights "
               "basis unrecorded (Amendment 1 triple incomplete)")
        return
    cls = entry.get("acquisition_class")
    rights = entry.get("rights_basis")
    v.acquisition_class = cls
    v.rights_basis = rights

    if not cls:
        v.hold("acquisition_class missing (Amendment 1 triple)")
    elif cls in HOLD_CLASSES:
        v.hold("licensed-stock images are not accepted in v0 (Manus "
               "Amendment 2) — ruled door; a paid ruling slot opens it")
    elif cls not in ACQUISITION_CLASSES:
        v.hold(f"acquisition_class {cls!r} unrecognized (accepted: "
               f"{', '.join(ACQUISITION_CLASSES)})")

    if rights in (None, "", {}):
        v.hold("rights_basis missing (Amendment 1 triple)")
    elif cls == "house_ai":
        if not isinstance(rights, dict):
            v.hold("house_ai rights_basis must carry Doc 14 fields "
                   f"({', '.join(DOC14_AI_FIELDS)}) as an object")
        else:
            missing = [f for f in DOC14_AI_FIELDS if not rights.get(f)]
            if missing:
                v.hold(f"house_ai rights_basis missing Doc 14 field(s): "
                       f"{', '.join(missing)}")


def derive_ai_declaration(verdicts: List[ImageVerdict]) -> Dict:
    """Manus clarification: the KDP AI declaration FOLLOWS FROM the
    manifest, never from memory. Any house_ai image -> declare."""
    ai_count = sum(1 for v in verdicts if v.acquisition_class == "house_ai")
    return {
        "ai_images": ai_count,
        "total_images": len(verdicts),
        "kdp_ai_content_declaration_required": ai_count > 0,
        "basis": "derived from per-image acquisition classes in this "
                 "manifest (Manus clarification 2026-07-19: the manifest "
                 "is the declaration's source of truth)",
    }


# ---------------------------------------------------------------------------
# Pixel battery (§4)
# ---------------------------------------------------------------------------

def decode_image(v: ImageVerdict, data: bytes) -> Optional[Image.Image]:
    """§4.1: decodes clean in a supported format, else hold."""
    v.sha256 = hashlib.sha256(data).hexdigest()
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception as e:
        v.hold(f"does not decode cleanly ({e.__class__.__name__}: {e})")
        return None
    fmt = (img.format or "").upper()
    v.fmt = fmt
    v.px = img.size
    if fmt not in ACCEPTED_FORMATS:
        v.hold(f"format {fmt or 'unknown'} not supported "
               f"(accepted: {', '.join(ACCEPTED_FORMATS)})")
        return None
    if fmt == "JPEG":
        v.warnings.append(f"{v.file}: JPEG accepted with warning — PNG/TIFF "
                          f"preferred for line art (compression artifacts)")
    return img


def _luma_histogram(img: Image.Image) -> Tuple[List[int], int]:
    gray = img.convert("L")
    hist = gray.histogram()
    return hist, gray.width * gray.height


def check_line_art(v: ImageVerdict, img: Image.Image) -> None:
    """§4.3: near-monochrome + line-shaped luminance distribution.
    Suspiciously colorful or photographic -> hold; human decides."""
    total = img.width * img.height
    if total == 0:
        v.hold("zero-pixel image")
        return

    # Color check on a bounded sample (HSV saturation).
    rgb = img.convert("RGB")
    sample = rgb if total <= 4_000_000 else rgb.resize(
        (max(1, rgb.width // 2), max(1, rgb.height // 2)))
    hsv = sample.convert("HSV")
    sat_hist = hsv.getchannel("S").histogram()
    n = sum(sat_hist)
    colorful = sum(sat_hist[int(LINE_ART_SAT_CUTOFF * 255) + 1:]) / n
    if colorful > LINE_ART_MAX_COLOR_FRACTION:
        v.hold(f"looks colorful, not line art ({colorful:.1%} of pixels "
               f"carry saturation > {LINE_ART_SAT_CUTOFF}; limit "
               f"{LINE_ART_MAX_COLOR_FRACTION:.0%}) — human decides")
        return

    hist, n = _luma_histogram(img)
    lo = int(0.15 * 255)
    hi = int(0.85 * 255)
    midtones = sum(hist[lo:hi + 1]) / n
    if midtones > LINE_ART_MAX_MIDTONE_FRACTION:
        v.hold(f"this looks like a photo, not line art ({midtones:.1%} "
               f"midtone pixels; line art is mostly paper-white and "
               f"ink-black; limit {LINE_ART_MAX_MIDTONE_FRACTION:.0%}) "
               f"— human decides")


def check_ink_coverage(v: ImageVerdict, img: Image.Image) -> None:
    """§4.4: near-black / near-blank pages flagged — warning only."""
    hist, n = _luma_histogram(img)
    dark = sum(hist[:int(INK_DARK_LUMINANCE * 255)]) / n
    if dark > INK_NEAR_BLACK_FRACTION:
        v.warnings.append(f"{v.file}: near-black page ({dark:.0%} dark) — "
                          f"heavy ink, check it's intentional")
    elif dark < INK_NEAR_BLANK_FRACTION:
        v.warnings.append(f"{v.file}: near-blank page ({dark:.2%} dark) — "
                          f"check the art actually arrived")


def fit_image(v: ImageVerdict, img: Image.Image,
              box_w_in: float, box_h_in: float) -> None:
    """§4.2 + §4.5: place at max size in the fit box preserving aspect
    (auto-fit; NEVER crop), then check effective DPI at placed size
    and aspect-mismatch limits."""
    px_w, px_h = img.size
    img_aspect = px_w / px_h
    box_aspect = box_w_in / box_h_in
    mismatch = max(img_aspect / box_aspect, box_aspect / img_aspect)
    if mismatch > MAX_ASPECT_MISMATCH:
        v.hold(f"aspect {px_w}x{px_h} mismatches the {box_w_in:.2f}x"
               f"{box_h_in:.2f}\" art box by {mismatch:.2f}x (limit "
               f"{MAX_ASPECT_MISMATCH}) — auto-fit would letterbox it "
               f"into a band; never cropped silently, human decides")
        return
    scale = min(box_w_in / px_w, box_h_in / px_h)
    placed_w = px_w * scale
    placed_h = px_h * scale
    v.placed_in = (placed_w, placed_h)
    dpi = px_w / placed_w
    v.effective_dpi = dpi
    if dpi < MIN_EFFECTIVE_DPI:
        max_w = px_w / MIN_EFFECTIVE_DPI
        max_h = px_h / MIN_EFFECTIVE_DPI
        v.hold(f"effective resolution {dpi:.0f} DPI at placed size "
               f"{placed_w:.2f}x{placed_h:.2f}\" is below "
               f"{MIN_EFFECTIVE_DPI:.0f} DPI — max printable size for "
               f"this image is {max_w:.2f}x{max_h:.2f}\"")


def validate_image(file: str, data: bytes, entry: Optional[Dict],
                   box_w_in: float, box_h_in: float) -> ImageVerdict:
    """The full per-image battery, in spec order."""
    v = ImageVerdict(file=file)
    check_provenance(v, entry)
    img = decode_image(v, data)
    if img is None:
        return v
    check_line_art(v, img)
    check_ink_coverage(v, img)
    fit_image(v, img, box_w_in, box_h_in)
    return v
