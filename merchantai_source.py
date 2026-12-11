"""Read completed web risk reports and their original snapshots from MongoDB."""

from hashlib import sha256
from itertools import batched

from comparison_store import encode, utc_now


RAW_COLLECTION = "bulk_web_risk_raw_collection"
REPORT_COLLECTION = "bulk_web_risk_analysis_report"
METADATA = frozenset({
    "_id", "__v", "caseId", "riskId", "clientId", "duplicateCaseId", "tag",
    "tagId", "tagName",
    "riskanalytics", "reportStatus", "status", "level1Status", "level2Status",
    "createdAt", "updatedAt", "reportDeliveryDate", "pdfLink", "pdfLinkPartial",
    "batchUploadDate", "batchUploadEmail", "uploadedByName", "requestOrigin",
})


def tag_name(document):
    return document.get("tagName") or document.get("tag") or ""


def comparison_key(document):
    tag = tag_name(document)
    tag_id = document.get("tagId") or (
        "tag:" + sha256(tag.encode("utf-8")).hexdigest() if tag else ""
    )
    return str(tag_id), document.get("caseId"), document.get("riskId")


def field_category(field):
    field = field.lower()
    for category, keywords in (
        ("policy", ("policy", "termsandcondition", "aboutus", "contactus")),
        ("security", ("ssl", "malware", "phishing", "phising", "blacklist")),
        ("domain", ("domain", "dns", "registrar", "hostname")),
        ("merchant", ("legalname", "merchant", "company", "dba", "business")),
        ("pricing", ("price", "pricing", "currency", "currencies")),
        ("contact", ("email", "phone", "address", "postal")),
    ):
        if any(keyword in field for keyword in keywords):
            return category
    return "web_risk"


def baseline_ids(collection):
    baselines = {}
    for raw in collection.find({}, {
        "caseId": 1, "riskId": 1, "tag": 1, "tagId": 1, "tagName": 1, "createdAt": 1,
    }):
        key = comparison_key(raw)
        if all(key):
            created = raw.get("createdAt")
            rank = (not bool(created), str(created or ""), str(raw["_id"]))
            if key not in baselines or rank < baselines[key][0]:
                baselines[key] = (rank, raw["_id"])
    return {key: entry[1] for key, entry in baselines.items()}


def persist_differences(connect, database, user_id):
    from bson.json_util import dumps

    raw_collection = database[RAW_COLLECTION]
    baselines = baseline_ids(raw_collection)
    completed = {"reportStatus": "COMPLETED"}
    totals = {"matched_reports": 0, "missing_snapshots": 0, "new_differences": 0}
    with database[REPORT_COLLECTION].find(completed).batch_size(100) as reports:
        for batch in batched(reports, 100):
            keys = [comparison_key(report) for report in batch]
            raw_ids = [baselines[key] for key in keys if key in baselines]
            originals = {
                raw["_id"]: raw for raw in raw_collection.find({"_id": {"$in": raw_ids}})
            }
            compared_at = utc_now()
            with connect() as connection:
                for report, key in zip(batch, keys):
                    original = originals.get(baselines.get(key))
                    if original is None:
                        totals["missing_snapshots"] += 1
                        continue
                    totals["matched_reports"] += 1
                    website = report.get("webUrl") or report.get("website") or (
                        (report.get("riskanalytics") or {}).get("website")
                    ) or original.get("webUrl")
                    for field in sorted((original.keys() | report.keys()) - METADATA):
                        scraped_present, edited_present = field in original, field in report
                        before, after = original.get(field), report.get(field)
                        if (
                            scraped_present and edited_present
                            and type(before) is type(after) and before == after
                        ):
                            continue
                        scraped = dumps(before, sort_keys=True, allow_nan=False)
                        edited = dumps(after, sort_keys=True, allow_nan=False)
                        if scraped_present and edited_present and scraped == edited:
                            continue
                        category = field_category(field)
                        # Stable across reruns, including unrelated changes to the same report.
                        fingerprint_parts = [str(report["_id"]), field, scraped, edited]
                        if not (scraped_present and edited_present):
                            fingerprint_parts.extend([scraped_present, edited_present])
                        fingerprint = encode(fingerprint_parts)
                        edit_id = "mongo:" + sha256(fingerprint.encode("utf-8")).hexdigest()
                        inserted = connection.execute("""
                            INSERT INTO operations_edits (
                                user_id, edit_id, record_id, field_name, category, edited_value
                            ) VALUES (?, ?, ?, ?, ?, ?)
                            ON CONFLICT (user_id, edit_id) DO NOTHING
                        """, (user_id, edit_id, report["caseId"], field, category, edited))
                        if inserted.rowcount:
                            connection.execute("""
                                INSERT INTO comparison_results (
                                    edit_row_id, user_id, record_id, field_name, category,
                                    scraped_value, edited_value, comparison_status,
                                    compared_at, analysis_status
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'changed', ?, 'pending')
                            """, (
                                inserted.lastrowid, user_id, report["caseId"], field, category,
                                scraped, edited, compared_at,
                            ))
                            totals["new_differences"] += 1
                        connection.execute("""
                            INSERT INTO merchantai_edit_context
                            SELECT id, ?, ?, ?, ?, ?, ?
                            FROM operations_edits WHERE user_id = ? AND edit_id = ?
                            ON CONFLICT (edit_row_id) DO UPDATE SET
                                tag_id = excluded.tag_id, tag_name = excluded.tag_name,
                                risk_id = excluded.risk_id, website = excluded.website
                            WHERE (tag_id, tag_name, risk_id, website) IS NOT
                                  (excluded.tag_id, excluded.tag_name, excluded.risk_id, excluded.website)
                        """, (
                            key[0], tag_name(report), key[2], website,
                            scraped_present, edited_present, user_id, edit_id,
                        ))
    return totals
