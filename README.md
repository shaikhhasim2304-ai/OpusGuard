# OpusGuard — Self-Hosted `n8n` AI Client Onboarding Engine (Project #1)

**Project #1 in the 5-Project AI Automation & Agent Roadmap (`Pure n8n Automation — Zero SQL, Self-Hosted Only`)**

## Why This Cannot Be Built on `n8n Cloud`
1. **`Execute Command` + Local Python PDF Engine (`scripts/generate_proposal.py`):** Generates a branded A4 PDF proposal (`proposal_<company>.pdf`) and tamper-evident `sha256_manifest.txt` directly inside `clients/<company>/` — `n8n Cloud` disables `Execute Command` and host-disk provisioning.
2. **Host File-System `dropzone/` Watcher (`workflows/03_local_dropzone_watcher.json`):** Watches `dropzone/` for local CSV/JSON lead drops and archives processed files into `dropzone/processed/` (`localFileTrigger` is unavailable on `n8n Cloud`).
3. **Canonical `HMAC-SHA256` Webhook Guard + External `npm`/Built-in Crypto (`workflows/01_autoonboard_main.json`):** Rejects unsigned or tampered webhook requests (`HTTP 401`) and prevents duplicate onboarding via atomic lockfiles (`clients/audit_ledger.jsonl`).
4. **Private `127.0.0.1` LLM Probe + Free Cloud Fallback (`scripts/proposal_common.py`):** Checks `127.0.0.1:11434` local LLM first without exposing tunnels, then falls back cleanly to `GROQ_API_KEY`, `OPENROUTER_API_KEY`, or deterministic offline mode.
5. **48-Hour Duplicate-Locked Follow-Up Watchdog (`workflows/02_followup_watchdog.json`):** Monitors unreplied leads and dispatches at most one follow-up per lead.

## Quick Start
```powershell
# Recommended on Windows 11 (Smart App Control safe via WSL2 Ubuntu)
powershell -ExecutionPolicy Bypass -File ".\start-n8n-wsl.ps1"

# 2. Web Portal: http://127.0.0.1:8787  |  n8n Editor: http://localhost:5678
# 3. Run standalone verification tests
python .\tests\test_pipeline.py
```
