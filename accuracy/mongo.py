"""Atlas showcase store for Acuris demo cases and crew history."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import dns.resolver
from pymongo import ASCENDING, MongoClient
from pymongo.collection import Collection
from pymongo.database import Database

from accuracy.catalog import CLIENTS, HDFC_CLIENT_ID
from accuracy.store import connect, loads

DEFAULT_DB = "acuris_ai"
SHOWCASE_STORIES = [
    {
        "id": "hdfc-legal-suffix",
        "title": "HDFC legal-name suffix miss",
        "clientId": HDFC_CLIENT_ID,
        "clientName": "HDFC",
        "webUrl": "https://luminosindia.com",
        "stage": "OPS review",
        "severity": "high",
        "summary": "The first report dropped Private Limited. OPS restores the footer legal name before delivery.",
        "talkingPoint": "Show identity accuracy and why the scraper must keep legal suffixes.",
    },
    {
        "id": "axis-city-miss",
        "title": "City missing on the first scrape",
        "clientId": "axis-bank",
        "clientName": "Axis Bank Limited",
        "webUrl": "https://freshbasket.co",
        "stage": "Midnight compare",
        "severity": "high",
        "summary": "City scrapped is empty on the first report. OPS fills Pune from the contact page.",
        "talkingPoint": "Midnight comparison turns the OPS city restore into a scraper rule proposal.",
    },
    {
        "id": "icici-privacy-path",
        "title": "Privacy policy lives on /privacy-policy",
        "clientId": "icici-bank",
        "clientName": "ICICI Bank",
        "webUrl": "https://advanbuy.in",
        "stage": "Approvals",
        "severity": "medium",
        "summary": "The scraper looked only for /privacy. OPS restored the live policy URL.",
        "talkingPoint": "A human must approve the privacy-path rule before deploy.",
    },
    {
        "id": "razorpay-clean",
        "title": "Clean Razorpay merchant",
        "clientId": "razorpay",
        "clientName": "Razorpay",
        "webUrl": "https://themefisher.com",
        "stage": "Delivered",
        "severity": "low",
        "summary": "Designed fields held. This is the clean-path demo case.",
        "talkingPoint": "Contrast a clean merchant with the HDFC correction cases.",
    },
    {
        "id": "payu-phone",
        "title": "Contact phone restored by OPS",
        "clientId": "payu",
        "clientName": "PayU",
        "webUrl": "https://silkroute.shop",
        "stage": "OPS review",
        "severity": "medium",
        "summary": "The first report left the phone empty. OPS copies the contact-page number.",
        "talkingPoint": "Show first report beside the OPS final, then wait for midnight.",
    },
    {
        "id": "feature-refund-timeline",
        "title": "Refund timeline feature waits for approval",
        "clientId": HDFC_CLIENT_ID,
        "clientName": "HDFC",
        "webUrl": "https://cedarhome.in",
        "stage": "Feature approval",
        "severity": "high",
        "summary": "The crew wants to read refund timing from the policy page. Development stays blocked until a person approves it.",
        "talkingPoint": "Open Approvals and show that feature development also needs a human.",
    },
]


def _configure_public_dns() -> None:
    resolver = dns.resolver.Resolver(configure=False)
    resolver.nameservers = ["8.8.8.8", "1.1.1.1"]
    resolver.lifetime = 12
    dns.resolver.default_resolver = resolver


def mongo_uri() -> str | None:
    value = (os.getenv("MONGO_URI") or "").strip()
    return value or None


def mongo_db_name() -> str:
    return (os.getenv("MONGO_DB") or DEFAULT_DB).strip() or DEFAULT_DB


def get_client() -> MongoClient | None:
    uri = mongo_uri()
    if not uri:
        return None
    _configure_public_dns()
    return MongoClient(uri, serverSelectionTimeoutMS=20000)


def get_database() -> Database | None:
    client = get_client()
    if client is None:
        return None
    return client[mongo_db_name()]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ensure_indexes(db: Database) -> None:
    db.clients.create_index("id", unique=True)
    db.cases.create_index("id", unique=True)
    db.cases.create_index([("client_id", ASCENDING), ("created_at", ASCENDING)])
    db.comparisons.create_index([("risk_id", ASCENDING), ("report_key", ASCENDING)], unique=True)
    db.crew_runs.create_index("id", unique=True)
    db.showcase_cases.create_index("id", unique=True)
    db.demo_users.create_index("email", unique=True)


def _replace(collection: Collection, key: str, docs: list[dict]) -> int:
    if not docs:
        collection.delete_many({})
        return 0
    collection.delete_many({})
    collection.insert_many(docs)
    return len(docs)


def _sqlite_rows(database_path: Path, sql: str) -> list[dict]:
    with connect(database_path) as connection:
        return [dict(row) for row in connection.execute(sql).fetchall()]


def seed_showcase(database_path: Path) -> dict[str, Any]:
    db = get_database()
    if db is None:
        return {"connected": False, "reason": "MONGO_URI is not set"}
    db.command("ping")
    _ensure_indexes(db)

    clients = [{"id": item["id"], "name": item["name"], "segment": item.get("segment")} for item in CLIENTS]
    cases = []
    for row in _sqlite_rows(database_path, "SELECT * FROM cases"):
        cases.append(
            {
                "id": row["id"],
                "client_id": row["client_id"],
                "case_id": row["case_id"],
                "web_url": row["web_url"],
                "tag": row["tag"],
                "created_at": row["created_at"],
                "completed_at": row["completed_at"],
                "status": row["status"],
                "scored_at": row["scored_at"],
                "first_api": loads(row["first_api"]),
                "final_report": loads(row["final_report"]),
                "source": "acuris-demo",
            }
        )
    comparisons = []
    for row in _sqlite_rows(database_path, "SELECT * FROM comparisons"):
        comparisons.append({key: row[key] for key in row.keys() if key != "id"})
    crew_runs = []
    for row in _sqlite_rows(database_path, "SELECT * FROM crew_runs"):
        payload = dict(row)
        for field in ("scrape_payload", "first_report", "ops_report", "comparison", "share_packet"):
            if payload.get(field):
                payload[field] = loads(payload[field])
        crew_runs.append(payload)
    improvements = _sqlite_rows(database_path, "SELECT * FROM improvements")
    for item in improvements:
        if item.get("evidence"):
            item["evidence"] = loads(item["evidence"])
    features = _sqlite_rows(database_path, "SELECT * FROM feature_requests")
    for item in features:
        if item.get("spec"):
            item["spec"] = loads(item["spec"])
    events = _sqlite_rows(database_path, "SELECT * FROM crew_events")
    versions = _sqlite_rows(database_path, "SELECT * FROM scraper_versions")
    for item in versions:
        if item.get("rules"):
            item["rules"] = loads(item["rules"])

    counts = {
        "clients": _replace(db.clients, "id", clients),
        "cases": _replace(db.cases, "id", cases),
        "comparisons": _replace(db.comparisons, "risk_id", comparisons),
        "crew_runs": _replace(db.crew_runs, "id", crew_runs),
        "crew_events": _replace(db.crew_events, "run_id", events),
        "improvements": _replace(db.improvements, "id", improvements),
        "feature_requests": _replace(db.feature_requests, "id", features),
        "scraper_versions": _replace(db.scraper_versions, "version", versions),
        "showcase_cases": _replace(db.showcase_cases, "id", SHOWCASE_STORIES),
        "demo_users": _replace(
            db.demo_users,
            "email",
            [
                {
                    "email": "lijo.john@chargebackzero.com",
                    "full_name": "Lijo John",
                    "role": "analyst",
                    "demo": True,
                }
            ],
        ),
    }
    db.meta.replace_one(
        {"_id": "showcase"},
        {
            "_id": "showcase",
            "product": "Acuris AI",
            "database": mongo_db_name(),
            "seededAt": _now(),
            "counts": counts,
            "note": "Dedicated Acuris demo database. Existing cluster databases were left unchanged.",
        },
        upsert=True,
    )
    return {"connected": True, "database": mongo_db_name(), "counts": counts, "seededAt": _now()}


def showcase_payload() -> dict[str, Any]:
    db = get_database()
    if db is None:
        return {"connected": False, "database": mongo_db_name(), "stories": [], "cases": [], "counts": {}}
    db.command("ping")
    meta = db.meta.find_one({"_id": "showcase"}) or {}
    stories = list(db.showcase_cases.find({}, {"_id": 0}))
    cases = list(
        db.cases.find(
            {},
            {
                "_id": 0,
                "id": 1,
                "client_id": 1,
                "case_id": 1,
                "web_url": 1,
                "tag": 1,
                "created_at": 1,
                "status": 1,
                "scored_at": 1,
            },
        )
        .sort("created_at", -1)
        .limit(40)
    )
    client_names = {item["id"]: item["name"] for item in db.clients.find({}, {"_id": 0, "id": 1, "name": 1})}
    for case in cases:
        case["clientName"] = client_names.get(case.get("client_id"), case.get("client_id"))
    return {
        "connected": True,
        "database": mongo_db_name(),
        "seededAt": meta.get("seededAt"),
        "counts": meta.get("counts") or {},
        "stories": stories,
        "cases": cases,
        "crewRuns": list(db.crew_runs.find({}, {"_id": 0, "scrape_payload": 0, "first_report": 0, "ops_report": 0, "comparison": 0})),
        "features": list(db.feature_requests.find({}, {"_id": 0})),
    }
