"""Generates a client workspace, branded PDF proposal, SHA-256 manifest, and idempotent audit log entry.

Designed to be invoked directly by self-hosted n8n's `Execute Command` node or standalone CLI.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pdf_engine import render_proposal_pdf
from proposal_common import (
    CLIENTS_DIR,
    ROOT_DIR,
    build_idempotency_key,
    generate_ai_onboarding_plan,
    ledger_lock,
    read_ledger_records,
    send_gmail_smtp,
    sha256_file,
    slugify,
    utc_now_iso,
    write_ledger_records,
)


def process_onboarding(payload: dict) -> dict:
    """Validate lead, enforce idempotency, draft AI proposal, write PDF + manifest, and log to ledger."""
    client_name = str(payload.get("client_name", "")).strip()
    company = str(payload.get("company", "")).strip()
    email = str(payload.get("email", "")).strip().lower()
    service_needed = str(payload.get("service_needed", "")).strip()
    budget_range = str(payload.get("budget_range", "$350 - $600")).strip()

    if not client_name or not company or "@" not in email or not service_needed:
        return {
            "ok": False,
            "error": "Missing required fields: client_name, company, valid email, service_needed.",
        }

    idem_key = build_idempotency_key(email, service_needed)

    with ledger_lock():
        records = read_ledger_records()
        existing = next((r for r in records if r.get("idempotency_key") == idem_key), None)
        if existing is not None:
            return {
                "ok": True,
                "duplicate": True,
                "message": f"Duplicate blocked: {email} already onboarded under key {idem_key}.",
                "record": existing,
            }

        ai_plan, llm_source = generate_ai_onboarding_plan(payload)
        slug = slugify(company)
        date_stamp = datetime.now().strftime("%Y%m%d")
        lead_id = f"LEAD-{uuid.uuid4().hex[:6].upper()}"
        client_dir = CLIENTS_DIR / f"{slug}_{date_stamp}_{idem_key[:6]}"
        client_dir.mkdir(parents=True, exist_ok=True)

        pdf_name = f"proposal_{slug}.pdf"
        pdf_path = client_dir / pdf_name
        brief_path = client_dir / "intake_brief.json"
        manifest_path = client_dir / "sha256_manifest.txt"

        record = {
            "lead_id": lead_id,
            "idempotency_key": idem_key,
            "created_at": utc_now_iso(),
            "created_epoch": datetime.now().timestamp(),
            "client_name": client_name,
            "company": company,
            "email": email,
            "service_needed": service_needed,
            "budget_range": budget_range,
            "priority": str(ai_plan.get("priority", "Warm")),
            "welcome_subject": str(ai_plan.get("welcome_subject", f"{company} Onboarding Proposal")),
            "welcome_body": str(ai_plan.get("welcome_body", "")),
            "scope_bullets": list(ai_plan.get("scope_bullets", []))[:3],
            "estimated_timeline": str(ai_plan.get("estimated_timeline", "5 Working Days")),
            "estimated_quote_usd": str(ai_plan.get("estimated_quote_usd", budget_range)),
            "llm_source": llm_source,
            "status": "ONBOARDED",
            "replied": False,
            "followup_sent": False,
            "followup_sent_at": None,
            "client_dir": str(client_dir.relative_to(ROOT_DIR)).replace("\\", "/"),
            "pdf_rel_path": f"{client_dir.relative_to(ROOT_DIR).as_posix()}/{pdf_name}",
            "pdf_sha256": "",
        }

        render_proposal_pdf(pdf_path, record)
        pdf_hash = sha256_file(pdf_path)
        record["pdf_sha256"] = pdf_hash

        email_ok, email_status = send_gmail_smtp(
            to_email=email,
            subject=record["welcome_subject"],
            body=record["welcome_body"]
            or f"Hi {client_name}, your AutoOnboard Pro proposal PDF for {company} is attached.",
            attachment_path=pdf_path,
        )
        record["email_sent"] = email_ok
        record["email_status"] = email_status

        brief_path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
        brief_hash = sha256_file(brief_path)
        manifest_path.write_text(
            f"{pdf_hash}  {pdf_name}\n{brief_hash}  intake_brief.json\n",
            encoding="utf-8",
        )

        records.append(record)
        write_ledger_records(records)

        return {
            "ok": True,
            "duplicate": False,
            "message": f"Onboarded {company} ({lead_id}) with branded PDF and SHA-256 manifest.",
            "record": record,
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate AutoOnboard Pro workspace and proposal PDF.")
    parser.add_argument("--input-json", help="Raw JSON payload string.")
    parser.add_argument("--input-b64", help="Base64-encoded UTF-8 JSON payload (safe for shell Execute Command).")
    parser.add_argument("--file", help="Path to JSON payload file.")
    parser.add_argument("--stdin", action="store_true", help="Read JSON payload from stdin.")
    args = parser.parse_args()

    try:
        if args.input_b64:
            import base64

            raw = base64.b64decode(args.input_b64.encode("ascii")).decode("utf-8")
        elif args.stdin:
            raw = sys.stdin.read()
        elif args.file:
            raw = Path(args.file).read_text(encoding="utf-8")
        elif args.input_json:
            raw = args.input_json
        else:
            raw = sys.stdin.read()
        payload = json.loads(raw)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"Invalid JSON input: {exc}"}))
        return 1

    res = process_onboarding(payload)
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
