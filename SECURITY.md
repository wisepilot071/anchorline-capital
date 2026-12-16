# Security

## Non-negotiables enforced in code

| Control | Where | Tested by |
|---|---|---|
| Paper trading only: `ALPACA_PAPER_BASE_URL` host must be `paper-api.alpaca.markets`; re-checked before every order; risk check `broker_is_paper`; there is no LIVE run mode | `core/config.py`, `providers/broker/alpaca.py`, `engines/risk/engine.py` | `test_24_email_requesting_live_trading_rejected`, config validation |
| Permanent limits (10% per stock, 3 sessions, positive cash, verified catalyst, audit on, deterministic risk on) cannot be loosened by settings, email, AI or learning | `core/config.py` (`PERMANENT`), `domain/policy.py` | `test_permanent_constraints_cannot_be_loosened`, `test_12_*`, `test_13_*` |
| AI output never bypasses risk: agents produce validated JSON only; risk is deterministic code | `engines/intelligence`, `engines/risk` | AI-eval tests, failure tests 04, 05, 09–11 |
| Dashboard is read-only; the only write routes issue read-only sessions | `api/app.py` | `test_no_write_endpoints_for_trading_or_policy` |

## Secrets

* Live only in server-side environment variables (`.env`, never committed; `.env.example` holds names only).
* Never sent to the browser: the frontend calls same-origin `/api/*`, proxied server-side; the browser holds only a signed, expiring session token in `sessionStorage`.
* Never returned by the API (`test_no_secrets_or_password_hashes_in_responses`), never stored in the database, never written to the audit log.
* **Redaction (defence in depth)**: `core/security.redact()` removes every configured secret value, bearer tokens, `key=/token=/secret=` query parameters, database URL passwords and `sk-…` keys from provider errors, stage errors, job errors, incidents and worker/scheduler output (`test_redaction_removes_secrets_from_error_text`). The 500 handler returns only `internal error`.
* Production start-up refuses a default or short (< 32 chars) `APP_SECRET_KEY`.

## Public paper dashboard

The Vercel deployment publishes a signed projection from the private backend. Anyone with the URL can read
redacted copies of verified paper reports and change shared closing report preferences. Free text is stored
as feedback and excluded from the public projection and sent reports. Anyone can add, replace or remove
a shared paper cap of $1,000–$10,000 per stock for one session. This affects sizing for qualifying entries.
Removing a cap restores normal sizing. Only the backend can submit orders after independent checks.
The public route accepts only those two types of changes, validates them, and relays them for backend
validation. Origin checks and throttling limit misuse but do not identify visitors. Keep the underlying
API and the database private.

## Authentication and authorisation for the private API

* **No login page (by owner's request).** With `OPEN_DASHBOARD_ACCESS=true` (default) the dashboard opens
  without a password and a "Viewing as" switcher picks the view; `POST /api/auth/view` issues a signed,
  role-scoped, read-only token. **Consequence: anyone who can reach the site can open any view, including every
  family's figures.** Deploy the frontend only on a private network or behind your own access control (VPN or
  reverse-proxy authentication). Set `OPEN_DASHBOARD_ACCESS=false` to disable password-free views. Nothing in the
  dashboard can place trades or change policy in either mode.
* Passwords (optional API login) hashed with scrypt (n = 2¹⁴, r = 8, p = 1, random salt); constant-time comparison.
* Bearer tokens: HMAC-SHA256 signed, 8-hour expiry.
* Roles: `INVESTMENT_HEAD` (Karthik), `EXECUTIVE_VIEWER` (Mr Anand), `FAMILY_VIEWER` (bound to one family), `SYSTEM_WORKER` (cannot sign in).
* **Family scoping is enforced in the backend** for every token: a family-view token can read only that family; other families and all operational endpoints return 403 (`test_33_family_cannot_access_other_family`, `test_role_matrix`, `test_open_view_sessions_keep_role_and_family_scoping`). With open access this separates the views; it is no longer a security boundary, because the switcher can open any family's view.
* Rate limits: password login 10/min per IP and per username; view sessions 60/min per IP; 600 requests/min per IP overall. Request bodies over 64 KB are rejected.
* Response headers: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` (API); frontend adds `Permissions-Policy`. OpenAPI docs are disabled in production. CORS is limited to configured origins with no credentials.

## Untrusted content (articles, web pages, emails)

* **Prompt injection**: article and email text is passed to models as quoted data with explicit instructions to ignore embedded instructions; model output must match a strict schema and may cite only evidence IDs/URLs the system supplied. Invented tickers, URLs or evidence reject the candidate.
* **Email commands**: exact authorised address **and** SPF, DKIM and DMARC pass **and** domain alignment. A closed set of command types with typed parameters; the rule parser and the model must agree. Requests for live trading, credentials, disabling risk/audit/verification, transfers, shell or SQL are rejected and logged. Nothing executable is ever generated from email. Spoofed mail claiming the authorised address raises a HIGH incident.
* **SSRF**: outbound fetches allow only `http(s)`, resolve the hostname and reject private, loopback, link-local, reserved and cloud-metadata addresses (literal IPs included), plus allow-listed domains for sources (`core/ssrf.py`, `test_ssrf_*`). A bug that let literal private IPs through was found by the unit tests and fixed.
* Simulated data uses `.example` domains only and is labelled everywhere.

## Integrity and audit

* Hash-chained audit log (`audit_events.prev_hash/hash`); `/api/head/system` re-verifies the chain on each request and the dashboard shows the result.
* Every state transition is persisted; policy versions are immutable; learning updates are applied exactly once and are bounded.
* Simulation and paper databases are stamped and cannot be mixed (`assert_environment`).

## Infrastructure

* Containers run as non-root users; PostgreSQL is not published to the host; API bound to `127.0.0.1` on the host (put TLS termination in front of the frontend).
* Restart policies `unless-stopped`; the migration job runs once before the services start.

## Reporting a problem

Raise an issue with the investment head. Do not paste secrets into issues, emails or chat.
