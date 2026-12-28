#!/usr/bin/env python3
"""Send optional CashFlow Engine due-date reminders and shortfall alerts."""
from __future__ import annotations

import argparse
import hashlib
import os
import smtplib
import sqlite3
import ssl
import sys
from dataclasses import dataclass, replace
from datetime import date, timedelta
from email.message import EmailMessage

from app import auth, database
from app.pay_period_service import build_pay_period_forecast


@dataclass(frozen=True)
class EmailConfig:
    host: str
    port: int
    sender: str
    recipients: tuple[str, ...]
    username: str = ""
    password: str = ""


def load_email_config(environ=None) -> EmailConfig | None:
    environ = environ if environ is not None else os.environ
    keys = (
        "CASHFLOW_SMTP_HOST", "CASHFLOW_SMTP_FROM", "CASHFLOW_EMAIL_TO",
    )
    if not any(environ.get(key, "").strip() for key in keys):
        return None
    host = environ.get("CASHFLOW_SMTP_HOST", "").strip()
    sender = environ.get("CASHFLOW_SMTP_FROM", "").strip()
    recipients = tuple(
        item.strip() for item in environ.get("CASHFLOW_EMAIL_TO", "").split(",")
        if item.strip()
    )
    username = environ.get("CASHFLOW_SMTP_USERNAME", "").strip()
    password = environ.get("CASHFLOW_SMTP_PASSWORD", "")
    if not host or not sender:
        raise ValueError(
            "Email is partially configured. Set CASHFLOW_SMTP_HOST and "
            "CASHFLOW_SMTP_FROM together. Recipients may be set per household in Account settings."
        )
    if bool(username) != bool(password):
        raise ValueError("Set both CASHFLOW_SMTP_USERNAME and CASHFLOW_SMTP_PASSWORD, or neither.")
    try:
        port = int(environ.get("CASHFLOW_SMTP_PORT", "587"))
    except ValueError as exc:
        raise ValueError("CASHFLOW_SMTP_PORT must be an integer.") from exc
    if not 1 <= port <= 65535:
        raise ValueError("CASHFLOW_SMTP_PORT must be between 1 and 65535.")
    return EmailConfig(host, port, sender, recipients, username, password)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}${cents // 100:,}.{cents % 100:02d}"


def _notification_row(key: str):
    with database.connect() as db:
        row = db.execute(
            "SELECT notification_key, payload_hash, last_sent_on FROM email_notification_log WHERE notification_key = ?",
            (key,),
        ).fetchone()
    return dict(row) if row else None


def _should_send_changed_item(key: str, payload_hash: str, today: date, repeat_after_days: int = 0) -> bool:
    row = _notification_row(key)
    if row is None:
        return True
    last_sent = date.fromisoformat(row["last_sent_on"])
    if last_sent >= today:
        return False
    if row["payload_hash"] != payload_hash:
        return True
    return repeat_after_days > 0 and (today - last_sent).days >= repeat_after_days


def _record_notifications(items: list[tuple[str, str]], today: date) -> None:
    if not items:
        return
    with database.connect() as db:
        db.executemany(
            """INSERT INTO email_notification_log (notification_key, payload_hash, last_sent_on)
               VALUES (?, ?, ?)
               ON CONFLICT(notification_key) DO UPDATE SET
                   payload_hash = excluded.payload_hash,
                   last_sent_on = excluded.last_sent_on""",
            [(key, payload_hash, today.isoformat()) for key, payload_hash in items],
        )


def build_daily_digest(today: date, reminder_days: int = 3) -> tuple[str, list[tuple[str, str]]]:
    if not 1 <= reminder_days <= 6:
        raise ValueError("CASHFLOW_REMINDER_DAYS must be between 1 and 6.")
    with database.connect() as db:
        report = build_pay_period_forecast(db, today)
    due_items = []
    log_items: list[tuple[str, str]] = []
    cutoff = (today + timedelta(days=reminder_days)).isoformat()
    obligations = []
    for period in report["periods"]:
        obligations.extend(("bill", bill["bill_id"], bill) for bill in period["bills"] if bill["amount_cents"] > 0)
        obligations.extend(
            ("debt", event["debt_id"], {
                "due_date": event["date"], "name": event["debt_name"], "amount_cents": event["amount_cents"],
            })
            for event in period["debt_events"] if event["type"] == "payment" and not event["actual"]
        )
    for kind, item_id, item in sorted(obligations, key=lambda row: row[2]["due_date"]):
        if item["due_date"] <= cutoff:
            key = f"due:{kind}:{item_id}:{item['due_date']}"
            payload = f"{kind}|{item['name']}|{item['amount_cents']}|{item['due_date']}"
            digest = _hash(payload)
            if _should_send_changed_item(key, digest, today):
                due_items.append((kind, item))
                log_items.append((key, digest))

    alert_key = "shortfall:household"
    lowest_cash = report["lowest_projected_cash_cents"]
    projected_shortfall = max(0, -lowest_cash)
    bill_shortfalls = report["bill_shortfalls"] + report["debt_shortfalls"]
    buffer_gap = next((w for w in report["warnings"] if w["type"] == "buffer_shortfall"), None)
    alert = None
    if projected_shortfall or bill_shortfalls or buffer_gap:
        alert_payload = f"{projected_shortfall}|{bill_shortfalls}|{buffer_gap}"
        alert_hash = _hash(alert_payload)
        if _should_send_changed_item(alert_key, alert_hash, today, repeat_after_days=7):
            alert = alert_hash
            log_items.append((alert_key, alert_hash))
    else:
        with database.connect() as db:
            db.execute("DELETE FROM email_notification_log WHERE notification_key = ?", (alert_key,))

    if not due_items and alert is None:
        return "", []

    lines = [f"CashFlow Engine reminders for {today.isoformat()}", ""]
    if due_items:
        lines.append("Upcoming bills and debt payments:")
        for kind, item in due_items:
            label = "Bill" if kind == "bill" else "Planned debt payment"
            lines.append(f"- {label}: {item['name']} — {_money(item['amount_cents'])}, due {item['due_date']}")
        lines.append("")
    if alert is not None:
        lines.append("CASH-FLOW WARNING")
        if projected_shortfall:
            lines.append(f"Projected cash shortfall: {_money(projected_shortfall)}")
        if buffer_gap:
            lines.append(f"Buffer shortfall on {buffer_gap['start_date']}: {_money(buffer_gap['shortfall_cents'])}")
        for bill in bill_shortfalls:
            lines.append(f"- {bill['name']}, due {bill['due_date']}: {_money(bill['shortfall_cents'])} short")
        lines.append("")
    lines.append("Review the pay-period forecast in CashFlow Engine before making financial decisions.")
    return "\n".join(lines), log_items


def send_email(config: EmailConfig, subject: str, body: str) -> None:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = config.sender
    message["To"] = ", ".join(config.recipients)
    message.set_content(body)
    if config.port == 465:
        with smtplib.SMTP_SSL(
            config.host, config.port, context=ssl.create_default_context(), timeout=30
        ) as server:
            if config.username:
                server.login(config.username, config.password)
            server.send_message(message, to_addrs=list(config.recipients))
    else:
        with smtplib.SMTP(config.host, config.port, timeout=30) as server:
            server.ehlo()
            server.starttls(context=ssl.create_default_context())
            server.ehlo()
            if config.username:
                server.login(config.username, config.password)
            server.send_message(message, to_addrs=list(config.recipients))


def run_once(mode: str, today: date, config: EmailConfig | None, dry_run: bool = False) -> bool:
    if mode != "daily":
        raise ValueError("Only daily due-date and shortfall reminders are supported.")
    body, notifications = build_daily_digest(
        today, int(os.environ.get("CASHFLOW_REMINDER_DAYS", "3"))
    )
    if not notifications:
        print("No new reminders or shortfall alerts.")
        return False
    subject = f"CashFlow Engine reminders and alerts: {today.isoformat()}"

    if dry_run:
        print(f"Subject: {subject}\n\n{body}")
        return True
    if config is None:
        print("Email is not configured; no message sent.")
        return False
    send_email(config, subject, body)
    _record_notifications(notifications, today)
    print(f"Sent: {subject}")
    return True


def _recipients_for_household(household: dict, config: EmailConfig | None) -> tuple[str, ...]:
    """Never apply the legacy global recipient list to households beyond household 1."""
    if household.get("notification_email"):
        return (household["notification_email"],)
    if int(household["id"]) == 1 and config is not None:
        return config.recipients
    return ()


def _registered_households() -> list[dict]:
    auth.initialize_auth_database()
    with auth.auth_connect() as db:
        return [dict(row) for row in db.execute(
            "SELECT id, notification_email FROM households ORDER BY id"
        ).fetchall()]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("daily",), default="daily")
    parser.add_argument("--date", type=date.fromisoformat, help="Override the local date for testing")
    parser.add_argument("--dry-run", action="store_true", help="Print the message without sending or logging it")
    args = parser.parse_args()
    try:
        today = args.date or date.today()
        config = load_email_config()
        if config is None and not args.dry_run:
            print("Email is not configured; skipping notifications.")
            return 0

        households = _registered_households()
        if not households:
            # Compatibility for a pre-account database or an installation not yet registered.
            database.initialize_database()
            run_once(args.mode, today, config, dry_run=args.dry_run)
            return 0

        sent_or_previewed = 0
        for household in households:
            household_id = int(household["id"])
            # The environment recipient list is a legacy default for household 1 only.
            # Every additional household must explicitly set its own notification address.
            recipients = _recipients_for_household(household, config)
            if not args.dry_run and (config is None or not recipients):
                print(f"Skipping household {household_id}: no household-specific email recipient configured.")
                continue
            household_config = replace(config, recipients=tuple(recipients)) if config else None
            token = auth.set_current_household(household_id)
            try:
                database.initialize_database()
                if run_once(args.mode, today, household_config, dry_run=args.dry_run):
                    sent_or_previewed += 1
            finally:
                auth.reset_current_household(token)
        if sent_or_previewed == 0:
            print("No household notifications were sent or previewed.")
        return 0
    except (OSError, sqlite3.Error, ValueError, smtplib.SMTPException) as exc:
        print(f"Email notification run failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
