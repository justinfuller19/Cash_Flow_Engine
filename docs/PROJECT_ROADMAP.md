# CashFlow Engine — Project Roadmap

This document is the long-term implementation outline for CashFlow Engine. It describes the intended sequence and product behavior, not a claim that every listed feature already exists. Update the status of milestones as work is completed.

## Product goal

Build a reliable, self-hosted household cash-flow manager for Raspberry Pi OS. The current product direction is a rolling three-month forecast organized into household pay periods. Paychecks within a configurable calendar-day window (default 2) are grouped against the first payday in each group; each period starts on the group's last payday. Bills, savings, and planned debt payments are reserved once. The user-set end-of-period cash target is a soft goal, not a protected buffer or reservation, and may be spent. See docs/PAY_PERIOD_FORECAST_SPEC.md for the authoritative financial rules.

The app is a planning and internal ledger tool. It must never initiate external money movement. The current specification permits internal auto-posting of scheduled income and bills, but these entries must be editable and undoable and must not imply that a bank transaction occurred.

## Current foundation

**Current direction:** The former weekly mandatory-buffer model is historical. New forecast work must follow docs/PAY_PERIOD_FORECAST_SPEC.md; do not use legacy buffer fields as an active reservation.


- [x] Pure Python allocation engine using integer cents.
- [x] FastAPI application and health endpoint.
- [x] SQLite schema and startup initialization.
- [x] Initial household-member and income-source API/UI foundation.
- [x] Initial tests for engine and database/API behavior.
- [x] Typed transaction categories with schema migration and history-preserving category management.

The current state of the repository and merged code is authoritative. Check open pull requests before assuming unmerged work is part of `main`.

## Milestones

> **Historical sections:** Milestones 1–11 below document earlier iterations and are retained for project history. Their weekly/buffer/payday-allocation assumptions are not active requirements. The current product state and authoritative rules are recorded in the pay-period forecast section at the end of this document.


### Milestone 1 — Core allocation engine
**Goal:** Keep the financial rules deterministic, testable, and independent of HTTP/UI code.

- Represent all monetary values as integer cents; never use floating-point arithmetic for money.
- Restore the single shared household cash buffer target after bills and minimum debt payments (schema v6 migrated the former per-person buffers into one household target).
- Allocate funds to bills due within the selected planning window.
- Fund required debt minimum payments.
- Allocate to savings goals according to configured priority.
- Direct remaining funds toward extra debt repayment using avalanche or snowball ordering.
- Clearly report fully funded items, partially funded items, and shortfalls.
- Add unit tests for zero/negative/insufficient funds, ties, rounding, and allocation order.

### Milestone 2 — Database foundation
**Goal:** Persist the household's financial setup in SQLite.

- Store household members, income sources, bills, debts/credit cards, savings accounts/goals, transactions, payday plans, and plan items.
- Keep database access separate from route/UI logic.
- Use safe parameterized SQL and explicit transactions where multiple writes must succeed or fail together.
- Keep the database in a persistent configurable location; never commit real financial data.
- Add schema migration/versioning before schema changes become difficult to manage.

### Milestone 3 — Household and income setup
**Goal:** Let users enter and maintain household members and income sources.

- Create and list household members.
- Configure each person's default cash buffer.
- Create and list income sources linked to a household member.
- Support income amount, frequency, next payday, and active/inactive status.
- Add edit and deactivate/reactivate workflows; avoid hard deletion when records are referenced by historical plans.
- Validate required fields, dates, frequency choices, and nonnegative amounts.

### Milestone 4 — Bills and debt management (in progress)
**Goal:** Maintain obligations that the planning engine can use.

The initial management increment adds SQLite-backed bill and debt endpoints plus a browser page for creating and deactivating records. Persisted records are not yet wired into payday-plan generation; that integration remains part of the saved payday planning milestone.

- Create, view, edit, and deactivate recurring bills.
- Support bill name, amount, due date or recurrence, category, autopay indicator, and optional household owner.
- Support debts/credit cards with current balance, APR, minimum payment, due date, and active status.
- Make variable bills and irregular obligations possible without confusing estimates with confirmed amounts.
- Validate APR, balances, due dates, and payment amounts.
- Add tests for inactive records, due-date boundaries, and missing or malformed values.

### Milestone 5 — Savings goals and buffers (in progress)
**Goal:** Model cash reserves and savings targets without double-counting money.

Savings-goal creation, editing, target-date management, priority ordering, and deactivation are now available. The allocation engine is not yet connected to these persisted goals, and contribution history is still outstanding.

- Configure a target amount, current saved amount, priority, and optional target date for each goal.
- Track contributions and balances clearly.
- Distinguish cash already reserved for a goal from money available to allocate again.
- Keep emergency/discretionary buffers separate from goal contributions.
- Make it clear when a goal is underfunded or its target date is unrealistic.

### Milestone 6 — Payday calendar and income forecasting (in progress)
**Goal:** Determine which income is expected and which obligations fall into each planning window.

The initial forecasting implementation generates weekly, biweekly, semimonthly, monthly, quarterly, yearly, and irregular occurrences for saved income/bills, including end-of-month handling. The new `/api/cash-flow/weekly` calculation combines starting cash, expected income, bills, debt minimums, recorded transactions, the shared buffer, planned savings, shortfalls, and available extra cash. A dedicated `/weekly` report page and dashboard summary are now available; richer charts and longer-term category-spending trends remain.

- Support weekly, biweekly, semimonthly, monthly, and irregular income.
- Generate upcoming payday dates with correct calendar behavior, including month ends and leap years.
- Forecast expected income and upcoming bills over a configurable date range.
- Distinguish expected income from income confirmed as received.
- Test recurrence boundaries, timezone/date handling, and overlapping pay periods.

### Milestone 7 — Saved payday planning (in progress)
**Goal:** Generate a complete plan from persisted household data rather than only manually supplied preview data.

A first end-to-end `/planner` workflow now loads saved active income, buffers, bills, debts, and configured savings contributions, then saves the generated plan and line items for history. Checklist completion, recalculation/versioning after setup changes, and broader plan-history actions remain.

- Let the user choose a payday/planning window and applicable income sources.
- Combine forecast income, starting cash, required buffers, bills, debt minimums, savings goals, and payoff strategy.
- Preserve the agreed allocation order: bills → minimum debt payments → household buffer restoration → prioritized savings → extra debt payoff.
- Support avalanche (highest APR first) and snowball (smallest balance first).
- Save each generated plan and its line items for review and history.
- Explain every allocation and any shortfall in plain language.
- Recalculate safely when the underlying household setup changes, without silently rewriting historical plans.

### Milestone 8 — Payday action checklist (in progress)
**Goal:** Turn a plan into an actionable, trackable checklist.

The initial checklist page supports pending, completed, skipped, and attention-needed statuses and records actual amounts/dates. Historical comparison and plan-level completion controls remain.

- Show the planned action, amount, intended date, and priority for each item.
- Allow users to mark an item complete, skipped, or needing attention.
- Record actual payment/contribution amount and date separately from planned values.
- Show differences between planned and actual amounts.
- Support replanning after an income amount or payment differs from expectations.
- Never imply that checking an item off triggers a bank transaction.

### Milestone 9 — Dashboard and financial history (in progress)
**Goal:** Make the household's current position and next actions easy to understand.

The home page now summarizes upcoming paydays, bills, debt minimums, savings progress, recent plans, and checklist counts. Reporting and reconciliation remain incomplete.

- Show available cash and protected buffers.
- Show the next paydays, upcoming bills, and minimum debt payments.
- Summarize debt balances, savings progress, and current-plan shortfalls.
- Show the current payday checklist and its completion status.
- Provide historical plans and completed actions for comparison.
- Keep the interface usable on a phone as well as a desktop browser.

### Milestone 10 — Reliability, privacy, and data protection (in progress)
**Goal:** Make the app trustworthy for real household financial data.

A manual transaction ledger now supports income, expense, and transfer types; user-managed categories; safe renaming and deletion with history reassignment; monthly dashboard totals that exclude transfers; and explicit links to scheduled income, bills, or debts for forecast reconciliation. Schema v7 adds categories and schema v8 adds scheduled-item links. The dedicated weekly report page and dashboard summary are available. A Settings & Data page now offers a downloadable verified backup and a typed Clear All Data reset that creates a server-side backup first, clears financial records, and preserves the schema and category definitions. Optional SMTP email reports and reminders are available through environment configuration and systemd timers. Bank imports/reconciliation, authentication, broader backup/restore validation, and deployment hardening remain.

- Expand tests to cover engine, API, persistence, recurrence, and full planning workflows.
- Test database persistence across application restarts and transaction rollback on failure.
- Provide documented backup and restore procedures and verify restores.
- Add an audit-friendly record of plan changes and actual actions.
- Add authentication before supporting access beyond a trusted single-user environment.
- Validate inputs and avoid logging sensitive financial details unnecessarily.
- Keep secrets and the SQLite database out of Git.
- Document limitations and avoid presenting projections as guarantees.

### Milestone 11 — Raspberry Pi deployment (in progress)
**Goal:** Run the application reliably as a private household service.

Initial deployment assets now include a localhost-only systemd service, a daily backup timer, and SQLite backup/restore utilities with integrity checks and pre-restore safety copies. The instructions intentionally keep the unauthenticated app off the LAN/public internet.

- Document installation in a Python virtual environment.
- Run the app through a systemd service with a dedicated, least-privilege user.
- Store the SQLite database in a persistent writable directory outside disposable build artifacts.
- Configure logs, restart behavior, and a health check.
- Document LAN access and firewall considerations.
- Keep the service off the public internet unless a future, properly secured remote-access design is implemented.
- Document backup scheduling, restore steps, upgrades, and rollback.

## Future / optional enhancements

These are not prerequisites for the first useful release:

- Import transactions from CSV or supported bank exports.
- Optional bank connectivity after security, privacy, and reliability requirements are understood.
- Notifications for upcoming paydays, bills, or unfinished checklist items.
- Multiple authenticated users and household roles.
- Charts and richer reporting.
- A native mobile app or installable progressive web app.

Automatic payments or money transfers are explicitly out of scope for the early project. Prefer read-only imports and user-confirmed actions first.

## Recommended delivery order

1. Verify and merge the existing engine/database/household setup work in dependency order.
2. Finish household and income editing/deactivation.
3. Build bill and debt management.
4. Build savings goals and buffer management.
5. Add payday forecasting.
6. Connect persisted data to the allocation engine and save plans.
7. Add the checklist and dashboard/history.
8. Harden testing, privacy, backups, and Raspberry Pi deployment.

## First useful release (MVP)

The first end-to-end release should let a user:

1. Enter household members and income sources.
2. Enter bills, debts, cash buffers, and savings goals.
3. Select an upcoming payday.
4. Generate an explainable plan that shows what to fund and any shortfalls.
5. Track the plan manually as actions are completed.
6. Revisit the plan and its history later.

## Architecture direction

Keep responsibilities separated:

- **Web layer:** FastAPI routes and browser UI.
- **Persistence layer:** SQLite schema, queries, and migrations.
- **Domain/planning layer:** income forecasting and payday orchestration.
- **Allocation engine:** pure, deterministic allocation rules with no web or database dependencies.
- **Tests:** unit tests for the engine plus integration tests for API/database workflows.

As the application grows, consider organizing code into route modules, schemas, and service modules. Avoid a large refactor just to match a proposed folder layout; extract modules when it makes the next feature simpler and safer.

## Definition of done for each milestone

- Acceptance criteria are explicit and tied to user-visible behavior.
- Input validation and relevant edge cases are covered by tests.
- Tests are actually run; report results accurately and do not claim success without evidence.
- Documentation is updated where behavior or setup changes.
- Existing functionality remains covered by regression tests.
- Financial calculations use integer cents and explain shortfalls rather than silently discarding them.
- Changes are scoped to the milestone and delivered through a reviewable pull request.


### Automatic weekly checklist workflow

- [x] Generate the current financial week's checklist from the live safe cash-flow forecast when the dashboard or checklist is opened.
- [x] Refresh pending actions when schedules, savings targets, or the shared buffer change while preserving recorded completion and actual amounts.
- [x] Keep existing manually generated plan history intact and redirect the obsolete planner page to the checklist.


## Financial simulation follow-up — October 21, 2026

The independent 91-day simulation identified reconciliation edge cases addressed in this reliability change: weekly bill matching consumes earlier occurrences before matching the selected week; bill payments support partial coverage and preserve the remaining due amount; transaction amounts are validated by type to prevent positive expenses from silently increasing spending; and linked credit-card transaction create/edit/delete operations keep the saved balance synchronized. Regression tests cover weekly carryover, partial bills, refund-sign validation, and card-balance reversals. Await CI/review before deployment.


## Dashboard savings progress display — October 22, 2026

- [x] Use the current `weekly_target_cents` field for dashboard savings progress instead of the retired per-payday contribution field.
- [x] Label the amount as a per-financial-week target to match the savings model.
- [x] Render zero-target goals as ongoing savings rather than falsely showing 100% saved or a meaningless progress bar.
- [x] Add regression coverage for dated savings goals and zero-target ongoing goals.



## Buffer removal and daily forecast reliability — October 29, 2026

- [x] Remove the mandatory shared cash-buffer floor from safe-to-spend and savings funding.
- [x] Remove buffer reservations from the payday allocation waterfall and remove buffer allocation choices from the weekly report.
- [x] Retain the legacy database column and old allocation rows for upgrade compatibility without using them in calculations.
- [x] Calculate dated cash checkpoints and test outflows before same-day inflows to expose shortfalls hidden by weekly net totals.
- [x] Keep savings goals, arrears, and actual contribution reconciliation separate from the former buffer.
- [x] Full test suite passed: 181 tests on Python 3.11, 3.12, and 3.13.


## New milestone — Pay-period forecast (owner-approved, 2026-11-08)

The owner-approved redesign was implemented in PR #54 and merged to `main`. The earlier weekly/buffer milestones and their initial unchecked status are historical; the integrated pay-period forecast is the active implementation.

- [x] Define configurable fixed-anchor paycheck grouping (default 2 calendar days) and period boundaries.
- [x] Generate the rolling three-month pay-period calendar from saved income schedules.
- [x] Apply current-period confirmed-cash snapshot rules and avoid re-counting received income or paid bills.
- [x] Implement integer-cent forward cash projection and backward carry-over requirements with a soft end-of-period target.
- [x] Integrate recurring bills, paycheck and bill overrides, savings deadlines and ongoing contributions, and chronological debt interest/payments.
- [x] Integrate editable/idempotent internal ledger posting, transaction confirmation safeguards, and reconciliation.
- [x] Replace the active dashboard forecast summary with pay-period metrics and provide the printable three-month report at `/pay-periods`; redirect `/weekly` bookmarks to the current report.
- [x] Retire the weekly safe-surplus allocation workflow and single-payday plan generation/preview APIs; preserve historical records and recorded-savings reconciliation without letting old planned allocations reserve forecast cash.
- [x] Remove the old Sunday weekly forecast email and its systemd timer; keep daily due-date and shortfall reminders.
- [x] Add regression coverage for paycheck grouping, bill assignment, cash reconciliation, savings and debt behavior, transaction safeguards, and the owner-provided $150 purchase scenario.
- [ ] Verify Raspberry Pi deployment compatibility, resource use, existing-database migrations, and the updater path.
- [x] Complete owner review and merge the pay-period forecast.
- [ ] Verify Raspberry Pi deployment compatibility, resource use, existing-database migrations, and the updater path before deployment.

PR #54 is merged. No Raspberry Pi deployment has been performed. Do not deploy until the Pi compatibility, migration, updater, and resource checks are complete and the owner explicitly approves deployment.

## Current product state — legacy workflow cleanup

The pay-period forecast supersedes the old weekly/buffer planning model. The following old user-facing workflows are retired:

- `/weekly` redirects to `/pay-periods`.
- Safe-surplus allocation endpoints return HTTP 410; the legacy table remains for recorded-savings reconciliation; old planned rows no longer reduce spendable cash.
- Single-payday plan generation and preview endpoints return HTTP 410. Saved plan history remains readable and deletable.
- The pure single-payday allocation engine and its unused schemas/tests have been removed.
- The Sunday weekly email forecast and systemd units are removed. The updater disables and removes those units on existing Raspberry Pi installations.
- The weekly calculation API remains only for internal checklist/reminder compatibility; it is not a user-facing report or a source of truth.

The shared theme is now light-only regardless of the device's dark-mode preference. The former dark palette has been removed, and the dashboard header and accent colors use a brighter teal/green palette.

## Pay-period accuracy follow-up

The forecast reconciles early paychecks once, keeps partial bills and card payments visible, and uses the full savings deadline to calculate each period's planned contribution. Automatic ledger entries can be undone from Transactions. The dashboard shows remaining bills and the next period, and the forecast uses expandable pay-period cards with a printable breakdown.
