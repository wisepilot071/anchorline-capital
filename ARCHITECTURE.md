# Architecture

A modular monolith with separately executable processes that share one PostgreSQL database:

```
                 ┌──────────── Next.js dashboards (read-only; same-origin /api proxy) ────────────┐
                 │  Karthik: 5 tabs + decision drawer · Family (1/14 scoped) · Executive (2 pg)  │
                 └────────────────────────────────────┬───────────────────────────────────────────┘
                                                      │ HTTPS, bearer token
┌──────────────┐  enqueue   ┌───────────────────────┐ │ ┌─────────────────┐
│  scheduler   │──────────▶ │  PostgreSQL           │◀┴─│  API (FastAPI)  │
│ leader lock  │ idempotent │  50 tables: domain,   │   └─────────────────┘
│ cadence,     │  job keys  │  job queue, locks,    │
│ daily report │            │  audit chain, outbox  │
│ watchdog     │            └──────────┬────────────┘
└──────────────┘                       │ claim (atomic conditional UPDATE, lease)
                            ┌──────────▼────────────┐      ┌──────────────────────────────┐
                            │  workers (N ≥ 1)      │─────▶│ provider adapters            │
                            │  run one stage / job  │      │ Alpaca paper · SEC EDGAR ·   │
                            └───────────────────────┘      │ LLM ×2 · extraction · Gmail  │
                                                           └──────────────────────────────┘
```

No Redis and no message broker: the job queue, leases, locks and outbox live in PostgreSQL, which keeps every
state transition and the job that caused it in one transactionally consistent store.

## Processes

| Process | Entry point | Responsibility |
|---|---|---|
| API | `uvicorn anchorline.api.app:get_app --factory` | auth, role-scoped read endpoints, health/readiness |
| Scheduler | `python -m anchorline.scheduler.master` | holds the leader lock (fencing token), enqueues stage jobs on cadence with time-bucket idempotency keys, schedules the daily report at next open − 30 min, watchdog (expired leases, stale workers, late report) |
| Worker | `python -m anchorline.workers.worker` | claims jobs by priority (`critical` > `execution` > `email` > `system` > `research` > `reporting` > `learning`), runs one stage, heartbeats |
| Migrate | `alembic upgrade head && python -m anchorline.bootstrap` | schema, roles, users, 14 families, source registry, policy v1 |

## Stage pipeline and cadence (minutes, market open / closed)

| Stage | Open | Closed | Engine |
|---|---|---|---|
| exits, fills | 1 | 15 | `engines/exits`, `engines/execution` |
| reconcile (+ portfolio snapshot) | 5 | 30 | `engines/execution`, `engines/exits` |
| email | 2 | 2 | `engines/email` |
| entries | 1 | — | `engines/risk` → `engines/execution` |
| collect, verify | 5 | 15 | `engines/collection`, `engines/verification` |
| enrich, analyze | 5 | 30 | `engines/enrichment`, `engines/intelligence` (+ critic, evidence, scoring) |
| health | 5 | 10 | `engines/reliability` |
| learning | 15 | 60 | `engines/learning` |
| thesis review | 30 | — | `engines/exits` (position monitoring) |
| calendar | 720 | 720 | `scheduler/calendar` |
| daily report | once per trading day at open − 30 min | | `engines/reporting` |

Every stage is isolated (`run_stage`): a failure rolls back, raises a deduplicated incident and is retried with
back-off; after the maximum attempts a job goes `DEAD` and raises a HIGH incident. Exits always run first.

## Execution flow (one catalyst)

1. **Collection**: provider news → SSRF-guarded fetch → extraction (trafilatura, Firecrawl fallback) → normalisation, content hash, duplicate detection. Articles are untrusted data.
2. **Verification**: timestamp validity (missing/future rejected), freshness ≤ 48 h, ticker validity, source allow-list, independence by **ownership group**, syndication detection, contradiction detection. One `FinancialEvent` per fingerprint (10 copies → 1 event). Needs ≥ 2 independent groups or primary evidence.
3. **Enrichment**: ticker mapping, quote (≤ 60 s old), history, SEC XBRL fundamentals, benchmark/sector context, liquidity (ADV, spread ≤ 50 bps). Missing data is recorded, never invented.
4. **Intelligence**: Research, Financial, Market, AI-Risk analysts → Decision agent. Strict JSON schemas; outputs may cite only known evidence IDs and URLs; invented tickers, URLs or evidence reject the candidate. Primary-provider failure falls back to the secondary; both invalid fails closed.
5. **Independent critic** (secondary provider where configured): PASS / REVISE / REJECT, at most 2 revision cycles.
6. **Final evidence validation**: every cited evidence record still exists and is valid.
7. **Scoring**: deterministic rubric (weights: significance .20; reliability, evidence, market context .15; freshness, risk/reward, liquidity .10; history .05). Missing mandatory data scores 0. ≥ 70 eligible for risk review, 55–69.99 monitor, < 55 reject. The paper agent also sees the last seven completed sessions. A breakout requires two completed one-minute closes above their high with average volume at least 1.5 times the prior five minutes. This is advisory and adds no automatic score bonus.
8. **Risk (three layers)**: pre-trade, pre-submission and post-fill validation — 23 deterministic checks incl. paper-only, verified catalyst, active policy, restrictions, session eligibility, holding period and exit before pilot end, safe mode, one position per ticker, broker reconciled, exposure ≤ policy limit (≤ 10%), cash stays positive above reserve, liquidity share, quote freshness, spread. Approval expires (120 s) and is invalidated by any policy change. Capital is reserved atomically.
9. **Execution**: `client_order_id = "al-" + sha256(intent)[:28]`; `SUBMITTING` is committed before the broker call; ambiguous outcomes are reconciled by client order id before any retry. Fills are deduplicated; lots are FIFO; partial fills record actual quantities.
10. **Monitoring & exits**: thesis review; mandatory exit `EXIT_BUFFER_MINUTES` (30) before the close of the final permitted session — `min(policy max, decision's proposed period)` sessions with the entry session as day 1; authorised closure requests; market-halt incidents. AI failure never blocks a mandatory exit.
11. **Outcome evaluation → learning → audit/report** (below).

The full lifecycle is a persisted state machine (`domain/states.py`); illegal transitions raise, and each transition is written to `workflow_transitions` and the hash-chained `audit_events`.

## Synchronisation and consistency

* **Single source of truth**: PostgreSQL. Dashboards read only backend records; nothing is computed in the browser except formatting.
* **Idempotency everywhere**: job keys `{mode}:{stage}:{bucket}`, daily report `daily:{env}:{date}`, email confirmations `confirm:{email_id}`, learning applications unique per (evaluation, loop, target), completed trade unique per position, fills unique per broker fill id.
* **Concurrency**: atomic job claiming with leases; DB locks with monotonically increasing fencing tokens; capital reservations prevent two orders using the same cash.
* **Policy versions**: every change creates a new immutable version; approvals carry the version they were checked against and are invalidated when it changes; positions record `current_policy_version`; `synchronize` cancels conflicting open entries and runs a mandatory exit scan.
* **Transactional outbox** for outbound side effects; **broker reconciliation** compares local and broker positions/orders every cycle.
* **Clock**: one `utcnow()`; in simulation it is routed to the simulated clock, in paper mode it is the real clock. Display times are IST (family office) and ET (market), always labelled.
* **Freshness**: `/api/sync` reports snapshot age; dashboards poll (10–30 s), pause when hidden, and show "Stale" or "Backend unreachable" rather than silently showing old data.

**AI cost cap.** `run_llm_task` refuses every call once known spend for the New York day reaches `DAILY_AI_BUDGET_USD`; the `verify` and `analyze` stages pause rather than reject, so work resumes when budget is available. Exits, risk, reconciliation, email (deterministic parser) and reports (template narrative) need no AI.

## Verification layers (summary)

source allow-list & SSRF guard → extraction quality → timestamp/freshness → independence/syndication → contradiction → ticker validation → market-data freshness → schema-validated AI output → evidence-citation check → independent critic → final evidence validation → deterministic score → three-layer deterministic risk → broker paper-host check → reconciliation → post-fill validation → audit chain.

## Four feedback loops (`engines/learning`)

1. **Sources**: factual reliability and signal usefulness, Bayesian-shrunk (prior strength 10), max ±2 points per dimension per trade, weighted by each source's evidence share, syndicated copies excluded.
2. **Decisions**: `DecisionLearningCase` records retrievable only after the outcome was known (`available_from = exit time`) — no look-ahead.
3. **Event types**: average and benchmark-relative return shrunk with a 5-observation prior.
4. **Execution**: slippage statistics adjust the limit-price buffer only within 0.2%–1.0% and only after ≥ 5 samples.

Every update is validated first, applied exactly once, audited, and can never touch protected fields (risk limits, paper-only, verification requirements).

## Email command engine

Exact sender match **and** SPF/DKIM/DMARC pass **and** aligned domains → rule parser and LLM classification must agree (disagreement = ambiguous → clarification) → strict command schema → conflict check → policy delta clamped by permanent limits → new policy version → synchronisation → confirmation reply. Unauthorised senders are recorded and ignored (no reply); spoofed authorised senders raise a HIGH incident; suspicious content (live trading, secrets, disabling controls, shell/SQL, transfers) is rejected. No code, SQL or shell is ever generated from email.

## Deviations from the suggested repository layout (spec §7)

| Suggested | Actual | Reason |
|---|---|---|
| `engines/critic`, `engines/monitoring` | critic in `engines/intelligence/orchestrator.py`; monitoring in `engines/exits/exit_engine.py` | tightly coupled to the agent loop / exit decisions; one module each keeps the state machine in one place |
| `providers/news`, `providers/market_data` | `providers/broker/alpaca.py` (`AlpacaNews`, `AlpacaMarketData`) | all three use the same Alpaca credentials and client |
| `repositories/` | SQLAlchemy sessions used directly by engines | no second persistence backend; an extra layer would be a placeholder |
| `backend/configuration` | `backend/anchorline/core/config.py` | single validated settings object |
| `frontend/dashboards`, `charts`, `services`, `hooks` | `frontend/app/*`, `components/charts.tsx`, `lib/api.ts`, `lib/usePoll.ts` | Next.js App Router conventions |
| `infrastructure/` | `docker-compose.yml`, `backend/Dockerfile`, `frontend/Dockerfile` at the documented paths | |
