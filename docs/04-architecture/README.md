# Архітектура: UML-діаграми

Діаграма компонентів і обґрунтування типу архітектури — у [high-level-architecture.md](../03-srs/high-level-architecture.md); потік входу — у [SRS, розділ 7.4](../03-srs/srs.md#74-потік-входу-sequence). Тут — UML: варіанти використання, модель даних, стани.


## 8.1 Діаграма варіантів використання

```mermaid
flowchart LR
    Guest([Гість])
    Reader([Читач])
    Partner([Партнер-кав'ярня])
    Admin([Адміністратор])

    subgraph S[Sip-Story]
        UC1((Переглянути каталог))
        UC2((Побачити кавову пару))
        UC3((Знайти кав'ярню на мапі))
        UC4((Зареєструватися / увійти))
        UC5((Керувати полицями))
        UC6((Оцінити й написати відгук))
        UC7((Пошук за сюжетом))
        UC8((Читати EPUB))
        UC9((Завантажити власний EPUB))
        UC10((Редагувати меню закладу))
        UC11((Модерувати контент))
        UC12((Керувати правилами підбору))
    end

    Guest --- UC1 & UC2 & UC3 & UC4
    Reader --- UC5 & UC6 & UC7 & UC8 & UC9
    Reader -.успадковує.-> Guest
    Partner --- UC10
    Admin --- UC11 & UC12
    UC8 -.include.-> UC2
```

## 8.2 Модель даних (ER)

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

## 8.3 Діаграма станів книжки на полиці

```mermaid
stateDiagram-v2
    [*] --> WANT_TO_READ: додати
    [*] --> READING: почати одразу
    [*] --> READ: додати вже прочитану
    WANT_TO_READ --> READING: почати читати
    READING --> READ: завершити
    READING --> WANT_TO_READ: відкласти
    READ --> READING: перечитати
    READ --> [*]: видалити
    WANT_TO_READ --> [*]: видалити
```
