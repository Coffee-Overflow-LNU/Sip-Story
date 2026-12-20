# Модель даних

Дані розподілено за принципом **database-per-service**: кожен сервіс володіє своєю схемою PostgreSQL і не читає та не пише чужі таблиці. Тому модель описано на двох рівнях:

1. **Фізичні схеми сервісів** — окрема ER-діаграма на кожен сервіс. Зовнішні ключі (FK) існують лише всередині однієї схеми.
2. **Логічні посилання між сервісами** — ідентифікатори сутностей іншого сервісу без FK. Їх цілісність тримається на перевірці через API та подіях ([нижче](#логічні-посилання-між-сервісами)).

Усього 20 сутностей: 17 у схемах PostgreSQL сервісів, 2 службові таблиці, які є в кожній схемі (`OUTBOX_EVENT`, `PROCESSED_EVENT`), і таблиця подій аналітики в ClickHouse. Таблиця [«Опис сутностей»](#опис-сутностей) і діаграми містять однаковий набір полів.

Позначення на діаграмах: `PK` — первинний ключ, `FK` — зовнішній ключ у межах схеми, `UK` — унікальне поле. Коментар «→ сервіс.сутність» означає логічне посилання на інший сервіс, без FK.

## Карта сервісів і логічних посилань

Суцільна стрілка — дані в межах сервісу, пунктирна — логічне посилання на сутність іншого сервісу (лише ідентифікатор).

```mermaid
flowchart LR
    subgraph identity[Identity · identity_db]
        USER
        USER_ROLE
        AUDIT_LOG
    end
    subgraph catalog[Catalog · catalog_db]
        BOOK
        GENRE
        MOOD
        BOOK_MOOD
    end
    subgraph reco[Recommendation · reco_db]
        BOOK_EMBEDDING
    end
    subgraph library[Library · library_db]
        SHELF_ITEM
        REVIEW
    end
    subgraph reader[Reader · reader_db]
        READING_PROGRESS
        USER_FILE
    end
    subgraph pairing[Pairing · pairing_db]
        COFFEE
        PAIRING_RULE
    end
    subgraph cafe[Cafe · cafe_db]
        CAFE
        MENU_ITEM
        CAFE_BY_COFFEE
    end

    USER --> USER_ROLE
    USER --> AUDIT_LOG
    BOOK --> BOOK_MOOD
    MOOD --> BOOK_MOOD
    GENRE --> BOOK
    COFFEE --> PAIRING_RULE
    CAFE --> MENU_ITEM

    SHELF_ITEM -.->|user_id| USER
    SHELF_ITEM -.->|book_id| BOOK
    REVIEW -.->|book_id| BOOK
    READING_PROGRESS -.->|book_id| BOOK
    USER_FILE -.->|owner_id| USER
    BOOK_EMBEDDING -.->|book_id| BOOK
    PAIRING_RULE -.->|genre_id, mood_id| GENRE
    MENU_ITEM -.->|coffee_id| COFFEE
    USER -.->|cafe_id| CAFE
```

## Фізичні схеми сервісів

### Identity — `identity_db`

Ролі винесено в окрему таблицю: в одного користувача їх може бути кілька (наприклад, `reader` і `cafe_owner`).

```mermaid
erDiagram
    USER ||--|{ USER_ROLE : "має ролі"
    USER ||--o{ AUDIT_LOG : "дії"
    USER {
        uuid id PK
        string email UK
        string password_hash
        string display_name
        string oauth_subject UK "nullable, Google OAuth"
        uuid cafe_id "→ cafe.cafe, лише для партнера"
        boolean suspended
        int version
        timestamp created_at
    }
    USER_ROLE {
        uuid user_id PK, FK
        string role PK "reader | cafe_owner | admin"
        timestamp granted_at
    }
    AUDIT_LOG {
        uuid id PK
        uuid actor_id FK "nullable після видалення акаунта"
        string action
        string target
        string ip "повна IP-адреса"
        timestamp ts
    }
```

### Catalog — `catalog_db`

Зв'язок «книжка — настрій» має тип M:N, тому на фізичному рівні він реалізований проміжною таблицею `BOOK_MOOD`.

```mermaid
erDiagram
    GENRE ||--o{ BOOK : "жанр"
    BOOK ||--o{ BOOK_MOOD : ""
    MOOD ||--o{ BOOK_MOOD : ""
    GENRE {
        uuid id PK
        string name UK
    }
    MOOD {
        uuid id PK
        string name UK
    }
    BOOK {
        uuid id PK
        string title
        string author
        int year
        text description
        string external_id UK "Google Books / Open Library"
        uuid genre_id FK
        boolean public_domain
        string cover_key "ключ обкладинки в S3"
        int version
        timestamp updated_at
    }
    BOOK_MOOD {
        uuid book_id PK, FK
        uuid mood_id PK, FK
    }
```

### Recommendation — `reco_db`

Вектори для AI-пошуку живуть у схемі Recommendation, а не в `BOOK`. Сервіс отримує текст книжки з події `BookImported` / `BookUpdated` і рахує ембединг сам, тож не читає `catalog_db`.

```mermaid
erDiagram
    BOOK_EMBEDDING {
        uuid book_id PK "→ catalog.book"
        vector embedding "768 значень, індекс HNSW"
        string model_version
        int book_version "версія книжки, з якої пораховано"
        timestamp updated_at
    }
```

### Library — `library_db`

```mermaid
erDiagram
    SHELF_ITEM {
        uuid user_id PK "→ identity.user"
        uuid book_id PK "→ catalog.book"
        string status "WANT_TO_READ | READING | READ"
        date started_at
        date finished_at
        uuid coffee_id "→ pairing.coffee, nullable"
        string coffee_note "до 280 символів"
        int version
        timestamp updated_at
    }
    REVIEW {
        uuid id PK
        uuid user_id "→ identity.user"
        uuid book_id "→ catalog.book"
        int rating "1–5"
        text body "до 5000 символів"
        uuid coffee_id "→ pairing.coffee, nullable"
        string moderation "PENDING | APPROVED | REJECTED"
        int version
        timestamp created_at
    }
```

`SHELF_ITEM` і `REVIEW` не мають FK між собою: це незалежні дії читача. Пара (`user_id`, `book_id`) у `REVIEW` має унікальний індекс, що гарантує FR-03 на рівні БД.

### Reader — `reader_db`

```mermaid
erDiagram
    READING_PROGRESS {
        uuid user_id PK "→ identity.user"
        uuid book_id PK "→ catalog.book або reader.user_file"
        string cfi "позиція в EPUB"
        decimal percent "0–100"
        int version
        timestamp updated_at
    }
    USER_FILE {
        uuid id PK
        uuid owner_id "→ identity.user"
        string title
        string s3_key UK
        string sha256
        bigint size_bytes
        string scan_status "PENDING | READY | REJECTED"
        string reject_reason "nullable"
        timestamp created_at
    }
```

### Pairing — `pairing_db`

```mermaid
erDiagram
    COFFEE ||--o{ PAIRING_RULE : "радить"
    COFFEE {
        uuid id PK
        string name UK
        text description
    }
    PAIRING_RULE {
        uuid id PK
        uuid genre_id "→ catalog.genre"
        uuid mood_id "→ catalog.mood, nullable"
        uuid coffee_id FK
        int priority
        int version
    }
```

### Cafe — `cafe_db`

`CAFE_BY_COFFEE` — read model для мапи. Її оновлює проєктор з подій `MenuItemChanged` (див. [docs/06-concurrency](../06-concurrency/README.md), сценарій 6).

```mermaid
erDiagram
    CAFE ||--o{ MENU_ITEM : "пропонує"
    CAFE ||--o{ CAFE_BY_COFFEE : "проєкція"
    CAFE {
        uuid id PK
        string name
        string address
        point location "PostGIS, індекс GiST"
        jsonb opening_hours
        int version
    }
    MENU_ITEM {
        uuid cafe_id PK, FK
        uuid coffee_id PK "→ pairing.coffee"
        decimal price
        boolean available
        int version
    }
    CAFE_BY_COFFEE {
        uuid coffee_id PK "→ pairing.coffee"
        uuid cafe_id PK, FK
        boolean available
        int source_version "версія MENU_ITEM"
        timestamp updated_at
    }
```

### Службові таблиці кожної схеми

Ці таблиці є в кожній схемі сервісу, який публікує або споживає події.

```mermaid
erDiagram
    OUTBOX_EVENT {
        uuid id PK
        string aggregate_type
        uuid aggregate_id
        int aggregate_version
        string type "наприклад, MenuItemChanged"
        jsonb payload "лише ідентифікатори, без PII"
        timestamp created_at
        timestamp sent_at "nullable"
    }
    PROCESSED_EVENT {
        uuid event_id PK
        string consumer
        timestamp processed_at
    }
```

### Аналітика — ClickHouse

```mermaid
erDiagram
    ANALYTICS_EVENT {
        uuid event_id PK
        string event_name
        string anonymous_id "випадковий id пристрою"
        string user_pseudo_id "HMAC(user_id), nullable до входу"
        string session_id
        string source "звідки перехід, наприклад pairing"
        string origin "client | server"
        datetime ts
        datetime received_at
        string props "JSON без PII"
    }
```

## Логічні посилання між сервісами

FK між схемами різних сервісів неможливі, тому кожне посилання має свій механізм цілісності.

| Посилання | Як перевіряється під час запису | Що відбувається, коли ціль зникає |
| --- | --- | --- |
| `SHELF_ITEM.book_id`, `REVIEW.book_id`, `READING_PROGRESS.book_id` → `catalog.book` | Library і Reader перевіряють існування книжки запитом до Catalog API (з кешем у Redis на 10 хв) | Книжки з каталогу не видаляються, лише архівуються, тож посилання не «висне» |
| `*.user_id`, `USER_FILE.owner_id` → `identity.user` | `user_id` береться з перевіреного JWT, а не з тіла запиту | Подія `AccountDeletionRequested` запускає сагу: кожен сервіс видаляє або анонімізує свої рядки ([docs/06-concurrency](../06-concurrency/README.md), сценарій 5) |
| `BOOK_EMBEDDING.book_id` → `catalog.book` | Рядок створює лише обробник події `BookImported` | `BookArchived` видаляє вектор з пошуку |
| `PAIRING_RULE.genre_id`, `mood_id` → `catalog.genre`, `catalog.mood` | Адмін-API Pairing перевіряє id через Catalog API | Довідники не видаляються, лише перейменовуються |
| `MENU_ITEM.coffee_id`, `SHELF_ITEM.coffee_id`, `REVIEW.coffee_id` → `pairing.coffee` | Перевірка через Pairing API; довідник із 12 записів кешується | Напої не видаляються, лише позначаються неактивними |
| `USER.cafe_id` → `cafe.cafe` | Прив'язку робить адмін; Identity перевіряє id через Cafe API | Закриття кав'ярні знімає роль `cafe_owner` подією `CafeClosed` |

## Опис сутностей

| Сутність | Сервіс | Призначення | Поля | Обмеження |
| --- | --- | --- | --- | --- |
| USER | Identity | Обліковий запис | `id`, `email`, `password_hash`, `display_name`, `oauth_subject`, `cafe_id`, `suspended`, `version`, `created_at` | `email` і `oauth_subject` унікальні; пароль лише як хеш argon2id; `cafe_id` — логічне посилання |
| USER\_ROLE | Identity | Ролі користувача | `user_id`, `role`, `granted_at` | Складений PK (`user_id`, `role`); `role` ∈ {reader, cafe\_owner, admin} |
| BOOK | Catalog | Книжка в каталозі | `id`, `title`, `author`, `year`, `description`, `external_id`, `genre_id`, `public_domain`, `cover_key`, `version`, `updated_at` | `external_id` унікальний (захист від дублікатів імпорту); FK `genre_id` |
| GENRE | Catalog | Довідник жанрів | `id`, `name` | `name` унікальний; змінює лише адмін |
| MOOD | Catalog | Довідник настроїв | `id`, `name` | `name` унікальний; змінює лише адмін |
| BOOK\_MOOD | Catalog | Проміжна таблиця M:N «книжка — настрій» | `book_id`, `mood_id` | Складений PK; обидва поля — FK |
| BOOK\_EMBEDDING | Recommendation | Вектор для AI-пошуку | `book_id`, `embedding`, `model_version`, `book_version`, `updated_at` | Вектор 768 значень, індекс HNSW (pgvector) |
| SHELF\_ITEM | Library | Книжка на полиці | `user_id`, `book_id`, `status`, `started_at`, `finished_at`, `coffee_id`, `coffee_note`, `version`, `updated_at` | Складений PK (`user_id`, `book_id`); `status` ∈ {WANT\_TO\_READ, READING, READ} |
| REVIEW | Library | Оцінка й відгук | `id`, `user_id`, `book_id`, `rating`, `body`, `coffee_id`, `moderation`, `version`, `created_at` | Унікальна пара (`user_id`, `book_id`); `rating` 1–5 |
| READING\_PROGRESS | Reader | Позиція в книжці | `user_id`, `book_id`, `cfi`, `percent`, `version`, `updated_at` | Складений PK; пишеться не частіше ніж раз на 30 с |
| USER\_FILE | Reader | Завантажений EPUB | `id`, `owner_id`, `title`, `s3_key`, `sha256`, `size_bytes`, `scan_status`, `reject_reason`, `created_at` | Файл у S3 (локально MinIO), у БД лише метадані; унікальна пара (`owner_id`, `sha256`) — той самий файл не завантажується двічі; доступ тільки власнику |
| COFFEE | Pairing | Довідник напоїв | `id`, `name`, `description` | `name` унікальний |
| PAIRING\_RULE | Pairing | Правило «жанр / настрій → кава» | `id`, `genre_id`, `mood_id`, `coffee_id`, `priority`, `version` | FK `coffee_id`; OCC через `version` |
| CAFE | Cafe | Кав'ярня Львова | `id`, `name`, `address`, `location`, `opening_hours`, `version` | `location` — PostGIS point з індексом GiST |
| MENU\_ITEM | Cafe | Напій у меню кав'ярні | `cafe_id`, `coffee_id`, `price`, `available`, `version` | Складений PK; змінює лише партнер цієї кав'ярні |
| CAFE\_BY\_COFFEE | Cafe | Read model мапи «кава → кав'ярні» | `coffee_id`, `cafe_id`, `available`, `source_version`, `updated_at` | Оновлюється лише подіями; стару подію відкидає `source_version` |
| AUDIT\_LOG | Identity | Журнал безпеки: входи, зміни ролей, дії адмінів | `id`, `actor_id`, `action`, `target`, `ip`, `ts` | Лише додавання (append-only); сервіси шлють записи подією `AuditRecorded` |
| OUTBOX\_EVENT | Кожен сервіс | Події до відправки в RabbitMQ | `id`, `aggregate_type`, `aggregate_id`, `aggregate_version`, `type`, `payload`, `created_at`, `sent_at` | Пишеться в тій самій транзакції, що й дані |
| PROCESSED\_EVENT | Кожен сервіс-споживач | Ідемпотентність споживача | `event_id`, `consumer`, `processed_at` | PK `event_id`: повторна доставка не обробляється вдруге |
| ANALYTICS\_EVENT | Analytics (ClickHouse) | Подія поведінки | `event_id`, `event_name`, `anonymous_id`, `user_pseudo_id`, `session_id`, `source`, `origin`, `ts`, `received_at`, `props` | Псевдонімізовані дані, див. retention нижче |

## Класифікація даних за data retention policy

| Клас | Що входить | Чутливість | Строк зберігання | Що відбувається після |
| --- | --- | --- | --- | --- |
| Персональні дані (PII) | `email`, ім'я, `password_hash`, `oauth_subject` | Висока | Поки акаунт активний; видалення за запитом (GDPR) — до 30 днів через сагу | Рядки видаляються з БД; `user_id` записується в список видалених (без PII), щоб повторити видалення після відновлення з бекапу |
| Контент користувача | Полиці, відгуки, нотатки про каву, прогрес читання | Середня | Поки акаунт активний | Полиці й прогрес видаляються; відгуки анонімізуються («Читач»), `user_id` у них обнуляється |
| Приватні файли | Завантажені EPUB у S3 | Висока (авторське право) | Поки акаунт активний або файл не видалено; відхилені файли — 7 днів | Див. «Видалення файлів при версіонуванні S3» нижче |
| Публічний каталог | Книжки public domain, жанри, настрої, кав'ярні, меню, правила підбору | Низька | Безстроково | Архівування замість видалення |
| Безпекові журнали | `AUDIT_LOG`: входи, зміни ролей, дії адмінів, повна IP-адреса | Висока | 1 рік | Видалення; після видалення акаунта `actor_id` обнуляється, запис дії лишається |
| Технічні логи | Логи застосунку з `traceId` | Середня | 14 днів | Автоматична ротація. IP маскується до /24 ще в застосунку, email і токени не логуються |
| Метрики | Prometheus | Низька | 30 днів сирі, 1 рік агреговані | Downsampling |
| Аналітика: сирі події | `ANALYTICS_EVENT` з `anonymous_id` і `user_pseudo_id` | Середня: псевдонімізовані дані — досі персональні за GDPR | 13 місяців | Див. «Аналітика і видалення акаунта» нижче |
| Аналітика: агрегати | Денні й місячні показники без ідентифікаторів | Низька: анонімні | Безстроково | — |
| Події в черзі | Повідомлення RabbitMQ у робочих чергах | Низька: лише ідентифікатори, без PII | До підтвердження обробки; TTL черги 24 год | Після 3 невдалих спроб — у DLQ |
| Dead Letter Queue | Повідомлення, які не вдалося обробити | Низька | 7 днів (TTL повідомлення в DLQ) | Розбір за runbook, потім видалення TTL-ом |
| Outbox | `OUTBOX_EVENT` | Низька | Ненадіслані — до відправки; надіслані — 7 днів | Щоденна задача видаляє рядки з `sent_at` старше 7 днів |
| Оброблені події | `PROCESSED_EVENT` | Низька | 14 днів (довше за максимальне вікно повторної доставки) | Щоденне видалення |
| Тимчасові дані | Кеш Redis, ключі ідемпотентності, refresh-denylist | Низька | Від 60 с до 30 днів (TTL) | Зникають автоматично |
| Бекапи | Знімки PostgreSQL | Висока | 35 днів (щоденні), PITR 7 днів | Ротація; бекапи не редагуються, але після відновлення список видалених `user_id` застосовується повторно |

### Видалення файлів при версіонуванні S3

На бакеті з файлами користувачів увімкнено versioning (захист від випадкового перезапису, [docs/10-deployment](../10-deployment/README.md)). Звичайний `DELETE` лише додає delete marker, а попередні версії лишаються. Тому видалення файла для GDPR — повне:

1. Reader Service видаляє **всі версії** об'єкта (`ListObjectVersions` → `DeleteObject` з `versionId` для кожної) і delete marker.
2. Страховка — lifecycle-правило бакета: `NoncurrentVersionExpiration` через 1 день і `ExpiredObjectDeleteMarker`. Навіть якщо крок 1 не дійшов до кінця, стара версія зникне не пізніше ніж за добу.
3. Бакет не реплікується в інший регіон, тож копій поза ним немає.

### Аналітика і видалення акаунта

`user_pseudo_id` = HMAC-SHA256(`user_id`, секрет у Secrets Manager). Це **псевдонімізація**: маючи секрет, подію можна зв'язати з людиною, тому за GDPR це персональні дані. Після видалення акаунта:

1. Analytics отримує подію `AccountDeletionRequested` (частина саги).
2. Видаляє сирі події користувача: `ALTER TABLE analytics_event DELETE WHERE user_pseudo_id = :pid`, а також події з його `anonymous_id`, які були склеєні з акаунтом. Строк — до 30 днів, як і для решти PII.
3. Агрегати без ідентифікаторів залишаються: вони вже анонімні.

## Consistency (узгодженість)

- **Сильна узгодженість** у межах одного сервісу: транзакції PostgreSQL (READ COMMITTED), унікальні індекси, FK усередині схеми, оптимістичне блокування через `version`. Користувач одразу бачить свої зміни (read-your-writes).
- **Eventual consistency** між сервісами: дані поширюються подіями через Transactional Outbox. Приклад: після зміни меню мапа оновлюється до 60 с ([docs/06-concurrency](../06-concurrency/README.md), сценарій 6); новий опис книжки потрапляє в AI-пошук після перерахунку ембединга.
- **Обмеження впорядкованості:** події однієї сутності мають `aggregate_id` і `aggregate_version`; споживач ігнорує подію зі старішою версією, ніж уже застосована.

## Consensus

Власних алгоритмів консенсусу система не реалізує, а покладається на готові компоненти:

- **PostgreSQL (Amazon RDS Multi-AZ)** — синхронна реплікація primary → standby; автоматичний failover обирає один primary.
- **RabbitMQ quorum queues** — черги, реплікація яких побудована на алгоритмі Raft (3 вузли): повідомлення підтверджується, коли його записала більшість вузлів.
- **Kubernetes (etcd)** — стан кластера зберігається в etcd, теж на Raft; лідер-контролер обирається через Lease.
- **Outbox Relay** — щоб два екземпляри не надсилали одну подію, використовується `SELECT ... FOR UPDATE SKIP LOCKED`, а не вибір лідера.

## Batching

| Де | Як | Навіщо |
| --- | --- | --- |
| Metadata Import Worker | Запит до Google Books до 40 книжок за раз; щонічний імпорт нових public-domain книжок з Open Library | Ліміти зовнішніх API |
| Embedding Worker | Збирає до 32 описів або чекає 2 с, потім один виклик моделі | Модель швидше обробляє пакет, ніж поодинокі запити |
| Outbox Relay | Читає до 100 подій за цикл | Менше звернень до БД і брокера |
| Analytics | SPA накопичує події й надсилає пакетом раз на 10 с або при закритті вкладки; у ClickHouse вставка пачками по 10 000 | Менше HTTP-запитів, ClickHouse ефективний на великих вставках |
| Reading progress | Позиція зберігається не частіше ніж раз на 30 с (debounce) | Не перевантажувати Reader Service |

## Streaming

- **Потік подій домену** через RabbitMQ: `BookImported`, `ReviewCreated`, `MenuItemChanged`, `FileUploaded`, `AccountDeletionRequested`. Споживачі обробляють їх у реальному часі (проєкції, ембединги, перевірка файлів).
- **Потокова віддача EPUB**: читалка отримує файл частинами через HTTP Range-запити до CloudFront (з підписаною cookie, див. [docs/09-security](../09-security/README.md), флоу 2), а не цілим файлом.
- **Потік аналітики**: події поведінки потрапляють у ClickHouse майже в реальному часі (затримка до 1 хв), звідки будуються дашборди воронок ([docs/11-analytics](../11-analytics/README.md)).

**Чому RabbitMQ, а не Kafka.** Звичайні черги RabbitMQ видаляють повідомлення після підтвердження, тож повторно прочитати історію подій (replay) не можна. Для MVP це прийнятно:

- потік малий — тисячі подій на день, а не мільйони;
- потрібні маршрутизація за типом події, DLQ і competing consumers, які RabbitMQ дає з коробки, а Amazon MQ — як керований сервіс;
- проєкції (`CAFE_BY_COFFEE`, `BOOK_EMBEDDING`) можна перебудувати не з історії подій, а з таблиць-джерел: окрема задача backfill читає `MENU_ITEM` або `BOOK` через API сервісу-власника.

Якщо replay знадобиться (наприклад, нові споживачі мають прочитати всю історію), перший крок — RabbitMQ Streams на тому самому брокері, другий — Amazon MSK (Kafka).
