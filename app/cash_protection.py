"""Dated cash constraints and allocation of the cash above those constraints."""
from bisect import bisect_right
from collections import defaultdict


def cash_timeline(periods, opening, buffer_cents, today, checkpoints=()):
    """Build cash checkpoints in chronological order, with savings after bills."""
    cash = opening
    timeline = [(today, cash, 0)]
    shortfalls = []
    period_details = []
    releases = defaultdict(int)
    for period in periods:
        for item in period["bills"] + period["debt_events"]:
            for day, amount in item.get("late_settlements", ()):
                releases[day] += amount
    late_reserve = 0
    for period in periods:
        daily = defaultdict(list)
        for day, amount in releases.items():
            if max(today, period["start_date"]) <= day <= period["end_date"]:
                daily[day].append((1, 0, {}, -amount))
        for day in checkpoints:
            if max(today, period["start_date"]) <= day <= period["end_date"]:
                daily[day].append((5, 0, {}, 0))
        for item in period["income_items"]:
            daily[item["period_start_date"]].append((0, item["amount_cents"], {}, 0))
        for item in period["transactions"]:
            income = item["type"] == "income"
            daily[item["date"]].append((0 if income else 1, item["amount_cents"] if income else -item["amount_cents"], {}, 0))
        for item in period["bills"]:
            daily[max(today, item["due_date"])].append((2, -item["amount_cents"], item, sum(amount for _, amount in item.get("late_settlements", ()))))
        for item in period["debt_events"]:
            if item["type"] == "payment" and not item["actual"]:
                daily[max(today, item["date"])].append((3, -item["amount_cents"], item, sum(amount for _, amount in item.get("late_settlements", ()))))
        for item in period.get("savings", []):
            daily[item["date"]].append((4, -item["amount_cents"], {}, 0))

        period_opening = cash
        required_opening = 0
        for day, events in sorted(daily.items()):
            # Release the due-date hold just before the matching debit. Other
            # obligations still compete for cash held for unpaid earlier ones.
            for order, amount, item, late in sorted(events, key=lambda event: (event[0], event[3] >= 0)):
                if order in (2, 3):
                    shortfall = max(0, -amount + late - max(0, cash - late_reserve))
                    if shortfall:
                        shortfalls.append({
                            "type": "bill_underfunded" if order == 2 else "debt_minimum_underfunded",
                            "bill_id" if order == 2 else "debt_id": item["bill_id"] if order == 2 else item["debt_id"],
                            "name": item["name"] if order == 2 else item["debt_name"],
                            "due_date": item.get("due_date") or item["date"],
                            "shortfall_cents": shortfall,
                        })
                cash += amount
                late_reserve += late
                timeline.append((day, cash, late_reserve))
                required_opening = max(required_opening, period_opening - cash + late_reserve)
        end_floor = max(buffer_cents, late_reserve)
        timeline.append((period["end_date"], cash, end_floor))
        required_opening = max(required_opening, period_opening - cash + end_floor)
        period_details.append((period_opening, cash, required_opening))
    return timeline, shortfalls, period_details


def available_from(timeline):
    """Cash margin that can be withdrawn at each point without a later breach."""
    margin = 0
    result = [0] * len(timeline)
    for index in range(len(timeline) - 1, -1, -1):
        _, cash, floor = timeline[index]
        margin = min(margin, cash - floor) if index < len(timeline) - 1 else cash - floor
        result[index] = margin
    return result


def allocate_savings(goals, periods, timeline, today, horizon_end, actual_this_period):
    """Pace savings where cash allows, rolling unfunded amounts forward."""
    days = [point[0] for point in timeline]
    base_margin = available_from(timeline)
    # Planned contributions reduce every later checkpoint. The per-goal
    # forward pass only compares dates in order, so it needs one running total.
    allocations = [0] * len(timeline)
    savings_by_period = defaultdict(list)
    results = []
    for goal in goals:
        deadline = goal["target_date"]
        target = goal["target_amount_cents"]
        saved = goal["current_balance_cents"]
        remaining = max(0, target - saved)
        room = base_margin.copy()
        eligible_periods = []
        for index, period in enumerate(periods):
            if deadline and (deadline < today or period["start_date"] > deadline):
                break
            day = min(period["end_date"], deadline) if deadline else period["end_date"]
            if goal.get("schedule_start_date") and day < goal["schedule_start_date"]:
                continue
            # At a deadline inside a period, use the observed cash on that
            # date after obligations. With no checkpoint that day, include the
            # last preceding cash checkpoint and all future constraints.
            point = bisect_right(days, day) - 1
            eligible_periods.append((index, day, point))
        planned = [0] * len(eligible_periods)
        allocated = 0
        fixed = goal["contribution_per_period_cents"]
        for position, (period_index, _, point) in enumerate(eligible_periods):
            if deadline:
                actual = actual_this_period.get(goal["id"], 0) if period_index == 0 else 0
                unpaid_before_current_transfer = remaining + actual
                count = len(eligible_periods) - position
                requested = max(0, (unpaid_before_current_transfer + count - 1) // count - actual)
                requested = min(remaining, requested)
            else:
                requested = max(0, fixed - (actual_this_period.get(goal["id"], 0) if period_index == 0 else 0))
                if target:
                    requested = min(remaining, requested)
            amount = min(requested, max(0, room[point] - allocated))
            planned[position] = amount
            allocations[point] += amount
            allocated += amount
            remaining = max(0, remaining - amount)

        if allocated:
            base_margin = margins_after_allocations(timeline, allocations)
        steps = []
        outstanding = max(0, target - saved)
        for (period_index, day, _), amount in zip(eligible_periods, planned):
            start = periods[period_index]["start_date"]
            if amount:
                savings_by_period[start].append({
                    "goal_id": goal["id"], "name": goal["name"], "amount_cents": amount, "date": day,
                })
            outstanding = max(0, outstanding - amount)
            steps.append({
                "period_start": start, "date": day, "planned_contribution_cents": amount,
                "actual_contribution_cents": actual_this_period.get(goal["id"], 0) if period_index == 0 else 0,
                "remaining_after_projected_contribution_cents": outstanding,
            })
        missed = remaining if deadline and deadline <= horizon_end else 0
        if deadline and deadline < today:
            missed = max(0, target - max(0, saved - goal.get("recorded_after_deadline_cents", 0)))
        results.append({
            "goal_id": goal["id"], "name": goal["name"], "periods": steps,
            "target_date": deadline, "remaining_target_cents": remaining,
            "deadline_shortfall_cents": missed,
            "deadline_beyond_horizon": bool(deadline and deadline > horizon_end),
        })
    return savings_by_period, results


def margins_after_allocations(timeline, allocations):
    remaining = []
    total = 0
    for (day, cash, floor), amount in zip(timeline, allocations):
        total += amount
        remaining.append((day, cash - total, floor))
    return available_from(remaining)
