"""
W8 zip-intake battery (LowContent_ChainCompletion_WorkOrder_v0 §B)
===================================================================

Golden zip -> unpacked prefix + synthesized image_set.json,
deterministic; seeded holds (bad zip, duplicate basenames, no images,
missing warranty attestation -> hold, never synthesize-empty); config
failures FAIL; and the pre-staged regression lock: when
image_set.json already sits at the prefix, the Tally API is NEVER
touched and the 8.1.0 pipeline runs unchanged.
"""

import io
import json
import os
import sys
import unittest
import zipfile
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

import zip_intake
from zip_intake import (
    ZipIntakeError, ZipIntakeHold, _find_zip_url, parse_attestation,
    synthesize_image_set, unpack_zip,
)

from test_w8 import LINE_ART, _make_processor

GOOD_NOTES = ("IMAGE SET (coloring intake)\n"
              "zip_source: tally-api · form D4Pa8X · submission adk01\n"
              "warranty_affirmed: true — required checkbox on the coloring "
              "path (WARRANTY_TEXT_V1; block eb6cd16d)\n"
              "affirmed_by: Pronto House · pope@prontopublishing.com\n"
              "affirmed_date: 2026-07-19T21:49:00.000Z")


def _zip_of(names, payload=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for n in names:
            zf.writestr(n, payload if payload is not None else LINE_ART)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Attestation parsing
# ---------------------------------------------------------------------------

class TestAttestation(unittest.TestCase):
    def test_good_block_parses(self):
        a = parse_attestation(GOOD_NOTES)
        self.assertIn("Pronto House", a["affirmed_by"])
        self.assertEqual(a["date"], "2026-07-19T21:49:00.000Z")

    def test_missing_attestation_holds(self):
        for notes in (None, "", "warranty_affirmed: MISSING\naffirmed_by: X",
                      "warranty_affirmed: false\naffirmed_by: X",
                      "unrelated: text"):
            with self.assertRaises(ZipIntakeHold, msg=repr(notes)):
                parse_attestation(notes)

    def test_no_affirmed_by_holds(self):
        with self.assertRaises(ZipIntakeHold):
            parse_attestation("warranty_affirmed: true\naffirmed_by:  · ")


# ---------------------------------------------------------------------------
# Zip unpack — page order = filename sort
# ---------------------------------------------------------------------------

class TestUnpack(unittest.TestCase):
    def test_golden_zip_sorted_flattened(self):
        z = _zip_of(["b/002.png", "a/001.png", "__MACOSX/x.png",
                     ".hidden.png", "notes.txt", "003.jpg"])
        entries = unpack_zip(z)
        self.assertEqual([e[0] for e in entries],
                         ["001.png", "002.png", "003.jpg"])

    def test_deterministic(self):
        z = _zip_of(["002.png", "001.png"])
        self.assertEqual(unpack_zip(z), unpack_zip(z))

    def test_bad_zip_holds(self):
        with self.assertRaises(ZipIntakeHold):
            unpack_zip(b"this is not a zip archive")

    def test_truncated_zip_holds(self):
        z = _zip_of(["001.png"])
        with self.assertRaises(ZipIntakeHold):
            unpack_zip(z[: len(z) // 2])

    def test_duplicate_basenames_hold(self):
        with self.assertRaises(ZipIntakeHold):
            unpack_zip(_zip_of(["a/001.png", "b/001.png"]))

    def test_no_images_holds(self):
        with self.assertRaises(ZipIntakeHold):
            unpack_zip(_zip_of(["readme.txt", "art.psd"]))


# ---------------------------------------------------------------------------
# image_set.json synthesis
# ---------------------------------------------------------------------------

class TestSynthesis(unittest.TestCase):
    def test_schema_and_triple(self):
        entries = unpack_zip(_zip_of(["001.png", "002.png"]))
        m = synthesize_image_set(entries,
                                 {"affirmed_by": "A · a@b.c", "date": "D"},
                                 "CANON")
        self.assertEqual(m["schema"], "image_set.v1")
        self.assertEqual(m["warranty"]["text"], "CANON")
        self.assertEqual(m["warranty"]["affirmed_by"], "A · a@b.c")
        self.assertEqual(len(m["images"]), 2)
        for e in m["images"]:
            self.assertEqual(e["acquisition_class"], "customer_supplied")
            self.assertEqual(e["rights_basis"],
                             "warranty:image_set.json#warranty")

    def test_worker_synthesis_uses_verbatim_constant(self):
        import pronto_worker_8 as w8
        entries = unpack_zip(_zip_of(["001.png"]))
        m = synthesize_image_set(entries, {"affirmed_by": "X", "date": "D"},
                                 w8.WARRANTY_TEXT_V1)
        self.assertEqual(m["warranty"]["text"], w8.WARRANTY_TEXT_V1)


# ---------------------------------------------------------------------------
# Tally payload scan
# ---------------------------------------------------------------------------

class TestFindZipUrl(unittest.TestCase):
    def test_nested_shapes(self):
        for payload in (
            {"responses": [{"answer": [{"url": "https://s.tally.so/f/x.zip",
                                        "name": "art.zip"}]}]},
            {"data": {"fields": [{"key": "question_vLeYjd",
                                  "value": ["https://x.example/art.ZIP?sig=1"]}]}},
        ):
            self.assertIsNotNone(_find_zip_url(payload), payload)

    def test_no_zip_answer(self):
        self.assertIsNone(_find_zip_url(
            {"answers": [{"value": "https://x.example/photo.png"}]}))


# ---------------------------------------------------------------------------
# Worker integration
# ---------------------------------------------------------------------------

def _intake_processor(*, notes=GOOD_NOTES, zip_bytes=None, api_key="tk"):
    """Harness where the prefix starts EMPTY and the project carries
    the engine's Image Set row; Tally API + zip download are mocked."""
    p = _make_processor(keys=[], files={})
    p.airtable_client.get_project.return_value = {
        "Book Metadata": ["bm1"], "Intake Submission ID": "adk01",
        "Manuscripts": ["msSet"]}
    p.airtable_client.get_manuscript.return_value = {
        "Manuscript Name": "Image Set - The Soak Door Coloring",
        "Notes": notes}

    store = {}

    def list_keys(prefix):
        return sorted(k for k in store if k.startswith(prefix))

    def upload_file_bytes(object_key, data, content_type=None):
        store[object_key] = data
        return {"public_url": f"https://r2/{object_key}"}

    def upload_json(object_key, data):
        store[object_key] = json.dumps(data).encode()
        return {"public_url": f"https://r2/{object_key}"}

    def download_bytes(key):
        if key in store:
            return store[key]
        raise FileNotFoundError(key)

    p.r2_client.list_keys.side_effect = list_keys
    p.r2_client.upload_file_bytes.side_effect = upload_file_bytes
    p.r2_client.upload_json.side_effect = upload_json
    p.r2_client.download_bytes.side_effect = download_bytes

    z = zip_bytes if zip_bytes is not None else _zip_of(
        [f"{i:03d}.png" for i in range(1, 13)])

    def fake_get(url, headers=None, timeout=None):
        resp = MagicMock()
        if "api.tally.so" in url:
            resp.status_code = 200
            resp.json.return_value = {"data": {"fields": [
                {"key": "question_vLeYjd",
                 "value": [{"url": "https://storage.tally.so/x/art.zip"}]}]}}
        else:
            resp.status_code = 200
            resp.content = z
            resp.raise_for_status.return_value = None
        return resp

    env = {"TALLY_API_KEY": api_key} if api_key else {}
    return p, fake_get, env, store


class TestWorkerZipIntake(unittest.TestCase):
    def test_attachment_first_no_tally_call(self):
        # Durable path: the Image Set row carries the zip as an
        # Airtable attachment — the Tally API must never be consulted
        # and no TALLY_API_KEY is needed.
        p, fake_get, env, store = _intake_processor(api_key=None)
        z = _zip_of([f"{i:03d}.png" for i in range(1, 13)])
        p.airtable_client.get_manuscript.return_value = {
            "Manuscript Name": "Image Set - Attached",
            "Notes": GOOD_NOTES,
            "Manuscript File": [{"url": "https://dl.airtable.com/x/art.zip",
                                 "filename": "art.zip"}]}

        def att_get(url, headers=None, timeout=None):
            self.assertIn("dl.airtable.com", url)
            resp = MagicMock()
            resp.status_code = 200
            resp.content = z
            resp.raise_for_status.return_value = None
            return resp

        with patch.object(zip_intake.requests, "get", side_effect=att_get), \
             patch.dict(os.environ, {"TALLY_API_KEY": ""}, clear=False):
            result = p.process_service("svcColor")
        self.assertEqual(result.get("status"), "Complete", result)
        self.assertEqual(result["images"], 12)

    def test_zip_intake_completes(self):
        p, fake_get, env, store = _intake_processor()
        with patch.object(zip_intake.requests, "get", side_effect=fake_get), \
             patch.dict(os.environ, env, clear=False):
            result = p.process_service("svcColor")
        self.assertEqual(result.get("status"), "Complete", result)
        self.assertEqual(result["images"], 12)
        set_json = json.loads(
            store["projects/adk01/images/image_set.json"].decode())
        import pronto_worker_8 as w8
        self.assertEqual(set_json["warranty"]["text"], w8.WARRANTY_TEXT_V1)
        self.assertEqual(len(set_json["images"]), 12)
        manifest = p.r2_client.upload_json.side_effect  # store holds it
        m = json.loads(store["services/svcColor/coloring_manifest.json"].decode()) \
            if "services/svcColor/coloring_manifest.json" in store else None
        self.assertIsNotNone(m)
        self.assertFalse(m["ai_content_declaration"]
                         ["kdp_ai_content_declaration_required"])

    def test_missing_attestation_holds_not_synthesizes(self):
        p, fake_get, env, store = _intake_processor(
            notes="IMAGE SET (coloring intake)\nwarranty_affirmed: MISSING")
        with patch.object(zip_intake.requests, "get", side_effect=fake_get), \
             patch.dict(os.environ, env, clear=False):
            result = p.process_service("svcColor")
        self.assertEqual(result.get("status"), "Review", result)
        self.assertIn("W8-006", result["review_reason"])
        self.assertNotIn("projects/adk01/images/image_set.json", store)

    def test_bad_zip_holds(self):
        p, fake_get, env, store = _intake_processor(zip_bytes=b"garbage")
        with patch.object(zip_intake.requests, "get", side_effect=fake_get), \
             patch.dict(os.environ, env, clear=False):
            result = p.process_service("svcColor")
        self.assertEqual(result.get("status"), "Review", result)
        self.assertIn("W8-006", result["review_reason"])
        self.assertIn("bad", result["review_reason"].lower())

    def test_missing_api_key_fails(self):
        p, fake_get, env, store = _intake_processor(api_key=None)
        with patch.object(zip_intake.requests, "get", side_effect=fake_get), \
             patch.dict(os.environ, {"TALLY_API_KEY": ""}, clear=False):
            result = p.process_service("svcColor")
        self.assertFalse(result.get("success"), result)
        self.assertIn("TALLY_API_KEY", result["error"])

    def test_prestaged_set_never_touches_tally(self):
        # Regression lock: the manual runbook road is untouched — with
        # image_set.json already at the prefix, requests.get must never
        # fire and the run completes exactly as 8.1.0 did.
        p = _make_processor()
        p.airtable_client.get_project.return_value = {
            "Book Metadata": ["bm1"], "Intake Submission ID": "adk01",
            "Manuscripts": ["msSet"]}
        p.airtable_client.get_manuscript.return_value = {
            "Manuscript Name": "Image Set - should not be read",
            "Notes": GOOD_NOTES}
        with patch.object(zip_intake.requests, "get") as g:
            result = p.process_service("svcColor")
        self.assertEqual(result.get("status"), "Complete", result)
        g.assert_not_called()

    def test_no_image_set_row_keeps_w8_001_posture(self):
        p, fake_get, env, store = _intake_processor()
        p.airtable_client.get_project.return_value = {
            "Book Metadata": ["bm1"], "Intake Submission ID": "adk01"}
        with patch.object(zip_intake.requests, "get", side_effect=fake_get), \
             patch.dict(os.environ, env, clear=False):
            result = p.process_service("svcColor")
        self.assertFalse(result.get("success"), result)
        self.assertIn("W8-001", result["error"])


if __name__ == "__main__":
    unittest.main()
