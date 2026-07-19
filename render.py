"""
W8 Renderer — deterministic coloring-book interior (spec §5)
=============================================================

W7's chassis: ReportLab invariant=1, vendored Lora statics, grayscale
text ink. Front matter pinned (half-title recto / blank verso / title
recto / (c) verso), optional "test your colors" page, then image
pages — image recto + blank verso in single-sided layout.

Art discipline (§1/§5): NEVER altered — centered in the gutter-aware
art box at max size preserving aspect, embedded at native resolution
(no resampling; the raster goes into the PDF as-is and the placement
transform does the scaling).

The (c) block is W2 1.7.3's wording, byte-for-byte at the line level
(same pin as W7).

Author: Pronto Publishing
"""

import io
import os
from typing import Dict, List, Optional, Tuple

from reportlab.lib.colors import black
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas

from geometry import (
    FRONT_MATTER_BASE, POINTS_PER_INCH, art_box, page_accounting,
)

FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
SERIF = "Lora"
SERIF_MEDIUM = "Lora-Medium"
SERIF_ITALIC = "Lora-Italic"

IMPRINT = "PRONTO PUBLISHING"
IMPRINT_TRACKING_PT = 2.2

# Per-trim type scale, the E2 discipline re-drafted for interior front
# matter (6x9 reference values below; taste, Jesse may retune).
TRIM_TYPE_SCALE = {
    (6.0, 9.0): 1.0,
    (8.0, 10.0): 1.2,
    (8.5, 11.0): 1.3,
}

TEST_COLORS_SWATCH_ROWS = 4
TEST_COLORS_SWATCH_COLS = 6


class UnknownTrimScaleError(ValueError):
    pass


def _register_fonts() -> None:
    if SERIF not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(SERIF, os.path.join(FONT_DIR, "Lora-Regular.ttf")))
        pdfmetrics.registerFont(TTFont(SERIF_MEDIUM, os.path.join(FONT_DIR, "Lora-Medium.ttf")))
        pdfmetrics.registerFont(TTFont(SERIF_ITALIC, os.path.join(FONT_DIR, "Lora-Italic.ttf")))


def copyright_lines(year: int, author: str,
                    isbn: Optional[str]) -> List[str]:
    """W2 1.7.3 Standard §3.4 wording — same pin as W7."""
    lines = [f"Copyright © {year} {author}. All rights reserved."]
    if isbn:
        lines.append(f"ISBN {isbn}")
    lines += [
        "Interior design and typesetting by Pronto Publishing",
        "prontopublishing.com",
        f"First edition, {year}",
    ]
    return lines


def wrap_text(text: str, font: str, size: float, max_width_pt: float) -> List[str]:
    words = text.split()
    lines: List[str] = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        if pdfmetrics.stringWidth(trial, font, size) <= max_width_pt or not current:
            current = trial
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def _center(c, page_w_pt, text, font, size, y_pt):
    c.setFont(font, size)
    c.drawCentredString(page_w_pt / 2.0, y_pt, text)


def _tracked_center(c, page_w_pt, text, font, size, tracking, y_pt):
    width = pdfmetrics.stringWidth(text, font, size) + tracking * max(len(text) - 1, 0)
    t = c.beginText((page_w_pt - width) / 2.0, y_pt)
    t.setFont(font, size)
    t.setCharSpace(tracking)
    t.textOut(text)
    t.setCharSpace(0)
    c.drawText(t)


def build_interior(*, title: str, subtitle: Optional[str], author: str,
                   images: List[Tuple[str, bytes, Tuple[float, float]]],
                   trim: Tuple[float, float], copyright_year: int,
                   isbn: Optional[str] = None,
                   single_sided: bool = True,
                   test_colors_page: bool = False,
                   imprint_display: str = IMPRINT,
                   published_by: Optional[str] = None) -> Tuple[bytes, Dict]:
    """Render the full interior. `images` is an ORDERED list of
    (filename, raw bytes, placed_in (w,h inches)) — placement was
    computed and validated by images.fit_image; render only executes
    it. Returns (pdf_bytes, params)."""
    _register_fonts()
    if trim not in TRIM_TYPE_SCALE:
        raise UnknownTrimScaleError(f"trim {trim} has no type-scale entry")
    ts = TRIM_TYPE_SCALE[trim]
    trim_w, trim_h = trim
    W = trim_w * POINTS_PER_INCH
    H = trim_h * POINTS_PER_INCH

    acct = page_accounting(len(images), single_sided=single_sided,
                           test_colors_page=test_colors_page)
    total = acct["total_pages"]

    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=(W, H), invariant=1,
                         initialFontName=SERIF)
    c.setTitle(f"{title} — interior")
    c.setAuthor(IMPRINT.title())

    # --- Front matter (chassis pin) ---
    _center(c, W, title.upper(), SERIF_MEDIUM, 16.0 * ts, H * 0.62)  # 1
    c.showPage()
    c.showPage()                                                     # 2 blank
    y = H * 0.66                                                     # 3 title
    for line in wrap_text(title.upper(), SERIF_MEDIUM, 24.0 * ts, W * 0.72):
        _center(c, W, line, SERIF_MEDIUM, 24.0 * ts, y)
        y -= 30.0 * ts
    if subtitle:
        y -= 6.0 * ts
        for line in wrap_text(subtitle, SERIF_ITALIC, 13.0 * ts, W * 0.7):
            _center(c, W, line, SERIF_ITALIC, 13.0 * ts, y)
            y -= 17.0 * ts
    _center(c, W, author, SERIF, 14.0 * ts, H * 0.38)
    _tracked_center(c, W, imprint_display, SERIF, 9.5 * ts,
                    IMPRINT_TRACKING_PT, 1.0 * POINTS_PER_INCH)
    c.showPage()
    yc = 2.1 * POINTS_PER_INCH                                       # 4 (c)
    xc = 1.0 * POINTS_PER_INCH
    lines = copyright_lines(copyright_year, author, isbn)
    if published_by:
        # E4: publisher flag line ahead of the machine's credit (the
        # Pronto credit line never changes, governance §7).
        lines.insert(len(lines) - 3, f"Published by {published_by}")
    c.setFont(SERIF, 9.0 * ts)
    gaps_after = {0 if not isbn else 1, len(lines) - 2}
    for i, line in enumerate(lines):
        c.drawString(xc, yc, line)
        yc -= 13.0 * ts
        if i in gaps_after:
            yc -= 8.0 * ts
    c.showPage()

    page_number = FRONT_MATTER_BASE

    # --- Optional test-colors page (genre convention, §5) ---
    if test_colors_page:
        page_number += 1
        box = art_box(trim, total, page_number)
        _center(c, W, "TEST YOUR COLORS", SERIF_MEDIUM, 13.0 * ts,
                box.y1 * POINTS_PER_INCH - 14.0 * ts)
        rows, cols = TEST_COLORS_SWATCH_ROWS, TEST_COLORS_SWATCH_COLS
        pad = 0.15
        cell_w = (box.width - pad * (cols - 1)) / cols
        cell_h = min(0.9, (box.height - 0.6 - pad * (rows - 1)) / rows)
        c.setStrokeGray(0.55)
        c.setLineWidth(0.8)
        y0 = box.y1 - 0.6 - cell_h
        for r in range(rows):
            for k in range(cols):
                x = box.x0 + k * (cell_w + pad)
                c.roundRect(x * POINTS_PER_INCH, (y0 - r * (cell_h + pad)) * POINTS_PER_INCH,
                            cell_w * POINTS_PER_INCH, cell_h * POINTS_PER_INCH,
                            4.0, stroke=1, fill=0)
        c.setStrokeColor(black)
        c.showPage()
        if single_sided:
            page_number += 1
            c.showPage()

    # --- Image pages: recto art, blank verso (single-sided) ---
    for filename, data, placed in images:
        page_number += 1
        box = art_box(trim, total, page_number)
        pw, ph = placed
        x = (box.x0 + (box.width - pw) / 2.0) * POINTS_PER_INCH
        y = (box.y0 + (box.height - ph) / 2.0) * POINTS_PER_INCH
        c.drawImage(ImageReader(io.BytesIO(data)), x, y,
                    width=pw * POINTS_PER_INCH, height=ph * POINTS_PER_INCH,
                    preserveAspectRatio=False, mask=None)
        c.showPage()
        if single_sided:
            page_number += 1
            c.showPage()

    c.save()
    params: Dict = {
        "trim": list(trim),
        "layout": "Single-sided recto" if single_sided else "Double-sided",
        "test_colors_page": test_colors_page,
        "image_count": len(images),
        **acct,
        "type_scale": ts,
        "imprint_display": imprint_display,
        "published_by": published_by,
        "fonts": [SERIF, SERIF_MEDIUM, SERIF_ITALIC],
    }
    return buf.getvalue(), params
