# Pay-period cash forecast

The dashboard, pay-period report, checklist, and daily reminders use the same rolling forecast. All monetary calculations use integer cents. The app records household activity and displays estimates. It does not initiate payments or transfers.

## Actual cash and reconciliation

- Confirm a spendable cash balance on a date. The snapshot includes ledger entries already saved for that date. The forecast applies later-dated entries and entries added after confirmation on the snapshot date. When adding a same-day entry that the bank balance already included, re-confirm the balance after entering it. An edit or deletion of an entry covered by a snapshot does not rewrite that snapshot.
- Check the snapshot option for scheduled activity only when the balance already includes all paychecks and payments scheduled through that date. Leave it clear to retain unresolved activity due on the snapshot date. When a snapshot is set, open items dated earlier than that snapshot are assumed reconciled. If an older bill is still outstanding, retain a snapshot from before its due date or set its next due date to the date it will be paid.
- Existing opening-week snapshots retain their inclusive transaction boundary. The v30 SQLite migration preserves existing data and flags identifiable automatically posted paychecks and bills for review. These entries become actual cash when explicitly confirmed in Transactions. The forecast never creates new automatic paycheck or bill ledger entries.
- Link actual receipts and payments in Transactions when possible. A receipt can replace one paycheck, preferring an explicit link within seven days. An unlinked receipt needs an exact amount, a matching paycheck description, and a date within two days. A linked bill payment matches the nearest occurrence within seven days or the bill’s longer flexible window. If no occurrence is in that window, a linked payment can settle the last known overdue occurrence. Partial payments leave a remainder. An explicit next due date controls the first occurrence. A short month clips the recurring due day for that month only.
- Future-dated ledger entries are projected on their expected dates. A future linked bill or debt payment replaces the applicable amount once. If the payment is dated after the due date, the forecast checks and holds the cash from the due date until payment. A past-due unpaid bill or debt minimum after the cash baseline is due immediately in the forecast.
- Explicitly linked debt payments apply to the nearest monthly due-date cycle. Use **Extra principal only** for a payment that should leave the minimum due. A due-dated recorded debt payment reduces the saved debt balance once and consumes checking cash once. Corrections reverse the amount actually applied for entries recorded under this schema.
- Linked savings contributions debit the ledger and increase the goal balance once. A recorded partial contribution reduces the current period's suggested amount. Edits and deletes reverse the corresponding goal balance and update contribution history.

## Pay periods and the cash buffer

Paychecks join a group when their date is within the configured number of calendar days of that group's first paycheck. The default is two days. The last payday starts the new period. A bill between grouped paydays belongs to the preceding period. Projected group income becomes available at the group's last payday. An earlier receipt that actually occurred becomes part of recorded cash when entered.

Projected ending cash rolls into the next period. Income is available before obligations on the same forecast date. Actual cash available today excludes projected receipts. Required bills and debt minimums must have funding at their due dates. The saved minimum buffer applies at every period end. It is a cash floor and never a ledger debit.

The backward calculation takes the greater of three requirements for each period's ending cash: the buffer, the next period's largest dated funding requirement before crediting later inflows, and the next period's ending cash requirement adjusted by its net cash flow. This can reserve cash multiple periods ahead.

**Safe to spend** is the amount of confirmed cash that can be withdrawn today while preserving all dated requirements, period-end buffers, and funded savings contributions. **Cash to keep** is the portion of current cash covered by that calculation. An unavoidable shortfall is shown with the affected date and, where applicable, the actual bill or debt minimum. If a change increases a shortfall, the ledger asks for confirmation before saving. A canceled entry leaves cash and balances as they were.

## Horizon

The report initially shows pay periods beginning in the next three months and includes later periods on demand. The calculation covers at least one annual recurrence cycle, extending past known dated changes, obligations, or deadlines as needed. The calculation models up to five years plus the end of the final active pay period. When a known event is beyond that horizon, the report says so and pauses the spending recommendation. Results depend on recorded schedules and balances.

## Savings and extra debt payments

1. Protect bills, required debt minimums, dated cash requirements, and the minimum buffer before planning savings.
2. For each dated goal, divide the remaining target by the remaining eligible pay periods, rounding up to a cent. Allocate only what can be funded, and recalculate subsequent amounts from the remaining target. Contributions occur at period end or the deadline if it comes first. A missed or partial contribution increases the pace required later. Show the amount projected to remain unfunded at the deadline. Goals with earlier deadlines come first, with saved priority breaking ties. Ongoing goal contributions are planned after dated goals.
3. Recommend extra debt payments from the same cash shown as safe to spend. Order by highest APR, smallest current balance, or user-set priority. Cap each recommendation at the remaining recorded principal after payments already entered for future dates. Recommendations do not change balances or create transactions. Once a payment is recorded, recalculate from the updated cash and debt balances.

Debt estimates display payoff if the balance reaches zero within the modeled horizon, or the projected remaining balance. They use the saved minimum and capped principal payments. The previous fixed planned-payment field is retained for API/data compatibility. The estimate can use APR divided by 12 monthly, daily simple interest (APR divided by 365 applied to the modeled daily principal), or zero estimated interest. The selected interest date sets the monthly estimate date, with the payment due day as the default. Where interest and payment share a date, estimate interest first. Lender calculations and fees can differ, so correct the current debt balance against the lender's statement.

## Acceptance scenarios

| Scenario | Expected result |
| --- | --- |
| Confirm $500 after today's activity, then record $300 | Current cash is $200. The next paycheck adds to that balance after intervening bills. |
| Start at $500, with two later deficits totaling $300 and a $100 buffer | Keep $400 and allow $100 of spending. One cent beyond that creates a buffer warning. |
| A bill falls between paychecks two days apart | Test funding from the prior period on the bill's due date. Credit grouped projected income on the final payday. |
| A $100 future bill payment is dated after its due date | Check for $100 on the due date. Debit the one entered payment on its future date. |
| Save $1,000 across 17 weekly periods | First planned contribution is $58.83. If a week passes without a transfer, recalculate over 16 periods. |
| Cash cannot meet a savings deadline | Protect required cash first. Display the estimated amount missed. |
| Debt minimums and savings are covered, with $125 safe today | Propose at most $125 in the chosen order, capped by balances. Using some cash for spending reduces the proposal immediately. |
| Upgrade from v29 with a scheduled ledger entry | Preserve the entry and its schedule. Include it as actual cash only after confirmation. |
