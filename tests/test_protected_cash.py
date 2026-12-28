"""Owner acceptance scenarios through the live dashboard and forecast APIs."""
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app import database
from app.main import app


@pytest.fixture
def client():
    database.initialize_database()
    return TestClient(app)


def save(client, method, path, **body):
    response = client.request(method, path, json=body)
    assert response.is_success, response.text
    return response.json()


def snapshot(client, day, balance, buffer=0, settled=True):
    return save(
        client, "PATCH", "/api/household/settings", starting_cash_cents=balance,
        starting_cash_as_of_date=day.isoformat(), end_of_period_target_cents=buffer,
        starting_cash_includes_scheduled_activity=settled,
    )


def paycheck(client, day, amount, name="Employer", frequency="irregular"):
    person = save(client, "POST", "/api/people", name=name)
    return save(client, "POST", "/api/income-sources", person_id=person["id"], name=name,
                net_amount_cents=amount, next_payday=day.isoformat(), frequency=frequency)


def bill(client, day, amount, name="Bill"):
    return save(client, "POST", "/api/bills", name=name, amount_cents=amount, frequency="irregular",
                next_due_date=day.isoformat())


def ledger(client, day, amount, **values):
    body = {
        "transaction_date": day.isoformat(), "description": "Synthetic ledger entry",
        "amount_cents": amount, "transaction_type": "expense" if amount < 0 else "income",
        "category": "other",
    }
    return save(client, "POST", "/api/transactions", **(body | values))


def forecast(client, day=None):
    response = client.get("/api/cash-flow/pay-periods", params={"as_of_date": day.isoformat()} if day else {})
    assert response.is_success, response.text
    return response.json()


def test_snapshot_after_pay_and_bills_then_spending_rolls_into_next_payday(client):
    today = date.today()
    future = today + timedelta(days=3)
    employer = paycheck(client, today, 100000, frequency="weekly")
    rent = bill(client, today, 50000, "Rent")
    ledger(client, today, 100000, category="paychecks", linked_obligation_type="income",
           linked_obligation_id=employer["id"])
    ledger(client, today, -50000, linked_obligation_type="bill", linked_obligation_id=rent["id"])
    assert snapshot(client, today, 50000)["starting_cash_as_of_date"] == today.isoformat()
    bill(client, future, 10550, "Utilities")
    assert forecast(client)["current_cash_cents"] == 50000

    expense = ledger(client, today, -30000)
    report = forecast(client)
    current, following = report["periods"][:2]
    assert (report["current_cash_cents"], report["safe_to_spend_cents"]) == (20000, 9450)
    assert (current["bills_cents"], current["projected_ending_cash_cents"]) == (10550, 9450)
    assert following["starting_cash_cents"] == 9450
    assert following["income_cents"] == 100000

    save(client, "PATCH", f"/api/transactions/{expense['id']}", amount_cents=-31001)
    assert forecast(client)["current_cash_cents"] == 18999
    assert client.delete(f"/api/transactions/{expense['id']}").is_success
    assert forecast(client)["current_cash_cents"] == 50000


def test_required_carry_over_protects_overlapping_shortfalls_months_ahead(client):
    today = date.today()
    snapshot(client, today, 50000, 10000)
    first_due = today + timedelta(days=44)
    second_due = today + timedelta(days=160)
    paycheck(client, first_due - timedelta(days=1), 20000, "First")
    paycheck(client, second_due - timedelta(days=1), 10000, "Second")
    bill(client, first_due, 35000, "Insurance")
    bill(client, second_due, 25000, "Tax")
    report = forecast(client)
    assert report["horizon_end"] >= second_due.isoformat()
    assert (report["current_cash_cents"], report["reserved_cash_cents"], report["safe_to_spend_cents"]) == (50000, 40000, 10000)
    assert [p["required_ending_cash_cents"] for p in report["periods"]] == [40000, 25000, 10000]
    assert [p["projected_ending_cash_cents"] for p in report["periods"]] == [50000, 35000, 20000]
    assert client.get("/api/dashboard").json()["safe_to_spend_cents"] == 10000

    ledger(client, today, -10000)
    assert forecast(client)["safe_to_spend_cents"] == 0
    response = client.post("/api/transactions", json={
        "transaction_date": today.isoformat(), "category": "other", "description": "One cent over",
        "transaction_type": "expense", "amount_cents": -1,
    })
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["new_buffer_shortfall_cents"] == 1
    assert forecast(client)["current_cash_cents"] == 40000


@pytest.mark.parametrize(("opening", "due_gap"), [(19999, 1), (20000, 0), (20001, 0)])
def test_bills_between_grouped_paychecks_use_previous_period_cash(client, opening, due_gap):
    today = date.today()
    first = today + timedelta(days=2)
    snapshot(client, today, opening, 10000)
    paycheck(client, first, 20000, "First paycheck")
    paycheck(client, first + timedelta(days=2), 30000, "Second paycheck")
    paycheck(client, first + timedelta(days=4), 40000, "Separate paycheck")
    item = bill(client, first + timedelta(days=1), 20000, "Between paychecks")
    report = forecast(client)
    current, group, separate = report["periods"]
    assert group["start_date"] == (first + timedelta(days=2)).isoformat()
    assert group["income_cents"] == 50000
    assert separate["income_cents"] == 40000
    assert current["bills"][0]["bill_id"] == item["id"]
    assert report["safe_to_spend_cents"] == 0
    assert any(warning["type"] == "buffer_shortfall" for warning in report["warnings"])
    assert sum(item["shortfall_cents"] for item in report["bill_shortfalls"]) == due_gap


def test_late_future_payment_reserves_due_date_cash_and_debits_only_once(client):
    today = date.today()
    due = today + timedelta(days=2)
    snapshot(client, today, 4000)
    item = save(client, "POST", "/api/bills", name="Late bill", amount_cents=10000, frequency="irregular",
                next_due_date=due.isoformat(), flexible_window_days=4)
    paycheck(client, due + timedelta(days=1), 50000)
    ledger(client, due + timedelta(days=2), -10000, linked_obligation_type="bill",
           linked_obligation_id=item["id"], confirm_reserved_bill_impact=True)
    report = forecast(client)
    assert report["bill_shortfalls"][0]["shortfall_cents"] == 6000
    billed = report["periods"][0]["bills"][0]
    assert (billed["paid_amount_cents"], billed["pending_payment_cents"], billed["amount_cents"]) == (0, 10000, 0)
    assert report["periods"][-1]["projected_ending_cash_cents"] == 44000


def test_partial_savings_and_missed_period_repace_exactly(client):
    today = date.today()
    snapshot(client, today, 10000, settled=False)
    paycheck(client, today, 20000, frequency="weekly")
    goal = save(client, "POST", "/api/savings-goals", name="Trip", target_amount_cents=100000,
                target_date=(today + timedelta(weeks=16)).isoformat(), schedule_start_date=today.isoformat())
    prior = forecast(client)["savings_goals"][0]
    assert len(prior["periods"]) == 17
    assert prior["periods"][0]["planned_contribution_cents"] == 5883
    missed = forecast(client, today + timedelta(weeks=1))["savings_goals"][0]
    assert missed["periods"][0]["planned_contribution_cents"] == 6250

    actual = save(client, "POST", f"/api/savings-goals/{goal['id']}/contributions", amount_cents=3000)
    report = forecast(client)
    assert actual["goal"]["current_balance_cents"] == 3000
    assert report["current_cash_cents"] == 7000
    assert report["savings_goals"][0]["periods"][0]["planned_contribution_cents"] == 2883
    assert sum(p["savings_cents"] for p in report["periods"]) == 97000
    assert client.delete(f"/api/transactions/{actual['transaction_id']}").is_success
    assert forecast(client)["current_cash_cents"] == 10000


def test_deadline_uses_earlier_capacity_and_exposes_saved_cash_shortfall(client):
    today = date.today()
    snapshot(client, today, 14500, 10000)
    goal = save(client, "POST", "/api/savings-goals", name="Urgent", target_amount_cents=10000,
                target_date=(today + timedelta(days=12)).isoformat(), schedule_start_date=today.isoformat())
    payday = today + timedelta(days=7)
    paycheck(client, payday, 50000)
    bill(client, payday, 50000, "Required")
    report = forecast(client)
    assert report["savings_goals"][0]["deadline_shortfall_cents"] == 5500
    assert sum(p["savings_cents"] for p in report["periods"]) == 4500
    assert any(w["type"] == "savings_shortfall" and w["name"] == goal["name"] for w in report["warnings"])
    assert report["bill_shortfalls"] == []
    assert report["target_maintainable"]
    assert report["extra_debt_recommendations"] == []


def test_debt_recommendations_share_spending_pool_and_record_only_once(client):
    today = date.today()
    snapshot(client, today, 25000, 10000)
    paycheck(client, today + timedelta(days=1), 100000)
    high = save(client, "POST", "/api/debts", name="Card", balance_cents=12000, apr_percent=12,
                minimum_payment_cents=2000, planned_payment_cents=9000,
                next_due_date=(today + timedelta(days=10)).isoformat(), extra_payment_priority=20)
    low = save(client, "POST", "/api/debts", name="Loan", balance_cents=6500, apr_percent=0,
               minimum_payment_cents=1500, next_due_date=(today + timedelta(days=10)).isoformat(),
               extra_payment_priority=1)
    save(client, "POST", "/api/savings-goals", name="Near deadline", target_amount_cents=2500,
         target_date=today.isoformat(), schedule_start_date=today.isoformat())
    before = forecast(client)
    assert before["safe_to_spend_cents"] == 12500
    assert [(x["name"], x["amount_cents"]) for x in before["extra_debt_recommendations"]] == [
        ("Card", 12000), ("Loan", 500),
    ]
    first_minimum = next(event for p in before["periods"] for event in p["debt_events"]
                         if event["debt_id"] == high["id"] and event["type"] == "payment")
    assert first_minimum["amount_cents"] == 2000
    assert before["projected_debts"][0]["estimated_interest_cents"] > 0
    assert client.get("/api/transactions").json() == []

    save(client, "PATCH", "/api/household/settings", extra_debt_order="manual")
    assert [x["debt_id"] for x in forecast(client)["extra_debt_recommendations"]] == [low["id"], high["id"]]
    ledger(client, today, -1500)
    assert forecast(client)["safe_to_spend_cents"] == 11000
    payment = ledger(client, today, -5000, linked_obligation_type="debt", linked_obligation_id=low["id"],
                     extra_debt_payment=True)
    after = forecast(client)
    assert after["current_cash_cents"] == 18500
    assert after["safe_to_spend_cents"] == 6000
    assert next(e for p in after["periods"] for e in p["debt_events"] if e["debt_id"] == low["id"])["amount_cents"] == 1500
    assert next(d for d in client.get("/api/debts").json() if d["id"] == low["id"])["balance_cents"] == 1500
    assert client.delete(f"/api/transactions/{payment['id']}").is_success
    assert forecast(client)["safe_to_spend_cents"] == 11000


def test_legacy_scheduled_rows_survive_upgrade_but_require_confirmation(client):
    today = date.today()
    employer = paycheck(client, today, 50000)
    with database.connect() as db:
        db.execute(
            """INSERT INTO cash_balance_snapshots (effective_week_start, balance_cents) VALUES (?, 13000)""",
            (today.isoformat(),),
        )
        db.execute("ALTER TABLE transactions DROP COLUMN is_unconfirmed_schedule")
        entry = db.execute(
            """INSERT INTO transactions (transaction_date, category, transaction_type, linked_obligation_type,
                       linked_obligation_id, description, amount_cents, notes)
               VALUES (?, 'paychecks', 'income', 'income', ?, 'Old posting', 50000,
                       'Automatically posted to the internal ledger; edit or delete to correct.')""",
            (today.isoformat(), employer["id"]),
        ).lastrowid
        db.execute("PRAGMA user_version = 29")
    for _ in range(2):
        database.initialize_database()
    report = forecast(client)
    assert (report["unconfirmed_schedule_count"], report["current_cash_cents"]) == (1, 13000)
    assert report["periods"][0]["income_cents"] == 50000
    save(client, "PATCH", f"/api/transactions/{entry}", confirm_scheduled_entry=True)
    report = forecast(client)
    assert (report["unconfirmed_schedule_count"], report["current_cash_cents"]) == (0, 63000)
    assert report["periods"][0]["income_cents"] == 0


def test_overdrawn_snapshot_and_funding_limit_cash_before_next_paycheck(client):
    today = date.today()
    assert snapshot(client, today, -1001)["starting_cash_cents"] == -1001
    paycheck(client, today + timedelta(days=4), 50000)
    report = forecast(client)
    assert (report["current_cash_cents"], report["safe_to_spend_cents"]) == (-1001, 0)
    assert report["lowest_projected_cash_cents"] == -1001
    assert any(w["type"] == "negative_cash" for w in report["warnings"])


def test_two_late_payments_cannot_both_rely_on_same_due_date_cash(client):
    today = date.today()
    due = today + timedelta(days=1)
    snapshot(client, today, 10000)
    paycheck(client, due + timedelta(days=1), 20000)
    for name in ("First bill", "Second bill"):
        item = save(client, "POST", "/api/bills", name=name, amount_cents=8000,
                    frequency="irregular", next_due_date=due.isoformat(), flexible_window_days=4)
        ledger(client, due + timedelta(days=2), -8000, linked_obligation_type="bill",
               linked_obligation_id=item["id"], confirm_reserved_bill_impact=True)
    report = forecast(client)
    assert [(item["name"], item["shortfall_cents"]) for item in report["bill_shortfalls"]] == [("Second bill", 6000)]
    assert report["periods"][-1]["projected_ending_cash_cents"] == 14000


def test_linked_late_bill_replaces_overdue_occurrence_with_default_settings(client):
    today = date.today()
    snapshot(client, today - timedelta(days=2), 25000)
    item = save(client, "POST", "/api/bills", name="Already paid late", amount_cents=10000,
                next_due_date=(today - timedelta(days=1)).isoformat(), frequency="monthly")
    ledger(client, today, -10000, linked_obligation_type="bill", linked_obligation_id=item["id"],
           confirm_reserved_bill_impact=True)
    report = forecast(client)
    overdue, following = report["periods"][0]["bills"][:2]
    assert report["current_cash_cents"] == 15000
    assert (overdue["paid_amount_cents"], overdue["amount_cents"]) == (10000, 0)
    assert (following["paid_amount_cents"], following["amount_cents"]) == (0, 10000)


def test_early_explicit_paycheck_more_than_two_days_replaces_expected_amount(client):
    today = date.today()
    snapshot(client, today - timedelta(days=1), 5000)
    source = paycheck(client, today + timedelta(days=3), 50000, frequency="weekly")
    ledger(client, today, 47000, category="paychecks", linked_obligation_type="income",
           linked_obligation_id=source["id"])
    report = forecast(client)
    assert report["current_cash_cents"] == 52000
    first_future = next(p for p in report["periods"] if p["start_date"] == (today + timedelta(days=3)).isoformat())
    assert first_future["income_cents"] == 0


def test_editing_month_end_due_dates_preserves_recurrence_and_uses_exact_next_date(client):
    anchor = date(2027, 1, 31)
    debt = save(client, "POST", "/api/debts", name="Month-end debt", balance_cents=50000,
                minimum_payment_cents=10000, apr_percent=0, next_due_date=anchor.isoformat())
    recurring = save(client, "POST", "/api/bills", name="Month-end bill", amount_cents=10000,
                     next_due_date=anchor.isoformat(), due_day_of_month=31)
    for path in (f"/api/debts/{debt['id']}", f"/api/bills/{recurring['id']}"):
        edited = save(client, "PATCH", path, next_due_date="2027-02-28")
        assert edited["due_day_of_month"] == 31
    report = forecast(client, date(2027, 2, 1))
    payments = report["periods"][0]["debt_events"]
    assert [item["date"] for item in payments[:2]] == ["2027-02-28", "2027-03-31"]
    assert [item["due_date"] for item in report["periods"][0]["bills"][:2]] == ["2027-02-28", "2027-03-31"]

    for path in (f"/api/debts/{debt['id']}", f"/api/bills/{recurring['id']}"):
        edited = save(client, "PATCH", path, next_due_date="2027-03-15")
        assert edited["due_day_of_month"] == 15
    report = forecast(client, date(2027, 3, 1))
    assert [item["date"] for item in report["periods"][0]["debt_events"][:2]] == ["2027-03-15", "2027-04-15"]
    assert [item["due_date"] for item in report["periods"][0]["bills"][:2]] == ["2027-03-15", "2027-04-15"]
