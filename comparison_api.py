from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException, Query
from pymongo.collection import Collection


def comparison_router(
    get_collection: Callable[[], Collection],
    run_comparison_batch: Callable[[str, int], dict[str, Any]],
    authenticated_user,
):
    router = APIRouter(prefix="/scraping", tags=["Scraping comparison"])



    @router.get("/comparisons")
    def list_comparisons(
        user=Depends(authenticated_user),
        case_id: str | None = None,
        tag_id: str | None = None,
        tag_name: str | None = None,
        risk_id: str | None = None,
        website: str | None = None,
        field_name: str | None = None,
        category: str | None = None,
        batch_id: str | None = None,
        after_id: str | None = None,
        difference: str | None = Query(None, pattern="^(Yes|No)$"),
        batch_size: int = Query(100, ge=1, le=500),
        limit: int = Query(100, ge=1, le=200),
    ):
        """Run one batch or page through its stored Yes/No results."""
        if after_id is not None and batch_id is None:
            raise HTTPException(
                status_code=422,
                detail="batch_id is required when continuing a results page.",
            )
        batch_summary = None
        if batch_id is None:
            batch_summary = run_comparison_batch(user.id, batch_size)
            batch_id = batch_summary["batch_id"]

        query = {"owner_id": user.id, "batch_id": batch_id}
        if after_id:
            query["_id"] = {"$gt": after_id}
        for field, value in (
            ("case_id", case_id),
            ("tag_id", tag_id),
            ("tag_name", tag_name),
            ("risk_id", risk_id),
            ("website", website),
            ("field_name", field_name),
            ("category", category),
            ("difference", difference),
        ):
            if value is not None:
                query[field] = value

        rows = list(
            get_collection()
            .find(query, {"owner_id": 0})
            .sort("_id", 1)
            .limit(limit + 1)
        )
        has_more = len(rows) > limit
        items = rows[:limit]
        for item in items:
            item["id"] = item.pop("_id")
        return {
            "batch_id": batch_id,
            "batch": batch_summary,
            "items": items,
            "next_after_id": items[-1]["id"] if has_more else None,
        }

    return router

