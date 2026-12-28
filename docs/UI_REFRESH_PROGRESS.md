# CashFlow Engine interface

## Daily workflow

Home separates current cash, cash to keep for forecast commitments, the period-end buffer, and what is safe to spend. Confirm cash from Home and record an expense or income from the same screen. Upcoming cash activity is labeled by type, and the forecast shows dated funding gaps. Savings cards show deadlines and funded contributions. Extra debt recommendations share the safe spending amount.

Activity puts recorded transactions, future-dated entries, and legacy entries awaiting confirmation in separate views. Link recorded payments to scheduled items to reconcile them. The bill and debt match review uses the existing matching APIs. Confirm a match to link the existing transaction.

Use Bills & Debt to edit a recurring obligation. Use the pay-period forecast to change, skip, or restore one bill occurrence. The checklist records savings contributions and keeps the review status for other actions. Record the corresponding cash movements in Activity.

## Dialogs and navigation

- Home, Checklist, Activity, and More share a single navigation. The mobile bar stays at the bottom of the screen.
- Edits use a single form with labeled inputs and inline validation. Escape and Cancel close the form. Keyboard focus returns to the initiating control when it is still on the page.
- If saving would increase a bill, debt, buffer, or savings shortfall, the warning lists the impact and offers a separate confirmation. Go back to review the entry with values preserved.
- Deleting a category requires a replacement for its recorded transactions. Data reset and update still require their exact confirmation phrases. The Settings & Data backup and the forecast’s Print / Save PDF action use the browser’s normal download and print controls.
- The old report and planner URL redirects still work. Archived records and the weekly compatibility API are retained.

## Verification

The interface work uses the existing cash projection, SQLite schema, and household authentication. Browser acceptance uses disposable accounts and databases. Verify desktop at 1440px and mobile at 390px, including registration and sign-in, forecast settings, household setup and overrides, recurring and single-date bills, ledger edits and over-limit confirmation, savings, checklist, debt, category reassignment, backup/reset, print, and keyboard focus. Exercise the updater’s cancellation and error paths with a simulated response. Raspberry Pi service execution requires testing on the deployment device.
