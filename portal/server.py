"""Local web portal, HMAC-SHA256 signer/verifier, and n8n webhook bridge on 127.0.0.1:8787."""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT_DIR / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from dropzone_processor import scan_dropzone
from followup_watchdog import run_watchdog
from generate_proposal import process_onboarding
from proposal_common import (
    CLIENTS_DIR,
    DROPZONE_DIR,
    canonical_json_bytes,
    compute_hmac_hex,
    get_hmac_secret,
    ledger_lock,
    load_env_file,
    read_ledger_records,
    verify_hmac_signature,
    write_ledger_records,
)

PORTAL_DIR = Path(__file__).resolve().parent


def _check_n8n_health(n8n_base: str) -> bool:
    try:
        with urllib.request.urlopen(f"{n8n_base.rstrip('/')}/healthz", timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def _forward_to_n8n(n8n_webhook_url: str, raw_body: bytes, sig_hex: str) -> tuple[bool, int, str]:
    req = urllib.request.Request(
        n8n_webhook_url,
        data=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Signature-256": f"sha256={sig_hex}",
            "User-Agent": "AutoOnboardPortal/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return True, resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as err:
        return False, err.code, err.read().decode("utf-8", "replace")
    except Exception as exc:
        return False, 0, str(exc)


class PortalHandler(BaseHTTPRequestHandler):
    """Handles dashboard UI, HMAC-verified lead intake, n8n forwarding, and safe PDF downloads."""

    server_version = "AutoOnboardPortal/1.0"

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write(f"[portal] {self.address_string()} - {fmt % args}\n")

    def _send_json(self, code: int, data: dict) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0 or length > 2_000_000:
            return b""
        return self.rfile.read(length)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            html_file = PORTAL_DIR / "index.html"
            data = html_file.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/api/state":
            load_env_file()
            n8n_port = os.environ.get("N8N_PORT", "5678")
            n8n_base = f"http://127.0.0.1:{n8n_port}"
            records = list(reversed(read_ledger_records()))
            drop_count = 0
            if DROPZONE_DIR.exists():
                drop_count = sum(1 for f in DROPZONE_DIR.iterdir() if f.is_file() and f.suffix.lower() in {".json", ".csv"})
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "n8n_online": _check_n8n_health(n8n_base),
                    "n8n_url": n8n_base,
                    "dropzone_pending": drop_count,
                    "total_leads": len(records),
                    "records": records,
                },
            )
            return

        if path.startswith("/files/clients/"):
            rel = unquote(path[len("/files/clients/") :]).lstrip("/")
            CLIENTS_DIR.mkdir(parents=True, exist_ok=True)
            base_resolved = CLIENTS_DIR.resolve()
            target = (CLIENTS_DIR / rel).resolve()
            if not target.is_relative_to(base_resolved) or not target.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "File not found."})
                return
            mime = "application/pdf" if target.suffix.lower() == ".pdf" else "text/plain; charset=utf-8"
            raw = target.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Route not found."})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        raw_body = self._read_body()

        # Direct HMAC-protected ingestion endpoint (enforces X-Signature-256 strictly)
        if path == "/api/webhook-direct":
            sig_hdr = self.headers.get("X-Signature-256")
            if not verify_hmac_signature(raw_body, sig_hdr):
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"ok": False, "error": "Invalid or missing X-Signature-256 HMAC signature."},
                )
                return
            try:
                payload = json.loads(raw_body.decode("utf-8"))
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Invalid JSON: {exc}"})
                return
            res = process_onboarding(payload)
            code = HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST
            self._send_json(code, res)
            return

        try:
            body_obj = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except Exception as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Malformed JSON: {exc}"})
            return

        if path == "/api/submit":
            load_env_file()
            mode = str(body_obj.pop("_mode", "auto"))
            tamper = bool(body_obj.pop("_tamper_hmac", False))
            signed_bytes = canonical_json_bytes(body_obj)
            sig_hex = "0" * 64 if tamper else compute_hmac_hex(signed_bytes)

            if tamper:
                if not verify_hmac_signature(signed_bytes, f"sha256={sig_hex}"):
                    self._send_json(
                        HTTPStatus.UNAUTHORIZED,
                        {"ok": False, "route": "hmac-guard", "error": "HTTP 401 Rejected: Tampered X-Signature-256 HMAC."},
                    )
                    return

            n8n_port = os.environ.get("N8N_PORT", "5678")
            n8n_hook = f"http://127.0.0.1:{n8n_port}/webhook/autoonboard-pro"
            if mode in ("auto", "n8n"):
                ok, status, resp_text = _forward_to_n8n(n8n_hook, signed_bytes, sig_hex)
                if ok:
                    try:
                        parsed_n8n = json.loads(resp_text)
                    except Exception:
                        parsed_n8n = {"ok": True, "raw": resp_text}
                    parsed_n8n["route"] = "n8n-live-webhook"
                    self._send_json(HTTPStatus.OK, parsed_n8n)
                    return
                if mode == "n8n":
                    self._send_json(
                        HTTPStatus.BAD_GATEWAY,
                        {
                            "ok": False,
                            "route": "n8n-live-webhook",
                            "error": f"n8n webhook unavailable (status={status}): {resp_text}",
                        },
                    )
                    return

            # Explicit local engine fallback when n8n webhook is not active yet
            res = process_onboarding(body_obj)
            res["route"] = "local-python-engine"
            res["hmac_verified"] = True
            self._send_json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)
            return

        if path == "/api/watchdog":
            min_age = float(body_obj.get("min_age_seconds", 5))
            res = run_watchdog(min_age_seconds=min_age, dry_run=False)
            self._send_json(HTTPStatus.OK, res)
            return

        if path == "/api/dropzone":
            self._send_json(HTTPStatus.OK, scan_dropzone())
            return

        if path == "/api/mark-replied":
            lead_id = str(body_obj.get("lead_id", "")).strip()
            with ledger_lock():
                records = read_ledger_records()
                hit = next((r for r in records if r.get("lead_id") == lead_id), None)
                if not hit:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Lead ID not found."})
                    return
                hit["replied"] = True
                hit["status"] = "REPLIED"
                write_ledger_records(records)
            self._send_json(HTTPStatus.OK, {"ok": True, "lead_id": lead_id})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Route not found."})


def main() -> None:
    load_env_file()
    port = int(os.environ.get("PORT", "8787"))
    # Force-verify secret initializes cleanly
    _ = get_hmac_secret()
    srv = ThreadingHTTPServer(("127.0.0.1", port), PortalHandler)
    sys.stderr.write(f"[portal] AutoOnboard Pro Portal running on http://127.0.0.1:{port}\n")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.server_close()


if __name__ == "__main__":
    main()
