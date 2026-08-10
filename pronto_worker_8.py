"""
Pronto Worker 8 - Coloring Book Builder (W8 v0)
================================================

Validated image set (R2 folder per project) + Book Metadata ->
interior.pdf + coloring_manifest.json. Spec: W8_Coloring_WorkOrder_v0
rev 1 (Manus FINAL ruling folded, GO 2026-07-19). Zero dependencies;
chain COLORBOOK -> COVER -> KDPPREP. Never alters art (Doc 12).

R7 postures:
- W8-001 image folder missing / image_set.json unreadable -> FAIL
- W8-002 image battery holds (decode/DPI/line-art/fit) -> hold,
  itemized with each failing image NAMED
- W8-003 provenance holds (Amendment 1 triple incomplete, licensed
  stock, warranty missing or non-canonical wording) -> hold
- W8-004 page count outside KDP 24-828 TOTAL -> hold (both numbers)
- W8-005 rendered page size/count self-check -> FAIL
- W8-006 zip-intake holds (§2b, chain-completion 2026-07-19): bad zip,
  no images inside, duplicate basenames, missing warranty attestation
  (hold, never synthesize-empty), submission without a .zip answer.
  TALLY_API_KEY missing / Tally API unreachable -> FAIL (config).
- metadata incomplete (Title/Author) -> hold; unsupported trim -> hold

Image-set convention (front-door runbook): R2 prefix
projects/<Intake Submission ID>/images/ holding the image files plus
image_set.json:
  {"schema": "image_set.v1",
   "warranty": {"text": <CANONICAL - must match WARRANTY_TEXT_V1
                exactly>, "affirmed_by": ..., "date": ...},
   "images": [{"file": ..., "acquisition_class":
               "customer_supplied"|"house_ai", "rights_basis": ...}]}
The warranty block is REQUIRED when any image is customer_supplied
(Manus condition: identical wording, recorded BEFORE W8 runs).

Author: Pronto Publishing
"""

import hashlib
import io
import json
import logging
import os
import sys
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from PIL import Image
from pypdf import PdfReader

import geometry
import qa
import zip_intake
from images import ImageVerdict, validate_image
from imprint import ImprintNotEligibleError, resolve_imprint
from manifest import build_coloring_manifest
from render import build_interior
from lib.airtable_client import AirtableClient
from lib.pronto_r2_client import ProntoR2Client

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

WORKER_VERSION = "8.5.2-a1"

IMAGE_EXTS = (".png", ".tif", ".tiff", ".jpg", ".jpeg")
IMAGE_SET_FILENAME = "image_set.json"

# THE CANONICAL RIGHTS WARRANTY (Manus condition, §3): this exact
# text is what Tally v3 will ask; the Operator-Notes/image_set.json
# interim must be IDENTICAL — same words now and later, or the
# interim becomes a second, weaker standard. Change ONLY with a
# versioned bump mirrored in the Tally build.
WARRANTY_TEXT_V1 = (
    "I affirm that I own or control all rights to every image in this "
    "submission; that no image is licensed stock or contains "
    "third-party material I do not have the right to print; and that "
    "Pronto Publishing may reproduce these images in the book I am "
    "ordering. I understand production stops if any of this is untrue."
)


class HardFailError(Exception):
    """W8-001 / W8-005 / artifact write failure: Status -> Failed."""


class ReviewHold(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}" if code else message)


class ColoringProcessor:
    """Main Worker 8 processor."""

    def __init__(self):
        self.worker_name = "worker_8_coloring"
        self.worker_version = WORKER_VERSION
        self.r2_client = ProntoR2Client(
            account_id=os.getenv('R2_ACCOUNT_ID'),
            access_key_id=os.getenv('R2_ACCESS_KEY_ID'),
            secret_access_key=os.getenv('R2_SECRET_ACCESS_KEY'),
            bucket_name=os.getenv('R2_BUCKET_NAME', 'pronto-artifacts'),
            public_base_url=os.getenv('R2_PUBLIC_BASE_URL')
        )
        self.airtable_client = AirtableClient()

    # ------------------------------------------------------------------

    def check_idempotency(self, service, service_id):
        status = service.get('Status')
        if status == 'Complete' and service.get('Artifact URL'):
            return {'status': 'already_complete',
                    'message': 'Service already processed',
                    'service_id': service_id}
        if status == 'Processing':
            return {'status': 'already_processing',
                    'message': 'Service is currently being processed',
                    'service_id': service_id}
        if status == 'Review':
            return {'status': 'in_review',
                    'message': 'Service is held for human review',
                    'service_id': service_id}
        # Void is terminal (sanctioned 2026-08-10). A voided line has been
        # closed out with a money disposition recorded; re-running it would
        # resurrect work the house has already settled. Pollers never reach
        # here (they poll Status=Paid), so this guards the operator POST.
        if status == 'Void':
            return {'status': 'voided',
                    'message': 'Service was voided; a closed line is not '
                               'reprocessed',
                    'service_id': service_id}
        return None

    def claim(self, service_id):
        self.airtable_client.update_service(service_id, {
            'Status': 'Processing',
            'Started At': datetime.now(timezone.utc).isoformat(),
            'Worker Version': self.worker_version,
            # Stale-state hygiene (sanctioned 2026-08-10): a claim
            # supersedes the previous run, so that run's verdict must not
            # survive underneath this one. Blocked additionally feeds the
            # Blocked Services rollup that delivery views read, so
            # staleness here can hold an order, not merely mislead a
            # reader. A re-hold re-sets both at the terminal write.
            'Error Log': '',
            'Blocked': False,
            'Blocked Reason': '',
        })
        logger.info(f"Claimed service {service_id}: Status -> Processing")

    def process_service(self, service_id, already_claimed=False):
        started_at = datetime.now(timezone.utc)
        logger.info(f"Starting Worker 8 for service {service_id}")
        try:
            service = self.airtable_client.get_service(service_id)
            if not service:
                raise HardFailError(f"Service {service_id} not found")
            if not already_claimed:
                noop = self.check_idempotency(service, service_id)
                if noop:
                    return noop
                self.claim(service_id)
            return self._process_claimed(service_id, service, started_at)
        except ReviewHold as h:
            self._hold_service(service_id, str(h))
            return {'success': True, 'service_id': service_id,
                    'status': 'Review', 'review_reason': str(h)}
        except Exception as e:
            logger.error(f"Processing failed: {e}", exc_info=True)
            self._fail_service(service_id, str(e))
            return {'success': False, 'service_id': service_id,
                    'error': str(e)}

    # ------------------------------------------------------------------

    def _process_claimed(self, service_id, service, started_at):
        verdicts_meta: List[dict] = []
        warnings: List[str] = []

        project, bm = self._get_project_and_metadata(service)
        if bm is None:
            raise ReviewHold("", "no Book Metadata linked to the project")

        title = (bm.get("Book Title") or "").strip()
        subtitle = (bm.get("Subtitle") or "").strip() or None
        author = (bm.get("Author Name") or "").strip()
        if not title or not author:
            raise ReviewHold("", f"metadata incomplete: Title={title!r} "
                                 f"Author={author!r}")
        verdicts_meta.append({"check": "metadata_required", "ok": True,
                              "detail": "title/author present"})

        try:
            trim = geometry.parse_trim(
                self._select_name(bm.get("Trim Size")) or "8.5x11")
        except geometry.TrimRejectedError as e:
            raise ReviewHold("", f"{e} — coloring set is 8.5x11 / 8x10 / 6x9")
        layout = self._select_name(bm.get("Coloring Layout")) or "Single-sided recto"
        single_sided = layout != "Double-sided"
        isbn = (bm.get("ISBN") or "").strip() or None

        # --- E4 imprint resolution (Manus Amendment 2 gate) ---
        try:
            imprint = resolve_imprint(bm, self.airtable_client)
        except ImprintNotEligibleError as e:
            raise ReviewHold("", str(e))
        legacy = imprint["source"].startswith("legacy")
        verdicts_meta.append({"check": "imprint", "ok": True,
                              "detail": f"{imprint['flag']} "
                                        f"({imprint['source']})"})

        # --- Image set (W8-001 on the container; ordering by filename) ---
        submission_id = (project or {}).get("Intake Submission ID")
        if not submission_id:
            raise HardFailError(
                "project has no Intake Submission ID — the image-set "
                "prefix cannot be derived (W8-001)")
        prefix = f"projects/{submission_id}/images/"
        set_key = f"{prefix}{IMAGE_SET_FILENAME}"
        keys = list(self.r2_client.list_keys(prefix))

        # --- Zip intake (§2b, chain-completion order): only when NO
        # pre-staged image_set.json exists — the runbook's manual road
        # stays byte-identical (the Queen may still walk it). ---
        if set_key not in keys:
            staged = self._zip_intake(project, submission_id, prefix)
            if staged:
                keys = list(self.r2_client.list_keys(prefix))
                verdicts_meta.append(
                    {"check": "zip_intake", "ok": True,
                     "detail": f"zip fetched via Tally API and unpacked "
                               f"to {prefix} ({staged} images; page "
                               f"order = filename sort)"})

        image_keys = [k for k in keys
                      if k.lower().endswith(IMAGE_EXTS)]
        if not image_keys:
            raise HardFailError(f"no images under {prefix} (W8-001)")
        try:
            image_set = json.loads(
                self.r2_client.download_bytes(set_key).decode("utf-8"))
            entries = {e.get("file"): e for e in image_set.get("images", [])}
        except Exception as e:
            raise HardFailError(
                f"{IMAGE_SET_FILENAME} missing/unreadable at {set_key}: "
                f"{e} (W8-001) — the provenance triple has no source")
        verdicts_meta.append({"check": "image_set", "ok": True,
                              "detail": f"{len(image_keys)} images + "
                                        f"{IMAGE_SET_FILENAME} at {prefix}"})

        # --- Count sanity FIRST (W8-004): cheap, and the art box needs
        # TOTAL for the gutter bracket ---
        test_colors = bool(image_set.get("test_colors_page"))
        acct = geometry.page_accounting(len(image_keys),
                                        single_sided=single_sided,
                                        test_colors_page=test_colors)
        total = acct["total_pages"]
        if not (geometry.TOTAL_MIN <= total <= geometry.TOTAL_MAX):
            raise ReviewHold(
                "W8-004",
                f"{len(image_keys)} images x {layout} -> total {total} "
                f"pages, outside KDP's {geometry.TOTAL_MIN}-"
                f"{geometry.TOTAL_MAX}")
        box = geometry.art_box(trim, total, geometry.FRONT_MATTER_BASE + 1)

        # --- Per-image battery (§3 + §4) ---
        verdicts: List[ImageVerdict] = []
        payloads: List[Tuple[str, bytes]] = []
        for key in image_keys:
            fname = key[len(prefix):]
            data = self.r2_client.download_bytes(key)
            v = validate_image(fname, data, entries.get(fname),
                               box.width, box.height)
            verdicts.append(v)
            payloads.append((fname, data))
            warnings.extend(v.warnings)

        # --- Warranty (Manus condition: canonical wording, pre-run) ---
        warranty = image_set.get("warranty") or {}
        any_customer = any(v.acquisition_class == "customer_supplied"
                           for v in verdicts)
        warranty_state = {"required": any_customer,
                          "present": bool(warranty.get("text")),
                          "canonical": warranty.get("text") == WARRANTY_TEXT_V1,
                          "affirmed_by": warranty.get("affirmed_by"),
                          "date": warranty.get("date")}
        provenance_holds = [h for v in verdicts for h in v.holds
                            if "Amendment" in h or "rights" in h
                            or "licensed-stock" in h or "image_set.json entry" in h]
        if any_customer:
            if not warranty.get("text"):
                provenance_holds.append(
                    "customer-supplied images with NO rights warranty "
                    "recorded — Manus condition: recorded per-project "
                    "BEFORE W8 runs")
            elif warranty.get("text") != WARRANTY_TEXT_V1:
                provenance_holds.append(
                    "warranty wording differs from the canonical "
                    "WARRANTY_TEXT_V1 — Manus condition: IDENTICAL words "
                    "now and in Tally v3, or the interim is a second, "
                    "weaker standard")
        if provenance_holds:
            raise ReviewHold("W8-003", "; ".join(provenance_holds))

        battery_holds = [h for v in verdicts for h in v.holds]
        if battery_holds:
            raise ReviewHold("W8-002", "; ".join(battery_holds))
        verdicts_meta.append({"check": "image_battery", "ok": True,
                              "detail": f"{len(verdicts)} images clean "
                                        f"({sum(1 for v in verdicts if v.warnings)} "
                                        f"with warnings)"})

        # --- Embed prep: flatten alpha onto paper-white (print truth;
        # source bytes/shas untouched), normalize to PNG ---
        embeds: List[Tuple[str, bytes, Tuple[float, float]]] = []
        for (fname, data), v in zip(payloads, verdicts):
            img = Image.open(io.BytesIO(data))
            img.load()
            if img.mode in ("RGBA", "LA", "PA"):
                base = Image.new("RGB", img.size, (255, 255, 255))
                base.paste(img.convert("RGBA"),
                           mask=img.convert("RGBA").getchannel("A"))
                img = base
                warnings.append(f"{fname}: alpha flattened onto paper-white "
                                f"for print embedding (source untouched)")
            elif img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            out = io.BytesIO()
            img.save(out, format="PNG")
            embeds.append((fname, out.getvalue(), v.placed_in))

        # --- Render + self-check (W8-005) ---
        pdf_bytes, params = build_interior(
            title=title, subtitle=subtitle, author=author, images=embeds,
            trim=trim, copyright_year=datetime.now(timezone.utc).year,
            isbn=isbn, single_sided=single_sided,
            test_colors_page=test_colors,
            imprint_display=imprint["canonical"].upper(),
            published_by=None if legacy else imprint["canonical"])
        reader = PdfReader(io.BytesIO(pdf_bytes))
        n = len(reader.pages)
        if n != total:
            raise HardFailError(
                f"self-check: rendered {n} pages, expected TOTAL {total} "
                f"(W8-005)")
        exp_w = trim[0] * 72.0
        exp_h = trim[1] * 72.0
        for idx, page in enumerate(reader.pages):
            w, h = float(page.mediabox.width), float(page.mediabox.height)
            if abs(w - exp_w) > 0.01 or abs(h - exp_h) > 0.01:
                raise HardFailError(
                    f"self-check: page {idx + 1} is {w}x{h}pt, expected "
                    f"{exp_w}x{exp_h}pt (W8-005)")
        verdicts_meta.append({"check": "self_check", "ok": True,
                              "detail": f"{n} pages at {trim[0]}x{trim[1]}in"})

        # --- Manifest + upload ---
        sha = hashlib.sha256(pdf_bytes).hexdigest()
        m = build_coloring_manifest(
            worker_version=self.worker_version,
            inputs={"source": "Book Metadata (no manuscript) + R2 image set",
                    "image_prefix": prefix, "title": title,
                    "subtitle": subtitle, "author": author,
                    "trim": list(trim), "layout": layout, "isbn": isbn,
                    "imprint": imprint},
            verdicts=verdicts, params=params, validation=verdicts_meta,
            warnings=warnings, warranty=warranty_state,
            interior_sha256=sha)

        pdf_key = f"services/{service_id}/interior.pdf"
        manifest_key = f"services/{service_id}/coloring_manifest.json"
        try:
            pdf_up = self.r2_client.upload_file_bytes(
                object_key=pdf_key, data=pdf_bytes,
                content_type="application/pdf")
            manifest_up = self.r2_client.upload_json(
                object_key=manifest_key, data=m)
        except Exception as e:
            raise HardFailError(f"artifact write failure: {e}")

        # --- QA review (QA_Reviewer v0) — validates the produced
        # artifact; report-only unless QA_GATING_ENABLED (soak §8) ---
        qa_config = qa.QAConfig.from_env()
        qa_result = qa.review(
            artifact=pdf_bytes,
            spec=qa.QASpec(
                artifact_type="Interior PDF", trim=trim, page_count=total,
                inside_margin_in=(geometry.gutter_for_total(total)
                                  + geometry.INSIDE_COMFORT_PAD_IN),
                r2_key=pdf_key),
            r2=self.r2_client, config=qa_config)
        qa_blocked = qa_result.should_block(qa_config)

        duration = (datetime.now(timezone.utc) - started_at).total_seconds()
        ai = m["ai_content_declaration"]
        notes = {
            "images": len(verdicts),
            "layout": layout,
            "total_pages": total,
            "ai_images": ai["ai_images"],
            "kdp_ai_declaration_required": ai["kdp_ai_content_declaration_required"],
            "interior_sha256": sha[:16],
            "manifest_url": manifest_up["public_url"],
            "duration_seconds": duration,
        }
        if warnings:
            notes["warnings"] = warnings
        status = "Review" if qa_blocked else "Complete"
        fields = {
            "Status": status,
            "Finished At": datetime.now(timezone.utc).isoformat(),
            "Artifact URL": pdf_up["public_url"],
            "Artifact Key": pdf_key,
            "Artifact Type": "Interior PDF",
            "Interior Page Count": total,
            "Operator Notes": f"Coloring build: {json.dumps(notes, indent=2)}",
        }
        fields.update(qa_result.airtable_fields(qa_config))
        if qa_blocked:
            fields.update(qa_result.blocked_fields())
        self.airtable_client.update_service(service_id, fields,
                                            typecast=True)

        logger.info(f"Done: {status} (qa: "
                    f"{'pass' if qa_result.passed else 'fail'}, "
                    f"{qa_config.mode})")
        return {"success": True, "service_id": service_id,
                "status": status, "interior_url": pdf_up["public_url"],
                "manifest_url": manifest_up["public_url"],
                "images": len(verdicts), "total_pages": total,
                "ai_declaration": ai["kdp_ai_content_declaration_required"],
                "duration_seconds": duration,
                "qa_passed": qa_result.passed}

    # ------------------------------------------------------------------
    # Zip intake (§2b)
    # ------------------------------------------------------------------

    def _zip_intake(self, project, submission_id, prefix):
        """Fetch the coloring zip via the Tally API, unpack it to the
        runbook prefix, synthesize image_set.json. Returns the image
        count on success, 0 when the project carries no image-set row
        (the pre-existing W8-001 posture then applies). Every Manus
        rule still runs downstream on the unpacked set."""
        row = None
        for mid in (project or {}).get("Manuscripts", []):
            rec = self.airtable_client.get_manuscript(mid)
            if rec and str(rec.get("Manuscript Name", "")).startswith("Image Set - "):
                row = rec
                break
        if row is None:
            return 0

        try:
            attestation = zip_intake.parse_attestation(row.get("Notes"))
            # Attachment-first (durable, no credentials): the engine
            # attaches the customer's zip to the Image Set row when the
            # meta2 mapping is live. The Tally API is the FALLBACK —
            # the 2026-07-19 creds-doc TALLY_API_KEY is dead (403),
            # ledgered; a fresh key on the Railway service revives it.
            zip_url = None
            attachments = row.get("Manuscript File") or []
            if attachments and isinstance(attachments, list):
                zip_url = (attachments[0] or {}).get("url")
            if not zip_url:
                api_key = os.getenv("TALLY_API_KEY", "")
                form_id = os.getenv("TALLY_FORM_ID", "D4Pa8X")
                zip_url = zip_intake.fetch_submission_zip_url(
                    submission_id, api_key, form_id=form_id)
            zip_bytes = zip_intake.download_zip(zip_url)
            entries = zip_intake.unpack_zip(zip_bytes)
        except zip_intake.ZipIntakeHold as e:
            raise ReviewHold("W8-006", str(e))
        except zip_intake.ZipIntakeError as e:
            raise HardFailError(f"zip intake: {e}")

        image_set = zip_intake.synthesize_image_set(
            entries, attestation, WARRANTY_TEXT_V1)
        for base, data in entries:
            self.r2_client.upload_file_bytes(
                object_key=f"{prefix}{base}", data=data,
                content_type=zip_intake.content_type_for(base))
        self.r2_client.upload_json(
            object_key=f"{prefix}{IMAGE_SET_FILENAME}", data=image_set)
        logger.info(f"Zip intake staged {len(entries)} images at {prefix}")
        return len(entries)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _select_name(value):
        if isinstance(value, dict):
            return value.get("name")
        return value

    def _get_project_and_metadata(self, service):
        project_links = service.get('Project', [])
        if not project_links:
            return None, None
        project = self.airtable_client.get_project(project_links[0])
        if not project:
            return None, None
        links = project.get('Book Metadata', [])
        bm = self.airtable_client.get_book_metadata(links[0]) if links else None
        return project, bm

    def _hold_service(self, service_id, reason):
        self.airtable_client.update_service(service_id, {
            'Status': 'Review',
            'Finished At': datetime.now(timezone.utc).isoformat(),
            'Operator Notes': f"Coloring build HELD: {reason}",
        }, typecast=True)
        logger.info(f"Held service {service_id}: Status -> Review")

    def _fail_service(self, service_id, error_message):
        self.airtable_client.update_service(service_id, {
            'Status': 'Failed',
            'Finished At': datetime.now(timezone.utc).isoformat(),
            'Error Log': error_message,
        })
        logger.info(f"Failed service {service_id}: Status -> Failed")


def main():
    if len(sys.argv) < 2:
        print("Usage: python pronto_worker_8.py <service_id>")
        sys.exit(1)
    processor = ColoringProcessor()
    result = processor.process_service(sys.argv[1])
    print(json.dumps(result, indent=2))
    sys.exit(0 if result.get('success') or result.get('status') else 1)


if __name__ == '__main__':
    main()
