import argparse
import json
import os
import smtplib
import ssl
import time
import uuid
from collections import Counter, defaultdict
from email.message import EmailMessage
from pathlib import Path

import httpx
from pydantic import BaseModel, Field

from comparison_store import compare_pending, encode, initialize_comparisons, utc_now
from main import DEFAULT_DATABASE_PATH, database_connection
from merchantai_results import ensure_result_collection, sync_results
from merchantai_source import persist_differences


LEASE_SECONDS = 300


class Insights(BaseModel):
    summary: str = Field(min_length=1, max_length=4000)
    issues: list[str] = Field(max_length=30)
    recommendations: list[str] = Field(max_length=30)


def request_analysis(category, metrics):
    url = os.environ["COMPARISON_AI_URL"]
    token = os.getenv("COMPARISON_AI_TOKEN")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    response = httpx.post(
        url, headers=headers, json={"category": category, "metrics": metrics}, timeout=30,
    )
    response.raise_for_status()
    return Insights.model_validate(response.json()).model_dump()


def analyze_batch(connect, analyze):
    now = time.time()
    claim = str(uuid.uuid4())
    available = "(analysis_status = 'pending' OR (analysis_status = 'processing' AND claim_until <= ?))"
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        first = connection.execute(f"""
            SELECT user_id, category FROM comparison_results
            WHERE {available} ORDER BY id LIMIT 1
        """, (now,)).fetchone()
        if first is None:
            return 0
        rows = connection.execute(f"""
            SELECT id, field_name, comparison_status FROM comparison_results
            WHERE user_id = ? AND category = ? AND {available}
            ORDER BY id LIMIT 200
        """, (first["user_id"], first["category"], now)).fetchall()
        connection.executemany("""
            UPDATE comparison_results SET analysis_status = 'processing',
                claim_token = ?, claim_until = ? WHERE id = ?
        """, [(claim, now + LEASE_SECONDS, row["id"]) for row in rows])

    by_field = defaultdict(Counter)
    for row in rows:
        by_field[row["field_name"]][row["comparison_status"]] += 1
    metrics = {
        "total": len(rows),
        "by_status": dict(Counter(row["comparison_status"] for row in rows)),
        "by_field": {field: dict(counts) for field, counts in by_field.items()},
    }
    try:
        insights = analyze(first["category"], metrics)
        with connect() as connection:
            updated = connection.execute("""
                UPDATE comparison_results SET analysis_status = 'completed',
                    report_id = ?, claim_token = NULL, claim_until = NULL
                WHERE claim_token = ?
            """, (claim, claim))
            if updated.rowcount != len(rows):
                connection.rollback()
                return 0
            connection.execute("""
                INSERT INTO comparison_reports (id, user_id, category, metrics, insights, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (claim, first["user_id"], first["category"], encode(metrics), encode(insights), utc_now()))
    except Exception:
        with connect() as connection:
            connection.execute("""
                UPDATE comparison_results SET analysis_status = 'pending',
                    claim_token = NULL, claim_until = NULL WHERE claim_token = ?
            """, (claim,))
        raise
    return len(rows)


def send_report(report):
    metrics = json.loads(report["metrics"])
    insights = json.loads(report["insights"])
    message = EmailMessage()
    message["From"] = os.environ["COMPARISON_REPORT_FROM"]
    message["To"] = os.environ["COMPARISON_REPORT_TO"]
    message["Subject"] = "MerchantShield scraping comparison report"
    issues = "\n".join(f"- {issue}" for issue in insights["issues"])
    recommendations = "\n".join(f"- {item}" for item in insights["recommendations"])
    message.set_content(
        f"Report {report['id']}\nCategory: {report['category']}\n\n"
        f"{insights['summary']}\n\nMetrics\n{json.dumps(metrics, indent=2)}\n\n"
        f"Issues\n{issues}\n\nRecommendations\n{recommendations}"
    )
    with smtplib.SMTP_SSL(
        os.environ["COMPARISON_SMTP_HOST"], int(os.getenv("COMPARISON_SMTP_PORT", "465")),
        context=ssl.create_default_context(), timeout=30,
    ) as smtp:
        username = os.getenv("COMPARISON_SMTP_USER")
        if username:
            smtp.login(username, os.environ["COMPARISON_SMTP_PASSWORD"])
        refused = smtp.send_message(message)
        if refused:
            raise smtplib.SMTPRecipientsRefused(refused)


def deliver_report(connect, send):
    now = time.time()
    claim = str(uuid.uuid4())
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        report = connection.execute("""
            SELECT * FROM comparison_reports
            WHERE email_sent_at IS NULL AND (email_claim_until IS NULL OR email_claim_until <= ?)
            ORDER BY created_at, id LIMIT 1
        """, (now,)).fetchone()
        if report is None:
            return False
        connection.execute("""
            UPDATE comparison_reports SET email_claim = ?, email_claim_until = ? WHERE id = ?
        """, (claim, now + LEASE_SECONDS, report["id"]))
    try:
        send(report)
    except Exception:
        with connect() as connection:
            connection.execute("""
                UPDATE comparison_reports SET email_claim = NULL, email_claim_until = NULL
                WHERE email_claim = ?
            """, (claim,))
        raise
    with connect() as connection:
        connection.execute("""
            UPDATE comparison_reports SET email_sent_at = ?, email_claim = NULL, email_claim_until = NULL
            WHERE email_claim = ?
        """, (utc_now(), claim))
    return True


def main():
    parser = argparse.ArgumentParser(description="Run a MerchantShield scheduled job once.")
    parser.add_argument("job", choices=["compare", "analyze"])
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE_PATH)
    parser.add_argument(
        "--source", choices=["merchantai", "uploaded"], default="merchantai",
        help="Input source for the compare job.",
    )
    args = parser.parse_args()

    def connect():
        return database_connection(args.database)

    with connect() as connection:
        initialize_comparisons(connection)
    if args.job == "compare":
        if args.source == "uploaded":
            with connect() as connection:
                print(f"Compared {compare_pending(connection)} edits")
            return

        owner_email = os.getenv("MERCHANTAI_OWNER_EMAIL", "").strip().lower()
        if not owner_email:
            parser.error("Set MERCHANTAI_OWNER_EMAIL to the internal account that owns the comparison results.")
        with connect() as connection:
            users_exist = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'users'"
            ).fetchone()
            owner = connection.execute(
                "SELECT id FROM users WHERE email = ?", (owner_email,)
            ).fetchone() if users_exist else None
        if owner is None:
            parser.error("MERCHANTAI_OWNER_EMAIL must match an existing account in the API database.")

        from pymongo import MongoClient

        uri = os.getenv("MERCHANTAI_MONGO_URI", "mongodb://localhost:27017")
        with MongoClient(uri, serverSelectionTimeoutMS=5000) as mongo:
            database = mongo["merchantai"]
            collection = ensure_result_collection(database)
            synced = sync_results(connect, collection, owner["id"])
            totals = persist_differences(connect, database, owner["id"])
            totals["synced_results"] = synced + sync_results(connect, collection, owner["id"])
        print(json.dumps(totals))
        return

    total = 0
    try:
        for _ in range(10):
            count = analyze_batch(connect, request_analysis)
            if count == 0:
                break
            total += count
    finally:
        print(f"Analyzed {total} comparisons")
        if os.getenv("COMPARISON_REPORT_TO"):
            for _ in range(10):
                if not deliver_report(connect, send_report):
                    break


if __name__ == "__main__":
    main()
