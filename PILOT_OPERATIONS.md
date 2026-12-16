# Paper pilot operations

The production dashboard reads a signed projection of the paper account. Only the private Python processes can reach Alpaca, Gmail, the models or the private ledger. Vercel verifies Ed25519 signatures using the verification key in frontend/lib/verify-dashboard.ts. Its regional cache is temporary. An empty cache returns 503 until the publisher refreshes it. Check /api/sync for publication time and portfolio snapshot time. A dashboard deployment alone does not start workers.

## Starting the existing installation

Run from the repository root on the same cloud computer. The private .env selects PAPER and the existing SQLite file anchorline_local.db through an absolute DATABASE_URL. Use mode 0600 for both files. Never copy them, the signing seed, backups, or the database WAL and SHM files into the frontend or Git. The supervisor checks the PAPER marker and database integrity before launch. Local operation does not require a Neon connection.

Use SQLite's online backup API to snapshot the active database. Keep the original anchorline_paper.db separate as an older archive. Never auto-create a ledger on startup. If the active file is missing, restore a verified private backup and reconcile orders, fills, policy and Gmail Sent records before enabling workers.

    umask 077
    PYTHONPATH=backend backend/.venv/bin/python -m anchorline.tools.serve_pilot

Run a single supervisor for the loopback API, publisher, scheduler and four workers. Keep port 8100 private. Recurring paper sessions use the exchange calendar and configured trading window. The cloud computer needs to stay awake and connected. Monitor disk space, worker heartbeats and the time of the last signed publication.

## Verification

Check /api/ready for PAPER and four workers. Review /api/head/system for timestamps, provider checks, job failures and incidents. Compare recent broker orders and fills with the dashboard. Missing or crossed quotes must not qualify for execution. Premarket monitoring candidates and recoverable quote failures can be rechecked once at the open while the catalyst is still fresh.

Reports use the exchange calendar. A Gmail SENT record confirms submission, not delivery to the recipient’s inbox. Keep the operational status message separate from daily reports. Only authenticated pilot instructions may alter policy. The dashboard publishes redacted copies of verified sent reports. Sender details, incoming messages and private command content stay on the backend.

Costs use published per-million token list prices configured in the private environment. They are estimates before free tiers and discounts. Sources are https://ai.google.dev/gemini-api/docs/pricing and https://console.groq.com/docs/model/openai/gpt-oss-20b . Check infrastructure invoices separately.

Run tests from backend with .venv/bin/python -m pytest -q. For demos use a fresh SQLite database and explicit RUN_MODE=SIMULATION. Never point the demo at the paper database.
