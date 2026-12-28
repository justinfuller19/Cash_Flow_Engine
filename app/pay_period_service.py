"""Build the rolling pay-period forecast from saved household records."""
from __future__ import annotations

from bisect import bisect_right
from calendar import monthrange
from collections import defaultdict
from datetime import date, timedelta

from fastapi import HTTPException

from .forecast import occurrences_around
from .cash_protection import allocate_savings, available_from, cash_timeline
from .pay_period_forecast import project_debt_schedule
from .savings import _savings_goal_id_from_notes
from .pay_periods import group_paychecks


def _add_months(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 + months
    year, month0 = divmod(index, 12)
    month = month0 + 1
    if year > 9999:
        return date.max
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def _financial_week_start(today: date, weekday_name: str) -> date:
    weekday = {
        "Monday": 0, "Tuesday": 1, "Wednesday": 2, "Thursday": 3,
        "Friday": 4, "Saturday": 5, "Sunday": 6,
    }.get(weekday_name, 4)
    return today - timedelta(days=(today.weekday() - weekday) % 7)


def _as_date(value) -> date | None:
    return date.fromisoformat(value) if value else None


def _money(value) -> int:
    amount = int(value or 0)
    if amount < 0:
        raise ValueError("Stored forecast amounts cannot be negative")
    return amount


def _build_periods(payday_dates: set[date], today: date, horizon_end: date, window_days: int) -> list[dict]:
    groups = group_paychecks(sorted(payday_dates), window_days)
    if not groups:
        return [{
            "period_start": today,
            "period_end": horizon_end,
            "paycheck_dates": (),
            "is_current_period": True,
            "synthetic_current_period": True,
        }]
    current_index = next(
        (i for i, group in enumerate(groups)
         if group["period_start"] <= today
         and (group["period_end"] is None or today <= group["period_end"])),
        None,
    )
    result = []
    if current_index is None:
        first_future = next((g for g in groups if g["period_start"] > today), None)
        if first_future is None:
            # A one-time/irregular schedule may have no future payday. Keep a
            # current planning window rather than inventing future income.
            result.append({
                "period_start": today,
                "period_end": horizon_end,
                "paycheck_dates": (),
                "is_current_period": True,
                "synthetic_current_period": True,
            })
            return result
        result.append({
            "period_start": today,
            "period_end": min(horizon_end, first_future["period_start"] - timedelta(days=1)),
            "paycheck_dates": (),
            "is_current_period": True,
            "synthetic_current_period": True,
        })
        selected_groups = [g for g in groups if today < g["period_start"] <= horizon_end]
    else:
        selected_groups = groups[current_index:]
    for group in selected_groups:
        if group["period_start"] > horizon_end:
            continue
        result.append({
            **group,
            "period_end": (group["period_end"] if group["period_end"] and group["period_end"] <= horizon_end + timedelta(days=32)
                           else horizon_end),
            "is_current_period": False if current_index is None else group is groups[current_index],
            "synthetic_current_period": False,
        })
    return result


def _match_paychecks(occurrences: list[dict], transactions: list[dict]) -> dict[int, dict]:
    """Match each ledger entry to at most one paycheck, preferring explicit links."""
    candidates = []
    for tx in transactions:
        tx_day = _as_date(tx["transaction_date"])
        description = (tx.get("description") or "").lower()
        if tx["linked_obligation_type"] == "income":
            eligible = [item for item in occurrences if item["income_source_id"] == tx["linked_obligation_id"]
                        and abs((item["date"] - tx_day).days) <= 7]
        elif tx["linked_obligation_type"] is None:
            same_amount = [item for item in occurrences if item["amount_cents"] == tx["amount_cents"]
                           and abs((item["date"] - tx_day).days) <= 2]
            eligible = [item for item in same_amount if item["name"].strip().lower() in description]
            if not eligible and "paycheck" in description and len(same_amount) == 1:
                eligible = same_amount
        else:
            continue
        candidates.extend(
            (tx["linked_obligation_type"] is None, abs((item["date"] - tx_day).days),
             tx["id"], item["date"], item["income_source_id"], item)
            for item in eligible
        )
    matched = {}
    used_occurrences = set()
    for _, _, tx_id, day, source_id, item in sorted(candidates, key=lambda candidate: candidate[:-1]):
        occurrence = (source_id, day)
        if tx_id not in matched and occurrence not in used_occurrences:
            matched[tx_id] = item
            used_occurrences.add(occurrence)
    return matched


def _bill_paid_by_occurrence(bill, due_dates, transactions, today):
    """Assign each linked payment to its nearest eligible due date once."""
    flex = bill["flexible_window_days"] or 0
    paid = defaultdict(lambda: [0, 0, []])
    for tx in transactions:
        if tx["linked_obligation_type"] != "bill" or tx["linked_obligation_id"] != bill["id"]:
            continue
        paid_on = _as_date(tx["transaction_date"])
        # The user explicitly linked this expense. Prefer the nearest date
        # within the normal window, then an older occurrence for late
        # payments outside the window. Never credit two occurrences.
        distance = lambda due: (abs((paid_on - due).days), due)
        nearby = (due for due in due_dates if abs((paid_on - due).days) <= max(7, flex))
        nearest = min(nearby, key=distance, default=None)
        if nearest is None:
            nearest = max((due for due in due_dates if due <= paid_on), default=None)
        if nearest is not None:
            amount = abs(tx["amount_cents"])
            paid[nearest][0 if paid_on <= today else 1] += amount
            if paid_on > max(nearest, today):
                paid[nearest][2].append((paid_on.isoformat(), amount))
    return paid


def build_pay_period_forecast(db, today: date | None = None) -> dict:
    """Project actual cash forward through dated obligations and payroll."""
    today = today or date.today()
    if not db.in_transaction:
        db.execute("BEGIN")
    if not date(1, 4, 1) <= today <= date(9999, 10, 1):
        raise ValueError("Forecast date is too close to the calendar limit.")
    today_text = today.isoformat()
    settings = db.execute("SELECT * FROM household_settings WHERE id = 1").fetchone()
    if settings is None:
        raise HTTPException(status_code=500, detail="Household settings are not initialized")
    snapshot = db.execute(
        """SELECT effective_week_start, COALESCE(dated_balance_cents, balance_cents) AS balance_cents,
                  included_transaction_id, scheduled_activity_included
           FROM cash_balance_snapshots WHERE effective_week_start <= ?
           ORDER BY effective_week_start DESC, id DESC LIMIT 1""",
        (today_text,),
    ).fetchone()
    anchor = _as_date(snapshot["effective_week_start"]) if snapshot else _financial_week_start(today, settings["financial_week_start"])
    included_id = snapshot["included_transaction_id"] if snapshot else None
    obligation_start = anchor if snapshot else today
    if snapshot and snapshot["scheduled_activity_included"]:
        obligation_start += timedelta(days=1)
    activity = db.execute(
        """SELECT COALESCE(SUM(amount_cents), 0) FROM transactions
           WHERE (transaction_date > ? OR (transaction_date = ? AND id > ?))
             AND transaction_date <= ? AND is_unconfirmed_schedule = 0
             AND transaction_type IN ('income', 'expense')""",
        (anchor.isoformat(), anchor.isoformat(), -1 if included_id is None else included_id, today_text),
    ).fetchone()[0]
    starting_cash = (snapshot["balance_cents"] if snapshot else settings["starting_cash_cents"]) + activity

    goals = [dict(row) for row in db.execute(
        """SELECT * FROM savings_goals WHERE active = 1
           ORDER BY target_date IS NULL, target_date, priority, id"""
    )]
    bills = [dict(row) for row in db.execute("SELECT * FROM bills WHERE active = 1 ORDER BY id")]
    debts = [dict(row) for row in db.execute("SELECT * FROM credit_cards WHERE active = 1 ORDER BY id")]
    latest_known = db.execute(
        """SELECT MAX(day) FROM (
              SELECT MAX(next_payday) AS day FROM income_sources WHERE active = 1
              UNION ALL SELECT MAX(end_date) FROM income_sources WHERE active = 1
              UNION ALL SELECT MAX(o.end_date) FROM income_amount_overrides o
                        JOIN income_sources i ON i.id = o.income_source_id WHERE i.active = 1
              UNION ALL SELECT MAX(next_due_date) FROM bills WHERE active = 1
              UNION ALL SELECT MAX(o.due_date) FROM bill_occurrence_overrides o
                        JOIN bills b ON b.id = o.bill_id WHERE b.active = 1
              UNION ALL SELECT MAX(next_due_date) FROM credit_cards WHERE active = 1
              UNION ALL SELECT MAX(interest_date) FROM credit_cards WHERE active = 1
              UNION ALL SELECT MAX(target_date) FROM savings_goals WHERE active = 1
              UNION ALL SELECT MAX(transaction_date) FROM transactions
                        WHERE is_unconfirmed_schedule = 0 AND transaction_type IN ('income', 'expense')
             )"""
    ).fetchone()[0]
    latest_known = _as_date(latest_known) or today
    max_end = min(_add_months(today, 60), date(9999, 10, 31))
    plan_through = min(max_end, max(_add_months(today, 12), _add_months(latest_known, 3)))
    calendar_end = min(plan_through + timedelta(days=48), date(9999, 12, 1))
    # A fixed history boundary keeps dense paycheck groups from shifting
    # their alignment as the forecasting date moves by a day.
    history_start = min(date(2000, 1, 1), _shift_days(today, -120))
    history_start = max(date(1, 3, 1), history_start)
    incomes = []
    payday_dates = set()
    for source in db.execute(
        """SELECT i.* FROM income_sources i JOIN persons p ON p.id = i.person_id
           WHERE i.active = 1 AND p.active = 1 ORDER BY i.id"""
    ):
        next_payday = _as_date(source["next_payday"])
        if next_payday is None:
            continue
        overrides = db.execute(
            "SELECT * FROM income_amount_overrides WHERE income_source_id = ? ORDER BY start_date", (source["id"],)
        ).fetchall()
        end_date = _as_date(source["end_date"])
        for day in occurrences_around(next_payday, source["frequency"], history_start, calendar_end):
            if (today <= day < next_payday) or (end_date and day > end_date):
                continue
            payday_dates.add(day)
            if day < today - timedelta(days=14):
                continue
            text_day = day.isoformat()
            amount = next((row["amount_cents"] for row in overrides
                           if row["start_date"] <= text_day <= row["end_date"]), source["net_amount_cents"])
            incomes.append({"income_source_id": source["id"], "name": source["name"], "person_id": source["person_id"],
                            "date": day, "amount_cents": _money(amount)})

    periods = _build_periods(payday_dates, today, plan_through, settings["paycheck_group_window_days"])
    horizon_end = periods[-1]["period_end"]
    starts = [p["period_start"] for p in periods]
    for period in periods:
        period.update(start_date=period["period_start"].isoformat(), end_date=period["period_end"].isoformat(),
                      income_items=[], bills=[], transactions=[])

    def owner(day):
        index = bisect_right(starts, day) - 1
        return periods[index] if index >= 0 and day <= periods[index]["period_end"] else None

    grouped = {day: p["period_start"] for p in periods for day in p["paycheck_dates"]}
    future = [dict(row) for row in db.execute(
        """SELECT * FROM transactions WHERE transaction_date > ? AND transaction_date <= ?
           AND is_unconfirmed_schedule = 0 AND transaction_type IN ('income', 'expense')
           ORDER BY transaction_date, id""", (today_text, horizon_end.isoformat())
    )]
    receipts = [dict(row) for row in db.execute(
        """SELECT * FROM transactions WHERE transaction_type = 'income' AND is_unconfirmed_schedule = 0
           AND transaction_date BETWEEN ? AND ?""",
        ((today - timedelta(days=7)).isoformat(), horizon_end.isoformat()),
    )]
    matches = _match_paychecks(incomes, receipts)
    replaced = {(item["income_source_id"], item["date"]) for item in matches.values()}
    for item in incomes:
        day = item["date"]
        if day in grouped and day >= max(today, obligation_start) and (item["income_source_id"], day) not in replaced:
            period = owner(grouped[day])
            period["income_items"].append({**item, "date": day.isoformat(), "period_start_date": period["start_date"]})
    for tx in future:
        day = _as_date(tx["transaction_date"])
        match = matches.get(tx["id"])
        if match and match["date"] in grouped:
            day = max(day, grouped[match["date"]])
        period = owner(day)
        if period:
            period["transactions"].append({
                "transaction_id": tx["id"], "date": day.isoformat(), "recorded_date": tx["transaction_date"],
                "description": tx["description"], "type": tx["transaction_type"],
                "amount_cents": abs(tx["amount_cents"]),
            })

    overrides = {(row["bill_id"], row["due_date"]): dict(row)
                 for row in db.execute("SELECT * FROM bill_occurrence_overrides")}
    bill_transactions = [dict(row) for row in db.execute(
        """SELECT * FROM transactions WHERE linked_obligation_type = 'bill' AND is_unconfirmed_schedule = 0
           AND transaction_type = 'expense' AND transaction_date BETWEEN ? AND ?""",
        (_shift_days(obligation_start, -366).isoformat(), horizon_end.isoformat()),
    )]
    for bill in bills:
        first_due = _as_date(bill["next_due_date"])
        day_of_month = bill["due_day_of_month"]
        bill_anchor = first_due
        if bill_anchor is None and day_of_month:
            bill_anchor = date(today.year, today.month, min(day_of_month, monthrange(today.year, today.month)[1]))
        if bill_anchor is None:
            continue
        due_dates = occurrences_around(
            bill_anchor, bill["frequency"], _shift_days(obligation_start, -366), horizon_end + timedelta(days=31)
        )
        if day_of_month and bill["frequency"] in {
            "monthly", "every_two_months", "quarterly", "every_three_months",
            "every_four_months", "every_six_months", "yearly",
        }:
            due_dates = [
                first_due if first_due and (day.year, day.month) == (first_due.year, first_due.month)
                else day.replace(day=min(day_of_month, monthrange(day.year, day.month)[1]))
                for day in due_dates
            ]
        if first_due:
            due_dates = [day for day in due_dates if day >= first_due]
        active_due = [day for day in due_dates if overrides.get((bill["id"], day.isoformat()), {}).get("status") != "cancelled"]
        payments = _bill_paid_by_occurrence(bill, active_due, bill_transactions, today)
        for day in due_dates:
            if not obligation_start <= day <= horizon_end:
                continue
            override = overrides.get((bill["id"], day.isoformat()))
            cancelled = bool(override and override["status"] == "cancelled")
            if override and override["amount_cents"] is not None:
                scheduled = override["amount_cents"]
            else:
                scheduled = 0 if cancelled else bill["amount_cents"]
            actual, pending, late = payments.get(day, (0, 0, []))
            actual = min(scheduled, actual)
            pending_amount = min(scheduled - actual, pending)
            late_remaining = max(0, pending_amount - (pending - sum(amount for _, amount in late)))
            settlements = []
            for paid_on, payment in sorted(late):
                reserved = min(late_remaining, payment)
                if reserved:
                    settlements.append((paid_on, reserved))
                    late_remaining -= reserved
            owner(max(today, day))["bills"].append({
                "bill_id": bill["id"], "name": bill["name"], "category": bill["category"],
                "due_date": day.isoformat(), "amount_cents": scheduled - actual - pending_amount,
                "scheduled_amount_cents": scheduled, "paid_amount_cents": actual,
                "pending_payment_cents": pending_amount, "late_settlements": settlements,
                "autopay": bool(bill["autopay"]), "is_overridden": bool(override), "cancelled": cancelled,
            })

    payments = []
    debt_by_id = {debt["id"]: debt for debt in debts}
    for tx in db.execute(
        """SELECT * FROM transactions WHERE transaction_type = 'expense' AND linked_obligation_type = 'debt'
           AND is_unconfirmed_schedule = 0 AND transaction_date <= ?
           AND (transaction_date >= ? OR debt_balance_applied = 0)""",
        (horizon_end.isoformat(), _shift_days(min(today, obligation_start), -31).isoformat()),
    ):
        debt = debt_by_id.get(tx["linked_obligation_id"])
        if not debt:
            continue
        actual = tx["transaction_date"] <= today_text
        amount = abs(tx["amount_cents"])
        if actual and not tx["debt_balance_applied"]:
            debt["balance_cents"] = max(0, debt["balance_cents"] - amount)
        payments.append({"debt_id": debt["id"], "date": tx["transaction_date"], "amount_cents": amount,
                         "already_applied": actual, "extra_only": bool(tx["extra_debt_payment"])})
    debt_projection = project_debt_schedule(debts, periods, today_text, payments,
                                            obligation_start=obligation_start.isoformat())
    for period, debt_period in zip(periods, debt_projection["periods"]):
        period.update(debt_events=debt_period["debt_events"], debt_payments_cents=debt_period["debt_payments_cents"],
                      estimated_interest_cents=debt_period["estimated_interest_cents"])

    actual_savings = defaultdict(int)
    for tx in db.execute(
        """SELECT amount_cents, notes FROM transactions WHERE transaction_date BETWEEN ? AND ?
           AND transaction_type = 'expense' AND is_unconfirmed_schedule = 0 AND notes LIKE '%cashflow_savings_goal_id=%'""",
        (periods[0]["start_date"], today_text),
    ):
        actual_savings[_savings_goal_id_from_notes(tx["notes"])] += abs(tx["amount_cents"])

    for goal in goals:
        if goal["target_date"] and goal["target_date"] < today_text:
            goal["recorded_after_deadline_cents"] = db.execute(
                """SELECT COALESCE(SUM(-amount_cents), 0) FROM transactions
                   WHERE transaction_type = 'expense' AND is_unconfirmed_schedule = 0
                     AND transaction_date > ? AND transaction_date <= ? AND notes LIKE ?""",
                (goal["target_date"], today_text, f"%cashflow_savings_goal_id={goal['id']};%"),
            ).fetchone()[0]

    buffer_cents = settings["end_of_period_target_cents"]
    checkpoints = {goal["target_date"] for goal in goals if goal["target_date"]}
    mandatory, _, _ = cash_timeline(periods, starting_cash, buffer_cents, today_text, checkpoints)
    savings_by_period, savings = allocate_savings(
        goals, periods, mandatory, today_text, horizon_end.isoformat(), actual_savings,
    )
    for period in periods:
        period["savings"] = savings_by_period[period["start_date"]]
    timeline, shortfalls, balances = cash_timeline(periods, starting_cash, buffer_cents, today_text, checkpoints)
    spendable = max(0, available_from(timeline)[0]) if snapshot and latest_known <= horizon_end else 0
    warnings = [{**item, "start_date": item["due_date"]} for item in shortfalls]
    response_periods = _summarize_periods(periods, balances, buffer_cents, warnings)
    for goal in savings:
        if goal["deadline_shortfall_cents"] or goal["deadline_beyond_horizon"]:
            warnings.append({
                "type": "savings_beyond_horizon" if goal["deadline_beyond_horizon"] else "savings_shortfall",
                "start_date": goal["target_date"], "name": goal["name"], "shortfall_cents": goal["deadline_shortfall_cents"],
            })
    for day, cash, _ in timeline:
        if cash < 0:
            warnings.append({"type": "negative_cash", "start_date": day, "shortfall_cents": -cash})
            break
    if latest_known > horizon_end:
        warnings.append({"type": "horizon_limit", "start_date": horizon_end.isoformat()})
    order = settings["extra_debt_order"]
    return {
        "generated_on": today_text, "horizon_end": horizon_end.isoformat(),
        "display_through": _add_months(today, 3).isoformat(),
        "current_cash_cents": starting_cash, "cash_baseline_confirmed": bool(snapshot),
        "cash_snapshot_date": anchor.isoformat() if snapshot else None,
        "unconfirmed_schedule_count": db.execute(
            "SELECT COUNT(*) FROM transactions WHERE is_unconfirmed_schedule = 1"
        ).fetchone()[0],
        "end_of_period_target_cents": buffer_cents,
        "reserved_cash_cents": max(0, starting_cash - spendable),
        "max_spendable_cents": spendable, "safe_to_spend_cents": spendable,
        "spendable_while_keeping_target_cents": spendable,
        "lowest_projected_cash_cents": min(cash for _, cash, _ in timeline),
        "target_maintainable": all(cash >= floor for _, cash, floor in timeline),
        "warnings": sorted(warnings, key=lambda warning: warning["start_date"]), "periods": response_periods,
        "bill_shortfalls": [item for item in shortfalls if item["type"] == "bill_underfunded"],
        "debt_shortfalls": [item for item in shortfalls if item["type"] == "debt_minimum_underfunded"],
        "projected_debts": debt_projection["debts"], "savings_goals": savings,
        "extra_debt_order": order,
        "extra_debt_recommendations": _suggest_extra_payments(debts, payments, order, spendable),
    }


def _shift_days(day, days):
    return date.fromordinal(max(1, min(date.max.toordinal(), day.toordinal() + days)))


def _summarize_periods(periods, balances, buffer_cents, warnings):
    result = []
    required_ending = buffer_cents
    for period, (opening, ending, required_opening) in reversed(list(zip(periods, balances))):
        buffer_gap = max(0, buffer_cents - ending)
        if buffer_gap:
            warnings.append({"type": "buffer_shortfall", "start_date": period["end_date"], "shortfall_cents": buffer_gap})
        net = ending - opening
        income = sum(item["amount_cents"] for item in period["income_items"]) + sum(
            item["amount_cents"] for item in period["transactions"] if item["type"] == "income"
        )
        result.append({
            "start_date": period["start_date"], "end_date": period["end_date"],
            "paycheck_dates": [day.isoformat() for day in period["paycheck_dates"]],
            "is_current_period": period["is_current_period"],
            **{key: period[key] for key in ("income_items", "bills", "savings", "debt_events", "transactions",
                                           "debt_payments_cents", "estimated_interest_cents")},
            "starting_cash_cents": opening, "projected_ending_cash_cents": ending,
            "income_cents": income, "outflow_cents": income - net,
            "bills_cents": sum(item["amount_cents"] for item in period["bills"]),
            "savings_cents": sum(item["amount_cents"] for item in period["savings"]),
            "other_expenses_cents": sum(item["amount_cents"] for item in period["transactions"] if item["type"] == "expense"),
            "required_ending_cash_cents": required_ending,
            "carry_out_above_target_cents": required_ending - buffer_cents,
            "target_shortfall_cents": max(0, required_ending - ending),
            "below_target_cents": buffer_gap, "negative_cash_shortfall_cents": max(0, -ending),
        })
        required_ending = max(buffer_cents, required_opening, required_ending - net)
    return list(reversed(result))


def _suggest_extra_payments(debts, payments, order, unallocated):
    pending = defaultdict(int)
    for payment in payments:
        if not payment["already_applied"]:
            pending[payment["debt_id"]] += payment["amount_cents"]
    keys = {
        "avalanche": lambda debt: (-debt["apr_percent"], debt["balance_cents"], debt["id"]),
        "snowball": lambda debt: (debt["balance_cents"], -debt["apr_percent"], debt["id"]),
        "manual": lambda debt: (debt["extra_payment_priority"], debt["id"]),
    }
    recommendations = []
    for debt in sorted(debts, key=keys[order]):
        amount = min(unallocated, max(0, debt["balance_cents"] - pending[debt["id"]]))
        if amount:
            recommendations.append({"debt_id": debt["id"], "name": debt["name"], "amount_cents": amount})
            unallocated -= amount
    return recommendations


def settle_recorded_debt_payments(db, today=None):
    """Apply previously entered future-dated payments on or after their date."""
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    payments = db.execute(
        """SELECT id, linked_obligation_id, amount_cents FROM transactions
           WHERE transaction_type = 'expense' AND linked_obligation_type = 'debt'
             AND transaction_date <= ? AND debt_balance_applied = 0
           ORDER BY transaction_date, id""", ((today or date.today()).isoformat(),)
    ).fetchall()
    for payment in payments:
        debt = db.execute("SELECT balance_cents FROM credit_cards WHERE id = ?",
                          (payment["linked_obligation_id"],)).fetchone()
        amount = min(debt["balance_cents"], abs(payment["amount_cents"])) if debt else 0
        db.execute("UPDATE credit_cards SET balance_cents = balance_cents - ? WHERE id = ?",
                   (amount, payment["linked_obligation_id"]))
        db.execute("UPDATE transactions SET debt_balance_applied = 1, debt_principal_applied_cents = ? WHERE id = ?",
                   (amount, payment["id"]))
