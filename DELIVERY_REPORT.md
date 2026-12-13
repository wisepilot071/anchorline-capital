# Final delivery report (spec §45) — 13 Dec 2026

**Summary.** The full system is built. It runs and is tested end to end against a deterministic simulation:
118/118 automated tests pass, and every dashboard screen was checked in a browser.
**No external integration has been verified**, because no credentials have been supplied. **Nothing has been deployed**,
because Docker is not available on the build machine. Under the spec's own definition the system is therefore
*implemented*, but it is not yet *operationally ready* for the 14 Dec pilot. The work left is listed in §G.

Related documents: [README](README.md) · [ARCHITECTURE](ARCHITECTURE.md) · [SECURITY](SECURITY.md) ·
[RUNBOOK](RUNBOOK.md) · [ACCEPTANCE_TESTS](ACCEPTANCE_TESTS.md) ·
[REQUIREMENTS_TRACEABILITY](REQUIREMENTS_TRACEABILITY.md) · [CREDENTIALS_CHECKLIST](CREDENTIALS_CHECKLIST.md)

---

## A. Architecture

**Components implemented** (backend: Python 3.13, FastAPI, SQLAlchemy 2, PostgreSQL; frontend: Next.js 15, React 19, Recharts):

* Master scheduler with a leader lock, a PostgreSQL job queue, a pool of stateless workers and a watchdog.
* Engines:
  * News collection, with a guard against server-side request forgery (SSRF) and an extractor fallback chain.
  * Verification, in 7 layers.
  * Enrichment: market data, liquidity, SEC filings and XBRL fundamentals.
  * Five-agent AI analysis, an independent critic, and final evidence validation.
  * Deterministic scoring.
  * Three-layer deterministic risk.
  * Alpaca **paper** execution with reconciliation.
  * FIFO position lots, live monitoring, and an exit engine with mandatory holding deadlines.
  * Outcome evaluation and four learning loops.
  * Email command engine (authorised sender only, closed command set) and daily reporting.
  * Cost tracking with a hard daily AI budget.
  * Reliability layer: retries, circuit breakers, incidents and safe mode.
  * Workflow state machine and a hash-chained audit log.
* Read-only role-scoped API and three dashboards.
* Point-in-time historical replay with a layer-ablation framework.

**Communication and synchronisation.** Every stage is an idempotent job in the database queue. Job leases
carry fencing tokens, and leases that expire are claimed again. Locks prevent duplicate work per ticker or event.
Capital reservations are made in the same transaction as the risk approval. Each policy is an immutable version,
and every approval is stamped with its version, so an approval is invalidated if the policy changes before submission.
Outbox events record every state change. Broker orders use deterministic client order IDs, and after any timeout the
order is looked up before it can be resubmitted. Dashboards poll the API and show staleness and the reference clock.

**Verification layers.** Ten layers:

1. Source authenticity and category.
2. Timestamp validity and freshness.
3. Deduplication of syndicated stories; only independent ownership groups count.
4. AI fact extraction, cross-checked against the evidence text.
5. Deterministic contradiction detection.
6. Ticker and identity validation through the SEC ticker map.
7. Market-data sanity checks: staleness, spread and liquidity.
8. Agent outputs checked against their schemas; only known evidence IDs and URLs may be cited.
9. The independent critic, with at most 2 revisions.
10. Final evidence validation before risk.

**Execution flow.**

1. Pipeline: collect → verify → enrich → analyse → critic → validate → score.
2. If the score is at least 85, three-layer risk checks run, then the position is sized at a 9% target and never above 10%.
3. Pre-submission revalidation, then an Alpaca paper limit order.
4. Fill reconciliation, then monitoring until the thesis is invalidated or the mandatory exit deadline is reached.
5. Exit, then evaluation, then learning.

The full sequence is in [ARCHITECTURE.md](ARCHITECTURE.md#execution-flow-one-catalyst).

**Feedback loops.** There are four:

* **Source reliability.** Bounded at ±2 points per update, applied only once, and only to sources that were actually used.
* **Decision-error cases.**
* **Event-type performance.**
* **Execution quality.**

Every loop records its sample size, and none claims statistical significance without enough data.

## B. Functionality

**Complete (implemented and tested against the simulation).** Every permanent requirement and engine in
[REQUIREMENTS_TRACEABILITY.md](REQUIREMENTS_TRACEABILITY.md) is complete, including:

* $100k capital.
* No path to live trading.
* Exposure capped at 10% per stock (9% target).
* Cash kept positive.
* Exit by the end of the third trading session, with the entry session counted as day 1.
* Every trade backed by a news event, a written reason and evidence links.
* No trades manufactured to reach a count.
* Learning from sources.
* Authorised email changes applied automatically.
* A daily report every day, including quiet days.
* Three role-scoped dashboards.

**Fixes made during final verification:**

* Holding deadline: the deadline was taken from the policy maximum instead of the planned hold, which wrongly
  rejected valid Thursday entries.
* Watchdog: worker heartbeats were not refreshed when idle, which raised false "worker stale" incidents.
* Dashboards used the real date instead of the simulation date.
* Chart axes were unreadable.
* The decision inspector displayed exposure in the wrong units.
* The email parser did not recognise the instruction "Close position XYZ".
* The daily AI budget was configured but never enforced. It is now enforced, and the pipeline pauses safely when it is reached.
* Secrets could have appeared in error text. They are now redacted from errors, incidents and logs.

**Partially complete:**

* *Historical replay (§39).* The look-ahead guards, fill model, deduplication, as-of universe and ablation are built and tested.
  There is **no historical dataset**, because building one needs provider access, and the replay is not connected to the full engine stack.
  No accuracy or backtest figures are claimed.
* *Deployment (§40).* The Dockerfiles, compose file and migrations are written. The migration was checked on SQLite only.
  The images have **not** been built or run.

**Missing:**

* Automated frontend tests. The frontend was checked by type-checking, a production build and manual browser review.
* Error monitoring (Sentry). The configuration placeholder exists, but no integration is written.

## C. Tests

Results come from the latest full run (`pytest`, 13 Dec 2026). Full detail is in [ACCEPTANCE_TESTS.md](ACCEPTANCE_TESTS.md).

| | Executed | Passed | Failed |
|---|---|---|---|
| All backend tests | 118 | 118 | 0 |
| Safety: failure scenarios 1–36 (+02b, #15 run twice) | 38 | 38 | 0 |
| Unit tests, including safety units: SSRF, authentication, redaction, permanent limits, parser | 47 | 47 | 0 |
| API and authorisation | 10 | 10 | 0 |
| AI evaluation | 7 | 7 | 0 |
| Concurrency | 4 | 4 | 0 |
| AI budget fail-safe | 3 | 3 | 0 |
| Historical replay guards | 8 | 8 | 0 |
| Full pilot week, end to end (simulated) | 1 | 1 | 0 |

* **Failure recovery:**
  * Timeout before and after broker acceptance: no duplicate order.
  * Worker crash after submission: recovered by client order ID.
  * Restart: state restored from the database.
  * Duplicate fills and duplicate emails: applied once.
  * Report send retry: never sent twice.
  * AI down during a mandatory exit: the exit still happens.
  * Market halt: an incident is raised and the exit retries.
* **AI evaluation:**
  * Invalid JSON falls back to the secondary model; if both models fail, the system fails closed.
  * Invented tickers and URLs are rejected.
  * A single-blog source, negative guidance or a thin-liquidity name is never traded.
* **Concurrency:**
  * Lock mutual exclusion and fencing are enforced.
  * Each job is claimed exactly once.
  * Parallel approvals never over-commit capital.
* **Simulated pilot week:**
  * 3 completed genuine trades. These are simulated, not broker results.
  * One candidate scored 84, so it was monitored rather than traded.
  * All positions were closed by Friday.
  * Maximum exposure stayed within the limit, and cash stayed positive throughout.
  * The authorised policy email was applied and the intruder email was rejected.
  * Every daily report was sent once.
  * The audit chain is valid.

## D. External integrations

* **Connected and verified:** **none.**
* **Awaiting credentials:**
  * Alpaca paper broker, Alpaca market data and Alpaca news.
  * SEC EDGAR, which needs `SEC_USER_AGENT`.
  * Primary LLM, and optionally a secondary LLM.
  * Gmail (OAuth).
  * Firecrawl, optional.
* **Live checks:** the generic web extractor (trafilatura) reports healthy. `verify_connections` correctly exits 1.
* **Failed connection tests:** none attempted with credentials, so none failed.

**Required genuine keys:**

* Alpaca paper key and secret.
* SEC user agent.
* Primary LLM provider, key and model.
* Gmail client ID, client secret and refresh token, plus the mailbox address.
* `APP_SECRET_KEY` and `POSTGRES_PASSWORD`. Dashboard passwords are no longer needed: the dashboards have no login page.

**Required permissions:**

* An Alpaca **paper** account reset to $100,000.
* Gmail scopes `gmail.readonly` and `gmail.send`.
* SPF, DKIM and DMARC that pass for the authorised sender's domain.
* An LLM key with quota of about 200 calls per day.

Exact variable names and how to verify each one are in [CREDENTIALS_CHECKLIST.md](CREDENTIALS_CHECKLIST.md).

## E. Deployment

| Service | Status |
|---|---|
| Frontend | Docker image defined (multi-stage, non-root, standalone). The production build succeeds locally. **Not deployed.** |
| Backend API | Image defined (non-root, `HEALTHCHECK` on `/api/health`). Runs locally under uvicorn. **Not deployed.** |
| Workers (2 replicas) | Defined in the compose file. Tested in-process and through the end-to-end harness. **Not deployed.** |
| Scheduler | Defined in the compose file. Tested through the end-to-end harness. **Not deployed.** |
| Database | PostgreSQL 17 service with a volume and health check. Alembic migration `0001` matches the models, but was checked **on SQLite only**. |
| Health checks | `/api/health` and `/api/ready` (returns 503 when not ready) work locally. The compose health checks have **not run**, because Docker is not installed here. |

## F. Design

* **Skills (verified, not assumed):**
  * The simplification brief named Frontend Design, Impeccable, UI UX Pro Max and Web Application Testing. A skill-catalog search found **none of them** installed or installable here. The only near match copies named companies' styles, which the brief forbids.
  * The **dataviz** skill was used. Its palette validator rejected the brand-muted series colours (chroma floor) and passed the reference categorical palette, which is used only on the multi-series learning chart. Every other chart is single-hue.
  * Testing was done directly in the in-app browser, with no testing skill.
* **Simplified UX (13 Dec 2026):**
  * Karthik's 11-item sidebar became 5 top tabs with secondary tabs and three disclosure levels.
  * A 9-section decision drawer was added.
  * Family Allocations moved to Portfolio → Allocations; the executive view is reached through "Viewing as".
  * Old URLs redirect. Nothing was removed and the backend is unchanged.
  * The map of every feature is in `UX_CAPABILITY_MAP.md`.
* **Design system:**
  * Palette: navy #101D2B, deep teal #183A43, ivory #F6F5EF and brass #B49A64, plus muted green and red used only for gain and loss.
  * Type: serif editorial headings and tabular numerals.
  * Motion: 150, 220 or 300 ms (off under reduced motion).
  * No gradients or heavy shadows; teal accent.
  * Badges always show whether data is simulated or from the paper account.
* **Access:** there is no login page (owner's request). The site opens on Karthik's overview, and a "Viewing as" switcher opens Mr Anand's or any family's view. The backend still scopes each view's data, but anyone who can reach the site can open every view, so it must be served only on a private network or behind access control. `OPEN_DASHBOARD_ACCESS=false` turns this off.
* **Stakeholder experiences:**
  * Karthik: Overview · Intelligence · Portfolio · Risk & Controls · System. Any decision, trade or holding opens a drawer that traces it: news, justification, AI analysis, critic, evidence, risk, broker, outcome, learning. A full-page inspector is still available.
  * Families: My Portfolio · Investment Activity, in plain language, scoped in the backend.
  * Mr Anand: Overview · Performance.
* **Accessibility:**
  * Skip link, landmark roles and ARIA labels.
  * Visible focus outlines and `prefers-reduced-motion` support.
  * Colour is never the only signal; text labels accompany it.
  * No automated accessibility audit (for example axe) has been run.
* **Responsive:**
  * Checked at 375 px (mobile emulation): single column, no horizontal overflow.
  * Checked at the desktop pane width.
  * Not tested on physical devices.

## G. Assessment readiness

* **Live system link:** none. Nothing is deployed.
* **GitHub repository:** not created. The project is not under version control; `.gitignore` is ready.
* **Paper-account verification:** not done; it needs Alpaca paper keys.
* **System email address:** the recipient and authorised sender are configured as `squad_1@pg27.mesaschool.co`. The sending mailbox (`EMAIL_ADDRESS`) and its OAuth credentials are **not yet configured**.
* **Outstanding before the pilot opens (Mon 14 Dec, 09:30 ET):**
  1. Supply the mandatory credentials in `.env`.
  2. Run `verify_connections --persist` until it exits 0.
  3. Deploy with `docker compose up -d` on a host with Docker, and confirm `/api/ready` returns 200.
  4. Reset the Alpaca paper account to $100,000.
  5. Send a test instruction from the authorised address and confirm the reply arrives.
  6. Confirm the first daily report arrives by 09:00 ET (19:30 IST) on Monday.
  7. Create the GitHub repository and push.
