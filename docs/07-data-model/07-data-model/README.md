# Модель даних

## ER-діаграма

```mermaid
erDiagram
    USER ||--o{ SHELF_ITEM : "має"
    USER ||--o{ REVIEW : "пише"
    USER ||--o{ USER_FILE : "завантажує"
    USER ||--o{ READING_PROGRESS : "має"
    BOOK ||--o{ SHELF_ITEM : "в"
    BOOK ||--o{ REVIEW : "отримує"
    BOOK }o--|| GENRE : "належить"
    BOOK }o--o{ MOOD : "має"
    PAIRING_RULE }o--|| COFFEE : "радить"
    PAIRING_RULE }o--o| GENRE : "для"
    PAIRING_RULE }o--o| MOOD : "для"
    CAFE ||--o{ MENU_ITEM : "пропонує"
    MENU_ITEM }o--|| COFFEE : "є"
    USER |o--o| CAFE : "керує"

    USER {
        uuid id PK
        string email UK
        string password_hash
        string roles
        uuid cafe_id FK
        boolean suspended
        int version
    }
    BOOK {
        uuid id PK
        string title
        string author
        string external_id UK
        boolean public_domain
        vector embedding
    }
    SHELF_ITEM {
        uuid user_id PK
        uuid book_id PK
        string status
        date started_at
        string coffee_note
        int version
    }
    REVIEW {
        uuid id PK
        uuid user_id FK
        uuid book_id FK
        int rating
        text body
        string moderation
        int version
    }
    READING_PROGRESS {
        uuid user_id PK
        uuid book_id PK
        string cfi
        timestamp updated_at
        int version
    }
    USER_FILE {
        uuid id PK
        uuid owner_id FK
        string s3_key
        string sha256
        string scan_status
    }
    PAIRING_RULE {
        uuid id PK
        uuid genre_id FK
        uuid mood_id FK
        uuid coffee_id FK
        int priority
        int version
    }
    CAFE {
        uuid id PK
        string name
        point location
        jsonb opening_hours
        int version
    }
    MENU_ITEM {
        uuid cafe_id PK
        uuid coffee_id PK
        decimal price
        boolean available
    }
```

Поле `version` у кожній сутності, яку можуть змінювати одночасно, — основа оптимістичного блокування ([розділ 10](../06-concurrency/README.md), сценарій 1). Унікальна пара (`user_id`, `book_id`) у `REVIEW` гарантує FR-03 на рівні БД.


Дані розподілені за принципом database-per-service: кожен сервіс володіє своєю схемою PostgreSQL, а сервіси бачать дані один одного лише через API та події. ER-діаграма — вище. Тут описано сутності, строки зберігання та модель узгодженості.

## 11.1 Опис сутностей

| Сутність | Сервіс | Призначення | Ключові поля | Обмеження |
| --- | --- | --- | --- | --- |
| USER | Identity | Обліковий запис і ролі | `id`, `email`, `password_hash`, `roles`, `cafe_id`, `suspended`, `version` | `email` унікальний; пароль лише як хеш argon2id |
| BOOK | Catalog | Книжка в каталозі (public domain або імпортована) | `id`, `title`, `author`, `external_id`, `genre_id`, `public_domain`, `embedding` | `external_id` унікальний (захист від дублікатів імпорту); `embedding` — вектор 768 значень |
| GENRE / MOOD | Catalog | Довідники жанрів і настроїв | `id`, `name` | Невеликі, змінює лише адмін |
| SHELF\_ITEM | Library | Книжка на полиці користувача | `user_id`, `book_id`, `status`, `started_at`, `coffee_note`, `version` | Складений ключ (`user_id`, `book_id`); `status` ∈ {WANT\_TO\_READ, READING, READ} |
| REVIEW | Library | Оцінка й відгук | `id`, `user_id`, `book_id`, `rating`, `body`, `moderation`, `version` | Унікальна пара (`user_id`, `book_id`); `rating` 1–5 |
| READING\_PROGRESS | Reader | Позиція в книжці | `user_id`, `book_id`, `cfi`, `percent`, `updated_at` | Оновлюється часто (раз на 30 с читання) |
| USER\_FILE | Reader | Завантажений EPUB | `id`, `owner_id`, `s3_key`, `sha256`, `scan_status` | Файл у MinIO, у БД лише метадані; доступ тільки власнику |
| COFFEE | Pairing | Довідник напоїв | `id`, `name` | — |
| PAIRING\_RULE | Pairing | Правило «жанр / настрій → кава» | `id`, `genre_id`, `mood_id`, `coffee_id`, `priority`, `version` | OCC через `version` |
| CAFE | Cafe | Кав'ярня Львова | `id`, `name`, `location` (PostGIS point), `opening_hours`, `version` | Геоіндекс GiST для пошуку на мапі |
| MENU\_ITEM | Cafe | Напій у меню кав'ярні | `cafe_id`, `coffee_id`, `price`, `available` | Змінює лише партнер цієї кав'ярні |
| OUTBOX\_EVENT | Кожен сервіс | Події до відправки в RabbitMQ | `id`, `type`, `payload`, `created_at`, `sent_at` | Пишеться в тій самій транзакції, що й дані |
| ANALYTICS\_EVENT | Analytics (ClickHouse) | Подія поведінки користувача | `event`, `user_hash`, `ts`, `props` | Без персональних даних, лише хеш користувача |

## 11.2 Класифікація даних за data retention policy

| Клас | Що входить | Чутливість | Строк зберігання | Що відбувається після |
| --- | --- | --- | --- | --- |
| Персональні дані (PII) | `email`, ім'я, `password_hash`, OAuth-ідентифікатор | Висока | Поки акаунт активний; видалення за запитом (GDPR) — до 30 днів через сагу ([розділ 10.5](../06-concurrency/README.md)) | Повне видалення з БД; з бекапів зникають після ротації (35 днів) |
| Контент користувача | Полиці, відгуки, нотатки про каву, прогрес читання | Середня | Поки акаунт активний | Полиці й прогрес видаляються; відгуки анонімізуються («Читач») |
| Приватні файли | Завантажені EPUB | Висока (авторське право) | Поки акаунт активний або поки файл не видалено; відхилені файли — 7 днів | Видалення об'єкта з MinIO |
| Публічний каталог | Книжки public domain, жанри, кав'ярні, меню, правила підбору | Низька | Безстроково | Архівування замість видалення |
| Безпекові журнали | Логи входу, зміни ролей, дії адміністраторів (audit log) | Висока | 1 рік | Видалення |
| Технічні логи | Логи застосунку з `traceId` | Середня (можуть містити IP) | 14 днів | Автоматична ротація |
| Метрики | Prometheus | Низька | 30 днів сирі, 1 рік агреговані | Downsampling |
| Аналітика | Події поведінки, знеособлені | Низька | 13 місяців | Агрегація по місяцях, сирі події видаляються |
| Тимчасові дані | Кеш Redis, ключі ідемпотентності, refresh-denylist | Низька | Від 60 с до 30 днів (TTL) | Зникають автоматично |
| Бекапи | Знімки PostgreSQL | Висока | 35 днів (щоденні), PITR 7 днів | Ротація |

## 11.3 Consistency (узгодженість)

- **Сильна узгодженість** у межах одного сервісу: транзакції PostgreSQL (READ COMMITTED), унікальні індекси, оптимістичне блокування через `version`. Користувач одразу бачить свої зміни (read-your-writes).
- **Eventual consistency** між сервісами: дані поширюються подіями через Transactional Outbox. Приклад: після зміни меню мапа оновлюється до 60 с ([розділ 10.6](../06-concurrency/README.md)); новий опис книжки потрапляє в AI-пошук після перерахунку ембединга.
- **Обмеження впорядкованості:** події однієї сутності мають `aggregateId` і номер версії; споживач ігнорує подію зі старішою версією, ніж уже застосована.

## 11.4 Consensus

Власних алгоритмів консенсусу система не реалізує, а покладається на готові компоненти:

- **PostgreSQL (Amazon RDS Multi-AZ)** — синхронна реплікація primary → standby; автоматичний failover обирає один primary.
- **RabbitMQ quorum queues** — черги, реплікація яких побудована на алгоритмі Raft (3 вузли): повідомлення підтверджується, коли його записала більшість вузлів.
- **Kubernetes (etcd)** — стан кластера зберігається в etcd, теж на Raft; лідер-контролер обирається через Lease.
- **Outbox Relay** — щоб два екземпляри не надсилали одну подію, використовується `SELECT ... FOR UPDATE SKIP LOCKED`, а не вибір лідера.

## 11.5 Batching

| Де | Як | Навіщо |
| --- | --- | --- |
| Metadata Import Worker | Запит до Google Books до 40 книжок за раз; щонічний імпорт нових public-domain книжок з Open Library | Ліміти зовнішніх API |
| Embedding Worker | Збирає до 32 описів або чекає 2 с, потім один виклик моделі | Модель швидше обробляє пакет, ніж поодинокі запити |
| Outbox Relay | Читає до 100 подій за цикл | Менше звернень до БД і брокера |
| Analytics | SPA накопичує події й надсилає пакетом раз на 10 с або при закритті вкладки; у ClickHouse вставка пачками по 10 000 | Менше HTTP-запитів, ClickHouse ефективний на великих вставках |
| Reading progress | Позиція зберігається не частіше ніж раз на 30 с (debounce) | Не перевантажувати Reader Service |

## 11.6 Streaming

- **Потік подій домену** через RabbitMQ: `BookImported`, `ReviewCreated`, `MenuItemChanged`, `FileUploaded`, `AccountDeletionRequested`. Споживачі обробляють їх у реальному часі (проєкції, ембединги, перевірка файлів).
- **Потокова віддача EPUB**: читалка отримує файл частинами через HTTP Range-запити з presigned-посилання MinIO, а не цілим файлом.
- **Потік аналітики**: події поведінки потрапляють у ClickHouse майже в реальному часі (затримка до 1 хв), звідки будуються дашборди воронок ([розділ 15](../11-analytics/README.md)).
