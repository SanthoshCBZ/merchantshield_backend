import json
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, JsonValue, StringConstraints

from comparison_store import encode


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
ComparisonStatus = Literal["changed", "unchanged", "missing_scraped_field"]
AnalysisStatus = Literal["pending", "processing", "completed"]


class ScrapedRecord(BaseModel):
    record_id: Name
    fields: dict[Name, JsonValue] = Field(max_length=1000)


class OperationsEdit(BaseModel):
    edit_id: Name
    record_id: Name
    field_name: Name
    category: Name
    edited_value: JsonValue


def encode_input(value):
    try:
        return encode(value)
    except ValueError:
        raise HTTPException(422, "Field values must be valid JSON") from None


def comparison_router(connect, authenticated_user):
    router = APIRouter(prefix="/scraping", tags=["Scraping comparison"])

    @router.put("/records")
    def store_scraped_record(data: ScrapedRecord, user=Depends(authenticated_user)):
        fields = encode_input(data.fields)
        with connect() as connection:
            connection.execute("""
                INSERT INTO scraping_records VALUES (?, ?, ?)
                ON CONFLICT (user_id, record_id) DO NOTHING
            """, (user.id, data.record_id, fields))
            stored = connection.execute("""
                SELECT fields FROM scraping_records WHERE user_id = ? AND record_id = ?
            """, (user.id, data.record_id)).fetchone()
            if stored["fields"] != fields:
                raise HTTPException(409, "Record ID already has a different scraped snapshot")
        return {"record_id": data.record_id}

    @router.put("/edits")
    def store_operations_edit(data: OperationsEdit, user=Depends(authenticated_user)):
        if data.edit_id.startswith("mongo:"):
            raise HTTPException(422, "The mongo: edit ID prefix is reserved")
        values = (data.record_id, data.field_name, data.category, encode_input(data.edited_value))
        with connect() as connection:
            connection.execute("""
                INSERT INTO operations_edits (
                    user_id, edit_id, record_id, field_name, category, edited_value
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (user_id, edit_id) DO NOTHING
            """, (user.id, data.edit_id, *values))
            stored = connection.execute("""
                SELECT record_id, field_name, category, edited_value FROM operations_edits
                WHERE user_id = ? AND edit_id = ?
            """, (user.id, data.edit_id)).fetchone()
            if tuple(stored) != values:
                raise HTTPException(409, "Edit ID already has different data")
        return {"edit_id": data.edit_id}

    @router.get("/comparisons")
    def list_comparisons(
        user=Depends(authenticated_user),
        category: Name | None = None,
        record_id: Name | None = None,
        case_id: Name | None = None,
        tag_id: Name | None = None,
        tag_name: Name | None = None,
        risk_id: Name | None = None,
        website: str | None = None,
        comparison_status: ComparisonStatus | None = None,
        analysis_status: AnalysisStatus | None = None,
        after_id: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
    ):
        filters = ["c.user_id = ?", "c.id > ?"]
        params = [user.id, after_id]
        for column, value in (
            ("c.category", category), ("c.record_id", record_id), ("c.record_id", case_id),
            ("x.tag_id", tag_id), ("x.tag_name", tag_name), ("x.risk_id", risk_id),
            ("x.website", website), ("c.comparison_status", comparison_status),
            ("c.analysis_status", analysis_status),
        ):
            if value is not None:
                filters.append(f"{column} = ?")
                params.append(value)

        with connect() as connection:
            rows = connection.execute(f"""
                SELECT c.id, e.edit_id, c.record_id, c.field_name, c.category,
                       c.scraped_value, c.edited_value, c.comparison_status,
                       c.compared_at, c.analysis_status, c.report_id,
                       x.tag_id, x.tag_name, x.risk_id, x.website,
                       x.scraped_present, x.edited_present
                FROM comparison_results c JOIN operations_edits e ON e.id = c.edit_row_id
                LEFT JOIN merchantai_edit_context x ON x.edit_row_id = c.edit_row_id
                WHERE {' AND '.join(filters)} ORDER BY c.id LIMIT ?
            """, (*params, limit + 1)).fetchall()

        items = []
        for row in rows[:limit]:
            item = dict(row)
            item["scraped_value"] = json.loads(row["scraped_value"] or "null")
            item["edited_value"] = json.loads(row["edited_value"])
            if row["tag_id"] is not None:
                item["case_id"] = row["record_id"]
                item["scraped_present"] = bool(row["scraped_present"])
                item["edited_present"] = bool(row["edited_present"])
            items.append(item)
        return {"items": items, "next_after_id": items[-1]["id"] if len(rows) > limit else None}

    @router.get("/analytics")
    def analytics(
        user=Depends(authenticated_user),
        from_date: date | None = None,
        to_date: date | None = None,
    ):
        if from_date and to_date and from_date > to_date:
            raise HTTPException(422, "from_date must be on or before to_date")
        with connect() as connection:
            rows = connection.execute("""
                SELECT substr(compared_at, 1, 10) AS day, category,
                       comparison_status, count(*) AS count
                FROM comparison_results
                WHERE user_id = ? AND compared_at >= ? AND compared_at <= ?
                GROUP BY day, category, comparison_status
                ORDER BY day, category, comparison_status
            """, (
                user.id, (from_date or date.min).isoformat(),
                (to_date or date.max).isoformat() + "T23:59:59.999999+00:00",
            )).fetchall()
        return {"series": [dict(row) for row in rows]}

    @router.get("/reports")
    def reports(
        user=Depends(authenticated_user),
        category: Name | None = None,
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0),
    ):
        with connect() as connection:
            rows = connection.execute("""
                SELECT id, category, metrics, insights, created_at, email_sent_at
                FROM comparison_reports
                WHERE user_id = ? AND (? IS NULL OR category = ?)
                ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?
            """, (user.id, category, category, limit, offset)).fetchall()
        return {"items": [
            {**dict(row), "metrics": json.loads(row["metrics"]),
             "insights": json.loads(row["insights"])}
            for row in rows
        ]}

    return router
