# Paper pilot operations

The production dashboard reads a signed projection of the paper account. Only the private Python processes can reach Alpaca, Gmail, the models or Neon. Vercel verifies Ed25519 signatures using the verification key in frontend/lib/verify-dashboard.ts. Its regional cache is temporary. An empty cache returns 503 until the publisher refreshes it. Check /api/sync for publication time and portfolio snapshot time. A dashboard deployment alone does not start workers.

## Starting the existing installation

Run from the repository root with the existing private .env, the configured Python environment and initialized Neon schema. The .env must be readable only by the service account. Do not copy it into the frontend or Git. The app uses a private Unix socket at .neon-runtime/.s.PGSQL.5432 and an outbound TLS WebSocket to the Neon host. NEON_DATABASE_URL is the original Neon URI and DATABASE_URL uses the same database credentials with the absolute local socket directory as its host. DASHBOARD_SIGNING_SEED is private.

    umask 077
    PYTHONPATH=backend backend/.venv/bin/python -m anchorline.tools.serve_pilot

Run a single supervisor. The process manages the Neon transport, loopback API, read-only publisher and pilot workers. Keep port 8100 private. The pilot queues are active only from 14 through 18 December 2026 in New York time. The dashboard and publisher can continue after that window. A sleeping or terminated computer cannot execute trades. Check Neon compute usage and provider quotas during the pilot.

## Verification

Check /api/ready for PAPER and four workers. Review /api/head/system for timestamps, provider checks, job failures and incidents. Compare recent broker orders and fills with the dashboard. Missing or crossed quotes must not qualify for execution. Premarket monitoring candidates and recoverable quote failures can be rechecked once at the open while the catalyst is still fresh.

Reports use the exchange calendar. A Gmail SENT record confirms submission, not delivery to the recipient’s inbox. Keep the operational status message separate from daily reports. Only authenticated pilot instructions may alter policy. The public dashboard excludes mailbox bodies, sender details and private command content.

Costs use published per-million token list prices configured in the private environment. They are estimates before free tiers and discounts. Sources are https://ai.google.dev/gemini-api/docs/pricing and https://console.groq.com/docs/model/openai/gpt-oss-20b . Check infrastructure invoices separately.

Run tests from backend with .venv/bin/python -m pytest -q. For demos use a fresh SQLite database and explicit RUN_MODE=SIMULATION. Never point the demo at the paper database.
