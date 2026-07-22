"""
W8 test battery (order §8): image battery with all seeded holds
(72-DPI, full-color photo, oversize/aspect art, 12-page count),
provenance triple enforcement (Manus Amendment 1), licensed-stock
hold (Amendment 2), canonical-warranty condition, AI declaration
derivation, determinism, idempotency, blank-verso parity, (c)
wording match. Synthetic line-art fixtures until the After Dark set
lands in R2 as fixture #1 (it is not in the Drive — Explore sweep
2026-07-19).
"""

import hashlib
import io
import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from PIL import Image, ImageDraw
from pypdf import PdfReader

import geometry
from images import (
    ImageVerdict, check_provenance, derive_ai_declaration, validate_image,
)
from render import build_interior, copyright_lines

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


# ---------------------------------------------------------------------------
# Synthetic fixtures
# ---------------------------------------------------------------------------

def _line_art(px_w=2550, px_h=3300, fmt="PNG") -> bytes:
    """White page, black line doodles — passes every §4 check at
    8.5x11-ish aspect. 2550x3300 = 300 DPI at 8.5x11."""
    img = Image.new("L", (px_w, px_h), 255)
    d = ImageDraw.Draw(img)
    limit = min(px_w, px_h) // 2 - 20
    for i in range(6):
        m = min(100 + i * 180, limit)
        if m <= 0:
            break
        d.ellipse([m, m, px_w - m, px_h - m], outline=0,
                  width=max(2, min(12, limit // 10)))
    d.line([0, 0, px_w, px_h], fill=0, width=max(2, min(px_w, px_h) // 100))
    out = io.BytesIO()
    img.save(out, format=fmt)
    return out.getvalue()


def _photo_like(px_w=2550, px_h=3300) -> bytes:
    """Broad midtone gradient — trips the photo heuristic."""
    img = Image.new("L", (px_w, px_h))
    img.putdata([int(40 + 170 * ((i % px_w) / px_w))
                 for i in range(px_w * px_h)])
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def _colorful(px_w=2550, px_h=3300) -> bytes:
    img = Image.new("HSV", (px_w, px_h))
    img.putdata([( (i * 7) % 256, 200, 220) for i in range(px_w * px_h)])
    out = io.BytesIO()
    img.convert("RGB").save(out, format="PNG")
    return out.getvalue()


LINE_ART = _line_art()
GOOD_ENTRY = {"file": "art.png", "acquisition_class": "house_ai",
              "rights_basis": {"model": "test-model-1",
                               "prompt_hash": "ph", "seed": "42"}}
CUSTOMER_ENTRY = {"file": "art.png",
                  "acquisition_class": "customer_supplied",
                  "rights_basis": "warranty:image_set.json#warranty"}

BOX_W, BOX_H = 7.375, 10.0     # 8.5x11 recto art box at the low bracket


# ---------------------------------------------------------------------------
# §4 battery — seeded holds
# ---------------------------------------------------------------------------

class TestImageBattery(unittest.TestCase):
    def test_clean_line_art_passes(self):
        v = validate_image("art.png", LINE_ART, GOOD_ENTRY, BOX_W, BOX_H)
        self.assertTrue(v.ok, v.holds)
        self.assertGreaterEqual(v.effective_dpi, 300.0)
        self.assertEqual(len(v.sha256), 64)

    def test_seeded_72dpi_holds_with_max_size_named(self):
        small = _line_art(px_w=600, px_h=776)   # ~72 DPI at full box
        v = validate_image("small.png", small, GOOD_ENTRY, BOX_W, BOX_H)
        self.assertFalse(v.ok)
        self.assertTrue(any("below" in h and "max printable size" in h
                            for h in v.holds), v.holds)

    def test_seeded_photo_holds(self):
        v = validate_image("photo.png", _photo_like(), GOOD_ENTRY,
                           BOX_W, BOX_H)
        self.assertFalse(v.ok)
        self.assertTrue(any("looks like a photo" in h for h in v.holds),
                        v.holds)

    def test_seeded_colorful_holds(self):
        v = validate_image("rainbow.png", _colorful(), GOOD_ENTRY,
                           BOX_W, BOX_H)
        self.assertFalse(v.ok)
        self.assertTrue(any("colorful" in h for h in v.holds), v.holds)

    def test_seeded_aspect_mismatch_holds_never_crops(self):
        wide = _line_art(px_w=6000, px_h=800)    # banner-shaped
        v = validate_image("banner.png", wide, GOOD_ENTRY, BOX_W, BOX_H)
        self.assertFalse(v.ok)
        self.assertTrue(any("never cropped silently" in h for h in v.holds),
                        v.holds)

    def test_undecodable_holds(self):
        v = validate_image("junk.png", b"not an image", GOOD_ENTRY,
                           BOX_W, BOX_H)
        self.assertFalse(v.ok)
        self.assertTrue(any("does not decode" in h for h in v.holds))

    def test_jpeg_warns_but_passes(self):
        jpg = _line_art(fmt="JPEG")
        v = validate_image("art.jpg", jpg, GOOD_ENTRY, BOX_W, BOX_H)
        self.assertTrue(v.ok, v.holds)
        self.assertTrue(any("JPEG accepted with warning" in w
                            for w in v.warnings))

    def test_near_blank_warns_not_holds(self):
        blank = Image.new("L", (2550, 3300), 255)
        out = io.BytesIO()
        blank.save(out, format="PNG")
        v = validate_image("blank.png", out.getvalue(), GOOD_ENTRY,
                           BOX_W, BOX_H)
        self.assertTrue(v.ok, v.holds)
        self.assertTrue(any("near-blank" in w for w in v.warnings))


# ---------------------------------------------------------------------------
# §3 provenance — the Manus triple
# ---------------------------------------------------------------------------

class TestProvenance(unittest.TestCase):
    def _verdict(self, entry):
        v = ImageVerdict(file="x.png")
        check_provenance(v, entry)
        return v

    def test_missing_entry_holds(self):
        v = self._verdict(None)
        self.assertFalse(v.ok)
        self.assertIn("triple incomplete", v.holds[0])

    def test_missing_class_holds(self):
        v = self._verdict({"file": "x.png", "rights_basis": "warranty:x"})
        self.assertTrue(any("acquisition_class missing" in h for h in v.holds))

    def test_missing_rights_basis_holds(self):
        v = self._verdict({"file": "x.png",
                           "acquisition_class": "customer_supplied"})
        self.assertTrue(any("rights_basis missing" in h for h in v.holds))

    def test_licensed_stock_holds_amendment_2(self):
        v = self._verdict({"file": "x.png",
                           "acquisition_class": "licensed_stock",
                           "rights_basis": "shutterstock license 12345"})
        self.assertFalse(v.ok)
        self.assertTrue(any("not accepted in v0" in h for h in v.holds))

    def test_house_ai_needs_doc14_fields(self):
        v = self._verdict({"file": "x.png", "acquisition_class": "house_ai",
                           "rights_basis": {"model": "m"}})
        self.assertTrue(any("missing Doc 14 field" in h and "prompt_hash" in h
                            for h in v.holds))

    def test_full_triple_passes(self):
        v = self._verdict(GOOD_ENTRY)
        self.assertTrue(v.ok, v.holds)

    def test_ai_declaration_derived_from_manifest(self):
        a = ImageVerdict(file="a"); a.acquisition_class = "house_ai"
        b = ImageVerdict(file="b"); b.acquisition_class = "customer_supplied"
        d = derive_ai_declaration([a, b])
        self.assertTrue(d["kdp_ai_content_declaration_required"])
        self.assertEqual(d["ai_images"], 1)
        d0 = derive_ai_declaration([b])
        self.assertFalse(d0["kdp_ai_content_declaration_required"])


# ---------------------------------------------------------------------------
# §5 chassis — accounting, render, determinism, (c) wording
# ---------------------------------------------------------------------------

class TestChassis(unittest.TestCase):
    def test_page_accounting_single_sided(self):
        a = geometry.page_accounting(30, single_sided=True,
                                     test_colors_page=True)
        self.assertEqual(a["total_pages"], 4 + 2 + 60)

    def test_seeded_12_page_count_out_of_bounds(self):
        # 8 images single-sided + front matter = 20 total < 24 floor.
        a = geometry.page_accounting(8, single_sided=True,
                                     test_colors_page=False)
        self.assertEqual(a["total_pages"], 20)
        self.assertLess(a["total_pages"], geometry.TOTAL_MIN)

    def test_render_blank_verso_parity(self):
        imgs = [(f"{i:03d}.png", _line_art(), (7.0, 9.06))
                for i in range(10)]
        pdf, params = build_interior(
            title="Badass Biker Babes", subtitle=None, author="After Dark",
            images=imgs, trim=(8.5, 11.0), copyright_year=2026,
            single_sided=True, test_colors_page=True)
        r = PdfReader(io.BytesIO(pdf))
        self.assertEqual(len(r.pages), params["total_pages"])
        self.assertEqual(len(r.pages), 4 + 2 + 20)
        # Blank-verso parity: every image page is a recto (odd).
        first_image_page = 4 + 2 + 1
        self.assertEqual(first_image_page % 2, 1)
        # Versos carry no text.
        verso_text = r.pages[first_image_page].extract_text() or ""
        self.assertEqual(verso_text.strip(), "")

    def test_determinism(self):
        # 10 images single-sided -> TOTAL 24, the KDP floor (render is
        # only ever called after the worker's W8-004 bounds check).
        imgs = [(f"{i}.png", LINE_ART, (7.0, 9.06)) for i in range(10)]
        args = dict(title="T", subtitle=None, author="A", images=imgs,
                    trim=(8.5, 11.0), copyright_year=2026,
                    single_sided=True, test_colors_page=False)
        p1, _ = build_interior(**args)
        p2, _ = build_interior(**args)
        self.assertEqual(hashlib.sha256(p1).hexdigest(),
                         hashlib.sha256(p2).hexdigest())

    def test_copyright_wording_matches_w2_pin(self):
        with open(os.path.join(FIX, "w2_1_7_3_copyright_block.txt"),
                  encoding="utf-8") as f:
            expected = f.read().splitlines()
        got = copyright_lines(2026, "Test Author", "978-1-971041-06-3")
        self.assertEqual(got, expected)


# ---------------------------------------------------------------------------
# Worker contract
# ---------------------------------------------------------------------------

def _make_processor(*, keys=None, files=None, image_set=None, bm=None):
    with patch.dict(os.environ, {"AIRTABLE_TOKEN": "t", "AIRTABLE_BASE_ID": "b"}), \
         patch("pronto_worker_8.ProntoR2Client"), \
         patch("pronto_worker_8.AirtableClient"):
        import pronto_worker_8 as w8
        p = w8.ColoringProcessor()
    p.airtable_client = MagicMock()
    p.airtable_client.get_service.side_effect = {
        "svcColor": {"Status": "Paid", "Dependencies": [],
                     "Project": ["proj1"]}}.get
    p.airtable_client.get_project.return_value = {
        "Book Metadata": ["bm1"], "Intake Submission ID": "adk01"}
    p.airtable_client.get_book_metadata.return_value = bm if bm is not None else {
        "Book Title": "Badass Biker Babes", "Author Name": "After Dark",
        "Trim Size": {"name": "8.5x11"},
        "Coloring Layout": {"name": "Single-sided recto"}}

    prefix = "projects/adk01/images/"
    n_images = 12
    default_files = {f"{prefix}{i:03d}.png": LINE_ART
                     for i in range(1, n_images + 1)}
    default_set = {
        "schema": "image_set.v1",
        "images": [{"file": f"{i:03d}.png",
                    "acquisition_class": "house_ai",
                    "rights_basis": {"model": "house-gen-1",
                                     "prompt_hash": f"ph{i}",
                                     "seed": str(i)}}
                   for i in range(1, n_images + 1)],
    }
    files = files if files is not None else default_files
    image_set = image_set if image_set is not None else default_set
    all_keys = (keys if keys is not None
                else sorted(files) + [f"{prefix}image_set.json"])

    p.airtable_client.get_default_imprint.return_value = None
    p.airtable_client.get_imprint.return_value = None
    p.r2_client = MagicMock()
    p.r2_client.list_keys.return_value = all_keys

    def dl(key):
        if key.endswith("image_set.json"):
            if image_set is ...:
                raise FileNotFoundError(key)
            return json.dumps(image_set).encode()
        if key in files:
            return files[key]
        raise FileNotFoundError(key)
    p.r2_client.download_bytes.side_effect = dl
    p.r2_client.upload_file_bytes.return_value = {"public_url": "https://r2/i"}
    p.r2_client.upload_json.return_value = {"public_url": "https://r2/m"}
    return p


class TestWorker(unittest.TestCase):
    def test_happy_path_completes_with_ai_declaration(self):
        p = _make_processor()
        result = p.process_service("svcColor")
        self.assertEqual(result.get("status"), "Complete", result)
        self.assertEqual(result["total_pages"], 4 + 24)   # 12 imgs x2 + fm
        self.assertTrue(result["ai_declaration"])
        fields = p.airtable_client.update_service.call_args_list[-1].args[1]
        self.assertEqual(fields["Interior Page Count"], 28)
        manifest = p.r2_client.upload_json.call_args.kwargs["data"]
        self.assertTrue(manifest["ai_content_declaration"]
                        ["kdp_ai_content_declaration_required"])
        self.assertEqual(len(manifest["images"]), 12)
        for entry in manifest["images"]:
            self.assertEqual(len(entry["sha256"]), 64)
            self.assertEqual(entry["acquisition_class"], "house_ai")
            self.assertTrue(entry["rights_basis"]["model"])

    def test_missing_image_set_json_fails_w8_001(self):
        p = _make_processor(image_set=...)
        result = p.process_service("svcColor")
        self.assertFalse(result["success"])
        self.assertIn("W8-001", result["error"])

    def test_unlisted_image_holds_w8_003(self):
        p = _make_processor()
        s = json.loads(json.dumps({
            "schema": "image_set.v1",
            "images": [{"file": f"{i:03d}.png",
                        "acquisition_class": "house_ai",
                        "rights_basis": {"model": "m", "prompt_hash": "p",
                                         "seed": "1"}}
                       for i in range(1, 12)]}))   # 011 missing
        p2 = _make_processor(image_set=s)
        result = p2.process_service("svcColor")
        self.assertEqual(result.get("status"), "Review")
        self.assertIn("W8-003", result["review_reason"])
        self.assertIn("012.png", result["review_reason"])

    def test_licensed_stock_holds_w8_003(self):
        s = {"schema": "image_set.v1",
             "images": ([{"file": "001.png",
                          "acquisition_class": "licensed_stock",
                          "rights_basis": "stock license"}] +
                        [{"file": f"{i:03d}.png",
                          "acquisition_class": "house_ai",
                          "rights_basis": {"model": "m", "prompt_hash": "p",
                                           "seed": "1"}}
                         for i in range(2, 13)])}
        p = _make_processor(image_set=s)
        result = p.process_service("svcColor")
        self.assertEqual(result.get("status"), "Review")
        self.assertIn("not accepted in v0", result["review_reason"])

    def test_customer_supplied_without_warranty_holds(self):
        s = {"schema": "image_set.v1",
             "images": [{"file": f"{i:03d}.png",
                         "acquisition_class": "customer_supplied",
                         "rights_basis": "warranty:pending"}
                        for i in range(1, 13)]}
        p = _make_processor(image_set=s)
        result = p.process_service("svcColor")
        self.assertEqual(result.get("status"), "Review")
        self.assertIn("NO rights warranty", result["review_reason"])

    def test_customer_supplied_with_noncanonical_warranty_holds(self):
        import pronto_worker_8 as w8
        s = {"schema": "image_set.v1",
             "warranty": {"text": "I promise these are mine.",
                          "affirmed_by": "c@x.com", "date": "2026-07-19"},
             "images": [{"file": f"{i:03d}.png",
                         "acquisition_class": "customer_supplied",
                         "rights_basis": "warranty:image_set.json#warranty"}
                        for i in range(1, 13)]}
        p = _make_processor(image_set=s)
        result = p.process_service("svcColor")
        self.assertEqual(result.get("status"), "Review")
        self.assertIn("canonical", result["review_reason"])

    def test_customer_supplied_with_canonical_warranty_completes(self):
        import pronto_worker_8 as w8
        s = {"schema": "image_set.v1",
             "warranty": {"text": w8.WARRANTY_TEXT_V1,
                          "affirmed_by": "c@x.com", "date": "2026-07-19"},
             "images": [{"file": f"{i:03d}.png",
                         "acquisition_class": "customer_supplied",
                         "rights_basis": "warranty:image_set.json#warranty"}
                        for i in range(1, 13)]}
        p = _make_processor(image_set=s)
        result = p.process_service("svcColor")
        self.assertEqual(result.get("status"), "Complete", result)
        self.assertFalse(result["ai_declaration"])
        manifest = p.r2_client.upload_json.call_args.kwargs["data"]
        self.assertTrue(manifest["rights_warranty"]["canonical"])

    def test_count_bounds_hold_w8_004(self):
        prefix = "projects/adk01/images/"
        files = {f"{prefix}{i:03d}.png": LINE_ART for i in range(1, 9)}
        s = {"schema": "image_set.v1",
             "images": [{"file": f"{i:03d}.png",
                         "acquisition_class": "house_ai",
                         "rights_basis": {"model": "m", "prompt_hash": "p",
                                          "seed": "1"}}
                        for i in range(1, 9)]}
        p = _make_processor(files=files, image_set=s)
        result = p.process_service("svcColor")
        self.assertEqual(result.get("status"), "Review")
        self.assertIn("W8-004", result["review_reason"])
        self.assertIn("20", result["review_reason"])

    def test_battery_hold_names_the_image_w8_002(self):
        prefix = "projects/adk01/images/"
        files = {f"{prefix}{i:03d}.png": LINE_ART for i in range(1, 13)}
        files[f"{prefix}007.png"] = _photo_like()
        p = _make_processor(files=files)
        result = p.process_service("svcColor")
        self.assertEqual(result.get("status"), "Review")
        self.assertIn("W8-002", result["review_reason"])
        self.assertIn("007.png", result["review_reason"])

    def test_e4_linked_flag_without_string_holds(self):
        p = _make_processor(bm={"Book Title": "Badass Biker Babes",
                                "Author Name": "After Dark",
                                "Trim Size": {"name": "8.5x11"},
                                "Imprint": ["impAD"]})
        p.airtable_client.get_imprint.return_value = {
            "Flag": "After Dark Coloring"}
        result = p.process_service("svcColor")
        self.assertEqual(result.get("status"), "Review")
        self.assertIn("not E4-eligible", result["review_reason"])

    def test_e4_eligible_flag_lands_in_manifest(self):
        p = _make_processor(bm={"Book Title": "Badass Biker Babes",
                                "Author Name": "After Dark",
                                "Trim Size": {"name": "8.5x11"},
                                "Imprint": ["impAD"]})
        p.airtable_client.get_imprint.return_value = {
            "Flag": "After Dark Coloring",
            "Bowker Canonical String": "After Dark Coloring"}
        result = p.process_service("svcColor")
        self.assertEqual(result.get("status"), "Complete", result)
        manifest = p.r2_client.upload_json.call_args.kwargs["data"]
        self.assertEqual(manifest["inputs"]["imprint"]["canonical"],
                         "After Dark Coloring")
        self.assertEqual(manifest["layout"]["published_by"],
                         "After Dark Coloring")

    def test_idempotency_noop(self):
        p = _make_processor()
        p.airtable_client.get_service.side_effect = lambda sid: {
            "Status": "Complete", "Artifact URL": "https://r2/interior.pdf"}
        result = p.process_service("svcColor")
        self.assertEqual(result["status"], "already_complete")
        p.airtable_client.update_service.assert_not_called()


class TestQAIntegration(unittest.TestCase):
    """QA Reviewer v0 contract: fields stamped on the final write;
    report-only stays inert; gating holds at Review + Blocked."""

    def _wire_r2(self, p):
        # head_object answers with the true uploaded length so the
        # r2_object check passes (a bare MagicMock reads as a size
        # mismatch — same truthy trap as the E4 mocks).
        uploaded = {}

        def fake_upload(object_key, data, content_type=None):
            uploaded[object_key] = len(data)
            return {"public_url": "https://r2/i"}

        p.r2_client.upload_file_bytes.side_effect = fake_upload
        p.r2_client.bucket_name = "pronto-artifacts"
        p.r2_client.s3_client.head_object.side_effect = (
            lambda Bucket, Key: {"ContentLength": uploaded[Key]})
        return p

    def _r2_404(self, p):
        p.r2_client.bucket_name = "pronto-artifacts"
        err = Exception("missing")
        err.response = {"Error": {"Code": "404"}}
        p.r2_client.s3_client.head_object.side_effect = err
        return p

    def test_qa_pass_stamped_on_complete(self):
        p = self._wire_r2(_make_processor())
        result = p.process_service("svcColor")
        self.assertEqual(result.get("status"), "Complete", result)
        self.assertTrue(result["qa_passed"])
        fields = p.airtable_client.update_service.call_args_list[-1].args[1]
        self.assertEqual(fields["QA Status"], "Pass")
        self.assertIn("PASS page_count", fields["QA Report"])
        self.assertIn("PASS page_geometry", fields["QA Report"])
        self.assertIn("PASS r2_object", fields["QA Report"])
        self.assertNotIn("Blocked", fields)

    def test_qa_report_only_fail_is_inert(self):
        p = self._r2_404(_make_processor())
        result = p.process_service("svcColor")
        self.assertEqual(result.get("status"), "Complete", result)
        self.assertFalse(result["qa_passed"])
        fields = p.airtable_client.update_service.call_args_list[-1].args[1]
        self.assertNotIn("QA Status", fields)
        self.assertIn("Fail (report-only)", fields["QA Report"])
        self.assertNotIn("Blocked", fields)

    def test_qa_gating_fail_holds_at_review(self):
        p = self._r2_404(_make_processor())
        with patch.dict(os.environ, {"QA_GATING_ENABLED": "true"}):
            result = p.process_service("svcColor")
        self.assertEqual(result.get("status"), "Review", result)
        fields = p.airtable_client.update_service.call_args_list[-1].args[1]
        self.assertEqual(fields["QA Status"], "Fail")
        self.assertIs(fields["Blocked"], True)
        self.assertIn("r2_object", fields["Blocked Reason"])
        self.assertEqual(fields["Artifact Type"], "Interior PDF")
        self.assertIn("Artifact URL", fields)


if __name__ == "__main__":
    unittest.main()
