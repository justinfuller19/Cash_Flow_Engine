"""Household-wide cash settings and dated, confirmed cash snapshots."""
import sqlite3
from datetime import date, timedelta

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse

from . import database
from .household_schemas import HouseholdSettingsOut, HouseholdSettingsUpdate

router = APIRouter()

CASH_SNAPSHOT_STALE_DAYS = 10


def _current_financial_week_start(db, today: date | None = None) -> date:
    row = db.execute(
        "SELECT financial_week_start FROM household_settings WHERE id = 1"
    ).fetchone()
    weekday = {
        "Monday": 0, "Tuesday": 1, "Wednesday": 2, "Thursday": 3,
        "Friday": 4, "Saturday": 5, "Sunday": 6,
    }.get(row["financial_week_start"] if row else "Friday", 4)
    today = today or date.today()
    return today - timedelta(days=(today.weekday() - weekday) % 7)


def _read_settings(db) -> dict:
    row = db.execute(
        "SELECT starting_cash_cents, financial_week_start, paycheck_group_window_days, end_of_period_target_cents, extra_debt_order, updated_at "
        "FROM household_settings WHERE id = 1"
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=500, detail="Household settings are not initialized")
    result = dict(row)
    current_week = _current_financial_week_start(db)
    snapshot = db.execute(
        """SELECT effective_week_start, COALESCE(dated_balance_cents, balance_cents) AS balance_cents,
                  confirmed_at, included_transaction_id, scheduled_activity_included
           FROM cash_balance_snapshots
           WHERE effective_week_start <= ?
           ORDER BY effective_week_start DESC, id DESC LIMIT 1""",
        (date.today().isoformat(),),
    ).fetchone()
    if snapshot:
        result["starting_cash_cents"] = snapshot["balance_cents"]
        result["starting_cash_effective_week"] = snapshot["effective_week_start"]
        if snapshot["included_transaction_id"] is not None:
            result["starting_cash_as_of_date"] = snapshot["effective_week_start"]
            result["starting_cash_includes_scheduled_activity"] = bool(snapshot["scheduled_activity_included"])
        result["starting_cash_confirmed_at"] = snapshot["confirmed_at"]
        try:
            confirmed_date = date.fromisoformat(snapshot["confirmed_at"][:10])
            result["starting_cash_is_stale"] = (date.today() - confirmed_date).days > CASH_SNAPSHOT_STALE_DAYS
        except (TypeError, ValueError):
            result["starting_cash_is_stale"] = True

        # Suggest a balance for the current week's opening only when the latest
        # confirmed snapshot is older than this week. Transactions on/after that
        # snapshot and before the current week are applied once; transactions
        # within the current week remain separate forecast activity.
        if date.fromisoformat(snapshot["effective_week_start"]) < current_week:
            activity = db.execute(
                """SELECT COALESCE(SUM(amount_cents), 0) AS delta_cents, COUNT(*) AS transaction_count
                   FROM transactions
                   WHERE (transaction_date > ? OR (transaction_date = ? AND id > ?))
                     AND transaction_date < ? AND is_unconfirmed_schedule = 0
                     AND transaction_type IN ('income', 'expense')""",
                (snapshot["effective_week_start"], snapshot["effective_week_start"],
                 snapshot["included_transaction_id"] if snapshot["included_transaction_id"] is not None else -1,
                 current_week.isoformat()),
            ).fetchone()
            result["suggested_cash_balance_cents"] = snapshot["balance_cents"] + activity["delta_cents"]
            result["suggested_cash_effective_week"] = current_week
            result["suggested_cash_transaction_count"] = activity["transaction_count"]
            result["suggested_cash_based_on_effective_week"] = snapshot["effective_week_start"]
        else:
            result["suggested_cash_balance_cents"] = None
            result["suggested_cash_effective_week"] = None
            result["suggested_cash_transaction_count"] = 0
            result["suggested_cash_based_on_effective_week"] = None
    else:
        result["starting_cash_effective_week"] = None
        result["starting_cash_confirmed_at"] = None
        result["starting_cash_is_stale"] = True
        result["suggested_cash_balance_cents"] = None
        result["suggested_cash_effective_week"] = None
        result["suggested_cash_transaction_count"] = 0
        result["suggested_cash_based_on_effective_week"] = None
    return result


@router.get("/api/household/settings", response_model=HouseholdSettingsOut)
def get_household_settings():
    with database.connect() as db:
        return _read_settings(db)


@router.patch("/api/household/settings", response_model=HouseholdSettingsOut)
def update_household_settings(body: HouseholdSettingsUpdate):
    updates = body.model_dump(exclude_unset=True)
    effective_week = updates.pop("starting_cash_effective_week", None)
    as_of = updates.pop("starting_cash_as_of_date", None)
    includes_scheduled = updates.pop("starting_cash_includes_scheduled_activity", True)
    if as_of is None and (updates.get("starting_cash_cents") or 0) < 0:
        raise HTTPException(status_code=422, detail="A negative balance requires a dated cash snapshot.")
    if as_of is not None and effective_week is not None:
        raise HTTPException(status_code=422, detail="Choose one snapshot date convention.")
    if not updates:
        raise HTTPException(status_code=422, detail="no fields to update")
    if (as_of is not None or effective_week is not None) and "starting_cash_cents" not in updates:
        raise HTTPException(
            status_code=422,
            detail="A snapshot date requires starting_cash_cents.",
        )
    try:
        with database.connect() as db:
            if "starting_cash_cents" in updates:
                db.execute("BEGIN IMMEDIATE")
                current_week = _current_financial_week_start(db)
                effective_date = as_of or effective_week or current_week
                if as_of is None and _current_financial_week_start(db, effective_date) != effective_date:
                    raise HTTPException(
                        status_code=422,
                        detail="Cash snapshots must be dated on the first day of the configured financial week",
                    )
                if effective_date > (date.today() if as_of is not None else current_week):
                    raise HTTPException(
                        status_code=422,
                        detail=("A cash snapshot cannot be dated in the future." if as_of is not None
                                else "A cash snapshot can only confirm the current or a past financial week"),
                    )
                included_id = None
                if as_of is not None:
                    included_id = db.execute("SELECT COALESCE(MAX(id), 0) FROM transactions").fetchone()[0]
                db.execute(
                    """INSERT INTO cash_balance_snapshots
                       (effective_week_start, balance_cents, confirmed_at, included_transaction_id,
                        dated_balance_cents, scheduled_activity_included)
                       VALUES (?, ?, CURRENT_TIMESTAMP, ?, ?, ?)
                       ON CONFLICT(effective_week_start) DO UPDATE SET
                           balance_cents = excluded.balance_cents,
                           included_transaction_id = excluded.included_transaction_id,
                           dated_balance_cents = excluded.dated_balance_cents,
                           scheduled_activity_included = excluded.scheduled_activity_included,
                           confirmed_at = CURRENT_TIMESTAMP""",
                    (effective_date.isoformat(), max(0, updates["starting_cash_cents"]), included_id,
                     updates["starting_cash_cents"] if as_of is not None else None,
                     int(as_of is not None and includes_scheduled)),
                )
                latest = db.execute(
                    """SELECT balance_cents FROM cash_balance_snapshots
                       WHERE effective_week_start <= ?
                       ORDER BY effective_week_start DESC, id DESC LIMIT 1""",
                    (date.today().isoformat(),),
                ).fetchone()
                updates["starting_cash_cents"] = latest["balance_cents"] if latest else 0
            set_clause = ", ".join(f"{column} = ?" for column in updates)
            db.execute(
                f"UPDATE household_settings SET {set_clause}, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = 1",
                (*updates.values(),),
            )
            return _read_settings(db)
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=422, detail="Update violates a database constraint"
        ) from exc


@router.get("/pay-period-settings", response_class=HTMLResponse)
def pay_period_settings_page():
    """Edit the household's forecast controls."""
    return """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pay Period Settings · CashFlow Engine</title>
<style>
body{padding:24px 16px 48px}main{max-width:900px}
.forecast-setting-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,240px),1fr));gap:18px;margin-bottom:16px}
.forecast-setting-grid :is(input,select){width:100%}.forecast-setting-grid p{margin:6px 0 0}
#pay-period-settings-status{padding:10px;margin:12px 0 0}
</style></head><body><main>
<h1>Pay Period Settings</h1>
<section class="card"><form id="pay-period-settings-form">
<div class="forecast-setting-grid">
<div><label for="end-of-period-target">Minimum period-end buffer ($)</label>
<input id="end-of-period-target" name="end_of_period_target_cents" type="number" min="0" step="0.01" required aria-describedby="buffer-help">
<p class="muted" id="buffer-help">The forecast protects this cash balance at the end of each pay period.</p></div>
<div><label for="extra-debt-order">Extra debt payment order</label>
<select id="extra-debt-order" name="extra_debt_order" aria-describedby="order-help">
<option value="avalanche">Highest APR first</option><option value="snowball">Smallest balance first</option>
<option value="manual">Priority set in Bills &amp; Debt</option>
</select><p class="muted" id="order-help">Recommendations use the same available cash as spending.</p></div>
<div><label for="paycheck-group-window">Group paychecks within (days)</label>
<input id="paycheck-group-window" name="paycheck_group_window_days" type="number" min="0" max="14" step="1" required aria-describedby="window-help">
<p class="muted" id="window-help">Compare each payday with the first paycheck in its group. The period starts on the last payday in that group.</p></div>
</div><button id="save-forecast-settings" type="submit" disabled>Save settings</button>
</form><p id="pay-period-settings-status" class="status" role="status">Loading settings…</p>
</section></main>
<script>
const ui=window.CashFlowUI;
const form=document.getElementById("pay-period-settings-form");
const save=document.getElementById("save-forecast-settings");
const status=document.getElementById("pay-period-settings-status");
async function loadSettings(){
 const data=await ui.request("/api/household/settings");
 form.elements.paycheck_group_window_days.value=data.paycheck_group_window_days;
 form.elements.end_of_period_target_cents.value=(data.end_of_period_target_cents/100).toFixed(2);
 form.elements.extra_debt_order.value=data.extra_debt_order;
 save.disabled=false;
 ui.feedback(status,"");
}
form.addEventListener("submit",async event=>{
 event.preventDefault();
 save.disabled=true;
 try{
  await ui.request("/api/household/settings",{method:"PATCH",data:{
   paycheck_group_window_days:Number(form.elements.paycheck_group_window_days.value),
   end_of_period_target_cents:ui.cents(form.elements.end_of_period_target_cents.value),
   extra_debt_order:form.elements.extra_debt_order.value
  }});
  ui.feedback(status,"Forecast settings saved.");
 }catch(error){ui.feedback(status,error.message,true);}
 finally{save.disabled=false;}
});
loadSettings().catch(error=>ui.feedback(status,error.message,true));
</script></body></html>"""
