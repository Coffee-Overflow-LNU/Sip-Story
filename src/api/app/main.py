"""Sip-Story API — прототип.

Запуск: uvicorn app.main:app --reload (з папки src/api).
Swagger UI: /docs. Сторінки: /.
"""
from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path
from typing import Any, Literal

import jwt
from fastapi import Depends, FastAPI, File, Header, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import seed, security
from .errors import AppError, classify_validation_errors, forbidden, new_trace_id, problem, unauthenticated
from .ratelimit import AI_SEARCH, GENERAL, LOGIN, TokenBucketLimiter
from .store import Store, User, etag, parse_if_match

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("sip-story")

API = "/api/v1"
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").lower() == "true"
WEB_DIR = Path(__file__).resolve().parent.parent / "web"

class Problem(BaseModel):
    """RFC 7807 Problem Details + розширення Sip-Story."""
    type: str
    title: str
    status: int
    code: str
    detail: str | None = None
    instance: str | None = None
    traceId: str
    errors: list[dict[str, str]] | None = None


_P = {"model": Problem, "content": {"application/problem+json": {}}}
COMMON_ERRORS: dict[int | str, dict[str, Any]] = {
    400: {**_P, "description": "Некоректний запит: JSON, типи, обов'язкові поля (VALIDATION_FAILED, MALFORMED_JSON)"},
    401: {**_P, "description": "Немає або прострочений токен (UNAUTHENTICATED, TOKEN_EXPIRED)"},
    403: {**_P, "description": "Недостатньо прав (FORBIDDEN_ROLE, NOT_RESOURCE_OWNER, ACCOUNT_SUSPENDED)"},
    404: {**_P, "description": "Ресурс не знайдено"},
    409: {**_P, "description": "Конфлікт: дублікат, застаріла версія (If-Match), повторний Idempotency-Key"},
    422: {**_P, "description": "Порушено бізнес-правило"},
    429: {**_P, "description": "Перевищено ліміт запитів, див. Retry-After"},
}

app = FastAPI(
    responses=COMMON_ERRORS,
    title="Sip-Story API",
    version="0.1.0",
    summary="Every book deserves its own coffee.",
    description="Прототип: дані в пам'яті, скидаються після перезапуску. "
                "Усі помилки — RFC 7807 (`application/problem+json`) з полями `code` і `traceId`. "
                "Демо-акаунти — у README.",
)
store = Store()
limiter = TokenBucketLimiter()


# --- Трасування і rate limiting ---------------------------------------------------

def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _token_subject(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        return None
    try:
        return str(security.decode_access_token(auth[7:].strip())["sub"])
    except jwt.PyJWTError:
        return None


def _problem_response(request: Request, status: int, code: str, title: str,
                      headers: dict[str, str] | None = None, **kw: Any) -> JSONResponse:
    trace_id = getattr(request.state, "trace_id", None) or new_trace_id()
    body = problem(status, code, title, instance=request.url.path, trace_id=trace_id, **kw)
    return JSONResponse(body, status_code=status, media_type="application/problem+json",
                        headers={**(headers or {}), "X-Trace-Id": trace_id})


@app.middleware("http")
async def trace_and_limit(request: Request, call_next):
    request.state.trace_id = request.headers.get("x-trace-id") or new_trace_id()
    path = request.url.path
    if path.startswith(API):
        ip = _client_ip(request)
        subject = _token_subject(request)
        checks = [(GENERAL, subject or f"ip:{ip}", "RATE_LIMIT_EXCEEDED", "Забагато запитів")]
        if path == f"{API}/auth/login" and request.method == "POST":
            checks.append((LOGIN, ip, "TOO_MANY_LOGIN_ATTEMPTS", "Забагато спроб входу"))
        if path == f"{API}/recommendations/plot-search" and request.method == "POST":
            checks.append((AI_SEARCH, subject or f"ip:{ip}", "AI_SEARCH_QUOTA_EXCEEDED",
                           "Квоту AI-пошуку вичерпано"))
        for limit, key, code, title in checks:
            allowed, retry_after = limiter.hit(limit, key)
            if not allowed:
                return _problem_response(request, 429, code, title, headers={"Retry-After": str(retry_after)},
                                         detail=f"Спробуйте знову через {retry_after} с")
    response = await call_next(request)
    response.headers["X-Trace-Id"] = request.state.trace_id
    return response


# --- Обробники помилок -------------------------------------------------------------

@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError):
    return _problem_response(request, exc.status, exc.code, exc.title, headers=exc.headers,
                             detail=exc.detail, errors=exc.errors, **exc.extra)


@app.exception_handler(RequestValidationError)
async def validation_handler(request: Request, exc: RequestValidationError):
    code, errors = classify_validation_errors(list(exc.errors()))
    title = {"MALFORMED_JSON": "Тіло запиту не є коректним JSON",
             "MISSING_IDEMPOTENCY_KEY": "Відсутній Idempotency-Key"}.get(code, "Некоректний запит")
    return _problem_response(request, 400, code, title, errors=errors)


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request: Request, exc: StarletteHTTPException):
    if exc.status_code == 404:
        return _problem_response(request, 404, "NOT_FOUND", "Не знайдено")
    if exc.status_code == 405:
        return _problem_response(request, 405, "METHOD_NOT_ALLOWED", "Метод не підтримується")
    return _problem_response(request, exc.status_code, "HTTP_ERROR", str(exc.detail))


@app.exception_handler(Exception)
async def unhandled_handler(request: Request, exc: Exception):
    # Деталі збою лише в лог, назовні — тільки traceId (NFR-09, розділ 9.5)
    log.exception("Unhandled error, traceId=%s", getattr(request.state, "trace_id", "?"))
    return _problem_response(request, 500, "INTERNAL_ERROR", "Внутрішня помилка сервера")


# --- Автентифікація ------------------------------------------------------------------

def optional_user(authorization: str | None = Header(default=None)) -> User | None:
    if not authorization:
        return None
    if not authorization.lower().startswith("bearer "):
        raise unauthenticated()
    try:
        claims = security.decode_access_token(authorization[7:].strip())
    except jwt.ExpiredSignatureError as exc:
        raise AppError(401, "TOKEN_EXPIRED", "Термін дії токена минув",
                       headers={"WWW-Authenticate": "Bearer"}) from exc
    except jwt.PyJWTError as exc:
        raise unauthenticated() from exc
    user = store.get_user(str(claims["sub"]))
    if user.suspended:
        raise forbidden("ACCOUNT_SUSPENDED", "Акаунт заблоковано")
    return user


def current_user(user: User | None = Depends(optional_user)) -> User:
    if user is None:
        raise unauthenticated()
    return user


def admin_user(user: User = Depends(current_user)) -> User:
    if "admin" not in user.roles:
        raise forbidden("FORBIDDEN_ROLE", "Потрібна роль адміністратора")
    return user


def user_json(u: User) -> dict[str, Any]:
    return {"id": u.id, "email": u.email, "displayName": u.display_name, "roles": u.roles, "cafeId": u.cafe_id}


def _tokens_response(user: User, response: Response, refresh: str) -> dict[str, Any]:
    response.set_cookie("refresh_token", refresh, max_age=security.REFRESH_TTL_SECONDS, httponly=True,
                        secure=COOKIE_SECURE, samesite="strict", path=f"{API}/auth")
    return {
        "accessToken": security.issue_access_token(user.id, user.roles, user.cafe_id),
        "expiresIn": security.ACCESS_TTL_SECONDS,
        "tokenType": "Bearer",
        "user": user_json(user),
    }


# --- Моделі запитів (лише типи; бізнес-правила перевіряє store і повертає 422) -------

class RegisterRequest(BaseModel):
    email: str
    password: str
    displayName: str


class LoginRequest(BaseModel):
    email: str
    password: str


class ShelfItemUpdate(BaseModel):
    status: Literal["WANT_TO_READ", "READING", "READ"]
    coffeeNote: str | None = None


class ReviewCreate(BaseModel):
    rating: int
    body: str | None = None
    coffeeId: str | None = None


class ReviewUpdate(BaseModel):
    rating: int | None = None
    body: str | None = None


class ModerationDecision(BaseModel):
    decision: Literal["APPROVE", "HIDE"]
    reason: str | None = None


class PlotSearchRequest(BaseModel):
    query: str
    limit: int = 10


class MenuItemUpdate(BaseModel):
    available: bool
    price: float | None = None


class ReadingProgressIn(BaseModel):
    cfi: str
    percent: float
    deviceId: str | None = None


class PairingRuleUpdate(BaseModel):
    genreId: str | None = None
    moodId: str | None = None
    coffeeId: str
    priority: int | None = None


# --- Службові --------------------------------------------------------------------------

@app.get("/health", tags=["Service"])
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get(f"{API}/dictionaries", tags=["Books"], summary="Жанри, настрої та кава для фільтрів")
def dictionaries() -> dict[str, Any]:
    as_list = lambda d: [{"id": k, "name": v} for k, v in d.items()]  # noqa: E731
    return {"genres": as_list(seed.GENRES), "moods": as_list(seed.MOODS), "coffees": as_list(seed.COFFEES)}


# --- Auth ----------------------------------------------------------------------------------

@app.post(f"{API}/auth/register", tags=["Auth"], status_code=201, summary="Реєстрація (FR-01)")
def register(body: RegisterRequest, response: Response) -> dict[str, Any]:
    user = store.register(body.email, body.password, body.displayName)
    return _tokens_response(user, response, store.open_session(user))


@app.post(f"{API}/auth/login", tags=["Auth"], summary="Вхід (FR-01)")
def login(body: LoginRequest, response: Response) -> dict[str, Any]:
    user = store.authenticate(body.email, body.password)
    return _tokens_response(user, response, store.open_session(user))


@app.post(f"{API}/auth/refresh", tags=["Auth"], summary="Оновити access-токен (ротація refresh)")
def refresh(request: Request, response: Response) -> dict[str, Any]:
    user, new_refresh = store.rotate_refresh(request.cookies.get("refresh_token"))
    return _tokens_response(user, response, new_refresh)


@app.post(f"{API}/auth/logout", tags=["Auth"], status_code=204, summary="Вихід")
def logout() -> Response:
    response = Response(status_code=204)
    response.delete_cookie("refresh_token", path=f"{API}/auth")
    return response


@app.get(f"{API}/me", tags=["Auth"], summary="Поточний користувач")
def me(user: User = Depends(current_user)) -> dict[str, Any]:
    return user_json(user)


# --- Books --------------------------------------------------------------------------------

@app.get(f"{API}/books", tags=["Books"], summary="Каталог із фільтром за жанром і настроєм (FR-08)")
def list_books(genre: str | None = None, mood: str | None = None,
               page: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    return store.list_books(genre, mood, page, pageSize)


@app.get(API + "/books/{bookId}", tags=["Books"], summary="Картка книжки")
def get_book(bookId: str) -> dict[str, Any]:
    return store.book_json(store.get_book(bookId))


@app.get(API + "/books/{bookId}/pairing", tags=["Books"], summary="Кавова пара до книжки (FR-05)")
def get_pairing(bookId: str) -> dict[str, Any]:
    return store.pairing(bookId)


# --- Shelves -------------------------------------------------------------------------------

@app.get(f"{API}/me/shelves", tags=["Shelves"], summary="Мої полиці")
def my_shelves(user: User = Depends(current_user)) -> list[dict[str, Any]]:
    return store.list_shelf(user.id)


@app.put(API + "/me/shelves/{bookId}", tags=["Shelves"], summary="Додати або перемістити книжку (FR-02)",
         responses={201: {"description": "Додано"}})
def upsert_shelf(bookId: str, body: ShelfItemUpdate, response: Response,
                 if_match: str | None = Header(default=None, alias="If-Match"),
                 user: User = Depends(current_user)) -> dict[str, Any]:
    item, created = store.upsert_shelf(user.id, bookId, body.status, body.coffeeNote, parse_if_match(if_match))
    response.status_code = 201 if created else 200
    response.headers["ETag"] = etag(item.version)
    return store.shelf_json(item)


@app.delete(API + "/me/shelves/{bookId}", tags=["Shelves"], status_code=204, summary="Прибрати з полиці")
def delete_shelf(bookId: str, if_match: str | None = Header(default=None, alias="If-Match"),
                 user: User = Depends(current_user)) -> Response:
    store.delete_shelf(user.id, bookId, parse_if_match(if_match))
    return Response(status_code=204)


# --- Reviews -------------------------------------------------------------------------------

@app.get(API + "/books/{bookId}/reviews", tags=["Reviews"], summary="Відгуки до книжки")
def list_reviews(bookId: str) -> list[dict[str, Any]]:
    return store.list_reviews(bookId)


@app.post(API + "/books/{bookId}/reviews", tags=["Reviews"], status_code=201,
          summary="Створити оцінку й відгук (FR-03, FR-04)")
def create_review(bookId: str, body: ReviewCreate, response: Response,
                  idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
                  user: User = Depends(current_user)):
    payload = {"bookId": bookId, **body.model_dump()}
    if idempotency_key:
        saved = store.idempotent_lookup(user.id, "review", idempotency_key, payload)
        if saved:
            return JSONResponse(saved.body, status_code=saved.status, headers={"Idempotent-Replayed": "true"})
    review = store.create_review(user, bookId, body.rating, body.body, body.coffeeId)
    data = store.review_json(review)
    if idempotency_key:
        store.idempotent_save(user.id, "review", idempotency_key, payload, 201, data)
    response.headers["ETag"] = etag(review.version)
    return data


@app.patch(API + "/reviews/{reviewId}", tags=["Reviews"], summary="Редагувати власний відгук")
def update_review(reviewId: str, body: ReviewUpdate, response: Response,
                  if_match: str | None = Header(default=None, alias="If-Match"),
                  user: User = Depends(current_user)) -> dict[str, Any]:
    review = store.update_review(user, reviewId, body.rating, body.body, parse_if_match(if_match))
    response.headers["ETag"] = etag(review.version)
    return store.review_json(review)


# --- Recommendations -----------------------------------------------------------------------

@app.post(f"{API}/recommendations/plot-search", tags=["Recommendations"],
          summary="Пошук книжок за описом сюжету (FR-09)")
def plot_search(body: PlotSearchRequest, user: User = Depends(current_user)) -> dict[str, Any]:
    return store.plot_search(body.query, body.limit)


# --- Cafes --------------------------------------------------------------------------------

@app.get(f"{API}/cafes", tags=["Cafes"], summary="Кав'ярні Львова з потрібною кавою (FR-06)")
def list_cafes(coffeeId: str | None = None, openNow: bool = False, bbox: str | None = None) -> list[dict[str, Any]]:
    return store.list_cafes(coffeeId, openNow, bbox)


@app.get(API + "/cafes/{cafeId}", tags=["Cafes"], summary="Картка кав'ярні (FR-07)")
def get_cafe(cafeId: str, response: Response) -> dict[str, Any]:
    cafe = store.get_cafe(cafeId)
    response.headers["ETag"] = etag(cafe.version)
    return store.cafe_json(cafe)


@app.put(API + "/cafes/{cafeId}/menu/{coffeeId}", tags=["Cafes"], summary="Партнер змінює меню (FR-13)")
def upsert_menu(cafeId: str, coffeeId: str, body: MenuItemUpdate, response: Response,
                if_match: str | None = Header(default=None, alias="If-Match"),
                user: User = Depends(current_user)) -> dict[str, Any]:
    item = store.upsert_menu_item(user, cafeId, coffeeId, body.available, body.price, parse_if_match(if_match))
    response.headers["ETag"] = etag(item.version)
    return store.menu_json(item)


# --- Reader --------------------------------------------------------------------------------

@app.post(f"{API}/me/files", tags=["Reader"], status_code=202, summary="Завантажити власний EPUB (FR-12)")
async def upload_file(file: UploadFile = File(...),
                      idempotency_key: str = Header(alias="Idempotency-Key"),
                      user: User = Depends(current_user)):
    content = await file.read()
    payload = {"name": file.filename, "size": len(content), "sha": hashlib.sha256(content).hexdigest()}
    saved = store.idempotent_lookup(user.id, "file", idempotency_key, payload)
    if saved:
        return JSONResponse(saved.body, status_code=saved.status, headers={"Idempotent-Replayed": "true"})
    f = store.add_file(user, file.filename or "book.epub", content)
    data = store.file_json(f)
    store.idempotent_save(user.id, "file", idempotency_key, payload, 202, data)
    return data


@app.get(f"{API}/me/files", tags=["Reader"], summary="Мої файли")
def my_files(user: User = Depends(current_user)) -> list[dict[str, Any]]:
    return [store.file_json(f) for f in store.files.values() if f.owner_id == user.id]


@app.get(API + "/me/files/{fileId}", tags=["Reader"], summary="Статус перевірки файлу")
def get_file(fileId: str, user: User = Depends(current_user)) -> dict[str, Any]:
    return store.file_json(store.get_file(user, fileId))


@app.put(API + "/me/progress/{bookId}", tags=["Reader"], summary="Зберегти позицію читання (FR-10)")
def save_progress(bookId: str, body: ReadingProgressIn, user: User = Depends(current_user)) -> dict[str, Any]:
    p = store.save_progress(user, bookId, body.cfi, body.percent, body.deviceId)
    return {"cfi": p.cfi, "percent": p.percent, "deviceId": p.device_id, "updatedAt": p.updated_at}


# --- Admin --------------------------------------------------------------------------------

@app.get(f"{API}/admin/pairing-rules", tags=["Admin"], summary="Правила підбору кави")
def list_rules(_: User = Depends(admin_user)) -> list[dict[str, Any]]:
    return store.list_rules()


@app.put(API + "/admin/pairing-rules/{ruleId}", tags=["Admin"], summary="Змінити правило (FR-14, OCC)")
def update_rule(ruleId: str, body: PairingRuleUpdate, response: Response,
                if_match: str = Header(alias="If-Match"), _: User = Depends(admin_user)) -> dict[str, Any]:
    expected = parse_if_match(if_match)
    rule = store.update_rule(ruleId, body.genreId, body.moodId, body.coffeeId, body.priority, expected)
    response.headers["ETag"] = etag(rule.version)
    return store.rule_json(rule)


@app.get(f"{API}/admin/reviews", tags=["Admin"], summary="Відгуки на модерацію")
def pending_reviews(status: Literal["PENDING", "APPROVED", "HIDDEN"] = "PENDING",
                    _: User = Depends(admin_user)) -> list[dict[str, Any]]:
    return [store.review_json(r) for r in store.reviews.values() if r.moderation == status]


@app.post(API + "/admin/reviews/{reviewId}/moderation", tags=["Admin"], summary="Модерувати відгук (FR-14)")
def moderate(reviewId: str, body: ModerationDecision, _: User = Depends(admin_user)) -> dict[str, Any]:
    return store.review_json(store.moderate(reviewId, body.decision, body.reason))


@app.api_route(API + "/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
def api_not_found(path: str) -> None:
    """Невідомий шлях під /api повертає JSON 404, а не HTML-сторінку."""
    raise AppError(404, "NOT_FOUND", "Не знайдено", f"Немає ендпоїнта /{path}")


# --- Вебсторінки ----------------------------------------------------------------------------
# Монтується останнім, щоб не перехоплювати /api, /docs і /health.
if WEB_DIR.is_dir():
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
