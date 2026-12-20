# Високорівнева архітектура Sip-Story

Розділ 4 [SRS](srs.md).


Sip-Story — це SPA на React плюс бекенд із семи мікросервісів на FastAPI за єдиним API Gateway. Сервіси спілкуються синхронно через REST лише для читання «тут і зараз», а все, що можна відкласти (індексація, перевірка файлів, імпорт метаданих), іде асинхронно через брокер подій RabbitMQ. Кожен сервіс володіє своєю схемою в PostgreSQL (database-per-service).

## 4.1 Тип архітектури та обґрунтування

| Рішення | Чому |
| --- | --- |
| SPA (React) | Читалка й мапа потребують багатої інтерактивності без перезавантаження сторінки |
| Мікросервіси | Модулі незалежні за навантаженням: AI-пошук і читалка ресурсоємні, решта — легкі CRUD; можна масштабувати окремо |
| API Gateway | Одна точка для JWT-перевірки, rate limiting, CORS, маршрутизації |
| Event-driven (RabbitMQ) | Повільні задачі (ембединги, перевірка EPUB) не блокують користувача |
| Cloud / контейнери | Docker + Kubernetes (або Docker Compose для навчального стенду); файли в S3-сумісному сховищі |

## 4.2 Компоненти

| Сервіс | Відповідальність | Сховище |
| --- | --- | --- |
| Identity Service | Реєстрація, логін, JWT, ролі, OAuth (Google) | `identity_db` |
| Library Service | Полиці, оцінки, відгуки, «кава до книжки» | `library_db` |
| Catalog Service | Книжки, жанри, настрої; імпорт із Google Books / Open Library | `catalog_db` + Redis-кеш |
| Pairing Service | Правила «жанр/настрій → кава» | `pairing_db` |
| Cafe Service | Кав'ярні Львова, меню, години, геопошук | `cafe_db` (PostGIS) |
| Recommendation Service | Фільтр за жанром; AI-пошук за сюжетом | `reco_db` (pgvector) |
| Reader Service | EPUB-файли, прогрес читання, налаштування теми | `reader_db` + MinIO |
| Workers | Embedding Worker, File Scan Worker, Metadata Import Worker | — |

## 4.3 Діаграма компонентів (Mermaid)

```mermaid
flowchart LR
    U[Користувач<br/>браузер / телефон] --> CDN[CDN<br/>React SPA]
    U -->|HTTPS + JWT| GW[API Gateway<br/>JWT, rate limit, CORS]
    GW --> RL[(Redis<br/>ліміти, кеш, локи)]

    GW --> ID[Identity Service]
    GW --> LIB[Library Service]
    GW --> CAT[Catalog Service]
    GW --> PAIR[Pairing Service]
    GW --> CAFE[Cafe Service]
    GW --> RECO[Recommendation Service]
    GW --> READ[Reader Service]

    ID --> IDDB[(identity_db)]
    LIB --> LIBDB[(library_db)]
    CAT --> CATDB[(catalog_db)]
    PAIR --> PAIRDB[(pairing_db)]
    CAFE --> CAFEDB[(cafe_db + PostGIS)]
    RECO --> RECODB[(reco_db + pgvector)]
    READ --> READDB[(reader_db)]
    READ --> S3[(MinIO / S3<br/>EPUB-файли)]

    LIB -- події --> MQ{{RabbitMQ}}
    CAT -- події --> MQ
    CAFE -- події --> MQ
    READ -- події --> MQ
    MQ --> EW[Embedding Worker]
    MQ --> FW[File Scan Worker]
    MQ --> MW[Metadata Import Worker]

    EW --> RECODB
    EW --> AI[AI-модель ембедингів]
    FW --> S3
    MW --> GB[Google Books API]
    MW --> OL[Open Library API]
    CAFE --> MAP[Leaflet / OSM]
```

## 4.4 Те саме як код (diagrams / mingrammer)

```python
from diagrams import Diagram, Cluster
from diagrams.onprem.client import Users
from diagrams.onprem.network import Nginx
from diagrams.programming.framework import FastAPI, React
from diagrams.onprem.database import PostgreSQL
from diagrams.onprem.inmemory import Redis
from diagrams.onprem.queue import RabbitMQ
from diagrams.onprem.storage import Ceph

with Diagram("Sip-Story", show=False, direction="LR"):
    users = Users("Читачі")
    spa = React("SPA")
    gw = Nginx("API Gateway")
    redis = Redis("Redis")
    mq = RabbitMQ("RabbitMQ")
    with Cluster("Microservices"):
        svcs = [FastAPI(n) for n in ["identity", "library", "catalog",
                                     "pairing", "cafe", "reco", "reader"]]
    with Cluster("Workers"):
        workers = [FastAPI("embedding"), FastAPI("file-scan"), FastAPI("metadata")]
    db = PostgreSQL("PostgreSQL\n(schema per service)")
    files = Ceph("MinIO / S3")

    users >> spa >> gw >> svcs
    gw >> redis
    svcs >> db
    svcs >> mq >> workers
    workers >> db
    workers >> files
```

## 4.5 Розгортання

- Кожен сервіс — окремий Docker-образ, `/health` і `/ready` ендпоїнти, мінімум 2 репліки в різних зонах доступності.
- Конфігурація через змінні середовища, секрети — з AWS Secrets Manager (у Kubernetes їх підтягує External Secrets Operator).
- Деталі розгортання в AWS — у [docs/10-deployment](../10-deployment/README.md).
- Спостережуваність: структуровані логи (JSON) з `traceId`, метрики Prometheus, трасування OpenTelemetry.
