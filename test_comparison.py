from merchantai_source import build_comparison_documents
from comparison_jobs import DEFAULT_BATCH_SIZE, compare_batch, select_pending_reports


def test_comparison_uses_analysis_result_as_edited_value():
    raw_snapshot = {
        "_id": "raw-1",
        "caseId": "case-1",
        "riskId": "risk-1",
        "tag": "batch",
        "name": "Original name",
        "same_field": "unchanged",
        "removed_field": None,
    }
    analysis_report = {
        "_id": "report-1",
        "caseId": "case-1",
        "riskId": "risk-1",
        "tag": "batch",
        "reportStatus": "COMPLETED",
        "name": "Edited name",
        "same_field": "unchanged",
        "added_field": "Added by analysis",
    }

    documents = build_comparison_documents(
        analysis_report,
        raw_snapshot,
        "owner-1",
    )
    results = {document["field_name"]: document for document in documents}

    assert set(results) == {
        "name",
        "same_field",
        "added_field",
        "removed_field",
    }
    assert results["name"]["scraped_value"] == "Original name"
    assert results["name"]["edited_value"] == "Edited name"
    assert results["name"]["difference"] == "Yes"
    assert results["name"]["is_different"] is True
    assert results["same_field"]["difference"] == "No"
    assert results["same_field"]["is_different"] is False
    assert results["added_field"]["scraped_present"] is False
    assert results["added_field"]["edited_present"] is True
    assert results["removed_field"]["scraped_present"] is True
    assert results["removed_field"]["edited_present"] is False


def test_comparison_job_selects_one_unprocessed_batch(fake_mongo):
    database = fake_mongo["chargebackzero"]
    reports = database["analysis_result"]
    processed = fake_mongo["user"]["comparison_processed_reports"]
    reports.insert_one({
        "_id": "report-1",
        "reportStatus": "COMPLETED",
        "updatedAt": "2026-01-01",
    })
    reports.insert_one({
        "_id": "report-2",
        "reportStatus": "COMPLETED",
        "updatedAt": "2026-01-02",
    })
    reports.insert_one({
        "_id": "report-active",
        "reportStatus": "ACTIVE",
        "updatedAt": "2026-01-03",
    })
    processed.insert_one({
        "_id": "owner-1:report-1",
        "owner_id": "owner-1",
        "source_report_id": "report-1",
        "source_updated_at": "2026-01-01",
    })

    batch = select_pending_reports(reports, processed, "owner-1", batch_size=1)

    assert [report["_id"] for report in batch] == ["report-2"]


def test_default_batch_size_selects_at_most_one_hundred_reports(fake_mongo):
    reports = fake_mongo["chargebackzero"]["analysis_result"]
    processed = fake_mongo["user"]["comparison_processed_reports"]
    for index in range(101):
        reports.insert_one({
            "_id": f"report-{index:03}",
            "reportStatus": "COMPLETED",
            "updatedAt": "2026-01-01",
        })

    batch = select_pending_reports(
        reports,
        processed,
        "owner-1",
        batch_size=DEFAULT_BATCH_SIZE,
    )

    assert DEFAULT_BATCH_SIZE == 100
    assert len(batch) == 100


def test_comparison_job_processes_one_batch_and_resumes(fake_mongo):
    database = fake_mongo["chargebackzero"]
    raw = database["raw_analysis_result"]
    reports = database["analysis_result"]
    results = fake_mongo["user"]["comparison_results"]
    processed = fake_mongo["user"]["comparison_processed_reports"]
    raw.insert_one({
        "_id": "raw-1",
        "caseId": "case-1",
        "riskId": "risk-1",
        "tag": "batch",
        "name": "Original",
        "same_field": "same",
    })
    reports.insert_one({
        "_id": "report-1",
        "caseId": "case-1",
        "riskId": "risk-1",
        "tag": "batch",
        "reportStatus": "COMPLETED",
        "updatedAt": "2026-01-01",
        "name": "Edited",
        "same_field": "same",
    })

    totals = compare_batch(raw, reports, results, processed, "owner-1", 1)

    assert totals.pop("batch_id")
    assert totals == {
        "processed_reports": 1,
        "matched_reports": 1,
        "missing_snapshots": 0,
        "compared_fields": 2,
        "different_fields": 1,
    }
    comparisons = {
        comparison["field_name"]: comparison
        for comparison in results.documents.values()
    }
    assert comparisons["name"]["scraped_value"] == "Original"
    assert comparisons["name"]["edited_value"] == "Edited"
    assert comparisons["name"]["difference"] == "Yes"
    assert comparisons["same_field"]["difference"] == "No"
    empty_batch = compare_batch(raw, reports, results, processed, "owner-1", 1)
    assert empty_batch.pop("batch_id")
    assert empty_batch == {
        "processed_reports": 0,
        "matched_reports": 0,
        "missing_snapshots": 0,
        "compared_fields": 0,
        "different_fields": 0,
    }


def test_comparison_api_trigger_compares_and_stores_yes_and_no(fake_mongo):
    from fastapi.testclient import TestClient

    from main import create_app

    database = fake_mongo["chargebackzero"]
    database["raw_analysis_result"].insert_one({
        "_id": "raw-1",
        "caseId": "case-1",
        "riskId": "risk-1",
        "tag": "batch",
        "name": "Original",
        "same_field": "same",
    })
    database["analysis_result"].insert_one({
        "_id": "report-1",
        "caseId": "case-1",
        "riskId": "risk-1",
        "tag": "batch",
        "reportStatus": "COMPLETED",
        "updatedAt": "2026-01-01",
        "name": "Edited",
        "same_field": "same",
    })
    app = create_app("test-signing-key-with-at-least-32-bytes")

    with TestClient(app) as client:
        assert client.get("/scraping/comparisons").status_code == 401
        registration = client.post("/auth/register", json={
            "email": "comparison-owner@example.com",
            "password": "StrongPass123",
        }).json()
        headers = {"Authorization": f"Bearer {registration['access_token']}"}

        first_page = client.get(
            "/scraping/comparisons",
            headers=headers,
            params={"limit": 1},
        )
        assert first_page.status_code == 200
        assert first_page.json()["batch"]["compared_fields"] == 2
        assert len(first_page.json()["items"]) == 1
        assert first_page.json()["next_after_id"]
        fake_mongo["user"]["comparison_results"].insert_one({
            "_id": "zz-foreign",
            "owner_id": "different-owner",
            "batch_id": first_page.json()["batch_id"],
            "field_name": "private",
            "difference": "Yes",
        })

        result = client.get(
            "/scraping/comparisons",
            headers=headers,
            params={
                "batch_id": first_page.json()["batch_id"],
                "after_id": first_page.json()["next_after_id"],
            },
        )
        assert result.status_code == 200
        assert len(result.json()["items"]) == 1
        fields = {
            item["field_name"]: item
            for item in first_page.json()["items"] + result.json()["items"]
        }
        assert fields["name"]["difference"] == "Yes"
        assert fields["name"]["scraped_value"] == "Original"
        assert fields["name"]["edited_value"] == "Edited"
        assert fields["same_field"]["difference"] == "No"

        unchanged = client.get(
            "/scraping/comparisons",
            headers=headers,
            params={
                "batch_id": first_page.json()["batch_id"],
                "difference": "No",
            },
        )
        assert [item["field_name"] for item in unchanged.json()["items"]] == [
            "same_field",
        ]
