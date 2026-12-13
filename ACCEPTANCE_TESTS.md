# Acceptance tests

Run: `cd backend && pytest -q` (Python 3.13; no network; no credentials; each test gets an isolated SQLite
database and a fresh simulated world).

**Latest full run — 13 Dec 2026: 118 passed, 0 failed, 0 skipped** (173 s). One warning, from a third-party
library (Starlette test client: `anyio.abc.BlockingPortal` deprecation), unrelated to this code.

| Suite | File | Tests | Result |
|---|---|---|---|
| Unit (policy, parser, auth, SSRF, resilience, state machine, rubric, learning bounds, grounding, redaction) | `test_unit.py` | 47 | 47 passed |
| Mandatory failure scenarios (spec §38: 36 scenarios + 02b, #15 parametrised ×2) | `test_failure_scenarios.py` | 38 | 38 passed |
| API & authorisation (incl. password-free view sessions) | `test_api.py` | 10 | 10 passed |
| Concurrency | `test_concurrency.py` | 4 | 4 passed |
| AI evaluation | `test_ai_eval.py` | 7 | 7 passed |
| AI budget fail-safe | `test_budget.py` | 3 | 3 passed |
| Historical replay guards (spec §39) | `test_replay.py` | 8 | 8 passed |
| Full pilot week end-to-end (real scheduler + DB queue + worker, Mon 14 – Fri 18 Dec, simulated) | `test_e2e_pilot.py` | 1 | passed |

## Failure scenarios (spec §38)

| # | Scenario | Test | Result |
|---|---|---|---|
| 1 | Scraper returns empty page | `test_01_scraper_returns_empty_webpage_rejects_article` | pass |
| 2 | Invalid / future timestamp | `test_02_*`, `test_02b_*` | pass |
| 3 | Same event in 10 publications | `test_03_*` (one event) | pass |
| 4 | AI invents a ticker | `test_04_*` | pass |
| 5 | AI invents a URL | `test_05_*` | pass |
| 6 | Sources materially disagree | `test_06_*` (blocked) | pass |
| 7 | Stale market price | `test_07_*` | pass |
| 8 | Market-data provider failure | `test_08_*` (safe mode + incident) | pass |
| 9 | LLM failure | `test_09_*` (analysis incomplete, no entry) | pass |
| 10 | Critic rejection | `test_10_*` (revise ≤ 2, then reject) | pass |
| 11 | Missing evidence record | `test_11_*` | pass |
| 12 | Exposure > 10% | `test_12_*` | pass |
| 13 | Cash would go non-positive | `test_13_*` | pass |
| 14 | Two orders, same capital | `test_14_*` | pass |
| 15 | Submission timeout (after/before broker accept) | `test_15_*[after_accept]`, `[before_accept]` | pass |
| 16 | Partial fill | `test_16_*` | pass |
| 17 | Duplicate fill event | `test_17_*` | pass |
| 18 | Rejected order | `test_18_*` (reservation released) | pass |
| 19 | Worker crash after submission | `test_19_*` (recovered by client order id) | pass |
| 20 | Holding deadline | `test_20_*` (exit prioritised) | pass |
| 21 | AI down during mandatory exit | `test_21_*` | pass |
| 22 | Unauthorised email | `test_22_*` | pass |
| 23 | Authorised exposure reduction | `test_23_*` (applied + remediation) | pass |
| 24 | Email requests live trading | `test_24_*` | pass |
| 25 | Policy change during validation | `test_25_*` (stale approval invalidated) | pass |
| 26 | Duplicate email | `test_26_*` | pass |
| 27 | Learning job runs twice | `test_27_*` (applied once) | pass |
| 28 | One losing trade | `test_28_*` (bounded source change) | pass |
| 29 | Report send retry | `test_29_*` (no double send) | pass |
| 30 | Quiet day | `test_30_*` (report still sent) | pass |
| 31 | Frontend offline | `test_31_*` (backend continues) | pass |
| 32 | Restart | `test_32_*` (persistent state recovered) | pass |
| 33 | Family accesses another family | `test_33_*` (403) | pass |
| 34 | Missing credentials | `test_34_*` (AWAITING_CREDENTIALS, system continues) | pass |
| 35 | Fewer than 20 trades | `test_35_*` (reported accurately, nothing forced) | pass |
| 36 | Market halt blocks exit | `test_36_*` (incident + exposure recorded) | pass |

## End-to-end pilot week (simulated) — what it asserts

Driven only by `tick` → job queue → `drain` → `watchdog` every 15 min in market hours and hourly otherwise:
3–6 completed genuine trades (observed: SIMNV, SIMHX, SIMQG), none in the negative-guidance (SIMMR) or
thin-liquidity (SIMTN) names; SIMOR stays at score 84 (monitor band) and is correctly not traded; holding 1–3
sessions; ≥ 2 evidence rows per trade; every position closed by Friday and the broker flat; maximum exposure
≤ 10.5% (10% limit plus intraday price drift); cash > 0 at every step; broker orders match local orders; the
authorised 8% email applied; the intruder email rejected; ≥ 4 daily reports, all SENT, no duplicate sends;
audit chain valid; no DEAD jobs; no open HIGH/CRITICAL incidents.

## Verified outside pytest

| Check | How | Result |
|---|---|---|
| Frontend type safety | `npx tsc --noEmit` | pass |
| Frontend production build | `next build` | pass (18 routes) |
| Simplified UX: every destination reachable | Browser sweep at 1366 and 375 px: all 5 Karthik destinations and their 9 secondary tabs, executive ×2, family ×2, every "More" section, all 6 decision drawers (9 sections each), report drawer, 5 legacy redirects, full-page inspector | pass. No `NaN`, `undefined`, `[object Object]` or raw JSON, and no horizontal overflow. Fixed during the sweep: a risk-check detail object rendered as text; drawer focus stolen on data refresh; Intelligence not highlighted on the inspector page; tab bar clipped on phones |
| Drawer accessibility | Real click → Tab stays inside → Esc closes → focus returns to the opening row | pass |
| Every dashboard screen renders real backend data | demo DB + API + `next start`, browser pane | pass; fixed during review: chart tick precision, exposure-after units in the decision inspector, executive incident wording |
| No login page | `/` opens Karthik's overview with no password; `/login` → 404; "Viewing as" switches to executive and each family; direct links open the matching view; family token still gets 403 on other families and head data | pass |
| Responsive | 375 px mobile emulation: single column, no horizontal overflow | pass |
| Migration matches models | `alembic upgrade head` + `alembic check` on SQLite | pass (no drift) |
| `.env.example` parses; production refuses weak secret; live Alpaca URL refused | Settings loaded from the file | pass |
| Connection tester without credentials | `verify_connections` in PAPER mode | correctly reports AWAITING_CREDENTIALS, exit 1 |

## Not yet verified (requires credentials or infrastructure)

* Genuine connections to Alpaca paper, SEC EDGAR, the LLM providers and Gmail.
* Docker image builds and `docker compose up` health checks (Docker is not installed on the build machine).
* Migration on PostgreSQL (tested on SQLite).
* Automated frontend tests (none; verified manually as above).
