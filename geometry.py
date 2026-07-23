"""
W8 Page Geometry — the W7 chassis, re-derived (spec §5)
========================================================

Same disciplines as W7: TOTAL-page accounting (all KDP math on TOTAL,
never a customer-facing count), the pinned gutter table selected by
TOTAL, mirrored gutter-aware margins, full float precision. Re-derived
constants, not imports — workers never import each other's geometry.

Trims: the E2 pinned set that makes sense for coloring books —
8.5x11 primary, 6x9 permitted (§2). 8x10 rides along free (E2 table).

Author: Pronto Publishing
"""

from dataclasses import dataclass
from typing import Dict, Tuple

POINTS_PER_INCH = 72.0

# Trim table — Trims v0 (2026-07-23): sourced from the vendored
# trims.py registry (COLORING_TRIMS — the same curated three sizes,
# now with the fleet-unified four spelling families; the trade sizes
# stay OUT of the coloring lane, a product decision not a parse
# capability).
from trims import COLORING_TRIMS as _COLORING_TRIMS

ACCEPTED_TRIM_LITERALS: Dict[str, Tuple[float, float]] = dict(_COLORING_TRIMS)

# Front matter (§5): half-title recto, blank verso, title recto,
# (c) verso — the W7 pin. The optional "test your colors" page adds a
# recto (+ its blank verso in single-sided layout).
FRONT_MATTER_BASE = 4

TOTAL_MIN = 24
TOTAL_MAX = 828

# KDP gutter table — selected by TOTAL (the W7 rev B discipline).
GUTTER_BRACKETS: Tuple[Tuple[int, int, float], ...] = (
    (24, 150, 0.375),
    (151, 300, 0.5),
    (301, 500, 0.625),
    (501, 700, 0.75),
    (701, 828, 0.875),
)
INSIDE_COMFORT_PAD_IN = 0.125
OUTSIDE_MARGIN_IN = 0.5
TOP_MARGIN_IN = 0.5
BOTTOM_MARGIN_IN = 0.5


class GutterBracketError(ValueError):
    """TOTAL outside every pinned bracket — FAIL posture."""


class TrimRejectedError(ValueError):
    """Trim outside the pinned coloring set — worker maps to FAIL."""


def parse_trim(value) -> Tuple[float, float]:
    if value is None or str(value).strip() == "":
        raise TrimRejectedError("Trim Size is absent")
    literal = str(value).strip()
    if literal not in ACCEPTED_TRIM_LITERALS:
        raise TrimRejectedError(
            f"Trim Size {literal!r} is not in W8's pinned set "
            f"(accepted: {sorted(ACCEPTED_TRIM_LITERALS)})")
    return ACCEPTED_TRIM_LITERALS[literal]


def page_accounting(image_count: int, *, single_sided: bool,
                    test_colors_page: bool) -> Dict[str, int]:
    """TOTAL printed pages from the layout (§5).

    Single-sided: each image is a recto followed by a blank verso;
    the test-colors page (when present) is likewise recto + blank.
    Double-sided: images run consecutively; test-colors is one page.
    """
    front = FRONT_MATTER_BASE
    per_image = 2 if single_sided else 1
    test = (2 if single_sided else 1) if test_colors_page else 0
    body = image_count * per_image + test
    return {
        "front_matter_pages": front,
        "test_colors_pages": test,
        "image_pages": image_count * per_image,
        "total_pages": front + body,
    }


def gutter_for_total(total: int) -> float:
    for lo, hi, gutter in GUTTER_BRACKETS:
        if lo <= total <= hi:
            return gutter
    raise GutterBracketError(
        f"TOTAL {total} matches no pinned gutter bracket "
        f"({GUTTER_BRACKETS[0][0]}-{GUTTER_BRACKETS[-1][1]})")


@dataclass(frozen=True)
class ArtBox:
    """The image fit box for one page, inches from bottom-left."""
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0


def art_box(trim: Tuple[float, float], total: int,
            page_number: int) -> ArtBox:
    """Gutter-aware art box for a 1-based printed page. Odd = recto
    (inside margin left), even = verso."""
    trim_w, trim_h = trim
    inside = gutter_for_total(total) + INSIDE_COMFORT_PAD_IN
    recto = page_number % 2 == 1
    left = inside if recto else OUTSIDE_MARGIN_IN
    right = OUTSIDE_MARGIN_IN if recto else inside
    return ArtBox(x0=left, y0=BOTTOM_MARGIN_IN,
                  x1=trim_w - right, y1=trim_h - TOP_MARGIN_IN)
