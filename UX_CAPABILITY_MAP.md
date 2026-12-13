# UX redesign — capability map

The frontend was reorganised to make it simpler. **No backend endpoint, rule or test changed, and no capability was removed.**
Each former screen and panel is listed below with where it now lives.

Levels: **L1** is visible on arrival. **L2** is a secondary tab or a "More" section. **L3** is a drawer or inspector.

## Navigation

| Before | After |
|---|---|
| 11-item sidebar for Karthik | 5 top tabs: **Overview · Intelligence · Portfolio · Risk & Controls · System** |
| "Family Allocations" in Karthik's sidebar | Portfolio → **Allocations** tab (14-family table, L2); each family's own view through **Viewing as** |
| "Executive View" in Karthik's sidebar | **Viewing as → Owner (Mr Anand)** |
| Mr Anand: one page | **Overview** · **Performance** |
| Family: one page | **My Portfolio** · **Investment Activity** |

Old addresses still work. They redirect to their new place:

| Old address | Redirects to |
|---|---|
| `/head/pipeline` | `/head/intelligence?tab=decisions` |
| `/head/learning` | `/head/intelligence?tab=learning` |
| `/head/email` | `/head/risk?tab=email` |
| `/head/costs` | `/head/system?tab=costs` |
| `/head/families` | `/head/portfolio?tab=allocations` |

Secondary tabs are stored in `?tab=`, so a refresh, a shared link or the Back button keeps your place.

## Feature → new location

| Feature (old screen) | New location | Level |
|---|---|---|
| Equity, cash, return, P&L, completed-trade count (Overview) | Overview KPIs (4 maximum) | L1 |
| Equity curve | Overview → Performance | L1 |
| Exposure per stock vs limit | Overview → Allocation; Portfolio → Allocations; Risk → Risk Overview | L1/L2 |
| Safe mode, open incidents, over-limit exposure, positions due today, not reconciled with the broker, rule change by email | Overview alerts, **shown only when they apply** | L1 |
| Pipeline counts and recent fills | Overview → Recent activity and Today's intelligence | L1 |
| Events, evidence, verification state, source count (Intelligence) | Intelligence → News & Opportunities (row expands to its sources) | L2 |
| Article list incl. rejected articles and reasons | Intelligence → News → "All collected articles" | L2 |
| Opportunities, scores, workflow state, rejection codes (Pipeline) | Intelligence → AI Decisions | L2 |
| **Decision inspector**: agents, critic, scores, risk checks, orders, fills, trade, evaluation, transitions, audit | **Decision drawer**, opened from any decision, trade, holding or activity row, with 9 sections: news, justification, AI analysis, critic, evidence, risk, broker, outcome, learning. The full page is still at `/head/decision/{id}` and adds the audit records | L3 |
| Score criteria and basis | Drawer §2 → "How the strength score was calculated" | L3 |
| Source reliability, event-type stats, cases, evaluations, execution quality (Learning) | Intelligence → Learning: 4-loop summary (L2). Charts and every table are under "Detailed statistics" (L3) | L2/L3 |
| Holdings, unrealised P&L, exit deadline | Portfolio → Holdings | L2 |
| Orders, share lots, lot closures | Portfolio → Holdings → "Broker orders and share lots" | L3 |
| Completed trades, realised P&L chart, win/loss | Portfolio → Trade History (each trade opens the drawer) | L2 |
| Drawdown chart | Portfolio → Trade History → "Drawdown" | L3 |
| 14-family allocation, rounding check | Portfolio → Allocations | L2 |
| Policy values, permanent rules, safe mode (Risk) | Risk & Controls → Trading Rules | L2 |
| Policy version history | Trading Rules → "Rule history" | L3 |
| Risk checks and capital reservations | Risk Overview → "Recent risk decisions…" | L3 |
| Emails, auth results, parsed commands, policy changes (Email) | Risk & Controls → Email Instructions (row expands; original message in "More") | L2/L3 |
| Sent reports and confirmations incl. body | Email Instructions → report row → drawer with the full report | L3 |
| Provider health, credentials, circuit state (System) | System → Health & Integrations: problems first, healthy items collapsed, technical table in "More" | L2/L3 |
| Workers, jobs, safe mode, audit chain | System → Health → Operations | L2 |
| Incidents (open) | System → Health alerts; full history in Audit & Activity | L2/L3 |
| Daily cost, budget, unknown costs, usage, infrastructure (Costs) | System → Operating Costs: KPIs and chart; breakdown in "More" | L2/L3 |
| Audit records and chain validity | System → Audit & Activity: readable feed (L2), full records with hashes (L3) | L2/L3 |
| Recent jobs | Audit & Activity → "Recent jobs" | L3 |
| Executive KPIs, chart, risk posture | Mr Anand → Overview (KPIs, chart, Safeguards) | L1 |
| Executive trades, drawdown, cost today, daily-report delivery | Mr Anand → Performance | L1/L2 |
| Family value, P&L, return, value chart | Family → My Portfolio (also "Invested right now", which the API already supplied but the page never showed) | L1 |
| Family trade list | Family → Investment Activity, in plain language | L1 |
| Environment label and data freshness | Every page header ("Simulation — not broker data" · "Live · Ns ago" / stale warning) | L1 |

## Presentation rules applied

- Plain language: codes such as `STOCK_EXPOSURE_LIMIT` and `MANDATORY_HOLDING_DEADLINE` are translated in `frontend/lib/plain.ts`. Unknown codes fall back to readable words, never raw JSON.
- No fabricated healthy states. A provider shows "Connected · verified" only after a real connection test; simulated providers show "Simulated"; missing keys show "Awaiting credentials".
- Status is always icon plus words, never colour alone. Gain and loss colours are reserved for gains and losses.
- Chart colours:
  - single series use one teal hue;
  - the multi-series source-reliability chart uses a categorical palette that passed the dataviz validator, with a legend and the source table underneath;
  - no gradients.
- Motion: 150–300 ms transitions, switched off under `prefers-reduced-motion`.
- Drawer accessibility:
  - focus moves into the drawer and returns to the row that opened it;
  - Esc closes the drawer, and background scrolling is locked;
  - background data refreshes do not steal focus.
- Tabs follow the WAI-ARIA tab pattern (arrow keys, `aria-selected`). A skip link is provided. Phones get a single column and a scrollable tab bar with an edge fade.

## Verification (13 Dec 2026, simulation week data)

- `tsc --noEmit` is clean, and `next build` succeeds (18 routes).
- Browser sweep at 1366 px and 375 px:
  - all 5 Karthik destinations and their 9 secondary tabs, both executive pages and both family pages;
  - every "More" section opened;
  - all 6 decision drawers (9 sections each);
  - the report drawer, all 5 redirects, and the full-page inspector;
  - none showed `NaN`, `undefined`, `[object Object]` or raw JSON, and no page overflowed horizontally.
- The role switcher was checked head → executive → family → head, and direct links open the matching role.
- Backend: unchanged. The full test suite was re-run after the redesign (see ACCEPTANCE_TESTS.md).
