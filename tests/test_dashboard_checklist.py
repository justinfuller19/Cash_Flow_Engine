"""Integration tests for the live dashboard and action checklist."""
from datetime import date, timedelta
import sqlite3

from fastapi.testclient import TestClient

from app import database
from app.main import app


def seed_planned_household(tmp_path, monkeypatch):
    monkeypatch.setenv("CASHFLOW_DB_PATH", str(tmp_path / "dashboard.db"))
    database.initialize_database()
    client = TestClient(app)
    today = date.today()
    iso = lambda value: value.isoformat()
    person = client.post("/api/people", json={"name": "Member"}).json()
    weekdays = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    client.patch("/api/household/settings", json={
        "starting_cash_cents": 50000, "starting_cash_as_of_date": today.isoformat(),
        "end_of_period_target_cents": 10000, "financial_week_start": weekdays[today.weekday()]
    })
    client.post(
        "/api/income-sources",
        json={
            "person_id": person["id"], "name": "Paycheck",
            "net_amount_cents": 100000, "frequency": "weekly",
            "next_payday": iso(today + timedelta(days=1)),
        },
    )
    client.post(
        "/api/bills",
        json={
            "name": "Electric", "amount_cents": 25000,
            "next_due_date": iso(today + timedelta(days=2)),
            "frequency": "monthly", "category": "utilities",
        },
    )
    client.post(
        "/api/debts",
        json={
            "name": "Card", "balance_cents": 80000,
            "minimum_payment_cents": 5000, "apr_percent": 24.9,
            "next_due_date": iso(today + timedelta(days=3)),
        },
    )
    client.post(
        "/api/savings-goals",
        json={
            "name": "Emergency fund", "target_amount_cents": 100000,
            "current_balance_cents": 0, "contribution_per_period_cents": 10000,
            "priority": 1,
        },
    )
    return client, None, today


def test_checklist_records_status_actual_amount_and_date(tmp_path, monkeypatch):
    client, plan, today = seed_planned_household(tmp_path, monkeypatch)
    checklist = client.get("/api/checklist")
    assert checklist.status_code == 200
    assert len(checklist.json()) == 4
    assert {item["category"] for item in checklist.json()} == {"income", "bill", "debt", "savings"}
    item = checklist.json()[0]

    response = client.patch(
        f"/api/plan-items/{item['id']}",
        json={
            "status": "completed",
            "actual_amount_cents": 9000,
            "actual_date": today.isoformat(),
        },
    )
    assert response.status_code == 200, response.text
    updated = response.json()
    assert updated["status"] == "completed"
    assert updated["actual_amount_cents"] == 9000
    assert updated["actual_date"] == today.isoformat()

    assert len(client.get("/api/checklist").json()) == 3
    auto_plan = next(p for p in client.get("/api/plans").json() if p.get("is_auto_generated"))
    saved = client.get(f"/api/plans/{auto_plan['id']}").json()
    saved_item = next(row for row in saved["items"] if row["id"] == item["id"])
    assert saved_item["is_completed"] is True
    assert saved_item["status"] == "completed"
    assert saved_item["actual_amount_cents"] == 9000


def test_checklist_savings_actual_updates_goal_and_carryover_history(tmp_path, monkeypatch):
    client, _, today = seed_planned_household(tmp_path, monkeypatch)
    checklist = client.get("/api/checklist").json()
    savings_item = next(item for item in checklist if item["category"] == "savings")
    response = client.patch(
        f"/api/plan-items/{savings_item['id']}",
        json={"status": "completed", "actual_amount_cents": 4000, "actual_date": today.isoformat()},
    )
    assert response.status_code == 200, response.text
    with database.connect() as db:
        goal = db.execute(
            "SELECT current_balance_cents, last_contribution_date FROM savings_goals WHERE name = 'Emergency fund'"
        ).fetchone()
        transaction = db.execute("SELECT id, amount_cents FROM transactions WHERE category = 'savings'").fetchone()
        assert goal["current_balance_cents"] == 4000
        assert goal["last_contribution_date"] == today.isoformat()
        assert transaction["amount_cents"] == -4000
        assert db.execute("SELECT COUNT(*) FROM surplus_allocations").fetchone()[0] == 0

    forecast = client.get("/api/cash-flow/pay-periods", params={"as_of_date": today.isoformat()}).json()
    assert forecast["current_cash_cents"] == 46000
    assert forecast["periods"][0]["savings_cents"] == 6000
    assert client.delete(f"/api/transactions/{transaction['id']}").status_code == 200
    with database.connect() as db:
        goal = db.execute(
            "SELECT current_balance_cents, last_contribution_date FROM savings_goals WHERE name = 'Emergency fund'"
        ).fetchone()
        assert goal["current_balance_cents"] == 0
        assert goal["last_contribution_date"] is None
        assert db.execute("SELECT actual_amount_cents FROM plan_items WHERE id = ?", (savings_item["id"],)).fetchone()[0] is None


def test_checklist_validation_and_page(tmp_path, monkeypatch):
    client, _, _ = seed_planned_household(tmp_path, monkeypatch)
    item = client.get("/api/checklist").json()[0]
    assert client.patch(f"/api/plan-items/{item['id']}", json={"status": None}).status_code == 422
    assert client.patch(f"/api/plan-items/{item['id']}", json={"actual_amount_cents": -1}).status_code == 422
    assert client.patch("/api/plan-items/9999", json={"status": "completed"}).status_code == 404
    page = client.get("/checklist")
    assert page.status_code == 200
    assert "Payday Checklist" in page.text
    assert "Record cash activity in Activity" in page.text
    assert 'id="checklist-pagination"' in page.text
    assert "const pageSize=10" in page.text


def test_dashboard_summarizes_saved_household_and_plan(tmp_path, monkeypatch):
    client, plan, today = seed_planned_household(tmp_path, monkeypatch)
    response = client.get("/api/dashboard")
    assert response.status_code == 200
    data = response.json()
    assert data["active_household_members"] == 1
    assert isinstance(data["safe_to_spend_cents"], int)
    assert isinstance(data["projected_cash_shortfall_cents"], int)
    assert isinstance(data["lowest_projected_cash_cents"], int)
    assert data["forecast_weeks"] == 13
    assert data["pending_checklist_count"] == 4
    assert data["next_paydays"][0]["date"] == (today + timedelta(days=1)).isoformat()
    assert any(bill["name"] == "Electric" for bill in data["upcoming_bills"])
    assert any(debt["name"] == "Card" for debt in data["upcoming_debts"])
    assert data["savings_goals"][0]["name"] == "Emergency fund"
    assert any(row.get("is_auto_generated") for row in client.get("/api/plans").json())


def test_schema_v5_adds_checklist_actual_fields(tmp_path, monkeypatch):
    monkeypatch.setenv("CASHFLOW_DB_PATH", str(tmp_path / "schema-v5.db"))
    database.initialize_database()
    with database.connect() as db:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(plan_items)")}
        version = db.execute("PRAGMA user_version").fetchone()[0]
    assert {"status", "actual_amount_cents", "actual_date", "savings_goal_id", "actual_transaction_id"} <= columns
    assert version == database.SCHEMA_VERSION



def test_only_one_active_automatic_plan_per_financial_week(tmp_path, monkeypatch):
    client, _, _ = seed_planned_household(tmp_path, monkeypatch)
    assert client.get("/api/checklist").status_code == 200
    with database.connect() as db:
        plan = db.execute(
            """SELECT * FROM payday_plans
               WHERE is_auto_generated = 1 AND status = 'active'"""
        ).fetchone()
        assert plan is not None
        active_count = db.execute(
            """SELECT COUNT(*) FROM payday_plans
               WHERE is_auto_generated = 1 AND status = 'active'
                 AND period_start = ? AND period_end = ?""",
            (plan["period_start"], plan["period_end"]),
        ).fetchone()[0]
        assert active_count == 1
        try:
            db.execute(
                """INSERT INTO payday_plans
                   (plan_date, period_start, period_end, starting_cash_cents,
                    debt_strategy, status, is_auto_generated)
                   VALUES (?, ?, ?, ?, 'avalanche', 'active', 1)""",
                (plan["plan_date"], plan["period_start"], plan["period_end"],
                 plan["starting_cash_cents"]),
            )
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("Database allowed duplicate active automatic plans for one week")


def test_checklist_keeps_remaining_partial_debt_minimum(tmp_path, monkeypatch):
    client, _, today = seed_planned_household(tmp_path, monkeypatch)
    with database.connect() as db:
        debt = db.execute("SELECT id FROM credit_cards WHERE name = 'Card'").fetchone()
    payment = client.post("/api/transactions", json={
        "transaction_date": today.isoformat(),
        "transaction_type": "expense",
        "linked_obligation_type": "debt",
        "linked_obligation_id": debt["id"],
        "category": "other",
        "description": "Partial minimum payment",
        "amount_cents": -2000,
    })
    assert payment.status_code == 201, payment.text

    checklist = client.get("/api/checklist")
    assert checklist.status_code == 200, checklist.text
    debt_items = [item for item in checklist.json() if item["category"] == "debt"]
    assert len(debt_items) == 1
    assert debt_items[0]["requested_cents"] == 3000
    assert debt_items[0]["funded_cents"] == 3000


def test_checklist_skips_zero_balance_active_debt(tmp_path, monkeypatch):
    client, _, _ = seed_planned_household(tmp_path, monkeypatch)
    with database.connect() as db:
        db.execute("UPDATE credit_cards SET balance_cents = 0 WHERE name = 'Card'")

    checklist = client.get("/api/checklist")
    assert checklist.status_code == 200, checklist.text
    assert not any(
        item["category"] == "debt" and item["name"] == "Pay debt: Card"
        for item in checklist.json()
    )


def test_dashboard_savings_progress_uses_per_period_contributions_and_handles_ongoing_goals(tmp_path, monkeypatch):
    client, _, _ = seed_planned_household(tmp_path, monkeypatch)
    with database.connect() as db:
        db.execute(
            """INSERT INTO savings_goals
               (name, target_amount_cents, current_balance_cents, weekly_target_cents,
                contribution_per_period_cents, active)
               VALUES ('Savings account', 0, 0, 0, 3000, 1)"""
        )

    data = client.get("/api/dashboard").json()
    goals = {goal["name"]: goal for goal in data["savings_goals"]}
    assert goals["Emergency fund"]["weekly_target_cents"] == 0
    assert goals["Emergency fund"]["contribution_per_period_cents"] == 10000
    assert goals["Savings account"]["target_amount_cents"] == 0
    assert goals["Savings account"]["weekly_target_cents"] == 0
    assert goals["Savings account"]["contribution_per_period_cents"] == 3000

    page = client.get("/")
    assert page.status_code == 200
    assert 'id="goals"' in page.text
    script = client.get("/ui/dashboard.js").text
    assert "row.contribution_per_period_cents" in script
    assert "goal per pay period" in script
    assert "deadline_shortfall_cents" in script
    assert "weekly_target_cents" not in script


def test_checklist_and_reminders_follow_skipped_bill_occurrences(tmp_path, monkeypatch):
    from scripts.send_email_reports import build_daily_digest

    client, _, today = seed_planned_household(tmp_path, monkeypatch)
    bill = next(bill for bill in client.get("/api/bills").json() if bill["name"] == "Electric")
    due_date = bill["next_due_date"]
    assert any(item["name"] == "Pay bill: Electric" for item in client.get("/api/checklist").json())
    assert client.put(f"/api/bills/{bill['id']}/occurrences/{due_date}", json={"cancelled": True}).status_code == 200

    assert all(item["name"] != "Pay bill: Electric" for item in client.get("/api/checklist").json())
    body, keys = build_daily_digest(today)
    assert "Electric" not in body
    assert all(not key.startswith(f"due:bill:{bill['id']}:") for key, _ in keys)


def test_upgrade_corrects_legacy_checklist_savings_without_changing_goal_balance(tmp_path, monkeypatch):
    client, _, today = seed_planned_household(tmp_path, monkeypatch)
    item = next(item for item in client.get("/api/checklist").json() if item["category"] == "savings")
    with database.connect() as db:
        transaction_id = db.execute(
            """INSERT INTO transactions (transaction_date, category, transaction_type, description, amount_cents, notes)
               VALUES (?, 'savings contribution', 'expense', 'Contribution to Emergency fund', 5000, ?)""",
            (today.isoformat(), f"Recorded from automatic weekly checklist item #{item['id']}"),
        ).lastrowid
        db.execute("UPDATE plan_items SET actual_transaction_id = ?, actual_amount_cents = 5000 WHERE id = ?",
                   (transaction_id, item["id"]))
        db.execute("UPDATE savings_goals SET current_balance_cents = 5000 WHERE name = 'Emergency fund'")
        db.execute("PRAGMA user_version = 28")

    for _ in range(2):
        database.initialize_database()
    with database.connect() as db:
        entry = db.execute("SELECT amount_cents, notes FROM transactions WHERE id = ?", (transaction_id,)).fetchone()
        goal = db.execute("SELECT id, current_balance_cents, last_contribution_date FROM savings_goals").fetchone()
        assert entry["amount_cents"] == -5000
        assert entry["notes"] == f"cashflow_savings_goal_id={goal['id']};"
        assert goal["current_balance_cents"] == 5000
        assert goal["last_contribution_date"] == today.isoformat()
