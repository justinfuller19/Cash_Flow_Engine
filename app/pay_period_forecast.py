"""Project minimum debt payments and compare reconciled forecast changes."""
from collections.abc import Mapping, Sequence
from decimal import Decimal, ROUND_HALF_UP


def project_debt_schedule(debts: Sequence[Mapping], periods: Sequence[Mapping[str, str]],
                          as_of_date: str, actual_payments: Sequence[Mapping] = (), *,
                          obligation_start: str | None = None) -> dict:
    """Project monthly interest and planned payments chronologically.

    Interest is posted before a payment when both fall on the same date.
    Monthly estimates use APR / 12. Daily simple estimates accrue on the
    changing balance since the forecast date. Amounts round half-up at the
    estimate date. Minimum payments and balances stop at zero;
    estimated interest is returned as forecast data only, never persisted.
    """
    from calendar import monthrange
    from datetime import date

    as_of = date.fromisoformat(as_of_date)
    due_start = date.fromisoformat(obligation_start) if obligation_start else as_of
    parsed_periods = [
        (date.fromisoformat(p["start_date"]), date.fromisoformat(p["end_date"]), p)
        for p in periods
    ]
    if not parsed_periods:
        return {"periods": [], "debts": []}
    horizon_end = max(end for _, end, _ in parsed_periods)
    period_totals = {
        p.get("start_date"): {"debt_payments_cents": 0, "estimated_interest_cents": 0,
                              "debt_events": []}
        for _, _, p in parsed_periods
    }
    debt_results = []

    def monthly_dates(anchor_text: str | None, day_of_month: int | None = None,
                      start: date = as_of) -> list[date]:
        if not anchor_text and not day_of_month:
            return []
        anchor = date.fromisoformat(anchor_text) if anchor_text else as_of
        anchor_month = date(anchor.year, anchor.month, 1)
        as_of_month = date(start.year, start.month, 1)
        cursor = max(anchor_month, as_of_month)
        dates = []
        while cursor <= horizon_end:
            day = min(day_of_month or anchor.day, monthrange(cursor.year, cursor.month)[1])
            candidate = anchor if anchor_text and cursor == anchor_month else date(cursor.year, cursor.month, day)
            if max(start, anchor if anchor_text else start) <= candidate <= horizon_end:
                dates.append(candidate)
            next_month = cursor.month + 1
            cursor = date(cursor.year + (next_month > 12), 1 if next_month > 12 else next_month, 1)
        return dates

    events = []
    actual_by_debt: dict[int, list[Mapping]] = {}
    for payment in actual_payments:
        debt_id = payment.get("debt_id")
        day = date.fromisoformat(payment["date"])
        amount = payment.get("amount_cents")
        if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
            raise ValueError("actual payment amounts must be positive integer cents")
        if day <= horizon_end:
            actual_by_debt.setdefault(debt_id, []).append(payment)

    for debt in debts:
        debt_id = debt.get("id")
        balance = debt.get("balance_cents", 0)
        minimum = debt.get("minimum_payment_cents", 0)
        apr = debt.get("apr_percent", 0)
        for name, value in (("balance_cents", balance), ("minimum_payment_cents", minimum)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if isinstance(apr, bool) or not isinstance(apr, (int, float)) or apr < 0:
            raise ValueError("apr_percent must be non-negative")
        due_anchor = debt.get("next_due_date")
        first_due = date.fromisoformat(due_anchor) if due_anchor else None
        due_day = debt.get("due_day_of_month") or (first_due.day if first_due else None)
        method = debt.get("interest_method", "monthly")
        if apr and method != "off":
            interest_anchor = debt.get("interest_date")
            cycle_day = due_day if not interest_anchor else None
            for day in monthly_dates(interest_anchor, cycle_day):
                events.append((day, 0, debt_id, debt, "interest"))
        scheduled_payment_dates = monthly_dates(due_anchor, due_day, due_start)
        paid_by_due_date = {}
        late_by_due_date = {}
        for payment in actual_by_debt.get(debt_id, []):
            paid_on = date.fromisoformat(payment["date"])
            if due_day and not payment.get("extra_only"):
                # Consider the preceding cycle even when the saved next due
                # date has already advanced. A payment can cover only one cycle.
                month_index = paid_on.year * 12 + paid_on.month - 1
                nearby_due_dates = []
                for offset in (-1, 0, 1):
                    year, month0 = divmod(month_index + offset, 12)
                    month = month0 + 1
                    candidate = date(year, month, min(due_day, monthrange(year, month)[1]))
                    if first_due and (year, month) == (first_due.year, first_due.month):
                        candidate = first_due
                    nearby_due_dates.append(candidate)
                nearest = min(nearby_due_dates, key=lambda due: (abs((paid_on - due).days), due))
                paid_by_due_date[nearest] = paid_by_due_date.get(nearest, 0) + payment["amount_cents"]
                if not payment.get("already_applied") and paid_on > max(nearest, as_of):
                    late_by_due_date.setdefault(nearest, []).append((payment["date"], payment["amount_cents"]))
            if as_of <= paid_on and not payment.get("already_applied"):
                events.append((paid_on, 1, debt_id, debt, "actual_payment", payment["amount_cents"]))

        for day in scheduled_payment_dates:
            remaining_payment = max(0, minimum - paid_by_due_date.get(day, 0))
            paid = paid_by_due_date.get(day, 0)
            late = late_by_due_date.get(day, [])
            late_credit = max(0, min(minimum, paid) - (paid - sum(amount for _, amount in late)))
            if remaining_payment or late_credit:
                events.append((day, 2, debt_id, debt, "payment", remaining_payment, late_credit, late))

    balances = {debt.get("id"): debt.get("balance_cents", 0) for debt in debts}
    debt_events = []
    accrual_days = {debt["id"]: 0 for debt in debts}
    last_event = {debt["id"]: as_of for debt in debts}
    payoff = {}
    for event_item in sorted(events, key=lambda event: (event[0], event[1], event[2])):
        day, _, debt_id, debt, event_type = event_item[:5]
        balance = balances.get(debt_id, 0)
        if balance <= 0:
            continue
        funding_day = max(as_of, day)
        accrual_days[debt_id] += balance * (funding_day - last_event[debt_id]).days
        last_event[debt_id] = funding_day
        is_actual_payment = event_type == "actual_payment"
        settlements = []
        if event_type == "interest":
            apr = Decimal(str(debt.get("apr_percent", 0)))
            if debt.get("interest_method") == "daily_simple":
                raw_interest = Decimal(accrual_days[debt_id]) * apr / 36500
            else:
                raw_interest = Decimal(balance) * apr / 1200
            interest = int(raw_interest.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            accrual_days[debt_id] = 0
            balances[debt_id] = balance + interest
            amount = interest
        else:
            payment_amount = event_item[5]
            amount = min(balance, payment_amount)
            if len(event_item) > 6:
                late = min(balance - amount, event_item[6])
                for paid_on, payment in sorted(event_item[7]):
                    reserved = min(late, payment)
                    if reserved:
                        settlements.append((paid_on, reserved))
                        late -= reserved
            balances[debt_id] = balance - amount
            event_type = "payment"
            if balances[debt_id] == 0:
                payoff[debt_id] = funding_day.isoformat()
        owning = next((p for start, end, p in parsed_periods if start <= funding_day <= end), None)
        if owning is None:
            continue
        bucket = period_totals[owning.get("start_date")]
        key = "estimated_interest_cents" if event_type == "interest" else "debt_payments_cents"
        if not is_actual_payment:
            bucket[key] += amount
        event = {"debt_id": debt_id, "debt_name": debt.get("name", "Debt"),
                 "date": day.isoformat(), "type": event_type, "actual": is_actual_payment,
                 "amount_cents": amount, "balance_after_cents": balances[debt_id], "late_settlements": settlements}
        bucket["debt_events"].append(event)
        debt_events.append(event)

    return {
        "periods": [
            {"start_date": key, **value}
            for key, value in period_totals.items()
        ],
        "debts": [
            {"debt_id": debt.get("id"), "debt_name": debt.get("name", "Debt"),
             "current_balance_cents": debt["balance_cents"],
             "projected_balance_cents": balances.get(debt.get("id"), 0),
             "estimated_payoff_date": payoff.get(debt.get("id")),
             "interest_method": debt.get("interest_method", "monthly"),
             "estimated_interest_cents": sum(event["amount_cents"] for event in debt_events
                                              if event["debt_id"] == debt["id"] and event["type"] == "interest")}
            for debt in debts
        ],
        "events": debt_events,
    }

def forecast_edit_impact(before: Mapping, after: Mapping) -> dict:
    """Report new or worsened shortfalls after a pending ledger edit."""
    previous = {
        (item["type"], item.get("bill_id") or item.get("debt_id"), item["due_date"]): item["shortfall_cents"]
        for item in before["bill_shortfalls"] + before["debt_shortfalls"]
    }
    impacted = []
    for item in after["bill_shortfalls"] + after["debt_shortfalls"]:
        key = (item["type"], item.get("bill_id") or item.get("debt_id"), item["due_date"])
        additional = item["shortfall_cents"] - previous.get(key, 0)
        if additional > 0:
            impacted.append({"name": item["name"], "due_date": item["due_date"], "unfunded_cents": additional})

    previous_gaps = {period["end_date"]: period["below_target_cents"] for period in before["periods"]}
    buffer_gap = max(0, max(
        (period["below_target_cents"] - previous_gaps.get(period["end_date"], 0) for period in after["periods"]),
        default=0,
    ))
    cash_gap = max(0, -after["lowest_projected_cash_cents"]) - max(0, -before["lowest_projected_cash_cents"])
    previous_savings = {goal["goal_id"]: goal["deadline_shortfall_cents"] for goal in before["savings_goals"]}
    savings_gap = max(0, max(
        (goal["deadline_shortfall_cents"] - previous_savings.get(goal["goal_id"], 0) for goal in after["savings_goals"]),
        default=0,
    ))
    excess = max(buffer_gap, cash_gap, savings_gap) if before["cash_baseline_confirmed"] else 0
    return {
        "requires_confirmation": bool(impacted) or excess > 0,
        "underfunded_bills": impacted,
        "total_bill_shortfall_cents": sum(item["unfunded_cents"] for item in impacted),
        "exceeds_max_spendable_cents": excess,
        "new_buffer_shortfall_cents": buffer_gap,
        "new_savings_shortfall_cents": savings_gap,
    }
