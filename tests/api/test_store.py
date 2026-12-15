from datetime import datetime

import pytest

from app.errors import AppError
from app.ratelimit import Limit, TokenBucketLimiter
from app.seed import sid
from app.store import KYIV, is_open, parse_if_match

BASKERVILLE = sid("book", "baskerville")
PRIDE = sid("book", "pride")


def code_of(fn, *args, **kw):
    with pytest.raises(AppError) as exc:
        fn(*args, **kw)
    return exc.value.status, exc.value.code


# --- FR-05 кавова пара
def test_pairing_uses_most_specific_rule(store):
    pairing = store.pairing(BASKERVILLE)          # детектив + похмурий
    assert pairing["coffee"]["id"] == "ristretto"
    assert {"id": "espresso", "name": "Еспресо"} in pairing["alternatives"]


def test_pairing_for_unknown_book_is_404(store):
    assert code_of(store.pairing, "no-such-book") == (404, "BOOK_NOT_FOUND")


# --- FR-08 каталог
def test_filter_by_genre_and_mood(store):
    page = store.list_books("horror", "mystical", 1, 20)
    assert page["total"] >= 2
    assert all(b["genre"] == "horror" and "mystical" in b["moods"] for b in page["items"])


def test_unknown_genre_is_422(store):
    assert code_of(store.list_books, "sci-fi", None, 1, 20) == (422, "UNKNOWN_GENRE")


# --- FR-02 полиці + OCC
def test_shelf_transitions_and_versions(store, olya):
    item, created = store.upsert_shelf(olya.id, BASKERVILLE, "WANT_TO_READ", None, None)
    assert created and item.version == 1
    item, created = store.upsert_shelf(olya.id, BASKERVILLE, "READING", None, 1)
    assert not created and item.version == 2 and item.started_at
    assert code_of(store.upsert_shelf, olya.id, BASKERVILLE, "READ", None, 1) == (409, "VERSION_CONFLICT")
    item, _ = store.upsert_shelf(olya.id, BASKERVILLE, "READ", None, 2)
    assert item.finished_at


def test_invalid_transition_is_422(store, olya):
    store.upsert_shelf(olya.id, BASKERVILLE, "READ", None, None)
    assert code_of(store.upsert_shelf, olya.id, BASKERVILLE, "WANT_TO_READ", None, None) == \
        (422, "INVALID_SHELF_TRANSITION")


# --- FR-03 відгуки
def test_one_review_per_book(store, olya):
    store.create_review(olya, PRIDE, 5, "Чудово", "lavender_latte")
    assert code_of(store.create_review, olya, PRIDE, 4, "Ще раз", None) == (409, "REVIEW_ALREADY_EXISTS")


@pytest.mark.parametrize("rating", [0, 6, -1])
def test_rating_out_of_range_is_422(store, olya, rating):
    assert code_of(store.create_review, olya, PRIDE, rating, "", None) == (422, "RATING_OUT_OF_RANGE")


def test_only_author_can_edit_review(store, olya, andrii):
    review = store.create_review(olya, PRIDE, 4, "", None)
    assert code_of(store.update_review, andrii, review.id, 1, None, None) == (403, "NOT_RESOURCE_OWNER")


def test_second_moderation_is_conflict(store, olya):
    review = store.create_review(olya, PRIDE, 4, "", None)
    store.moderate(review.id, "APPROVE", None)
    assert code_of(store.moderate, review.id, "HIDE", "спам") == (409, "ALREADY_MODERATED")


def test_hide_needs_reason(store, olya):
    review = store.create_review(olya, PRIDE, 4, "", None)
    assert code_of(store.moderate, review.id, "HIDE", " ") == (422, "REASON_REQUIRED")


# --- FR-09 пошук за сюжетом
def test_plot_search_finds_secret_garden(store):
    result = store.plot_search("щось про дівчину, яка переїжджає в маленьке містечко й розкриває давню таємницю", 5)
    assert result["results"][0]["book"]["title"] == "Таємничий сад"
    assert result["degraded"] is True


def test_short_query_is_422(store):
    assert code_of(store.plot_search, "вампір", 5) == (422, "QUERY_TOO_SHORT")


# --- FR-06, FR-13 кав'ярні
def test_cafes_filtered_by_coffee(store):
    cafes = store.list_cafes("irish_coffee", False, None)
    assert {c["name"] for c in cafes} == {"Ристрето Нуар", "Чорне Чорнило"}


def test_open_now_after_midnight(store):
    night = datetime(2026, 12, 15, 1, 30, tzinfo=KYIV)
    names = {c["name"] for c in store.list_cafes(None, True, None, now=night)}
    assert names == {"Чорне Чорнило"}


def test_bbox_outside_lviv_is_422(store):
    assert code_of(store.list_cafes, None, False, "30.4,50.4,30.6,50.5") == (422, "BBOX_OUT_OF_COVERAGE")


def test_partner_edits_only_own_cafe(store, andrii, olya):
    assert code_of(store.upsert_menu_item, andrii, sid("cafe", "noir"), "espresso", False, None, None) == \
        (403, "NOT_RESOURCE_OWNER")
    assert code_of(store.upsert_menu_item, olya, sid("cafe", "zerno"), "espresso", False, None, None) == \
        (403, "FORBIDDEN_ROLE")
    store.upsert_menu_item(andrii, sid("cafe", "zerno"), "espresso", False, None, None)
    names = {c["name"] for c in store.list_cafes("espresso", False, None)}
    assert "Зерно і Сторінка" not in names


# --- Сценарій 10.1: OCC на правилі підбору
def test_concurrent_rule_edit_second_gets_409(store):
    rule = sid("rule", "thriller")
    store.update_rule(rule, "thriller", None, "espresso_tonic", None, 1)        # Марія
    status, code = code_of(store.update_rule, rule, "thriller", None, "cold_brew", 2, 1)  # Ірина з v1
    assert (status, code) == (409, "VERSION_CONFLICT")
    store.update_rule(rule, "thriller", None, "espresso_tonic", 2, 2)           # Ірина перечитала
    assert store.rules[rule].version == 3


# --- Сценарій 10.2: ідемпотентність
def test_idempotency_key_replay_and_reuse(store, olya):
    payload = {"bookId": PRIDE, "rating": 5}
    assert store.idempotent_lookup(olya.id, "review", "k1", payload) is None
    store.idempotent_save(olya.id, "review", "k1", payload, 201, {"id": "r1"})
    assert store.idempotent_lookup(olya.id, "review", "k1", payload).body == {"id": "r1"}
    assert code_of(store.idempotent_lookup, olya.id, "review", "k1", {"bookId": PRIDE, "rating": 1}) == \
        (409, "IDEMPOTENCY_KEY_REUSED")


# --- Reader
def test_private_file_of_other_user_is_404(store, olya, andrii):
    f = store.add_file(olya, "book.epub", b"PK\x03\x04data")
    assert code_of(store.get_file, andrii, f.id) == (404, "FILE_NOT_FOUND")


def test_non_epub_is_422(store, olya):
    assert code_of(store.add_file, olya, "book.pdf", b"%PDF") == (422, "UNSUPPORTED_FILE_FORMAT")


def test_progress_from_older_device_is_stale(store, olya):
    store.save_progress(olya, PRIDE, "epubcfi(/6/10)", 60, "laptop")
    assert code_of(store.save_progress, olya, PRIDE, "epubcfi(/6/2)", 10, "phone") == (409, "PROGRESS_STALE")
    store.save_progress(olya, PRIDE, "epubcfi(/6/12)", 70, "phone")


# --- Auth
def test_login_and_refresh_rotation(store):
    user = store.authenticate("olya@sip-story.local", "Reader12345")
    token = store.open_session(user)
    _, new_token = store.rotate_refresh(token)
    assert code_of(store.rotate_refresh, token) == (409, "REFRESH_TOKEN_REUSED")
    # після виявлення повтору вся сесія відкликана
    assert code_of(store.rotate_refresh, new_token) == (401, "TOKEN_EXPIRED")


def test_wrong_password_is_401(store):
    assert code_of(store.authenticate, "olya@sip-story.local", "nope") == (401, "INVALID_CREDENTIALS")


def test_weak_password_and_duplicate_email(store):
    assert code_of(store.register, "new@example.com", "short", "Ім'я") == (422, "WEAK_PASSWORD")
    assert code_of(store.register, "OLYA@sip-story.local", "LongEnough123", "Оля") == \
        (409, "EMAIL_ALREADY_REGISTERED")


# --- Допоміжне
def test_if_match_parsing():
    assert parse_if_match('"v7"') == 7
    assert parse_if_match('W/"v3"') == 3
    assert parse_if_match(None) is None
    with pytest.raises(AppError):
        parse_if_match("abc")


def test_token_bucket():
    now = [0.0]
    limiter = TokenBucketLimiter(clock=lambda: now[0])
    limit = Limit("t", 2, 60)
    assert limiter.hit(limit, "u")[0] and limiter.hit(limit, "u")[0]
    allowed, retry = limiter.hit(limit, "u")
    assert not allowed and retry == 30
    now[0] = 30.0
    assert limiter.hit(limit, "u")[0]


def test_is_open():
    hours = {d: "09:00-18:00" for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}
    assert is_open(hours, datetime(2026, 12, 14, 10, 0))
    assert not is_open(hours, datetime(2026, 12, 14, 18, 0))
