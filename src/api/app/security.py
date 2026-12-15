"""Паролі та токени (розділ 7 SRS, Identity Management).

Прототип:
- паролі хешуються scrypt зі стандартної бібліотеки Python (у цільовій системі — argon2id);
- access-токен — JWT HS256 на 15 хвилин (у цільовій системі — RS256 з ключами в KMS);
- refresh-токен — випадковий рядок на 30 днів у HttpOnly cookie, з ротацією.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time
from typing import Any

import jwt

JWT_SECRET = os.environ.get("JWT_SECRET", "dev-only-secret-change-me-please-32b")
JWT_ALGORITHM = "HS256"
JWT_ISSUER = "sip-story"
ACCESS_TTL_SECONDS = 15 * 60
REFRESH_TTL_SECONDS = 30 * 24 * 3600

_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_b64, digest_b64 = stored.split("$")
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    salt = base64.b64decode(salt_b64)
    expected = base64.b64decode(digest_b64)
    actual = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return hmac.compare_digest(actual, expected)


def password_problems(password: str) -> list[str]:
    """Політика паролів: щонайменше 10 символів, літера і цифра."""
    problems = []
    if len(password) < 10:
        problems.append("Мінімум 10 символів")
    if not any(c.isalpha() for c in password):
        problems.append("Потрібна хоча б одна літера")
    if not any(c.isdigit() for c in password):
        problems.append("Потрібна хоча б одна цифра")
    return problems


def issue_access_token(user_id: str, roles: list[str], cafe_id: str | None = None,
                       now: float | None = None) -> str:
    now = now or time.time()
    payload: dict[str, Any] = {
        "sub": user_id,
        "roles": roles,
        "iss": JWT_ISSUER,
        "iat": int(now),
        "exp": int(now) + ACCESS_TTL_SECONDS,
        "jti": secrets.token_hex(8),
    }
    if cafe_id:
        payload["cafeId"] = cafe_id
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> dict[str, Any]:
    """Кидає jwt.ExpiredSignatureError або jwt.InvalidTokenError.

    Список алгоритмів заданий явно, тож підробка з `alg: none` не пройде (загроза T4).
    """
    return jwt.decode(
        token,
        JWT_SECRET,
        algorithms=[JWT_ALGORITHM],
        issuer=JWT_ISSUER,
        options={"require": ["exp", "sub", "iss"]},
    )


def new_refresh_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """Refresh-токени зберігаємо лише як хеш, щоб витік сховища не давав доступу."""
    return hashlib.sha256(token.encode()).hexdigest()
