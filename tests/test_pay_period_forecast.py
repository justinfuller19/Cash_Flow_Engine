def test_debt_interest_is_added_before_payment_and_balance_stops_at_zero():
    from app.pay_period_forecast import project_debt_schedule

    result = project_debt_schedule(
        [{
            "id": 1, "name": "Card", "balance_cents": 100000,
            "minimum_payment_cents": 10000, "planned_payment_cents": 15000,
            "apr_percent": 12.0, "interest_date": "2026-11-15",
            "next_due_date": "2026-11-20",
        }],
        [
            {"start_date": "2026-11-01", "end_date": "2026-11-30"},
            {"start_date": "2026-12-01", "end_date": "2026-12-31"},
        ],
        as_of_date="2026-11-10",
    )
    assert [p["estimated_interest_cents"] for p in result["periods"]] == [1000, 910]
    assert [p["debt_payments_cents"] for p in result["periods"]] == [10000, 10000]
    assert result["debts"][0]["projected_balance_cents"] == 81910
    assert [event["type"] for event in result["events"]] == [
        "interest", "payment", "interest", "payment"
    ]


def test_debt_payment_is_capped_at_remaining_balance_and_future_payments_stop():
    from app.pay_period_forecast import project_debt_schedule

    result = project_debt_schedule(
        [{
            "id": 2, "name": "Small balance", "balance_cents": 5000,
            "minimum_payment_cents": 10000, "planned_payment_cents": 12000,
            "apr_percent": 0, "interest_date": None,
            "next_due_date": "2026-11-20",
        }],
        [
            {"start_date": "2026-11-01", "end_date": "2026-11-30"},
            {"start_date": "2026-12-01", "end_date": "2026-12-31"},
        ],
        as_of_date="2026-11-10",
    )
    assert result["periods"][0]["debt_payments_cents"] == 5000
    assert result["periods"][1]["debt_payments_cents"] == 0
    assert result["debts"][0]["projected_balance_cents"] == 0


def test_debt_interest_recurrence_handles_year_boundary():
    from app.pay_period_forecast import project_debt_schedule

    result = project_debt_schedule(
        [{
            "id": 3, "name": "Loan", "balance_cents": 100000,
            "minimum_payment_cents": 0, "planned_payment_cents": 0,
            "apr_percent": 12.0, "interest_date": "2026-12-15",
            "next_due_date": "2027-01-20",
        }],
        [{"start_date": "2027-01-01", "end_date": "2027-01-31"}],
        as_of_date="2026-12-20",
    )
    assert result["periods"][0]["estimated_interest_cents"] == 1000
    assert result["periods"][0]["debt_payments_cents"] == 0


def test_daily_simple_interest_uses_changing_principal_and_can_be_disabled():
    from app.pay_period_forecast import project_debt_schedule

    loan = {
        "id": 1, "balance_cents": 100000, "minimum_payment_cents": 1000,
        "apr_percent": 36.5, "interest_method": "daily_simple",
        "interest_date": "2026-02-01", "next_due_date": "2026-02-01",
    }
    payment = {"debt_id": 1, "date": "2026-01-22", "amount_cents": 50000, "extra_only": True}
    periods = [{"start_date": "2026-01-12", "end_date": "2026-02-02"}]
    result = project_debt_schedule([loan], periods, "2026-01-12", [payment])
    assert result["periods"][0]["estimated_interest_cents"] == 1500
    assert result["periods"][0]["debt_payments_cents"] == 1000
    assert result["debts"][0]["projected_balance_cents"] == 50500
    result = project_debt_schedule([loan | {"interest_method": "off"}], periods, "2026-01-12", [payment])
    assert result["periods"][0]["estimated_interest_cents"] == 0
    assert result["debts"][0]["projected_balance_cents"] == 49000
