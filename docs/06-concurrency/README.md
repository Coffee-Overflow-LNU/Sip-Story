# Concurrency та розподілені патерни


У системі виділено шість сценаріїв, де паралельні запити або розподіленість сервісів можуть зіпсувати дані чи продуктивність. Для кожного — проблема, обраний патерн, як саме він застосований і sequence-діаграма.

| # | Сценарій | Патерни | FR / NFR |
| --- | --- | --- | --- |
| 1 | Двоє адмінів редагують одне правило підбору | Optimistic Concurrency Control (ETag / If-Match) | FR-14, NFR-06 |
| 2 | Завантаження EPUB із повторними запитами | Idempotency Key, Transactional Outbox, Competing Consumers | FR-12, NFR-06 |
| 3 | Сотні запитів однієї ще не імпортованої книжки | Cache-Aside, Distributed Lock (Redis), Single-Flight | FR-05, NFR-01 |
| 4 | AI-пошук, коли модель повільна або недоступна | Rate Limiter (Token Bucket), Circuit Breaker, Bulkhead, Retry з backoff, Fallback | FR-09, NFR-02, NFR-05 |
| 5 | Видалення акаунта у всіх сервісах | Saga (хореографія) з компенсацією | NFR-08 |
| 6 | Партнер змінює меню, мапа має оновитися | Publish–Subscribe, CQRS read model, інвалідація кешу | FR-06, FR-13 |

## Сценарій 1 — Optimistic Concurrency Control

**Проблема.** Адміністраторки Марія та Ірина одночасно відкрили правило «Трилер → колд брю». Марія змінює каву на «еспресо тонік», Ірина — пріоритет. Без захисту друге збереження мовчки перезапише перше (lost update).

**Патерн.** Кожен рядок має поле `version`. `GET` повертає `ETag: "v7"`. Зміна приймається лише з `If-Match: "v7"`; SQL оновлює рядок умовою `WHERE id = :id AND version = :v` і збільшує версію. Якщо оновлено 0 рядків — хтось встиг раніше → 409 `VERSION_CONFLICT` з актуальною версією. Блокувань у БД немає, тож читання не гальмують.

**Де ще.** Полиці (FR-02), відгуки (FR-03), меню кав'ярні (FR-13), позиція читання (FR-10, там замість 409 — правило «перемагає більша позиція в книжці», щоб не відкотити прогрес).

```mermaid
sequenceDiagram
    actor M as Марія (адмін)
    actor I as Ірина (адмін)
    participant P as Pairing Service
    participant DB as pairing_db
    M->>P: GET /admin/pairing-rules/42
    P-->>M: 200, ETag "v7"
    I->>P: GET /admin/pairing-rules/42
    P-->>I: 200, ETag "v7"
    M->>P: PUT ... If-Match "v7" {coffee: espresso_tonic}
    P->>DB: UPDATE ... SET version=8 WHERE id=42 AND version=7
    DB-->>P: 1 рядок
    P-->>M: 200, ETag "v8"
    I->>P: PUT ... If-Match "v7" {priority: 2}
    P->>DB: UPDATE ... WHERE id=42 AND version=7
    DB-->>P: 0 рядків
    P-->>I: 409 VERSION_CONFLICT, currentVersion 8
    I->>P: GET /admin/pairing-rules/42
    P-->>I: 200, ETag "v8" (з кавою Марії)
    I->>P: PUT ... If-Match "v8" {priority: 2}
    P-->>I: 200, ETag "v9"
```

## Сценарій 2 — Idempotency Key + Transactional Outbox + Competing Consumers

**Проблема.** Оля завантажує EPUB у метро: мережа обривається, SPA повторює запит, а Оля ще й натискає кнопку вдруге. Без захисту з'являться дві копії файлу і дві задачі перевірки. Друга проблема: якщо записати файл у БД, а подію в RabbitMQ надіслати окремо, при падінні між цими кроками файл назавжди «застрягне» в статусі `PENDING`.

**Патерни.**

1. **Idempotency Key.** Клієнт генерує UUID і шле його в заголовку `Idempotency-Key`. Сервіс атомарно резервує ключ у Redis (`SET key NX EX 86400`). Повтор із тим самим ключем і тим самим хешем тіла отримує збережену відповідь; з іншим тілом — 409 `IDEMPOTENCY_KEY_REUSED`.
2. **Transactional Outbox.** Запис `user_file` і запис події `FileUploaded` у таблицю `outbox` робляться в одній транзакції PostgreSQL. Окремий relay читає outbox (`SELECT ... FOR UPDATE SKIP LOCKED`) і публікує в RabbitMQ — гарантія at-least-once.
3. **Competing Consumers.** Кілька екземплярів File Scan Worker слухають одну чергу; кожне повідомлення отримує лише один. Обробник ідемпотентний: якщо `scan_status` уже не `PENDING`, повідомлення просто підтверджується.

```mermaid
sequenceDiagram
    actor O as Оля
    participant SPA
    participant R as Reader Service
    participant Redis
    participant DB as reader_db
    participant S3 as MinIO
    participant Relay as Outbox Relay
    participant MQ as RabbitMQ
    participant W1 as Scan Worker 1
    participant W2 as Scan Worker 2
    O->>SPA: Завантажити book.epub
    SPA->>R: POST /me/files, Idempotency-Key K1
    R->>Redis: SET idem:K1 NX
    Redis-->>R: OK (перший запит)
    R->>S3: PUT object (тимчасовий ключ)
    R->>DB: BEGIN, INSERT user_file PENDING, INSERT outbox FileUploaded, COMMIT
    R->>Redis: зберегти відповідь 202 для K1
    R--xSPA: 202 (відповідь загублена мережею)
    SPA->>R: повтор POST /me/files, Idempotency-Key K1
    R->>Redis: GET idem:K1
    Redis-->>R: збережена відповідь
    R-->>SPA: 202 {fileId, status: PENDING} (без дубліката)
    Relay->>DB: SELECT FROM outbox FOR UPDATE SKIP LOCKED
    Relay->>MQ: publish FileUploaded
    Relay->>DB: позначити подію надісланою
    MQ->>W1: FileUploaded (отримує лише один воркер)
    W1->>S3: читання, перевірка ZIP/EPUB, розмір, sha256
    W1->>DB: UPDATE user_file SET scan_status=READY WHERE scan_status=PENDING
    W1->>MQ: ack
    Note over W2: W2 обробляє інші файли паралельно
```

## Сценарій 3 — Cache-Aside + Distributed Lock (Single-Flight)

**Проблема.** У соцмережах виходить пост про «Тіні забутих предків». За хвилину 300 людей відкривають книжку, якої ще немає в `catalog_db`. Кожен запит запустив би імпорт із Google Books: ліміт API вичерпається, а в БД з'являться дублікати (cache stampede).

**Патерни.** Catalog спершу дивиться в Redis (cache-aside). На промаху бере розподілене блокування `SET lock:book:{externalId} <token> NX PX 10000`. Лише власник блокування робить імпорт і записує результат у БД (з `ON CONFLICT (external_id) DO NOTHING` як другий рубіж) і в кеш. Решта запитів не йде в Google Books, а чекає на ключ кешу (коротке опитування до 2 с). Блокування знімається Lua-скриптом лише за збігом токена, щоб не зняти чуже після таймауту.

```mermaid
sequenceDiagram
    participant A as Запит A
    participant B as Запит B
    participant C as Catalog Service
    participant Redis
    participant GB as Google Books API
    participant DB as catalog_db
    A->>C: GET /books/gb:XYZ
    B->>C: GET /books/gb:XYZ
    C->>Redis: GET book:gb:XYZ (для A)
    Redis-->>C: miss
    C->>Redis: SET lock:gb:XYZ tA NX PX 10000
    Redis-->>C: OK — A власник
    C->>Redis: GET book:gb:XYZ (для B)
    Redis-->>C: miss
    C->>Redis: SET lock:gb:XYZ tB NX
    Redis-->>C: nil — блокування зайняте
    C->>GB: GET volumes/XYZ (лише для A)
    GB-->>C: метадані
    C->>DB: INSERT book ... ON CONFLICT DO NOTHING
    C->>Redis: SET book:gb:XYZ EX 3600
    C->>Redis: EVAL unlock if value == tA
    C-->>A: 200 book
    loop кожні 100 мс до 2 с
        C->>Redis: GET book:gb:XYZ (для B)
    end
    Redis-->>C: hit
    C-->>B: 200 book (без звернення до Google Books)
```

## Сценарій 4 — Rate Limiter + Circuit Breaker + Bulkhead + Fallback

**Проблема.** AI-пошук за сюжетом — найдорожча операція: виклик моделі ембедингів і векторний пошук. Якщо модель відповідає по 20 с або лежить, потоки Recommendation Service забиваються, і падає навіть звичайний фільтр за жанром.

**Патерни.**

- **Token Bucket** у Gateway (Redis): 10 AI-пошуків/хв на користувача → понад це 429 `AI_SEARCH_QUOTA_EXCEEDED` + `Retry-After`.
- **Bulkhead:** AI-виклики мають власний пул (`asyncio.Semaphore(20)`), окремий від CRUD-запитів; черга понад ліміт отримує 503 одразу.
- **Бюджет часу + Timeout + Retry:** на отримання вектора відведено 2,5 с від початку запиту. Таймаут одного виклику моделі — 1,2 с; повтор (з jitter) робиться лише для 5xx або таймауту і лише якщо до дедлайну лишилося ≥ 1,2 с. Інакше одразу фолбек. Разом із векторним пошуком (≤ 0,3 с) відповідь вкладається в ціль NFR-01: 3 с.
- **Circuit Breaker:** 5 збоїв поспіль за 30 с → стан OPEN на 30 с, запити до моделі не йдуть; потім HALF-OPEN — один пробний запит.
- **Fallback:** поки breaker відкритий — повнотекстовий пошук PostgreSQL (`tsvector`) по описах книжок, відповідь з позначкою `degraded: true`.
- **Кеш результатів:** нормалізований текст запиту → результат на 24 год.

```mermaid
sequenceDiagram
    actor O as Оля
    participant GW as API Gateway
    participant Redis
    participant RS as Recommendation Service
    participant CB as Circuit Breaker
    participant AI as Модель ембедингів
    participant DB as reco_db (pgvector)
    O->>GW: POST /recommendations/plot-search
    GW->>Redis: token bucket ai:{userId}
    alt токенів немає
        GW-->>O: 429 AI_SEARCH_QUOTA_EXCEEDED, Retry-After: 30
    else токен є
        GW->>RS: запит
        RS->>RS: Bulkhead — вільний слот у пулі AI?
        RS->>CB: embed(query)
        alt стан CLOSED
            CB->>AI: POST /embed (timeout 1,2 с, дедлайн 2,5 с)
            AI-->>CB: вектор
            CB-->>RS: вектор
            RS->>DB: векторний пошук (косинусна відстань), LIMIT 10
            DB-->>RS: 10 книжок
            RS-->>O: 200 results
        else стан OPEN (5 збоїв)
            CB-->>RS: fail fast
            RS->>DB: full-text пошук tsvector
            RS-->>O: 200 results, degraded: true
        end
    end
```

## Сценарій 5 — Saga (хореографія) для видалення акаунта

**Проблема.** Видалення акаунта (GDPR, NFR-08) зачіпає Identity, Library, Reader (включно з файлами в S3) і Recommendation. Розподіленої транзакції між різними базами немає; якщо один сервіс не впорається, дані залишаться напівстертими.

**Патерн.** Хореографічна сага через події. Identity переводить акаунт у стан `DELETION_PENDING` (вхід заблоковано) і публікує `AccountDeletionRequested` через outbox. Кожен сервіс видаляє свої дані ідемпотентно й публікує `…DataDeleted`. Identity збирає підтвердження; коли є всі — остаточно видаляє акаунт. Якщо сервіс повідомив про неможливість (наприклад, адмін поставив юридичне утримання відгуку) — компенсація: акаунт повертається в `ACTIVE`, користувач отримує пояснення. Таймаут саги — 24 год, після нього повторна публікація.

```mermaid
sequenceDiagram
    actor U as Читач
    participant ID as Identity Service
    participant MQ as RabbitMQ
    participant L as Library Service
    participant RD as Reader Service
    participant RC as Recommendation Service
    U->>ID: DELETE /me (повторна автентифікація)
    ID->>ID: status = DELETION_PENDING, outbox
    ID-->>U: 202 Accepted
    ID->>MQ: AccountDeletionRequested
    par паралельно
        MQ->>L: подія
        L->>L: видалити полиці, анонімізувати відгуки
        L->>MQ: LibraryDataDeleted
    and
        MQ->>RD: подія
        RD->>RD: видалити прогрес, файли з S3
        RD->>MQ: ReaderDataDeleted
    and
        MQ->>RC: подія
        RC->>RC: видалити історію пошуків
        RC->>MQ: RecoDataDeleted
    end
    MQ->>ID: усі підтвердження
    alt усі 3 сервіси успішні
        ID->>ID: hard delete, status = DELETED
    else хтось повернув DeletionRejected
        ID->>ID: компенсація: status = ACTIVE
        ID->>MQ: AccountDeletionCancelled
    end
```

## Сценарій 6 — Publish–Subscribe + CQRS read model для мапи

**Проблема.** Мапа (FR-06) — найпопулярніший запит: «кав'ярні, де є колд брю і відчинено зараз». Рахувати це щоразу з таблиць меню дорого, а коли Андрій вимикає колд брю, мапа має оновитися за ≤ 60 с.

**Патерн.** Запис і читання розділено (CQRS). Партнер змінює меню у write-моделі (`menu_item`, з OCC зі сценарію 1). Cafe Service публікує `MenuItemChanged` у fanout-обмінник RabbitMQ. Підписник Map Projector оновлює денормалізовану таблицю `cafe_by_coffee` і видаляє ключі кешу `map:{coffeeId}`. Pairing Service окремо слухає ту саму подію, якщо кава зникла з усіх закладів. Читання мапи — один запит до проєкції з кешем 60 с.

```mermaid
sequenceDiagram
    actor A as Андрій (партнер)
    participant CS as Cafe Service (write)
    participant DB as cafe_db
    participant MQ as RabbitMQ fanout
    participant MP as Map Projector
    participant Redis
    actor O as Оля
    A->>CS: PUT /cafes/7/menu/cold_brew {available:false}, If-Match "v3"
    CS->>DB: UPDATE menu_item + INSERT outbox (одна транзакція)
    CS-->>A: 200, ETag "v4"
    CS->>MQ: MenuItemChanged (через outbox relay)
    MQ->>MP: подія
    MP->>DB: UPDATE cafe_by_coffee (проєкція)
    MP->>Redis: DEL map:cold_brew
    O->>CS: GET /cafes?coffeeId=cold_brew&openNow=true
    CS->>Redis: GET map:cold_brew
    Redis-->>CS: miss
    CS->>DB: SELECT FROM cafe_by_coffee
    CS->>Redis: SET map:cold_brew EX 60
    CS-->>O: 200 (без кав'ярні Андрія)
```
