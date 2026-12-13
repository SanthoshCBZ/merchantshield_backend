from fastapi.testclient import TestClient

from main import create_app


def test_signup_and_login_use_mongodb_collections(fake_mongo):
    app = create_app("test-signing-key-with-at-least-32-bytes")

    with TestClient(app) as client:
        registration = client.post(
            "/auth/register",
            json={
                "email": "alex@example.com",
                "password": "StrongPass123",
                "full_name": "Alex Smith",
            },
        )

        assert registration.status_code == 201
        registration_data = registration.json()
        user_id = registration_data["user"]["id"]
        assert registration_data["user"]["email"] == "alex@example.com"
        assert "password" not in registration_data["user"]

        stored_user = fake_mongo["user"]["signup"].find_one({"_id": user_id})
        assert stored_user["password_hash"] != "StrongPass123"

        duplicate = client.post(
            "/auth/register",
            json={"email": "ALEX@example.com", "password": "StrongPass123"},
        )
        assert duplicate.status_code == 409

        login = client.post(
            "/auth/login",
            json={"email": "alex@example.com", "password": "StrongPass123"},
        )
        assert login.status_code == 200
        assert login.json()["user"]["id"] == user_id

        login_events = list(fake_mongo["user"]["login"].documents.values())
        assert len(login_events) == 1
        assert login_events[0]["user_id"] == user_id
        assert "password" not in login_events[0]


def test_invalid_credentials_and_password_validation(fake_mongo):
    app = create_app("test-signing-key-with-at-least-32-bytes")

    with TestClient(app) as client:
        invalid_registration = client.post(
            "/auth/register",
            json={"email": "alex@example.com", "password": "short"},
        )
        assert invalid_registration.status_code == 422

        client.post(
            "/auth/register",
            json={"email": "alex@example.com", "password": "StrongPass123"},
        )
        failed_login = client.post(
            "/auth/login",
            json={"email": "alex@example.com", "password": "WrongPass123"},
        )
        assert failed_login.status_code == 401
        assert not fake_mongo["user"]["login"].documents


def test_signup_login_and_comparison_routes_are_exposed(fake_mongo):
    app = create_app("test-signing-key-with-at-least-32-bytes")

    with TestClient(app) as client:
        paths = client.get("/openapi.json").json()["paths"]

    assert fake_mongo["user"]["signup"].documents == {}
    assert set(paths) == {
        "/auth/register",
        "/auth/login",
        "/scraping/comparisons",
    }
