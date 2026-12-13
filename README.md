# Anchorline Capital

Autonomous, news-driven financial research and **Alpaca paper-trading** platform for a Coimbatore family
office (14 families; investment head Karthik; owner Mr Anand). $100,000 of simulated capital, paper only.
**There is no live-trading mode, and none can be enabled by configuration, email or AI output.**

Every position must originate from a verified news catalyst, is capped at 10% of the portfolio (9% entry
target), is held for at most 3 trading sessions (entry session = day 1), and is exited automatically. The
system learns which sources and event types were reliable, accepts rule changes only from the authenticated
address `squad_1@pg27.mesaschool.co`, and emails a daily report 30 minutes before the US open — including
quiet days. It never manufactures trades to reach the 20-trade target.

| Document | What it covers |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | components, data flow, synchronisation, verification layers, feedback loops |
| [SECURITY.md](SECURITY.md) | threat model, secrets, auth, email and prompt-injection defences |
| [RUNBOOK.md](RUNBOOK.md) | deployment, operations, holding-period convention, incident response |
| [ACCEPTANCE_TESTS.md](ACCEPTANCE_TESTS.md) | test inventory and latest results |
| [REQUIREMENTS_TRACEABILITY.md](REQUIREMENTS_TRACEABILITY.md) | every requirement → code, tables, tests, status |
| [CREDENTIALS_CHECKLIST.md](CREDENTIALS_CHECKLIST.md) | every credential, purpose, where to set it, how to verify |
| [DELIVERY_REPORT.md](DELIVERY_REPORT.md) | final delivery report (spec §45, sections A–G) |

## Two strictly separated modes

| `RUN_MODE` | Data | Broker | Credentials |
|---|---|---|---|
| `SIMULATION` | fictional world: tickers `SIMNV SIMHX SIMOR SIMQG SIMMR SIMTN`, benchmark `SIMSPY`, `.example` domains | deterministic simulated paper broker | none |
| `PAPER` | genuine providers (Alpaca news/market data, SEC EDGAR, LLMs, Gmail) | Alpaca **paper** API (`paper-api.alpaca.markets` enforced) | required — see checklist |

A database is stamped with its mode on first start; the system refuses to run the other mode against it.
Everything simulated is labelled "SIMULATION — NOT BROKER DATA" in the dashboards and reports.

## Quick start A — explore the simulation locally (no credentials)

Requires Python 3.13 and Node 24.

```bash
cd backend
python -m venv .venv && . .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
pytest -q                                              # full deterministic test suite

# play the scripted pilot week into a database (stop Thursday afternoon so one position is still open)
export RUN_MODE=SIMULATION APP_SECRET_KEY=local-demo-secret-0123456789abcdef \
       DATABASE_URL=sqlite:///./demo.db
python -m anchorline.simulation.demo --until 2026-12-17T18:30
uvicorn anchorline.api.app:get_app --factory --port 8000

cd ../frontend && npm ci && npm run build && npm start   # http://localhost:3000
```

There is no login page: http://localhost:3000 opens straight into Karthik's overview. Use **Viewing as** in the top
bar to switch to Mr Anand's view or any of the 14 family views.

Navigation: Karthik has five tabs (Overview · Intelligence · Portfolio · Risk & Controls · System), each with
secondary tabs. Any decision, trade or holding opens a drawer with its full story, from the news to the learning.
Mr Anand sees Overview · Performance, and families see My Portfolio · Investment Activity. Where every former screen
went is listed in [UX_CAPABILITY_MAP.md](UX_CAPABILITY_MAP.md).

## Quick start B — production stack (paper trading)

```bash
cp .env.example .env              # fill in values (see CREDENTIALS_CHECKLIST.md); never commit .env
docker compose up -d --build      # postgres → migrate → api, worker ×2, scheduler → frontend
docker compose run --rm api python -m anchorline.tools.verify_connections --persist
curl -fsS http://localhost:8000/api/ready
```

The scheduler and workers run independently of any browser session. The dashboard is read-only; the
only write endpoints issue read-only sessions.

> **No login page.** Anyone who can reach the dashboard can open any view, including every family's figures.
> Serve it only on a private network or behind your own access control (VPN, reverse-proxy auth), or set
> `OPEN_DASHBOARD_ACCESS=false` to require the password API instead.

## Repository layout

```
backend/
  anchorline/
    api/            FastAPI app: read-only role-scoped dashboard API
    core/           settings (permanent limits), clock, resilience, SSRF guard, security, provider context
    database/       SQLAlchemy models (50 tables), hash-chained audit log
    domain/         workflow state machine, policy versions
    schemas/        Pydantic contracts exchanged between engines and with AI agents
    providers/      broker/alpaca (broker + market data + news), filings/sec_edgar, llm, scraping, email/gmail, simulation
    engines/        collection, verification, enrichment, intelligence (5 agents + critic), evidence, scoring,
                    risk, execution, exits (monitoring + mandatory exits), learning, email, reporting, reliability
    scheduler/      master scheduler, DB job queue, locks (fencing tokens), market calendar
    workers/        persistent queue workers
    evaluation/     historical replay framework (spec 39)
    simulation/     scripted scenarios and the pilot-week demo runner
    tools/          verify_connections (genuine connection tests)
  migrations/       Alembic (initial schema 0001)
  tests/            unit, failure-scenario (36), API, concurrency, AI evaluation, replay, full-week E2E
frontend/           Next.js 15 dashboards (Karthik 5 destinations + decision drawer/inspector; executive 2; family 2)
docker-compose.yml  .env.example
```
