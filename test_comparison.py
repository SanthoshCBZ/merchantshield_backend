import pytest
from fastapi.testclient import TestClient

from comparison_jobs import analyze_batch, deliver_report
from comparison_store import compare_pending
from main import create_app, database_connection


def test_delayed_snapshot_and_retryable_analysis(tmp_path):
    database = tmp_path / "test.db"

    def connect():
        return database_connection(database)

    def compare():
        with connect() as connection:
            return compare_pending(connection)

    app = create_app(database, "test-signing-key-with-at-least-32-bytes")
    with TestClient(app) as client:
        registration = client.post("/auth/register", json={
            "email": "operator@example.com", "password": "test-password",
        })
        auth = {"Authorization": "Bearer " + registration.json()["access_token"]}

        def edit(record):
            return client.put("/scraping/edits", headers=auth, json={
                "record_id": record, "edit_id": record, "field_name": "name",
                "category": "merchant", "edited_value": None,
            })

        def snapshot(record, fields):
            return client.put("/scraping/records", headers=auth, json={
                "record_id": record, "fields": fields,
            })

        assert edit("delayed").status_code == 200
        assert edit("ready").status_code == 200
        assert snapshot("ready", {"name": None}).status_code == 200
        assert compare() == 1

        response = client.get("/scraping/comparisons", headers=auth).json()
        first = response["items"][0]
        assert first["comparison_status"] == "unchanged"
        assert snapshot("delayed", {}).status_code == 200
        assert edit("delayed").status_code == 200
        assert compare() == 1
        assert compare() == 0

        response = client.get("/scraping/comparisons", headers=auth, params={
            "after_id": first["id"],
        }).json()
        assert [item["comparison_status"] for item in response["items"]] == [
            "missing_scraped_field",
        ]

        def failed_agent(category, metrics):
            raise RuntimeError("temporary error")

        with pytest.raises(RuntimeError, match="temporary error"):
            analyze_batch(connect, failed_agent)

        def agent(category, metrics):
            assert category == "merchant"
            assert metrics["by_field"]["name"] == {"unchanged": 1, "missing_scraped_field": 1}
            return {"summary": "One field is missing", "issues": [], "recommendations": []}

        assert analyze_batch(connect, agent) == 2
        assert analyze_batch(connect, agent) == 0
        reports = client.get("/scraping/reports", headers=auth).json()["items"]
        assert len(reports) == 1
        assert reports[0]["metrics"]["total"] == 2
        sent = []
        assert deliver_report(connect, sent.append)
        assert sent[0]["id"] == reports[0]["id"]
        assert not deliver_report(connect, sent.append)
        assert len(client.get("/scraping/analytics", headers=auth).json()["series"]) == 2


def test_merchantai_matches_tag_and_preserves_field_presence(tmp_path):
    from merchantai_source import RAW_COLLECTION, REPORT_COLLECTION, persist_differences

    class Cursor(list):
        def batch_size(self, _):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

    class Collection:
        def __init__(self, docs):
            self.docs = docs

        def find(self, query, projection=None):
            if "_id" in query:
                return Cursor(d for d in self.docs if d["_id"] in query["_id"]["$in"])
            if "reportStatus" in query:
                return Cursor(d for d in self.docs if d["reportStatus"] == query["reportStatus"])
            return Cursor(self.docs)

    shared = {"caseId": "case", "riskId": "risk", "webUrl": "https://example.com"}
    mongo = {
        RAW_COLLECTION: Collection([
            {**shared, "_id": "other", "tag": "Other", "name": "Wrong raw"},
            {**shared, "_id": "raw", "tag": "Batch", "name": "Raw", "removed": None},
        ]),
        REPORT_COLLECTION: Collection([
            {**shared, "_id": "report", "tag": "Batch", "name": "Edited",
             "reportStatus": "COMPLETED", "added": None},
        ]),
    }
    database = tmp_path / "merchantai.db"

    def connect():
        return database_connection(database)

    with TestClient(create_app(database, "test-signing-key-with-at-least-32-bytes")) as client:
        registration = client.post("/auth/register", json={
            "email": "operator@example.com", "password": "test-password",
        }).json()
        assert persist_differences(connect, mongo, registration["user"]["id"]) == {
            "matched_reports": 1, "missing_snapshots": 0, "new_differences": 3,
        }
        assert persist_differences(connect, mongo, registration["user"]["id"])["new_differences"] == 0
        response = client.get("/scraping/comparisons", headers={
            "Authorization": "Bearer " + registration["access_token"],
        }, params={"tag_name": "Batch", "case_id": "case", "risk_id": "risk"})
        assert response.status_code == 200
        fields = {item["field_name"]: item for item in response.json()["items"]}
        assert fields["name"]["scraped_value"] == "Raw"
        assert fields["name"]["edited_value"] == "Edited"
        assert fields["name"]["website"] == "https://example.com"
        assert not fields["added"]["scraped_present"]
        assert fields["added"]["edited_present"]
        assert fields["removed"]["scraped_present"]
        assert not fields["removed"]["edited_present"]
