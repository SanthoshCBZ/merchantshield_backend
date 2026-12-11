import os
import re
import sqlite3
import uuid
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

import jwt
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, field_validator
from pwdlib import PasswordHash

from comparison_api import comparison_router
from comparison_store import initialize_comparisons


BACKEND_DIR = Path(__file__).resolve().parent
DEFAULT_DATABASE_PATH = Path(os.getenv("MERCHANTSHIELD_DATABASE", BACKEND_DIR / "users.db"))
TOKEN_LIFETIME = timedelta(minutes=60)
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
password_hasher = PasswordHash.recommended()
bearer_scheme = HTTPBearer(auto_error=False)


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
) -> FastAPI:
    db_path = Path(database_path)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        signing_key = secret_key or os.getenv("JWT_SECRET_KEY")
        if not signing_key:
            raise RuntimeError(
                "JWT_SECRET_KEY must be set before starting the API."
            )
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
            initialize_comparisons(connection)
        app.state.signing_key = signing_key
        yield

    app = FastAPI(title="MerchantShield API", lifespan=lifespan)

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

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post(
        "/auth/register",
        response_model=AuthResponse,
        status_code=status.HTTP_201_CREATED,
    )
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
                        request.full_name.strip() or None
                        if request.full_name
                        else None,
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

        return AuthResponse(
            access_token=create_access_token(user_id),
            user=public_user(row),
        )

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

        if row is None or not password_hasher.verify(
            request.password, row["password_hash"]
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password",
                headers={"WWW-Authenticate": "Bearer"},
            )

        return AuthResponse(
            access_token=create_access_token(row["id"]),
            user=public_user(row),
        )

    @app.get("/auth/me", response_model=UserResponse)
    def get_current_user(
        user: UserResponse = Depends(authenticated_user),
    ) -> UserResponse:
        return user

    app.include_router(
        comparison_router(lambda: database_connection(db_path), authenticated_user)
    )
    return app


app = create_app()
