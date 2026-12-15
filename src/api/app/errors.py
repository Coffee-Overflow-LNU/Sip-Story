"""Єдиний формат помилок: RFC 7807 Problem Details + поля `code` і `traceId`.

Див. docs/05-error-handling/README.md, розділ 9.
"""
from __future__ import annotations

import uuid
from typing import Any

ERROR_TYPE_BASE = "https://sip-story.app/errors/"


class AppError(Exception):
    """Помилка, яку код кидає свідомо. Глобальний обробник перетворює її на problem+json."""

    def __init__(
        self,
        status: int,
        code: str,
        title: str,
        detail: str | None = None,
        errors: list[dict[str, str]] | None = None,
        headers: dict[str, str] | None = None,
        **extra: Any,
    ) -> None:
        super().__init__(f"{status} {code}: {title}")
        self.status = status
        self.code = code
        self.title = title
        self.detail = detail
        self.errors = errors
        self.headers = headers or {}
        self.extra = extra


def new_trace_id() -> str:
    return uuid.uuid4().hex[:16]


def problem(
    status: int,
    code: str,
    title: str,
    *,
    detail: str | None = None,
    instance: str | None = None,
    trace_id: str | None = None,
    errors: list[dict[str, str]] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "type": ERROR_TYPE_BASE + code.lower().replace("_", "-"),
        "title": title,
        "status": status,
        "code": code,
    }
    if detail:
        body["detail"] = detail
    if instance:
        body["instance"] = instance
    body["traceId"] = trace_id or new_trace_id()
    # errors[] лише для 400/422 (правило з розділу 9.1)
    if errors and status in (400, 422):
        body["errors"] = errors
    for key, value in extra.items():
        if value is not None:
            body[key] = value
    return body


# --- Зручні конструктори для частих помилок ---------------------------------

def not_found(code: str = "NOT_FOUND", title: str = "Не знайдено", detail: str | None = None) -> AppError:
    return AppError(404, code, title, detail)


def forbidden(code: str = "FORBIDDEN_ROLE", title: str = "Недостатньо прав", detail: str | None = None) -> AppError:
    return AppError(403, code, title, detail)


def unauthenticated(code: str = "UNAUTHENTICATED", title: str = "Потрібно увійти") -> AppError:
    return AppError(401, code, title, headers={"WWW-Authenticate": "Bearer"})


def unprocessable(code: str, title: str, field: str | None = None, message: str | None = None,
                  detail: str | None = None) -> AppError:
    errors = [{"field": field, "code": code, "message": message or title}] if field else None
    return AppError(422, code, title, detail, errors)


def version_conflict(current_version: int) -> AppError:
    return AppError(
        409,
        "VERSION_CONFLICT",
        "Ресурс змінено",
        "Хтось змінив ці дані раніше. Оновіть сторінку.",
        currentVersion=current_version,
    )


# --- Розмежування 400 і 422 для помилок валідації Pydantic ------------------

def classify_validation_errors(raw_errors: list[dict[str, Any]]) -> tuple[str, list[dict[str, str]]]:
    """Повертає (code, errors[]) для відповіді 400.

    Бізнес-правила (діапазони, довжини) перевіряються в коді й дають 422.
    Сюди потрапляють лише проблеми з формою запиту: зламаний JSON, не той тип, немає поля.
    """
    code = "VALIDATION_FAILED"
    items: list[dict[str, str]] = []
    for err in raw_errors:
        err_type = str(err.get("type", ""))
        loc = [str(p) for p in err.get("loc", ()) if p not in ("body", "query", "path", "header")]
        field = ".".join(loc) or "body"
        if err_type == "json_invalid":
            code = "MALFORMED_JSON"
            items.append({"field": "body", "code": "MALFORMED_JSON", "message": "Тіло запиту не є коректним JSON"})
            continue
        if err_type == "missing":
            if "idempotency-key" in field.lower():
                code = "MISSING_IDEMPOTENCY_KEY"
            items.append({"field": field, "code": "REQUIRED", "message": "Поле обов'язкове"})
        elif err_type.endswith("_type") or err_type.endswith("_parsing") or err_type == "model_attributes_type":
            items.append({"field": field, "code": "WRONG_TYPE", "message": "Неправильний тип значення"})
        elif err_type in ("literal_error", "enum"):
            items.append({"field": field, "code": "UNKNOWN_VALUE", "message": "Недопустиме значення"})
        else:
            items.append({"field": field, "code": err_type.upper() or "INVALID", "message": str(err.get("msg", ""))})
    return code, items
