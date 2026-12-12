import os
import re
import sqlite3
import uuid
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

import jwt
from fastapi import Depends, FastAPI, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, field_validator
from pwdlib import PasswordHash

from accuracy.catalog import FIELD_BY_KEY
from accuracy.seed import seed_accuracy
from accuracy.service import (
    export_csv,
    get_angles,
    get_case_detail,
    get_categories,
    get_client_detail,
    get_daily,
    get_field_detail,
    get_fields,
    get_insights,
    get_overview,
    get_window,
    list_cases,
    with_window,
    list_clients,
    list_rows,
    score_historical_on_boot,
    score_pending_cases,
)
from accuracy.store import init_store


BACKEND_DIR = Path(__file__).resolve().parent
DEFAULT_DATABASE_PATH = BACKEND_DIR / "users.db"
DEFAULT_ACCURACY_PATH = BACKEND_DIR / "accuracy.db"
TOKEN_LIFETIME = timedelta(minutes=60)
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
password_hasher = PasswordHash.recommended()
bearer_scheme = HTTPBearer(auto_error=False)
DEMO_EMAIL = "lijo.john@chargebackzero.com"
DEMO_PASSWORD = "Accuracy@2026"


class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=8, max_length=128)
    full_name: str | None = Field(default=None, max_length=100)

    @field_validator("email")
    @classmethod
    def normalize_and_validate_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not EMAIL_PATTERN.fullmatch(normalized):
            raise ValueError("A valid email address is required")
        return normalized


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_and_validate_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not EMAIL_PATTERN.fullmatch(normalized):
            raise ValueError("A valid email address is required")
        return normalized


class UserResponse(BaseModel):
    id: str
    email: str
    full_name: str | None
    created_at: str


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse


@contextmanager
def database_connection(database_path: Path) -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row
    try:
        yield connection
        connection.commit()
    finally:
        connection.close()


def create_app(
    database_path: str | Path = DEFAULT_DATABASE_PATH,
    secret_key: str | None = None,
    accuracy_database_path: str | Path | None = None,
) -> FastAPI:
    db_path = Path(database_path)
    accuracy_path = Path(accuracy_database_path) if accuracy_database_path else db_path.with_name("accuracy.db")
    if Path(database_path) == DEFAULT_DATABASE_PATH and accuracy_database_path is None:
        accuracy_path = DEFAULT_ACCURACY_PATH

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        signing_key = secret_key or os.getenv("JWT_SECRET_KEY") or "dev-wrm-accuracy-signing-key-change-me"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with database_connection(db_path) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    email TEXT NOT NULL UNIQUE,
                    full_name TEXT,
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            existing = connection.execute(
                "SELECT id FROM users WHERE email = ?", (DEMO_EMAIL,)
            ).fetchone()
            if existing is None:
                connection.execute(
                    """
                    INSERT INTO users (id, email, full_name, password_hash, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid.uuid4()),
                        DEMO_EMAIL,
                        "Lijo John",
                        password_hasher.hash(DEMO_PASSWORD),
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
        init_store(accuracy_path)
        seed_accuracy(accuracy_path)
        score_historical_on_boot(accuracy_path)
        app.state.signing_key = signing_key
        app.state.accuracy_path = accuracy_path
        yield

    app = FastAPI(title="WRM Accuracy Analysis API", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def create_access_token(user_id: str) -> str:
        now = datetime.now(timezone.utc)
        return jwt.encode(
            {"sub": user_id, "iat": now, "exp": now + TOKEN_LIFETIME},
            app.state.signing_key,
            algorithm="HS256",
        )

    def public_user(row: sqlite3.Row) -> UserResponse:
        return UserResponse(
            id=row["id"],
            email=row["email"],
            full_name=row["full_name"],
            created_at=row["created_at"],
        )

    def authenticated_user(
        credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    ) -> UserResponse:
        if credentials is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required",
                headers={"WWW-Authenticate": "Bearer"},
            )
        try:
            payload = jwt.decode(
                credentials.credentials,
                app.state.signing_key,
                algorithms=["HS256"],
            )
            user_id = payload.get("sub")
            if not isinstance(user_id, str):
                raise jwt.InvalidTokenError("Token subject is missing")
        except jwt.InvalidTokenError:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired access token",
                headers={"WWW-Authenticate": "Bearer"},
            ) from None

        with database_connection(db_path) as connection:
            row = connection.execute(
                "SELECT id, email, full_name, created_at FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired access token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return public_user(row)

    def analysis_query(
        clientId: str | None = Query(default=None),
        category: str | None = None,
        fieldKind: str | None = None,
        reportKey: str | None = None,
        changed: str | None = None,
        outcome: str | None = None,
        issuesOnly: str | None = None,
        tag: str | None = None,
        q: str | None = None,
        find: str | None = None,
        dateFrom: str | None = None,
        dateTo: str | None = None,
        page: int = 1,
        limit: int = 25,
        days: int = 15,
    ) -> dict:
        return with_window(
            {
                "clientId": clientId,
                "category": category,
                "fieldKind": fieldKind,
                "reportKey": reportKey,
                "changed": changed,
                "outcome": outcome,
                "issuesOnly": issuesOnly,
                "tag": tag,
                "q": q,
                "find": find,
                "dateFrom": dateFrom,
                "dateTo": dateTo,
                "page": page,
                "limit": limit,
                "days": days,
            }
        )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/auth/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
    def register(request: RegisterRequest) -> AuthResponse:
        user_id = str(uuid.uuid4())
        created_at = datetime.now(timezone.utc).isoformat()
        password_hash = password_hasher.hash(request.password)
        try:
            with database_connection(db_path) as connection:
                connection.execute(
                    """
                    INSERT INTO users (id, email, full_name, password_hash, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        user_id,
                        request.email,
                        request.full_name.strip() or None if request.full_name else None,
                        password_hash,
                        created_at,
                    ),
                )
                row = connection.execute(
                    "SELECT id, email, full_name, created_at FROM users WHERE id = ?",
                    (user_id,),
                ).fetchone()
        except sqlite3.IntegrityError:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email already exists",
            ) from None

        return AuthResponse(access_token=create_access_token(user_id), user=public_user(row))

    @app.post("/auth/login", response_model=AuthResponse)
    def login(request: LoginRequest) -> AuthResponse:
        with database_connection(db_path) as connection:
            row = connection.execute(
                """
                SELECT id, email, full_name, password_hash, created_at
                FROM users WHERE email = ?
                """,
                (request.email,),
            ).fetchone()

        if row is None or not password_hasher.verify(request.password, row["password_hash"]):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password",
                headers={"WWW-Authenticate": "Bearer"},
            )

        return AuthResponse(access_token=create_access_token(row["id"]), user=public_user(row))

    @app.get("/auth/me", response_model=UserResponse)
    def get_current_user(user: UserResponse = Depends(authenticated_user)) -> UserResponse:
        return user

    @app.get("/analysis/clients")
    def analysis_clients(user: UserResponse = Depends(authenticated_user)) -> dict:
        return {"clients": list_clients(app.state.accuracy_path)}

    @app.get("/analysis/clients/{client_id}")
    def analysis_client_detail(
        client_id: str,
        user: UserResponse = Depends(authenticated_user),
    ) -> dict:
        payload = get_client_detail(app.state.accuracy_path, client_id)
        if not payload:
            raise HTTPException(status_code=404, detail="Unknown client")
        return payload

    @app.get("/analysis/window")
    def analysis_window(
        clientId: str | None = Query(default=None),
        user: UserResponse = Depends(authenticated_user),
    ) -> dict:
        return get_window(app.state.accuracy_path, clientId)

    @app.get("/analysis/angles")
    def analysis_angles(
        query: dict = Depends(analysis_query),
        user: UserResponse = Depends(authenticated_user),
    ) -> dict:
        return get_angles(app.state.accuracy_path, query)

    @app.get("/analysis/trends")
    def analysis_trends(
        query: dict = Depends(analysis_query),
        user: UserResponse = Depends(authenticated_user),
    ) -> dict:
        return get_daily(app.state.accuracy_path, query)

    @app.get("/analysis/issues")
    def analysis_issues(
        query: dict = Depends(analysis_query),
        user: UserResponse = Depends(authenticated_user),
    ) -> dict:
        return list_rows(app.state.accuracy_path, {**query, "issuesOnly": query.get("issuesOnly") or "1"})

    @app.get("/analysis/cases")
    def analysis_cases(
        query: dict = Depends(analysis_query),
        user: UserResponse = Depends(authenticated_user),
    ) -> dict:
        return list_cases(app.state.accuracy_path, query)

    @app.get("/analysis/cases/{risk_id}")
    def analysis_case_detail(
        risk_id: str,
        user: UserResponse = Depends(authenticated_user),
    ) -> dict:
        payload = get_case_detail(app.state.accuracy_path, risk_id)
        if not payload:
            raise HTTPException(status_code=404, detail="Unknown case")
        return payload

    @app.post("/analysis/score")
    def analysis_score(
        clientId: str | None = Query(default=None),
        user: UserResponse = Depends(authenticated_user),
    ) -> dict:
        return score_pending_cases(app.state.accuracy_path, clientId)

    @app.get("/analysis/overview")
    def analysis_overview(
        query: dict = Depends(analysis_query),
        user: UserResponse = Depends(authenticated_user),
    ) -> dict:
        return get_overview(app.state.accuracy_path, query)

    @app.get("/analysis/categories")
    def analysis_categories(
        query: dict = Depends(analysis_query),
        user: UserResponse = Depends(authenticated_user),
    ) -> dict:
        return {"categories": get_categories(app.state.accuracy_path, query)}

    @app.get("/analysis/fields")
    def analysis_fields(
        query: dict = Depends(analysis_query),
        user: UserResponse = Depends(authenticated_user),
    ) -> dict:
        return {"fields": get_fields(app.state.accuracy_path, query)}

    @app.get("/analysis/insights")
    def analysis_insights(
        query: dict = Depends(analysis_query),
        user: UserResponse = Depends(authenticated_user),
    ) -> dict:
        return get_insights(app.state.accuracy_path, query)

    @app.get("/analysis/fields/{report_key}")
    def analysis_field_detail(
        report_key: str,
        query: dict = Depends(analysis_query),
        user: UserResponse = Depends(authenticated_user),
    ) -> dict:
        if report_key not in FIELD_BY_KEY:
            raise HTTPException(status_code=404, detail="Unknown designed category field")
        return get_field_detail(app.state.accuracy_path, report_key, query)

    @app.get("/analysis/fields/{report_key}/rows")
    def analysis_field_rows(
        report_key: str,
        query: dict = Depends(analysis_query),
        user: UserResponse = Depends(authenticated_user),
    ) -> dict:
        if report_key not in FIELD_BY_KEY:
            raise HTTPException(status_code=404, detail="Unknown designed category field")
        return list_rows(app.state.accuracy_path, {**query, "reportKey": report_key})

    @app.get("/analysis/export")
    def analysis_export(
        query: dict = Depends(analysis_query),
        user: UserResponse = Depends(authenticated_user),
    ) -> PlainTextResponse:
        csv_text = export_csv(app.state.accuracy_path, query)
        filename = f"wrm-accuracy-{query.get('reportKey') or 'issues'}.csv"
        return PlainTextResponse(
            csv_text,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    return app


app = create_app()
