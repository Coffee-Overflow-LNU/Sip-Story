# Архітектура: UML-діаграми

Діаграма компонентів і обґрунтування типу архітектури — у [high-level-architecture.md](../03-srs/high-level-architecture.md); потік входу — у [SRS, розділ 7.4](../03-srs/srs.md#74-потік-входу-sequence). Тут — UML: варіанти використання, модель даних, стани.


## Діаграма варіантів використання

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

## Модель даних: концептуальний рівень

Тут лише сутності предметної області та зв'язки між ними, без атрибутів і службових таблиць. Фізичні схеми кожного сервісу з усіма полями, проміжна таблиця `BOOK_MOOD` для зв'язку M:N і правила для посилань між сервісами — у [docs/07-data-model](../07-data-model/README.md).

```mermaid
erDiagram
    USER ||--|{ USER_ROLE : "має"
    USER ||--o{ SHELF_ITEM : "має"
    USER ||--o{ REVIEW : "пише"
    USER ||--o{ USER_FILE : "завантажує"
    USER ||--o{ READING_PROGRESS : "має"
    USER |o--o| CAFE : "керує"
    BOOK ||--o{ SHELF_ITEM : "в"
    BOOK ||--o{ REVIEW : "отримує"
    BOOK ||--o{ READING_PROGRESS : "читається"
    BOOK ||--o| BOOK_EMBEDDING : "має вектор"
    BOOK }o--|| GENRE : "належить"
    BOOK }o--o{ MOOD : "має"
    PAIRING_RULE }o--|| COFFEE : "радить"
    PAIRING_RULE }o--|| GENRE : "для"
    PAIRING_RULE }o--o| MOOD : "для"
    CAFE ||--o{ MENU_ITEM : "пропонує"
    MENU_ITEM }o--|| COFFEE : "є"
```

Поле `version` у кожній сутності, яку можуть змінювати одночасно, — основа оптимістичного блокування ([docs/06-concurrency](../06-concurrency/README.md), сценарій 1). Унікальна пара (`user_id`, `book_id`) у `REVIEW` гарантує FR-03 на рівні БД.

## Діаграма станів книжки на полиці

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
