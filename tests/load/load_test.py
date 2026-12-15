"""Навантажувальний тест Sip-Story (NFR-01).

Лише стандартна бібліотека Python: нічого встановлювати не треба.

    python tests/load/load_test.py                       # http://localhost:8000, 50 користувачів
    python tests/load/load_test.py --users 50 --rounds 4 --base http://localhost:8000

Що робить:
1. Реєструє N тестових читачів (кожен отримує свій токен). Ліміти в API рахуються
   на користувача, тож так ми не впираємося в ліміт для однієї IP-адреси.
2. Сценарій A «Перегляд»: N читачів одночасно відкривають каталог, книжку,
   кавову пару й кав'ярні. Ціль — p95 до 300 мс.
3. Сценарій B «Змішаний»: половина читачів переглядає, половина шукає за сюжетом.
   Ціль — p95 до 300 мс для перегляду і до 3 с для пошуку.
Час рахується лише для запитів після входу, як у вимогах.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

QUERIES = [
    "щось про дівчину, яка переїжджає в маленьке містечко й розкриває давню таємницю",
    "детектив розслідує загадкове вбивство в Лондоні",
    "кохання і помста, несправедливе ув'язнення",
    "вампір у старому замку і подорож до Англії",
    "гуцульське село, кохання двох ворожих родів",
]


def request(base: str, method: str, path: str, token: str | None = None, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = resp.read()
            status = resp.status
    except urllib.error.HTTPError as err:
        payload = err.read()
        status = err.code
    except (urllib.error.URLError, TimeoutError, ConnectionError) as err:
        return 0, (time.perf_counter() - started) * 1000, str(err)
    elapsed_ms = (time.perf_counter() - started) * 1000
    try:
        parsed = json.loads(payload) if payload else None
    except ValueError:
        parsed = None
    return status, elapsed_ms, parsed


def register_users(base: str, count: int) -> list[str]:
    run_id = uuid.uuid4().hex[:6]
    tokens = []
    for i in range(count):
        status, _, data = request(base, "POST", "/api/v1/auth/register", body={
            "email": f"load-{run_id}-{i}@example.com", "password": "LoadTest12345",
            "displayName": f"Тестовий читач {i}"})
        if status != 201:
            raise SystemExit(f"Не вдалося зареєструвати користувача {i}: HTTP {status} {data}")
        tokens.append(data["accessToken"])
    return tokens


class Stats:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.times: dict[str, list[float]] = defaultdict(list)
        self.errors: dict[str, int] = defaultdict(int)
        self.codes: dict[int, int] = defaultdict(int)
        self.first_failure: str | None = None

    def add(self, kind: str, status: int, ms: float, detail: object = None) -> None:
        with self.lock:
            if status == 0 and self.first_failure is None:
                self.first_failure = str(detail)
            self.codes[status] += 1
            if 200 <= status < 300:
                self.times[kind].append(ms)
            else:
                self.errors[kind] += 1


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    k = (len(ordered) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def browse(base: str, token: str, books: list[str], coffees: list[str], stats: Stats, rounds: int) -> None:
    for _ in range(rounds):
        book = random.choice(books)
        for kind, path in (("перегляд", "/api/v1/books?pageSize=20"),
                           ("перегляд", f"/api/v1/books/{book}"),
                           ("перегляд", f"/api/v1/books/{book}/pairing"),
                           ("перегляд", f"/api/v1/cafes?coffeeId={random.choice(coffees)}")):
            status, ms, detail = request(base, "GET", path, token)
            stats.add(kind, status, ms, detail)


def search(base: str, token: str, stats: Stats, rounds: int) -> None:
    for _ in range(rounds):
        status, ms, detail = request(base, "POST", "/api/v1/recommendations/plot-search", token,
                                     {"query": random.choice(QUERIES), "limit": 10})
        stats.add("пошук", status, ms, detail)


def run(name: str, base: str, tokens: list[str], books: list[str], coffees: list[str],
        searchers: int, rounds: int) -> Stats:
    stats = Stats()
    barrier = threading.Barrier(len(tokens))

    def worker(i: int) -> None:
        barrier.wait()  # усі стартують одночасно
        if i < searchers:
            search(base, tokens[i], stats, rounds)
        else:
            browse(base, tokens[i], books, coffees, stats, rounds)

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=len(tokens)) as pool:
        list(pool.map(worker, range(len(tokens))))
    total = time.perf_counter() - started
    report(name, stats, total, len(tokens) - searchers, searchers)
    return stats


TARGETS = {"перегляд": 300.0, "пошук": 3000.0}


def report(name: str, stats: Stats, seconds: float, browsers: int, searchers: int) -> None:
    done = sum(len(v) for v in stats.times.values())
    failed = sum(stats.errors.values())
    print(f"\n=== {name}: {browsers} переглядають, {searchers} шукають ===")
    print(f"Запитів: {done + failed}, успішних: {done}, помилок: {failed}, "
          f"за {seconds:.1f} с ({(done + failed) / seconds:.0f} запитів/с)")
    print("Коди відповідей: " + ", ".join(f"{c}×{n}" for c, n in sorted(stats.codes.items())))
    if stats.first_failure:
        print(f"  Код 0 — з'єднання не встановлено або обірвано, наприклад: {stats.first_failure}")
    if stats.codes.get(429):
        print("  Є відповіді 429: спрацював ліміт запитів. Зачекайте хвилину або зменште --rounds.")
    for kind, values in stats.times.items():
        if not values:
            continue
        p95 = percentile(values, 95)
        target = TARGETS[kind]
        verdict = "OK" if p95 <= target else "ПОНАД ЦІЛЬ"
        print(f"  {kind:9} n={len(values):4}  p50={statistics.median(values):7.1f} мс  "
              f"p95={p95:7.1f} мс  p99={percentile(values, 99):7.1f} мс  "
              f"max={max(values):7.1f} мс  ціль p95 ≤ {target:.0f} мс: {verdict}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Навантажувальний тест Sip-Story")
    parser.add_argument("--base", default="http://localhost:8000")
    parser.add_argument("--users", type=int, default=50, help="скільки читачів працюють одночасно")
    parser.add_argument("--rounds", type=int, default=4,
                        help="скільки разів кожен повторює сценарій; понад 6 упреться в ліміт 10 пошуків/хв")
    args = parser.parse_args()

    status, _, _ = request(args.base, "GET", "/health")
    if status != 200:
        raise SystemExit(f"API недоступний на {args.base} (HTTP {status}). Запустіть: docker compose up --build api")

    print(f"Реєструю {args.users} тестових читачів…")
    tokens = register_users(args.base, args.users)
    _, _, books_page = request(args.base, "GET", "/api/v1/books?pageSize=100", tokens[0])
    books = [b["id"] for b in books_page["items"]]
    _, _, dicts = request(args.base, "GET", "/api/v1/dictionaries", tokens[0])
    coffees = [c["id"] for c in dicts["coffees"]]

    # Розігрів: перші запити до холодного процесу повільніші й не показові
    for token in tokens[:5]:
        browse(args.base, token, books, coffees, Stats(), 1)

    run("Сценарій A «Перегляд»", args.base, tokens, books, coffees, searchers=0, rounds=args.rounds)
    run("Сценарій B «Змішаний»", args.base, tokens, books, coffees, searchers=args.users // 2, rounds=args.rounds)
    print("\nДані прототипу в пам'яті: тестові акаунти зникнуть після перезапуску API.")


if __name__ == "__main__":
    main()
