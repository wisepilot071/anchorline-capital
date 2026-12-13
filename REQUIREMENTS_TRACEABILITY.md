# Requirements traceability (spec §42)

Statuses: `IMPLEMENTED_AND_TESTED` · `IMPLEMENTED_AWAITING_CREDENTIALS` (logic tested end-to-end against the
deterministic simulation; the genuine provider adapter exists but no connection has been verified because no
credentials were supplied) · `IMPLEMENTED_TEST_FAILED` · `PARTIALLY_IMPLEMENTED` · `NOT_IMPLEMENTED`.

Paths: backend files under `backend/anchorline/`, tests under `backend/tests/`. "FS-nn" = `test_failure_scenarios.py::test_nn_*`.
Latest full run: see [ACCEPTANCE_TESTS.md](ACCEPTANCE_TESTS.md).

## A. Permanent requirements (spec §3)

| ID | Requirement | Component | Source files | Database entities | Tests | Status | Remaining dependency |
|---|---|---|---|---|---|---|---|
| P-01 | $100,000 starting capital | permanent constants; snapshots | `core/config.py` (`PERMANENT`), `engines/exits/exit_engine.py` | portfolio_snapshots | E2E week; `test_family_allocations_sum_exactly` | IMPLEMENTED_AND_TESTED | Alpaca paper account must be reset to $100k (operator) |
| P-02 | Alpaca paper only; no live toggle; nothing can enable live | settings validator, broker host check, risk check, email rejection | `core/config.py`, `providers/broker/alpaca.py`, `engines/risk/engine.py`, `engines/email/parser.py` | policy_versions (`paper_trading_only` protected) | FS-24, `test_permanent_constraints_cannot_be_loosened`, settings test (live URL rejected) | IMPLEMENTED_AND_TESTED | — |
| P-03 | Pilot 14–18 Dec 2026 | pilot window checks | `engines/risk/engine.py` (`within_pilot_window`, `exit_completable_in_pilot`) | risk_checks | E2E week (all closed by Friday) | IMPLEMENTED_AND_TESTED | — |
| P-04 | No manual intervention | scheduler + workers + watchdog | `scheduler/master.py`, `workers/worker.py`, `scheduler/queue.py` | scheduled_jobs, worker_heartbeats, task_locks | E2E week driven only by scheduler/worker; FS-31, FS-32 | IMPLEMENTED_AND_TESTED | deployment on a host with Docker |
| P-05 | Every position from a verifiable news event | verification + evidence validation + risk `verified_news_catalyst` | `engines/verification/verifier.py`, `engines/evidence/validator.py`, `engines/risk/engine.py` | financial_events, event_evidence, positions.entry_event_id | FS-01..06, FS-11, AI-eval, E2E (≥ 2 evidence rows per trade) | IMPLEMENTED_AND_TESTED | genuine news source (awaiting credentials) |
| P-06 | Max 3 trading sessions (entry = day 1) | holding deadline, mandatory exits | `scheduler/calendar.py`, `engines/execution/executor.py` (`planned_holding_sessions`), `engines/exits/exit_engine.py` | positions.mandatory_exit_session, exit_deadline_at | FS-20, FS-21, E2E (1–3 sessions) | IMPLEMENTED_AND_TESTED | — |
| P-07 | Max 10% per stock (9% entry target) | risk exposure check, policy clamps | `engines/risk/engine.py`, `domain/policy.py` | risk_checks, capital_reservations | FS-12, FS-14, `test_parallel_entry_approvals_never_overcommit_capital`, E2E (max exposure ≤ 10.5% incl. price drift) | IMPLEMENTED_AND_TESTED | — |
| P-08 | Cash must stay positive | risk `cash_remains_positive`, reservations | `engines/risk/engine.py` | capital_reservations | FS-13, FS-14, E2E (cash > 0 every step) | IMPLEMENTED_AND_TESTED | — |
| P-09 | Target ≥ 20 genuine completed trades | trade stats + reporting of progress | `engines/reporting/metrics.py`, `engines/reporting/report.py` | completed_trades | FS-35 | IMPLEMENTED_AND_TESTED | actual count depends on genuine catalysts during the pilot |
| P-10 | Never manufacture trades | score threshold, no quota logic anywhere | `engines/scoring/scorer.py`, `engines/pipeline.py` | opportunity_scores | FS-35, AI-eval (blog, negative, thin-liquidity not traded) | IMPLEMENTED_AND_TESTED | — |
| P-11 | Written, verifiable reason per trade | decision rationale + decision inspector | `engines/intelligence/orchestrator.py`, `api/app.py` (`/api/head/decision/{id}`) | decision_proposals, agent_analyses | `test_decision_inspector_full_trace` | IMPLEMENTED_AND_TESTED | genuine LLM (awaiting credentials) |
| P-12 | Link to originating news | evidence URLs in decisions, reports, dashboard | `engines/evidence/validator.py`, `engines/reporting/report.py` | event_evidence, news_articles | FS-05, FS-11, `test_report_narrative_grounding` | IMPLEMENTED_AND_TESTED | — |
| P-13 | Sources leading to wrong decisions lose influence | source feedback loop | `engines/learning/learning.py` | news_sources, source_learning_updates | FS-27, FS-28, `test_bounded_update_never_exceeds_two_points` | IMPLEMENTED_AND_TESTED | — |
| P-14 | Authorised email changes applied automatically | email command engine + policy sync | `engines/email/engine.py`, `engines/email/parser.py`, `domain/policy.py` | email_messages, email_commands, policy_changes, policy_versions | FS-22..26, parser tests, E2E (8% email applied) | IMPLEMENTED_AWAITING_CREDENTIALS | Gmail OAuth credentials |
| P-15 | Daily report before every open, incl. quiet days | reporting engine, scheduler | `engines/reporting/report.py`, `scheduler/master.py` | email_reports | FS-29, FS-30, E2E (≥ 4 reports, all SENT, no duplicates) | IMPLEMENTED_AWAITING_CREDENTIALS | Gmail OAuth credentials |
| P-16 | Karthik, family and Mr Anand dashboards | Next.js frontend + role-scoped API | `frontend/app/**`, `api/app.py` | users, roles, families, family_allocations | `test_role_matrix`, `test_open_view_sessions_keep_role_and_family_scoping`, FS-33, browser verification | IMPLEMENTED_AND_TESTED | no login page by owner's request: any visitor can open any view, so serve on a private network; no automated UI test suite |
| P-17 | Recipient and authorised sender `squad_1@pg27.mesaschool.co` | settings + sender authentication | `core/config.py`, `engines/email/engine.py` | — | `test_sender_authentication_requires_exact_address_and_alignment`, FS-22 | IMPLEMENTED_AWAITING_CREDENTIALS | Gmail credentials; SPF/DKIM/DMARC of sender domain must pass |

## B. Engines and components (spec §8–§29)

| ID | Requirement | Component | Source files | Database entities | Tests | Status | Remaining dependency |
|---|---|---|---|---|---|---|---|
| C-08 | Global data & synchronisation contract | Pydantic contracts, idempotency keys, outbox, policy versions | `schemas/contracts.py`, `database/models.py`, `domain/policy.py` | outbox_events, policy_versions | FS-25, FS-26, FS-27 | IMPLEMENTED_AND_TESTED | — |
| C-09 | Master scheduler & orchestration | cadence, leader lock, DB job queue, watchdog | `scheduler/master.py`, `scheduler/queue.py`, `scheduler/locks.py`, `workers/worker.py` | scheduled_jobs, task_locks, worker_heartbeats | concurrency tests (4), FS-19, FS-32, E2E | IMPLEMENTED_AND_TESTED | — |
| C-10 | Multi-source news collection | collector, extractors, SSRF guard | `engines/collection/collector.py`, `providers/broker/alpaca.py` (`AlpacaNews`), `providers/scraping/extractors.py`, `providers/filings/sec_edgar.py`, `core/ssrf.py` | news_articles, news_sources | FS-01, FS-03, `test_ssrf_*` | IMPLEMENTED_AWAITING_CREDENTIALS | Alpaca keys, SEC user agent |
| C-11 | News verification | timestamps, freshness, independence, syndication, contradictions | `engines/verification/verifier.py` | financial_events, event_evidence | FS-02, FS-02b, FS-03, FS-06, AI-eval blog test | IMPLEMENTED_AND_TESTED | — |
| C-12 | Financial data enrichment (7 layers) | enricher | `engines/enrichment/enricher.py`, `providers/broker/alpaca.py`, `providers/filings/sec_edgar.py` | market_snapshots, opportunities.enriched_snapshot | FS-07, FS-08, AI-eval thin-liquidity | IMPLEMENTED_AWAITING_CREDENTIALS | Alpaca keys, SEC user agent |
| C-13 | Multi-agent AI (5 agents) | LLM runner + orchestrator | `engines/intelligence/llm_runner.py`, `engines/intelligence/orchestrator.py`, `providers/llm/providers.py` | agent_analyses, decision_proposals | FS-04, FS-05, FS-09, AI-eval (7) | IMPLEMENTED_AWAITING_CREDENTIALS | primary LLM key |
| C-14 | Independent AI critic | critic loop (≤ 2 revisions) | `engines/intelligence/orchestrator.py` | critic_reviews | FS-10, `test_critic_is_independent_provider_when_available` | IMPLEMENTED_AWAITING_CREDENTIALS | secondary LLM key (optional) |
| C-15 | Final evidence validation | validator | `engines/evidence/validator.py` | event_evidence | FS-11 | IMPLEMENTED_AND_TESTED | — |
| C-16 | Opportunity scoring | deterministic rubric | `engines/scoring/scorer.py` | opportunity_scores | `test_rubric_weights_and_bands` | IMPLEMENTED_AND_TESTED | — |
| C-17 | Three-layer deterministic risk | pre-trade, pre-submission, post-fill | `engines/risk/engine.py` | risk_checks, capital_reservations | FS-12..14, FS-25, concurrency | IMPLEMENTED_AND_TESTED | — |
| C-18 | Alpaca paper execution | idempotent submission, reconciliation | `engines/execution/executor.py`, `providers/broker/alpaca.py` | order_intents, broker_orders, broker_fills | FS-15..19 | IMPLEMENTED_AWAITING_CREDENTIALS | Alpaca paper keys |
| C-19 | Trade & position lifecycle | FIFO lots, completed trades | `engines/execution/executor.py`, `domain/states.py` | positions, position_lots, lot_closures, completed_trades, workflow_transitions | FS-16, FS-17, `test_workflow_rejects_illegal_transitions` | IMPLEMENTED_AND_TESTED | — |
| C-20 | Live position monitoring | thesis review, snapshots | `engines/exits/exit_engine.py` | positions, portfolio_snapshots | E2E, FS-36 | IMPLEMENTED_AND_TESTED | — |
| C-21 | Exit engine | mandatory deadline, invalidation, closure requests, halts | `engines/exits/exit_engine.py` | order_intents (EXIT) | FS-20, FS-21, FS-23, FS-36 | IMPLEMENTED_AND_TESTED | — |
| C-22 | Outcome evaluation | metrics, error categories | `engines/learning/learning.py` (`evaluate`, `validate`) | trade_evaluations | FS-27, FS-28 | IMPLEMENTED_AND_TESTED | — |
| C-23 | Four feedback loops | sources, decisions, event types, execution | `engines/learning/learning.py` | source_learning_updates, decision_learning_cases, event_performance_statistics, execution_quality_statistics, learning_applications | FS-27, FS-28, bounded-update test | IMPLEMENTED_AND_TESTED | — |
| C-24 | Email intelligence & authorised commands | auth, parsing, LLM agreement, conflicts, sync, confirmation | `engines/email/engine.py`, `engines/email/parser.py`, `providers/email/gmail.py` | email_messages, email_commands, policy_changes | FS-22..26, parser/auth unit tests | IMPLEMENTED_AWAITING_CREDENTIALS | Gmail credentials |
| C-25 | Daily reporting | 14 sections, grounded AI narrative, idempotent send | `engines/reporting/report.py`, `engines/reporting/metrics.py` | email_reports | FS-29, FS-30, `test_report_narrative_grounding` | IMPLEMENTED_AWAITING_CREDENTIALS | Gmail credentials |
| C-26 | Central database & audit | 50 tables, hash-chained audit, Alembic | `database/models.py`, `database/audit.py`, `migrations/` | all; audit_events | E2E (`verify_audit_chain`), Alembic `check` (no drift) | IMPLEMENTED_AND_TESTED | PostgreSQL run of the migration (tested on SQLite only) |
| C-27 | Cost tracking | API usage, unknown ≠ zero, budget | `engines/reliability/ops.py` | api_usage, system_costs | Cost Centre browser check; budget enforced in LLM runner | IMPLEMENTED_AND_TESTED | provider price list for genuine models |
| C-28 | Reliability & recovery | retries, circuit breakers, incidents, safe mode, leases | `core/resilience.py`, `engines/reliability/ops.py`, `engines/pipeline.py` | system_incidents, provider_health | FS-08, FS-19, FS-32, FS-34, resilience unit tests | IMPLEMENTED_AND_TESTED | — |
| C-29 | Complete workflow state machine | legal transitions persisted | `domain/states.py` | workflow_transitions | `test_workflow_rejects_illegal_transitions`, E2E | IMPLEMENTED_AND_TESTED | — |

## C. Frontend, security, testing, deployment (spec §30–§41)

| ID | Requirement | Component | Source files | Database entities | Tests | Status | Remaining dependency |
|---|---|---|---|---|---|---|---|
| F-30 | Design system (tokens, editorial headings, tabular numerals, 150–350 ms motion, reduced motion) | CSS tokens | `frontend/app/globals.css` | — | browser verification | IMPLEMENTED_AND_TESTED | — |
| F-31 | Karthik control centre (5 destinations + decision drawer/inspector) | Overview; Intelligence (news, decisions, learning); Portfolio (holdings, trades, allocations incl. 14 families); Risk & Controls (risk, rules, email); System (health, costs, audit); 9-section decision drawer + full-page inspector — map in UX_CAPABILITY_MAP.md | `frontend/app/head/**` | read-only | browser verification of every screen with live data; typecheck; build | IMPLEMENTED_AND_TESTED | — |
| F-32 | Family dashboard (backend-scoped 1/14) | family view | `frontend/app/family/page.tsx`, `api/app.py` | family_allocations | FS-33, open-view API test, browser (switcher + 403s) | IMPLEMENTED_AND_TESTED | backend scoping per view; not access-controlled while `OPEN_DASHBOARD_ACCESS=true` |
| F-33 | Mr Anand executive overview | executive view | `frontend/app/executive/page.tsx` | — | browser verification, role matrix | IMPLEMENTED_AND_TESTED | — |
| F-34 | Data visualisation | equity, drawdown, P&L, exposure vs limit, allocation, source reliability, event performance, cost | `frontend/components/charts.tsx` | — | browser verification | IMPLEMENTED_AND_TESTED | — |
| F-35 | Live data sync & staleness | polling, `/api/sync`, freshness badges | `frontend/lib/usePoll.ts`, `frontend/components/Shell.tsx`, `api/app.py` | — | browser verification | IMPLEMENTED_AND_TESTED | — |
| S-36 | Security architecture | auth, RBAC, rate limits, headers, SSRF, redaction, injection defences | `core/security.py`, `core/ssrf.py`, `api/app.py` | users | API tests (8), SSRF/auth/redaction unit tests, FS-22, FS-24, FS-33 | IMPLEMENTED_AND_TESTED | TLS termination at deployment |
| T-37 | Testing strategy | unit, integration, failure, concurrency, AI-eval, E2E | `backend/tests/` | — | see ACCEPTANCE_TESTS.md | IMPLEMENTED_AND_TESTED | no automated frontend tests |
| T-38 | 36 mandatory failure scenarios | `test_failure_scenarios.py` | — | — | FS-01..36 (+02b) | IMPLEMENTED_AND_TESTED | — |
| H-39 | Historical replay & layer ablation | point-in-time store, fill model, dedupe, as-of universe, ablation | `evaluation/replay.py` | — | `test_replay.py` (8) | PARTIALLY_IMPLEMENTED | no genuine historical dataset (needs provider access); not wired to the full engine stack |
| D-40 | Production deployment | Dockerfiles, compose, migrations, health/readiness, restart policies | `docker-compose.yml`, `backend/Dockerfile`, `frontend/Dockerfile`, `alembic.ini` | — | not executed (Docker not available on the build machine) | PARTIALLY_IMPLEMENTED | build and health-check on a Docker host; hosting provider |
| D-41 | Env vars & credential handover | `.env.example`, checklist, connection tester | `.env.example`, `CREDENTIALS_CHECKLIST.md`, `tools/verify_connections.py` | provider_health | parsed through Settings; verifier run (correctly reports AWAITING_CREDENTIALS) | IMPLEMENTED_AWAITING_CREDENTIALS | all mandatory credentials |

## D. Definition of done (spec §44) — summary

Items 1–18, 20 and 22–25 are satisfied locally. Item 19 (integration statuses reported accurately) is satisfied:
every genuine provider reports `AWAITING_CREDENTIALS`. Item 21 (deployment instructions complete) is documented
but **not executed**. As the spec requires, local completion is not operational readiness: the pilot is ready
only after credentials are verified, email delivery is proven, the paper account is reset and the deployment
passes its health checks.
