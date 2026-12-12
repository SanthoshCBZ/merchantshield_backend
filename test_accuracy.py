from fastapi.testclient import TestClient

from accuracy.catalog import HDFC_CLIENT_ID
from main import DEMO_EMAIL, DEMO_PASSWORD, create_app


def _client(tmp_path):
    app = create_app(
        database_path=tmp_path / "users.db",
        accuracy_database_path=tmp_path / "accuracy.db",
        secret_key="test-signing-key-with-at-least-32-bytes",
    )
    return TestClient(app)


def _token(client: TestClient) -> str:
    response = client.post(
        "/auth/login",
        json={"email": DEMO_EMAIL, "password": DEMO_PASSWORD},
    )
    assert response.status_code == 200
    return response.json()["access_token"]


def test_analysis_uses_designed_category_fields_only(tmp_path):
    with _client(tmp_path) as client:
        token = _token(client)
        headers = {"Authorization": f"Bearer {token}"}
        overview = client.get(
            f"/analysis/overview?clientId={HDFC_CLIENT_ID}",
            headers=headers,
        )
        assert overview.status_code == 200
        payload = overview.json()
        assert payload["designedFields"] < 143
        assert payload["compared"] > 0
        assert payload["pending"] > 0
        assert payload["window"]["days"] == 15
        assert payload["window"]["dateFrom"] == "2026-11-28"
        assert payload["window"]["dateTo"] == "2026-12-12"

        portfolio = client.get("/analysis/overview", headers=headers).json()
        all_time = client.get(
            "/analysis/overview?dateFrom=2026-11-27&dateTo=2026-12-12",
            headers=headers,
        ).json()
        assert all_time["compared"] > portfolio["compared"]

        categories = client.get("/analysis/categories?fieldKind=scored", headers=headers).json()["categories"]
        assert sum(item["fields"] for item in categories) == 81
        api_categories = client.get("/analysis/categories?fieldKind=api", headers=headers).json()["categories"]
        assert sum(item["fields"] for item in api_categories) == 52
        derived_categories = client.get("/analysis/categories?fieldKind=derived", headers=headers).json()["categories"]
        assert sum(item["fields"] for item in derived_categories) == 29

        fields = client.get(
            f"/analysis/fields?clientId={HDFC_CLIENT_ID}",
            headers=headers,
        ).json()["fields"]
        keys = {row["reportKey"] for row in fields}
        assert "legalNameScrapped" in keys
        assert "createdAt" not in keys
        assert "pdfLink" not in keys
        assert "riskLevel" not in keys

        insights = client.get(
            f"/analysis/insights?clientId={HDFC_CLIENT_ID}",
            headers=headers,
        ).json()["insights"]
        assert insights
        assert any("accuracy" in item["title"].lower() or "weakest" in item["title"].lower() or "attention" in item["title"].lower() for item in insights)

        clients = client.get("/analysis/clients", headers=headers).json()["clients"]
        assert len(clients) >= 30
        assert any(row["id"] == HDFC_CLIENT_ID and row["cases"] > 0 for row in clients)

        angles = client.get("/analysis/angles", headers=headers).json()
        assert angles["overview"]["compared"] > 0
        assert angles["clients"]
        assert angles["window"]["days"] == 15
        assert angles["cases"]["total"] == angles["overview"]["cases"]
        assert angles["cases"]["total"] > 300
        assert len(angles["cases"]["rows"]) == angles["cases"]["total"]
        trends = client.get("/analysis/trends", headers=headers).json()
        assert trends["cases"] == angles["overview"]["cases"]
        assert trends["compared"] == angles["overview"]["compared"]
        assert trends["fieldsEdited"] + trends["fieldsNotNeeded"] == trends["compared"]
        assert len(trends["series"]) == 15
        assert all("fieldsEdited" in day and "fieldsNotNeeded" in day and "cases" in day for day in trends["series"])
        assert sum(day["cases"] for day in trends["series"]) == trends["cases"]

        cases = client.get("/analysis/cases?limit=500", headers=headers).json()
        assert cases["total"] > 0
        assert len(cases["rows"]) == cases["total"]
        assert all("2026-11-27" not in (row.get("createdAt") or "") for row in cases["rows"])
        scored = next(row for row in cases["rows"] if row["scored"])
        detail = client.get(f"/analysis/cases/{scored['riskId']}", headers=headers).json()
        assert detail["comparisons"]


def test_on_demand_score_clears_pending_cases(tmp_path):
    with _client(tmp_path) as client:
        token = _token(client)
        headers = {"Authorization": f"Bearer {token}"}
        before = client.get(
            f"/analysis/window?clientId={HDFC_CLIENT_ID}",
            headers=headers,
        ).json()
        assert before["pending"] > 0
        scored = client.post(
            f"/analysis/score?clientId={HDFC_CLIENT_ID}",
            headers=headers,
        )
        assert scored.status_code == 200
        after = scored.json()
        assert after["pending"] == 0
        assert after["mode"] == "on-demand"
