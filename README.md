# Sip-Story

*Every book deserves its own coffee.*

Sip-Story — застосунок для людей, які люблять читати з чашкою кави. Він дає змогу вести полиці прочитаних книжок, знаходити нові за жанром або описом сюжету, підказує каву до кожної книжки й показує кав'ярні Львова, де її можна замовити.

Навчальний проєкт команди **Coffee Overflow** з курсу «Об'єктно-орієнтований аналіз і проєктування».

## Команда

| Учасниця | Зона відповідальності |
|---|---|
| Анастасія Дубровська | SRS, обробка помилок, модель даних, безпека, аналітика, прототип API, запуск через Docker |
| Христина Брошко | Архітектура, concurrency, стійкість, розгортання, моніторинг, вебсторінки, воркер EPUB, навантажувальний тест |

## Технології

| Шар | Технологія |
|---|---|
| API | Python 3.12, FastAPI, Swagger |
| Вебсторінки | HTML, CSS, JavaScript без збирання; мапа — Leaflet + OpenStreetMap |
| Воркер перевірки файлів | Python 3.12, лише стандартна бібліотека |
| База даних | PostgreSQL 16 + pgvector |
| Кеш, ліміти, локи | Redis |
| Брокер повідомлень | RabbitMQ |
| Сховище файлів | MinIO (S3-сумісне) |
| Локальний запуск | Docker Compose |

## Що працює зараз

Прототип реалізує частину дизайну, яку можна показати без повного бекенду. Решта спроєктована в [`docs/`](docs/) і позначена як запланована.

| Область | Працює зараз | Заплановано |
|---|---|---|
| API | 19 операцій з [`openapi.yaml`](docs/05-error-handling/openapi.yaml) і кілька допоміжних, документація в Swagger на `/docs`. Демо-дані в пам'яті: 27 книжок у суспільному надбанні, 8 кав'ярень, 3 акаунти | Зберігання в PostgreSQL, поділ на мікросервіси за [архітектурою](docs/03-srs/high-level-architecture.md) |
| Помилки | Один формат для всіх помилок: RFC 7807 з `code` і `traceId`. Коди 400, 401, 403, 404, 409, 422, 429; 400 і 422 розмежовані | — |
| Конкурентність | Optimistic Concurrency через `ETag` / `If-Match` (полиці, відгуки, меню, правила підбору), `Idempotency-Key` для відгуків і файлів, умовна модерація (друге рішення → 409), правило «більша позиція перемагає» для прогресу читання | Transactional Outbox, Saga, Cache-Aside з розподіленим локом, Circuit Breaker ([сценарії](docs/06-concurrency/README.md)) |
| Rate limiting | Token bucket: 100 запитів/хв, 5 спроб входу/хв з IP, 10 пошуків за сюжетом/хв; 429 з `Retry-After` | Спільні відра в Redis для всіх реплік |
| Акаунти | Реєстрація, вхід, JWT на 15 хв, refresh-токен у HttpOnly cookie з ротацією й виявленням повторного використання, ролі читача, партнера й адміна | Вхід через Google, argon2id, ключі RS256 у KMS |
| Кавова пара | Підбір кави за жанром і настроєм книжки, альтернативи, редагування правил адміном | — |
| Кав'ярні | Мапа Львова, фільтр «є ця кава» і «відчинено зараз» (з урахуванням роботи після півночі), картка з меню й годинами, партнер редагує лише свій заклад | Проєкція `cafe_by_coffee` через події ([docs/06-concurrency](docs/06-concurrency/README.md), сценарій 6) |
| Пошук за сюжетом | TF-IDF за ключовими словами з позначкою `degraded: true` — той самий шлях, що в цільовій системі є фолбеком | Семантичний пошук на ембедингах і pgvector |
| Файли й читання | Завантаження EPUB до 50 МБ з ідемпотентністю, приватність файлів (чужий файл → 404), збереження позиції читання | Вбудована читалка epub.js, зберігання в MinIO |
| Воркер | `check_epub`: перевірка структури EPUB, захист від zip-бомб, шляхів `../` і XXE, метадані книжки; CLI і 13 тестів | Читання подій із RabbitMQ (Competing Consumers) |
| Інфраструктура | `compose.yaml`: API, PostgreSQL + pgvector, Redis, RabbitMQ, MinIO з приватними бакетами; порти лише на `127.0.0.1` | Розгортання в AWS ([docs/10-deployment](docs/10-deployment/README.md)) |

## Структура репозиторію

```
docs/          документація, по папці на кожне завдання курсу
src/api/       FastAPI: REST API, доменна логіка, демо-дані, вебсторінки (web/)
src/worker/    воркер перевірки EPUB
tests/         тести доменної логіки, HTTP-шару і воркера
compose.yaml   локальний запуск
```

## Запуск

### Варіант 1. Docker (рекомендовано)

Потрібен [Docker Desktop](https://www.docker.com/products/docker-desktop/).

```bash
cp .env.example .env          # у Windows: copy .env.example .env
docker compose up --build
```

Відкрийте http://localhost:8000. Swagger: http://localhost:8000/docs.

Лише застосунок, без інфраструктури: `docker compose up --build api`.
Перевірити стан сервісів: `docker compose ps -a` (контейнер `minio-init` має бути `Exited (0)`, це нормально).
Зупинити: `docker compose down`; зупинити й видалити всі дані: `docker compose down -v`.

| Сервіс | Адреса |
|---|---|
| Застосунок і API | http://localhost:8000 |
| Swagger UI | http://localhost:8000/docs |
| RabbitMQ Management | http://localhost:15672 (логін і пароль з `.env`) |
| MinIO Console | http://localhost:9001 (логін і пароль з `.env`) |
| PostgreSQL | `localhost:5432`, база `sipstory` |

### Варіант 2. Без Docker

Потрібен Python 3.11+.

```bash
cd src/api
python -m venv .venv
source .venv/bin/activate      # у Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

### Демо-акаунти

Дані в пам'яті, тож після перезапуску все повертається до початкового стану.

| Роль | Email | Пароль |
|---|---|---|
| Читачка | `olya@sip-story.local` | `Reader12345` |
| Партнер-кав'ярня («Зерно і Сторінка») | `andrii@sip-story.local` | `Partner12345` |
| Адміністраторка | `maria@sip-story.local` | `Admin123456` |

Кав'ярні на мапі вигадані, вулиці справжні.

### Тести

```bash
pip install -r src/api/requirements-dev.txt
pytest tests
```

### Навантажувальний тест (NFR-01)

Скрипт використовує лише стандартну бібліотеку Python. Запустіть API (`docker compose up --build api`) і в іншому терміналі:

```bash
python tests/load/load_test.py
```

Він реєструє 50 тестових читачів і проганяє два сценарії: 50 одночасних переглядів (ціль p95 ≤ 300 мс) та 25 переглядів + 25 пошуків за сюжетом (ціль p95 ≤ 3 с). Між повторними запусками зачекайте хвилину, бо реєстрації з однієї IP-адреси рахуються в ліміт 100 запитів/хв.

Перевірити файл EPUB воркером:

```bash
python src/worker/epub_check.py book.epub
```

### Приклади запуску

1. **Кавова пара:** відкрийте «Собаку Баскервілів» → «Ристрето» (детектив + похмурий настрій), кнопка «Де випити у Львові» відкриє мапу з фільтром.
2. **Пошук за сюжетом:** увійдіть як Оля, натисніть «Підставити приклад» → першим буде «Таємничий сад».
3. **409 VERSION_CONFLICT:** у Swagger двічі виконайте `PUT /api/v1/admin/pairing-rules/{ruleId}` з тим самим `If-Match` — другий запит отримає 409 з `currentVersion`.
4. **422:** перенесіть книжку з «Прочитано» в «Хочу прочитати» або поставте оцінку 7.
5. **429:** шість разів поспіль введіть неправильний пароль → `TOO_MANY_LOGIN_ATTEMPTS` і `Retry-After`.
6. **Партнер:** увійдіть як Андрій, на сторінці «Моя кав'ярня» вимкніть еспресо → «Зерно і Сторінка» зникне з мапи для еспресо.

## Документація

Усі проєктні документи лежать у [`docs/`](docs/), по папці на кожне завдання курсу.

| Завдання курсу | Папка | Коротко |
|---|---|---|
| Опис продукту (SRS) | [`docs/03-srs`](docs/03-srs/srs.md) | 14 функціональних і 9 нефункціональних вимог, 5 акторів і 3 персони, Identity Management, [високорівнева архітектура](docs/03-srs/high-level-architecture.md) |
| Архітектура | [`docs/04-architecture`](docs/04-architecture/README.md) | Мікросервіси + SPA, діаграми як код (Mermaid, diagrams), UML: варіанти використання, ER, стани |
| Обробка помилок | [`docs/05-error-handling`](docs/05-error-handling/README.md) | Формат RFC 7807, політика статус-кодів, 19 API з помилками, [OpenAPI](docs/05-error-handling/openapi.yaml) |
| Concurrency | [`docs/06-concurrency`](docs/06-concurrency/README.md) | 6 сценаріїв: OCC, Idempotency Key + Outbox + Competing Consumers, Cache-Aside + Distributed Lock, Rate Limiter + Circuit Breaker + Bulkhead, Saga, Pub/Sub + CQRS |
| Модель даних | [`docs/07-data-model`](docs/07-data-model/README.md) | Фізичні схеми кожного сервісу і логічні посилання між ними, 20 сутностей, data retention policy (зокрема S3 versioning, черги, аналітика), consistency, consensus, batching, streaming |
| Resiliency | [`docs/08-resiliency`](docs/08-resiliency/README.md) | CID з 24 взаємодіями, RMA workbook на 49 відмов з TTD/TTR і посиланнями на алерти, RTO/RPO сховищ |
| Security | [`docs/09-security`](docs/09-security/README.md) | STRIDE для 5 флоу з DFD, 38 загроз з обчисленим ризиком, mitigation plan на 26 заходів зі статусом, терміном і залишковим ризиком |
| Deployment | [`docs/10-deployment`](docs/10-deployment/README.md) | Інфраструктура в AWS у двох AZ ([PNG](docs/10-deployment/sip-story_aws.png), [diagram.py](docs/10-deployment/diagram.py)), 21 ресурс, ємність EKS, security groups, оцінка вартості |
| Analytics | [`docs/11-analytics`](docs/11-analytics/README.md) | 15 функціональних метрик (North Star, guardrail, діагностичні) з цілями, 3 воронки, джерела подій і згода |
| Monitoring & alerting | [`docs/12-monitoring`](docs/12-monitoring/README.md) | 21 операційна метрика, 26 алертів з мін./макс. межами, політика ескалації, runbook |

## Авторське право на книжки

Застосунок пропонує лише книжки в суспільному надбанні та файли, які користувачі завантажили самі. Файли користувачів приватні й доступні лише їхнім власникам.


