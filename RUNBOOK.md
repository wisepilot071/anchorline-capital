# Runbook

All times: the system runs in UTC; the market runs in ET (New York); the family office reads IST.
Pilot: **Mon 14 – Fri 18 Dec 2026**. US regular session 09:30–16:00 ET = 20:00–02:30 IST.

## Holding-period convention (read this first)

* The **entry session counts as day 1**. With the maximum of 3 sessions, a position bought on Monday must be
  fully exited by Wednesday's close.
* The deadline is `min(policy max_holding_sessions, the decision's proposed holding period)` sessions.
* Exits begin `EXIT_BUFFER_MINUTES` (30) before the close of the final session (15:30 ET on a normal day,
  earlier on half days — the calendar comes from the broker).
* A mandatory exit is a market order at the highest priority; it does not depend on AI, news or quotes.
* Entries are refused if the deadline would fall after `PILOT_END_DATE`, so nothing is left open after Friday.

## Deploy

```bash
cp .env.example .env                       # fill in; see CREDENTIALS_CHECKLIST.md
docker compose up -d --build
docker compose ps                          # migrate: exited (0); api: healthy; worker ×2, scheduler, frontend: running
docker compose run --rm api python -m anchorline.tools.verify_connections --persist   # exit 0 = all mandatory verified
curl -fsS http://localhost:8000/api/health  # liveness
curl -fsS http://localhost:8000/api/ready   # readiness: DB reachable, environment, worker count
```

Database migrations: `docker compose run --rm migrate` (runs `alembic upgrade head && python -m anchorline.bootstrap`; both idempotent).
New migration after a model change: `alembic revision --autogenerate -m "<what>"` then review the file.

Startup commands (outside compose):

| Role | Command |
|---|---|
| API | `uvicorn anchorline.api.app:get_app --factory --host 0.0.0.0 --port 8000 --proxy-headers` |
| Worker | `python -m anchorline.workers.worker [--queues critical,execution,...] [--poll 2]` |
| Scheduler | `python -m anchorline.scheduler.master [--interval 20]` |

Run exactly one scheduler (a second one stands by on the leader lock) and at least one worker (two recommended).

## Pre-pilot checklist (by Sun 13 Dec, IST evening)

1. `verify_connections` exits 0 (Alpaca paper, market data, news, SEC EDGAR, primary LLM, Gmail verified).
2. Alpaca paper account equity reset to $100,000 and no open positions/orders.
3. Send a test instruction from `squad_1@pg27.mesaschool.co`, e.g. "Please send a portfolio report" → a report
   arrives at the same address within ~5 minutes, and the Email Command Centre shows it as `APPLIED`.
4. System Health: audit chain VERIFIED, workers heartbeating, no DEAD jobs, no open HIGH incidents.
5. Daily report for Mon 14 Dec is scheduled for 09:00 ET (19:30 IST).

## Daily operation (no manual intervention required)

| ET | IST | What happens |
|---|---|---|
| 09:00 | 19:30 | Daily report emailed (also on quiet days); late-report incident at 09:20 if not sent |
| 09:30–16:00 | 20:00–02:30 | collect/verify every 5 min, analyse, enter eligible opportunities, monitor, exits every minute |
| 15:30 | 02:00 | Mandatory exits for positions on their final session |
| after close | | reconciliation, outcome evaluation, learning updates |

Karthik changes rules only by email (e.g. "Set maximum exposure per stock to 8%", "Restrict ticker XYZ",
"Disable new positions", "Close position XYZ"). Changes apply automatically and a confirmation is emailed back.

## Incidents

| Symptom (dashboard / email) | Meaning | Action |
|---|---|---|
| Safe mode — new entries paused (`market_data_unavailable`) | benchmark quote failed | clears automatically on the next fresh quote; check Alpaca status / data feed |
| Provider `AWAITING_CREDENTIALS` | credential missing | set it in `.env`, `docker compose up -d`, re-run `verify_connections` |
| Circuit OPEN for a provider | repeated failures | wait for cool-down; check provider status and `last_error_class` |
| `worker_stale:*` HIGH | worker heartbeat > 120 s | `docker compose restart worker`; leases expire and jobs are re-claimed automatically |
| `job_dead:*` HIGH | a stage failed all retries | read `last_error` in System Health → Recent jobs; fix, the next cycle re-enqueues |
| `email_spoof_*` HIGH | mail claimed the authorised address but failed SPF/DKIM/DMARC | nothing was changed; check the domain's mail settings |
| Market halt preventing exit | exit could not execute | incident records exposure; exit retries every minute until it fills |
| `daily_report_late` | report not sent 10 min before open | check Gmail credentials; it retries automatically without duplicate sends |
| `ai_budget_exhausted:<date>` MEDIUM | `DAILY_AI_BUDGET_USD` reached | verification and analysis pause (news waits, nothing rejected); exits, risk, emails (deterministic parser) and the report (template) continue; resolves itself when budget is available — raise the cap in `.env` if needed |
| Reconciliation mismatch | local and broker state differ | entries blocked for that ticker until reconciled; broker is the source of truth for fills |

Emergency stop of new entries: email "Disable new positions" from the authorised address (exits continue).
Full stop: `docker compose stop worker scheduler` (open positions remain at the broker — close them in the
Alpaca paper dashboard if the system will not be restarted before their deadline).

## Backup and recovery

* `docker compose exec postgres pg_dump -U anchorline anchorline > backup.sql` daily.
* All state is in PostgreSQL; restart any process at any time — jobs with expired leases are re-claimed,
  submitted orders are reconciled by `client_order_id`, nothing is double-counted.

## Simulation (no credentials)

```bash
RUN_MODE=SIMULATION DATABASE_URL=sqlite:///./demo.db python -m anchorline.simulation.demo [--until 2026-12-17T18:30]
```
Use a separate database from paper trading; the system refuses to mix them.
