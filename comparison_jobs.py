"""Run one resumable batch of MongoDB report comparisons."""

import argparse
import json
import os
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from pymongo import ASCENDING, MongoClient, ReplaceOne
from pymongo.collection import Collection

from merchantai_source import (
    PROCESSED_COLLECTION,
    RAW_COLLECTION,
    REPORT_COLLECTION,
    RESULT_COLLECTION,
    build_comparison_documents,
    comparison_key,
    matching_raw_snapshots,
)


DEFAULT_SOURCE_DATABASE = "chargebackzero"
DEFAULT_BATCH_SIZE = 100


def select_pending_reports(
    report_collection: Collection[dict[str, Any]],
    processed_collection: Collection[dict[str, Any]],
    owner_id: str,
    batch_size: int,
) -> list[dict[str, Any]]:
    processed = {
        row["source_report_id"]: row.get("source_updated_at")
        for row in processed_collection.find(
            {"owner_id": owner_id},
            {"source_report_id": 1, "source_updated_at": 1},
        )
    }
    candidates = []
    for report in report_collection.find(
        {"reportStatus": "COMPLETED"},
        {"_id": 1, "updatedAt": 1},
    ).sort("_id", ASCENDING):
        report_id = str(report["_id"])
        if (
            report_id not in processed
            or processed[report_id] != report.get("updatedAt")
        ):
            candidates.append(report)
            if len(candidates) == batch_size:
                break

    if not candidates:
        return []

    report_ids = [report["_id"] for report in candidates]
    reports_by_id = {
        str(report["_id"]): report
        for report in report_collection.find({"_id": {"$in": report_ids}})
    }
    return [reports_by_id[str(report["_id"])] for report in candidates]


def compare_batch(
    raw_collection: Collection[dict[str, Any]],
    report_collection: Collection[dict[str, Any]],
    result_collection: Collection[dict[str, Any]],
    processed_collection: Collection[dict[str, Any]],
    owner_id: str,
    batch_size: int,
) -> dict[str, int]:
    batch_id = uuid4().hex
    reports = select_pending_reports(
        report_collection, processed_collection, owner_id, batch_size
    )
    totals = {
        "batch_id": batch_id,
        "processed_reports": 0,
        "matched_reports": 0,
        "missing_snapshots": 0,
        "compared_fields": 0,
        "different_fields": 0,
    }
    if not reports:
        return totals

    baselines = matching_raw_snapshots(raw_collection, reports)
    compared_at = datetime.now(timezone.utc)
    result_operations = []
    state_operations = []

    for report in reports:
        report_id = str(report["_id"])
        key = comparison_key(report)
        original = baselines.get(key)
        result_collection.delete_many({
            "owner_id": owner_id,
            "source_report_id": report_id,
        })

        if original is None:
            totals["missing_snapshots"] += 1
            differences = []
        else:
            totals["matched_reports"] += 1
            differences = build_comparison_documents(
                report, original, owner_id, compared_at, batch_id
            )
        totals["processed_reports"] += 1
        totals["compared_fields"] += len(differences)
        totals["different_fields"] += sum(
            item["is_different"] for item in differences
        )
        result_operations.extend(
            ReplaceOne({"_id": item["_id"]}, item, upsert=True)
            for item in differences
        )

        state_id = f"{owner_id}:{report_id}"
        state_operations.append(ReplaceOne(
            {"_id": state_id},
            {
                "_id": state_id,
                "owner_id": owner_id,
                "batch_id": batch_id,
                "source_report_id": report_id,
                "source_updated_at": report.get("updatedAt"),
                "processed_at": compared_at,
                "compared_fields": len(differences),
                "different_fields": sum(
                    item["is_different"] for item in differences
                ),
                "matched_snapshot": original is not None,
            },
            upsert=True,
        ))

    if result_operations:
        result_collection.bulk_write(result_operations, ordered=False)
    processed_collection.bulk_write(state_operations, ordered=False)
    return totals


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compare one batch of completed MongoDB reports."
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=int(os.getenv("MERCHANTAI_COMPARE_BATCH_SIZE", DEFAULT_BATCH_SIZE)),
    )
    args = parser.parse_args()
    if args.batch_size < 1:
        parser.error("--batch-size must be at least 1")

    owner_email = os.getenv("MERCHANTAI_OWNER_EMAIL", "").strip().lower()
    if not owner_email:
        parser.error("Set MERCHANTAI_OWNER_EMAIL to a registered API account.")

    uri = os.getenv("MERCHANTAI_MONGO_URI", "mongodb://localhost:27017")
    source_database_name = os.getenv(
        "MERCHANTAI_SOURCE_DATABASE", DEFAULT_SOURCE_DATABASE
    )
    with MongoClient(uri, serverSelectionTimeoutMS=5000) as mongo:
        owner = mongo["user"]["signup"].find_one(
            {"email": owner_email}, {"_id": 1}
        )
        if owner is None:
            parser.error("MERCHANTAI_OWNER_EMAIL must match a user.signup account.")

        source_database = mongo[source_database_name]
        required = {RAW_COLLECTION, REPORT_COLLECTION}
        missing = required - set(source_database.list_collection_names())
        if missing:
            parser.error(
                f"MongoDB database {source_database_name!r} is missing: "
                f"{', '.join(sorted(missing))}"
            )

        raw_collection = source_database[RAW_COLLECTION]
        report_collection = source_database[REPORT_COLLECTION]
        output_database = mongo["user"]
        result_collection = output_database[RESULT_COLLECTION]
        processed_collection = output_database[PROCESSED_COLLECTION]
        raw_collection.create_index([
            ("caseId", ASCENDING),
            ("riskId", ASCENDING),
            ("tag", ASCENDING),
        ])
        report_collection.create_index([
            ("reportStatus", ASCENDING),
            ("_id", ASCENDING),
        ])
        result_collection.create_index([
            ("owner_id", ASCENDING),
            ("_id", ASCENDING),
        ])
        processed_collection.create_index([
            ("owner_id", ASCENDING),
            ("source_report_id", ASCENDING),
        ], unique=True)

        totals = compare_batch(
            raw_collection,
            report_collection,
            result_collection,
            processed_collection,
            owner["_id"],
            args.batch_size,
        )
    print(json.dumps(totals))


if __name__ == "__main__":
    main()
