"""48-hour follow-up watchdog over clients/audit_ledger.jsonl with strict duplicate locks."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from proposal_common import (
    ROOT_DIR,
    ledger_lock,
    load_env_file,
    read_ledger_records,
    send_gmail_smtp,
    utc_now_iso,
    write_ledger_records,
)


def run_watchdog(min_age_seconds: float | None = None, dry_run: bool = False) -> dict:
    """Find unreplied leads older than min_age_seconds and record exactly one follow-up per lead."""
    load_env_file()
    delay_s = (
        min_age_seconds
        if min_age_seconds is not None
        else float(os.environ.get("FOLLOWUP_MIN_AGE_SECONDS", "172800"))
    )
    now_epoch = time.time()
    dispatched: list[dict] = []

    with ledger_lock():
        records = read_ledger_records()
        changed = False
        for rec in records:
            if rec.get("replied"):
                continue
            if rec.get("followup_sent"):
                continue
            created_epoch = float(rec.get("created_epoch", now_epoch))
            age_s = now_epoch - created_epoch
            if age_s < delay_s:
                continue

            followup_msg = (
                f"Hi {rec['client_name']}, quick follow-up on the proposal PDF we prepared for "
                f"{rec['company']} ({rec['service_needed']}). Let us know if you'd like a 15-min walkthrough."
            )
            entry = {
                "lead_id": rec["lead_id"],
                "company": rec["company"],
                "email": rec["email"],
                "age_seconds": round(age_s, 1),
                "followup_subject": f"Quick Follow-Up: {rec['company']} Proposal ({rec['lead_id']})",
                "followup_body": followup_msg,
                "mode": "dry-run" if dry_run else "dispatched",
            }
            dispatched.append(entry)

            if not dry_run:
                email_ok, email_status = send_gmail_smtp(
                    to_email=rec["email"],
                    subject=entry["followup_subject"],
                    body=followup_msg,
                )
                entry["email_sent"] = email_ok
                entry["email_status"] = email_status
                rec["followup_sent"] = True
                rec["followup_sent_at"] = utc_now_iso()
                rec["followup_email_status"] = email_status
                rec["status"] = "FOLLOWUP_SENT"
                client_dir = ROOT_DIR / rec["client_dir"]
                if client_dir.exists():
                    (client_dir / "followup_note.txt").write_text(
                        f"Timestamp: {rec['followup_sent_at']}\nSubject: {entry['followup_subject']}\nEmail Status: {email_status}\n\n{followup_msg}\n",
                        encoding="utf-8",
                    )
                changed = True

        if changed:
            write_ledger_records(records)

    return {
        "ok": True,
        "min_age_seconds": delay_s,
        "followups_triggered": len(dispatched),
        "items": dispatched,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run 48-hour AutoOnboard Pro follow-up watchdog.")
    parser.add_argument("--min-age-seconds", type=float, default=None, help="Override delay seconds (e.g. 5 for demo).")
    parser.add_argument("--dry-run", action="store_true", help="Inspect due follow-ups without mutating ledger.")
    args = parser.parse_args()

    res = run_watchdog(min_age_seconds=args.min_age_seconds, dry_run=args.dry_run)
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
