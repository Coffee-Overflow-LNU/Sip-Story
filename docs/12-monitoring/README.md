# Моніторинг і алертинг


Моніторинг побудований на Prometheus + Grafana (у вигляді Amazon Managed Prometheus і Managed Grafana), логи йдуть у CloudWatch Logs, трейси — через OpenTelemetry. Алерти формує Alertmanager і надсилає в чат команди (Telegram / Slack); критичні — ще й дзвінком черговому.

## 16.1 Як збираються метрики

| Джерело | Інструмент | Що збирає |
| --- | --- | --- |
| Мікросервіси FastAPI | `prometheus-fastapi-instrumentator` відкриває `/metrics`, Prometheus зчитує його кожні 15 с | Кількість запитів, коди відповідей, час обробки + власні метрики (стан circuit breaker, розмір outbox) |
| Kubernetes (EKS) | kube-state-metrics, node-exporter, cAdvisor | CPU, пам'ять, рестарти pod-ів, кількість реплік |
| RDS, ElastiCache, ALB, Amazon MQ | CloudWatch → YACE exporter → Prometheus | З'єднання, CPU, вільне місце, лаг реплікації, розмір черг |
| RabbitMQ | вбудований плагін `rabbitmq_prometheus` | Повідомлення в чергах, DLQ, споживачі |
| Зовнішня доступність | blackbox-exporter (синтетичні перевірки кожні 30 с) | Чи відкривається сайт і `/api/v1/health`, термін дії TLS-сертифіката |
| Логи | Fluent Bit (DaemonSet) → CloudWatch Logs | JSON-логи з `traceId`, рівнем, сервісом |
| Трейси | OpenTelemetry SDK → Collector → AWS X-Ray / Grafana Tempo | Шлях запиту через Gateway, сервіси, БД, зовнішні API |

## 16.2 Операційні метрики

| # | Метрика | Тип | Виміри (labels) | Інфраструктурний ресурс | Джерело |
| --- | --- | --- | --- | --- | --- |
| O1 | `http_requests_total` — кількість запитів (RPS) | counter | service, route, method, status | EKS pods, ALB | instrumentator |
| O2 | Частка помилок 5xx | ratio з O1 | service, route | EKS pods, ALB | instrumentator, ALB |
| O3 | `http_request_duration_seconds` — затримка p50 / p95 / p99 | histogram | service, route | EKS pods | instrumentator |
| O4 | Доступність сайту та API (uptime) | gauge 0/1 | endpoint | CloudFront, ALB | blackbox-exporter |
| O5 | CPU і пам'ять pod-ів | gauge | service, pod, node | EKS nodes (EC2) | cAdvisor |
| O6 | Рестарти pod-ів / OOMKilled | counter | service, reason | EKS | kube-state-metrics |
| O7 | З'єднання до БД (використаний % від max) | gauge | db\_instance | RDS PostgreSQL | CloudWatch |
| O8 | CPU і вільне місце БД | gauge | db\_instance | RDS PostgreSQL | CloudWatch |
| O9 | Лаг реплікації / стан failover | gauge | db\_instance | RDS Multi-AZ | CloudWatch |
| O10 | Використана пам'ять Redis, hit rate кешу | gauge | cluster, keyspace | ElastiCache Redis | CloudWatch |
| O11 | Глибина черг і вік найстарішого повідомлення | gauge | queue | Amazon MQ RabbitMQ | rabbitmq\_prometheus |
| O12 | Повідомлення в Dead Letter Queue | gauge | queue | Amazon MQ RabbitMQ | rabbitmq\_prometheus |
| O13 | Ненадіслані події в outbox | gauge | service | RDS (таблиця outbox) | власна метрика |
| O14 | Стан circuit breaker і затримка зовнішніх API | gauge (0 closed / 1 open / 2 half-open), histogram | dependency (ai, google\_books, open\_library) | NAT Gateway, зовнішні сервіси | власна метрика |
| O15 | Відповіді 429 та блокування WAF | counter | code (RATE\_LIMIT\_EXCEEDED, AI\_SEARCH\_QUOTA\_EXCEEDED, TOO\_MANY\_LOGIN\_ATTEMPTS), rule | API Gateway, AWS WAF | instrumentator, CloudWatch |

## 16.3 Alerting: допустимі значення та критичність

Рівні критичності: **P1** — сервіс недоступний або втрачаються дані, дзвінок черговому, реакція ≤ 15 хв; **P2** — деградація, чат команди, реакція в робочий час ≤ 1 год; **P3** — попередження, тікет у беклог.

| # | Метрика | Норма | Warning (P2/P3) | Critical (P1) | Вікно | Тип алерту |
| --- | --- | --- | --- | --- | --- | --- |
| A1 | O4 Доступність API | 1 (доступний) | — | 0 підряд 2 хв | 2 хв | Поріг (absence) |
| A2 | O2 Частка 5xx | < 0,5 % | > 1 % | > 5 % | 5 хв | Поріг на співвідношення |
| A3 | O3 p95 затримка CRUD (NFR-01) | ≤ 300 мс | > 300 мс | > 1 с | 10 хв | Поріг |
| A4 | O3 p95 AI-пошуку | ≤ 3 с | > 3 с | > 8 с | 10 хв | Поріг |
| A5 | SLO доступності 99,5 % (NFR-02) | бюджет помилок витрачається рівномірно | швидкість витрати × 6 за 6 год | × 14 за 1 год | 1 год / 6 год | SLO burn rate |
| A6 | O7 З'єднання до БД | < 60 % | > 80 % | > 95 % | 5 хв | Поріг |
| A7 | O8 Вільне місце БД | > 30 % | < 20 % | < 10 % | 15 хв | Поріг |
| A8 | O11 Вік найстарішого повідомлення в черзі | < 30 с | > 2 хв | > 10 хв | 5 хв | Поріг |
| A9 | O12 Повідомлення в DLQ | 0 | > 0 | > 100 | 5 хв | Поріг |
| A10 | O14 Circuit breaker AI відкритий | closed | open > 5 хв (P2) | — | 5 хв | Стан |
| A11 | O6 Рестарти pod-ів | 0 | > 3 за 15 хв | CrashLoopBackOff | 15 хв | Швидкість зміни |
| A12 | O15 Ріст 429 на вході | фоновий рівень | × 5 від середнього за тиждень | — | 10 хв | Аномалія (можлива атака) |
| A13 | Термін дії TLS-сертифіката | > 30 днів | < 14 днів | < 3 дні | 1 день | Поріг |

## 16.4 Mitigation plan для найкритичніших алертів (runbook)

| Алерт | Перші кроки (діагностика) | Дії для відновлення | Запобіжні заходи |
| --- | --- | --- | --- |
| A1 API недоступний (P1) | Перевірити статус ALB target group, pod-и Gateway (`kubectl get pods`), останній деплой | Якщо після деплою — `helm rollback`; інакше перезапуск pod-ів, збільшення реплік; повідомлення на сторінці статусу | Readiness-probe, canary-деплой, ≥ 2 репліки в різних AZ |
| A2 / A5 Ріст 5xx, вигорає SLO (P1) | Знайти сервіс і маршрут у Grafana, відкрити трейси за `traceId` з логів | Rollback останнього релізу; якщо винна залежність — увімкнути фолбек (feature flag) | Postmortem, тест на цей випадок, замороження релізів до відновлення бюджету SLO |
| A6 / A7 БД перевантажена або закінчується місце (P1) | `pg_stat_activity`: довгі запити, завислі транзакції; найбільші таблиці | Завершити завислі сесії; зменшити пул з'єднань сервісів; увімкнути storage autoscaling / збільшити диск; очистити старі записи outbox | PgBouncer, індекси, очищення за retention policy ([розділ 11.2](../07-data-model/README.md)) |
| A8 / A9 Черги ростуть, є DLQ (P1 / P2) | Перевірити, чи живі воркери; прочитати кілька повідомлень із DLQ | Масштабувати воркери (KEDA за довжиною черги); виправити причину і повторно надіслати DLQ у робочу чергу | Автомасштабування воркерів, валідація схеми подій |
| A4 / A10 AI-пошук повільний або вимкнений (P2) | Перевірити сторінку статусу провайдера моделі та ліміти ключа API | Фолбек на повнотекстовий пошук уже працює автоматично; за потреби перемкнути на резервну модель | Кеш результатів, резервний провайдер |
| A12 Можлива атака на вхід (P2) | Подивитися, з яких IP / країн ідуть спроби, чи це один акаунт | Додати правило WAF для блоку IP / діапазону; тимчасово знизити ліміт спроб | CAPTCHA після 3 невдалих спроб, сповіщення власнику акаунта |
