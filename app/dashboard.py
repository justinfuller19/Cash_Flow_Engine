"""Household dashboard summaries and payday checklist workflows."""
import sqlite3
from datetime import date, timedelta

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import ValidationError

from . import database
from .pay_period_forecast import forecast_edit_impact
from .pay_period_service import build_pay_period_forecast
from .savings import adjust_savings_contribution, refresh_last_savings_contribution_date
from .checklist_schemas import ChecklistItemOut, ChecklistItemUpdate

router = APIRouter()


def _financial_week(today: date | None = None) -> tuple[date, date]:
    """Return the household's current configured seven-day financial week."""
    today = today or date.today()
    with database.connect() as db:
        settings = db.execute(
            "SELECT financial_week_start FROM household_settings WHERE id = 1"
        ).fetchone()
    weekday_name = settings["financial_week_start"] if settings else "Friday"
    weekday_index = {
        "Monday": 0, "Tuesday": 1, "Wednesday": 2, "Thursday": 3,
        "Friday": 4, "Saturday": 5, "Sunday": 6,
    }.get(weekday_name, 4)
    start = today - timedelta(days=(today.weekday() - weekday_index) % 7)
    return start, start + timedelta(days=6)


def _ensure_automatic_checklist(forecast: dict | None = None) -> int:
    """Build this week's actions using the same obligations as the forecast."""
    start, end = _financial_week()
    cutoff = end.isoformat()
    if forecast is None:
        with database.connect() as db:
            forecast = build_pay_period_forecast(db)
    actions = []
    bill_shortfalls = {
        (item["bill_id"], item["due_date"]): item["shortfall_cents"]
        for item in forecast["bill_shortfalls"]
    }

    def add(category, name, due_date, amount, note, shortfall=0, goal_id=None):
        if amount > 0:
            actions.append({
                "category": category, "name": name, "due_date": due_date,
                "requested_cents": amount, "funded_cents": max(0, amount - shortfall),
                "unfunded_cents": min(amount, shortfall), "note": note, "savings_goal_id": goal_id,
            })

    for period in forecast["periods"]:
        for income in period["income_items"]:
            if income["date"] <= cutoff:
                add("income", "Confirm paycheck: " + income["name"], income["date"], income["amount_cents"],
                    "Record the paycheck in Transactions when received.")
        for bill in period["bills"]:
            if bill["due_date"] <= cutoff:
                shortfall = bill_shortfalls.get((bill["bill_id"], bill["due_date"]), 0)
                add("bill", "Pay bill: " + bill["name"], bill["due_date"], bill["amount_cents"],
                    "Record the payment in Transactions and link it to this bill.", shortfall)
        for payment in period["debt_events"]:
            if payment["type"] == "payment" and not payment["actual"] and payment["date"] <= cutoff:
                add("debt", "Pay debt: " + payment["debt_name"], payment["date"], payment["amount_cents"],
                    "Record the payment in Transactions and link it to this debt.")
        if period["is_current_period"]:
            for goal in period["savings"]:
                add("savings", "Save for: " + goal["name"], goal["date"], goal["amount_cents"],
                    "Planned contribution for this pay period.", goal_id=goal["goal_id"])

    # Saved checklist plans predate signed balances. The forecast keeps the actual cash value.
    starting_cash = max(0, forecast["current_cash_cents"])
    income_total = sum(action["requested_cents"] for action in actions if action["category"] == "income")
    total_available = max(0, starting_cash + income_total)
    allocated = sum(action["funded_cents"] for action in actions)
    unfunded = sum(action["unfunded_cents"] for action in actions)

    with database.connect() as db:
        plan = db.execute(
            """SELECT id FROM payday_plans
               WHERE is_auto_generated = 1 AND period_start = ? AND period_end = ?
                 AND status = 'active'
               ORDER BY id DESC LIMIT 1""",
            (start.isoformat(), end.isoformat()),
        ).fetchone()
        if plan is None:
            # The partial unique index makes this safe if two requests both
            # observed that no plan existed for the week. INSERT OR IGNORE lets
            # the losing request reuse the winner's plan instead of creating a
            # second checklist (or returning a uniqueness error).
            db.execute(
                """INSERT OR IGNORE INTO payday_plans
                   (plan_date, period_start, period_end, starting_cash_cents, debt_strategy,
                    status, is_auto_generated, income_cents, total_available_cents,
                    allocated_cents, unallocated_cents, unfunded_cents)
                   VALUES (?, ?, ?, ?, 'avalanche', 'active', 1, ?, ?, ?, ?, ?)""",
                (date.today().isoformat(), start.isoformat(), end.isoformat(),
                 starting_cash, income_total, total_available,
                 allocated, max(0, total_available - allocated), unfunded),
            )
            plan = db.execute(
                """SELECT id FROM payday_plans
                   WHERE is_auto_generated = 1 AND period_start = ? AND period_end = ?
                     AND status = 'active'
                   ORDER BY id DESC LIMIT 1""",
                (start.isoformat(), end.isoformat()),
            ).fetchone()
        plan_id = plan["id"]
        db.execute(
            """UPDATE payday_plans SET starting_cash_cents = ?, income_cents = ?,
               total_available_cents = ?, allocated_cents = ?, unallocated_cents = ?,
               unfunded_cents = ? WHERE id = ?""",
            (starting_cash, income_total, total_available,
             allocated, max(0, total_available - allocated), unfunded, plan_id),
        )

        existing_rows = db.execute(
            "SELECT * FROM plan_items WHERE plan_id = ? ORDER BY id", (plan_id,)
        ).fetchall()
        existing_by_key = {}
        for row in existing_rows:
            name = row["name"]
            if row["category"] == "debt" and name.startswith("Pay minimum: "):
                name = "Pay debt: " + name.removeprefix("Pay minimum: ")
            existing_by_key[(row["category"], name, row["due_date"])] = row
        retained_ids = set()
        for action in actions:
            key = (action["category"], action["name"], action["due_date"])
            old = existing_by_key.get(key)
            if old is None:
                db.execute(
                    """INSERT INTO plan_items
                       (plan_id, category, name, requested_cents, funded_cents,
                        unfunded_cents, due_date, note, savings_goal_id, status)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')""",
                    (plan_id, action["category"], action["name"], action["requested_cents"],
                     action["funded_cents"], action["unfunded_cents"], action["due_date"],
                     action["note"], action.get("savings_goal_id")),
                )
            else:
                retained_ids.add(old["id"])
                if old["status"] in ("completed", "skipped"):
                    continue
                db.execute(
                    """UPDATE plan_items SET requested_cents = ?, funded_cents = ?,
                       unfunded_cents = ?, note = ?, savings_goal_id = ? WHERE id = ?""",
                    (action["requested_cents"], action["funded_cents"],
                     action["unfunded_cents"], action["note"],
                     action.get("savings_goal_id"), old["id"]),
                )

        for old in existing_rows:
            if old["id"] not in retained_ids and old["status"] in ("pending", "attention") and old["actual_amount_cents"] is None:
                db.execute("DELETE FROM plan_items WHERE id = ?", (old["id"],))
    return plan_id


@router.get("/api/dashboard")
def dashboard_summary():
    with database.connect() as db:
        forecast = build_pay_period_forecast(db)
    automatic_plan_id = _ensure_automatic_checklist(forecast)
    lowest_cash = forecast["lowest_projected_cash_cents"]
    today = date.today()
    next_90 = today + timedelta(days=90)
    next_30 = today + timedelta(days=30)
    with database.connect() as db:
        people_count = db.execute("SELECT COUNT(*) FROM persons WHERE active = 1").fetchone()[0]

        person_names = {row["id"]: row["name"] for row in db.execute("SELECT id, name FROM persons")}
        paydays_by_source = {}
        for period in forecast["periods"]:
            for item in sorted(period["income_items"], key=lambda row: row["date"]):
                if item["date"] <= next_90.isoformat():
                    paydays_by_source.setdefault(item["income_source_id"], {
                        "name": f'{person_names.get(item["person_id"], "Household")} — {item["name"]}',
                        "amount_cents": item["amount_cents"], "date": item["date"],
                    })
        paydays = sorted(paydays_by_source.values(), key=lambda item: (item["date"], item["name"]))
        bills = sorted(
            ({"id": item["bill_id"], "name": item["name"], "date": item["due_date"],
              "amount_cents": item["amount_cents"], "category": item["category"], "autopay": item["autopay"]}
             for period in forecast["periods"] for item in period["bills"]
             if item["amount_cents"] and item["due_date"] <= next_30.isoformat()),
            key=lambda item: (item["date"], item["name"]),
        )

        debt_balances = {item["debt_id"]: item["current_balance_cents"] for item in forecast["projected_debts"]}
        debts = [
            {"id": item["debt_id"], "name": item["debt_name"], "date": item["date"],
             "minimum_payment_cents": item["amount_cents"], "balance_cents": debt_balances[item["debt_id"]]}
            for period in forecast["periods"] for item in period["debt_events"]
            if item["type"] == "payment" and not item["actual"]
            and item["amount_cents"] and item["date"] <= next_30.isoformat()
        ]
        debts.sort(key=lambda item: (item["date"], item["name"]))

        goals = []
        for row in db.execute(
            """SELECT id, name, target_amount_cents, current_balance_cents,
                      weekly_target_cents, contribution_per_period_cents, target_date, priority
               FROM savings_goals WHERE active = 1 ORDER BY priority, name COLLATE NOCASE"""
        ).fetchall():
            target = row["target_amount_cents"]
            goals.append({
                "id": row["id"], "name": row["name"], "target_amount_cents": target,
                "current_balance_cents": row["current_balance_cents"],
                "weekly_target_cents": row["weekly_target_cents"],
                "contribution_per_period_cents": row["contribution_per_period_cents"],
                "target_date": row["target_date"],
                "progress_percent": 100 if target == 0 else min(100, round(row["current_balance_cents"] / target * 100)),
            })

        plans = db.execute(
            """SELECT id, period_start, period_end, total_available_cents,
                      allocated_cents, unfunded_cents, status
               FROM payday_plans ORDER BY plan_date DESC, id DESC LIMIT 3"""
        ).fetchall()
        month_start = today.replace(day=1).isoformat()
        month_income = db.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM transactions WHERE transaction_date BETWEEN ? AND ? AND is_unconfirmed_schedule = 0 AND transaction_type = 'income' AND amount_cents > 0",
            (month_start, today.isoformat()),
        ).fetchone()[0]
        month_expenses = db.execute(
            "SELECT COALESCE(SUM(-amount_cents), 0) FROM transactions WHERE transaction_date BETWEEN ? AND ? AND is_unconfirmed_schedule = 0 AND transaction_type = 'expense' AND amount_cents < 0",
            (month_start, today.isoformat()),
        ).fetchone()[0]
        recent_transactions = db.execute(
            """SELECT id, transaction_date, category, transaction_type, description, amount_cents, account_name
               FROM transactions WHERE transaction_date <= ? AND is_unconfirmed_schedule = 0 ORDER BY transaction_date DESC, id DESC LIMIT 5""", (today.isoformat(),)
        ).fetchall()
        pending_count = db.execute(
            """SELECT COUNT(*) FROM plan_items
               WHERE plan_id = ? AND status IN ('pending', 'attention')""",
            (automatic_plan_id,),
        ).fetchone()[0]

    return {
        "today": today.isoformat(),
        "active_household_members": people_count,
        "safe_to_spend_cents": forecast["max_spendable_cents"],
        "projected_cash_shortfall_cents": max(0, -lowest_cash),
        "lowest_projected_cash_cents": lowest_cash,
        "forecast_weeks": 13,
        "next_paydays": paydays[:6],
        "upcoming_bills": bills[:8],
        "upcoming_debts": debts[:8],
        "savings_goals": goals[:6],
        "recent_plans": [dict(row) for row in plans],
        "month_income_cents": month_income,
        "month_expenses_cents": month_expenses,
        "recent_transactions": [dict(row) for row in recent_transactions],
        "pending_checklist_count": pending_count,
    }


@router.get("/api/checklist", response_model=list[ChecklistItemOut])
def list_checklist_items():
    plan_id = _ensure_automatic_checklist()
    with database.connect() as db:
        rows = db.execute(
            """SELECT pi.id, pi.plan_id, pp.period_start AS plan_period_start,
                      pp.period_end AS plan_period_end, pi.category, pi.name,
                      pi.requested_cents, pi.funded_cents, pi.unfunded_cents,
                      pi.due_date, pi.note, pi.status, pi.actual_amount_cents,
                      pi.actual_date
               FROM plan_items pi JOIN payday_plans pp ON pp.id = pi.plan_id
               WHERE pi.plan_id = ? AND pi.status IN ('pending', 'attention')
               ORDER BY COALESCE(pi.due_date, pp.period_start), pi.id""",
            (plan_id,),
        ).fetchall()
    return [dict(row) for row in rows]


@router.patch("/api/plan-items/{item_id}", response_model=ChecklistItemOut)
def update_checklist_item(item_id: int, body: ChecklistItemUpdate):
    updates = body.model_dump(exclude_unset=True)
    confirmed = updates.pop("confirm_reserved_bill_impact", False)
    if not updates:
        raise HTTPException(status_code=422, detail="no fields to update")
    if "actual_date" in updates and updates["actual_date"] is not None:
        updates["actual_date"] = updates["actual_date"].isoformat()
    if "status" in updates:
        updates["is_completed"] = int(updates["status"] == "completed")
    allowed = {"status", "actual_amount_cents", "actual_date", "is_completed"}
    if not set(updates) <= allowed:
        raise HTTPException(status_code=422, detail="unsupported field")
    try:
        with database.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                """SELECT pi.*, pp.period_start, pp.period_end
                   FROM plan_items pi JOIN payday_plans pp ON pp.id = pi.plan_id
                   WHERE pi.id = ?""", (item_id,)
            ).fetchone()
            if existing is None:
                raise HTTPException(status_code=404, detail="Checklist item not found")

            goal_id = existing["savings_goal_id"]
            if existing["category"] == "savings" and goal_id is not None and (
                "actual_amount_cents" in updates or "actual_date" in updates
            ):
                transaction_id = existing["actual_transaction_id"]
                old_transaction = db.execute(
                    """SELECT notes, transaction_date, transaction_type, amount_cents
                       FROM transactions WHERE id = ?""", (transaction_id,),
                ).fetchone()
                new_amount = updates.get("actual_amount_cents", existing["actual_amount_cents"])
                today = date.today().isoformat()
                transaction_date = updates.get("actual_date") or existing["actual_date"] or today
                if new_amount and transaction_date > today:
                    raise HTTPException(status_code=422, detail="Actual savings contributions cannot be dated in the future.")
                before = build_pay_period_forecast(db) if new_amount and not confirmed else None
                if old_transaction:
                    adjust_savings_contribution(
                        db, old_transaction["notes"], old_transaction["transaction_date"],
                        old_transaction["transaction_type"], old_transaction["amount_cents"], -1,
                    )
                if new_amount:
                    goal = db.execute("SELECT name FROM savings_goals WHERE id = ?", (goal_id,)).fetchone()
                    if goal is None:
                        raise HTTPException(status_code=422, detail="Linked savings goal no longer exists")
                    notes = f"cashflow_savings_goal_id={goal_id};"
                    description = f"Savings contribution — {goal['name']}"
                    if old_transaction:
                        db.execute(
                            """UPDATE transactions SET transaction_date = ?, description = ?, amount_cents = ?,
                                      transaction_type = 'expense', notes = ? WHERE id = ?""",
                            (transaction_date, description, -new_amount, notes, transaction_id),
                        )
                    else:
                        db.execute(
                            "INSERT OR IGNORE INTO categories (name, transaction_type) VALUES ('savings', 'expense')"
                        )
                        transaction_id = db.execute(
                            """INSERT INTO transactions
                               (transaction_date, category, transaction_type, description, amount_cents, notes)
                               VALUES (?, 'savings', 'expense', ?, ?, ?)""",
                            (transaction_date, description, -new_amount, notes),
                        ).lastrowid
                    adjust_savings_contribution(db, notes, transaction_date, "expense", -new_amount, 1)
                elif old_transaction:
                    db.execute("DELETE FROM surplus_allocations WHERE transaction_id = ?", (transaction_id,))
                    db.execute("DELETE FROM transactions WHERE id = ?", (transaction_id,))
                refresh_last_savings_contribution_date(db, goal_id)
                if before is not None:
                    impact = forecast_edit_impact(before, build_pay_period_forecast(db))
                    if impact["requires_confirmation"]:
                        raise HTTPException(status_code=409, detail={
                            "message": "This savings contribution would leave less cash for the forecast.",
                            **impact,
                        })
                updates["actual_transaction_id"] = transaction_id if new_amount else None
                updates["actual_date"] = transaction_date if new_amount else None

            assignments = ", ".join(f"{key} = ?" for key in updates)
            db.execute(f"UPDATE plan_items SET {assignments} WHERE id = ?", (*updates.values(), item_id))
            row = db.execute(
                """SELECT pi.id, pi.plan_id, pp.period_start AS plan_period_start,
                          pp.period_end AS plan_period_end, pi.category, pi.name,
                          pi.requested_cents, pi.funded_cents, pi.unfunded_cents,
                          pi.due_date, pi.note, pi.status, pi.actual_amount_cents,
                          pi.actual_date
                   FROM plan_items pi JOIN payday_plans pp ON pp.id = pi.plan_id
                   WHERE pi.id = ?""", (item_id,)
            ).fetchone()
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=422, detail="Checklist update violates a database constraint") from exc
    return dict(row)


@router.get("/checklist", response_class=HTMLResponse)
def checklist_page():
    return """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Payday Checklist · CashFlow Engine</title>
<style>
:root{font-family:system-ui,sans-serif;color:#172033;background:#f3f6fa}*{box-sizing:border-box}
body{margin:0;padding:24px 14px 48px}main{max-width:1050px;margin:auto}a{color:#0e7490;font-weight:650;text-decoration:none}
h1{color:#155e75;margin:8px 0}.muted{color:#5c687a;line-height:1.5}
.card{background:white;padding:20px;border-radius:16px;box-shadow:0 8px 28px #172b4d0d;margin-top:18px}
.item{padding:16px 0;border-top:1px solid #e2e8f0}.item:first-child{border-top:0}.title{font-weight:700}
.detail{color:#5c687a;font-size:.9rem;margin-top:4px}.controls{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,170px),1fr));gap:10px;align-items:end;margin-top:12px}
label{display:block;font-size:.9rem;font-weight:650;margin-bottom:5px}input,select{width:100%;padding:9px;border:1px solid #cbd5e1;border-radius:8px;font:inherit}
button{border:0;border-radius:8px;padding:10px 12px;background:#0e7490;color:white;font-weight:700;cursor:pointer}
button:disabled{opacity:.55}.status{padding:12px;border-radius:9px;background:#e0f2fe;color:#075985}.error{background:#fee2e2;color:#991b1b}.status[hidden]{display:none}
</style></head><body><main><h1>Payday Checklist</h1>
<p class="muted">Review scheduled bills, debt minimums and paychecks this financial week. Record cash activity in Activity and confirmed savings here or under Savings Goals.</p>
<div id="status" class="status" role="status" aria-live="polite" hidden></div>
<section class="card"><div id="items">Loading checklist…</div><nav id="checklist-pagination" aria-label="Checklist pages" class="controls"></nav></section></main>
<script>
const ui=window.CashFlowUI;
const {element:el,dollars,dateLabel}=ui;
const statusBox=document.getElementById("status");
const pageSize=10;
let checklistItems=[],page=1;
const statusOptions=[
 {value:"pending",label:"Pending"},{value:"attention",label:"Needs attention"},
 {value:"completed",label:"Mark complete"},{value:"skipped",label:"Skip on checklist"}
];
function action(label,handle,style="cfe-secondary"){
 const button=el("button",style,label);
 button.type="button";
 button.addEventListener("click",async event=>{
  try{await handle(event.currentTarget);}catch(error){ui.feedback(statusBox,error.message,true);}
 });
 return button;
}
async function updateStatus(item,button){
 const updated=await ui.dialog({
  title:"Update checklist status",
  description:item.name+". This changes the checklist status only.",
  fields:[{name:"status",label:"Status",type:"select",value:item.status,options:statusOptions,full:true}],
  submitLabel:"Save status",
  onSubmit:values=>ui.request("/api/plan-items/"+item.id,{method:"PATCH",data:values})
 },button);
 if(updated)await ui.refreshAfterSave(refresh,statusBox,"Checklist status saved.");
}
async function recordSavings(item,button){
 const today=ui.localDate();
 const saved=await ui.dialog({
  title:"Record savings contribution",
  description:item.name+". Record the money you already moved into savings.",
  fields:[
   ui.money("actual_amount_cents","Amount contributed ($)",item.actual_amount_cents,{zero:false}),
   {name:"actual_date",label:"Transfer date",type:"date",value:item.actual_date||today,max:today,required:true}
  ],
  submitLabel:"Record contribution",
  onSubmit:values=>ui.saveWithImpact("/api/plan-items/"+item.id,"PATCH",{...values,status:"completed"},"Record anyway")
 },button);
 if(saved)await ui.refreshAfterSave(refresh,statusBox,"Contribution recorded in your cash ledger and savings balance.");
}
function render(){
 const root=document.getElementById("items");
 const nav=document.getElementById("checklist-pagination");
 root.replaceChildren();nav.replaceChildren();
 if(!checklistItems.length){root.append(el("p","muted","No checklist actions to review."));return;}
 const pageCount=Math.ceil(checklistItems.length/pageSize);
 page=Math.min(page,pageCount);
 const start=(page-1)*pageSize;
 for(const item of checklistItems.slice(start,start+pageSize)){
  const card=el("article","item");
  const savings=item.category==="savings";
  card.append(el("h2","title",item.name),el("p","detail",dollars(item.requested_cents)+
   (savings?" planned":" scheduled")+(item.due_date?" · "+dateLabel(item.due_date,true):"")));
  if(item.unfunded_cents)card.append(el("p","detail dashboard-attention",dollars(item.unfunded_cents)+" projected shortfall"));
  if(item.status==="attention")card.append(el("p","detail","Marked for attention"));
  const controls=el("div","cfe-actions");
  if(savings){
   controls.append(action("Record contribution",button=>recordSavings(item,button),""));
  }else{
   const names={income:"Record income",bill:"Record payment",debt:"Record payment"};
   const recordAction=names[item.category];
   if(recordAction){
    const link=el("a","cfe-button",recordAction);
    link.href="/transactions?record="+(item.category==="income"?"income":"expense")+
     "&description="+encodeURIComponent(item.name.replace(/^[^:]+: /,""));
    controls.append(link);
   }
  }
  controls.append(action("Update status",button=>updateStatus(item,button)));
  card.append(controls);
  root.append(card);
 }
 if(pageCount>1){
  const previous=action("Previous",()=>{page--;render();});
  previous.disabled=page===1;
  const next=action("Next",()=>{page++;render();});
  next.disabled=page===pageCount;
  nav.append(previous,el("span","detail","Page "+page+" of "+pageCount),next);
 }
}
async function refresh(){checklistItems=await ui.request("/api/checklist");render();}
refresh().catch(error=>ui.feedback(statusBox,"Checklist unavailable. "+error.message,true));
</script></body></html>"""
