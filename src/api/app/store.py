"""Доменна логіка прототипу зі сховищем у пам'яті.

Правила, перевірки й коди помилок тут ті самі, що описані в документації; у цільовій системі
дані живуть у PostgreSQL (схема на сервіс), а замість блокування процесу працюють транзакції БД.
Модуль не залежить від FastAPI, тож його можна тестувати окремо.
"""
from __future__ import annotations

import copy
import hashlib
import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from . import security, seed
from .errors import AppError, forbidden, not_found, unprocessable, version_conflict
from .search import PlotIndex

KYIV = ZoneInfo("Europe/Kyiv")

SHELF_STATUSES = ("WANT_TO_READ", "READING", "READ")
# Дозволені переходи з діаграми станів (docs/04-architecture, розділ 8.3)
SHELF_TRANSITIONS = {
    "WANT_TO_READ": {"READING"},
    "READING": {"READ", "WANT_TO_READ"},
    "READ": {"READING"},
}
SHELF_NAMES = {"WANT_TO_READ": "«Хочу прочитати»", "READING": "«Читаю»", "READ": "«Прочитано»"}
MAX_REVIEW_LENGTH = 5000
MAX_FILE_BYTES = 50 * 1024 * 1024


# --- Сутності -----------------------------------------------------------------

@dataclass
class User:
    id: str
    email: str
    display_name: str
    password_hash: str
    roles: list[str]
    cafe_id: str | None = None
    suspended: bool = False


@dataclass
class Book:
    id: str
    title: str
    author: str
    year: int
    genre: str
    moods: list[str]
    description: str
    public_domain: bool = True


@dataclass
class PairingRule:
    id: str
    genre_id: str | None
    mood_id: str | None
    coffee_id: str
    priority: int
    version: int = 1


@dataclass
class MenuItem:
    coffee_id: str
    price: float
    available: bool = True
    version: int = 1


@dataclass
class Cafe:
    id: str
    name: str
    address: str
    lat: float
    lon: float
    opening_hours: dict[str, str]
    menu: dict[str, MenuItem]
    version: int = 1


@dataclass
class ShelfItem:
    user_id: str
    book_id: str
    status: str
    started_at: str | None = None
    finished_at: str | None = None
    coffee_note: str | None = None
    version: int = 1


@dataclass
class Review:
    id: str
    book_id: str
    author_id: str
    rating: int
    body: str
    coffee_id: str | None
    created_at: str
    moderation: str = "PENDING"
    moderation_reason: str | None = None
    version: int = 1


@dataclass
class UserFile:
    id: str
    owner_id: str
    file_name: str
    size_bytes: int
    sha256: str
    scan_status: str = "PENDING"
    content: bytes = field(default=b"", repr=False)


@dataclass
class Progress:
    cfi: str
    percent: float
    device_id: str | None
    updated_at: str


@dataclass
class IdempotentResult:
    request_hash: str
    status: int
    body: dict[str, Any]


def _now_iso() -> str:
    return datetime.now(KYIV).isoformat(timespec="seconds")


def parse_if_match(value: str | None) -> int | None:
    """`"v7"`, `W/"v7"`, `v7` або `7` → 7. Порожньо → None."""
    if not value:
        return None
    v = value.strip()
    if v.startswith("W/"):
        v = v[2:]
    v = v.strip('"').lstrip("v")
    try:
        return int(v)
    except ValueError as exc:
        raise AppError(400, "VALIDATION_FAILED", "Некоректний заголовок If-Match",
                       errors=[{"field": "If-Match", "code": "WRONG_FORMAT",
                                "message": "Очікується ETag, наприклад \"v7\""}]) from exc


def etag(version: int) -> str:
    return f'"v{version}"'


def check_version(current: int, expected: int | None) -> None:
    if expected is not None and expected != current:
        raise version_conflict(current)


# --- Сховище ------------------------------------------------------------------

class Store:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.users: dict[str, User] = {}
        self.books: dict[str, Book] = {}
        self.rules: dict[str, PairingRule] = {}
        self.cafes: dict[str, Cafe] = {}
        self.shelves: dict[tuple[str, str], ShelfItem] = {}
        self.reviews: dict[str, Review] = {}
        self.files: dict[str, UserFile] = {}
        self.progress: dict[tuple[str, str], Progress] = {}
        self.refresh_sessions: dict[str, dict[str, Any]] = {}   # hash токена → сесія
        self.idempotency: dict[tuple[str, str, str], IdempotentResult] = {}
        self._load_seed()
        self.index = PlotIndex({b.id: self._search_text(b) for b in self.books.values()})

    # ---- seed
    def _load_seed(self) -> None:
        for key, email, name, password, roles, cafe in seed.USERS:
            uid = seed.sid("user", key)
            self.users[uid] = User(uid, email, name, security.hash_password(password), roles,
                                   seed.sid("cafe", cafe) if cafe else None)
        for key, title, author, year, genre, moods, desc in seed.BOOKS:
            bid = seed.sid("book", key)
            self.books[bid] = Book(bid, title, author, year, genre, moods, desc)
        for key, genre, mood, coffee, prio in seed.PAIRING_RULES:
            rid = seed.sid("rule", key)
            self.rules[rid] = PairingRule(rid, genre, mood, coffee, prio)
        for key, name, addr, lat, lon, hours, menu in seed.CAFES:
            cid = seed.sid("cafe", key)
            self.cafes[cid] = Cafe(cid, name, addr, lat, lon, hours,
                                   {c: MenuItem(c, float(p)) for c, p in menu.items()})

    @staticmethod
    def _search_text(b: Book) -> str:
        moods = " ".join(seed.MOODS.get(m, m) for m in b.moods)
        return f"{b.title} {b.author} {seed.GENRES.get(b.genre, b.genre)} {moods} {b.description}"

    # ---- представлення
    def book_json(self, b: Book) -> dict[str, Any]:
        ratings = [r.rating for r in self.reviews.values() if r.book_id == b.id and r.moderation != "HIDDEN"]
        return {
            "id": b.id, "title": b.title, "author": b.author, "year": b.year,
            "genre": b.genre, "genreName": seed.GENRES.get(b.genre, b.genre),
            "moods": b.moods, "moodNames": [seed.MOODS.get(m, m) for m in b.moods],
            "description": b.description, "publicDomain": b.public_domain,
            "readableInApp": False,
            "averageRating": round(sum(ratings) / len(ratings), 2) if ratings else None,
        }

    @staticmethod
    def coffee_json(coffee_id: str) -> dict[str, str]:
        return {"id": coffee_id, "name": seed.COFFEES.get(coffee_id, coffee_id)}

    def review_json(self, r: Review) -> dict[str, Any]:
        author = self.users.get(r.author_id)
        return {
            "id": r.id, "bookId": r.book_id, "authorId": r.author_id,
            "authorName": author.display_name if author else "Читач",
            "rating": r.rating, "body": r.body, "coffeeId": r.coffee_id,
            "moderation": r.moderation, "version": r.version, "createdAt": r.created_at,
        }

    @staticmethod
    def shelf_json(s: ShelfItem) -> dict[str, Any]:
        return {"bookId": s.book_id, "status": s.status, "startedAt": s.started_at,
                "finishedAt": s.finished_at, "coffeeNote": s.coffee_note, "version": s.version}

    def cafe_summary(self, c: Cafe, now: datetime | None = None) -> dict[str, Any]:
        return {"id": c.id, "name": c.name, "lat": c.lat, "lon": c.lon,
                "openNow": is_open(c.opening_hours, now or datetime.now(KYIV))}

    def cafe_json(self, c: Cafe) -> dict[str, Any]:
        data = self.cafe_summary(c)
        data.update({
            "address": c.address, "openingHours": c.opening_hours, "version": c.version,
            "menu": [self.menu_json(m) for m in c.menu.values()],
        })
        return data

    def menu_json(self, m: MenuItem) -> dict[str, Any]:
        return {"coffee": self.coffee_json(m.coffee_id), "price": m.price, "currency": "UAH",
                "available": m.available, "version": m.version}

    @staticmethod
    def file_json(f: UserFile) -> dict[str, Any]:
        return {"id": f.id, "fileName": f.file_name, "sizeBytes": f.size_bytes,
                "scanStatus": f.scan_status, "sha256": f.sha256}

    # ---- користувачі
    def get_user(self, user_id: str) -> User:
        user = self.users.get(user_id)
        if not user:
            raise AppError(401, "UNAUTHENTICATED", "Користувача не знайдено")
        return user

    def find_by_email(self, email: str) -> User | None:
        email = email.strip().lower()
        return next((u for u in self.users.values() if u.email == email), None)

    def register(self, email: str, password: str, display_name: str) -> User:
        email = email.strip().lower()
        if "@" not in email or "." not in email.split("@")[-1]:
            raise unprocessable("INVALID_EMAIL", "Некоректний email", "email")
        if not display_name.strip() or len(display_name) > 50:
            raise unprocessable("INVALID_DISPLAY_NAME", "Ім'я має бути від 1 до 50 символів", "displayName")
        problems = security.password_problems(password)
        if problems:
            raise AppError(422, "WEAK_PASSWORD", "Слабкий пароль",
                           errors=[{"field": "password", "code": "WEAK_PASSWORD", "message": p} for p in problems])
        with self.lock:
            if self.find_by_email(email):
                raise AppError(409, "EMAIL_ALREADY_REGISTERED", "Email уже зареєстровано")
            uid = str(uuid.uuid4())
            user = User(uid, email, display_name.strip(), security.hash_password(password), ["reader"])
            self.users[uid] = user
            return user

    def authenticate(self, email: str, password: str) -> User:
        user = self.find_by_email(email)
        if not user or not security.verify_password(password, user.password_hash):
            raise AppError(401, "INVALID_CREDENTIALS", "Невірний email або пароль")
        if user.suspended:
            raise forbidden("ACCOUNT_SUSPENDED", "Акаунт заблоковано")
        return user

    def open_session(self, user: User) -> str:
        token = security.new_refresh_token()
        with self.lock:
            self.refresh_sessions[security.hash_token(token)] = {
                "user_id": user.id, "family": str(uuid.uuid4()), "used": False,
                "expires": time.time() + security.REFRESH_TTL_SECONDS,
            }
        return token

    def rotate_refresh(self, token: str | None) -> tuple[User, str]:
        """Ротація refresh-токена; повторне використання старого відкликає всю сесію (загроза T3)."""
        if not token:
            raise AppError(401, "UNAUTHENTICATED", "Немає refresh-токена")
        with self.lock:
            session = self.refresh_sessions.get(security.hash_token(token))
            if not session or session["expires"] < time.time():
                raise AppError(401, "TOKEN_EXPIRED", "Сесія закінчилася, увійдіть знову")
            if session["used"]:
                family = session["family"]
                for s in self.refresh_sessions.values():
                    if s["family"] == family:
                        s["expires"] = 0
                raise AppError(401, "REFRESH_TOKEN_REUSED", "Токен уже використано",
                               "Сесію відкликано з міркувань безпеки. Увійдіть знову.")
            session["used"] = True
            user = self.get_user(session["user_id"])
            if user.suspended:
                raise forbidden("ACCOUNT_SUSPENDED", "Акаунт заблоковано")
            new = security.new_refresh_token()
            self.refresh_sessions[security.hash_token(new)] = {
                "user_id": user.id, "family": session["family"], "used": False,
                "expires": time.time() + security.REFRESH_TTL_SECONDS,
            }
            return user, new

    # ---- каталог
    def get_book(self, book_id: str) -> Book:
        book = self.books.get(book_id)
        if not book:
            raise not_found("BOOK_NOT_FOUND", "Книжку не знайдено")
        return book

    def list_books(self, genre: str | None, mood: str | None, page: int, page_size: int) -> dict[str, Any]:
        if genre and genre not in seed.GENRES:
            raise unprocessable("UNKNOWN_GENRE", "Невідомий жанр", "genre",
                                detail="Доступні жанри: " + ", ".join(seed.GENRES))
        if mood and mood not in seed.MOODS:
            raise unprocessable("UNKNOWN_MOOD", "Невідомий настрій", "mood",
                                detail="Доступні настрої: " + ", ".join(seed.MOODS))
        items = [b for b in self.books.values()
                 if (not genre or b.genre == genre) and (not mood or mood in b.moods)]
        items.sort(key=lambda b: b.title)
        start = (page - 1) * page_size
        return {"items": [self.book_json(b) for b in items[start:start + page_size]],
                "page": page, "pageSize": page_size, "total": len(items)}

    # ---- кавова пара (FR-05)
    def pairing(self, book_id: str) -> dict[str, Any]:
        book = self.get_book(book_id)

        def score(rule: PairingRule) -> tuple[int, int] | None:
            genre_ok = rule.genre_id is None or rule.genre_id == book.genre
            mood_ok = rule.mood_id is None or rule.mood_id in book.moods
            if not (genre_ok and mood_ok) or (rule.genre_id is None and rule.mood_id is None):
                return None
            specificity = (rule.genre_id is not None) + (rule.mood_id is not None)
            return (-specificity, rule.priority)

        matched = sorted((s, r) for r in self.rules.values() if (s := score(r)) is not None)
        if not matched:
            return {"bookId": book.id, "coffee": self.coffee_json("americano"), "alternatives": [],
                    "reason": "Універсальний вибір: для цієї книжки немає окремого правила"}
        best = matched[0][1]
        seen = {best.coffee_id}
        alternatives = []
        for _, r in matched[1:]:
            if r.coffee_id not in seen:
                seen.add(r.coffee_id)
                alternatives.append(self.coffee_json(r.coffee_id))
        parts = []
        if best.genre_id:
            parts.append(seed.GENRES[best.genre_id])
        if best.mood_id:
            parts.append(seed.MOODS[best.mood_id].lower())
        reason = f"{' + '.join(parts)} → {seed.COFFEES.get(best.coffee_id, best.coffee_id).lower()}"
        return {"bookId": book.id, "coffee": self.coffee_json(best.coffee_id),
                "alternatives": alternatives, "reason": reason}

    # ---- полиці (FR-02)
    def list_shelf(self, user_id: str) -> list[dict[str, Any]]:
        items = [s for (uid, _), s in self.shelves.items() if uid == user_id]
        return [dict(self.shelf_json(s), book=self.book_json(self.books[s.book_id])) for s in items]

    def upsert_shelf(self, user_id: str, book_id: str, status: str, coffee_note: str | None,
                     expected_version: int | None) -> tuple[ShelfItem, bool]:
        self.get_book(book_id)
        if status not in SHELF_STATUSES:
            raise AppError(400, "VALIDATION_FAILED", "Невідома полиця",
                           errors=[{"field": "status", "code": "UNKNOWN_VALUE", "message": "Недопустиме значення"}])
        if coffee_note is not None and len(coffee_note) > 100:
            raise unprocessable("COFFEE_NOTE_TOO_LONG", "Нотатка про каву до 100 символів", "coffeeNote")
        today = date.today().isoformat()
        with self.lock:
            key = (user_id, book_id)
            item = self.shelves.get(key)
            if item is None:
                item = ShelfItem(user_id, book_id, status, coffee_note=coffee_note)
                if status == "READING":
                    item.started_at = today
                if status == "READ":
                    item.finished_at = today
                self.shelves[key] = item
                return item, True
            check_version(item.version, expected_version)
            if status != item.status:
                if status not in SHELF_TRANSITIONS[item.status]:
                    raise AppError(422, "INVALID_SHELF_TRANSITION", "Недопустимий перехід",
                                   f"З полиці {SHELF_NAMES[item.status]} книжку не можна перенести в {SHELF_NAMES[status]}")
                if status == "READING":
                    item.started_at = today
                    item.finished_at = None
                if status == "READ":
                    item.finished_at = today
                item.status = status
            if coffee_note is not None:
                item.coffee_note = coffee_note
            item.version += 1
            return item, False

    def delete_shelf(self, user_id: str, book_id: str, expected_version: int | None) -> None:
        with self.lock:
            item = self.shelves.get((user_id, book_id))
            if not item:
                raise not_found("NOT_FOUND", "Книжки немає на полиці")
            check_version(item.version, expected_version)
            del self.shelves[(user_id, book_id)]

    # ---- відгуки (FR-03, FR-04)
    def _check_review_fields(self, rating: int | None, body: str | None, coffee_id: str | None) -> None:
        if rating is not None and not 1 <= rating <= 5:
            raise unprocessable("RATING_OUT_OF_RANGE", "Оцінка має бути від 1 до 5", "rating")
        if body is not None and len(body) > MAX_REVIEW_LENGTH:
            raise unprocessable("REVIEW_TOO_LONG", f"Відгук до {MAX_REVIEW_LENGTH} символів", "body")
        if coffee_id is not None and coffee_id not in seed.COFFEES:
            raise unprocessable("UNKNOWN_COFFEE", "Невідома кава", "coffeeId")

    def list_reviews(self, book_id: str) -> list[dict[str, Any]]:
        self.get_book(book_id)
        items = [r for r in self.reviews.values() if r.book_id == book_id and r.moderation != "HIDDEN"]
        items.sort(key=lambda r: r.created_at, reverse=True)
        return [self.review_json(r) for r in items]

    def create_review(self, user: User, book_id: str, rating: int, body: str | None,
                      coffee_id: str | None) -> Review:
        if user.suspended:
            raise forbidden("ACCOUNT_SUSPENDED", "Акаунт заблоковано")
        self.get_book(book_id)
        self._check_review_fields(rating, body, coffee_id)
        with self.lock:
            # Унікальність (user, book) — у БД це унікальний індекс uq_review_user_book
            if any(r.author_id == user.id and r.book_id == book_id for r in self.reviews.values()):
                raise AppError(409, "REVIEW_ALREADY_EXISTS", "Відгук уже існує",
                               "Ви вже залишили відгук до цієї книжки. Відредагуйте наявний.")
            review = Review(str(uuid.uuid4()), book_id, user.id, rating, body or "", coffee_id, _now_iso())
            self.reviews[review.id] = review
            return review

    def update_review(self, user: User, review_id: str, rating: int | None, body: str | None,
                      expected_version: int | None) -> Review:
        with self.lock:
            review = self.reviews.get(review_id)
            if not review:
                raise not_found("REVIEW_NOT_FOUND", "Відгук не знайдено")
            if review.author_id != user.id:
                raise forbidden("NOT_RESOURCE_OWNER", "Ви не автор відгуку")
            check_version(review.version, expected_version)
            self._check_review_fields(rating, body, None)
            if rating is not None:
                review.rating = rating
            if body is not None:
                review.body = body
            review.moderation = "PENDING"
            review.version += 1
            return review

    def moderate(self, review_id: str, decision: str, reason: str | None) -> Review:
        with self.lock:
            review = self.reviews.get(review_id)
            if not review:
                raise not_found("REVIEW_NOT_FOUND", "Відгук не знайдено")
            if decision == "HIDE" and not (reason or "").strip():
                raise unprocessable("REASON_REQUIRED", "Вкажіть причину приховування", "reason")
            # Умовний перехід PENDING → рішення: другий адмін отримає 409, а не перезапише перше рішення
            if review.moderation != "PENDING":
                raise AppError(409, "ALREADY_MODERATED", "Відгук уже модеровано",
                               f"Поточний стан: {review.moderation}")
            review.moderation = "APPROVED" if decision == "APPROVE" else "HIDDEN"
            review.moderation_reason = reason
            review.version += 1
            return review

    # ---- AI-пошук (FR-09)
    def plot_search(self, query: str, limit: int) -> dict[str, Any]:
        q = query.strip()
        if len(q) < 10:
            raise AppError(422, "QUERY_TOO_SHORT", "Опис сюжету закороткий",
                           errors=[{"field": "query", "code": "LENGTH", "message": "Від 10 до 500 символів"}])
        if len(q) > 500:
            raise AppError(422, "QUERY_TOO_LONG", "Опис сюжету задовгий",
                           errors=[{"field": "query", "code": "LENGTH", "message": "Від 10 до 500 символів"}])
        if not 1 <= limit <= 10:
            raise unprocessable("LIMIT_OUT_OF_RANGE", "limit має бути від 1 до 10", "limit")
        hits = self.index.search(q, limit)
        return {"degraded": True, "mode": "keyword",
                "results": [{"book": self.book_json(self.books[h.book_id]), "similarity": h.similarity}
                            for h in hits]}

    # ---- кав'ярні (FR-06, FR-07, FR-13)
    def get_cafe(self, cafe_id: str) -> Cafe:
        cafe = self.cafes.get(cafe_id)
        if not cafe:
            raise not_found("CAFE_NOT_FOUND", "Кав'ярню не знайдено")
        return cafe

    def list_cafes(self, coffee_id: str | None, open_now: bool, bbox: str | None,
                   now: datetime | None = None) -> list[dict[str, Any]]:
        if coffee_id and coffee_id not in seed.COFFEES:
            raise unprocessable("UNKNOWN_COFFEE", "Невідома кава", "coffeeId")
        box = parse_bbox(bbox) if bbox else None
        now = now or datetime.now(KYIV)
        result = []
        for cafe in self.cafes.values():
            if coffee_id:
                item = cafe.menu.get(coffee_id)
                if not item or not item.available:
                    continue
            if box and not (box[0] <= cafe.lon <= box[2] and box[1] <= cafe.lat <= box[3]):
                continue
            summary = self.cafe_summary(cafe, now)
            if open_now and not summary["openNow"]:
                continue
            result.append(summary)
        result.sort(key=lambda c: c["name"])
        return result

    def upsert_menu_item(self, user: User, cafe_id: str, coffee_id: str, available: bool,
                         price: float | None, expected_version: int | None) -> MenuItem:
        is_admin = "admin" in user.roles
        if not is_admin and "cafe_owner" not in user.roles:
            raise forbidden("FORBIDDEN_ROLE", "Редагувати меню може лише партнер-кав'ярня")
        cafe = self.get_cafe(cafe_id)
        # Власність: cafeId береться з облікового запису, а не з тіла запиту (загроза T14)
        if not is_admin and user.cafe_id != cafe_id:
            raise forbidden("NOT_RESOURCE_OWNER", "Це не ваш заклад")
        if coffee_id not in seed.COFFEES:
            raise unprocessable("UNKNOWN_COFFEE", "Невідома кава", "coffeeId")
        if price is not None and price <= 0:
            raise unprocessable("INVALID_PRICE", "Ціна має бути більшою за 0", "price")
        with self.lock:
            item = cafe.menu.get(coffee_id)
            if item is None:
                if price is None:
                    raise unprocessable("INVALID_PRICE", "Для нової позиції вкажіть ціну", "price")
                item = MenuItem(coffee_id, price, available)
                cafe.menu[coffee_id] = item
            else:
                check_version(item.version, expected_version)
                item.available = available
                if price is not None:
                    item.price = price
                item.version += 1
            cafe.version += 1
            return item

    # ---- файли й прогрес (FR-10, FR-12)
    def add_file(self, user: User, file_name: str, content: bytes) -> UserFile:
        if len(content) > MAX_FILE_BYTES:
            raise AppError(422, "FILE_TOO_LARGE", "Файл завеликий", "Максимум 50 МБ")
        if not file_name.lower().endswith(".epub") or not content.startswith(b"PK"):
            raise AppError(422, "UNSUPPORTED_FILE_FORMAT", "Непідтримуваний формат", "Потрібен файл EPUB")
        digest = hashlib.sha256(content).hexdigest()
        with self.lock:
            if any(f.owner_id == user.id and f.sha256 == digest for f in self.files.values()):
                raise AppError(409, "FILE_ALREADY_UPLOADED", "Такий файл уже завантажено")
            f = UserFile(str(uuid.uuid4()), user.id, file_name, len(content), digest, content=content)
            self.files[f.id] = f
            return f

    def get_file(self, user: User, file_id: str) -> UserFile:
        f = self.files.get(file_id)
        # Чужий файл → 404, щоб не розкривати навіть його існування (загроза T8)
        if not f or f.owner_id != user.id:
            raise not_found("FILE_NOT_FOUND", "Файл не знайдено")
        return f

    def save_progress(self, user: User, book_id: str, cfi: str, percent: float,
                      device_id: str | None) -> Progress:
        self.get_book(book_id)
        if not (cfi.startswith("epubcfi(") and cfi.endswith(")")):
            raise unprocessable("INVALID_CFI", "Некоректна позиція", "cfi")
        if not 0 <= percent <= 100:
            raise unprocessable("INVALID_CFI", "Прогрес має бути від 0 до 100", "percent")
        with self.lock:
            key = (user.id, book_id)
            current = self.progress.get(key)
            # Правило «перемагає більша позиція»: старий пристрій не відкотить прогрес з іншого
            if current and current.device_id != device_id and percent < current.percent:
                raise AppError(409, "PROGRESS_STALE", "Позиція застаріла",
                               "На іншому пристрої збережено новішу позицію",
                               current={"cfi": current.cfi, "percent": current.percent,
                                        "deviceId": current.device_id, "updatedAt": current.updated_at})
            p = Progress(cfi, percent, device_id, _now_iso())
            self.progress[key] = p
            return p

    # ---- ідемпотентність (розділ 10.2)
    def idempotent_lookup(self, user_id: str, scope: str, key: str, payload: Any) -> IdempotentResult | None:
        request_hash = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
        saved = self.idempotency.get((user_id, scope, key))
        if saved is None:
            return None
        if saved.request_hash != request_hash:
            raise AppError(409, "IDEMPOTENCY_KEY_REUSED", "Ключ уже використано",
                           "Цей Idempotency-Key уже використано з іншим запитом")
        return saved

    def idempotent_save(self, user_id: str, scope: str, key: str, payload: Any, status: int,
                        body: dict[str, Any]) -> None:
        request_hash = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
        self.idempotency[(user_id, scope, key)] = IdempotentResult(request_hash, status, copy.deepcopy(body))

    # ---- адмін (FR-14)
    def list_rules(self) -> list[dict[str, Any]]:
        return [self.rule_json(r) for r in sorted(self.rules.values(),
                                                  key=lambda r: (r.genre_id or "~", r.priority))]

    @staticmethod
    def rule_json(r: PairingRule) -> dict[str, Any]:
        return {"id": r.id, "genreId": r.genre_id, "moodId": r.mood_id, "coffeeId": r.coffee_id,
                "priority": r.priority, "version": r.version}

    def update_rule(self, rule_id: str, genre_id: str | None, mood_id: str | None, coffee_id: str,
                    priority: int | None, expected_version: int) -> PairingRule:
        if coffee_id not in seed.COFFEES:
            raise unprocessable("UNKNOWN_COFFEE", "Невідома кава", "coffeeId")
        if genre_id is not None and genre_id not in seed.GENRES:
            raise unprocessable("UNKNOWN_GENRE", "Невідомий жанр", "genreId")
        if mood_id is not None and mood_id not in seed.MOODS:
            raise unprocessable("UNKNOWN_MOOD", "Невідомий настрій", "moodId")
        if priority is not None and priority < 1:
            raise unprocessable("INVALID_PRIORITY", "Пріоритет має бути від 1", "priority")
        with self.lock:
            rule = self.rules.get(rule_id)
            if not rule:
                raise not_found("RULE_NOT_FOUND", "Правило не знайдено")
            # Optimistic Concurrency Control (розділ 10.1): UPDATE ... WHERE version = :expected
            check_version(rule.version, expected_version)
            rule.genre_id, rule.mood_id, rule.coffee_id = genre_id, mood_id, coffee_id
            if priority is not None:
                rule.priority = priority
            rule.version += 1
            return rule


def parse_bbox(value: str) -> tuple[float, float, float, float]:
    try:
        parts = [float(x) for x in value.split(",")]
    except ValueError:
        parts = []
    if len(parts) != 4 or parts[0] >= parts[2] or parts[1] >= parts[3]:
        raise AppError(400, "VALIDATION_FAILED", "Некоректний bbox",
                       errors=[{"field": "bbox", "code": "WRONG_FORMAT",
                                "message": "Формат: minLon,minLat,maxLon,maxLat"}])
    lviv = seed.LVIV_BBOX
    if parts[2] < lviv[0] or parts[0] > lviv[2] or parts[3] < lviv[1] or parts[1] > lviv[3]:
        raise unprocessable("BBOX_OUT_OF_COVERAGE", "Область поза зоною покриття", "bbox",
                            detail="Поки що доступний лише Львів")
    return parts[0], parts[1], parts[2], parts[3]


def is_open(hours: dict[str, str], now: datetime) -> bool:
    """«Відчинено зараз», включно з закладами, що працюють після півночі (наприклад 12:00-02:00)."""
    days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    minutes = now.hour * 60 + now.minute

    def span(day: str) -> tuple[int, int] | None:
        value = hours.get(day)
        if not value:
            return None
        start, end = value.split("-")
        sh, sm = map(int, start.split(":"))
        eh, em = map(int, end.split(":"))
        return sh * 60 + sm, eh * 60 + em

    today = span(days[now.weekday()])
    if today:
        start, end = today
        if start <= end and start <= minutes < end:
            return True
        if start > end and minutes >= start:
            return True
    yesterday = span(days[(now.weekday() - 1) % 7])
    if yesterday:
        start, end = yesterday
        if start > end and minutes < end:
            return True
    return False

