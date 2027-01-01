# Быстрый старт для разработчиков {: #developer-quick-start }

Чтобы попробовать Provisa без сборки из исходников, см. [Быстрый старт](index.md): скачайте установщик для macOS, Windows или Linux и запустите `provisa start`.

Чтобы вместо этого попробовать демонстрацию из PyPI, на Python 3.12:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install provisa
provisa run --demo
```

Дополнения добавляют возможности: `provisa[vector]` добавляет библиотеку, на которой работают локальные модели эмбеддингов (поиск по каталогу, справочная библиотека), а `provisa[demo]` — инструмент, который выполняет проверку качества данных демонстрации. В Linux добавьте `--extra-index-url https://download.pytorch.org/whl/cpu` к установке с `vector`, чтобы получить torch только для CPU. [Справочник по CLI](cli.md) описывает установку подробнее.

Это руководство о том, как запускать Provisa **из репозитория**, когда вы разрабатываете, отлаживаете или вносите вклад в проект.

---

## Предварительные требования {: #prerequisites }

- **Docker Desktop** (запущен)
- **Python 3.12+**
- **Node.js 24.12+**
- **Git**
- **Rust** (`cargo`, из [rustup](https://rustup.rs) или `brew install rust`). `start-ui.sh` и `start-ui-install.sh` собирают `provisa._encoders` — Rust-кодировщики, которые используют pgwire, gRPC и JSON, — командой `rust/build-local.sh`, если `provisa/_encoders.so` отсутствует или старше своих исходников в `rust/`, и останавливаются, если `cargo` не найден или сборка завершилась ошибкой.

---

## 1. Клонирование и настройка {: #1-clone-and-set-up }

```bash
git clone https://github.com/simpleishard-llc/provisa.git
cd provisa
./setup.sh
```

`setup.sh` проверяет uv, Rust, Node.js, Go и Docker по версиям, закреплённым в dev-контейнере (`.devcontainer/devcontainer.json`), и предлагает установить отсутствующие или устаревшие (`./setup.sh --yes` устанавливает без вопросов; Docker необязателен и нужен только для тестов в контейнерах и демонстрационных стеков). Затем синхронизирует зафиксированные зависимости Python в `.venv/` (с компиляцией энкодеров на Rust), выполняет `npm ci` в `provisa-ui` и настраивает git-хуки в `.githooks/`. Скрипт можно безопасно запускать повторно.

---

## 2. Запуск всего окружения {: #2-start-everything }

```bash
./start-ui.sh
```

Перед запуском сервисов Docker скрипт проверяет, согласован ли `.venv` с `uv.lock`. Если нет — например, после `git pull`, который изменил зависимость, — он сразу завершается и выводит команду для исправления:

```
.venv is out of step with uv.lock. Run:
  UV_PROJECT_ENVIRONMENT=.venv uv sync --locked --inexact
```

Выполните эту команду и снова запустите `./start-ui.sh`.

Когда запуск завершится, вы увидите:

```yaml
Provisa running:
  Backend: http://localhost:8001  (logs: .logs/server.log)
  UI:      http://localhost:3000
```

**Что запускается:**

- Основные сервисы Docker Compose (`docker-compose.core.yml`) — PostgreSQL, PgBouncer, Trino, Redis
- Оверлей для разработки Docker Compose (`docker-compose.dev.yml`) — MinIO, Kafka, MongoDB, Elasticsearch, Neo4j, Fuseki, Debezium, Schema Registry
- Backend API на порту 8001 (горячая перезагрузка при изменениях в `provisa/` и `config/`)
- Dev-сервер Vite UI на порту 3000 (HMR)
- Трассировка OpenTelemetry и Grafana по адресу `http://localhost:3100`. Стек наблюдаемости (OTel Collector, Prometheus, Tempo, Grafana) — необязательный профиль docker-compose `observability`, по умолчанию на платформе выключенный; `start-ui.sh` включает его для удобства разработки, если вы не передадите `--no-observability`.

**Ctrl+C** останавливает всё (backend, UI и все сервисы Docker) и отменяет любые патчи конфигурации.

**Ctrl+R** перезапускает только backend (полезно после изменения конфигурации, которое не подхватывается горячей перезагрузкой).

### Опции {: #options }

`--no-observability` — Отключает распределённую трассировку. По умолчанию `start-ui.sh` скачивает Java-агент OpenTelemetry, если он ещё не установлен, патчит `jvm.config` Trino для его загрузки и запускает OTel collector, Prometheus, Tempo и Grafana. Передайте `--no-observability`, чтобы пропустить всё это. Патч `jvm.config` отменяется по Ctrl+C.

`--seed-data` — Заполняет Kafka демонстрационными данными после того, как сервисы Docker становятся здоровыми. По умолчанию не выполняется.

`--keep-docker` — Оставляет сервисы Docker Compose запущенными после Ctrl+C вместо вызова `docker compose down`.

`--reset-volumes` — Стирает все тома Docker и перезапускает с чистого состояния. Полезно для восстановления после сбоя Docker.

`--demo` — Запускает дополнительные демонстрационные источники данных (схема PostgreSQL pet-store, мок OpenAPI petstore, SQLite и удалённый GraphQL). Автоматически заполняет пользователей и заказы petstore.

`--source=<name>` (только `start-ui-install.sh`, можно повторять) — Поднимает необязательный источник данных вместе с `--demo`. Каждое имя соответствует `demo/sources/<name>/`. Запуск вызывает `demo/sources/provision.py up`, который поднимает `compose.yml` источника как отдельный проект Docker Compose (`provisa-demo-<name>`), ждёт его проверки работоспособности и запускает `prime.py`, если он есть у источника, чтобы наполнить данные. Затем запуск пишет обёрточную конфигурацию в `${PROVISA_HOME:-~/.provisa}/demo/provisa-with-sources.yaml`, которая включает базовую конфигурацию плюс `fragment.yaml` каждого источника, и загружается из неё.

Тот же `provision.py` вызывает сквозной набор тестов интерфейса, чтобы поднять эти источники (под префиксом проекта `provisa-e2e-<name>` на собственных портах), поэтому данные, которые показывает демо, и строки, которые проверяет набор, определяются один раз.

При запуске в Docker (без `--demo`/`--native`) координатор — контейнер, поэтому каждый источник подключается к сети основного стека и регистрируется как `<name>:<container port>`; при нативном запуске он регистрируется как `localhost:<published port>`. Источник, у которого файл `demo/sources/<name>/engine` называет движок, не запускаемый этим стартом, отклоняется.

Поставляемые источники:

| Имя | Порт(ы) | Примечания |
|------|---------|-------|
| `neo4j` | HTTP 27474, Bolt 27687 | Две таблицы Cypher (`adopter`, `adopter_referral`); граф наполняется `seed.cypher`; таблицы регистрируются из фрагмента |
| `mongodb` | 27117 | Источник зарегистрирован; коллекция `product_reviews` наполняется `db/mongo-init.js`; таблицы регистрируются вручную через Register Table |
| `redis` | 26379 | Источник зарегистрирован; хеши `support_agent:*` и `agent_status:*` наполняются `prime.py`; каждый префикс регистрируется как таблица через Register Table |
| `cassandra` | 29042 | Источник зарегистрирован; `shelter_ops.intake_events` наполняется `prime.py` (нужно дополнение `cassandra`); keyspace регистрируется как схема через Register Table |
| `sparql` | 23030 | Apache Jena Fuseki; источник и одна таблица на основе запроса (`volunteer`) регистрируются из фрагмента, граф наполняется `prime.py`; другие таблицы — через Register Table (запрос + Preview) |
| `prometheus` | 29090 | Источник зарегистрирован; сервер опрашивает сам себя, поэтому `up` и метрики `prometheus_*` регистрируются как таблицы через Register Table |
| `elasticsearch` | 29200 | Источник и отображение индекса зарегистрированы; индекс `support_tickets` наполняется `prime.py`; читается по HTTP нативным движком, через коннектор в Trino |
| `splunk` | mgmt 8089, HEC 8088 | Источник зарегистрирован с аутентификацией по токену и `disable_ssl_validation` (сертификат контейнера самоподписан); индекс, семь событий-оповещений приюта и модель данных `shelter_alerts` наполняются `prime.py`, который также создаёт API-токен, читаемый фрагментом как `PROVISA_DEMO_SPLUNK_TOKEN`. Модели данных регистрируются как таблицы через Register Table: в Trino через каталог `splunk`, а в любом другом движке через pgwire-endpoint драйвера Splunk, который подключает движок |
| `chinook` | 25433 | Postgres с подмножеством Chinook в snake_case, которое отслеживает пример метаданных Hasura, наполняемый `prime.py` из `tests/fixtures/hasura_v2_t1_seed.sql`; источник регистрируется из фрагмента, и именно на него попадает импорт Hasura v2 из `tests/fixtures/hasura_v2_t1_metadata.json` |

`--idp=basic|firebase` — Включает провайдера идентификации для аутентификации. Без этого флага backend работает без провайдера аутентификации, и все запросы обрабатываются как `admin`.

---

## 3. Подключение источника данных {: #3-connect-a-data-source }

Provisa читает один файл конфигурации — тот, который указан в `PROVISA_CONFIG`. Добавьте источник в его список `sources:` верхнего уровня, а каждую таблицу — в список `tables:` верхнего уровня. Новая установка работает без доменов, поэтому каждая таблица сохраняется в домене по умолчанию, `default`; домены включаются позже в Admin > Domains:

```yaml
sources:
  - id: my-pg
    type: postgresql
    host: localhost
    port: 5432
    database: mydb
    username: myuser
    password: ${env:MY_DB_PASSWORD}

tables:
  - source_id: my-pg
    domain_id: default
    schema: public
    table: orders
    columns:
      - {name: id, data_type: integer, visible_to: [analyst]}
      - {name: amount, data_type: numeric, visible_to: [analyst]}
      - {name: region, data_type: varchar, visible_to: [analyst]}
      - {name: customer_id, data_type: integer, visible_to: [analyst]}
```

Каждый столбец называет роли, которые могут его читать (`visible_to`), и объявляет свой `data_type`. Загрузчик не назначает типы: столбец, оставленный в файле без типа, отклоняется при запуске. Чтобы типы были определены по источнику, зарегистрируйте таблицу через интерфейс.

Установите переменную окружения, и backend подхватит её при следующей перезагрузке:

```bash
export MY_DB_PASSWORD=secret
```

Полный справочник YAML и все поддерживаемые типы источников см. в [docs/configuration.md](configuration.md).

---

## 4. Выполнение первого запроса {: #4-run-your-first-query }

```bash
# GraphQL
curl -s -X POST http://localhost:8001/data/graphql \
  -H "Content-Type: application/json" \
  -d '{"query": "{ orders { id amount region } }"}' | jq

# SQL — use the /data/sql endpoint
curl -s -X POST http://localhost:8001/data/sql \
  -H "Content-Type: application/json" \
  -d '{"sql": "SELECT id, amount, region FROM orders LIMIT 5"}' | jq
```

Аутентификация не требуется, если в `config/provisa.yaml` отсутствует секция `auth` (значение по умолчанию для разработки). Роль по умолчанию — `admin`.

---

## 5. Открытие UI {: #5-open-the-ui }

Откройте `http://localhost:3000` в браузере.

Панель навигации содержит четыре меню верхнего уровня:

- **Explore** — Проводник схемы (`/schema`), редактор GraphQL (`/query`), редактор Cypher (`/graph`), редактор SQL (`/sql`)
- **Model** — Представления и команды
- **Security** — Политики безопасности на уровне строк и маскирования столбцов
- **Admin** — Обзор, домены, кеш, плановые задачи, состояние системы, наблюдаемость, пользователи, организации, роли

Admin GraphQL API находится по адресу `http://localhost:8001/admin/graphql`.

---

## Устранение неполадок {: #troubleshooting }

**Backend не запускается** — проверьте `.logs/server.log`. Самая частая причина — отсутствующая переменная окружения или конфликт портов на 8001.

**Сервисы Docker не в здоровом состоянии** — выполните `docker compose -f docker-compose.core.yml -f docker-compose.dev.yml ps`, чтобы увидеть, какой сервис завис. Движок федерации занимает ~30 секунд при первом запуске.

**Конфликт портов на 3000 или 8001** — `start-ui.sh` завершает устаревшие процессы на этих портах перед запуском. Если порт занят чем-то другим, сначала остановите это вручную.

**Чистый запуск** — остановите скрипт, затем выполните `./start-ui.sh --reset-volumes`, чтобы стереть все тома и перезапустить.

---

## Следующие шаги {: #next-steps }

| Цель | Документ |
| ------ | ----- |
| Полный справочник конфигурации YAML | [configuration.md](configuration.md) |
| Безопасность на уровне строк, маскирование столбцов, аутентификация | [security.md](security.md) |
| Все поддерживаемые типы источников | [sources.md](sources.md) |
| Подписки в реальном времени | [subscriptions.md](subscriptions.md) |
| JDBC, BI-инструменты, Arrow Flight, Apollo Federation | [integrations.md](integrations.md) |
| Python-клиент | [python-client.md](python-client.md) |
| Развёртывание в продакшене | [deployment.md](deployment.md) |
