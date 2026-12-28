"""Manual transaction ledger API and browser page."""
import sqlite3
from calendar import monthrange
from datetime import date, timedelta

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import HTMLResponse

from . import database
from .transaction_schemas import TransactionCreate, TransactionOut, TransactionUpdate
from .forecast import occurrences_between
from .pay_period_forecast import forecast_edit_impact
from .pay_period_service import build_pay_period_forecast, settle_recorded_debt_payments
from .savings import _savings_goal_id_from_notes, adjust_savings_contribution, refresh_last_savings_contribution_date

router = APIRouter()


def _due_cycles_near(transaction_date: date, debt: dict) -> list[date]:
    """Return monthly debt due dates within seven days of an unlinked expense."""
    start = transaction_date - timedelta(days=7)
    end = transaction_date + timedelta(days=7)
    anchor = date.fromisoformat(debt["next_due_date"]) if debt.get("next_due_date") else None
    due_day = debt.get("due_day_of_month") or (anchor.day if anchor else None)
    if not due_day:
        return []
    dates = []
    cursor = date(start.year, start.month, 1)
    while cursor <= end:
        due = date(cursor.year, cursor.month, min(due_day, monthrange(cursor.year, cursor.month)[1]))
        if start <= due <= end:
            dates.append(due)
        next_month = cursor.month + 1
        cursor = date(cursor.year + (next_month > 12), 1 if next_month > 12 else next_month, 1)
    if anchor and start <= anchor <= end:
        dates.append(anchor)
    return sorted(set(dates))


def _suggestion_reason(transaction: dict, debt: dict, due_date: date, name_match: bool) -> str:
    transaction_date = date.fromisoformat(transaction["transaction_date"])
    amount = abs(transaction["amount_cents"])
    minimum = min(debt["minimum_payment_cents"], debt["balance_cents"])
    distance = abs((transaction_date - due_date).days)
    evidence = (
        f"The description/account matches {debt['name']}"
        if name_match
        else "The transaction category or description indicates a debt/loan payment, but does not uniquely identify this debt"
    )
    return (
        f"{evidence}. Recorded amount: ${amount / 100:.2f}; "
        f"current minimum: ${minimum / 100:.2f}; transaction date is {distance} day(s) from "
        f"the {due_date.isoformat()} due date. Confirm only if this is the payment for that debt."
    )


def _refresh_debt_payment_suggestions(db) -> None:
    today = date.today()
    transactions = db.execute(
        """SELECT id, transaction_date, category, transaction_type, linked_obligation_type,
                  linked_obligation_id, description, amount_cents, account_name, notes
           FROM transactions
           WHERE transaction_type = 'expense'
             AND linked_obligation_type IS NULL AND linked_obligation_id IS NULL
             AND transaction_date >= ? AND transaction_date <= ?
             AND amount_cents != 0
           ORDER BY transaction_date DESC, id DESC LIMIT 500""",
        ((today - timedelta(days=180)).isoformat(), (today + timedelta(days=7)).isoformat()),
    ).fetchall()
    debts = db.execute(
        """SELECT id, name, balance_cents, minimum_payment_cents,
                  next_due_date, due_day_of_month
           FROM credit_cards WHERE active = 1 AND balance_cents > 0
           ORDER BY id"""
    ).fetchall()
    for raw_transaction in transactions:
        transaction = dict(raw_transaction)
        category = (transaction["category"] or "").lower()
        notes = (transaction["notes"] or "").lower()
        # Surplus-allocation payments are extra principal, never candidates for
        # a minimum-payment match (including records created by older versions).
        if category == "debt payment" and "extra debt snowball payment" in notes:
            continue
        transaction_date = date.fromisoformat(transaction["transaction_date"])
        amount = abs(transaction["amount_cents"])
        if amount < 100:
            continue
        evidence_text = " ".join(
            str(transaction.get(key) or "")
            for key in ("description", "account_name", "notes", "category")
        ).lower()
        named_debt_evidence = any(
            debt["name"].strip().lower() in evidence_text
            for debt in debts if debt["name"].strip()
        )
        if not named_debt_evidence and not any(term in evidence_text for term in (
            "debt", "loan", "credit card", "card payment", "minimum payment",
            "debt payment", "credit payment", "payment",
        )):
            continue

        due_debts = []
        for raw_debt in debts:
            debt = dict(raw_debt)
            due_dates = _due_cycles_near(transaction_date, debt)
            for due_date in due_dates:
                required_minimum = min(debt["minimum_payment_cents"], debt["balance_cents"])
                already_linked = db.execute(
                    """SELECT COALESCE(SUM(ABS(amount_cents)), 0)
                       FROM transactions
                       WHERE transaction_type = 'expense'
                         AND linked_obligation_type = 'debt' AND linked_obligation_id = ?
                         AND transaction_date >= ? AND transaction_date <= ?
                         AND NOT (lower(category) = 'debt payment'
                                  AND lower(COALESCE(notes, '')) LIKE '%extra debt snowball payment%')""",
                    (debt["id"], (due_date - timedelta(days=7)).isoformat(),
                     (due_date + timedelta(days=7)).isoformat()),
                ).fetchone()[0]
                if already_linked >= required_minimum:
                    db.execute(
                        """UPDATE debt_payment_match_suggestions
                           SET status = 'stale', updated_at = CURRENT_TIMESTAMP
                           WHERE transaction_id = ? AND debt_id = ? AND due_date = ? AND status = 'pending'""",
                        (transaction["id"], debt["id"], due_date.isoformat()),
                    )
                    continue
                due_debts.append((debt, due_date, debt["name"].strip().lower() in evidence_text))
        named = [item for item in due_debts if item[2]]
        candidates = named if named else due_debts
        for debt, due_date, name_match in candidates:
            # Reject implausible amounts while allowing partial payments and
            # over-minimum payments; amount alone never confirms a match.
            expected_minimum = min(debt["minimum_payment_cents"], debt["balance_cents"])
            if amount > max(debt["balance_cents"] + expected_minimum, expected_minimum * 2):
                continue
            # Generic payment descriptions can be relevant but are deliberately
            # lower confidence when more than one debt could fit.
            category_signal = category in {"debt", "debt payment", "loan", "credit card"}
            if not name_match and not category_signal and not any(
                term in evidence_text for term in ("loan payment", "credit card", "card payment",
                                                    "minimum payment", "debt payment", "credit payment")
            ):
                continue
            confidence = "high" if name_match else "review"
            reason = _suggestion_reason(transaction, debt, due_date, name_match)
            existing = db.execute(
                """SELECT id, status FROM debt_payment_match_suggestions
                   WHERE transaction_id = ? AND debt_id = ? AND due_date = ?""",
                (transaction["id"], debt["id"], due_date.isoformat()),
            ).fetchone()
            if existing is None:
                db.execute(
                    """INSERT INTO debt_payment_match_suggestions
                       (transaction_id, debt_id, due_date, confidence, reason)
                       VALUES (?, ?, ?, ?, ?)""",
                    (transaction["id"], debt["id"], due_date.isoformat(), confidence, reason),
                )
            elif existing["status"] == "stale":
                db.execute(
                    """UPDATE debt_payment_match_suggestions
                       SET confidence = ?, reason = ?, status = 'pending',
                           updated_at = CURRENT_TIMESTAMP
                       WHERE id = ?""",
                    (confidence, reason, existing["id"]),
                )
            elif existing["status"] == "pending":
                db.execute(
                    """UPDATE debt_payment_match_suggestions
                       SET confidence = ?, reason = ?, updated_at = CURRENT_TIMESTAMP
                       WHERE id = ?""",
                    (confidence, reason, existing["id"]),
                )


@router.get("/api/debt-payment-suggestions")
def list_debt_payment_suggestions():
    """Return candidate matches for review; never links a transaction automatically."""
    with database.connect() as db:
        _refresh_debt_payment_suggestions(db)
        rows = db.execute(
            """SELECT s.id, s.transaction_id, s.debt_id, s.due_date,
                      s.confidence, s.reason, s.status, s.created_at,
                      t.transaction_date, t.category, t.description,
                      t.amount_cents, t.account_name,
                      c.name AS debt_name, c.minimum_payment_cents, c.balance_cents
               FROM debt_payment_match_suggestions s
               JOIN transactions t ON t.id = s.transaction_id
               JOIN credit_cards c ON c.id = s.debt_id
               WHERE s.status = 'pending'
               ORDER BY CASE s.confidence WHEN 'high' THEN 0 ELSE 1 END,
                        t.transaction_date DESC, s.id"""
        ).fetchall()
    return [dict(row) for row in rows]


@router.post("/api/debt-payment-suggestions/{suggestion_id}/confirm")
def confirm_debt_payment_suggestion(suggestion_id: int):
    """Explicitly link one expense to one debt after the user confirms the suggestion."""
    with database.connect() as db:
        settle_recorded_debt_payments(db)
        suggestion = db.execute(
            """SELECT s.*, t.transaction_type, t.linked_obligation_type,
                      t.linked_obligation_id, t.transaction_date, t.amount_cents,
                      c.active AS debt_active
               FROM debt_payment_match_suggestions s
               JOIN transactions t ON t.id = s.transaction_id
               JOIN credit_cards c ON c.id = s.debt_id
               WHERE s.id = ? AND s.status = 'pending'""",
            (suggestion_id,),
        ).fetchone()
        if suggestion is None:
            raise HTTPException(status_code=404, detail="Pending debt-payment suggestion not found")
        if suggestion["transaction_type"] != "expense" or suggestion["linked_obligation_type"] is not None or suggestion["linked_obligation_id"] is not None:
            db.execute(
                "UPDATE debt_payment_match_suggestions SET status = 'stale', updated_at = CURRENT_TIMESTAMP WHERE transaction_id = ? AND status = 'pending'",
                (suggestion["transaction_id"],),
            )
            raise HTTPException(status_code=409, detail="Transaction is no longer eligible for matching")
        if not suggestion["debt_active"]:
            raise HTTPException(status_code=409, detail="Debt is no longer active")
        db.execute(
            """UPDATE transactions
               SET linked_obligation_type = 'debt', linked_obligation_id = ?
               WHERE id = ? AND linked_obligation_type IS NULL AND linked_obligation_id IS NULL""",
            (suggestion["debt_id"], suggestion["transaction_id"]),
        )
        # Confirming a suggestion creates the debt link outside the ordinary
        # transaction create/edit handlers, so apply the same balance effect
        # here. The transaction remains the sole record of the cash payment.
        debt_applied = int(date.fromisoformat(suggestion["transaction_date"]) <= date.today())
        principal = None
        if debt_applied:
            principal = _adjust_linked_debt_balance(
                db, "debt", suggestion["debt_id"], suggestion["transaction_type"],
                suggestion["amount_cents"], 1,
            )
        db.execute(
            "UPDATE transactions SET debt_balance_applied = ?, debt_principal_applied_cents = ? WHERE id = ?",
            (debt_applied, principal, suggestion["transaction_id"]),
        )
        db.execute(
            """UPDATE debt_payment_match_suggestions
               SET status = CASE WHEN id = ? THEN 'confirmed' ELSE 'stale' END,
                   updated_at = CURRENT_TIMESTAMP
               WHERE transaction_id = ? AND status = 'pending'""",
            (suggestion_id, suggestion["transaction_id"]),
        )
    return {"suggestion_id": suggestion_id, "transaction_id": suggestion["transaction_id"],
            "debt_id": suggestion["debt_id"], "due_date": suggestion["due_date"], "status": "confirmed"}


@router.post("/api/debt-payment-suggestions/{suggestion_id}/dismiss")
def dismiss_debt_payment_suggestion(suggestion_id: int):
    """Dismiss a candidate until the transaction's relevant data changes."""
    with database.connect() as db:
        cursor = db.execute(
            """UPDATE debt_payment_match_suggestions
               SET status = 'dismissed', updated_at = CURRENT_TIMESTAMP
               WHERE id = ? AND status = 'pending'""",
            (suggestion_id,),
        )
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Pending debt-payment suggestion not found")
    return {"suggestion_id": suggestion_id, "status": "dismissed"}



def _bill_due_dates_near(transaction_date: date, bill: dict) -> list[date]:
    """Return scheduled bill dates within seven days of an expense."""
    start = transaction_date - timedelta(days=7)
    end = transaction_date + timedelta(days=7)
    anchor = date.fromisoformat(bill["next_due_date"]) if bill.get("next_due_date") else None
    dates = []
    if anchor:
        try:
            dates.extend(occurrences_between(anchor, bill.get("frequency") or "monthly", start, end))
        except (TypeError, ValueError):
            dates = []
        if start <= anchor <= end:
            dates.append(anchor)
    if not dates and bill.get("due_day_of_month"):
        day = int(bill["due_day_of_month"])
        cursor = date(start.year, start.month, 1)
        while cursor <= end:
            due = date(cursor.year, cursor.month, min(day, monthrange(cursor.year, cursor.month)[1]))
            if start <= due <= end:
                dates.append(due)
            next_month = cursor.month + 1
            cursor = date(cursor.year + (next_month > 12), 1 if next_month > 12 else next_month, 1)
    # A single transaction can link to only one bill. For frequent schedules,
    # several due dates may fall inside the ±7-day search window, so use the
    # closest due cycle rather than suggesting the same expense for each one.
    return sorted(
        set(dates),
        key=lambda due: (abs((transaction_date - due).days), due),
    )[:1]


def _refresh_bill_payment_suggestions(db) -> None:
    """Refresh suggestions without ever changing transaction links automatically."""
    today = date.today()
    transactions = db.execute(
        """SELECT id, transaction_date, category, transaction_type, linked_obligation_type,
                  linked_obligation_id, description, amount_cents, account_name, notes
           FROM transactions
           WHERE transaction_type = 'expense'
             AND linked_obligation_type IS NULL AND linked_obligation_id IS NULL
             AND transaction_date >= ? AND transaction_date <= ?
             AND amount_cents != 0
           ORDER BY transaction_date DESC, id DESC LIMIT 500""",
        ((today - timedelta(days=180)).isoformat(), (today + timedelta(days=7)).isoformat()),
    ).fetchall()
    bills = db.execute(
        """SELECT id, name, amount_cents, category, frequency, next_due_date, due_day_of_month
           FROM bills WHERE active = 1 AND amount_cents > 0 ORDER BY id"""
    ).fetchall()
    for raw_transaction in transactions:
        transaction = dict(raw_transaction)
        transaction_date = date.fromisoformat(transaction["transaction_date"])
        amount = abs(transaction["amount_cents"])
        if amount < 100:
            continue
        name_evidence_text = " ".join(
            str(transaction.get(key) or "")
            for key in ("description", "account_name", "notes")
        ).lower()
        evidence_text = name_evidence_text + " " + str(transaction.get("category") or "").lower()
        transaction_category = (transaction.get("category") or "").strip().lower()
        payment_language = any(term in evidence_text for term in (
            "bill", "payment", "utility", "electric", "water", "gas", "internet",
            "phone", "insurance", "rent", "mortgage",
        ))
        for raw_bill in bills:
            bill = dict(raw_bill)
            bill_name = (bill["name"] or "").strip().lower()
            name_match = bool(bill_name and bill_name in name_evidence_text)
            category_match = bool(
                bill.get("category") and transaction_category == str(bill["category"]).strip().lower()
            )
            bill_amount = bill["amount_cents"]
            amount_near = abs(amount - bill_amount) <= max(500, bill_amount // 5)
            if not name_match and not (amount_near and (category_match or payment_language)):
                continue
            for due_date in _bill_due_dates_near(transaction_date, bill):
                due_iso = due_date.isoformat()
                linked_total = db.execute(
                    """SELECT COALESCE(SUM(ABS(amount_cents)), 0)
                       FROM transactions
                       WHERE transaction_type = 'expense'
                         AND linked_obligation_type = 'bill' AND linked_obligation_id = ?
                         AND transaction_date >= ? AND transaction_date <= ?""",
                    (bill["id"], (due_date - timedelta(days=7)).isoformat(),
                     (due_date + timedelta(days=7)).isoformat()),
                ).fetchone()[0]
                if linked_total >= bill_amount:
                    db.execute(
                        """UPDATE bill_payment_match_suggestions
                           SET status = 'stale', updated_at = CURRENT_TIMESTAMP
                           WHERE transaction_id = ? AND bill_id = ? AND due_date = ? AND status = 'pending'""",
                        (transaction["id"], bill["id"], due_iso),
                    )
                    continue
                if not name_match and amount > bill_amount * 2 + 500:
                    continue
                distance = abs((transaction_date - due_date).days)
                evidence = (
                    f"The transaction description/account/notes include the bill name “{bill['name']}”"
                    if name_match else
                    "The amount is close to the scheduled bill amount and the category/payment wording is consistent"
                )
                reason = (
                    f"{evidence}. Recorded expense: ${amount / 100:.2f}; scheduled bill: "
                    f"${bill_amount / 100:.2f}; transaction date is {distance} day(s) from "
                    f"the {due_iso} due date. Review the transaction and bill before confirming."
                )
                confidence = "high" if name_match else "review"
                existing = db.execute(
                    """SELECT id, status FROM bill_payment_match_suggestions
                       WHERE transaction_id = ? AND bill_id = ? AND due_date = ?""",
                    (transaction["id"], bill["id"], due_iso),
                ).fetchone()
                if existing is None:
                    db.execute(
                        """INSERT INTO bill_payment_match_suggestions
                           (transaction_id, bill_id, due_date, confidence, reason)
                           VALUES (?, ?, ?, ?, ?)""",
                        (transaction["id"], bill["id"], due_iso, confidence, reason),
                    )
                elif existing["status"] == "stale":
                    db.execute(
                        """UPDATE bill_payment_match_suggestions
                           SET confidence = ?, reason = ?, status = 'pending',
                               updated_at = CURRENT_TIMESTAMP WHERE id = ?""",
                        (confidence, reason, existing["id"]),
                    )
                elif existing["status"] == "pending":
                    db.execute(
                        """UPDATE bill_payment_match_suggestions
                           SET confidence = ?, reason = ?, updated_at = CURRENT_TIMESTAMP
                           WHERE id = ?""",
                        (confidence, reason, existing["id"]),
                    )


@router.get("/api/bill-payment-suggestions")
def list_bill_payment_suggestions():
    """Return possible bill matches for explicit user review."""
    with database.connect() as db:
        _refresh_bill_payment_suggestions(db)
        rows = db.execute(
            """SELECT s.id, s.transaction_id, s.bill_id, s.due_date,
                      s.confidence, s.reason, s.status, s.created_at,
                      t.transaction_date, t.category, t.description, t.amount_cents,
                      t.account_name, b.name AS bill_name, b.amount_cents AS bill_amount_cents
               FROM bill_payment_match_suggestions s
               JOIN transactions t ON t.id = s.transaction_id
               JOIN bills b ON b.id = s.bill_id
               WHERE s.status = 'pending'
               ORDER BY CASE s.confidence WHEN 'high' THEN 0 ELSE 1 END,
                        t.transaction_date DESC, s.id"""
        ).fetchall()
    return [dict(row) for row in rows]


@router.post("/api/bill-payment-suggestions/{suggestion_id}/confirm")
def confirm_bill_payment_suggestion(suggestion_id: int):
    """Link a bill expense only after the user explicitly confirms it."""
    with database.connect() as db:
        suggestion = db.execute(
            """SELECT s.*, t.transaction_type, t.linked_obligation_type,
                      t.linked_obligation_id, b.active AS bill_active
               FROM bill_payment_match_suggestions s
               JOIN transactions t ON t.id = s.transaction_id
               JOIN bills b ON b.id = s.bill_id
               WHERE s.id = ? AND s.status = 'pending'""",
            (suggestion_id,),
        ).fetchone()
        if suggestion is None:
            raise HTTPException(status_code=404, detail="Pending bill-payment suggestion not found")
        if (suggestion["transaction_type"] != "expense"
                or suggestion["linked_obligation_type"] is not None
                or suggestion["linked_obligation_id"] is not None):
            db.execute(
                """UPDATE bill_payment_match_suggestions SET status = 'stale',
                   updated_at = CURRENT_TIMESTAMP WHERE transaction_id = ? AND status = 'pending'""",
                (suggestion["transaction_id"],),
            )
            raise HTTPException(status_code=409, detail="Transaction is no longer eligible for matching")
        if not suggestion["bill_active"]:
            raise HTTPException(status_code=409, detail="Bill is no longer active")
        db.execute(
            """UPDATE transactions SET linked_obligation_type = 'bill', linked_obligation_id = ?
               WHERE id = ? AND linked_obligation_type IS NULL AND linked_obligation_id IS NULL""",
            (suggestion["bill_id"], suggestion["transaction_id"]),
        )
        db.execute(
            """UPDATE bill_payment_match_suggestions
               SET status = CASE WHEN id = ? THEN 'confirmed' ELSE 'stale' END,
                   updated_at = CURRENT_TIMESTAMP
               WHERE transaction_id = ? AND status = 'pending'""",
            (suggestion_id, suggestion["transaction_id"]),
        )
    return {"suggestion_id": suggestion_id, "transaction_id": suggestion["transaction_id"],
            "bill_id": suggestion["bill_id"], "due_date": suggestion["due_date"], "status": "confirmed"}


@router.post("/api/bill-payment-suggestions/{suggestion_id}/dismiss")
def dismiss_bill_payment_suggestion(suggestion_id: int):
    """Dismiss a possible bill match until relevant transaction data changes."""
    with database.connect() as db:
        cursor = db.execute(
            """UPDATE bill_payment_match_suggestions
               SET status = 'dismissed', updated_at = CURRENT_TIMESTAMP
               WHERE id = ? AND status = 'pending'""",
            (suggestion_id,),
        )
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Pending bill-payment suggestion not found")
    return {"suggestion_id": suggestion_id, "status": "dismissed"}

def _clean(values: dict) -> dict:
    for field in ("category", "description"):
        if field in values and values[field] is not None:
            values[field] = values[field].strip()
            if not values[field]:
                raise HTTPException(status_code=422, detail=f"{field} cannot be blank")
    if "category" in values and values["category"] is not None:
        values["category"] = values["category"].lower()
    if "transaction_date" in values and values["transaction_date"] is not None:
        values["transaction_date"] = values["transaction_date"].isoformat()
    return values


def _adjust_linked_debt_balance(db, link_type: str | None, link_id: int | None,
                               transaction_type: str, amount_cents: int, direction: int) -> int:
    """Apply or reverse a linked expense payment against the saved card balance."""
    if link_type != "debt" or link_id is None or transaction_type != "expense":
        return 0
    if direction == 1:
        debt = db.execute("SELECT balance_cents FROM credit_cards WHERE id = ?", (link_id,)).fetchone()
        if debt is None:
            return 0
        if abs(amount_cents) > debt["balance_cents"]:
            raise HTTPException(status_code=422, detail="Payment exceeds the recorded debt balance. Check the balance and any posted interest first.")
    payment_cents = abs(amount_cents) * direction
    db.execute(
        "UPDATE credit_cards SET balance_cents = MAX(0, balance_cents - ?) WHERE id = ?",
        (payment_cents, link_id),
    )
    return abs(payment_cents)


def _validate_category(db, category: str, transaction_type: str) -> None:
    exists = db.execute(
        "SELECT id FROM categories WHERE lower(name) = lower(?) AND transaction_type = ?",
        (category, transaction_type),
    ).fetchone()
    if exists is None:
        raise HTTPException(status_code=422, detail="Choose a category that belongs to the selected transaction type")


def _validate_link(db, transaction_type: str, link_type: str | None, link_id: int | None) -> None:
    if (link_type is None) != (link_id is None):
        raise HTTPException(status_code=422, detail="Select both a scheduled item type and item")
    if link_type is None:
        return
    if (link_type == "income" and transaction_type != "income") or (
        link_type in {"bill", "debt"} and transaction_type != "expense"
    ):
        raise HTTPException(status_code=422, detail="Scheduled item type must match the transaction type")
    table = {"income": "income_sources", "bill": "bills", "debt": "credit_cards"}[link_type]
    if db.execute(f"SELECT id FROM {table} WHERE id = ?", (link_id,)).fetchone() is None:
        raise HTTPException(status_code=422, detail="Linked scheduled item was not found")


@router.get("/api/transactions", response_model=list[TransactionOut])
def list_transactions(
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
):
    if start_date and end_date and end_date < start_date:
        raise HTTPException(status_code=422, detail="end_date must be on or after start_date")
    clauses = []
    params = []
    if start_date:
        clauses.append("transaction_date >= ?")
        params.append(start_date.isoformat())
    if end_date:
        clauses.append("transaction_date <= ?")
        params.append(end_date.isoformat())
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    with database.connect() as db:
        rows = db.execute(
            """SELECT id, transaction_date, category, transaction_type, linked_obligation_type, linked_obligation_id, description, amount_cents,
                      account_name, notes, created_at, is_unconfirmed_schedule, extra_debt_payment
               FROM transactions""" + where + " ORDER BY transaction_date DESC, id DESC LIMIT 500",
            params,
        ).fetchall()
    return [dict(row) for row in rows]


@router.post("/api/transactions", response_model=TransactionOut, status_code=status.HTTP_201_CREATED)
def create_transaction(body: TransactionCreate):
    values = _clean(body.model_dump())
    confirm_reserved_bill_impact = values.pop("confirm_reserved_bill_impact", False)
    transaction_type = values["transaction_type"] or (
        "income" if values["category"] in {
            "income", "paycheck", "paychecks", "side income", "reimbursements", "other income"
        } else "expense"
    )
    if values["amount_cents"] == 0 or (
        transaction_type == "expense" and values["amount_cents"] >= 0
    ) or (transaction_type == "income" and values["amount_cents"] <= 0):
        raise HTTPException(
            status_code=422,
            detail="Expenses must be negative and income positive; record refunds as income.",
        )
    try:
        with database.connect() as db:
            settle_recorded_debt_payments(db)
            _validate_category(db, values["category"], transaction_type)
            _validate_link(db, transaction_type, values["linked_obligation_type"], values["linked_obligation_id"])
            if values["extra_debt_payment"] and values["linked_obligation_type"] != "debt":
                raise HTTPException(status_code=422, detail="Choose a linked debt for an extra principal payment.")
            if _savings_goal_id_from_notes(values["notes"]) is not None:
                raise HTTPException(status_code=422, detail="Record goal contributions through Savings or the checklist.")
            before = build_pay_period_forecast(db) if transaction_type == "expense" and not confirm_reserved_bill_impact else None
            debt_balance_applied = int(
                values["linked_obligation_type"] == "debt"
                and transaction_type == "expense"
                and date.fromisoformat(values["transaction_date"]) <= date.today()
            )
            cursor = db.execute(
                """INSERT INTO transactions
                   (transaction_date, category, transaction_type, linked_obligation_type,
                    linked_obligation_id, description, amount_cents, account_name, notes,
                    debt_balance_applied, extra_debt_payment)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (values["transaction_date"], values["category"], transaction_type, values["linked_obligation_type"],
                 values["linked_obligation_id"], values["description"], values["amount_cents"],
                 values["account_name"], values["notes"], debt_balance_applied, values["extra_debt_payment"]),
            )
            if debt_balance_applied:
                principal = _adjust_linked_debt_balance(
                    db, values["linked_obligation_type"], values["linked_obligation_id"],
                    transaction_type, values["amount_cents"], 1,
                )
                db.execute("UPDATE transactions SET debt_principal_applied_cents = ? WHERE id = ?", (principal, cursor.lastrowid))
            if before is not None:
                _check_forecast_change(db, before)
            row = db.execute(
                """SELECT id, transaction_date, category, transaction_type, linked_obligation_type, linked_obligation_id, description, amount_cents,
                          account_name, notes, created_at, is_unconfirmed_schedule, extra_debt_payment
                   FROM transactions WHERE id = ?""", (cursor.lastrowid,)
            ).fetchone()
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=422, detail="Transaction violates a database constraint") from exc
    return dict(row)


@router.patch("/api/transactions/{transaction_id}", response_model=TransactionOut)
def update_transaction(transaction_id: int, body: TransactionUpdate):
    updates = _clean(body.model_dump(exclude_unset=True))
    confirmed = updates.pop("confirm_reserved_bill_impact", False)
    confirm_schedule = updates.pop("confirm_scheduled_entry", False)
    if not updates and not confirm_schedule:
        raise HTTPException(status_code=422, detail="no fields to update")
    allowed = {"transaction_date", "category", "transaction_type", "linked_obligation_type", "linked_obligation_id", "description", "amount_cents", "account_name", "notes", "extra_debt_payment"}
    if not set(updates) <= allowed:
        raise HTTPException(status_code=422, detail="unsupported field")
    try:
        with database.connect() as db:
            settle_recorded_debt_payments(db)
            current = db.execute(
                "SELECT id, transaction_date, category, transaction_type, linked_obligation_type, linked_obligation_id, amount_cents, notes, debt_balance_applied, debt_principal_applied_cents, is_unconfirmed_schedule, extra_debt_payment "
                "FROM transactions WHERE id = ?",
                (transaction_id,),
            ).fetchone()
            if current is None:
                raise HTTPException(status_code=404, detail="Transaction not found")
            needs_check = not confirmed and (confirm_schedule or any(
                key in updates and updates[key] != current[key] for key in
                ("amount_cents", "transaction_type", "linked_obligation_type", "linked_obligation_id",
                 "transaction_date", "notes", "extra_debt_payment")
            ))
            before = build_pay_period_forecast(db) if needs_check else None
            if current["debt_balance_applied"]:
                _adjust_linked_debt_balance(
                    db, current["linked_obligation_type"], current["linked_obligation_id"],
                    current["transaction_type"], _applied_principal(current), -1,
                )
            old_savings_goal_id = adjust_savings_contribution(
                db, current["notes"], current["transaction_date"],
                current["transaction_type"], current["amount_cents"], -1,
            )
            category = updates.get("category", current["category"])
            transaction_type = updates.get("transaction_type", current["transaction_type"])
            amount_cents = updates.get("amount_cents", current["amount_cents"])
            if amount_cents == 0 or (
                transaction_type == "expense" and amount_cents >= 0
            ) or (transaction_type == "income" and amount_cents <= 0):
                raise HTTPException(
                    status_code=422,
                    detail="Expenses must be negative and income positive; record refunds as income.",
                )
            link_type = updates.get("linked_obligation_type", current["linked_obligation_type"])
            link_id = updates.get("linked_obligation_id", current["linked_obligation_id"])
            _validate_category(db, category, transaction_type)
            _validate_link(db, transaction_type, link_type, link_id)
            if updates.get("extra_debt_payment", current["extra_debt_payment"]) and link_type != "debt":
                raise HTTPException(status_code=422, detail="Choose a linked debt for an extra principal payment.")
            if confirm_schedule:
                updates["is_unconfirmed_schedule"] = 0
                prefix = "Automatically posted to the internal ledger; edit or delete to correct."
                if updates.get("notes", current["notes"]) == prefix:
                    updates["notes"] = None
            updates["category"] = category
            updates["transaction_type"] = transaction_type
            updates["linked_obligation_type"] = link_type
            updates["linked_obligation_id"] = link_id
            assignments = ", ".join(f"{key} = ?" for key in updates)
            db.execute(f"UPDATE transactions SET {assignments} WHERE id = ?", (*updates.values(), transaction_id))
            updated_amount = updates.get("amount_cents", current["amount_cents"])
            updated_date = updates.get("transaction_date", current["transaction_date"])
            debt_balance_applied = int(
                link_type == "debt" and transaction_type == "expense"
                and date.fromisoformat(updated_date) <= date.today()
            )
            principal = None
            if debt_balance_applied:
                principal = _adjust_linked_debt_balance(db, link_type, link_id, transaction_type, updated_amount, 1)
            db.execute(
                "UPDATE transactions SET debt_balance_applied = ?, debt_principal_applied_cents = ? WHERE id = ?",
                (debt_balance_applied, principal, transaction_id),
            )
            updated_notes = updates.get("notes", current["notes"])
            updated_goal = _savings_goal_id_from_notes(updated_notes)
            if updated_goal != old_savings_goal_id:
                raise HTTPException(status_code=422, detail="Keep the savings goal link when editing this contribution.")
            if old_savings_goal_id is not None and (transaction_type != "expense" or link_type or updated_date > date.today().isoformat()):
                raise HTTPException(status_code=422, detail="A savings contribution must remain a dated savings expense.")
            new_savings_goal_id = adjust_savings_contribution(
                db, updated_notes, updated_date, transaction_type, updated_amount, 1,
            )
            for goal_id in {old_savings_goal_id, new_savings_goal_id} - {None}:
                refresh_last_savings_contribution_date(db, goal_id)
            if before is not None:
                _check_forecast_change(db, before)
            db.execute(
                """UPDATE plan_items SET actual_amount_cents = ?, actual_date = ?
                   WHERE actual_transaction_id = ?""",
                (abs(updated_amount), updated_date, transaction_id),
            )
            # A dismissed suggestion may be reconsidered only after transaction
            # data changes; confirmed links remain immutable review history.
            db.execute(
                """UPDATE debt_payment_match_suggestions
                   SET status = 'stale', updated_at = CURRENT_TIMESTAMP
                   WHERE transaction_id = ? AND status IN ('pending', 'dismissed')""",
                (transaction_id,),
            )
            db.execute(
                """UPDATE bill_payment_match_suggestions
                   SET status = 'stale', updated_at = CURRENT_TIMESTAMP
                   WHERE transaction_id = ? AND status IN ('pending', 'dismissed')""",
                (transaction_id,),
            )
            row = db.execute(
                """SELECT id, transaction_date, category, transaction_type, linked_obligation_type, linked_obligation_id, description, amount_cents,
                          account_name, notes, created_at, is_unconfirmed_schedule, extra_debt_payment
                   FROM transactions WHERE id = ?""", (transaction_id,)
            ).fetchone()
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=422, detail="Transaction update violates a database constraint") from exc
    return dict(row)


def _applied_principal(row):
    applied = row["debt_principal_applied_cents"]
    return row["amount_cents"] if applied is None else applied


def _check_forecast_change(db, before):
    impact = forecast_edit_impact(before, build_pay_period_forecast(db))
    if impact["requires_confirmation"]:
        raise HTTPException(status_code=409, detail={
            "message": "This change would increase a forecast shortfall. Confirm to save it anyway.",
            **impact,
        })


@router.delete("/api/transactions/{transaction_id}")
def delete_transaction(transaction_id: int):
    with database.connect() as db:
        settle_recorded_debt_payments(db)
        current = db.execute(
            "SELECT transaction_date, transaction_type, linked_obligation_type, linked_obligation_id, amount_cents, notes, debt_balance_applied, debt_principal_applied_cents, is_unconfirmed_schedule, extra_debt_payment "
            "FROM transactions WHERE id = ?", (transaction_id,)
        ).fetchone()
        if current is None:
            raise HTTPException(status_code=404, detail="Transaction not found")
        if current["debt_balance_applied"]:
            _adjust_linked_debt_balance(
                db, current["linked_obligation_type"], current["linked_obligation_id"],
                current["transaction_type"], _applied_principal(current), -1,
            )
        savings_goal_id = adjust_savings_contribution(
            db, current["notes"], current["transaction_date"],
            current["transaction_type"], current["amount_cents"], -1,
        )
        db.execute(
            "UPDATE plan_items SET actual_amount_cents = NULL, actual_date = NULL WHERE actual_transaction_id = ?",
            (transaction_id,),
        )
        db.execute("DELETE FROM transactions WHERE id = ?", (transaction_id,))
        if savings_goal_id is not None:
            refresh_last_savings_contribution_date(db, savings_goal_id)
    return {"deleted": True, "id": transaction_id}


@router.get("/transactions", response_class=HTMLResponse)
def transactions_page():
    return """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Transactions · CashFlow Engine</title>
<style>
:root{font-family:system-ui,sans-serif;color:#172033;background:#f3f6fa}*{box-sizing:border-box}
body{margin:0;padding:24px 14px 48px}main{max-width:1100px;margin:auto}a{color:#0e7490;font-weight:650;text-decoration:none}
h1{color:#155e75;margin:8px 0}.muted{color:#5c687a;line-height:1.5}
.card{background:white;padding:22px;border-radius:16px;box-shadow:0 8px 28px #172b4d0d;margin-top:18px}
form{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,190px),1fr));gap:12px;align-items:end}
label{display:block;font-size:.9rem;font-weight:650;margin-bottom:5px}input,select{width:100%;padding:10px;border:1px solid #cbd5e1;border-radius:8px;font:inherit;background:white}
button{border:0;border-radius:8px;padding:10px 12px;background:#0e7490;color:white;font-weight:700;cursor:pointer}.edit{background:#475569}
.status{padding:12px;border-radius:9px;background:#e0f2fe;color:#075985}.error{background:#fee2e2;color:#991b1b}.status[hidden]{display:none}
.list{padding:0;list-style:none}.list li{padding:13px 0;border-top:1px solid #e2e8f0;overflow-wrap:anywhere}
.title{font-weight:700}.detail{color:#5c687a;font-size:.9rem;margin-top:4px}.positive{color:#166534}.negative{color:#b91c1c}
</style></head><body><main><a href="/">← Dashboard</a> · <a href="/categories">Manage Categories</a><h1>Transactions</h1>
<p class="muted">Record cash received or spent. Link a paycheck, bill, or debt payment to reconcile it with the forecast. Use Savings to record a goal contribution. Legacy scheduled entries count as actual cash only after you confirm them.</p>
<div id="status" class="status" role="status" aria-live="polite" hidden></div>
<section class="card"><h2>Add a transaction</h2><form id="transaction-form">
<div><label for="tx-date">Date</label><input id="tx-date" name="transaction_date" type="date" required></div>
<div><label for="tx-type">Type</label><select id="tx-type" name="transaction_type"><option value="expense">Expense</option><option value="income">Income</option><option value="transfer">Transfer</option></select></div>
<div><label for="tx-amount">Amount ($)</label><input id="tx-amount" name="amount" type="number" min="0.01" step="0.01" required></div>
<div><label for="tx-category">Category</label><select id="tx-category" name="category" required></select></div>
<div><label for="tx-linked">Scheduled item (optional)</label><select id="tx-linked" name="linked_obligation"><option value="">Not linked</option></select></div>
<div id="extra-principal" hidden><label><input style="width:auto" type="checkbox" name="extra_debt_payment"> Extra principal only (keep the scheduled minimum)</label></div>
<div><label for="tx-description">Description</label><input id="tx-description" name="description" maxlength="200" required placeholder="Grocery store, paycheck"></div>
<div><label for="tx-account">Account (optional)</label><input id="tx-account" name="account_name" maxlength="120" placeholder="Checking, Visa"></div>
<div><label for="tx-notes">Notes (optional)</label><input id="tx-notes" name="notes" maxlength="1000"></div>
<div><button type="submit">Save transaction</button></div>
</form></section>
<section class="card"><h2>Debt-payment matches to review</h2><p class="muted">Suggestions are based on transaction description/category, account, amount, and proximity to a debt due date. Nothing is linked until you confirm it.</p><ul id="debt-suggestions" class="list"><li>Checking for possible matches…</li></ul></section>
<section class="card"><h2>Recent transactions</h2><ul id="transactions" class="list"><li>Loading transactions…</li></ul></section>
</main><script>
const box=document.getElementById("status");
function message(text,error=false){box.textContent=text;box.classList.toggle("error",error);box.hidden=false;}
function dollars(cents){const sign=cents<0?"−":"";return sign+new Intl.NumberFormat(undefined,{style:"currency",currency:"USD"}).format(Math.abs(cents)/100);}
function cents(value){const n=Number(value);if(!Number.isFinite(n)||n<=0)throw Error("Enter an amount greater than zero.");return Math.round((n+Number.EPSILON)*100);}
async function api(url,options={}){const r=await fetch(url,{headers:{"Content-Type":"application/json"},...options});const d=await r.json().catch(()=>({}));if(!r.ok){const error=new Error(typeof d.detail==="string"?d.detail:(d.detail?.message||"Please check your entries."));error.status=r.status;error.data=d.detail;throw error;}return d;}
async function saveTransaction(url,method,payload){
 const send=()=>api(url,{method,body:JSON.stringify(payload)});
 try{await send();return true;}catch(err){
  if(err.status!==409||!err.data?.underfunded_bills)throw err;
  const bills=err.data.underfunded_bills.map(b=>b.name+" due "+b.due_date+": "+dollars(b.unfunded_cents)+" short");
  const excess=Number(err.data.exceeds_max_spendable_cents||0);
  const warning=[err.message,...bills,...(excess?[dollars(excess)+" additional cash shortfall."]:[])].join("\\n");
  if(!confirm(warning+"\\n\\nSave the transaction anyway?")){message("Transaction left as it was.");return false;}
  payload.confirm_reserved_bill_impact=true;
  await send();return true;
 }
}
function el(tag,cls,txt){const n=document.createElement(tag);if(cls)n.className=cls;n.textContent=txt;return n;}
async function refreshDebtSuggestions(){const root=document.getElementById("debt-suggestions");root.replaceChildren();const rows=await api("/api/debt-payment-suggestions");if(!rows.length){root.appendChild(el("li","muted","No possible debt-payment matches need review."));return;}
for(const row of rows){const li=el("li","");li.appendChild(el("div","title",row.description+" · "+dollars(row.amount_cents)+" → "+row.debt_name));li.appendChild(el("div","detail","Transaction "+row.transaction_date+" · suggested due date "+row.due_date+" · "+(row.confidence==="high"?"Description/account name match":"Needs careful review")));li.appendChild(el("div","detail",row.reason));const confirm=el("button","", "Confirm match");confirm.type="button";confirm.addEventListener("click",async()=>{confirm.disabled=true;try{await api("/api/debt-payment-suggestions/"+row.id+"/confirm",{method:"POST"});await refresh();message("Transaction linked to "+row.debt_name+".");}catch(e){message(e.message,true);confirm.disabled=false;}});li.appendChild(confirm);const dismiss=el("button","edit","Dismiss");dismiss.type="button";dismiss.style.marginLeft="8px";dismiss.addEventListener("click",async()=>{dismiss.disabled=true;try{await api("/api/debt-payment-suggestions/"+row.id+"/dismiss",{method:"POST"});await refreshDebtSuggestions();message("Suggestion dismissed. It will not reappear unless transaction data changes.");}catch(e){message(e.message,true);dismiss.disabled=false;}});li.appendChild(dismiss);root.appendChild(li);}}
async function refresh(){await refreshDebtSuggestions();const rows=await api("/api/transactions");const list=document.getElementById("transactions");list.replaceChildren();if(!rows.length){list.appendChild(el("li","muted","No transactions recorded yet."));return;}
for(const row of rows){const li=el("li","");li.appendChild(el("div","title",row.description+" · "+dollars(row.amount_cents)));li.appendChild(el("div","detail",row.transaction_date+" · "+row.transaction_type+" · "+row.category+(row.linked_obligation_type?" · linked "+row.linked_obligation_type+" #"+row.linked_obligation_id:"")+(row.account_name?" · "+row.account_name:"")+(row.notes?" · "+row.notes:"")));
if(row.is_unconfirmed_schedule){
 li.appendChild(el("div","detail","Legacy scheduled entry · awaiting confirmation"));
 const accept=el("button","","Confirm actual");
 accept.type="button";
 accept.addEventListener("click",async()=>{
  if(!confirm("Confirm this amount and date match actual account activity?"))return;
  try{if(await saveTransaction("/api/transactions/"+row.id,"PATCH",{confirm_scheduled_entry:true})){await refresh();message("Actual transaction confirmed.");}}
  catch(e){message(e.message,true);}
 });
 li.appendChild(accept);
}
const edit=el("button","edit","Edit");edit.type="button";edit.addEventListener("click",async()=>{const description=prompt("Description:",row.description);if(description===null)return;const transactionType=prompt("Type (income, expense, transfer):",row.transaction_type);if(transactionType===null)return;const category=prompt("Category:",row.category);if(category===null)return;const link=prompt("Scheduled item link (blank, or income:ID, bill:ID, debt:ID):",row.linked_obligation_type?row.linked_obligation_type+":"+row.linked_obligation_id:"");if(link===null)return;const amount=prompt("Amount in dollars (use a positive amount; type controls classification):",Math.abs(row.amount_cents/100).toFixed(2));if(amount===null)return;const txDate=prompt("Date YYYY-MM-DD:",row.transaction_date);if(txDate===null)return;const account=prompt("Account (blank to clear):",row.account_name||"");if(account===null)return;const notes=prompt("Notes (blank to clear):",row.notes||"");if(notes===null)return;try{const n=Number(amount);if(!Number.isFinite(n))throw Error("Enter a valid amount.");if(!["income","expense","transfer"].includes(transactionType))throw Error("Type must be income, expense, or transfer.");const linkParts=link.trim()?link.trim().split(":"):[];if(linkParts.length&&(linkParts.length!==2||!["income","bill","debt"].includes(linkParts[0])||!Number.isInteger(Number(linkParts[1]))||Number(linkParts[1])<1))throw Error("Link must be blank or use income:ID, bill:ID, or debt:ID.");if(!await saveTransaction("/api/transactions/"+row.id,"PATCH",{description,category,transaction_type:transactionType,linked_obligation_type:linkParts[0]||null,linked_obligation_id:linkParts.length?Number(linkParts[1]):null,extra_debt_payment:linkParts[0]==="debt"&&row.extra_debt_payment,amount_cents:Math.round(n*100)*(transactionType==="expense"?-1:1),transaction_date:txDate,account_name:account||null,notes:notes||null}))return;await refresh();message("Transaction updated.");}catch(e){message(e.message,true);}});li.appendChild(edit);
const remove=el("button","edit","Delete");remove.type="button";remove.addEventListener("click",async()=>{if(!confirm("Permanently delete transaction "+row.description+"?"))return;remove.disabled=true;try{await api("/api/transactions/"+row.id,{method:"DELETE"});await refresh();message("Transaction deleted.");}catch(e){message(e.message,true);remove.disabled=false;}});li.appendChild(remove);list.appendChild(li);}}
async function loadCategories(){const type=document.getElementById("tx-type").value;const categories=await api("/api/categories?transaction_type="+encodeURIComponent(type));const select=document.getElementById("tx-category");select.replaceChildren();for(const category of categories){const option=document.createElement("option");option.value=category.name;option.textContent=category.name.split(" ").map(w=>w.charAt(0).toUpperCase()+w.slice(1)).join(" ");select.appendChild(option);}if(!categories.length)select.appendChild(new Option("Add a category first",""));await loadScheduledItems(type);}
async function loadScheduledItems(type){const select=document.getElementById("tx-linked");select.replaceChildren();select.appendChild(new Option("Not linked",""));if(type==="income"){const rows=await api("/api/income-sources");for(const row of rows.filter(x=>x.active)){select.appendChild(new Option("Income: "+row.name,"income:"+row.id));}}else if(type==="expense"){const [bills,debts]=await Promise.all([api("/api/bills"),api("/api/debts")]);for(const row of bills.filter(x=>x.active))select.appendChild(new Option("Bill: "+row.name,"bill:"+row.id));for(const row of debts.filter(x=>x.active))select.appendChild(new Option("Debt: "+row.name,"debt:"+row.id));}}
const linked=document.getElementById("tx-linked");
function updateExtraPrincipal(){document.getElementById("extra-principal").hidden=!linked.value.startsWith("debt:");}
linked.addEventListener("change",updateExtraPrincipal);
document.getElementById("tx-type").addEventListener("change",()=>loadCategories().then(updateExtraPrincipal).catch(e=>message(e.message,true)));
document.getElementById("transaction-form").addEventListener("submit",async(e)=>{e.preventDefault();const f=e.currentTarget;const b=f.querySelector("button");b.disabled=true;try{let amount=cents(f.elements.amount.value);const transactionType=f.elements.transaction_type.value;if(transactionType==="expense")amount=-amount;const linkValue=f.elements.linked_obligation.value;const linkParts=linkValue?linkValue.split(":"):[];const payload={transaction_date:f.elements.transaction_date.value,transaction_type:transactionType,category:f.elements.category.value,linked_obligation_type:linkParts[0]||null,linked_obligation_id:linkParts.length?Number(linkParts[1]):null,description:f.elements.description.value.trim(),extra_debt_payment:linkParts[0]==="debt"&&f.elements.extra_debt_payment.checked,amount_cents:amount,account_name:f.elements.account_name.value.trim()||null,notes:f.elements.notes.value.trim()||null};if(!await saveTransaction("/api/transactions","POST",payload))return;f.reset();f.elements.transaction_date.value=new Date().toISOString().slice(0,10);await loadCategories();await refresh();message("Transaction saved.");}catch(err){message(err.message,true);}finally{b.disabled=false;}});
document.getElementById("tx-date").value=new Date().toISOString().slice(0,10);
async function initialize(){
 await loadCategories();
 const params=new URLSearchParams(location.search);
 const debt=Number(params.get("extra_debt")), amount=Number(params.get("amount"));
 if(debt>0&&amount>0&&Array.from(linked.options).some(option=>option.value==="debt:"+debt)){
  linked.value="debt:"+debt;
  document.getElementById("tx-amount").value=(amount/100).toFixed(2);
  document.getElementById("tx-description").value="Extra debt payment";
  document.getElementById("transaction-form").elements.extra_debt_payment.checked=true;
 }
 updateExtraPrincipal();
 await refresh();
}
initialize().catch(e=>message("Could not load transactions: "+e.message,true));
</script></body></html>"""
