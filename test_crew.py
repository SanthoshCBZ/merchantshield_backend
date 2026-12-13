from fastapi.testclient import TestClient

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


def test_crew_loop_requires_ops_midnight_and_human_approval(tmp_path):
    with _client(tmp_path) as client:
        headers = {"Authorization": f"Bearer {_token(client)}"}
        board = client.get("/crew", headers=headers)
        assert board.status_code == 200
        payload = board.json()
        assert payload["counts"]["pendingOps"] >= 1
        assert payload["counts"]["waitingMidnight"] >= 1
        assert payload["counts"]["waitingApproval"] >= 1
        assert payload["scraper"]["version"] == 1
        assert payload["scraper"]["rules"]["cityFromFooter"] is False

        started = client.post(
            "/crew/runs",
            headers=headers,
            json={"url": "https://silkroute.shop"},
        )
        assert started.status_code == 200
        run = started.json()
        assert run["status"] == "shared"
        assert run["firstReport"]["cityScrapped"] == "No Data"
        assert run["sharePacket"]["to"] == "OPS team"

        reviewed = client.post(
            f"/crew/runs/{run['id']}/review",
            headers=headers,
            json={"note": "OPS restored website values."},
        )
        assert reviewed.status_code == 200
        assert reviewed.json()["status"] == "ops_reviewed"
        assert reviewed.json()["opsReport"]["cityScrapped"] == "Jaipur"

        midnight = client.post("/crew/midnight", headers=headers)
        assert midnight.status_code == 200
        after = midnight.json()
        assert after["midnight"]["casesCompared"] >= 1
        silk = client.get(f"/crew/runs/{run['id']}", headers=headers).json()
        assert silk["status"] == "awaiting_approval"
        assert silk["comparison"]["issues"] > 0

        pending = next(item for item in after["improvements"] if item["status"] == "pending")
        decided = client.post(
            f"/crew/improvements/{pending['id']}/decide",
            headers=headers,
            json={"decision": "approved", "note": "Safe scraper rule."},
        )
        assert decided.status_code == 200
        assert decided.json()["status"] == "approved"

        for item in after["improvements"]:
            if item["status"] == "pending" and item["id"] != pending["id"]:
                client.post(
                    f"/crew/improvements/{item['id']}/decide",
                    headers=headers,
                    json={"decision": "approved"},
                )

        deployed = client.post("/crew/deploy", headers=headers)
        assert deployed.status_code == 200
        scraper = deployed.json()["scraper"]
        assert scraper["version"] == 2
        assert scraper["rules"][pending["ruleKey"]] is True

        improved = client.post(
            "/crew/runs",
            headers=headers,
            json={"url": "https://silkroute.shop"},
        ).json()
        assert improved["scraperVersion"] == 2
        if scraper["rules"]["cityFromFooter"]:
            assert improved["firstReport"]["cityScrapped"] == "Jaipur"


def test_crew_rejects_bad_url_and_skips_unapproved_deploy(tmp_path):
    with _client(tmp_path) as client:
        headers = {"Authorization": f"Bearer {_token(client)}"}
        bad = client.post("/crew/runs", headers=headers, json={"url": "silkroute.shop"})
        assert bad.status_code == 400
        deploy = client.post("/crew/deploy", headers=headers)
        assert deploy.status_code == 409
        unsigned = client.get("/crew")
        assert unsigned.status_code == 401


def test_feature_development_requires_human_approval(tmp_path):
    with _client(tmp_path) as client:
        headers = {"Authorization": f"Bearer {_token(client)}"}
        board = client.get("/crew", headers=headers).json()
        pending = next(item for item in board["features"] if item["status"] == "pending")
        blocked = client.post(f"/crew/features/{pending['id']}/develop", headers=headers)
        assert blocked.status_code == 409
        assert "approval" in blocked.json()["detail"].lower()

        decided = client.post(
            f"/crew/features/{pending['id']}/decide",
            headers=headers,
            json={"decision": "approved", "note": "Build after OPS evidence."},
        )
        assert decided.status_code == 200
        assert decided.json()["status"] == "approved"
        assert decided.json()["canDevelop"] is True

        developed = client.post(f"/crew/features/{pending['id']}/develop", headers=headers)
        assert developed.status_code == 200
        assert developed.json()["status"] == "developed"

        proposed = client.post(
            "/crew/features",
            headers=headers,
            json={
                "title": "Capture wallet keywords",
                "body": "Add a scraper feature for wallet keywords on the homepage.",
            },
        )
        assert proposed.status_code == 200
        assert proposed.json()["status"] == "pending"
        still_blocked = client.post(
            f"/crew/features/{proposed.json()['id']}/develop",
            headers=headers,
        )
        assert still_blocked.status_code == 409
