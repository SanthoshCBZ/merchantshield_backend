"""SQLite storage for cases, snapshots and live comparison rows."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    web_url TEXT NOT NULL,
    tag TEXT NOT NULL,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    status TEXT NOT NULL,
    scored_at TEXT,
    first_api TEXT NOT NULL,
    final_report TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS comparisons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id TEXT NOT NULL,
    risk_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    web_url TEXT NOT NULL,
    tag TEXT NOT NULL,
    case_created_at TEXT NOT NULL,
    report_key TEXT NOT NULL,
    report_value TEXT NOT NULL,
    category TEXT NOT NULL,
    field_kind TEXT NOT NULL,
    raw_value TEXT NOT NULL,
    final_value TEXT NOT NULL,
    expected_value TEXT,
    changed TEXT NOT NULL,
    outcome TEXT NOT NULL,
    accurate INTEGER NOT NULL,
    UNIQUE(risk_id, report_key)
);
CREATE TABLE IF NOT EXISTS score_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    cases_compared INTEGER NOT NULL DEFAULT 0,
    pending_before INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_comparisons_client_key ON comparisons(client_id, report_key);
CREATE INDEX IF NOT EXISTS idx_comparisons_category ON comparisons(client_id, category);
CREATE INDEX IF NOT EXISTS idx_cases_status ON cases(client_id, status, scored_at);
CREATE TABLE IF NOT EXISTS scraper_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version INTEGER NOT NULL UNIQUE,
    status TEXT NOT NULL,
    rules TEXT NOT NULL,
    notes TEXT NOT NULL,
    created_at TEXT NOT NULL,
    deployed_at TEXT
);
CREATE TABLE IF NOT EXISTS crew_runs (
    id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    web_url TEXT NOT NULL,
    host TEXT NOT NULL,
    tag TEXT NOT NULL,
    status TEXT NOT NULL,
    scraper_version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    scraped_at TEXT,
    reported_at TEXT,
    shared_at TEXT,
    ops_reviewed_at TEXT,
    compared_at TEXT,
    closed_at TEXT,
    scrape_payload TEXT,
    first_report TEXT,
    ops_report TEXT,
    comparison TEXT,
    share_packet TEXT,
    ops_note TEXT
);
CREATE TABLE IF NOT EXISTS crew_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    actor TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS midnight_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    cases_compared INTEGER NOT NULL DEFAULT 0,
    insights_created INTEGER NOT NULL DEFAULT 0,
    notes TEXT
);
CREATE TABLE IF NOT EXISTS improvements (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    field_key TEXT NOT NULL,
    rule_key TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    evidence TEXT NOT NULL,
    status TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT,
    decision_note TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feature_requests (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    source TEXT NOT NULL,
    spec TEXT NOT NULL,
    status TEXT NOT NULL,
    proposed_by TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT,
    decision_note TEXT,
    developed_at TEXT,
    deployed_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_crew_runs_status ON crew_runs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_crew_events_run ON crew_events(run_id, id);
CREATE INDEX IF NOT EXISTS idx_improvements_status ON improvements(status, created_at);
CREATE INDEX IF NOT EXISTS idx_feature_requests_status ON feature_requests(status, created_at);
"""


@contextmanager
def connect(database_path: Path) -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row
    try:
        yield connection
        connection.commit()
    finally:
        connection.close()


def init_store(database_path: Path) -> None:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with connect(database_path) as connection:
        connection.executescript(SCHEMA)


def reset_store(database_path: Path) -> None:
    with connect(database_path) as connection:
        connection.executescript(
            """
            DELETE FROM comparisons;
            DELETE FROM cases;
            DELETE FROM clients;
            DELETE FROM score_runs;
            DELETE FROM crew_events;
            DELETE FROM crew_runs;
            DELETE FROM improvements;
            DELETE FROM feature_requests;
            DELETE FROM midnight_runs;
            DELETE FROM scraper_versions;
            """
        )


def dumps(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=True)


def loads(payload: str) -> dict:
    return json.loads(payload)
