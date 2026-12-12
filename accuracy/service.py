"""On-demand scoring and analysis queries. No cron."""

from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta, timezone
from pathlib import Path

from accuracy.catalog import (
    CATEGORIES,
    CATEGORY_BY_ID,
    CLIENTS,
    FIELD_BY_KEY,
    FIELDS,
    KIND_LABELS,
)
from accuracy.compare import compare_field, hint_for, pct
from accuracy.insights import build_insights
from accuracy.store import connect, loads

TZ = timezone(timedelta(hours=5, minutes=30))
DEMO_TODAY = datetime(2026, 12, 12, tzinfo=timezone.utc).date().isoformat()
DEFAULT_DAYS = 15


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value)


def _score_cases(connection, pending_rows, started: datetime) -> int:
    compared = 0
    for case in pending_rows:
        first = loads(case["first_api"])
        final = loads(case["final_report"])
        as_of = _parse(case["completed_at"]) or _parse(case["created_at"]) or started
        for field in FIELDS:
            result = compare_field(field["key"], first, final, as_of)
            connection.execute(
                """
                INSERT INTO comparisons (
                    client_id, risk_id, case_id, web_url, tag, case_created_at,
                    report_key, report_value, category, field_kind, raw_value,
                    final_value, expected_value, changed, outcome, accurate
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(risk_id, report_key) DO UPDATE SET
                    raw_value = excluded.raw_value,
                    final_value = excluded.final_value,
                    expected_value = excluded.expected_value,
                    changed = excluded.changed,
                    outcome = excluded.outcome,
                    accurate = excluded.accurate
                """,
                (
                    case["client_id"],
                    case["id"],
                    case["case_id"],
                    case["web_url"],
                    case["tag"],
                    case["created_at"],
                    result["reportKey"],
                    result["reportValue"],
                    result["category"],
                    result["fieldKind"],
                    result["rawValue"],
                    result["finalValue"],
                    result["expectedValue"],
                    result["changed"],
                    result["outcome"],
                    1 if result["accurate"] else 0,
                ),
            )
        connection.execute(
            "UPDATE cases SET scored_at = ? WHERE id = ?",
            (started.isoformat(), case["id"]),
        )
        compared += 1
    return compared


def score_pending_cases(database_path: Path, client_id: str | None = None) -> dict:
    started = _now()
    with connect(database_path) as connection:
        clauses = ["status = 'COMPLETED'", "scored_at IS NULL"]
        params: list = []
        if client_id:
            clauses.append("client_id = ?")
            params.append(client_id)
        pending_rows = connection.execute(
            f"SELECT * FROM cases WHERE {' AND '.join(clauses)} ORDER BY created_at",
            params,
        ).fetchall()
        run_id = connection.execute(
            """
            INSERT INTO score_runs (status, started_at, pending_before)
            VALUES ('RUNNING', ?, ?)
            """,
            (started.isoformat(), len(pending_rows)),
        ).lastrowid
        compared = _score_cases(connection, pending_rows, started)
        connection.execute(
            """
            UPDATE score_runs
            SET status = 'COMPLETED', finished_at = ?, cases_compared = ?
            WHERE id = ?
            """,
            (_now().isoformat(), compared, run_id),
        )
    return get_window(database_path, client_id)


def score_historical_on_boot(database_path: Path) -> None:
    """Score already-completed historical cases at startup. Today's completions wait for Score now."""
    with connect(database_path) as connection:
        pending_rows = connection.execute(
            """
            SELECT * FROM cases
            WHERE status = 'COMPLETED'
              AND scored_at IS NULL
              AND substr(created_at, 1, 10) < ?
            ORDER BY created_at
            """,
            (DEMO_TODAY,),
        ).fetchall()
        if not pending_rows:
            return
        started = _now()
        run_id = connection.execute(
            """
            INSERT INTO score_runs (status, started_at, pending_before)
            VALUES ('RUNNING', ?, ?)
            """,
            (started.isoformat(), len(pending_rows)),
        ).lastrowid
        compared = _score_cases(connection, pending_rows, started)
        connection.execute(
            """
            UPDATE score_runs
            SET status = 'COMPLETED', finished_at = ?, cases_compared = ?
            WHERE id = ?
            """,
            (_now().isoformat(), compared, run_id),
        )


def get_window(database_path: Path, client_id: str | None = None) -> dict:
    with connect(database_path) as connection:
        last_run = connection.execute(
            "SELECT * FROM score_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        clauses = ["status = 'COMPLETED'", "scored_at IS NULL"]
        params: list = []
        if client_id:
            clauses.append("client_id = ?")
            params.append(client_id)
        pending = connection.execute(
            f"SELECT COUNT(*) AS n FROM cases WHERE {' AND '.join(clauses)}",
            params,
        ).fetchone()["n"]
        compared = connection.execute(
            "SELECT COUNT(DISTINCT risk_id) AS n FROM comparisons"
            + (" WHERE client_id = ?" if client_id else ""),
            [client_id] if client_id else [],
        ).fetchone()["n"]
    last = None
    if last_run:
        last = {
            "status": last_run["status"],
            "startedAt": last_run["started_at"],
            "finishedAt": last_run["finished_at"],
            "casesCompared": last_run["cases_compared"],
        }
    return {
        "pending": pending,
        "comparedCases": compared,
        "lastRun": last,
        "mode": "on-demand",
        "note": "Completed cases are scored when you ask. No nightly cron.",
    }


def analysis_window(query: dict | None = None) -> dict:
    query = query or {}
    days = min(31, max(1, int(query.get("days") or DEFAULT_DAYS)))
    end = datetime.fromisoformat(DEMO_TODAY).date()
    start = end - timedelta(days=days - 1)
    date_from = query.get("dateFrom") or start.isoformat()
    date_to = query.get("dateTo") or end.isoformat()
    return {
        "days": days,
        "dateFrom": date_from,
        "dateTo": date_to,
        "from": date_from,
        "to": date_to,
    }


def with_window(query: dict | None = None) -> dict:
    query = dict(query or {})
    window = analysis_window(query)
    query["days"] = window["days"]
    query["dateFrom"] = window["dateFrom"]
    query["dateTo"] = window["dateTo"]
    return query


def _match_sql(query: dict) -> tuple[str, list]:
    query = with_window(query)
    clauses = ["1 = 1"]
    params: list = []
    if query.get("clientId"):
        clauses.append("client_id = ?")
        params.append(query["clientId"])
    if query.get("category"):
        clauses.append("category = ?")
        params.append(query["category"])
    if query.get("reportKey"):
        clauses.append("report_key = ?")
        params.append(query["reportKey"])
    if query.get("fieldKind"):
        kind = query["fieldKind"]
        if kind == "api":
            clauses.append("field_kind IN ('api', 'api-auto-approved')")
        elif kind == "scored":
            clauses.append("field_kind IN ('api', 'api-auto-approved', 'derived')")
        else:
            clauses.append("field_kind = ?")
            params.append(kind)
    if query.get("changed") in {"YES", "NO"}:
        clauses.append("changed = ?")
        params.append(query["changed"])
    if query.get("outcome"):
        clauses.append("outcome = ?")
        params.append(query["outcome"])
    if query.get("issuesOnly") in {"1", "true", True}:
        clauses.append("accurate = 0")
    if query.get("tag"):
        clauses.append("tag LIKE ?")
        params.append(f"%{query['tag']}%")
    if query.get("q"):
        clauses.append("(case_id LIKE ? OR web_url LIKE ? OR raw_value LIKE ? OR final_value LIKE ?)")
        like = f"%{query['q']}%"
        params.extend([like, like, like, like])
    if query.get("dateFrom"):
        clauses.append("substr(case_created_at, 1, 10) >= ?")
        params.append(query["dateFrom"])
    if query.get("dateTo"):
        clauses.append("substr(case_created_at, 1, 10) <= ?")
        params.append(query["dateTo"])
    return " AND ".join(clauses), params


def _field_stats(rows: list) -> list[dict]:
    grouped: dict[str, dict] = {}
    for row in rows:
        key = row["report_key"]
        bucket = grouped.setdefault(
            key,
            {
                "reportKey": key,
                "reportValue": row["report_value"],
                "category": row["category"],
                "fieldKind": row["field_kind"],
                "position": FIELD_BY_KEY.get(key, {}).get("position", 0),
                "compared": 0,
                "accurate": 0,
                "changedYes": 0,
                "match": 0,
                "error": 0,
                "miss": 0,
                "formulaOk": 0,
                "formulaFail": 0,
            },
        )
        bucket["compared"] += 1
        bucket["accurate"] += row["accurate"]
        if row["changed"] == "YES":
            bucket["changedYes"] += 1
        outcome = row["outcome"]
        if outcome == "match":
            bucket["match"] += 1
        elif outcome == "error":
            bucket["error"] += 1
        elif outcome == "miss":
            bucket["miss"] += 1
        elif outcome == "formula_ok":
            bucket["formulaOk"] += 1
        elif outcome == "formula_fail":
            bucket["formulaFail"] += 1
    stats = []
    for bucket in grouped.values():
        bucket["issues"] = bucket["compared"] - bucket["accurate"]
        bucket["accuracyPct"] = pct(bucket["accurate"], bucket["compared"])
        bucket["changePct"] = pct(bucket["changedYes"], bucket["compared"])
        bucket["kindLabel"] = KIND_LABELS.get(bucket["fieldKind"], bucket["fieldKind"])
        bucket["categoryLabel"] = CATEGORY_BY_ID.get(bucket["category"], {}).get("label", bucket["category"])
        stats.append(bucket)
    stats.sort(key=lambda item: (item["accuracyPct"], -item["issues"], item["position"]))
    return stats


def get_overview(database_path: Path, query: dict) -> dict:
    query = with_window(query)
    where, params = _match_sql(query)
    case_clauses = ["1 = 1"]
    case_params: list = []
    if query.get("clientId"):
        case_clauses.append("client_id = ?")
        case_params.append(query["clientId"])
    if query.get("dateFrom"):
        case_clauses.append("substr(created_at, 1, 10) >= ?")
        case_params.append(query["dateFrom"])
    if query.get("dateTo"):
        case_clauses.append("substr(created_at, 1, 10) <= ?")
        case_params.append(query["dateTo"])
    with connect(database_path) as connection:
        rows = connection.execute(f"SELECT * FROM comparisons WHERE {where}", params).fetchall()
        case_count = connection.execute(
            f"SELECT COUNT(*) AS n FROM cases WHERE {' AND '.join(case_clauses)}",
            case_params,
        ).fetchone()["n"]
    compared = len(rows)
    accurate = sum(row["accurate"] for row in rows)
    api_rows = [row for row in rows if row["field_kind"] in {"api", "api-auto-approved"}]
    api_accurate = sum(row["accurate"] for row in api_rows)
    overview = {
        "compared": compared,
        "cases": case_count,
        "accurate": accurate,
        "issues": compared - accurate,
        "accuracyPct": pct(accurate, compared),
        "apiAccuracyPct": pct(api_accurate, len(api_rows)),
        "changedYes": sum(1 for row in rows if row["changed"] == "YES"),
        "match": sum(1 for row in rows if row["outcome"] == "match"),
        "error": sum(1 for row in rows if row["outcome"] == "error"),
        "miss": sum(1 for row in rows if row["outcome"] == "miss"),
        "formulaOk": sum(1 for row in rows if row["outcome"] == "formula_ok"),
        "formulaFail": sum(1 for row in rows if row["outcome"] == "formula_fail"),
        "designedFields": len(FIELDS),
        "categories": len(CATEGORIES),
    }
    window = get_window(database_path, query.get("clientId"))
    overview["pending"] = window["pending"]
    overview["lastRun"] = window["lastRun"]
    overview["window"] = analysis_window(query)
    return overview


def _kind_matches(field_kind: str, query_kind: str | None) -> bool:
    if not query_kind:
        return True
    if query_kind == "api":
        return field_kind in {"api", "api-auto-approved"}
    if query_kind == "scored":
        return field_kind in {"api", "api-auto-approved", "derived"}
    return field_kind == query_kind


def get_categories(database_path: Path, query: dict) -> list[dict]:
    where, params = _match_sql({**query, "category": None})
    with connect(database_path) as connection:
        rows = connection.execute(f"SELECT * FROM comparisons WHERE {where}", params).fetchall()
    by_id: dict[str, list] = {category["id"]: [] for category in CATEGORIES}
    for row in rows:
        by_id.setdefault(row["category"], []).append(row)
    result = []
    kind = query.get("fieldKind")
    for category in CATEGORIES:
        group = by_id.get(category["id"], [])
        compared = len(group)
        accurate = sum(row["accurate"] for row in group)
        field_keys = {
            field["key"]
            for field in FIELDS
            if field["category"] == category["id"] and _kind_matches(field["kind"], kind)
        }
        result.append(
            {
                **category,
                "fields": len(field_keys),
                "compared": compared,
                "accurate": accurate,
                "issues": compared - accurate,
                "accuracyPct": pct(accurate, compared),
                "error": sum(1 for row in group if row["outcome"] == "error"),
                "miss": sum(1 for row in group if row["outcome"] == "miss"),
                "formulaFail": sum(1 for row in group if row["outcome"] == "formula_fail"),
            }
        )
    result.sort(key=lambda item: (item["compared"] == 0, item["accuracyPct"], -item["issues"]))
    return result


def get_fields(database_path: Path, query: dict) -> list[dict]:
    where, params = _match_sql({k: v for k, v in query.items() if k != "issuesOnly"})
    with connect(database_path) as connection:
        rows = connection.execute(f"SELECT * FROM comparisons WHERE {where}", params).fetchall()
    stats = _field_stats(rows)
    needle = (query.get("find") or "").strip().lower()
    if needle:
        stats = [
            row
            for row in stats
            if needle in row["reportValue"].lower() or needle in row["reportKey"].lower()
        ]
    if query.get("issuesOnly") in {"1", "true", True}:
        stats = [row for row in stats if row["issues"] > 0]
    return stats


def _daily_bucket(group: list) -> dict:
    compared = len(group)
    accurate = sum(row["accurate"] for row in group)
    edited = sum(1 for row in group if row["changed"] == "YES")
    not_needed = sum(1 for row in group if row["changed"] != "YES")
    return {
        "compared": compared,
        "accurate": accurate,
        "changedYes": edited,
        "fieldsEdited": edited,
        "fieldsNotNeeded": not_needed,
        "issues": compared - accurate,
        "match": sum(1 for row in group if row["outcome"] == "match"),
        "miss": sum(1 for row in group if row["outcome"] == "miss"),
        "error": sum(1 for row in group if row["outcome"] == "error"),
        "formulaOk": sum(1 for row in group if row["outcome"] == "formula_ok"),
        "formulaFail": sum(1 for row in group if row["outcome"] == "formula_fail"),
        "comparedCases": len({row["risk_id"] for row in group}),
        "fields": len({row["report_key"] for row in group}),
        "fieldsEditedKeys": len({row["report_key"] for row in group if row["changed"] == "YES"}),
        "accuracyPct": pct(accurate, compared),
        "changePct": pct(compared - accurate, compared),
        "editPct": pct(edited, compared),
    }


def get_daily(database_path: Path, query: dict) -> dict:
    query = with_window(query)
    days = query["days"]
    start = datetime.fromisoformat(query["dateFrom"]).date()
    end = datetime.fromisoformat(query["dateTo"]).date()
    filtered = {k: v for k, v in query.items() if k not in {"outcome", "changed", "q", "issuesOnly"}}
    where, params = _match_sql(filtered)
    case_clauses = ["1 = 1"]
    case_params: list = []
    if query.get("clientId"):
        case_clauses.append("client_id = ?")
        case_params.append(query["clientId"])
    if query.get("dateFrom"):
        case_clauses.append("substr(created_at, 1, 10) >= ?")
        case_params.append(query["dateFrom"])
    if query.get("dateTo"):
        case_clauses.append("substr(created_at, 1, 10) <= ?")
        case_params.append(query["dateTo"])
    with connect(database_path) as connection:
        rows = connection.execute(f"SELECT * FROM comparisons WHERE {where}", params).fetchall()
        case_rows = connection.execute(
            f"SELECT id, created_at, scored_at FROM cases WHERE {' AND '.join(case_clauses)}",
            case_params,
        ).fetchall()
    by_day: dict[str, list] = {}
    for row in rows:
        by_day.setdefault(row["case_created_at"][:10], []).append(row)
    cases_by_day: dict[str, list] = {}
    for row in case_rows:
        cases_by_day.setdefault(row["created_at"][:10], []).append(row)
    series = []
    cursor = start
    while cursor <= end:
        key = cursor.isoformat()
        group = by_day.get(key, [])
        day_cases = cases_by_day.get(key, [])
        stats = _daily_bucket(group)
        series.append(
            {
                "date": key,
                "label": cursor.strftime("%d %b"),
                "weekday": cursor.strftime("%a"),
                "cases": len(day_cases),
                "scoredCases": sum(1 for row in day_cases if row["scored_at"]),
                "designedFields": 1 if query.get("reportKey") else len(FIELDS),
                **stats,
            }
        )
        cursor += timedelta(days=1)
    compared = sum(day["compared"] for day in series)
    accurate = sum(day["accurate"] for day in series)
    edited = sum(day["fieldsEdited"] for day in series)
    return {
        "days": days,
        "from": start.isoformat(),
        "to": end.isoformat(),
        "cases": sum(day["cases"] for day in series),
        "compared": compared,
        "accurate": accurate,
        "issues": compared - accurate,
        "fieldsEdited": edited,
        "fieldsNotNeeded": sum(day["fieldsNotNeeded"] for day in series),
        "designedFields": 1 if query.get("reportKey") else len(FIELDS),
        "miss": sum(day["miss"] for day in series),
        "error": sum(day["error"] for day in series),
        "formulaFail": sum(day["formulaFail"] for day in series),
        "match": sum(day["match"] for day in series),
        "accuracyPct": pct(accurate, compared),
        "changePct": pct(compared - accurate, compared),
        "editPct": pct(edited, compared),
        "series": series,
    }


def get_field_detail(database_path: Path, report_key: str, query: dict) -> dict:
    field = FIELD_BY_KEY.get(report_key)
    if not field:
        return {}
    stats = get_fields(database_path, {**query, "reportKey": report_key, "issuesOnly": None})
    summary = stats[0] if stats else {
        "reportKey": report_key,
        "reportValue": field["label"],
        "category": field["category"],
        "fieldKind": field["kind"],
        "compared": 0,
        "accuracyPct": 0,
        "issues": 0,
        "error": 0,
        "miss": 0,
        "formulaFail": 0,
        "formulaOk": 0,
        "match": 0,
        "changePct": 0,
    }
    daily = get_daily(database_path, {**query, "reportKey": report_key, "days": 15})
    if summary.get("miss", 0) and summary.get("miss", 0) >= summary.get("error", 0):
        insight_outcome = "miss"
    elif summary.get("formulaFail", 0):
        insight_outcome = "formula_fail"
    elif summary.get("issues", 0):
        insight_outcome = "error"
    else:
        insight_outcome = "match"
    return {
        "field": {
            **field,
            "kindLabel": KIND_LABELS.get(field["kind"], field["kind"]),
            "categoryLabel": CATEGORY_BY_ID[field["category"]]["label"],
        },
        "summary": summary,
        "daily": daily,
        "insight": hint_for(insight_outcome, field["kind"]),
    }


def list_rows(database_path: Path, query: dict) -> dict:
    page = max(1, int(query.get("page") or 1))
    limit = min(100, max(1, int(query.get("limit") or 25)))
    where, params = _match_sql(query)
    with connect(database_path) as connection:
        total = connection.execute(
            f"SELECT COUNT(*) AS n FROM comparisons WHERE {where}", params
        ).fetchone()["n"]
        rows = connection.execute(
            f"""
            SELECT * FROM comparisons
            WHERE {where}
            ORDER BY accurate ASC, changed DESC, case_created_at DESC
            LIMIT ? OFFSET ?
            """,
            [*params, limit, (page - 1) * limit],
        ).fetchall()
    payload = []
    for row in rows:
        payload.append(
            {
                "riskId": row["risk_id"],
                "caseId": row["case_id"],
                "webUrl": row["web_url"],
                "tag": row["tag"],
                "caseCreatedAt": row["case_created_at"],
                "reportKey": row["report_key"],
                "reportValue": row["report_value"],
                "category": row["category"],
                "fieldKind": row["field_kind"],
                "rawValue": row["raw_value"],
                "finalValue": row["final_value"],
                "expectedValue": row["expected_value"],
                "changed": row["changed"],
                "outcome": row["outcome"],
                "accurate": bool(row["accurate"]),
                "hint": hint_for(row["outcome"], row["field_kind"]),
            }
        )
    return {"rows": payload, "total": total, "page": page, "limit": limit}


def get_insights(database_path: Path, query: dict) -> dict:
    overview = get_overview(database_path, query)
    categories = get_categories(database_path, query)
    fields = get_fields(database_path, query)
    return {"insights": build_insights(overview, categories, fields), "overview": overview}


def export_csv(database_path: Path, query: dict) -> str:
    listing = list_rows(database_path, {**query, "page": 1, "limit": 100})
    # Export all matching rows, not just one page.
    where, params = _match_sql(query)
    with connect(database_path) as connection:
        rows = connection.execute(
            f"""
            SELECT * FROM comparisons
            WHERE {where}
            ORDER BY accurate ASC, case_created_at DESC
            """,
            params,
        ).fetchall()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        ["Case", "URL", "Tag", "Created", "Field", "Category", "First API", "Final", "Changed", "Outcome"]
    )
    for row in rows:
        writer.writerow(
            [
                row["case_id"],
                row["web_url"],
                row["tag"],
                row["case_created_at"],
                row["report_value"],
                row["category"],
                row["raw_value"],
                row["final_value"],
                row["changed"],
                row["outcome"],
            ]
        )
    _ = listing
    return buffer.getvalue()


def list_clients(database_path: Path | None = None) -> list[dict]:
    if database_path is None:
        return CLIENTS
    catalog = {client["id"]: client for client in CLIENTS}
    with connect(database_path) as connection:
        rows = connection.execute(
            """
            SELECT
                c.client_id AS id,
                COUNT(DISTINCT c.risk_id) AS cases,
                COUNT(*) AS compared,
                SUM(c.accurate) AS accurate,
                SUM(CASE WHEN c.accurate = 0 THEN 1 ELSE 0 END) AS issues,
                SUM(CASE WHEN c.outcome = 'miss' THEN 1 ELSE 0 END) AS miss,
                SUM(CASE WHEN c.outcome = 'error' THEN 1 ELSE 0 END) AS error,
                SUM(CASE WHEN c.outcome = 'formula_fail' THEN 1 ELSE 0 END) AS formulaFail
            FROM comparisons c
            GROUP BY c.client_id
            """
        ).fetchall()
        pending_rows = connection.execute(
            """
            SELECT client_id, COUNT(*) AS n
            FROM cases
            WHERE status = 'COMPLETED' AND scored_at IS NULL
            GROUP BY client_id
            """
        ).fetchall()
    stats = {row["id"]: row for row in rows}
    pending = {row["client_id"]: row["n"] for row in pending_rows}
    result = []
    for client in CLIENTS:
        row = stats.get(client["id"])
        compared = int(row["compared"]) if row else 0
        accurate = int(row["accurate"] or 0) if row else 0
        result.append(
            {
                **client,
                "cases": int(row["cases"]) if row else 0,
                "compared": compared,
                "accurate": accurate,
                "issues": int(row["issues"] or 0) if row else 0,
                "miss": int(row["miss"] or 0) if row else 0,
                "error": int(row["error"] or 0) if row else 0,
                "formulaFail": int(row["formulaFail"] or 0) if row else 0,
                "accuracyPct": pct(accurate, compared),
                "pending": int(pending.get(client["id"], 0)),
            }
        )
    result.sort(key=lambda item: (item["accuracyPct"] if item["compared"] else 999, item["name"]))
    _ = catalog
    return result


def get_client_detail(database_path: Path, client_id: str) -> dict:
    client = next((item for item in list_clients(database_path) if item["id"] == client_id), None)
    if not client:
        return {}
    query = with_window({"clientId": client_id})
    return {
        "client": client,
        "overview": get_overview(database_path, query),
        "categories": get_categories(database_path, query),
        "fields": get_fields(database_path, {**query, "issuesOnly": "1"}),
        "insights": get_insights(database_path, query)["insights"],
        "trends": get_daily(database_path, query),
        "cases": list_cases(database_path, query),
    }


def list_cases(database_path: Path, query: dict) -> dict:
    query = with_window(query)
    clauses = ["1 = 1"]
    params: list = []
    if query.get("clientId"):
        clauses.append("client_id = ?")
        params.append(query["clientId"])
    if query.get("q"):
        clauses.append("(case_id LIKE ? OR web_url LIKE ? OR tag LIKE ?)")
        like = f"%{query['q']}%"
        params.extend([like, like, like])
    if query.get("dateFrom"):
        clauses.append("substr(created_at, 1, 10) >= ?")
        params.append(query["dateFrom"])
    if query.get("dateTo"):
        clauses.append("substr(created_at, 1, 10) <= ?")
        params.append(query["dateTo"])
    page = max(1, int(query.get("page") or 1))
    limit = min(1000, max(1, int(query.get("limit") or 25)))
    where = " AND ".join(clauses)
    with connect(database_path) as connection:
        total = connection.execute(f"SELECT COUNT(*) AS n FROM cases WHERE {where}", params).fetchone()["n"]
        rows = connection.execute(
            f"""
            SELECT id, client_id, case_id, web_url, tag, created_at, completed_at, status, scored_at
            FROM cases
            WHERE {where}
            ORDER BY CASE WHEN scored_at IS NULL THEN 1 ELSE 0 END, created_at DESC
            LIMIT ? OFFSET ?
            """,
            [*params, limit, (page - 1) * limit],
        ).fetchall()
        issue_counts = {
            row["risk_id"]: row
            for row in connection.execute(
                """
                SELECT risk_id,
                       COUNT(*) AS compared,
                       SUM(CASE WHEN accurate = 0 THEN 1 ELSE 0 END) AS issues
                FROM comparisons
                GROUP BY risk_id
                """
            ).fetchall()
        }
    names = {client["id"]: client["name"] for client in CLIENTS}
    payload = []
    for row in rows:
        stats = issue_counts.get(row["id"])
        compared = int(stats["compared"]) if stats else 0
        issues = int(stats["issues"] or 0) if stats else 0
        payload.append(
            {
                "riskId": row["id"],
                "clientId": row["client_id"],
                "clientName": names.get(row["client_id"], row["client_id"]),
                "caseId": row["case_id"],
                "webUrl": row["web_url"],
                "tag": row["tag"],
                "createdAt": row["created_at"],
                "completedAt": row["completed_at"],
                "status": row["status"],
                "scored": bool(row["scored_at"]),
                "compared": compared,
                "issues": issues,
                "accuracyPct": pct(compared - issues, compared),
            }
        )
    return {"rows": payload, "total": total, "page": page, "limit": limit}


def get_case_detail(database_path: Path, risk_id: str) -> dict:
    with connect(database_path) as connection:
        case = connection.execute("SELECT * FROM cases WHERE id = ?", (risk_id,)).fetchone()
        rows = connection.execute(
            """
            SELECT * FROM comparisons
            WHERE risk_id = ?
            ORDER BY accurate ASC, category, report_value
            """,
            (risk_id,),
        ).fetchall()
    if not case:
        return {}
    names = {client["id"]: client["name"] for client in CLIENTS}
    comparisons = []
    for row in rows:
        comparisons.append(
            {
                "reportKey": row["report_key"],
                "reportValue": row["report_value"],
                "category": row["category"],
                "categoryLabel": CATEGORY_BY_ID.get(row["category"], {}).get("label", row["category"]),
                "fieldKind": row["field_kind"],
                "rawValue": row["raw_value"],
                "finalValue": row["final_value"],
                "expectedValue": row["expected_value"],
                "changed": row["changed"],
                "outcome": row["outcome"],
                "accurate": bool(row["accurate"]),
                "hint": hint_for(row["outcome"], row["field_kind"]),
            }
        )
    issues = [row for row in comparisons if not row["accurate"]]
    return {
        "case": {
            "riskId": case["id"],
            "clientId": case["client_id"],
            "clientName": names.get(case["client_id"], case["client_id"]),
            "caseId": case["case_id"],
            "webUrl": case["web_url"],
            "tag": case["tag"],
            "createdAt": case["created_at"],
            "completedAt": case["completed_at"],
            "status": case["status"],
            "scored": bool(case["scored_at"]),
            "firstApi": loads(case["first_api"]),
            "finalReport": loads(case["final_report"]),
        },
        "compared": len(comparisons),
        "issues": len(issues),
        "accuracyPct": pct(len(comparisons) - len(issues), len(comparisons)),
        "comparisons": comparisons,
    }


def get_angles(database_path: Path, query: dict) -> dict:
    query = with_window(query)
    overview = get_overview(database_path, query)
    clients = list_clients(database_path)
    if query.get("clientId"):
        clients = [client for client in clients if client["id"] == query["clientId"]]
    categories = get_categories(database_path, query)
    fields = get_fields(database_path, query)
    where, params = _match_sql(query)
    with connect(database_path) as connection:
        kind_rows = connection.execute(
            f"""
            SELECT field_kind AS kind,
                   COUNT(*) AS compared,
                   SUM(accurate) AS accurate,
                   SUM(CASE WHEN accurate = 0 THEN 1 ELSE 0 END) AS issues
            FROM comparisons
            WHERE {where}
            GROUP BY field_kind
            """,
            params,
        ).fetchall()
        outcome_rows = connection.execute(
            f"""
            SELECT outcome, COUNT(*) AS n
            FROM comparisons
            WHERE {where}
            GROUP BY outcome
            """,
            params,
        ).fetchall()
    kinds = [
        {
            "kind": row["kind"],
            "label": KIND_LABELS.get(row["kind"], row["kind"]),
            "compared": row["compared"],
            "accurate": row["accurate"] or 0,
            "issues": row["issues"] or 0,
            "accuracyPct": pct(row["accurate"] or 0, row["compared"]),
        }
        for row in kind_rows
    ]
    outcomes = {row["outcome"]: row["n"] for row in outcome_rows}
    return {
        "overview": overview,
        "clients": clients,
        "categories": categories,
        "fields": fields[:12],
        "kinds": kinds,
        "outcomes": outcomes,
        "trends": get_daily(database_path, query),
        "cases": list_cases(database_path, {**query, "page": 1, "limit": 1000}),
        "window": overview.get("window") or analysis_window(query),
    }
