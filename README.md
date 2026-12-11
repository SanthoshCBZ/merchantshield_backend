# MerchantShield Auth API

A small FastAPI login/register backend with SQLite storage and bearer-token
authentication.

## Run locally (Windows PowerShell)

From the project root:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:JWT_SECRET_KEY = (.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))")
.\.venv\Scripts\python.exe -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

The API is available at `http://127.0.0.1:8000`. Interactive API docs are at
`http://127.0.0.1:8000/docs`. The SQLite database is created as `users.db` in
this folder the first time the app starts. Set a stable, private
`JWT_SECRET_KEY` in the environment for deployments; changing it invalidates
existing tokens.

## Test with Postman

All request bodies below use **Body → raw → JSON** and the
`Content-Type: application/json` header.

### Register

- Method: `POST`
- URL: `http://127.0.0.1:8000/auth/register`
- Body:

```json
{
  "email": "alex@example.com",
  "password": "StrongPass123",
  "full_name": "Alex Smith"
}
```

Success returns `201 Created`, a user object, and an `access_token`.
The password is never included in the response. A repeated email returns
`409 Conflict`; a password shorter than eight characters returns `422`.

### Login

- Method: `POST`
- URL: `http://127.0.0.1:8000/auth/login`
- Body:

```json
{
  "email": "alex@example.com",
  "password": "StrongPass123"
}
```

Success returns `200 OK` with a fresh access token. Incorrect credentials
return `401 Unauthorized`.

### Get the logged-in user

- Method: `GET`
- URL: `http://127.0.0.1:8000/auth/me`
- In **Authorization**, choose **Bearer Token** and paste the
  `access_token` from the register or login response.

The token expires after 60 minutes. Missing, invalid, or expired tokens return
`401 Unauthorized`.

## Run tests

```powershell
py -m pytest
```
