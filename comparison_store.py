import json
from datetime import datetime, timezone


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def initialize_comparisons(connection):
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS scraping_records (
            user_id TEXT NOT NULL,
            record_id TEXT NOT NULL,
            fields TEXT NOT NULL,
            PRIMARY KEY (user_id, record_id)
        );
        CREATE TABLE IF NOT EXISTS operations_edits (
            id INTEGER PRIMARY KEY,
            user_id TEXT NOT NULL,
            edit_id TEXT NOT NULL,
            record_id TEXT NOT NULL,
            field_name TEXT NOT NULL,
            category TEXT NOT NULL,
            edited_value TEXT NOT NULL,
            UNIQUE (user_id, edit_id)
        );
        CREATE TABLE IF NOT EXISTS comparison_results (
            id INTEGER PRIMARY KEY,
            edit_row_id INTEGER NOT NULL UNIQUE,
            user_id TEXT NOT NULL,
            record_id TEXT NOT NULL,
            field_name TEXT NOT NULL,
            category TEXT NOT NULL,
            scraped_value TEXT,
            edited_value TEXT NOT NULL,
            comparison_status TEXT NOT NULL,
            compared_at TEXT NOT NULL,
            analysis_status TEXT NOT NULL,
            claim_token TEXT,
            claim_until REAL,
            report_id TEXT
        );
        CREATE INDEX IF NOT EXISTS comparisons_by_user
            ON comparison_results (user_id, compared_at, id);
        CREATE INDEX IF NOT EXISTS comparisons_by_analysis
            ON comparison_results (analysis_status, id);
        CREATE TABLE IF NOT EXISTS comparison_reports (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            category TEXT NOT NULL,
            metrics TEXT NOT NULL,
            insights TEXT NOT NULL,
            created_at TEXT NOT NULL,
            email_sent_at TEXT,
            email_claim TEXT,
            email_claim_until REAL
        );
        CREATE INDEX IF NOT EXISTS reports_by_user
            ON comparison_reports (user_id, created_at);
        CREATE TABLE IF NOT EXISTS merchantai_result_queue (
            comparison_id INTEGER PRIMARY KEY
        );
        CREATE TABLE IF NOT EXISTS merchantai_result_seed (
            user_id TEXT PRIMARY KEY
        );
        CREATE TABLE IF NOT EXISTS merchantai_edit_context (
            edit_row_id INTEGER PRIMARY KEY,
            tag_id TEXT NOT NULL,
            tag_name TEXT NOT NULL,
            risk_id TEXT NOT NULL,
            website TEXT,
            scraped_present INTEGER NOT NULL,
            edited_present INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS merchantai_edit_context_tag
            ON merchantai_edit_context (tag_id, risk_id);
        CREATE TRIGGER IF NOT EXISTS queue_merchantai_context_insert
        AFTER INSERT ON merchantai_edit_context
        BEGIN
            INSERT OR IGNORE INTO merchantai_result_queue
            SELECT id FROM comparison_results WHERE edit_row_id = NEW.edit_row_id;
        END;
        CREATE TRIGGER IF NOT EXISTS queue_merchantai_context_update
        AFTER UPDATE ON merchantai_edit_context
        BEGIN
            INSERT OR IGNORE INTO merchantai_result_queue
            SELECT id FROM comparison_results WHERE edit_row_id = NEW.edit_row_id;
        END;
        CREATE TRIGGER IF NOT EXISTS queue_merchantai_result_insert
        AFTER INSERT ON comparison_results
        WHEN EXISTS (
            SELECT 1 FROM operations_edits WHERE id = NEW.edit_row_id AND edit_id LIKE 'mongo:%'
        )
        BEGIN
            INSERT OR IGNORE INTO merchantai_result_queue VALUES (NEW.id);
        END;
        CREATE TRIGGER IF NOT EXISTS queue_merchantai_result_update
        AFTER UPDATE OF analysis_status, report_id ON comparison_results
        WHEN EXISTS (
            SELECT 1 FROM operations_edits WHERE id = NEW.edit_row_id AND edit_id LIKE 'mongo:%'
        )
        BEGIN
            INSERT OR IGNORE INTO merchantai_result_queue VALUES (NEW.id);
        END;
    """)


def compare_pending(connection):
    connection.execute("BEGIN IMMEDIATE")
    rows = connection.execute("""
        SELECT e.*, s.fields FROM operations_edits e
        JOIN scraping_records s USING (user_id, record_id)
        WHERE NOT EXISTS (
            SELECT 1 FROM comparison_results c WHERE c.edit_row_id = e.id
        )
        ORDER BY e.id LIMIT 1000
    """).fetchall()

    compared_at = utc_now()
    for row in rows:
        fields = json.loads(row["fields"])
        field = row["field_name"]
        scraped = encode(fields[field]) if field in fields else None
        if scraped is None:
            comparison_status = "missing_scraped_field"
        elif scraped == row["edited_value"]:
            comparison_status = "unchanged"
        else:
            comparison_status = "changed"
        connection.execute("""
            INSERT INTO comparison_results (
                edit_row_id, user_id, record_id, field_name, category, scraped_value,
                edited_value, comparison_status, compared_at, analysis_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')
        """, (
            row["id"], row["user_id"], row["record_id"], field, row["category"],
            scraped, row["edited_value"], comparison_status, compared_at,
        ))
    return len(rows)
