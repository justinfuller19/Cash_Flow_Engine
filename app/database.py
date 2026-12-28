"""SQLite persistence for CashFlow Engine.

The database path can be overridden with CASHFLOW_DB_PATH. The default is
data/cashflow.db relative to the project root. SQLite is used through the
standard library to keep deployment lightweight on Raspberry Pi.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import date, timedelta
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATABASE_PATH = PROJECT_ROOT / "data" / "cashflow.db"

#: Current schema version. Bump when adding a migration to _apply_migrations().
SCHEMA_VERSION = 30


def base_database_path() -> Path:
    """Return the configured default database path, independent of request tenant."""
    configured = os.environ.get("CASHFLOW_DB_PATH")
    return Path(configured).expanduser().resolve() if configured else DEFAULT_DATABASE_PATH


def database_path() -> Path:
    """Resolve the active household's isolated database file.

    Household 1 adopts the existing database to preserve current installations.
    Later households receive sibling files named <database>.household-N.sqlite.
    """
    base = base_database_path()
    try:
        from .auth import current_household_id
        household_id = current_household_id()
    except ImportError:
        household_id = None
    if household_id is None or household_id == 1:
        return base
    return base.with_name(f"{base.stem}.household-{household_id}{base.suffix}")


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """Open a configured SQLite connection and commit or roll back atomically."""
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 10000")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize_database() -> None:
    """Create the current schema and apply any pending migrations."""
    with connect() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS persons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 1 AND 120),
                default_buffer_cents INTEGER NOT NULL DEFAULT 0
                    CHECK(default_buffer_cents >= 0),
                active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS income_sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
                name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 1 AND 120),
                net_amount_cents INTEGER NOT NULL CHECK(net_amount_cents >= 0),
                frequency TEXT NOT NULL CHECK(frequency IN
                    ('weekly', 'biweekly', 'semimonthly', 'twice_monthly_last', 'first_third_friday', 'last_business_day', 'monthly', 'irregular')),
                next_payday TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS bills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 1 AND 120),
                amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
                due_day_of_month INTEGER CHECK(due_day_of_month BETWEEN 1 AND 31),
                next_due_date TEXT,
                flexible_window_days INTEGER NOT NULL DEFAULT 0
                    CHECK(flexible_window_days BETWEEN 0 AND 31),
                active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS credit_cards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 1 AND 120),
                balance_cents INTEGER NOT NULL DEFAULT 0 CHECK(balance_cents >= 0),
                minimum_payment_cents INTEGER NOT NULL DEFAULT 0
                    CHECK(minimum_payment_cents >= 0),
                planned_payment_cents INTEGER NOT NULL DEFAULT 0
                    CHECK(planned_payment_cents >= 0),
                due_day_of_month INTEGER CHECK(due_day_of_month BETWEEN 1 AND 31),
                apr_percent REAL NOT NULL DEFAULT 0 CHECK(apr_percent >= 0),
                interest_date TEXT,
                active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS savings_accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 1 AND 120),
                current_balance_cents INTEGER NOT NULL DEFAULT 0
                    CHECK(current_balance_cents >= 0),
                apy_percent REAL NOT NULL DEFAULT 0 CHECK(apy_percent >= 0),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS savings_goals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 1 AND 120),
                target_amount_cents INTEGER NOT NULL CHECK(target_amount_cents >= 0),
                current_balance_cents INTEGER NOT NULL DEFAULT 0
                    CHECK(current_balance_cents >= 0),
                target_date TEXT,
                last_contribution_date TEXT,
                priority INTEGER NOT NULL DEFAULT 100,
                active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 1 AND 40),
                transaction_type TEXT NOT NULL CHECK(transaction_type IN ('income', 'expense', 'transfer')),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(transaction_type, name COLLATE NOCASE)
            );

            CREATE TABLE IF NOT EXISTS email_notification_log (
                notification_key TEXT PRIMARY KEY,
                payload_hash TEXT NOT NULL,
                last_sent_on TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                transaction_date TEXT NOT NULL,
                category TEXT NOT NULL CHECK(length(trim(category)) BETWEEN 1 AND 40),
                transaction_type TEXT NOT NULL DEFAULT 'expense' CHECK(transaction_type IN ('income', 'expense', 'transfer')),
                linked_obligation_type TEXT CHECK(linked_obligation_type IN ('income', 'bill', 'debt')),
                linked_obligation_id INTEGER,
                description TEXT NOT NULL CHECK(length(trim(description)) BETWEEN 1 AND 200),
                amount_cents INTEGER NOT NULL,
                account_name TEXT,
                notes TEXT,
                debt_balance_applied INTEGER NOT NULL DEFAULT 0 CHECK(debt_balance_applied IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS payday_plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                plan_date TEXT NOT NULL,
                period_start TEXT NOT NULL,
                period_end TEXT NOT NULL,
                starting_cash_cents INTEGER NOT NULL CHECK(starting_cash_cents >= 0),
                debt_strategy TEXT NOT NULL CHECK(debt_strategy IN ('avalanche', 'snowball')),
                status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft', 'active', 'completed', 'cancelled')),
                is_auto_generated INTEGER NOT NULL DEFAULT 0 CHECK(is_auto_generated IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CHECK(period_end >= period_start)
            );

            CREATE TABLE IF NOT EXISTS plan_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                plan_id INTEGER NOT NULL REFERENCES payday_plans(id) ON DELETE CASCADE,
                category TEXT NOT NULL,
                name TEXT NOT NULL,
                requested_cents INTEGER NOT NULL CHECK(requested_cents >= 0),
                funded_cents INTEGER NOT NULL CHECK(funded_cents >= 0),
                unfunded_cents INTEGER NOT NULL CHECK(unfunded_cents >= 0),
                due_date TEXT,
                note TEXT,
                savings_goal_id INTEGER REFERENCES savings_goals(id) ON DELETE SET NULL,
                actual_transaction_id INTEGER REFERENCES transactions(id) ON DELETE SET NULL,
                is_completed INTEGER NOT NULL DEFAULT 0 CHECK(is_completed IN (0, 1))
            );

            CREATE TABLE IF NOT EXISTS household_settings (
                id INTEGER PRIMARY KEY CHECK(id = 1),
                buffer_target_cents INTEGER NOT NULL DEFAULT 0
                    CHECK(buffer_target_cents >= 0),
                starting_cash_cents INTEGER NOT NULL DEFAULT 0
                    CHECK(starting_cash_cents >= 0),
                financial_week_start TEXT NOT NULL DEFAULT 'Friday'
                    CHECK(financial_week_start IN ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')),
                paycheck_group_window_days INTEGER NOT NULL DEFAULT 2
                    CHECK(paycheck_group_window_days BETWEEN 0 AND 14),
                end_of_period_target_cents INTEGER NOT NULL DEFAULT 0
                    CHECK(end_of_period_target_cents >= 0),
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS surplus_allocations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                allocation_date TEXT NOT NULL,
                allocation_type TEXT NOT NULL CHECK(allocation_type IN ('debt', 'buffer', 'savings', 'unallocated')),
                amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
                target_debt_id INTEGER REFERENCES credit_cards(id) ON DELETE SET NULL,
                savings_goal_id INTEGER REFERENCES savings_goals(id) ON DELETE SET NULL,
                description TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'planned' CHECK(status IN ('planned', 'recorded', 'cancelled')),
                actual_amount_cents INTEGER CHECK(actual_amount_cents IS NULL OR actual_amount_cents >= 0),
                transaction_id INTEGER REFERENCES transactions(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_surplus_allocations_status_date
                ON surplus_allocations(status, allocation_date);

            CREATE INDEX IF NOT EXISTS idx_income_person ON income_sources(person_id);
            CREATE INDEX IF NOT EXISTS idx_bills_due_date ON bills(next_due_date);
            CREATE INDEX IF NOT EXISTS idx_transactions_date ON transactions(transaction_date);
            CREATE INDEX IF NOT EXISTS idx_plan_items_plan ON plan_items(plan_id);
            """
        )
        db.execute("BEGIN IMMEDIATE")
        _apply_migrations(db)
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")



def _apply_migrations(db: sqlite3.Connection) -> None:
    """Bring an existing database up to SCHEMA_VERSION.

    Fresh databases already match the current schema because the
    CREATE TABLE statements above describe the latest version; migrations
    only adjust databases created by earlier releases.
    """
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version < 2:
        # Version 2 added the active flag to persons (soft deactivation
        # instead of hard deletion for records referenced by history).
        columns = {row["name"] for row in db.execute("PRAGMA table_info(persons)")}
        if "active" not in columns:
            db.execute(
                "ALTER TABLE persons ADD COLUMN active INTEGER NOT NULL "
                "DEFAULT 1 CHECK(active IN (0, 1))"
            )

    if version < 3:
        # Version 3 adds the fields required to manage recurring bills and debts.
        bill_columns = {row["name"] for row in db.execute("PRAGMA table_info(bills)")}
        bill_additions = {
            "category": "TEXT NOT NULL DEFAULT 'other'",
            "frequency": "TEXT NOT NULL DEFAULT 'monthly'",
            "autopay": "INTEGER NOT NULL DEFAULT 0 CHECK(autopay IN (0, 1))",
        }
        for column, declaration in bill_additions.items():
            if column not in bill_columns:
                db.execute(f"ALTER TABLE bills ADD COLUMN {column} {declaration}")

        debt_columns = {row["name"] for row in db.execute("PRAGMA table_info(credit_cards)")}
        if "next_due_date" not in debt_columns:
            db.execute("ALTER TABLE credit_cards ADD COLUMN next_due_date TEXT")
        db.execute("CREATE INDEX IF NOT EXISTS idx_bills_active_due ON bills(active, next_due_date)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_debts_active_due ON credit_cards(active, due_day_of_month)")

    if version < 4:
        # Version 4 supports explicit per-payday savings contributions and saved plan totals.
        goal_columns = {row["name"] for row in db.execute("PRAGMA table_info(savings_goals)")}
        if "contribution_per_period_cents" not in goal_columns:
            db.execute(
                "ALTER TABLE savings_goals ADD COLUMN contribution_per_period_cents "
                "INTEGER NOT NULL DEFAULT 0 CHECK(contribution_per_period_cents >= 0)"
            )

        plan_columns = {row["name"] for row in db.execute("PRAGMA table_info(payday_plans)")}
        plan_additions = {
            "income_cents": "INTEGER NOT NULL DEFAULT 0 CHECK(income_cents >= 0)",
            "total_available_cents": "INTEGER NOT NULL DEFAULT 0 CHECK(total_available_cents >= 0)",
            "allocated_cents": "INTEGER NOT NULL DEFAULT 0 CHECK(allocated_cents >= 0)",
            "unallocated_cents": "INTEGER NOT NULL DEFAULT 0 CHECK(unallocated_cents >= 0)",
            "unfunded_cents": "INTEGER NOT NULL DEFAULT 0 CHECK(unfunded_cents >= 0)",
            "target_card": "TEXT",
        }
        for column, declaration in plan_additions.items():
            if column not in plan_columns:
                db.execute(f"ALTER TABLE payday_plans ADD COLUMN {column} {declaration}")

    if version < 5:
        # Version 5 adds actual-action tracking to payday checklist items.
        item_columns = {row["name"] for row in db.execute("PRAGMA table_info(plan_items)")}
        item_additions = {
            "status": "TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'completed', 'skipped', 'attention'))",
            "actual_amount_cents": "INTEGER CHECK(actual_amount_cents >= 0)",
            "actual_date": "TEXT",
        }
        for column, declaration in item_additions.items():
            if column not in item_columns:
                db.execute(f"ALTER TABLE plan_items ADD COLUMN {column} {declaration}")
        db.execute("UPDATE plan_items SET status = 'completed' WHERE is_completed = 1")
        db.execute("CREATE INDEX IF NOT EXISTS idx_plan_items_status ON plan_items(status, plan_id)")

    if version < 6:
        # Version 6 replaces per-person buffer reservations with one shared
        # household cash buffer target (plus a stored starting cash balance).
        # Existing databases seed the household target from the sum of active
        # members' buffers so reserved amounts do not change on upgrade.
        db.execute(
            """CREATE TABLE IF NOT EXISTS household_settings (
                   id INTEGER PRIMARY KEY CHECK(id = 1),
                   buffer_target_cents INTEGER NOT NULL DEFAULT 0
                       CHECK(buffer_target_cents >= 0),
                   starting_cash_cents INTEGER NOT NULL DEFAULT 0
                       CHECK(starting_cash_cents >= 0),
                   updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
               )"""
        )
        row = db.execute("SELECT id FROM household_settings WHERE id = 1").fetchone()
        if row is None:
            seed_cents = db.execute(
                "SELECT COALESCE(SUM(default_buffer_cents), 0) "
                "FROM persons WHERE active = 1"
            ).fetchone()[0]
            db.execute(
                "INSERT INTO household_settings (id, buffer_target_cents) VALUES (1, ?)",
                (seed_cents,),
            )

    if version < 7:
        # Version 7 adds typed, user-managed transaction categories while preserving
        # the text labels already stored on historical transactions.
        transaction_columns = {row["name"] for row in db.execute("PRAGMA table_info(transactions)")}
        if "transaction_type" not in transaction_columns:
            db.execute(
                "ALTER TABLE transactions ADD COLUMN transaction_type TEXT NOT NULL "
                "DEFAULT 'expense' CHECK(transaction_type IN ('income', 'expense', 'transfer'))"
            )
            # Infer legacy types only when the column is first introduced. If an
            # interrupted/partial migration already created it, do not overwrite
            # transaction types that may have been saved since then.
            db.execute(
                """UPDATE transactions
                   SET transaction_type = CASE
                       WHEN lower(trim(category)) IN ('income', 'paycheck', 'side income',
                           'reimbursements', 'other income') THEN 'income'
                       ELSE 'expense'
                   END"""
            )
        defaults = {
            "expense": ("groceries", "fuel", "restaurants", "household supplies",
                        "shopping", "entertainment", "medical", "housing", "utilities",
                        "transportation", "insurance", "debt", "savings", "food", "other"),
            "income": ("paychecks", "side income", "reimbursements", "other income", "income"),
            "transfer": ("account transfer",),
        }
        for category_type, names in defaults.items():
            for name in names:
                db.execute(
                    "INSERT OR IGNORE INTO categories (name, transaction_type) VALUES (?, ?)",
                    (name, category_type),
                )
        for row in db.execute(
            "SELECT DISTINCT category, transaction_type FROM transactions"
        ).fetchall():
            name = row["category"].strip()[:40] or "other"
            db.execute(
                "INSERT OR IGNORE INTO categories (name, transaction_type) VALUES (?, ?)",
                (name, row["transaction_type"]),
            )
        db.execute("CREATE INDEX IF NOT EXISTS idx_categories_type ON categories(transaction_type, name)")

    if version < 8:
        # Version 8 allows a recorded transaction to be linked explicitly to a
        # scheduled income source, bill, or debt payment so reports can avoid
        # counting the same cash movement twice.
        transaction_columns = {row["name"] for row in db.execute("PRAGMA table_info(transactions)")}
        if "linked_obligation_type" not in transaction_columns:
            db.execute(
                "ALTER TABLE transactions ADD COLUMN linked_obligation_type "
                "TEXT CHECK(linked_obligation_type IN ('income', 'bill', 'debt'))"
            )
        if "linked_obligation_id" not in transaction_columns:
            db.execute("ALTER TABLE transactions ADD COLUMN linked_obligation_id INTEGER")
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_transactions_linked_obligation "
            "ON transactions(linked_obligation_type, linked_obligation_id)"
        )

    if version < 9:
        # Idempotency log prevents repeated due-date reminders and controls
        # repeated shortfall alerts across daily systemd timer runs.
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_email_notification_last_sent "
            "ON email_notification_log(last_sent_on)"
        )

    if version < 10:
        # Version 10 adds the configurable start day for the household's
        # seven-day financial week. Existing households default to Friday.
        settings_columns = {row["name"] for row in db.execute("PRAGMA table_info(household_settings)")}
        if "financial_week_start" not in settings_columns:
            db.execute(
                "ALTER TABLE household_settings ADD COLUMN financial_week_start TEXT NOT NULL "
                "DEFAULT 'Friday' CHECK(financial_week_start IN "
                "('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'))"
            )

    if version < 12:
        # Weekly savings schedules are independent of paydays. The stored weekly
        # target is recalculated when the user edits the goal, not when a deposit
        # is recorded, so missed weekly targets can carry forward.
        goal_columns = {row["name"] for row in db.execute("PRAGMA table_info(savings_goals)")}
        if "weekly_target_cents" not in goal_columns:
            db.execute("ALTER TABLE savings_goals ADD COLUMN weekly_target_cents INTEGER NOT NULL DEFAULT 0 CHECK(weekly_target_cents >= 0)")
        if "schedule_start_date" not in goal_columns:
            db.execute("ALTER TABLE savings_goals ADD COLUMN schedule_start_date TEXT")
        db.execute("UPDATE savings_goals SET schedule_start_date = COALESCE(schedule_start_date, date(created_at))")
        # Rebase existing dated goals onto the current financial week so their
        # first automatic weekly target does not invent arrears from before the
        # feature existed.
        settings = db.execute(
            "SELECT financial_week_start FROM household_settings WHERE id = 1"
        ).fetchone()
        weekday = {"Monday": 0, "Tuesday": 1, "Wednesday": 2, "Thursday": 3,
                   "Friday": 4, "Saturday": 5, "Sunday": 6}.get(
                       settings["financial_week_start"] if settings else "Friday", 4
                   )
        today = date.today()
        week_start = today - timedelta(days=(today.weekday() - weekday) % 7)
        for goal in db.execute(
            "SELECT id, target_amount_cents, current_balance_cents, target_date FROM savings_goals"
        ).fetchall():
            target = date.fromisoformat(goal["target_date"]) if goal["target_date"] else None
            remaining = max(0, goal["target_amount_cents"] - goal["current_balance_cents"])
            if target is not None and target >= week_start and remaining > 0:
                weeks = max(1, ((target - week_start).days // 7) + 1)
                weekly = (remaining + weeks - 1) // weeks
            else:
                weekly = 0
            db.execute(
                "UPDATE savings_goals SET weekly_target_cents = ?, schedule_start_date = ? WHERE id = ?",
                (weekly, week_start.isoformat(), goal["id"]),
            )

    if version < 11:
        # Persist user-controlled allocations of safe surplus without initiating
        # transfers. Planned allocations reserve the amount until reconciled.
        db.execute(
            """CREATE TABLE IF NOT EXISTS surplus_allocations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                allocation_date TEXT NOT NULL,
                allocation_type TEXT NOT NULL CHECK(allocation_type IN ('debt', 'buffer', 'savings', 'unallocated')),
                amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
                target_debt_id INTEGER REFERENCES credit_cards(id) ON DELETE SET NULL,
                savings_goal_id INTEGER REFERENCES savings_goals(id) ON DELETE SET NULL,
                description TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'planned' CHECK(status IN ('planned', 'recorded', 'cancelled')),
                actual_amount_cents INTEGER CHECK(actual_amount_cents IS NULL OR actual_amount_cents >= 0),
                transaction_id INTEGER REFERENCES transactions(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_surplus_allocations_status_date "
            "ON surplus_allocations(status, allocation_date)"
        )

    if version < 13:
        # Distinguish automatically generated weekly checklists from manually
        # created plans while retaining all existing plan history.
        plan_columns = {row["name"] for row in db.execute("PRAGMA table_info(payday_plans)")}
        if "is_auto_generated" not in plan_columns:
            db.execute(
                "ALTER TABLE payday_plans ADD COLUMN is_auto_generated INTEGER NOT NULL "
                "DEFAULT 0 CHECK(is_auto_generated IN (0, 1))"
            )
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_auto_weekly_plans "
            "ON payday_plans(is_auto_generated, period_start, period_end, status)"
        )

    if version < 14:
        # Track savings-goal links and their actual transaction so checklist
        # contributions update balances and weekly savings carryover exactly once.
        item_columns = {row["name"] for row in db.execute("PRAGMA table_info(plan_items)")}
        if "savings_goal_id" not in item_columns:
            db.execute(
                "ALTER TABLE plan_items ADD COLUMN savings_goal_id INTEGER "
                "REFERENCES savings_goals(id) ON DELETE SET NULL"
            )
        if "actual_transaction_id" not in item_columns:
            db.execute(
                "ALTER TABLE plan_items ADD COLUMN actual_transaction_id INTEGER "
                "REFERENCES transactions(id) ON DELETE SET NULL"
            )
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_plan_items_savings_goal "
            "ON plan_items(savings_goal_id, actual_transaction_id)"
        )

    if version < 15:
        # Enforce one active auto-generated checklist per financial week. If a
        # prior race created duplicates, keep the newest active plan and mark
        # older duplicates cancelled so their checklist history is preserved.
        db.execute(
            """UPDATE payday_plans SET status = 'cancelled'
               WHERE is_auto_generated = 1 AND status = 'active'
                 AND id NOT IN (
                     SELECT MAX(id) FROM payday_plans
                     WHERE is_auto_generated = 1 AND status = 'active'
                     GROUP BY period_start, period_end
                 )"""
        )
        db.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS idx_one_active_auto_plan_per_week
               ON payday_plans(period_start, period_end)
               WHERE is_auto_generated = 1 AND status = 'active'"""
        )

    if version < 16:
        # Savings are weekly, not per-paycheck. Preserve existing undated goals
        # by carrying their former per-payday amount into a weekly target once.
        goal_columns = {row["name"] for row in db.execute("PRAGMA table_info(savings_goals)")}
        if "contribution_per_period_cents" in goal_columns:
            db.execute(
                """UPDATE savings_goals
                   SET weekly_target_cents = contribution_per_period_cents
                   WHERE target_date IS NULL AND weekly_target_cents = 0
                     AND contribution_per_period_cents > 0"""
            )
            # Keep the legacy storage column for backward-compatible databases,
            # but stop using it in the application and clear its old values.
            db.execute("UPDATE savings_goals SET contribution_per_period_cents = 0")



    if version < 17:
        # Version 17 records dated, confirmed household cash snapshots. The old
        # single starting-cash setting is retained for compatibility and seeded
        # as a snapshot only when it contains a nonzero legacy value.
        _ensure_cash_snapshots(db)
        settings = db.execute(
            "SELECT starting_cash_cents, financial_week_start, updated_at "
            "FROM household_settings WHERE id = 1"
        ).fetchone()
        if settings and settings["starting_cash_cents"] > 0:
            weekday = {
                "Monday": 0, "Tuesday": 1, "Wednesday": 2, "Thursday": 3,
                "Friday": 4, "Saturday": 5, "Sunday": 6,
            }.get(settings["financial_week_start"], 4)
            today = date.today()
            week_start = today - timedelta(days=(today.weekday() - weekday) % 7)
            db.execute(
                """INSERT OR IGNORE INTO cash_balance_snapshots
                   (effective_week_start, balance_cents, confirmed_at)
                   VALUES (?, ?, ?)""",
                (week_start.isoformat(), settings["starting_cash_cents"], settings["updated_at"]),
            )


    if version < 18:
        # Version 18 stores reviewable debt-payment match suggestions. Suggestions
        # never change a transaction link until the user confirms one.
        db.execute(
            """CREATE TABLE IF NOT EXISTS debt_payment_match_suggestions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                transaction_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
                debt_id INTEGER NOT NULL REFERENCES credit_cards(id) ON DELETE CASCADE,
                due_date TEXT NOT NULL,
                confidence TEXT NOT NULL CHECK(confidence IN ('high', 'review')),
                reason TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending', 'confirmed', 'dismissed', 'stale')),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(transaction_id, debt_id, due_date)
            )"""
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_debt_match_suggestions_status "
            "ON debt_payment_match_suggestions(status, transaction_id)"
        )

    if version < 19:
        # Version 19 expands the allowed income recurrence rules. Rebuild the
        # table to replace its CHECK constraint while preserving existing rows.
        income_columns = {row["name"] for row in db.execute("PRAGMA table_info(income_sources)")}
        if income_columns:
            db.execute("ALTER TABLE income_sources RENAME TO income_sources_phase18")
            db.execute(
                """CREATE TABLE income_sources (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
                    name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 1 AND 120),
                    net_amount_cents INTEGER NOT NULL CHECK(net_amount_cents >= 0),
                    frequency TEXT NOT NULL CHECK(frequency IN
                        ('weekly', 'biweekly', 'semimonthly', 'twice_monthly_last',
                         'first_third_friday', 'last_business_day', 'monthly', 'irregular')),
                    next_payday TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0, 1)),
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )"""
            )
            db.execute(
                """INSERT INTO income_sources
                   (id, person_id, name, net_amount_cents, frequency, next_payday, active, created_at)
                   SELECT id, person_id, name, net_amount_cents, frequency, next_payday, active, created_at
                   FROM income_sources_phase18"""
            )
            db.execute("DROP TABLE income_sources_phase18")
            db.execute("CREATE INDEX IF NOT EXISTS idx_income_person ON income_sources(person_id)")


    if version < 20:
        # Version 20 supports scheduled income end dates and temporary,
        # effective-dated paycheck amount overrides without rewriting history.
        income_columns = {row["name"] for row in db.execute("PRAGMA table_info(income_sources)")}
        if "end_date" not in income_columns:
            db.execute("ALTER TABLE income_sources ADD COLUMN end_date TEXT")
        db.execute(
            """CREATE TABLE IF NOT EXISTS income_amount_overrides (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                income_source_id INTEGER NOT NULL REFERENCES income_sources(id) ON DELETE CASCADE,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
                reason TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CHECK(end_date >= start_date),
                UNIQUE(income_source_id, start_date, end_date)
            )"""
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_income_overrides_source_dates "
            "ON income_amount_overrides(income_source_id, start_date, end_date)"
        )

    if version < 21:
        # Version 21 adds a review queue for possible links between unlinked
        # expense transactions and recurring bill obligations. Suggestions
        # never alter a transaction until explicitly confirmed.
        db.execute(
            """CREATE TABLE IF NOT EXISTS bill_payment_match_suggestions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                transaction_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
                bill_id INTEGER NOT NULL REFERENCES bills(id) ON DELETE CASCADE,
                due_date TEXT NOT NULL,
                confidence TEXT NOT NULL CHECK(confidence IN ('high', 'review')),
                reason TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending', 'confirmed', 'dismissed', 'stale')),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(transaction_id, bill_id, due_date)
            )"""
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_bill_match_suggestions_status "
            "ON bill_payment_match_suggestions(status, transaction_id)"
        )



    if version < 22:
        # Version 22 adds the household-configurable paycheck grouping window.
        # Existing households receive the agreed two-day default.
        settings_columns = {row["name"] for row in db.execute("PRAGMA table_info(household_settings)")}
        if "paycheck_group_window_days" not in settings_columns:
            db.execute(
                "ALTER TABLE household_settings ADD COLUMN paycheck_group_window_days "
                "INTEGER NOT NULL DEFAULT 2 CHECK(paycheck_group_window_days BETWEEN 0 AND 14)"
            )

    if version < 23:
        # Version 23 adds the soft end-of-period target and the next scheduled
        # interest date for each debt. Both are configuration only; no balances
        # or historical transactions are changed.
        settings_columns = {row["name"] for row in db.execute("PRAGMA table_info(household_settings)")}
        if "end_of_period_target_cents" not in settings_columns:
            db.execute(
                "ALTER TABLE household_settings ADD COLUMN end_of_period_target_cents "
                "INTEGER NOT NULL DEFAULT 0 CHECK(end_of_period_target_cents >= 0)"
            )
        debt_columns = {row["name"] for row in db.execute("PRAGMA table_info(credit_cards)")}
        if "interest_date" not in debt_columns:
            db.execute("ALTER TABLE credit_cards ADD COLUMN interest_date TEXT")

    if version < 24:
        # Version 24 adds an optional user-selected planned payment amount.
        # Zero means use the saved minimum payment amount.
        debt_columns = {row["name"] for row in db.execute("PRAGMA table_info(credit_cards)")}
        if "planned_payment_cents" not in debt_columns:
            db.execute(
                "ALTER TABLE credit_cards ADD COLUMN planned_payment_cents "
                "INTEGER NOT NULL DEFAULT 0 CHECK(planned_payment_cents >= 0)"
            )

    if version < 25:
        # Version 25 records the last actual savings contribution so the
        # current pay period is not planned a second time after a contribution.
        savings_columns = {row["name"] for row in db.execute("PRAGMA table_info(savings_goals)")}
        if "last_contribution_date" not in savings_columns:
            db.execute("ALTER TABLE savings_goals ADD COLUMN last_contribution_date TEXT")

    if version < 26:
        # Version 26 tracks whether a linked debt payment has been applied to
        # the saved balance. Existing linked debt expenses already changed
        # balances under the prior ledger behavior, so mark them as applied.
        transaction_columns = {row["name"] for row in db.execute("PRAGMA table_info(transactions)")}
        if "debt_balance_applied" not in transaction_columns:
            db.execute(
                "ALTER TABLE transactions ADD COLUMN debt_balance_applied "
                "INTEGER NOT NULL DEFAULT 0 CHECK(debt_balance_applied IN (0, 1))"
            )
            db.execute(
                """UPDATE transactions SET debt_balance_applied = 1
                   WHERE linked_obligation_type = 'debt' AND transaction_type = 'expense'"""
            )

    if version < 27:
        # Version 27 supports a one-off bill amount override or cancellation
        # without changing the recurring bill schedule.
        db.execute(
            """CREATE TABLE IF NOT EXISTS bill_occurrence_overrides (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bill_id INTEGER NOT NULL REFERENCES bills(id) ON DELETE CASCADE,
                due_date TEXT NOT NULL,
                amount_cents INTEGER CHECK(amount_cents IS NULL OR amount_cents >= 0),
                status TEXT NOT NULL DEFAULT 'scheduled'
                    CHECK(status IN ('scheduled', 'cancelled')),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(bill_id, due_date)
            )"""
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_bill_occurrence_overrides_due "
            "ON bill_occurrence_overrides(bill_id, due_date)"
        )

    if version < 28:
        # Remember each auto-posted occurrence independently of the ledger
        # row so deleting or editing an entry does not recreate it.
        db.execute(
            """CREATE TABLE IF NOT EXISTS scheduled_ledger_posts (
                obligation_type TEXT NOT NULL CHECK(obligation_type IN ('income', 'bill')),
                obligation_id INTEGER NOT NULL,
                occurrence_date TEXT NOT NULL,
                PRIMARY KEY (obligation_type, obligation_id, occurrence_date)
            )"""
        )
        db.execute(
            """INSERT OR IGNORE INTO scheduled_ledger_posts
               (obligation_type, obligation_id, occurrence_date)
               SELECT linked_obligation_type, linked_obligation_id, transaction_date
               FROM transactions
               WHERE linked_obligation_type IN ('income', 'bill')
                 AND linked_obligation_id IS NOT NULL
                 AND notes = 'Automatically posted to the internal ledger; edit or delete to correct.'"""
        )

    if version < 29:
        # Old checklist contributions already increased the savings goal's
        # balance. Correct only the ledger sign and the reconciliation marker.
        db.execute(
            """UPDATE transactions
               SET amount_cents = -ABS(amount_cents),
                   notes = 'cashflow_savings_goal_id=' || (
                       SELECT pi.savings_goal_id FROM plan_items pi
                       WHERE pi.actual_transaction_id = transactions.id
                         AND pi.category = 'savings' AND pi.savings_goal_id IS NOT NULL
                       ORDER BY pi.id LIMIT 1
                   ) || ';'
               WHERE transaction_type = 'expense'
                 AND notes LIKE 'Recorded from automatic weekly checklist item #%'
                 AND EXISTS (
                     SELECT 1 FROM plan_items pi WHERE pi.actual_transaction_id = transactions.id
                       AND pi.category = 'savings' AND pi.savings_goal_id IS NOT NULL
                       AND notes = 'Recorded from automatic weekly checklist item #' || pi.id
                 )"""
        )
        db.execute(
            """UPDATE savings_goals SET last_contribution_date = (
                   SELECT MAX(t.transaction_date) FROM transactions t
                   WHERE t.notes LIKE 'cashflow_savings_goal_id=' || savings_goals.id || ';%'
                     AND t.transaction_type = 'expense' AND t.amount_cents < 0
                     AND t.transaction_date <= ?
               )
               WHERE EXISTS (
                   SELECT 1 FROM plan_items pi JOIN transactions t ON t.id = pi.actual_transaction_id
                   WHERE pi.category = 'savings' AND pi.savings_goal_id = savings_goals.id
                     AND t.notes = 'cashflow_savings_goal_id=' || savings_goals.id || ';'
                     AND t.transaction_type = 'expense' AND t.amount_cents < 0
                     AND t.transaction_date <= ?
               )""",
            (date.today().isoformat(), date.today().isoformat()),
        )

    if version < 30:
        # NULL preserves the opening-day convention for legacy snapshots.
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        _ensure_cash_snapshots(db)
        additions = (
            ("cash_balance_snapshots", "included_transaction_id", "INTEGER"),
            ("cash_balance_snapshots", "dated_balance_cents", "INTEGER"),
            ("cash_balance_snapshots", "scheduled_activity_included",
             "INTEGER NOT NULL DEFAULT 0 CHECK(scheduled_activity_included IN (0, 1))"),
            ("transactions", "is_unconfirmed_schedule",
             "INTEGER NOT NULL DEFAULT 0 CHECK(is_unconfirmed_schedule IN (0, 1))"),
            ("transactions", "extra_debt_payment", "INTEGER NOT NULL DEFAULT 0 CHECK(extra_debt_payment IN (0, 1))"),
            ("transactions", "debt_principal_applied_cents", "INTEGER CHECK(debt_principal_applied_cents >= 0)"),
            ("household_settings", "extra_debt_order",
             "TEXT NOT NULL DEFAULT 'avalanche' CHECK(extra_debt_order IN ('avalanche', 'snowball', 'manual'))"),
            ("credit_cards", "extra_payment_priority",
             "INTEGER NOT NULL DEFAULT 100 CHECK(extra_payment_priority >= 0)"),
            ("credit_cards", "interest_method",
             "TEXT NOT NULL DEFAULT 'monthly' CHECK(interest_method IN ('monthly', 'daily_simple', 'off'))"),
        )
        for table, column, definition in additions:
            if column not in {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
                if column == "is_unconfirmed_schedule":
                    db.execute(
                        """UPDATE transactions SET is_unconfirmed_schedule = 1
                           WHERE linked_obligation_type IN ('income', 'bill')
                             AND notes = 'Automatically posted to the internal ledger; edit or delete to correct.'"""
                    )



def _ensure_cash_snapshots(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS cash_balance_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            effective_week_start TEXT NOT NULL,
            balance_cents INTEGER NOT NULL CHECK(balance_cents >= 0),
            confirmed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(effective_week_start)
        )"""
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_cash_snapshots_effective_week "
        "ON cash_balance_snapshots(effective_week_start DESC)"
    )
