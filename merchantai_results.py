"""MongoDB schema and delivery of durable web-risk comparison results."""

from datetime import datetime


RESULT_COLLECTION = "bulk_web_risk_comparison_results"
LEGACY_VALIDATOR = {
    "$jsonSchema": {
        "bsonType": "object",
        "required": [
            "_id", "owner_id", "record_id", "field_name", "field_category",
            "scraped_value", "edited_value", "comparison_status", "compared_at",
            "analysis_status", "analysis_report_id",
        ],
        "properties": {
            "_id": {"bsonType": "string"},
            "owner_id": {"bsonType": "string"},
            "record_id": {"bsonType": "string"},
            "field_name": {"bsonType": "string"},
            "field_category": {"bsonType": "string"},
            "comparison_status": {"enum": ["changed"]},
            "compared_at": {"bsonType": "date"},
            "analysis_status": {"enum": ["pending", "processing", "completed"]},
            "analysis_report_id": {"bsonType": ["string", "null"]},
        },
    }
}
RESULT_VALIDATOR = {
    "$jsonSchema": {
        **LEGACY_VALIDATOR["$jsonSchema"],
        "properties": {
            **LEGACY_VALIDATOR["$jsonSchema"]["properties"],
            "tag_id": {"bsonType": "string"},
            "tag_name": {"bsonType": "string"},
            "case_id": {"bsonType": "string"},
            "risk_id": {"bsonType": "string"},
            "website": {"bsonType": ["string", "null"]},
            "scraped_present": {"bsonType": "bool"},
            "edited_present": {"bsonType": "bool"},
        },
    }
}


def ensure_result_collection(database):
    from pymongo.errors import CollectionInvalid, OperationFailure

    try:
        collection = database.create_collection(RESULT_COLLECTION, validator=RESULT_VALIDATOR)
    except (CollectionInvalid, OperationFailure) as exc:
        if isinstance(exc, OperationFailure) and exc.code != 48:
            raise
        collection = database[RESULT_COLLECTION]
        validator = collection.options().get("validator")
        if validator == LEGACY_VALIDATOR:
            database.command("collMod", RESULT_COLLECTION, validator=RESULT_VALIDATOR)
        elif validator != RESULT_VALIDATOR:
            raise RuntimeError(f"{RESULT_COLLECTION} exists with a different MongoDB validator") from exc
    collection.create_index([("owner_id", 1), ("record_id", 1)])
    collection.create_index([("owner_id", 1), ("field_category", 1), ("compared_at", -1)])
    collection.create_index([("owner_id", 1), ("tag_id", 1), ("case_id", 1), ("risk_id", 1)])
    return collection


def sync_results(connect, collection, owner_id):
    from bson.json_util import loads
    from pymongo import ReplaceOne

    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        seeded = connection.execute("""
            INSERT OR IGNORE INTO merchantai_result_seed VALUES (?)
        """, (owner_id,))
        if seeded.rowcount:
            connection.execute("""
                INSERT OR IGNORE INTO merchantai_result_queue
                SELECT c.id
                FROM comparison_results c JOIN operations_edits e ON e.id = c.edit_row_id
                WHERE c.user_id = ? AND e.edit_id LIKE 'mongo:%'
            """, (owner_id,))

    total = 0
    while True:
        with connect() as connection:
            # Keep status updates from racing with the acknowledged MongoDB write.
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute("""
                SELECT c.*, e.edit_id, x.tag_id, x.tag_name, x.risk_id, x.website,
                       x.scraped_present, x.edited_present
                FROM merchantai_result_queue q
                CROSS JOIN comparison_results c ON c.id = q.comparison_id
                JOIN operations_edits e ON e.id = c.edit_row_id
                LEFT JOIN merchantai_edit_context x ON x.edit_row_id = c.edit_row_id
                WHERE c.user_id = ? ORDER BY q.comparison_id LIMIT 500
            """, (owner_id,)).fetchall()
            if not rows:
                return total

            operations = []
            for row in rows:
                result_id = f"{owner_id}:{row['edit_id']}"
                document = {
                    "_id": result_id,
                    "owner_id": owner_id,
                    "record_id": row["record_id"],
                    "field_name": row["field_name"],
                    "field_category": row["category"],
                    "scraped_value": loads(row["scraped_value"]),
                    "edited_value": loads(row["edited_value"]),
                    "comparison_status": row["comparison_status"],
                    "compared_at": datetime.fromisoformat(row["compared_at"]),
                    "analysis_status": row["analysis_status"],
                    "analysis_report_id": row["report_id"],
                }
                if row["tag_id"] is not None:
                    document.update(
                        tag_id=row["tag_id"], tag_name=row["tag_name"],
                        case_id=row["record_id"], risk_id=row["risk_id"],
                        website=row["website"], scraped_present=bool(row["scraped_present"]),
                        edited_present=bool(row["edited_present"]),
                    )
                operations.append(ReplaceOne({"_id": result_id}, document, upsert=True))
            collection.bulk_write(operations, ordered=False)
            connection.executemany(
                "DELETE FROM merchantai_result_queue WHERE comparison_id = ?",
                [(row["id"],) for row in rows],
            )
            total += len(rows)
