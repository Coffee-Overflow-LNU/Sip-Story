"""Перевірки HTTP-шару: формат помилок, коди, заголовки.

Потрібні fastapi і httpx (pip install -r src/api/requirements-dev.txt).
"""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from app import main  # noqa: E402
from app.seed import sid  # noqa: E402
from app.store import Store  # noqa: E402

API = "/api/v1"
PRIDE = sid("book", "pride")


@pytest.fixture
def client():
    main.store = Store()
    main.limiter.reset()
    return TestClient(main.app)


def login(client, email="olya@sip-story.local", password="Reader12345"):
    r = client.post(f"{API}/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['accessToken']}"}


def assert_problem(r, status, code):
    assert r.status_code == status, r.text
    assert r.headers["content-type"].startswith("application/problem+json")
    body = r.json()
    assert body["status"] == status and body["code"] == code and body["traceId"]
    return body


def test_health_and_catalog(client):
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get(f"{API}/books", params={"genre": "detective"}).json()["total"] == 3


def test_400_malformed_json(client):
    r = client.post(f"{API}/auth/login", content=b"{oops", headers={"Content-Type": "application/json"})
    assert_problem(r, 400, "MALFORMED_JSON")


def test_400_missing_field(client):
    body = assert_problem(client.post(f"{API}/auth/login", json={"email": "a@b.c"}), 400, "VALIDATION_FAILED")
    assert body["errors"][0]["field"] == "password"


def test_401_without_token(client):
    assert_problem(client.get(f"{API}/me/shelves"), 401, "UNAUTHENTICATED")


def test_403_reader_cannot_moderate(client):
    r = client.get(f"{API}/admin/pairing-rules", headers=login(client))
    assert_problem(r, 403, "FORBIDDEN_ROLE")


def test_404_book_and_unknown_api_path(client):
    assert_problem(client.get(f"{API}/books/nope"), 404, "BOOK_NOT_FOUND")
    assert_problem(client.get(f"{API}/no-such-endpoint"), 404, "NOT_FOUND")


def test_409_duplicate_review_and_422_rating(client):
    h = login(client)
    assert client.post(f"{API}/books/{PRIDE}/reviews", json={"rating": 5}, headers=h).status_code == 201
    assert_problem(client.post(f"{API}/books/{PRIDE}/reviews", json={"rating": 4}, headers=h),
                   409, "REVIEW_ALREADY_EXISTS")
    other = sid("book", "eyre")
    body = assert_problem(client.post(f"{API}/books/{other}/reviews", json={"rating": 9}, headers=h),
                          422, "RATING_OUT_OF_RANGE")
    assert body["errors"][0]["field"] == "rating"


def test_etag_and_version_conflict(client):
    h = login(client)
    r = client.put(f"{API}/me/shelves/{PRIDE}", json={"status": "WANT_TO_READ"}, headers=h)
    assert r.status_code == 201 and r.headers["ETag"] == '"v1"'
    r = client.put(f"{API}/me/shelves/{PRIDE}", json={"status": "READING"}, headers={**h, "If-Match": '"v1"'})
    assert r.status_code == 200 and r.headers["ETag"] == '"v2"'
    r = client.put(f"{API}/me/shelves/{PRIDE}", json={"status": "READ"}, headers={**h, "If-Match": '"v1"'})
    assert assert_problem(r, 409, "VERSION_CONFLICT")["currentVersion"] == 2


def test_idempotent_review_replay(client):
    h = {**login(client), "Idempotency-Key": "11111111-1111-4111-8111-111111111111"}
    first = client.post(f"{API}/books/{PRIDE}/reviews", json={"rating": 5}, headers=h)
    second = client.post(f"{API}/books/{PRIDE}/reviews", json={"rating": 5}, headers=h)
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert second.headers.get("Idempotent-Replayed") == "true"


def test_429_login_attempts(client):
    for _ in range(5):
        client.post(f"{API}/auth/login", json={"email": "x@y.z", "password": "bad"})
    r = client.post(f"{API}/auth/login", json={"email": "x@y.z", "password": "bad"})
    assert_problem(r, 429, "TOO_MANY_LOGIN_ATTEMPTS")
    assert int(r.headers["Retry-After"]) >= 1


def test_upload_requires_idempotency_key(client):
    files = {"file": ("book.epub", b"PK\x03\x04", "application/epub+zip")}
    assert_problem(client.post(f"{API}/me/files", files=files, headers=login(client)), 400,
                   "MISSING_IDEMPOTENCY_KEY")


def test_pairing_and_cafes(client):
    pairing = client.get(f"{API}/books/{sid('book', 'dracula')}/pairing").json()
    cafes = client.get(f"{API}/cafes", params={"coffeeId": pairing["coffee"]["id"]}).json()
    assert cafes
