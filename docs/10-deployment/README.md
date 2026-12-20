# Модель розгортання (Deployment)

Sip-Story розгортається в AWS, регіон eu-central-1 (Франкфурт, найближчий до України). Усе розміщено в одному VPC у двох зонах доступності (AZ). У кожній AZ є три підмережі:

- **публічна** — лише ALB і NAT Gateway;
- **застосунку** — вузли EKS;
- **даних** — RDS, Redis, RabbitMQ.

Доступ до сервісів AWS (S3, ECR, Secrets Manager, STS, CloudWatch Logs) іде через VPC endpoints, а не через NAT.

## Інфраструктурна діаграма

![Sip-Story в AWS: дві зони доступності, EKS, RDS Multi-AZ, Redis, RabbitMQ, ClickHouse, CloudFront з WAF](sip-story_aws.png)

Діаграму згенеровано кодом із [diagram.py](diagram.py) бібліотекою diagrams (mingrammer). Щоб оновити PNG: `pip install diagrams` (потрібен Graphviz), потім `python diagram.py`.

Як читати діаграму:

- **WAF** не окремий мережевий хоп, а web ACL, прикріплений до CloudFront. Тому весь трафік — і до SPA, і до API, і до файлів — проходить через WAF.
- **ALB** приймає з'єднання лише від CloudFront: security group дозволяє тільки керований список адрес CloudFront (`com.amazonaws.global.cloudfront.origin-facing`). Обійти WAF напряму через ALB неможливо.
- **Пунктир між AZ** — реплікація: RDS primary → standby (синхронна), Redis primary → replica, вузли кластера RabbitMQ.

## Сервіси в кластері

Сім доменних мікросервісів, API Gateway і воркери працюють у EKS. Кожен deployment має щонайменше 2 репліки, розподілені між AZ (`topologySpreadConstraints`).

| Компонент | Тип | Репліки (мін–макс) | CPU / пам'ять на pod (requests) | Призначення |
| --- | --- | --- | --- | --- |
| API Gateway | Deployment | 2–10 | 250m / 256 Mi | Перевірка JWT, ліміти, маршрутизація |
| Identity | Deployment | 2–4 | 100m / 256 Mi | Реєстрація, вхід, ролі |
| Library | Deployment | 2–6 | 100m / 256 Mi | Полиці, відгуки |
| Catalog | Deployment | 2–6 | 100m / 256 Mi | Каталог, картки книжок |
| Pairing | Deployment | 2–4 | 100m / 256 Mi | Кавові пари |
| Cafe | Deployment | 2–4 | 100m / 256 Mi | Кав'ярні, меню, мапа |
| Recommendation | Deployment | 2–6 | 200m / 512 Mi | AI-пошук, pgvector |
| Reader | Deployment | 2–4 | 100m / 256 Mi | Читалка, файли |
| Outbox Relay | Deployment | 2 | 50m / 128 Mi | Відправка подій з outbox у RabbitMQ |
| Map Projector | Deployment | 1–3 (KEDA) | 100m / 128 Mi | Проєкція `CAFE_BY_COFFEE` |
| Embedding Worker | Deployment | 1–3 (KEDA) | 250m / 512 Mi | Ембединги для пошуку |
| File Scan Worker | Deployment | 1–3 (KEDA) | 500m / 1,5 Gi | Перевірка EPUB, ClamAV |
| Metadata Import Worker | CronJob | 1 | 100m / 256 Mi | Нічний імпорт каталогу |
| Analytics Collector | Deployment | 2 | 100m / 128 Mi | Приймання подій `/events` |
| ClickHouse | StatefulSet | 1 | 1 / 4 Gi | Аналітика, окремий вузол |
| Egress-проксі | Deployment | 2 | 100m / 128 Mi | Вихід назовні лише на дозволені домени |

## Оцінка ємності EKS

Сума requests при мінімальній кількості реплік:

| Група | CPU | Пам'ять |
| --- | --- | --- |
| API Gateway і 7 сервісів (16 pod-ів) | 2,1 vCPU | 4,5 Gi |
| Воркери, relay, collector, egress-проксі (10 pod-ів) | 1,5 vCPU | 3,1 Gi |
| Платформа: колектор метрик для Managed Prometheus, KEDA, Linkerd (control plane і sidecar у кожному pod) | 1,3 vCPU | 2,4 Gi |
| DaemonSet-и на кожному вузлі (Fluent Bit, node-exporter, OpenTelemetry, VPC CNI, kube-proxy) × 4 вузли | 1,8 vCPU | 3 Gi |
| **Разом** | **6,7 vCPU** | **13 Gi** |

Висновки:

- **3 × t3.medium** (2 vCPU, 4 Gi) дають близько 5,8 vCPU і 10 Gi для pod-ів і максимум 17 pod-ів на вузол. Цього **не вистачає** навіть на мінімальну кількість реплік.
- **4 × t3.large** (по 2 на AZ) дають близько 7,7 vCPU і 28 Gi, до 35 pod-ів на вузол. Requests займають близько 87 % CPU, тож Cluster Autoscaler додає вузли до 8, коли HPA масштабує сервіси. Пам'яті вистачає з запасом.
- **ClickHouse** працює на окремому вузлі t3.large з taint, щоб великі аналітичні запити не забирали ресурси в API.

## Ресурси та їх призначення

| Ресурс | Тип / сервіс AWS | Призначення | Конфігурація |
| --- | --- | --- | --- |
| Route 53 | DNS | Домен `sip-story.app`, health check | 1 hosted zone |
| CloudFront | CDN | SPA, проксі `/api/*` на ALB, файли `/files/*` із підписаними cookie | HTTPS, HTTP/2, Origin Access Control для S3 |
| AWS WAF | Firewall вебзастосунків | SQLi/XSS-правила, rate limiting за IP, блок ботів | Web ACL на CloudFront, AWS Managed Rules |
| ACM | Сертифікати | TLS для CloudFront (регіон us-east-1) і ALB | Автопродовження |
| S3 (web) | Об'єктне сховище | Збірка React SPA | Доступ лише через CloudFront (OAC) |
| S3 (files) | Об'єктне сховище | EPUB користувачів, обкладинки | Block Public Access, SSE-KMS, versioning, lifecycle для старих версій ([docs/07-data-model](../07-data-model/README.md)) |
| VPC | Мережа | 2 AZ × 3 підмережі (публічна, застосунку, даних) | 10.0.0.0/16 |
| ALB | Балансувальник L7 | Запити на pod-и API Gateway, health-checks | У 2 AZ, приймає лише CloudFront |
| NAT Gateway × 2 | Мережа | Вихід до зовнішніх API (Google Books, AI-модель, Google OAuth) | По одному в кожній AZ: збій однієї AZ не відрізає іншу |
| VPC endpoints | Мережа | Доступ до S3 (gateway), ECR, Secrets Manager, STS, CloudWatch Logs (interface) без NAT | Gateway endpoint безплатний; interface — по одному на AZ |
| Amazon EKS | Kubernetes | Gateway, 7 сервісів, воркери, ClickHouse | 4 × t3.large (до 8) + 1 × t3.large для ClickHouse |
| ECR | Реєстр образів | Docker-образи, сканування на вразливості | Lifecycle: 20 останніх образів |
| RDS PostgreSQL 16 | Керована БД | Схеми всіх сервісів; pgvector і PostGIS | db.t4g.medium, Multi-AZ, бекапи 35 днів, шифрування KMS |
| ElastiCache Redis | Кеш у пам'яті | Кеш, ліміти запитів, розподілені локи, ключі ідемпотентності | cache.t4g.small, primary + replica у різних AZ, TLS + AUTH |
| Amazon MQ (RabbitMQ) | Брокер повідомлень | Події між сервісами, черги воркерів, DLQ | Кластер із 3 вузлів mq.m7g.large у 2 AZ (2 + 1), quorum queues |
| ClickHouse | Колонкова БД | Аналітичні події та воронки | StatefulSet у EKS, EBS gp3 100 ГБ, у приватній підмережі |
| Secrets Manager + KMS | Секрети і ключі | Паролі БД, ключі підпису JWT, ключі зовнішніх API | Ротація кожні 90 днів |
| IAM OIDC для GitHub | Доступ CI/CD | Тимчасова роль деплою без статичних ключів | Trust policy лише для гілки `main` |
| Managed Prometheus + Managed Grafana | Метрики й дашборди | Метрики, алерти ([docs/12-monitoring](../12-monitoring/README.md)) | Близько 5 000 активних часових рядів |
| CloudWatch Logs | Логи | Логи застосунку й аудит | 14 днів для технічних логів |
| GitHub Actions | CI/CD | Тести, сканування, збірка образів, деплой через Helm | Середовища dev і prod |

**ClickHouse — у кластері, а не ClickHouse Cloud.** ClickHouse Cloud живе поза нашим VPC, і для приватного доступу потрібен PrivateLink. Для MVP простіше й дешевше один pod ClickHouse у приватній підмережі EKS. Аналітика некритична: втрату вузла покриває щоденний бекап у S3 (RPO 24 год, [docs/08-resiliency](../08-resiliency/README.md)).

## Чому одна RDS на всі схеми

Database-per-service тут реалізовано як **схема на сервіс в одному інстансі RDS**: кожен сервіс має свою схему й окремого користувача БД без прав на чужі схеми. Це свідомий компроміс.

- **Чому так.** Сім окремих Multi-AZ інстансів коштували б приблизно у 7 разів більше (близько $1 000 на місяць замість $145). Водночас дані MVP займають кілька гігабайтів, а навантаження невелике.
- **Ризики.**
  - Спільний домен відмови: падіння інстансу зачіпає всі сервіси. Це ризик № 22 у [docs/08-resiliency](../08-resiliency/README.md), його закриває Multi-AZ.
  - Noisy neighbour: важкі запити одного сервісу сповільнюють інші.
- **Як стримуємо noisy neighbour.**
  - Окремий ліміт з'єднань на кожну роль (`ALTER ROLE ... CONNECTION LIMIT`).
  - `statement_timeout` на роль.
  - PgBouncer.
  - Performance Insights показує, чий запит навантажує БД.
- **Коли розділяти.** Сервіс переїжджає на власний інстанс, якщо його частка CPU стабільно перевищує 40 % або він має інші вимоги до доступності. Першим кандидатом є Recommendation з векторним пошуком. Переїзд не потребує змін коду: кожен сервіс уже підключається до своєї схеми окремим рядком з'єднання.

## Security groups

| Security group | Вхідні правила | Вихідні правила |
| --- | --- | --- |
| `sg-alb` | 443 лише з керованого списку адрес CloudFront | 8000 на `sg-eks-nodes` |
| `sg-eks-nodes` | 8000 з `sg-alb`; весь трафік між вузлами (далі обмежує Kubernetes NetworkPolicy); 443 і 10250 від control plane EKS | 5432 на `sg-rds`, 6379 на `sg-redis`, 5671 на `sg-mq`, 443 на `sg-vpce`, 443 в інтернет через NAT (лише egress-проксі) |
| `sg-rds` | 5432 лише з `sg-eks-nodes` | — |
| `sg-redis` | 6379 лише з `sg-eks-nodes` | — |
| `sg-mq` | 5671 (AMQPS) лише з `sg-eks-nodes` | — |
| `sg-vpce` | 443 з `sg-eks-nodes` | — |

Бази, Redis і брокер не мають публічних адрес. Адміністративний доступ іде лише через AWS Systems Manager Session Manager, без SSH і бастіону.

## Оцінка вартості

Орієнтовна вартість prod-середовища на місяць, on-demand. Ціни взято з прайсів AWS для us-east-1 з поправкою приблизно +10–15 % на Франкфурт. Перед запуском суми варто перевірити в AWS Pricing Calculator.

| Ресурс | Розрахунок | $ / місяць |
| --- | --- | --- |
| Amazon MQ, кластер 3 × mq.m7g.large | 3 вузли × 744 год | ≈ 700 |
| EC2 для EKS, 5 × t3.large | 5 × ≈ $70 | ≈ 350 |
| RDS db.t4g.medium Multi-AZ + 50 ГБ gp3 | інстанс × 2 + диск | ≈ 145 |
| Managed Prometheus + Grafana | ≈ 5 000 рядів зі збором кожні 15 с + 2 редактори | ≈ 100 |
| NAT Gateway × 2 | 2 × ≈ $38 + трафік | ≈ 80 |
| EKS control plane | $0,10 / год | 73 |
| Interface VPC endpoints | 5 endpoints (ECR API, ECR Docker, Secrets Manager, STS, Logs) × 2 AZ × ≈ $9 | ≈ 90 |
| ElastiCache 2 × cache.t4g.small | 2 вузли | ≈ 55 |
| ALB | година + LCU | ≈ 30 |
| CloudFront + WAF | Web ACL, ≈ 5 правил, трафік MVP | ≈ 25 |
| CloudWatch Logs, Secrets Manager, KMS, S3, ECR, Route 53 | Малі обсяги | ≈ 25 |
| **Разом** | | **≈ 1 670** |

Майже половина суми — брокер. Є два способи зменшити рахунок:

- **Для dev і навчального стенду:** single-instance брокер mq.m7g.medium, одна AZ, RDS без Multi-AZ і 2 вузли EKS. Це на порядок дешевше, бо стійкість там не потрібна.
- **Для prod:** RabbitMQ у самому EKS через RabbitMQ Cluster Operator. Це заощаджує близько $650 на місяць, але оновлення й моніторинг брокера доведеться робити самим. Рішення переглянемо після перших місяців роботи.

## Середовища та розгортання

| Середовище | Де | Особливості |
| --- | --- | --- |
| local | Docker Compose на ноутбуці | MinIO замість S3, усі сервіси в одному compose-файлі |
| dev / навчальний стенд | Малий EKS-кластер або одна EC2 з Docker Compose | Одна AZ, без Multi-AZ, single-instance брокер |
| prod | Схема вище | 2 AZ, Multi-AZ RDS, кластер брокера, автомасштабування |

Деплой: push у `main` → GitHub Actions запускає тести та сканування → отримує тимчасову роль через OIDC → збирає й підписує образи в ECR → Helm оновлює EKS через rolling update (старі pod-и працюють, доки нові не пройдуть readiness-probe). Інфраструктура описується кодом у Terraform.
