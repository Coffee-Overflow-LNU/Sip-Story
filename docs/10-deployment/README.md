# Модель розгортання (Deployment)

Діаграма як код з іконками AWS: [diagram.py](diagram.py).


Sip-Story розгортається в AWS, регіон eu-central-1 (Франкфурт, найближчий до України). Усе розміщено в одному VPC у двох зонах доступності (AZ): публічні підмережі містять лише балансувальник і NAT, а сервіси та бази даних живуть у приватних підмережах. SPA роздається з CloudFront, мікросервіси працюють у Kubernetes (EKS). Локально та на навчальному стенді та сама схема запускається через Docker Compose (MinIO замість S3, RabbitMQ і PostgreSQL у контейнерах).

## 14.1 Інфраструктурна діаграма

```mermaid
flowchart TB
    User[Користувач] --> R53[Route 53<br/>DNS sip-story.app]
    R53 --> CF[CloudFront CDN<br/>+ AWS WAF]
    CF -->|статика| S3WEB[(S3<br/>React SPA)]
    CF -->|/api/*| ALB

    subgraph VPC[VPC 10.0.0.0/16, eu-central-1]
        subgraph PUB[Публічні підмережі, AZ-a і AZ-b]
            ALB[Application Load Balancer<br/>TLS через ACM]
            NAT[NAT Gateway]
        end
        subgraph APP[Приватні підмережі застосунку]
            subgraph EKS[Amazon EKS кластер]
                GW[API Gateway pods]
                SVC[7 мікросервісів<br/>по 2+ pods]
                WRK[Workers<br/>embedding, file-scan, metadata]
            end
        end
        subgraph DATA[Приватні підмережі даних]
            RDS[(RDS PostgreSQL<br/>Multi-AZ + pgvector, PostGIS)]
            REDIS[(ElastiCache Redis<br/>primary + replica)]
            MQ{{Amazon MQ RabbitMQ<br/>кластер 3 вузли}}
            CH[(ClickHouse<br/>аналітика)]
        end
    end

    ALB --> GW --> SVC
    SVC --> RDS
    SVC --> REDIS
    SVC --> MQ --> WRK
    WRK --> RDS
    SVC --> S3FILES[(S3<br/>EPUB-файли, приватний)]
    WRK --> S3FILES
    SVC --> CH
    WRK --> NAT --> EXT[Google Books, Open Library,<br/>AI embeddings API]

    ECR[(ECR<br/>Docker-образи)] -.-> EKS
    SM[Secrets Manager + KMS] -.-> EKS
    EKS -.метрики, логи, трейси.-> OBS[CloudWatch + Managed Prometheus<br/>+ Managed Grafana]
    GH[GitHub Actions CI/CD] -.deploy.-> EKS
```

## 14.2 Ресурси та їх призначення

| Ресурс | Тип / сервіс AWS | Призначення | Конфігурація MVP |
| --- | --- | --- | --- |
| Route 53 | DNS | Домен `sip-story.app`, маршрутизація на CloudFront | 1 hosted zone |
| CloudFront | CDN | Роздача SPA і кешування статики близько до користувача; проксі `/api/*` на ALB | HTTPS, HTTP/2 |
| AWS WAF | Firewall вебзастосунків | Фільтрація SQLi/XSS, rate limiting за IP, блок ботів | AWS Managed Rules |
| S3 (web) | Об'єктне сховище | Збірка React SPA | Доступ лише через CloudFront (OAC) |
| ACM | Сертифікати | TLS-сертифікати для CloudFront і ALB | Автопродовження |
| VPC | Мережа | Ізоляція ресурсів; 2 AZ × (публічна, застосунок, дані) = 6 підмереж | 10.0.0.0/16 |
| ALB | Балансувальник L7 | Розподіл запитів між pod-ами API Gateway, health-checks | У 2 AZ |
| NAT Gateway | Мережа | Вихід сервісів із приватних підмереж до зовнішніх API | 1 на MVP, 2 на production |
| Amazon EKS | Kubernetes | Запуск контейнерів Gateway, 7 сервісів, воркерів; HPA для автомасштабування | 3 вузли t3.medium, autoscaling до 6 |
| ECR | Реєстр образів | Docker-образи сервісів, сканування на вразливості | Lifecycle: 20 останніх образів |
| RDS PostgreSQL 16 | Керована БД | Схеми всіх сервісів; розширення pgvector і PostGIS | db.t4g.medium, Multi-AZ, бекапи 35 днів, шифрування KMS |
| ElastiCache Redis | Кеш у пам'яті | Кеш, rate limiting, розподілені локи, ключі ідемпотентності | cache.t4g.small, 1 primary + 1 replica |
| Amazon MQ (RabbitMQ) | Брокер повідомлень | Події між сервісами, черги воркерів, DLQ | Кластер 3 вузли, quorum queues |
| S3 (files) | Об'єктне сховище | Приватні EPUB-файли користувачів і public-domain книжки | Block Public Access, SSE-KMS, versioning |
| ClickHouse | Колонкова БД | Аналітичні події та воронки | ClickHouse Cloud (dev tier) або 1 pod на EKS |
| Secrets Manager + KMS | Секрети і ключі | Паролі БД, ключі підпису JWT, ключі зовнішніх API | Ротація кожні 90 днів |
| CloudWatch, Managed Prometheus, Managed Grafana | Спостережуваність | Логи, метрики, дашборди, алерти ([розділ 16](../12-monitoring/README.md)) | Логи 14 днів |
| GitHub Actions | CI/CD | Тести, збірка образів, деплой у EKS через Helm | Окремі середовища dev і prod |

## 14.3 Середовища та розгортання

| Середовище | Де | Особливості |
| --- | --- | --- |
| local | Docker Compose на ноутбуці | MinIO замість S3, усі сервіси в одному compose-файлі |
| dev / навчальний стенд | Один невеликий EKS-кластер або одна EC2 з Docker Compose | Мінімум ресурсів, без Multi-AZ |
| prod | Схема вище | 2 AZ, Multi-AZ RDS, автомасштабування |

Деплой: push у `main` → GitHub Actions запускає тести та сканування → збирає образи в ECR → Helm оновлює EKS через rolling update (старі pod-и працюють, доки нові не пройдуть readiness-probe). Інфраструктура описується кодом у Terraform.

## 14.4 Та сама діаграма з іконками AWS (diagrams / mingrammer)

```python
from diagrams import Diagram, Cluster
from diagrams.aws.network import Route53, CloudFront, ELB, NATGateway
from diagrams.aws.security import WAF, SecretsManager
from diagrams.aws.storage import S3
from diagrams.aws.compute import EKS, ECR
from diagrams.aws.database import RDS, ElastiCache
from diagrams.aws.integration import MQ
from diagrams.aws.management import Cloudwatch
from diagrams.onprem.client import Users

with Diagram("Sip-Story AWS", show=False, direction="LR"):
    users = Users("Користувачі")
    dns = Route53("Route 53")
    cdn = CloudFront("CloudFront")
    waf = WAF("WAF")
    web = S3("SPA")
    with Cluster("VPC eu-central-1"):
        with Cluster("Public subnets"):
            alb = ELB("ALB")
            nat = NATGateway("NAT")
        with Cluster("Private app subnets"):
            eks = EKS("EKS: gateway,\n7 services, workers")
        with Cluster("Private data subnets"):
            rds = RDS("PostgreSQL\nMulti-AZ")
            redis = ElastiCache("Redis")
            mq = MQ("RabbitMQ")
    files = S3("EPUB files")
    ecr = ECR("ECR")
    secrets = SecretsManager("Secrets")
    mon = Cloudwatch("Monitoring")

    users >> dns >> cdn >> waf
    cdn >> web
    waf >> alb >> eks
    eks >> [rds, redis, mq, files]
    eks >> nat
    ecr >> eks
    secrets >> eks
    eks >> mon
```
