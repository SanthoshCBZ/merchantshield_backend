import os
import re
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import jwt
from fastapi import Depends, FastAPI, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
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

from accuracy.catalog import FIELD_BY_KEY
from accuracy.mongo import seed_showcase, showcase_payload
from accuracy.crew import (
    decide_feature,
    decide_improvement,
    deploy_approved,
    develop_feature,
    get_board,
    get_run,
    propose_feature,
    run_midnight,
    seed_crew,
    start_run,
    submit_ops_review,
)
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


AUTH_DATABASE_NAME = "user"
SIGNUP_COLLECTION_NAME = "signup"
LOGIN_COLLECTION_NAME = "login"
SOURCE_DATABASE_DEFAULT = "chargebackzero"

BACKEND_DIR = Path(__file__).resolve().parent


def load_local_env() -> None:
    path = BACKEND_DIR / ".env"
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_local_env()
DATA_DIR = Path(os.getenv("DATA_DIR") or BACKEND_DIR)
STATIC_DIR = Path(os.getenv("STATIC_DIR") or (BACKEND_DIR / "static"))
DEFAULT_DATABASE_PATH = DATA_DIR / "users.db"
DEFAULT_ACCURACY_PATH = DATA_DIR / "accuracy.db"


def cors_origins() -> list[str]:
    extra = [item.strip() for item in (os.getenv("FRONTEND_ORIGINS") or "").split(",") if item.strip()]
    return [
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:5174",
        "http://localhost:5174",
        *extra,
    ]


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


class CrewStartRequest(BaseModel):
    url: str = Field(min_length=8, max_length=500)
    clientId: str | None = Field(default=None, max_length=80)


class OpsReviewRequest(BaseModel):
    fields: dict | None = None
    note: str | None = Field(default=None, max_length=500)


class ImprovementDecisionRequest(BaseModel):
    decision: str = Field(min_length=6, max_length=16)
    note: str | None = Field(default=None, max_length=500)


class FeatureProposeRequest(BaseModel):
    title: str = Field(min_length=4, max_length=160)
    body: str = Field(min_length=8, max_length=800)
    spec: dict | None = None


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


def create_app(
    secret_key: str | None = None,
    database_path: str | Path = DEFAULT_DATABASE_PATH,
    accuracy_database_path: str | Path | None = None,
) -> FastAPI:
    db_path = Path(database_path)
    accuracy_path = (
        Path(accuracy_database_path)
        if accuracy_database_path
        else db_path.with_name("accuracy.db")
    )
    if db_path == DEFAULT_DATABASE_PATH and accuracy_database_path is None:
        accuracy_path = DEFAULT_ACCURACY_PATH

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        signing_key = secret_key or os.getenv("JWT_SECRET_KEY")
        if not signing_key:
            raise RuntimeError("JWT_SECRET_KEY must be set before starting the API.")

        init_store(accuracy_path)
        seed_accuracy(accuracy_path)
        score_historical_on_boot(accuracy_path)
        seed_crew(accuracy_path)
        app.state.mongo = {"connected": False}
        try:
            app.state.mongo = seed_showcase(accuracy_path)
        except Exception as error:
            app.state.mongo = {"connected": False, "reason": str(error)}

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
            app.state.accuracy_path = accuracy_path
            yield
        finally:
            mongo_client.close()

    app = FastAPI(title="WRM Accuracy Analysis API", lifespan=lifespan)

    @app.middleware("http")
    async def serve_spa(request, call_next):
        accept = request.headers.get("accept", "")
        path = request.url.path
        if (
            request.method == "GET"
            and "text/html" in accept
            and STATIC_DIR.exists()
            and (STATIC_DIR / "index.html").exists()
            and path not in {"/docs", "/redoc", "/openapi.json"}
            and not path.startswith("/docs")
        ):
            candidate = STATIC_DIR / path.lstrip("/")
            spa_headers = {"Cache-Control": "no-store", "Vary": "Accept"}
            if path != "/" and candidate.is_file():
                return FileResponse(candidate)
            if Path(path).suffix:
                return await call_next(request)
            return FileResponse(STATIC_DIR / "index.html", headers=spa_headers)
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins(),
        allow_origin_regex=r"https://.*\.(run\.app|vercel\.app)",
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
    def health() -> dict:
        mongo = getattr(app.state, "mongo", {"connected": False})
        return {"status": "ok", "mongo": mongo}

    @app.post("/auth/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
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

    @app.get("/showcase")
    def showcase(user: UserResponse = Depends(authenticated_user)) -> dict:
        try:
            payload = showcase_payload()
        except Exception as error:
            raise HTTPException(status_code=503, detail=f"Mongo showcase is unavailable: {error}") from None
        payload["seed"] = getattr(app.state, "mongo", {})
        return payload

    @app.post("/showcase/seed")
    def showcase_seed(user: UserResponse = Depends(authenticated_user)) -> dict:
        try:
            app.state.mongo = seed_showcase(app.state.accuracy_path)
        except Exception as error:
            raise HTTPException(status_code=503, detail=f"Mongo seed failed: {error}") from None
        return app.state.mongo

    @app.get("/crew")
    def crew_board(user: UserResponse = Depends(authenticated_user)) -> dict:
        return get_board(app.state.accuracy_path)

    @app.post("/crew/runs")
    def crew_start(request: CrewStartRequest, user: UserResponse = Depends(authenticated_user)) -> dict:
        try:
            return start_run(app.state.accuracy_path, request.url, request.clientId)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from None

    @app.get("/crew/runs/{run_id}")
    def crew_run_detail(run_id: str, user: UserResponse = Depends(authenticated_user)) -> dict:
        payload = get_run(app.state.accuracy_path, run_id)
        if not payload:
            raise HTTPException(status_code=404, detail="Unknown crew run")
        return payload

    @app.post("/crew/runs/{run_id}/review")
    def crew_ops_review(
        run_id: str,
        request: OpsReviewRequest,
        user: UserResponse = Depends(authenticated_user),
    ) -> dict:
        try:
            return submit_ops_review(
                app.state.accuracy_path,
                run_id,
                request.fields,
                request.note,
                user.full_name or user.email,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="Unknown crew run") from None
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from None

    @app.post("/crew/midnight")
    def crew_midnight(user: UserResponse = Depends(authenticated_user)) -> dict:
        return run_midnight(app.state.accuracy_path)

    @app.post("/crew/improvements/{improvement_id}/decide")
    def crew_decide(
        improvement_id: str,
        request: ImprovementDecisionRequest,
        user: UserResponse = Depends(authenticated_user),
    ) -> dict:
        try:
            return decide_improvement(
                app.state.accuracy_path,
                improvement_id,
                request.decision,
                request.note,
                user.full_name or user.email,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="Unknown improvement") from None
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from None

    @app.post("/crew/features")
    def crew_propose_feature(
        request: FeatureProposeRequest,
        user: UserResponse = Depends(authenticated_user),
    ) -> dict:
        try:
            return propose_feature(
                app.state.accuracy_path,
                request.title,
                request.body,
                request.spec,
                user.full_name or user.email,
            )
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from None

    @app.post("/crew/features/{feature_id}/decide")
    def crew_decide_feature(
        feature_id: str,
        request: ImprovementDecisionRequest,
        user: UserResponse = Depends(authenticated_user),
    ) -> dict:
        try:
            return decide_feature(
                app.state.accuracy_path,
                feature_id,
                request.decision,
                request.note,
                user.full_name or user.email,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="Unknown feature") from None
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from None

    @app.post("/crew/features/{feature_id}/develop")
    def crew_develop_feature(
        feature_id: str,
        user: UserResponse = Depends(authenticated_user),
    ) -> dict:
        try:
            return develop_feature(
                app.state.accuracy_path,
                feature_id,
                user.full_name or user.email,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="Unknown feature") from None
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from None

    @app.post("/crew/deploy")
    def crew_deploy(user: UserResponse = Depends(authenticated_user)) -> dict:
        try:
            return deploy_approved(app.state.accuracy_path, user.full_name or user.email)
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from None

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

    assets_dir = STATIC_DIR / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa_fallback(full_path: str):
        if STATIC_DIR.exists():
            candidate = STATIC_DIR / full_path
            if full_path and candidate.is_file():
                return FileResponse(candidate)
            if Path(full_path).suffix:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
            index = STATIC_DIR / "index.html"
            if index.exists():
                return FileResponse(index, headers={"Cache-Control": "no-store", "Vary": "Accept"})
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    return app


app = create_app()
