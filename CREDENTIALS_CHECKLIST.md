# Credential checklist (spec §41)

No secret values appear in this document. Set every value in `.env` on the server (never in the frontend,
never in git). After setting them, run the genuine connection test:

```bash
docker compose run --rm api python -m anchorline.tools.verify_connections --persist
```

It performs read-only calls (account, quote, news, SEC ticker map, a minimal model call, Gmail profile),
prints only status and missing variable **names**, and exits 0 only when every mandatory provider is verified.
Results also appear on **System Health → Providers** (`Verified connection = yes`).

**Current status (13 Dec 2026): no credentials supplied → every external provider reports
`AWAITING_CREDENTIALS`; `verify_connections` exits 1.** Genuine paper operation is blocked until the
mandatory rows below are verified. The deterministic simulation runs without any credentials.

| # | Provider | Exact variable(s) | Purpose | Mandatory? | Where | How to verify | Blocks genuine operation if missing? |
|---|---|---|---|---|---|---|---|
| 1 | Alpaca **paper** trading | `ALPACA_PAPER_API_KEY`, `ALPACA_PAPER_API_SECRET` (`ALPACA_PAPER_BASE_URL` stays `https://paper-api.alpaca.markets`) | order submission, positions, fills, account, market calendar | Mandatory | `.env` | provider `alpaca_paper_broker` verified (GET account) | **Yes** — no entries, exits or reconciliation |
| 2 | Alpaca market data | same keys; `ALPACA_MARKET_DATA_FEED` (`iex` free / `sip` paid) | quotes, bars, benchmark, liquidity | Mandatory | `.env` | `alpaca_market_data` verified (latest SPY quote) | **Yes** — safe mode blocks new entries |
| 3 | Alpaca news | same keys | primary news feed with symbol tags | Mandatory | `.env` | `alpaca_news` verified | **Yes** — no catalysts |
| 4 | SEC EDGAR | `SEC_USER_AGENT` = "Organisation contact-email" (SEC policy; not a secret) | filings (primary evidence), ticker map, XBRL fundamentals | Mandatory | `.env` | `sec_edgar` verified (ticker map contains AAPL) | **Yes** — ticker validation and primary evidence degrade |
| 5 | Primary LLM | `PRIMARY_LLM_PROVIDER` (`anthropic` or `openai_compatible`), `PRIMARY_LLM_API_KEY`, `PRIMARY_LLM_MODEL`, (`PRIMARY_LLM_BASE_URL` for compatible APIs) | five analyst agents, email classification, report narrative | Mandatory | `.env` | `primary_llm` verified (minimal schema call) | **Yes** — analysis fails closed, no new entries (exits unaffected) |
| 6 | Secondary LLM (independent critic) | `SECONDARY_LLM_PROVIDER`, `SECONDARY_LLM_API_KEY`, `SECONDARY_LLM_MODEL`, `SECONDARY_LLM_BASE_URL` | independent critic and fallback | Optional (strongly recommended) | `.env` | `secondary_llm` verified | No — critic runs on the primary and is labelled "same provider" |
| 7 | Gmail API (OAuth2) | `EMAIL_ADDRESS`, `EMAIL_CLIENT_ID`, `EMAIL_CLIENT_SECRET`, `EMAIL_REFRESH_TOKEN`; Google Cloud project with Gmail API enabled; scopes `gmail.readonly` and `gmail.send` (no modify or delete scope is needed) | read authorised instructions; send daily reports and confirmations | Mandatory | `.env` | `gmail` verified (GET profile); then send a test instruction and receive the reply | **Yes** — no reports, no email commands |
| 8 | Firecrawl | `FIRECRAWL_API_KEY` | fallback article extraction when trafilatura fails | Optional | `.env` | `firecrawl` has no free probe endpoint, so it shows verified only after its first successful extraction (or test it with one call from the Firecrawl dashboard) | No |
| 9 | Application secret | `APP_SECRET_KEY` (random, ≥ 32 chars) | signs dashboard sessions | Mandatory | `.env` | API refuses to start in production without it | **Yes** |
| 10 | Database | `POSTGRES_PASSWORD` (compose builds `DATABASE_URL`) | persistence | Mandatory | `.env` | `docker compose ps` → postgres healthy; `/api/ready` 200 | **Yes** |
| 11 | Dashboard access | `OPEN_DASHBOARD_ACCESS` (default `true`: no login page); optional `INVESTMENT_HEAD_PASSWORD`, `EXECUTIVE_PASSWORD`, `FAMILY_VIEWER_PASSWORD` for the API login | dashboard views | Optional | `.env` | open http://<host>:3000 | No |
| 12 | Sentry | `SENTRY_DSN` | error monitoring | Optional | `.env` | — | No |

Required account permissions:

* **Alpaca**: a *paper* account (paper keys are generated on the paper dashboard and are distinct from live keys);
  equity reset to $100,000 before Mon 14 Dec. Live keys will not work: the adapter refuses any non-paper host.
* **Gmail**: the mailbox in `EMAIL_ADDRESS` must be able to receive mail from `squad_1@pg27.mesaschool.co`, and
  that domain must publish SPF/DKIM/DMARC that pass (otherwise instructions are safely rejected).
* **LLM**: an API key with access to the chosen model and enough quota for ~200 calls/day (budget cap `DAILY_AI_BUDGET_USD`).

Not needed (deliberately unused, so no placeholders in `.env.example`): `REDIS_URL` (queue is in PostgreSQL),
`EMBEDDING_*` (no vector retrieval), `NEWS_API_KEY` (Alpaca news), `FUNDAMENTALS_API_KEY` (SEC XBRL).
