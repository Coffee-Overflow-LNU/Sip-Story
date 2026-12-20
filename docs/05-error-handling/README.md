# Обробка помилок

Повна специфікація API — [openapi.yaml](openapi.yaml) (OpenAPI 3.1). Її можна відкрити в [Swagger Editor](https://editor.swagger.io) або побачити наживо в прототипі на `/docs`.


Усі сервіси повертають помилки в єдиному форматі RFC 7807 (`application/problem+json`) з машинним кодом `code`, людським повідомленням українською і `traceId` для пошуку в логах. Повна специфікація — у файлі `openapi.yaml` (OpenAPI 3.1, 19 ендпоїнтів), який можна відкрити в Swagger UI або Swagger Editor.

## Формат помилки

```json
{
  "type": "https://sip-story.app/errors/review-already-exists",
  "title": "Відгук уже існує",
  "status": 409,
  "code": "REVIEW_ALREADY_EXISTS",
  "detail": "Ви вже залишили відгук до цієї книжки. Відредагуйте наявний.",
  "instance": "/api/v1/books/3f1c.../reviews",
  "traceId": "9b2e4c1a7f0d4e21"
}
```

Поле `errors[]` заповнюється лише для 400/422. Для 429 додається заголовок `Retry-After` (секунди), для 409 через конфлікт версій — поле `currentVersion`.

## Політика статус-кодів

| HTTP | Коли | Приклади `code` | Що робить клієнт |
| --- | --- | --- | --- |
| 400 Bad Request | Запит синтаксично некоректний: зламаний JSON, неправильний тип, відсутнє обов'язкове поле, невідомий query-параметр | `MALFORMED_JSON`, `VALIDATION_FAILED`, `MISSING_IDEMPOTENCY_KEY` | Показати помилку поля; не повторювати |
| 401 Unauthorized | Немає токена, прострочений, невірний пароль | `UNAUTHENTICATED`, `TOKEN_EXPIRED`, `REFRESH_TOKEN_REUSED`, `INVALID_CREDENTIALS` | Оновити токен через `/auth/refresh` або відкрити логін |
| 403 Forbidden | Токен валідний, але прав немає | `FORBIDDEN_ROLE`, `NOT_RESOURCE_OWNER`, `ACCOUNT_SUSPENDED` | Показати «немає доступу» |
| 404 Not Found | Ресурсу немає або він приватний для іншого користувача | `BOOK_NOT_FOUND`, `CAFE_NOT_FOUND`, `FILE_NOT_FOUND` | Показати порожній стан |
| 409 Conflict | Конфлікт зі станом сервера: дублікат, застаріла версія, ключ ідемпотентності з іншим тілом | `EMAIL_ALREADY_REGISTERED`, `REVIEW_ALREADY_EXISTS`, `VERSION_CONFLICT`, `IDEMPOTENCY_KEY_REUSED`, `ALREADY_MODERATED` | Перечитати ресурс, показати diff або повідомлення |
| 422 Unprocessable Entity | Синтаксично правильно, але порушує бізнес-правило | `RATING_OUT_OF_RANGE`, `INVALID_SHELF_TRANSITION`, `QUERY_TOO_SHORT`, `FILE_TOO_LARGE`, `UNSUPPORTED_FILE_FORMAT`, `NOT_PUBLIC_DOMAIN`, `WEAK_PASSWORD` | Підсвітити поле, пояснити правило |
| 429 Too Many Requests | Перевищено ліміт | `RATE_LIMIT_EXCEEDED`, `AI_SEARCH_QUOTA_EXCEEDED`, `TOO_MANY_LOGIN_ATTEMPTS` | Чекати `Retry-After`, експоненційна затримка |
| 503 Service Unavailable | Залежність недоступна (AI-модель, Google Books), відкритий circuit breaker | `DEPENDENCY_UNAVAILABLE` | Показати фолбек (пошук за жанром) |
| 500 Internal Server Error | Непередбачена помилка; деталі не розкриваються | `INTERNAL_ERROR` | Показати `traceId` для підтримки |

Розмежування 400 і 422: 400 — «не можу прочитати запит», 422 — «прочитав, але так не можна за правилами». Розмежування 403 і 404: якщо саме існування ресурсу є приватною інформацією (чужий файл, чужа полиця), повертаємо 404.

## Перелік API та помилок

Базовий шлях `/api/v1`. ✓ — ендпоїнт може повернути цей код.

| # | Метод і шлях | Призначення | Успіх | 400 | 401 | 403 | 404 | 409 | 422 | 429 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `POST /auth/register` | Реєстрація | 201 | ✓ |  |  |  | ✓ email зайнятий | ✓ слабкий пароль | ✓ |
| 2 | `POST /auth/login` | Вхід | 200 | ✓ | ✓ | ✓ заблоковано |  |  |  | ✓ |
| 3 | `POST /auth/refresh` | Оновлення токена | 200 |  | ✓ прострочений або повторно використаний |  |  |  |  | ✓ |
| 4 | `GET /books` | Каталог з фільтром жанр/настрій | 200 | ✓ |  |  |  |  | ✓ невідомий жанр | ✓ |
| 5 | `GET /books/{bookId}` | Картка книжки | 200 | ✓ |  |  | ✓ |  |  | ✓ |
| 6 | `GET /books/{bookId}/pairing` | Кавова пара | 200 |  |  |  | ✓ |  |  | ✓ |
| 7 | `PUT /me/shelves/{bookId}` | Додати / перемістити на полицю | 200 / 201 | ✓ | ✓ |  | ✓ | ✓ версія | ✓ перехід | ✓ |
| 8 | `DELETE /me/shelves/{bookId}` | Прибрати з полиці | 204 |  | ✓ |  | ✓ | ✓ версія |  | ✓ |
| 9 | `POST /books/{bookId}/reviews` | Створити відгук | 201 | ✓ | ✓ | ✓ заблоковано | ✓ | ✓ дублікат | ✓ оцінка | ✓ |
| 10 | `PATCH /reviews/{reviewId}` | Редагувати відгук | 200 | ✓ | ✓ | ✓ не автор | ✓ | ✓ версія | ✓ | ✓ |
| 11 | `POST /recommendations/plot-search` | AI-пошук за сюжетом | 200 | ✓ | ✓ |  |  |  | ✓ довжина | ✓ квота |
| 12 | `GET /cafes` | Кав'ярні за кавою / «відчинено» / bbox | 200 | ✓ |  |  |  |  | ✓ bbox поза Львовом | ✓ |
| 13 | `GET /cafes/{cafeId}` | Картка кав'ярні | 200 |  |  |  | ✓ |  |  | ✓ |
| 14 | `PUT /cafes/{cafeId}/menu/{coffeeId}` | Партнер змінює позицію меню | 200 | ✓ | ✓ | ✓ чужий заклад | ✓ | ✓ версія | ✓ ціна | ✓ |
| 15 | `POST /me/files` | Завантажити EPUB (`Idempotency-Key`) | 202 | ✓ | ✓ |  |  | ✓ ключ / дублікат | ✓ розмір, формат | ✓ |
| 16 | `GET /me/files/{fileId}` | Статус і посилання на файл | 200 |  | ✓ |  | ✓ |  |  | ✓ |
| 17 | `PUT /me/progress/{bookId}` | Зберегти позицію читання | 200 | ✓ | ✓ |  | ✓ | ✓ застаріло | ✓ CFI | ✓ |
| 18 | `PUT /admin/pairing-rules/{ruleId}` | Змінити правило підбору | 200 | ✓ | ✓ | ✓ не адмін | ✓ | ✓ версія | ✓ | ✓ |
| 19 | `POST /admin/reviews/{reviewId}/moderation` | Модерувати відгук | 200 | ✓ | ✓ | ✓ не адмін | ✓ | ✓ вже модеровано | ✓ | ✓ |

## Фрагмент OpenAPI (повна версія — `openapi.yaml`)

```yaml
/books/{bookId}/reviews:
  post:
    tags: [Reviews]
    summary: Створити відгук до книжки
    security: [{ bearerAuth: [] }]
    parameters:
      - $ref: '#/components/parameters/BookId'
      - $ref: '#/components/parameters/IdempotencyKey'
    requestBody:
      required: true
      content:
        application/json:
          schema: { $ref: '#/components/schemas/ReviewCreate' }
    responses:
      '201': { description: Створено, content: { application/json: { schema: { $ref: '#/components/schemas/Review' } } } }
      '400': { $ref: '#/components/responses/BadRequest' }
      '401': { $ref: '#/components/responses/Unauthorized' }
      '403': { $ref: '#/components/responses/Forbidden' }
      '404': { $ref: '#/components/responses/NotFound' }
      '409':
        description: Відгук від цього користувача вже існує
        content:
          application/problem+json:
            schema: { $ref: '#/components/schemas/Problem' }
            example: { status: 409, code: REVIEW_ALREADY_EXISTS, title: Відгук уже існує }
      '422': { $ref: '#/components/responses/UnprocessableEntity' }
      '429': { $ref: '#/components/responses/TooManyRequests' }
```

## Реалізація у FastAPI

- Власний клас `AppError(status, code, title, detail, errors)` і глобальний `exception_handler`, який серіалізує його в Problem Details.
- `RequestValidationError` від Pydantic перехоплюється: помилки типу / відсутнього поля → 400 `VALIDATION_FAILED`; помилки бізнес-валідаторів (`@field_validator` з префіксом `rule:`) → 422.
- `IntegrityError` PostgreSQL на унікальному індексі → 409 з кодом, прив'язаним до назви індексу (`uq_review_user_book` → `REVIEW_ALREADY_EXISTS`).
- Gateway сам формує 401 і 429, щоб не навантажувати сервіси.
- Сервіс ніколи не повертає стек-трейс назовні; 500 містить лише `traceId`.
