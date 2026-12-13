import os
import re
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, field_validator
from pwdlib import PasswordHash
from pymongo import ASCENDING, MongoClient
from pymongo.collection import Collection
from pymongo.errors import DuplicateKeyError

from comparison_api import comparison_router
from comparison_jobs import compare_batch
from merchantai_source import (
    PROCESSED_COLLECTION,
    RAW_COLLECTION,
    REPORT_COLLECTION,
    RESULT_COLLECTION,
)


AUTH_DATABASE_NAME = "user"
SIGNUP_COLLECTION_NAME = "signup"
LOGIN_COLLECTION_NAME = "login"
SOURCE_DATABASE_DEFAULT = "chargebackzero"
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


def create_app(secret_key: str | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        signing_key = secret_key or os.getenv("JWT_SECRET_KEY")
        if not signing_key:
            raise RuntimeError("JWT_SECRET_KEY must be set before starting the API.")

        mongo_uri = os.getenv(
            "MERCHANTAI_MONGO_URI", "mongodb://localhost:27017"
        )
        source_database_name = os.getenv(
            "MERCHANTAI_SOURCE_DATABASE", SOURCE_DATABASE_DEFAULT
        )
        mongo_client = MongoClient(mongo_uri, serverSelectionTimeoutMS=5000)
        try:
            auth_database = mongo_client[AUTH_DATABASE_NAME]
            signup_collection: Collection[dict[str, Any]] = auth_database[
                SIGNUP_COLLECTION_NAME
            ]
            login_collection: Collection[dict[str, Any]] = auth_database[
                LOGIN_COLLECTION_NAME
            ]
            signup_collection.create_index("email", unique=True)
            login_collection.create_index(
                [("user_id", ASCENDING), ("logged_in_at", -1)]
            )
            source_database = mongo_client[source_database_name]
            raw_collection = source_database[RAW_COLLECTION]
            report_collection = source_database[REPORT_COLLECTION]
            output_database = auth_database
            processed_collection = output_database[PROCESSED_COLLECTION]
            result_collection = output_database[RESULT_COLLECTION]
            raw_collection.create_index([
                ("caseId", ASCENDING),
                ("riskId", ASCENDING),
                ("tag", ASCENDING),
            ])
            report_collection.create_index([
                ("reportStatus", ASCENDING),
                ("_id", ASCENDING),
            ])
            result_collection.create_index([
                ("owner_id", ASCENDING),
                ("batch_id", ASCENDING),
                ("_id", ASCENDING),
            ])
            processed_collection.create_index([
                ("owner_id", ASCENDING),
                ("source_report_id", ASCENDING),
            ], unique=True)
            app.state.signing_key = signing_key
            app.state.signup_collection = signup_collection
            app.state.login_collection = login_collection
            app.state.comparison_collection = result_collection
            app.state.raw_collection = raw_collection
            app.state.report_collection = report_collection
            app.state.processed_collection = processed_collection
            yield
        finally:
            mongo_client.close()

    app = FastAPI(title="MerchantShield Auth API", lifespan=lifespan)

    def create_access_token(user_id: str) -> str:
        now = datetime.now(timezone.utc)
        return jwt.encode(
            {"sub": user_id, "iat": now, "exp": now + TOKEN_LIFETIME},
            app.state.signing_key,
            algorithm="HS256",
        )

    def public_user(document: dict[str, Any]) -> UserResponse:
        return UserResponse(
            id=document["_id"],
            email=document["email"],
            full_name=document.get("full_name"),
            created_at=document["created_at"],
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

        user = app.state.signup_collection.find_one(
            {"_id": user_id},
            {"_id": 1, "email": 1, "full_name": 1, "created_at": 1},
        )
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired access token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return public_user(user)

    @app.post(
        "/auth/register",
        response_model=AuthResponse,
        status_code=status.HTTP_201_CREATED,
    )
    def register(request: RegisterRequest) -> AuthResponse:
        user_id = str(uuid.uuid4())
        created_at = datetime.now(timezone.utc).isoformat()
        user = {
            "_id": user_id,
            "email": request.email,
            "full_name": request.full_name.strip() or None
            if request.full_name
            else None,
            "password_hash": password_hasher.hash(request.password),
            "created_at": created_at,
        }
        try:
            app.state.signup_collection.insert_one(user)
        except DuplicateKeyError:
            if app.state.signup_collection.find_one(
                {"email": request.email}, {"_id": 1}
            ) is None:
                raise
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email already exists",
            ) from None

        return AuthResponse(
            access_token=create_access_token(user_id),
            user=public_user(user),
        )

    @app.post("/auth/login", response_model=AuthResponse)
    def login(request: LoginRequest) -> AuthResponse:
        user = app.state.signup_collection.find_one({"email": request.email})
        if user is None or not password_hasher.verify(
            request.password, user["password_hash"]
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password",
                headers={"WWW-Authenticate": "Bearer"},
            )

        app.state.login_collection.insert_one({
            "user_id": user["_id"],
            "logged_in_at": datetime.now(timezone.utc),
        })
        return AuthResponse(
            access_token=create_access_token(user["_id"]),
            user=public_user(user),
        )

    app.include_router(
        comparison_router(
            lambda: app.state.comparison_collection,
            lambda owner_id, batch_size: compare_batch(
                app.state.raw_collection,
                app.state.report_collection,
                app.state.comparison_collection,
                app.state.processed_collection,
                owner_id,
                batch_size,
            ),
            authenticated_user,
        )
    )
    return app


app = create_app()
