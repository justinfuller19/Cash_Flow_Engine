"""Integration tests for the saved-record rolling pay-period forecast."""
from datetime import date, timedelta

from fastapi.testclient import TestClient

from app import database
from app.main import app


def _client():
    database.initialize_database()
    return TestClient(app)


def test_pay_period_api_uses_snapshot_and_projects_saved_records_once():
    client = _client()
    as_of = date(2026, 11, 8)
    with database.connect() as db:
        db.execute(
            """UPDATE household_settings
               SET starting_cash_cents = 100000, end_of_period_target_cents = 20000,
                   paycheck_group_window_days = 2 WHERE id = 1"""
        )
        db.execute(
            """INSERT INTO cash_balance_snapshots
               (effective_week_start, balance_cents) VALUES ('2026-10-30', 100000)"""
        )
        person_id = db.execute(
            "INSERT INTO persons (name) VALUES ('Household')"
        ).lastrowid
        db.execute(
            """INSERT INTO income_sources
               (person_id, name, net_amount_cents, frequency, next_payday, active)
               VALUES (?, 'Paycheck', 50000, 'biweekly', '2026-11-13', 1)""",
            (person_id,),
        )
        db.execute(
            """INSERT INTO bills
               (name, amount_cents, due_day_of_month, next_due_date,
                flexible_window_days, category, frequency, autopay, active)
               VALUES ('Rent', 30000, 10, '2026-11-10', 0, 'housing', 'monthly', 0, 1)"""
        )
        db.execute(
            """INSERT INTO savings_goals
               (name, target_amount_cents, current_balance_cents, target_date,
                contribution_per_period_cents, active)
               VALUES ('General savings', 0, 0, NULL, 5000, 1)"""
        )
        db.execute(
            """INSERT INTO credit_cards
               (name, balance_cents, minimum_payment_cents, planned_payment_cents,
                due_day_of_month, apr_percent, next_due_date, interest_date, active)
               VALUES ('Card', 100000, 5000, 7000, 20, 12.0,
                       '2026-11-20', '2026-11-15', 1)"""
        )
        db.execute(
            """INSERT INTO transactions
               (transaction_date, category, transaction_type, description, amount_cents)
               VALUES ('2026-11-04', 'groceries', 'expense', 'Groceries', -5000)"""
        )

    response = client.get(
        "/api/cash-flow/pay-periods", params={"as_of_date": as_of.isoformat()}
    )
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["generated_on"] == "2026-11-08"
    assert report["current_cash_cents"] == 95000
    assert report["end_of_period_target_cents"] == 20000

    current = next(p for p in report["periods"] if p["is_current_period"])
    assert current["start_date"] == "2026-10-30"
    assert current["end_date"] == "2026-11-12"
    assert current["income_cents"] == 0
    assert current["bills_cents"] == 30000
    assert current["savings_cents"] == 5000
    assert current["debt_payments_cents"] == 0
    assert current["projected_ending_cash_cents"] == 60000

    following = next(p for p in report["periods"] if p["start_date"] == "2026-11-13")
    assert following["income_cents"] == 50000
    assert following["bills_cents"] == 0
    assert following["savings_cents"] == 5000
    assert following["debt_payments_cents"] == 7000
    assert following["estimated_interest_cents"] == 1000
    assert following["projected_ending_cash_cents"] == 98000
    assert report["projected_debts"][0]["projected_balance_cents"] == 82637


def test_paychecks_within_group_window_both_belong_to_group_last_payday_period():
    client = _client()
    with database.connect() as db:
        db.execute("UPDATE household_settings SET paycheck_group_window_days = 2 WHERE id = 1")
        db.execute(
            """INSERT INTO cash_balance_snapshots
               (effective_week_start, balance_cents) VALUES ('2026-11-01', 50000)"""
        )
        person_id = db.execute(
            "INSERT INTO persons (name) VALUES ('Household')"
        ).lastrowid
        for name, payday in (("Friday pay", "2026-11-13"), ("Sunday pay", "2026-11-15")):
            db.execute(
                """INSERT INTO income_sources
                   (person_id, name, net_amount_cents, frequency, next_payday, active)
                   VALUES (?, ?, 10000, 'weekly', ?, 1)""",
                (person_id, name, payday),
            )

    response = client.get("/api/cash-flow/pay-periods", params={"as_of_date": "2026-11-08"})
    assert response.status_code == 200, response.text
    report = response.json()
    grouped = next(p for p in report["periods"] if p["start_date"] == "2026-11-15")
    assert grouped["paycheck_dates"] == ["2026-11-13", "2026-11-15"]
    assert grouped["income_cents"] == 20000
    assert {item["name"] for item in grouped["income_items"]} == {"Friday pay", "Sunday pay"}


def test_future_recorded_bill_payment_replaces_scheduled_bill_without_double_counting():
    client = _client()
    with database.connect() as db:
        person_id = db.execute(
            "INSERT INTO persons (name) VALUES ('Household')"
        ).lastrowid
        db.execute(
            """INSERT INTO income_sources
               (person_id, name, net_amount_cents, frequency, next_payday, active)
               VALUES (?, 'Paycheck', 100000, 'weekly', '2026-11-13', 1)""",
            (person_id,),
        )
        bill_id = db.execute(
            """INSERT INTO bills
               (name, amount_cents, due_day_of_month, next_due_date,
                flexible_window_days, category, frequency, autopay, active)
               VALUES ('Electric', 12000, 10, '2026-12-10', 2,
                       'utilities', 'monthly', 0, 1)"""
        ).lastrowid
        db.execute(
            """INSERT INTO transactions
               (transaction_date, category, transaction_type, linked_obligation_type,
                linked_obligation_id, description, amount_cents)
               VALUES ('2026-12-09', 'utilities', 'expense', 'bill', ?,
                       'Electric paid early', -12000)""",
            (bill_id,),
        )

    response = client.get("/api/cash-flow/pay-periods", params={"as_of_date": "2026-11-08"})
    assert response.status_code == 200, response.text
    report = response.json()
    period = next(p for p in report["periods"] if p["start_date"] <= "2026-12-09" <= p["end_date"])
    covered = next(item for item in period["bills"] if item["bill_id"] == bill_id and item["due_date"] == "2026-12-10")
    assert covered["paid_amount_cents"] == 12000
    assert covered["amount_cents"] == 0
    assert period["other_expenses_cents"] >= 12000


def test_pay_period_report_page_is_printable_and_exposes_report_fields():
    client = _client()
    response = client.get("/pay-periods")
    assert response.status_code == 200
    assert "<h1>Pay-period forecast</h1>" in response.text
    assert "Print / Save PDF" in response.text
    assert "/api/cash-flow/pay-periods" in response.text
    assert "Carry forward to stay on plan" in response.text
    assert "break-inside:avoid" in response.text
    assert "bill-override-edit" in response.text
    assert "bill-override-cancel" in response.text
    assert "bill-override-reset" in response.text

def test_due_paychecks_and_bills_are_posted_to_internal_ledger_once():
    from app.pay_period_service import post_due_scheduled_transactions

    client = _client()
    with database.connect() as db:
        person_id = db.execute(
            "INSERT INTO persons (name) VALUES ('Household')"
        ).lastrowid
        db.execute(
            """INSERT INTO income_sources
               (person_id, name, net_amount_cents, frequency, next_payday, active)
               VALUES (?, 'Paycheck', 50000, 'weekly', '2026-11-06', 1)""",
            (person_id,),
        )
        bill_id = db.execute(
            """INSERT INTO bills
               (name, amount_cents, due_day_of_month, next_due_date,
                flexible_window_days, category, frequency, autopay, active)
               VALUES ('Electric', 12000, 8, '2026-11-08', 0,
                       'utilities', 'monthly', 0, 1)"""
        ).lastrowid
        db.execute(
            """INSERT INTO bill_occurrence_overrides
               (bill_id, due_date, amount_cents, status)
               VALUES (?, '2026-11-08', 15000, 'scheduled')""",
            (bill_id,),
        )
        cancelled_bill_id = db.execute(
            """INSERT INTO bills
               (name, amount_cents, due_day_of_month, next_due_date,
                flexible_window_days, category, frequency, autopay, active)
               VALUES ('Water', 9000, 8, '2026-11-08', 0,
                       'utilities', 'monthly', 0, 1)"""
        ).lastrowid
        db.execute(
            """INSERT INTO bill_occurrence_overrides
               (bill_id, due_date, amount_cents, status)
               VALUES (?, '2026-11-08', NULL, 'cancelled')""",
            (cancelled_bill_id,),
        )
        first = post_due_scheduled_transactions(db, date(2026, 11, 8))
        second = post_due_scheduled_transactions(db, date(2026, 11, 8))
        rows = db.execute(
            """SELECT transaction_type, linked_obligation_type, description,
                      amount_cents, notes
               FROM transactions ORDER BY id"""
        ).fetchall()

    assert first["posted_paychecks"] == 1
    assert first["posted_bills"] == 1
    assert second["posted_paychecks"] == 0
    assert second["posted_bills"] == 0
    assert len(rows) == 2
    assert {row["amount_cents"] for row in rows} == {50000, -15000}
    assert all("Automatically posted to the internal ledger" in row["notes"] for row in rows)
    assert client.get("/health").status_code == 200

def test_early_linked_bill_payment_releases_reservation_without_double_subtracting():
    client = _client()
    with database.connect() as db:
        db.execute(
            """INSERT INTO cash_balance_snapshots
               (effective_week_start, balance_cents) VALUES ('2026-11-01', 100000)"""
        )
        bill_id = db.execute(
            """INSERT INTO bills
               (name, amount_cents, due_day_of_month, next_due_date,
                flexible_window_days, category, frequency, autopay, active)
               VALUES ('Water', 12000, 15, '2026-11-15', 0,
                       'utilities', 'monthly', 0, 1)"""
        ).lastrowid
        db.execute(
            """INSERT INTO transactions
               (transaction_date, category, transaction_type, linked_obligation_type,
                linked_obligation_id, description, amount_cents)
               VALUES ('2026-11-10', 'utilities', 'expense', 'bill', ?,
                       'Water paid early', -12000)""",
            (bill_id,),
        )

    response = client.get("/api/cash-flow/pay-periods", params={"as_of_date": "2026-11-12"})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["current_cash_cents"] == 88000
    covered = next(
        item for period in report["periods"] for item in period["bills"]
        if item["bill_id"] == bill_id and item["due_date"] == "2026-11-15"
    )
    assert covered["paid_amount_cents"] == 12000
    assert covered["amount_cents"] == 0

def test_unlinked_recorded_paycheck_replaces_estimate_and_keeps_group_period_assignment():
    client = _client()
    with database.connect() as db:
        person_id = db.execute(
            "INSERT INTO persons (name) VALUES ('Household')"
        ).lastrowid
        for name, payday in (("Friday pay", "2026-11-13"), ("Sunday pay", "2026-11-15")):
            db.execute(
                """INSERT INTO income_sources
                   (person_id, name, net_amount_cents, frequency, next_payday, active)
                   VALUES (?, ?, 10000, 'weekly', ?, 1)""",
                (person_id, name, payday),
            )
        db.execute(
            """INSERT INTO transactions
               (transaction_date, category, transaction_type, description, amount_cents)
               VALUES ('2026-11-13', 'paychecks', 'income', 'Friday paycheck received', 10000)"""
        )

    response = client.get("/api/cash-flow/pay-periods", params={"as_of_date": "2026-11-08"})
    assert response.status_code == 200, response.text
    report = response.json()
    grouped = next(p for p in report["periods"] if p["start_date"] == "2026-11-15")
    assert grouped["income_cents"] == 20000
    assert [item["name"] for item in grouped["income_items"]] == ["Sunday pay"]
    assert [item["description"] for item in grouped["transactions"]] == ["Friday paycheck received"]

def test_actual_savings_contribution_satisfies_current_period_only():
    client = _client()
    with database.connect() as db:
        person_id = db.execute(
            "INSERT INTO persons (name) VALUES ('Household')"
        ).lastrowid
        db.execute(
            """INSERT INTO income_sources
               (person_id, name, net_amount_cents, frequency, next_payday, active)
               VALUES (?, 'Paycheck', 50000, 'weekly', '2026-11-13', 1)""",
            (person_id,),
        )
        db.execute(
            """INSERT INTO savings_goals
               (name, target_amount_cents, current_balance_cents, target_date,
                contribution_per_period_cents, last_contribution_date, active)
               VALUES ('General savings', 0, 2500, NULL, 5000, '2026-11-08', 1)"""
        )

    response = client.get("/api/cash-flow/pay-periods", params={"as_of_date": "2026-11-08"})
    assert response.status_code == 200, response.text
    report = response.json()
    current = next(p for p in report["periods"] if p["is_current_period"])
    following = next(p for p in report["periods"] if p["start_date"] == "2026-11-13")
    assert current["savings_cents"] == 0
    assert following["savings_cents"] == 5000

def test_one_off_bill_amount_override_and_cancellation_do_not_change_recurring_schedule():
    client = _client()
    with database.connect() as db:
        db.execute(
            """INSERT INTO cash_balance_snapshots
               (effective_week_start, balance_cents) VALUES ('2026-11-01', 100000)"""
        )
        bill_id = db.execute(
            """INSERT INTO bills
               (name, amount_cents, due_day_of_month, next_due_date,
                flexible_window_days, category, frequency, autopay, active)
               VALUES ('Water', 8000, 15, '2026-11-15', 0,
                       'utilities', 'monthly', 0, 1)"""
        ).lastrowid

    path = f"/api/bills/{bill_id}/occurrences/2026-11-15"
    updated = client.put(path, json={"amount_cents": 12000})
    assert updated.status_code == 200, updated.text
    report = client.get("/api/cash-flow/pay-periods", params={"as_of_date": "2026-11-08"}).json()
    bill = next(item for p in report["periods"] for item in p["bills"] if item["due_date"] == "2026-11-15")
    assert bill["amount_cents"] == 12000
    assert bill["is_overridden"] is True

    cancelled = client.put(path, json={"cancelled": True})
    assert cancelled.status_code == 200, cancelled.text
    report = client.get("/api/cash-flow/pay-periods", params={"as_of_date": "2026-11-08"}).json()
    bill = next(item for p in report["periods"] for item in p["bills"] if item["due_date"] == "2026-11-15")
    assert bill["amount_cents"] == 0
    assert bill["cancelled"] is True

    restored = client.delete(path)
    assert restored.status_code == 200, restored.text
    report = client.get("/api/cash-flow/pay-periods", params={"as_of_date": "2026-11-08"}).json()
    bill = next(item for p in report["periods"] for item in p["bills"] if item["due_date"] == "2026-11-15")
    assert bill["amount_cents"] == 8000
    assert bill["is_overridden"] is False

def test_last_pay_period_is_complete_even_when_it_ends_after_three_month_start_horizon():
    client = _client()
    with database.connect() as db:
        person_id = db.execute(
            "INSERT INTO persons (name) VALUES ('Household')"
        ).lastrowid
        db.execute(
            """INSERT INTO income_sources
               (person_id, name, net_amount_cents, frequency, next_payday, active)
               VALUES (?, 'Weekly pay', 50000, 'weekly', '2026-11-13', 1)""",
            (person_id,),
        )
        db.execute(
            """INSERT INTO bills
               (name, amount_cents, due_day_of_month, next_due_date,
                flexible_window_days, category, frequency, autopay, active)
               VALUES ('One-time insurance', 18000, 10, '2027-02-10', 0,
                       'insurance', 'irregular', 0, 1)"""
        )

    response = client.get("/api/cash-flow/pay-periods", params={"as_of_date": "2026-11-08"})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["horizon_end"] == "2027-02-11"
    final_period = report["periods"][-1]
    assert final_period["start_date"] == "2027-02-05"
    assert final_period["end_date"] == "2027-02-11"
    assert [bill["due_date"] for bill in final_period["bills"]] == ["2027-02-10"]

def test_early_recorded_paycheck_for_next_period_is_not_pulled_back_into_final_period():
    client = _client()
    with database.connect() as db:
        person_id = db.execute(
            "INSERT INTO persons (name) VALUES ('Household')"
        ).lastrowid
        income_id = db.execute(
            """INSERT INTO income_sources
               (person_id, name, net_amount_cents, frequency, next_payday, active)
               VALUES (?, 'Weekly pay', 50000, 'weekly', '2026-11-13', 1)""",
            (person_id,),
        ).lastrowid
        db.execute(
            """INSERT INTO transactions
               (transaction_date, category, transaction_type, linked_obligation_type,
                linked_obligation_id, description, amount_cents)
               VALUES ('2027-02-10', 'paychecks', 'income', 'income', ?,
                       'Early paycheck', 50000)""",
            (income_id,),
        )

    report = client.get(
        "/api/cash-flow/pay-periods", params={"as_of_date": "2026-11-08"}
    ).json()
    final_period = report["periods"][-1]
    assert final_period["start_date"] == "2027-02-05"
    assert final_period["end_date"] == "2027-02-11"
    assert all(item["date"] != "2027-02-10" for item in final_period["transactions"])
    assert all(item["date"] != "2027-02-12" for item in final_period["income_items"])


def test_legacy_single_payday_preview_endpoint_is_retired():
    client = _client()
    response = client.post("/api/plan/preview", json={})
    assert response.status_code == 410
    assert "Single-payday allocation previews were retired" in response.text


def test_owner_150_dollar_purchase_requires_confirmation_and_reports_p3_bill_shortfall():
    client = _client()
    today = date.today()
    first_future_payday = today + timedelta(days=4)
    second_future_payday = today + timedelta(days=11)
    third_future_payday = today + timedelta(days=18)
    with database.connect() as db:
        db.execute(
            """UPDATE household_settings
               SET starting_cash_cents = 120000, end_of_period_target_cents = 20000,
                   paycheck_group_window_days = 2 WHERE id = 1"""
        )
        db.execute(
            """INSERT INTO cash_balance_snapshots
               (effective_week_start, balance_cents) VALUES (?, 120000)""",
            (today.isoformat(),),
        )
        person_id = db.execute(
            "INSERT INTO persons (name) VALUES ('Household')"
        ).lastrowid
        db.execute(
            """INSERT INTO income_sources
               (person_id, name, net_amount_cents, frequency, next_payday, end_date, active)
               VALUES (?, 'Weekly pay', 100000, 'weekly', ?, ?, 1)""",
            (person_id, first_future_payday.isoformat(), third_future_payday.isoformat()),
        )
        for name, due_date, amount in (
            ("First period bills", today + timedelta(days=1), 30000),
            ("Second period bills", first_future_payday + timedelta(days=1), 40000),
            ("Other", second_future_payday + timedelta(days=1), 225000),
            ("Fourth period bills", third_future_payday + timedelta(days=1), 30000),
        ):
            db.execute(
                """INSERT INTO bills
                   (name, amount_cents, due_day_of_month, next_due_date,
                    flexible_window_days, category, frequency, autopay, active)
                   VALUES (?, ?, ?, ?, 0, 'other', 'irregular', 0, 1)""",
                (name, amount, due_date.day, due_date.isoformat()),
            )
        db.execute(
            """INSERT INTO savings_goals
               (name, target_amount_cents, current_balance_cents, target_date,
                contribution_per_period_cents, active)
               VALUES ('General savings', 0, 0, NULL, 5000, 1)"""
        )

    forecast = client.get(
        "/api/cash-flow/pay-periods", params={"as_of_date": today.isoformat()}
    )
    assert forecast.status_code == 200, forecast.text
    assert [p["projected_ending_cash_cents"] for p in forecast.json()["periods"]] == [
        85000, 140000, 10000, 75000
    ]
    payload = {
        "transaction_date": today.isoformat(),
        "transaction_type": "expense",
        "category": "other",
        "description": "Large purchase",
        "amount_cents": -15000,
    }
    blocked = client.post("/api/transactions", json=payload)
    assert blocked.status_code == 409, blocked.text
    detail = blocked.json()["detail"]
    assert detail["exceeds_max_spendable_cents"] == 5000
    assert detail["underfunded_bills"] == [{
        "name": "Other",
        "due_date": (second_future_payday + timedelta(days=1)).isoformat(),
        "unfunded_cents": 5000,
    }]

    confirmed = client.post(
        "/api/transactions",
        json={**payload, "confirm_reserved_bill_impact": True},
    )
    assert confirmed.status_code == 201, confirmed.text
    after = client.get(
        "/api/cash-flow/pay-periods", params={"as_of_date": today.isoformat()}
    ).json()
    third = next(
        period for period in after["periods"]
        if period["start_date"] == second_future_payday.isoformat()
    )
    assert third["projected_ending_cash_cents"] == -5000
    assert after["bill_shortfalls"] == [{
        "bill_id": next(
            bill["bill_id"] for bill in third["bills"] if bill["name"] == "Other"
        ),
        "name": "Other",
        "due_date": (second_future_payday + timedelta(days=1)).isoformat(),
        "shortfall_cents": 5000,
    }]


def test_early_paycheck_counts_in_cash_but_not_again_in_next_period():
    client = _client()
    with database.connect() as db:
        db.execute("INSERT INTO cash_balance_snapshots (effective_week_start, balance_cents) VALUES ('2026-11-01', 50000)")
        person = db.execute("INSERT INTO persons (name) VALUES ('Household')").lastrowid
        income_id = db.execute(
            """INSERT INTO income_sources (person_id, name, net_amount_cents, frequency, next_payday)
               VALUES (?, 'Employer', 100000, 'weekly', '2026-11-09')""",
            (person,),
        ).lastrowid
        db.execute(
            """INSERT INTO transactions (transaction_date, category, transaction_type, description,
                                         amount_cents, linked_obligation_type, linked_obligation_id)
               VALUES ('2026-11-07', 'paychecks', 'income', 'Early paycheck', 100000, 'income', ?)""",
            (income_id,),
        )

    report = client.get("/api/cash-flow/pay-periods?as_of_date=2026-11-08").json()
    by_start = {period["start_date"]: period for period in report["periods"]}
    assert report["current_cash_cents"] == 150000
    assert by_start["2026-11-09"]["income_cents"] == 0
    assert by_start["2026-11-09"]["projected_ending_cash_cents"] == 150000
    assert by_start["2026-11-16"]["income_cents"] == 100000


def test_partial_bill_payment_leaves_remainder_and_covers_only_one_occurrence():
    from app.pay_period_service import post_due_scheduled_transactions

    client = _client()
    with database.connect() as db:
        db.execute("INSERT INTO cash_balance_snapshots (effective_week_start, balance_cents) VALUES ('2026-11-01', 50000)")
        bill_id = db.execute(
            """INSERT INTO bills (name, amount_cents, next_due_date, category, frequency, flexible_window_days)
               VALUES ('Electric', 12000, '2026-11-10', 'utilities', 'weekly', 7)"""
        ).lastrowid
        db.execute(
            """INSERT INTO transactions (transaction_date, category, transaction_type, description,
                                         amount_cents, linked_obligation_type, linked_obligation_id)
               VALUES ('2026-11-09', 'utilities', 'expense', 'Partial electric', -2000, 'bill', ?)""",
            (bill_id,),
        )

    report = client.get("/api/cash-flow/pay-periods?as_of_date=2026-11-10").json()
    bills = {bill["due_date"]: bill for period in report["periods"] for bill in period["bills"]}
    assert report["current_cash_cents"] == 48000
    assert bills["2026-11-10"]["amount_cents"] == 10000
    assert bills["2026-11-10"]["paid_amount_cents"] == 2000
    assert bills["2026-11-17"]["amount_cents"] == 12000
    with database.connect() as db:
        posted = post_due_scheduled_transactions(db, date(2026, 11, 10))
        assert posted["posted_bills"] == 0


def test_card_payment_covers_its_own_cycle_and_keeps_next_month_due():
    client = _client()
    with database.connect() as db:
        debt_id = db.execute(
            """INSERT INTO credit_cards (name, balance_cents, minimum_payment_cents, next_due_date)
               VALUES ('Card', 100000, 10000, '2026-12-15')"""
        ).lastrowid
        db.executemany(
            """INSERT INTO transactions (transaction_date, category, transaction_type, description,
                                         amount_cents, linked_obligation_type, linked_obligation_id,
                                         debt_balance_applied)
               VALUES (?, 'utilities', 'expense', ?, ?, 'debt', ?, 1)""",
            [
                ("2026-11-15", "November payment", -10000, debt_id),
                ("2026-12-10", "Partial December payment", -2000, debt_id),
            ],
        )

    november = client.get("/api/cash-flow/pay-periods?as_of_date=2026-11-20").json()
    december = client.get("/api/cash-flow/pay-periods?as_of_date=2026-12-12").json()
    for report, expected in [(november, 10000), (december, 8000)]:
        planned = {
            event["date"]: event["amount_cents"] for period in report["periods"]
            for event in period["debt_events"] if event["type"] == "payment" and not event["actual"]
        }
        assert planned["2026-12-15"] == expected
        assert planned["2027-01-15"] == 10000


def test_undo_auto_posted_paycheck_and_bill_survives_refresh_and_upgrade():
    client = _client()
    today = date.today().isoformat()
    with database.connect() as db:
        person = db.execute("INSERT INTO persons (name) VALUES ('Household')").lastrowid
        income_id = db.execute(
            """INSERT INTO income_sources (person_id, name, net_amount_cents, frequency, next_payday)
               VALUES (?, 'Employer', 50000, 'irregular', ?)""",
            (person, today),
        ).lastrowid
        bill_id = db.execute(
            """INSERT INTO bills (name, amount_cents, next_due_date, category, frequency)
               VALUES ('Electric', 12000, ?, 'utilities', 'irregular')""",
            (today,),
        ).lastrowid
        # Existing installations have ledger rows but no occurrence markers.
        db.executemany(
            """INSERT INTO transactions (transaction_date, category, transaction_type, description,
                                         amount_cents, linked_obligation_type, linked_obligation_id, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'Automatically posted to the internal ledger; edit or delete to correct.')""",
            [
                (today, "paychecks", "income", "Paycheck received", 50000, "income", income_id),
                (today, "utilities", "expense", "Bill paid", -12000, "bill", bill_id),
            ],
        )
        db.execute("DROP TABLE scheduled_ledger_posts")
        db.execute("PRAGMA user_version = 24")
    database.initialize_database()
    for transaction in client.get("/api/transactions").json():
        assert client.delete(f"/api/transactions/{transaction['id']}").status_code == 200

    report = client.get("/api/cash-flow/pay-periods").json()
    assert report["auto_posted"]["transaction_ids"] == []
    assert report["periods"][0]["bills_cents"] == 12000
    assert client.get("/api/transactions").json() == []


def test_long_term_savings_deadline_counts_pay_periods_beyond_display_horizon():
    client = _client()
    with database.connect() as db:
        person = db.execute("INSERT INTO persons (name) VALUES ('Household')").lastrowid
        db.execute(
            """INSERT INTO income_sources (person_id, name, net_amount_cents, frequency, next_payday)
               VALUES (?, 'Employer', 100000, 'monthly', '2026-11-08')""",
            (person,),
        )
        db.execute(
            """INSERT INTO savings_goals (name, target_amount_cents, target_date)
               VALUES ('Trip', 120000, '2027-10-08')"""
        )

    report = client.get("/api/cash-flow/pay-periods?as_of_date=2026-11-08").json()
    assert [period["savings_cents"] for period in report["periods"]] == [10000] * 4
    assert report["savings_goals"][0]["remaining_target_cents"] == 80000
    assert report["savings_goals"][0]["deadline_shortfall_cents"] == 0


def test_expense_edit_requires_confirmation_and_leaves_original_when_declined():
    client = _client()
    today = date.today()
    tomorrow = (today + timedelta(days=1)).isoformat()
    with database.connect() as db:
        db.execute("INSERT INTO cash_balance_snapshots (effective_week_start, balance_cents) VALUES (?, 50000)",
                   (today.isoformat(),))
        db.execute(
            """INSERT INTO bills (name, amount_cents, next_due_date, category, frequency)
               VALUES ('Electric', 30000, ?, 'utilities', 'irregular')""", (tomorrow,),
        )
    actual = client.post("/api/transactions", json={
        "description": "Groceries", "category": "groceries", "transaction_type": "expense",
        "transaction_date": today.isoformat(), "amount_cents": -100,
    })
    assert actual.status_code == 201, actual.text
    url = f"/api/transactions/{actual.json()['id']}"
    blocked = client.patch(url, json={"amount_cents": -40000})
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["detail"]["underfunded_bills"] == [
        {"name": "Electric", "due_date": tomorrow, "unfunded_cents": 20000},
    ]
    assert client.get("/api/transactions").json()[0]["amount_cents"] == -100
    confirmed = client.patch(url, json={"amount_cents": -40000, "confirm_reserved_bill_impact": True})
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["amount_cents"] == -40000
