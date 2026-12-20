"""End-to-end verification tests for AutoOnboard Pro (PDF, HMAC, Idempotency, Dropzone, Watchdog)."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "portal"))

import dropzone_processor
import followup_watchdog
import generate_proposal
import proposal_common
import server as portal_server


class TestAutoOnboardPro(unittest.TestCase):
    """Tests run inside an isolated temporary data directory without touching live clients/."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="autoonboard_test_"))
        self.clients = self.tmp / "clients"
        self.dropzone = self.tmp / "dropzone"
        self.ledger = self.clients / "audit_ledger.jsonl"
        self.lock = self.clients / "audit_ledger.lock"

        self.orig_paths = (
            proposal_common.ROOT_DIR,
            proposal_common.CLIENTS_DIR,
            proposal_common.DROPZONE_DIR,
            proposal_common.LEDGER_PATH,
            proposal_common.LEDGER_LOCK_PATH,
            generate_proposal.ROOT_DIR,
            generate_proposal.CLIENTS_DIR,
            followup_watchdog.ROOT_DIR,
            dropzone_processor.DROPZONE_DIR,
            portal_server.CLIENTS_DIR,
            portal_server.DROPZONE_DIR,
        )

        proposal_common.ROOT_DIR = self.tmp
        proposal_common.CLIENTS_DIR = self.clients
        proposal_common.DROPZONE_DIR = self.dropzone
        proposal_common.LEDGER_PATH = self.ledger
        proposal_common.LEDGER_LOCK_PATH = self.lock
        generate_proposal.ROOT_DIR = self.tmp
        generate_proposal.CLIENTS_DIR = self.clients
        followup_watchdog.ROOT_DIR = self.tmp
        dropzone_processor.DROPZONE_DIR = self.dropzone
        portal_server.CLIENTS_DIR = self.clients
        portal_server.DROPZONE_DIR = self.dropzone

    def tearDown(self) -> None:
        (
            proposal_common.ROOT_DIR,
            proposal_common.CLIENTS_DIR,
            proposal_common.DROPZONE_DIR,
            proposal_common.LEDGER_PATH,
            proposal_common.LEDGER_LOCK_PATH,
            generate_proposal.ROOT_DIR,
            generate_proposal.CLIENTS_DIR,
            followup_watchdog.ROOT_DIR,
            dropzone_processor.DROPZONE_DIR,
            portal_server.CLIENTS_DIR,
            portal_server.DROPZONE_DIR,
        ) = self.orig_paths
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_1_onboarding_pdf_sha256_and_duplicate_guard(self) -> None:
        lead = {
            "client_name": "Aarav Kulkarni",
            "company": "Kulkarni Logistics",
            "email": "aarav@kulkarni-test.in",
            "service_needed": "Client onboarding + invoice PDF pipeline",
            "budget_range": "$600",
        }
        res1 = generate_proposal.process_onboarding(lead)
        self.assertTrue(res1["ok"])
        self.assertFalse(res1["duplicate"])

        rec = res1["record"]
        pdf_file = self.tmp / rec["pdf_rel_path"]
        manifest_file = self.tmp / rec["client_dir"] / "sha256_manifest.txt"
        self.assertTrue(pdf_file.exists())
        self.assertTrue(pdf_file.read_bytes().startswith(b"%PDF-1.4"))
        self.assertEqual(proposal_common.sha256_file(pdf_file), rec["pdf_sha256"])
        self.assertIn(rec["pdf_sha256"], manifest_file.read_text(encoding="utf-8"))

        # Second identical lead must be blocked cleanly by Idempotency Lock
        res2 = generate_proposal.process_onboarding(lead)
        self.assertTrue(res2["ok"])
        self.assertTrue(res2["duplicate"])
        self.assertEqual(len(proposal_common.read_ledger_records()), 1)

    def test_2_watchdog_and_replied_skip(self) -> None:
        lead = {
            "client_name": "Neha Joshi",
            "company": "Joshi Consulting",
            "email": "neha@joshi-test.in",
            "service_needed": "CRM + Proposal Sync",
            "budget_range": "$400",
        }
        res = generate_proposal.process_onboarding(lead)
        self.assertTrue(res["ok"])

        # Age threshold 0s -> fires exactly 1 follow-up
        w1 = followup_watchdog.run_watchdog(min_age_seconds=0.0)
        self.assertEqual(w1["followups_triggered"], 1)

        # Second run -> 0 duplicates
        w2 = followup_watchdog.run_watchdog(min_age_seconds=0.0)
        self.assertEqual(w2["followups_triggered"], 0)

    def test_3_dropzone_batch_ingestion_and_archive(self) -> None:
        self.dropzone.mkdir(parents=True, exist_ok=True)
        (self.dropzone / "batch_leads.csv").write_text(
            "client_name,company,email,service_needed,budget_range\n"
            "Vikram Rao,Rao Tech,vikram@raotech.in,n8n Webhook Onboarding,$500\n",
            encoding="utf-8",
        )
        dz = dropzone_processor.scan_dropzone()
        self.assertEqual(dz["files_processed"], 1)
        self.assertEqual(dz["leads_handled"], 1)
        self.assertFalse((self.dropzone / "batch_leads.csv").exists())
        self.assertTrue((self.dropzone / "processed" / "batch_leads.csv").exists())

    def test_4_http_portal_hmac_401_and_200(self) -> None:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), portal_server.PortalHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            payload = {
                "client_name": "Sara Khan",
                "company": "Aura Studio",
                "email": "sara@aurastudio.in",
                "service_needed": "Agency Onboarding PDF Automation",
                "budget_range": "$550",
            }
            raw = proposal_common.canonical_json_bytes(payload)

            # Invalid HMAC must fail with HTTP 401
            bad_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/webhook-direct",
                data=raw,
                headers={"Content-Type": "application/json", "X-Signature-256": "sha256=" + "0" * 64},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad_req, timeout=5)
            self.assertEqual(ctx.exception.code, 401)

            # Valid HMAC must pass with HTTP 200 and serve downloadable PDF
            good_sig = proposal_common.compute_hmac_hex(raw)
            good_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/webhook-direct",
                data=raw,
                headers={"Content-Type": "application/json", "X-Signature-256": f"sha256={good_sig}"},
                method="POST",
            )
            with urllib.request.urlopen(good_req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(body["ok"])
                pdf_rel = body["record"]["pdf_rel_path"]

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/files/{pdf_rel}", timeout=5) as pdf_resp:
                self.assertEqual(pdf_resp.status, 200)
                self.assertTrue(pdf_resp.read().startswith(b"%PDF-1.4"))
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
