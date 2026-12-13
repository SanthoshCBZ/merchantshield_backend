"""Build per-field comparisons between raw snapshots and completed reports."""

import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any

from bson.json_util import dumps
from pymongo.collection import Collection


RAW_COLLECTION = "raw_analysis_result"
REPORT_COLLECTION = "analysis_result"
RESULT_COLLECTION = "comparison_results"
PROCESSED_COLLECTION = "comparison_processed_reports"
METADATA = frozenset({
    "_id", "__v", "caseId", "riskId", "clientId", "duplicateCaseId", "tag",
    "tagId", "tagName", "riskanalytics", "reportStatus", "status",
    "level1Status", "level2Status", "createdAt", "updatedAt",
    "reportDeliveryDate", "pdfLink", "pdfLinkPartial", "batchUploadDate",
    "batchUploadEmail", "uploadedByName", "requestOrigin",
})


def tag_name(document: Mapping[str, Any]) -> str:
    return str(document.get("tagName") or document.get("tag") or "")


def comparison_key(document: Mapping[str, Any]) -> tuple[str, str, str]:
    tag = tag_name(document)
    tag_id = document.get("tagId") or (
        "tag:" + sha256(tag.encode("utf-8")).hexdigest() if tag else ""
    )
    case_id = document.get("caseId")
    risk_id = document.get("riskId")
    return (
        str(tag_id),
        str(case_id) if case_id is not None else "",
        str(risk_id) if risk_id is not None else "",
    )


def field_category(field: str) -> str:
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


def matching_raw_snapshots(
    raw_collection: Collection[dict[str, Any]],
    reports: Sequence[dict[str, Any]],
) -> dict[tuple[str, str, str], dict[str, Any]]:
    clauses = []
    report_keys = set()
    for report in reports:
        key = comparison_key(report)
        if not all(key):
            continue
        report_keys.add(key)
        clause: dict[str, Any] = {
            "caseId": report["caseId"],
            "riskId": report["riskId"],
        }
        if report.get("tagId"):
            clause["tagId"] = report["tagId"]
        else:
            tag = tag_name(report)
            clause["$or"] = [{"tag": tag}, {"tagName": tag}]
        clauses.append(clause)

    if not clauses:
        return {}

    baselines = {}
    for raw in raw_collection.find({"$or": clauses}):
        key = comparison_key(raw)
        if key not in report_keys:
            continue
        created = raw.get("createdAt")
        rank = (not bool(created), str(created or ""), str(raw["_id"]))
        current = baselines.get(key)
        if current is None or rank < current[0]:
            baselines[key] = (rank, raw)
    return {key: entry[1] for key, entry in baselines.items()}


def build_comparison_documents(
    report: Mapping[str, Any],
    original: Mapping[str, Any],
    owner_id: str,
    compared_at: datetime | None = None,
    batch_id: str | None = None,
) -> list[dict[str, Any]]:
    report_key = comparison_key(report)
    if not all(report_key):
        return []

    risk_analytics = report.get("riskanalytics")
    nested_website = (
        risk_analytics.get("website") if isinstance(risk_analytics, Mapping) else None
    )
    website = (
        report.get("webUrl")
        or report.get("website")
        or nested_website
        or original.get("webUrl")
    )
    serialized_id = str(report["_id"])
    case_id = report_key[1]
    risk_id = report_key[2]
    tag = tag_name(report)
    compared_at = compared_at or datetime.now(timezone.utc)
    comparisons = []

    for field in sorted((set(original) | set(report)) - METADATA):
        scraped_present = field in original
        edited_present = field in report
        scraped_json = dumps(
            original.get(field), sort_keys=True, allow_nan=False
        )
        edited_json = dumps(
            report.get(field), sort_keys=True, allow_nan=False
        )
        is_different = (
            not scraped_present
            or not edited_present
            or scraped_json != edited_json
        )

        result_id = sha256(
            f"{owner_id}\0{serialized_id}\0{field}".encode("utf-8")
        ).hexdigest()
        comparisons.append({
            "_id": result_id,
            "owner_id": owner_id,
            "batch_id": batch_id,
            "source_report_id": serialized_id,
            "source_raw_id": str(original["_id"]),
            "record_id": case_id,
            "case_id": case_id,
            "risk_id": risk_id,
            "tag_id": report_key[0],
            "tag_name": tag,
            "website": website if isinstance(website, str) else None,
            "field_name": field,
            "category": field_category(field),
            "scraped_value": json.loads(scraped_json),
            "edited_value": json.loads(edited_json),
            "difference": "Yes" if is_different else "No",
            "is_different": is_different,
            "comparison_status": "changed" if is_different else "unchanged",
            "compared_at": compared_at,
            "scraped_present": scraped_present,
            "edited_present": edited_present,
        })
    return comparisons
