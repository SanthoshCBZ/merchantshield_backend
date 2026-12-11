from fastapi.testclient import TestClient

from main import create_app


def test_register_login_and_current_user(tmp_path):
    app = create_app(
        database_path=tmp_path / "test_users.db",
        secret_key="test-signing-key-with-at-least-32-bytes",
    )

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
        assert registration_data["user"]["email"] == "alex@example.com"
        assert "password" not in registration_data["user"]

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

        current_user = client.get(
            "/auth/me",
            headers={
                "Authorization": f"Bearer {login.json()['access_token']}"
            },
        )
        assert current_user.status_code == 200
        assert current_user.json()["id"] == registration_data["user"]["id"]

        unauthorized = client.get("/auth/me")
        assert unauthorized.status_code == 401


def test_invalid_credentials_and_password_validation(tmp_path):
    app = create_app(
        database_path=tmp_path / "test_users.db",
        secret_key="test-signing-key-with-at-least-32-bytes",
    )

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
