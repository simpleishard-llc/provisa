# Справочник по конфигурации {: #configuration-reference }

Provisa настраивается через YAML-файл (по умолчанию: `config/provisa.yaml`).

## Включения (Includes) {: #includes }

Разделите конфигурацию на несколько файлов с помощью `includes:`. Включающий файл перечисляет пути к фрагментам под этим ключом; Provisa объединяет их перед валидацией, получая тот же результат, как если бы всё было написано в одном файле.

```yaml
# provisa-with-sources.yaml — wrapper that adds a Neo4j source to the base config
includes:
  - /path/to/config/provisa-install.yaml
  - /path/to/demo/sources/neo4j/fragment.yaml
```

Файл-обёртка, содержащий только `includes:`, допустим. `load_control_plane` читает через включения, поэтому раздел `control_plane:` берётся из того включённого файла, который его задаёт.

**Правила слияния**

- Пути разрешаются относительно включающего файла. Абсолютные пути используются как есть.
- Секции-списки (`sources`, `tables`, `domains`, `relationships`, `roles`, …) дополняются, а записи фрагмента следуют за записями включающего файла.
- Скалярный ключ или ключ-словарь, который включающий файл не задаёт, берётся из фрагмента.
- Ключ, заданный обоими файлами с разными значениями, — конфликт; загрузка завершается ошибкой с указанием ключа.
- Одинаковые значения в обоих файлах конфликтом не считаются.
- Включения вкладываются друг в друга. Файл, включающий сам себя — напрямую или через другой фрагмент, — отклоняется.
- `includes` учитывается только при загрузке и никогда не появляется в проверенной конфигурации.

## Источники {: #sources }

```yaml
sources:
  - id: sales-pg           # unique identifier
    type: postgresql
    host: postgres
    port: 5432
    database: provisa
    username: provisa
    password: ${env:PG_PASSWORD}  # secret resolution
    pool_min: 1
    pool_max: 10
    use_pgbouncer: false
    pgbouncer_port: 6432
```

У всех источников общий набор полей.

| Поле | По умолчанию | Примечания |
| ------- | --------- | ------- |
| `id` | обязательно | Латинские буквы и цифры, дефисы, подчёркивания |
| `type` | обязательно | См. таблицу ниже |
| `host` | `""` | Имя хоста или IP-адрес |
| `port` | `0` | `0` означает, что каждый коннектор подставляет собственное значение по умолчанию — центральной карты портов по умолчанию нет |
| `database` | `""` | |
| `username` | `""` | |
| `password` | `""` | Поддерживает ссылки на учётные данные `${env:VAR}` и `${secret:NAME}` — см. [Секреты](secrets.md) |
| `path` | `null` | Путь к файлу или URI для файловых источников |
| `base_url` | `null` | Базовый URL для API-источников |
| `pool_min` / `pool_max` | `1` / `10` | Наименьшее и наибольшее число соединений, которые каждый рабочий процесс держит с этим источником; см. [Соединения с источником](how-to-scale.md#connections-to-a-source) |
| `cache_enabled` | `true` | Включает кэширование для всех таблиц этого источника |
| `cache_ttl` | `null` | Секунды; `null` наследует глобальное значение по умолчанию; `-1` не истекает |
| `federation_hints` | `{}` | Расширенные параметры конкретного коннектора (dict[str,str]); см. справочник по типам ниже. Содержит также подсказки движку `join`, `reorder` и `broadcast_size`, единственные ключи, которые отправляются в сессию движка. Любой другой ключ — это настройка драйвера или коннектора источника, поэтому необработанное свойство сессии движка здесь ничего не меняет. |
| `mapping` | `{}` | DSL сопоставления для redis, elasticsearch, prometheus. |
| `allowed_domains` | `[]` | Ограничивает источник конкретными идентификаторами доменов; пусто = без ограничений |
| `description` | `""` | |

### Поддерживаемые типы источников {: #supported-source-types }

| Тип | Способ подключения | Примечания |
| ------ | ----------------- | ------- |
| **RDBMS** | | |
| `postgresql` | host/port | Пул asyncpg; PgBouncer включается через `use_pgbouncer` |
| `mysql` | host/port | |
| `mariadb` | host/port | |
| `singlestore` | host/port | |
| `sqlserver` | host/port | |
| `oracle` | host/port | |
| `firebird` | host + `path` (файл БД) | Расширение DuckDB firebird community |
| `duckdb` | host/port | |
| `cockroachdb` | host/port | Использует драйвер/диалект PostgreSQL |
| `yugabytedb` | host/port | Использует драйвер/диалект PostgreSQL |
| `greenplum` | host/port | Использует драйвер/диалект PostgreSQL |
| `tidb` | host/port | Использует драйвер/диалект MySQL |
| **Облачное хранилище данных** | | |
| `snowflake` | host/port + `federation_hints` | В hints обязателен `account` |
| `bigquery` | `federation_hints` | Обязателен `project`; аутентификация через `GOOGLE_APPLICATION_CREDENTIALS` |
| `databricks` | host + `federation_hints` | В hints обязателен `http_path` |
| `fabric` | переменные окружения или `PROVISA_ENGINE_URL` | T-SQL поверх TDS, аутентификация Azure AD |
| `synapse` | переменные окружения или `PROVISA_ENGINE_URL` | T-SQL поверх TDS, аутентификация Azure AD |
| `redshift` | host/port | |
| **OLAP** | | |
| `clickhouse` | host/port + `federation_hints` | Hint `secure` переключает TLS; порт по умолчанию 8123/8443 |
| `elasticsearch` | host/port + DSL `mapping` | |
| `pinot` | host/port | REST-эндпоинт контроллера |
| `druid` | host/port | Avatica-эндпоинт брокера |
| `exasol` | host/port | |
| **Data Lake** | | |
| `delta_lake` | `path` (URI таблицы) | `delta_scan` DuckDB; доступ к объектному хранилищу через `federation_hints` |
| `iceberg` | `path` (URI таблицы) | `iceberg_scan` DuckDB; доступ к объектному хранилищу через `federation_hints` |
| `hudi` | `path` (URI таблицы) | Движок Hudi в ClickHouse, без копирования |
| `hive` | host/port (metastore) + `mapping.storage` | Бэкенд хранилища в `mapping["storage"]`: hadoop/hdfs/local/s3/azure/adls |
| `hive_s3` | host/port (metastore) + ключи S3 в `mapping` | Отдельный тип; всегда хранилище S3 |
| **NoSQL** | | |
| `mongodb` | host/port | Обычные поля подключения; без DSL сопоставления |
| `cassandra` | host/port | Обычные поля подключения; без DSL сопоставления |
| `redis` | host/port + DSL `mapping` | |
| **Потоковая передача** | | |
| `kafka` | только регистрация | Реальная конфигурация в `kafka_sources[]`; см. §Kafka ниже |
| `websocket` | host/port/path + `federation_hints` | Внешний WebSocket-фид |
| `rss` | host/port/path + `federation_hints` | Фид RSS 2.0 / Atom |
| **Граф/Семантика** | | |
| `neo4j` | [UNVERIFIED end-to-end mapping] | |
| `sparql` | [UNVERIFIED end-to-end mapping] | |
| **Файлы** | | |
| `sqlite` | `path` | Локальный файл читается напрямую; движок выполняет соединения с другими источниками, чтение удалённого файла и инструкции, на которые файл ответил бы иначе |
| `csv` | `path` | |
| `parquet` | `path` | |
| `files` | `path` (каталог) | Обход по маске; представляет CSV/Parquet/XLSX/JSON как таблицы |
| **API/Удалённые источники** | | |
| `google_sheets` | `federation_hints.spreadsheet_id` | |
| `prometheus` | host/port или `mapping.url` + DSL `mapping` | |
| `graphql_remote` | `base_url` + опционально `mapping` | Заголовки, forward-client-headers, таймаут в `mapping` |
| `openapi` | `base_url` | |
| `grpc_remote` | [UNVERIFIED end-to-end mapping] | |
| `airport` | `base_url` (расположение Flight) | Расширение DuckDB airport |
| `ingest` | приёмник push-событий | Внешние сервисы отправляют JSON-события через POST |
| **SaaS** | | |
| `sharepoint` | `base_url` или `host` + `mapping` | Аутентификация через `mapping.auth_type` |
| `splunk` | `host`/`port` или `base_url` + `mapping` | |
| **GovData** | | |
| `govdata` | subject + `domain_id` | Отдельная модель `GovDataSource`; см. §GovData ниже |
| **Качество данных** | | |
| `soda` | host/port, направленные на pgwire Provisa | Требует extra `soda`; Elastic License 2.0, только self-hosted |
| `great_expectations` | host/port, направленные на pgwire Provisa | Требует extra `gx`; Apache 2.0 |

### Справочник по типам источников {: #source-type-reference }

У каждого типа, которому нужна неочевидная конфигурация, ниже есть короткая запись. Типы РСУБД (postgresql, mysql и т. д.) используют только общие поля выше, и отдельный раздел им не нужен.

#### GovData

Источники `govdata` используют собственную модель верхнего уровня, `GovDataSource`, вместо общей `Source`. Доступ разделён по группам тем.

```yaml
sources:
  - id: federal-data
    type: govdata
    subject: COMMERCE
    domain_id: federal-analytics
    api_key: ${env:GOVDATA_API_KEY}   # optional
    start_year: 2020                   # optional year filter
    end_year: 2024                     # optional year filter
```

Каждый subject соответствует одной или нескольким схемам GovData. Настройка источника `govdata` с указанием subject автоматически открывает все схемы этого subject.

| Subject | Схемы |
| --------- | --------- |
| `COMMERCE` | `sec`, `patents` |
| `ECONOMY` | `econ`, `econ_reference` |
| `EDUCATION` | `census`, `edu` |
| `HEALTH` | `health` |
| `CYBER` | `cyber_threat`, `cyber_vuln` |
| `PUBLIC_SAFETY` | `crime` |
| `ENVIRONMENT` | `lands` |
| `WEATHER` | `weather` |
| `ENERGY` | `energy` |
| `GOVERNMENT` | `fedregister`, `fec` |

Схемы `ref` и `geo` всегда включены как связующие. Их нельзя настроить, и в списке выше их нет. Чтобы дать доступ ко всем схемам, используйте тему `ALL`.

#### Kafka

Строка `kafka` в `sources:` только регистрирует источник. `details()` его коннектора возвращает `{}`; настоящая конфигурация находится в блоке верхнего уровня `kafka_sources[]`. Kafka всегда VIRTUAL_SOURCE: он идёт через движок и не имеет прямого пула.

```yaml
kafka_sources:
  - id: event-stream
    bootstrap_servers: kafka:9092
    schema_registry_url: http://schema-registry:8081  # optional
    topics:
      - id: order-created
        topic: orders.events
        default_window: 1h          # auto-injected time bound
        schema_source: manual       # manual, registry, or sample
        value_format: json
        discriminator:              # filter shared topic by message type
          field: event_type
          value: OrderCreated
        columns:
          - name: event_type
            type: varchar
          - name: order_id
            type: integer
          - name: amount
            type: double
          - name: metadata
            type: varchar           # raw JSON for complex nested data
      - id: order-shipped
        topic: orders.events        # same physical topic
        default_window: 1h
        discriminator:
          field: event_type
          value: OrderShipped
        columns:
          - name: event_type
            type: varchar
          - name: order_id
            type: integer
          - name: shipped_at
            type: timestamp
```

**Временное окно** — `default_window` ограничивает каждый запрос недавним периодом времени, предотвращая неограниченное чтение из высоконагруженных топиков. Формат: `1h`, `30m`, `7d`, `60s`. По умолчанию `1h`. Автоматически подставляется как `WHERE _timestamp >= CURRENT_TIMESTAMP - INTERVAL '1' HOUR`. Клиенты могут переопределить это собственным фильтром `_timestamp` в аргументе `where` GraphQL.

**Дискриминатор** — Несколько конфигураций топиков могут указывать на один и тот же физический топик Kafka с разными значениями `discriminator`, порождая отдельные типы GraphQL. Дискриминатор автоматически подставляется как условие WHERE.

**Источник схемы**

| Значение | Поведение |
| ------- | ---------- |
| `registry` | Получить схему из Confluent Schema Registry |
| `manual` | Определить столбцы прямо в конфигурации (Schema Registry не нужен) |
| `sample` | Автоматически определить схему по примерам сообщений |

#### Snowflake

`account` в `federation_hints` обязателен. `warehouse`, `role` и `schema` опциональны.

```yaml
sources:
  - id: my-snowflake
    type: snowflake
    host: org.snowflakecomputing.com
    username: svc_provisa
    password: ${env:SNOWFLAKE_PASSWORD}
    database: MY_DB
    federation_hints:
      account: myorg-myaccount     # required
      warehouse: COMPUTE_WH
      role: PROVISA_ROLE
      schema: PUBLIC               # remote schema override
```

#### Databricks

`http_path` в `federation_hints` обязателен. `password` содержит персональный токен доступа. `catalog` необязателен и указывается в SQL или в подсказках; поле `database` его не содержит.

```yaml
sources:
  - id: my-databricks
    type: databricks
    host: my-workspace.azuredatabricks.net
    password: ${env:DATABRICKS_TOKEN}
    federation_hints:
      http_path: /sql/1.0/warehouses/xxxx   # required
      catalog: my_unity_catalog              # optional
```

#### BigQuery

`project` в `federation_hints` обязателен. Аутентификация использует `GOOGLE_APPLICATION_CREDENTIALS` (путь к файлу ключа сервисного аккаунта) или Application Default Credentials в окружении движка.

```yaml
sources:
  - id: my-bigquery
    type: bigquery
    federation_hints:
      project: my-gcp-project     # required
```

#### Fabric / Synapse

Оба используют T-SQL поверх TDS с аутентификацией Azure AD. Входите через `az login` (разработка) или управляемое удостоверение (продакшен); движок читает учётные данные через `DefaultAzureCredential` из `azure-identity`. Параметры подключения берутся из переменных окружения, `FABRIC_SQL_SERVER` / `FABRIC_DATABASE` (Fabric) или `SYNAPSE_SQL_SERVER` / `SYNAPSE_DATABASE` (Synapse), либо из `PROVISA_ENGINE_URL`.

```yaml
sources:
  - id: my-fabric
    type: fabric
    # host/database read from FABRIC_SQL_SERVER / FABRIC_DATABASE when not set here
```

#### ClickHouse

`secure` в `federation_hints` включает TLS на HTTP-интерфейсе. Порт по умолчанию `8123` (без шифрования) или `8443` (при `secure: "true"`). `schema` в `federation_hints` переопределяет удалённую схему. На движке `pg` источники ClickHouse подключаются вживую через FDW `pg_clickhouse`; подключение использует объявленный порт источника как порт HTTP-интерфейса (по умолчанию 8123, 8443 при заданном `secure`).

```yaml
sources:
  - id: my-clickhouse
    type: clickhouse
    host: ch.example.com
    password: ${env:CLICKHOUSE_PASSWORD}
    federation_hints:
      secure: "true"    # uses port 8443; omit to use 8123
      schema: analytics
```

#### Delta Lake / Iceberg

`path` — это URI таблицы (S3, GCS, ADLS или локальный). Доступ к объектному хранилищу требует учётных данных в `federation_hints`. Для Cloudflare R2 добавьте `account_id`.

```yaml
sources:
  - id: events-delta
    type: delta_lake
    path: s3://my-bucket/data/events
    federation_hints:
      access_key_id: ${env:S3_ACCESS_KEY}
      secret_access_key: ${env:S3_SECRET}

  - id: r2-parquet
    type: parquet
    path: s3://my-bucket/data/events.parquet
    federation_hints:
      access_key_id: ${env:R2_ACCESS_KEY}
      secret_access_key: ${env:R2_SECRET}
      account_id: ${env:R2_ACCOUNT_ID}   # Cloudflare R2 account (S3-compatible)
```

#### Hive / Hive S3

`host` и `port` указывают на метахранилище Hive Thrift (порт по умолчанию 9083). Для `hive` задайте `mapping["storage"]`, чтобы выбрать объектное хранилище. Хранилищу S3 нужны конечная точка, оба ключа доступа и регион. Хранилищу Azure нужны учётная запись хранения и ключ доступа или токен SAS. Если чего-то не хватает, Trino не может подключить источник, и ошибка говорит, что нужно хранилищу.

`hive_s3` — отдельный тип, который всегда объявляет хранилище S3; `mapping.storage` не нужен.

```yaml
sources:
  - id: hive-s3-lake
    type: hive
    host: metastore.internal
    port: 9083
    mapping:
      storage: s3
      endpoint: https://s3.us-east-1.amazonaws.com
      access_key_id: ${env:AWS_ACCESS_KEY_ID}
      secret_access_key: ${env:AWS_SECRET_ACCESS_KEY}
      region: us-east-1
      path_style: true           # required for MinIO and non-AWS S3-compatible endpoints

  - id: hive-adls-lake
    type: hive
    host: metastore.internal
    port: 9083
    mapping:
      storage: adls
      storage_account: mystorageaccount
      access_key: ${env:ADLS_ACCESS_KEY}
      # sas_token: ${env:ADLS_SAS_TOKEN}   # alternative to access_key
```

Допустимые значения `mapping.storage`: `hadoop` (по умолчанию), `hdfs`, `local`, `s3`, `azure`, `adls`. Ключи `mapping` для S3: `endpoint`, `access_key_id`, `secret_access_key`, `region`, `path_style`. Ключи `mapping` для ADLS: `storage_account`, `access_key` или `sas_token`.

#### Redis

Использует DSL `mapping`. `mongodb` и `cassandra` используют обычные поля подключения и НЕ используют DSL сопоставления.

```yaml
sources:
  - id: my-redis
    type: redis
    host: redis.internal
    port: 6379
    password: ${env:REDIS_PASSWORD}
    mapping:
      tables:
        - name: sessions
          key_pattern: "sessions:*"
          key_column: key           # default "key"
          value_type: hash          # hash | string | zset | list; default hash
          columns:
            - name: user_id
              data_type: VARCHAR
              field: user_id        # Redis hash field name
            - name: expires_at
              data_type: BIGINT
              field: expires_at
```

#### Elasticsearch

```yaml
sources:
  - id: my-es
    type: elasticsearch
    host: es.internal
    port: 9200
    username: elastic
    password: ${env:ES_PASSWORD}
    mapping:
      tls: true
      tables:
        - name: logs
          index: app-logs-*
          discover: false
          columns:
            - name: timestamp
              data_type: TIMESTAMP
              path: "@timestamp"
            - name: level
              data_type: VARCHAR
              path: level
            - name: message
              data_type: VARCHAR
              path: message
```

#### Prometheus

`mapping.url` переопределяет `host:port`, когда заданы оба.

```yaml
sources:
  - id: my-prometheus
    type: prometheus
    mapping:
      url: http://prometheus.internal:9090
      tables:
        - name: http_requests
          metric: http_requests_total
          labels_as_columns: [method, status, handler]
          value_column: value      # default "value"
          default_range: 1h        # default "1h"
```

#### Google Sheets

`spreadsheet_id` в `federation_hints` обязателен. Аутентификация использует SECRET `gsheet` DuckDB, подготавливаемый в момент присоединения.

```yaml
sources:
  - id: my-sheet
    type: google_sheets
    federation_hints:
      spreadsheet_id: 1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgVE2upms
```

#### Файловые источники (csv / parquet / sqlite / files) {: #file-sources-csv-parquet-sqlite-files }

`path` обязателен. `files` обходит каталог в поисках файлов CSV, Parquet, XLSX и JSON, представляя каждый как таблицу. Все файловые источники VIRTUAL (маршрутизируются через движок; без прямого пула).

```yaml
sources:
  - id: orders-csv
    type: csv
    path: /data/orders.csv

  - id: data-lake-dir
    type: files
    path: /data/lake/         # directory; each file becomes a table
```

**Наборы данных Kaggle** нельзя добавить через этот файл: им нужны действующий токен и выбор набора данных в форме источников (Sources → Subscriptions → Kaggle). Источник Kaggle, экспортированный в YAML, выглядит как `type: files` с `kaggle_owner` и `kaggle_ref` в `federation_hints`. Повторная загрузка из Kaggle требует мутации `refreshKaggleSource` или обновления в интерфейсе; правка YAML этого не делает. См. [Наборы данных Kaggle](sources.md#kaggle-datasets) в справочнике типов источников.

#### API / удалённые источники {: #api-remote-sources }

**openapi** — задайте `base_url` как базовый URL OpenAPI. Обнаружение схемы читает спецификацию OpenAPI при запуске.

```yaml
sources:
  - id: payment-api
    type: openapi
    base_url: https://api.payments.example.com/v1
```

**graphql_remote** — задайте `base_url`. Опциональные ключи `mapping`: `headers` (словарь статических заголовков), `forward_client_headers` (bool), `timeout_seconds` (int).

```yaml
sources:
  - id: orders-gql
    type: graphql_remote
    base_url: https://orders.internal/graphql
    mapping:
      headers:
        X-Api-Key: ${env:ORDERS_API_KEY}
      forward_client_headers: true
      timeout_seconds: 30
```

**airport** — `base_url` — это расположение сервера Arrow Flight. Расширение DuckDB airport.

```yaml
sources:
  - id: flight-source
    type: airport
    base_url: grpc://flight.internal:8815
```

**websocket / rss** — используют `host`, `port`, `path` и `federation_hints`.

```yaml
sources:
  - id: market-feed
    type: websocket
    host: feed.example.com
    port: 443
    path: /ws/v1
    federation_hints:
      use_ssl: "true"
      subscribe_payload: '{"action":"subscribe","channels":["ticker"]}'
      event_path: data

  - id: news-rss
    type: rss
    host: feeds.example.com
    port: 443
    path: /rss/latest
    federation_hints:
      use_ssl: "true"
      poll_interval: "300"      # seconds
      # feed_url: https://...  # overrides host/port/path when set
```

**sharepoint**

```yaml
sources:
  - id: my-sharepoint
    type: sharepoint
    base_url: https://myorg.sharepoint.com/sites/data
    username: ${env:SP_CLIENT_ID}
    password: ${env:SP_CLIENT_SECRET}
    database: ${env:SP_TENANT_ID}
    mapping:
      auth_type: CLIENT_CREDENTIALS   # default
      # certificate_path: /path/to/cert.pem
      # certificate_password: ${env:CERT_PASSWORD}
```

**splunk**

```yaml
sources:
  - id: my-splunk
    type: splunk
    host: splunk.internal
    port: 8089
    password: ${env:SPLUNK_TOKEN}
    database: search           # Splunk app name (optional)
    mapping:
      use_token: true          # default; false = username/password auth
      datamodel_filter: ""     # optional Splunk Data Model filter
      disable_ssl_validation: false
```

#### Проверки качества данных (soda / great_expectations) {: #data-quality-checkers-soda-great_expectations }

Источник-проверщик указывает на собственный pgwire-endpoint Provisa, поэтому один драйвер postgres сканирует федеративное представление таблицы, за которой стоит Snowflake или Iceberg. Идентичность сканирования вы объявляете; она никогда не наследуется. К этому подключению применяется политика, и отфильтрованный набор строк не должен незаметно пропускать проверку. Ключи подключения берутся из `mapping`: `host`, `port`, `database`, `user`, `password`.

```yaml
sources:
  - id: dq
    type: soda                 # or great_expectations
    domain_id: sales-analytics
    mapping:
      host: localhost
      port: 5439               # Provisa's pgwire endpoint
      database: provisa
      user: dq_scanner
      password: ${env:PROVISA_DQ_PASSWORD}
```

Каждая таблица результатов несёт `dq_contract`: YAML контракта Soda или JSON набора Great Expectations дословно. Столбцы, водяной знак и продвижения выводятся из него; как именно, см. в [Проверки качества данных](sources.md#data-quality-checkers).

**Выбор при установке.** Проверщик не встраивается: сканирование идёт в дочернем интерпретаторе, а библиотека устанавливается, только когда её называет оператор. Каждый путь установки (`install.sh`, `packaging/linux/first-launch.sh` и мастер macOS через `PROVISA_DQ_CHECKER`) записывает выбор в `~/.provisa/config.yaml`:

```yaml
dq_checker: none        # none | soda | gx
```

`scripts/provisa` читает этот ключ и экспортирует `PROVISA_EXTRAS`, который `docker-compose.app.yml` передаёт как build-аргумент в `ARG PROVISA_EXTRAS` файла `Dockerfile`:

| `dq_checker` | `PROVISA_EXTRAS` (уровень Docker) | Установка в нативный venv |
| -------------- | -------------------------------- | --------------------- |
| `none` | `firebase,vector` | `provisa[embedded]` |
| `soda` | `firebase,vector,soda` | `provisa[embedded,soda]` |
| `gx` | `firebase,vector,gx` | `provisa[embedded,gx]` |

Установка демо-набора данных повышает `none` до `gx` и сообщает об этом, потому что демо-конфигурация регистрирует набор Great Expectations поверх `pet_store.pets`, и его карточке качества иначе было бы нечего показывать. Указание `soda` оставляет `soda` без изменений.

Если вы приходите к демо через pip, а не через установщик, этот шаг мастера пропускается, поэтому extra `demo` несёт тот же проверщик: `provisa run --demo` нужен `pip install 'provisa[embedded,demo]'`, чтобы сканирование заработало. Без него сканирование сообщает `data-quality checker 'great_expectations' is not installed` и называет команду установки.

Любое другое значение останавливает загрузчик, так что он никогда не стартует без проверщика, который запросил оператор. Extra `soda` подтягивает `soda-postgres`, а `gx` подтягивает `great-expectations[postgresql]`. Soda Core распространяется по Elastic License 2.0: `config/capabilities.yaml` помечает этот вариант как `cloud_eligible: false`, и размещённая плоскость его отклоняет.

## Домены {: #domains }

```yaml
domains:
  - id: sales-analytics
    description: Sales operational data
```

## Именование {: #naming }

```yaml
naming:
  convention: apollo_graphql   # snake, hasura_graphql, apollo_graphql (default)
  domain_prefix: true          # prepend domain_id__ to all GraphQL names
  rules:
    - pattern: "^prod_pg_"
      replace: ""
```

### Соглашение об именовании {: #naming-convention }

Механизм именования — единственный источник истины для имён, видимых клиенту; физические имена столбцов бэкенда клиентам никогда не раскрываются. Каждый язык запросов выводит имя столбца из его `column.alias`, если он задан, иначе — из физического имени столбца по настроенному соглашению.

Соглашение GraphQL — одно из трёх предустановленных перечислений. Старые произвольные строки (`none`, `snake_case`, `camelCase`, `PascalCase`) объявлены устаревшими.

| Пресет | По умолчанию | Имена типов | Имена полей | Имена мутаций |
| -------- | --------- | ------------ | ------------- | ---------------- |
| `apollo_graphql` | да | PascalCase | camelCase | camelCase |
| `hasura_graphql` | | PascalCase | camelCase | snake_case |
| `snake` | | PascalCase | snake_case | snake_case |

Соглашение GraphQL по умолчанию — `apollo_graphql`, которое даёт имена полей и мутаций в camelCase. Соглашение SQL отдельное, по умолчанию `snake_case`, применяется через `apply_sql_name()`; соглашение GraphQL применяется через `apply_gql_name()`, а имя CQL выводится из имени GraphQL.

`domain_prefix: bool` — независимая опция, действующая вне зависимости от выбранного пресета.

Явный `column.alias` — каноническое имя: SQL использует его дословно без применения соглашения, GraphQL применяет к нему своё соглашение, а CQL выводится из имени GraphQL.

Переопределение на уровне источника:

```yaml
sources:
  - id: legacy-db
    naming_convention: hasura_graphql  # overrides global for this source
```

Переопределение на уровне таблицы:

```yaml
tables:
  - source_id: legacy-db
    table: orders
    naming_convention: snake  # overrides source for this table
```

### Переопределение для организации {: #per-org-override }

Блок `naming` выше задаёт значения по умолчанию для всего развёртывания. Каждая организация может переопределить `convention`, `domain_prefix` и `rules` по отдельности в Admin > Settings. Значение организации накладывается поверх значения развёртывания: задайте `convention` для одной организации, и все остальные организации наследуют значение развёртывания без изменений.

### Префикс домена {: #domain-prefix }

Когда `domain_prefix: true`, ко всем именам полей и типов GraphQL добавляется идентификатор домена через разделитель из двойного подчёркивания:

| Таблица | Домен | Имя поля |
| ------- | -------- | ----------- |
| `orders` | `sales-analytics` | `sales_analytics__orders` |
| `customer_segments` | `customer-insights` | `customer_insights__customer_segments` |

Это предотвращает коллизии имён, когда в разных доменах есть таблицы с одинаковым именем, и делает запросы самодокументируемыми.

### Словоизменение {: #inflection }

Единственное и множественное число в именах — поля связей, псевдонимы, термины глоссария — берутся из поиска в английском словаре. Слово, которое знает словарь, принимает свою словарную форму (`person` в `people`, `loss` в `losses`). Слово, которого нет в словаре, принимает форму по правилам.

Если у существительного несколько допустимых форм множественного числа, побеждает образованная регулярно (`schema` в `schemas`, `index` в `indexes`, `maximum` в `maximums`). Частота слова разрешает равенство только между нерегулярными формами, когда регулярная форма не допускается. Если допустимы и нулевое множественное, и регулярное, побеждает нулевое (`fish` остаётся `fish`, `salmon` остаётся `salmon`).

Словарь — это общий словарь английских форм существительных, поставляемый вместе с Provisa по совместимой лицензии. Специализированные лексиконы не используются.

### Правила именования {: #naming-rules }

Regex-правила, применяемые к именам таблиц при генерации имён полей GraphQL. Применяются по порядку до разрешения уникальности.

### Таблица имён {: #names-table }

После каждой сборки модели Provisa материализует мета-таблицу `model_names`. В ней хранится имя каждого объекта модели в SQL, GraphQL, Cypher, proto и ограничениях PostgreSQL вместе с любыми проблемами именования, которые вызвало соглашение (коллизии, зарезервированные слова, усечения). Запрашивайте её как любую другую мета-таблицу:

```sql
SELECT object_kind, object_id, surface, name, problem
FROM model_names
WHERE problem IS NOT NULL
ORDER BY object_kind, object_id;
```

Таблица охватывает только последнюю сборку. Используйте её, чтобы проверить именование перед выпуском или убедиться, что смена соглашения дала ожидаемый эффект.

## Таблицы {: #tables }

```yaml
tables:
  - source_id: sales-pg
    domain_id: sales-analytics
    schema: public
    table: orders
    alias: purchase_orders     # optional: override GraphQL name
    description: "Customer purchase orders"  # optional: GraphQL description
    columns:
      - name: id
        visible_to: [admin, analyst]
      - name: email
        visible_to: [admin, analyst]
        masks:                    # first entry the reader holds applies
          - to: [admin]           # admin sees raw
          - mask: {type: regex, pattern: "^(.{2}).*(@.*)$", replace: "$1***$2"}  # every other reader sees it masked
        alias: email_address      # optional: override GraphQL field name
        description: "Primary email address"  # optional: appears in SDL
      - name: amount
        visible_to: [admin]
        masks:
          - to: [admin]
          - mask: {type: constant, value: 0}
      - name: created_by
        visible_to: [admin, analyst]
      - name: created_at
        visible_to: [admin, analyst]
        masks:
          - to: [admin]
          - mask: {type: truncate, precision: month}
    write_grants:                 # who may write this table, per role and operation
      - role: admin
        operation: insert
        columns: [email, amount]
        check: "TRUE"             # any row may be inserted
        presets:                  # set by the grant; the statement may not supply them
          - {column: created_by, source: session, name: user_id}
          - {column: created_at, source: now}
      - role: admin
        operation: update
        columns: [email, amount]
        rows: "TRUE"              # any row may be updated
        check: "TRUE"
```

### Ограничения колонок {: #column-restrictions }

`visible_to` колонки — это список разрешённых: роли, названные в нём, читают колонку, как и каждая роль, построенная на одной из них. Пустой список не допускает ни одной роли. Колонка, зарегистрированная без списка, начинает с роли, которая её регистрирует, и ролей чтения по умолчанию вашей организации.

Роли чтения по умолчанию — настройка организации. По умолчанию это Viewer, поэтому каждая роль, построенная на Viewer, читает новую колонку, пока вы не уберёте Viewer из её списка. Чтобы изменить настройку, откройте **Admin → Domains → Settings → Default read roles** и выберите роли вашей организации; несуществующая роль отклоняется. Настройка применяется к колонкам, зарегистрированным после её сохранения. Уже зарегистрированные колонки сохраняют свои списки.

Списки записи начинаются пустыми. По умолчанию у таблицы нет ограничения записи, поэтому ни одна роль не может в неё писать. Разрешение даёт роли одну операцию (`insert`, `update` или `delete`) над таблицей. В таблице не больше одного разрешения на роль и операцию.

| Поле разрешения | Значение |
| ----------- | ------- |
| `columns` | Колонки, которые `INSERT` может перечислить, а `UPDATE` — задать. Разрешение `delete` их не называет. |
| `rows` | Строки, которых может касаться `UPDATE` или `DELETE`: SQL-предикат над колонками таблицы. У разрешения `insert` его нет. |
| `check` | Условие, которому должна удовлетворять каждая строка, записанная `INSERT` или оставленная `UPDATE`: SQL-предикат. У разрешения `delete` его нет. |
| `presets` | Колонки, которые разрешение задаёт само. Инструкция не может их передать, поэтому колонка с пресетом не входит также в `columns`. |

Если опустить `rows` или `check`, разрешение берёт фильтр строк роли на чтение для этой таблицы: роль пишет те строки, которые читает, если разрешение не говорит иного. `"TRUE"` означает любую строку. Прежние ключи `writable_by` у колонки и `column_presets` у таблицы отклоняются; конфигурация не загрузится, пока их не заменят на `write_grants`.

Каждая запись на любой поверхности допускается в таком порядке: у роли есть право `write`; у роли есть разрешение на операцию над таблицей; каждая колонка, которую пишет инструкция, указана в разрешении; пресеты разрешения добавляются к инструкции; предикат `rows` присоединяется через AND к `WHERE` инструкции `UPDATE` или `DELETE`; а `check` вычисляется на новых строках до того, как что-либо отправлено источнику. Инструкция, которую `check` не может решить, отклоняется. Колонки разрешения также определяют, какие поля мутаций GraphQL предлагает роли: по одному полю на каждую операцию, на которую у неё есть разрешение, ровно с этими колонками.

Некоторым инструкциям нужно более широкое разрешение. `TRUNCATE` требует разрешения `delete` на все строки. `MERGE` требует разрешений `insert` и `update`, оба на все строки. `INSERT ... ON CONFLICT DO UPDATE` требует разрешения `update` на все строки без пресетов. `COPY ... FROM STDIN` требует разрешения `insert` без пресетов.

Разрешения наследуются. Дочерняя роль берёт для каждой таблицы и операции разрешение ближайшей роли в своей цепочке, у которой оно есть; собственное идёт первым. Мета-роль держит свёртку разрешений своих участников: объединение их колонок, OR их предикатов `rows` и `check` и только те пресеты, которые все участники задают одинаково.

В административном интерфейсе раздел **Запись** таблицы перечисляет разрешения и редактирует их вместе.

### Псевдонимы {: #aliases }

Псевдонимы таблиц и столбцов переопределяют имя GraphQL по умолчанию. Полезно для:

- Переименования непонятных имён в базе данных (например, `tbl_cust_seg` → `customer_segments`)
- Избегания сокращений в слое API
- Создания чистого предметно-ориентированного словаря

### Описания {: #descriptions }

Описания таблиц и столбцов включаются в сгенерированный SDL GraphQL. Они отображаются в проводнике документации GraphiQL и в запросах интроспекции. Задавайте их в конфигурационном YAML или через панель администрирования.

### Path (вычисляемое извлечение из JSON) {: #path-computed-json-extraction }

Столбцы могут извлекать значения из исходного столбца JSON/JSONB с помощью `path` в точечной нотации. Это полезно для слабоструктурированных данных в сообщениях Kafka, документах MongoDB или столбцах JSONB PostgreSQL.

```yaml
columns:
  - name: payload
    type: varchar
    visible_to: []            # hide the raw JSON column
  - name: order_id
    type: integer
    path: payload.order_id    # extracts from payload column
    visible_to: [admin, analyst]
  - name: customer_name
    type: varchar
    path: payload.customer.name
    visible_to: [admin, analyst]
```

Формат path — `source_column.key1.key2...`. Компилятор генерирует `json_extract_scalar(source_column, '$.key1.key2')` в SQL.

**Влияние на маршрутизацию:** столбцы с path используют операторы JSON PostgreSQL (`->>`), которые нативно поддерживаются прямой маршрутизацией PG. Для источников, отличных от PostgreSQL (MySQL, SQL Server и т. д.), запросы со столбцами path автоматически маршрутизируются через движок федерации. На мутации это не влияет, поскольку столбцы path — вычисляемые поля только для чтения.

### Типы маскирования {: #masking-types }

| Тип | Поля | Описание |
| ------ | -------- | ------------- |
| `regex` | `pattern`, `replace` | REGEXP_REPLACE (только строковые столбцы) |
| `constant` | `value` | Замена литералом (NULL, 0, MAX, MIN, произвольное значение) |
| `truncate` | `precision` | DATE_TRUNC (только столбцы даты/времени) |

## Связи (Relationships) {: #relationships }

```yaml
relationships:
  - id: orders-to-customers
    source_table_id: orders
    target_table_id: customers
    source_column: customer_id
    target_column: id
    cardinality: many-to-one   # or: one-to-many

  - id: orders-to-reviews
    source_table_id: orders        # sales-pg source
    target_table_id: product_reviews  # reviews-mongo source
    source_column: product_id
    target_column: product_id
    cardinality: one-to-many
    materialize: true              # auto-create MV for this cross-source join
    refresh_interval: 600          # refresh every 10 minutes
```

### Автоматическая материализация {: #auto-materialization }

Установите `materialize: true` на связи, чтобы автоматически сгенерировать материализованное представление для межисточниковых JOIN. Это позволяет избежать дорогостоящих федеративных запросов за счёт предварительного вычисления результата JOIN.

- Материализованные представления генерируются только для межисточниковых связей (JOIN в пределах одного источника уже быстрые)
- Для связи, поддерживаемой через junction-таблицу, материализованное представление покрывает двухшаговый обход: переход к источнику, переход к junction, дискриминатор и собственные столбцы junction как атрибуты ребра. Junction считается отдельным звеном, поэтому ребро межисточниковое, если любая из трёх таблиц находится в другом источнике
- Материализованное представление изначально устаревшее и заполняется фоновым циклом обновления
- Мутации любой из таблиц-источников помечают материализованное представление как устаревшее для повторного обновления
- `refresh_interval` по умолчанию 300 секунд (5 минут)

## Роли {: #roles }

```yaml
roles:
  - id: finance_admin
    description: Registers finance's sources and tables.
    capabilities: [source_registration, table_registration]
    domain_access: [finance]
  - id: sales_analyst
    description: Queries the sales analytics domain.
    parents: [analyst]
    capabilities: [usage, query_development, glossary_read, data_product_read]
    domain_access: [sales-analytics]
  - id: junior_analyst
    description: A new analyst, who reads the data and does not develop queries.
    parents: [sales_analyst]
    capabilities: [usage, glossary_read]
    domain_access: [sales-analytics]
```

Роль с `parents` обладает тем, что она перечисляет из того, чем обладают её родители: её возможности, `domain_access` и `residency_values` пересекаются с объединением того, чем обладают родители. Поэтому перечисляйте всё, чем роль должна обладать, а не только то, что она добавляет. Право, которого нет ни у одного родителя, приводит к сбою загрузки с указанием роли и права, как и его сохранение в форме роли. Ограничения колонок и списки ролей объектов, называющие родителя, по-прежнему допускают дочернюю роль. См. [Наследуемые роли](#inherited-roles).

Роль без возможностей ничего не может делать, включая чтение, и не запускает ни одной команды. Она может нести имя или значения сессии для правил строк либо быть родителем, которого называют только списки ролей.

### Возможности (Capabilities) {: #capabilities }

| Возможность | Что разрешает |
| ----------- | ------------- |
| `catalog_read` | Чтение домена meta. У Viewer её нет, поэтому роль получает её, называя её под родителем, который ею обладает (`developer`, `source_admin`, `security_admin` или `org_operator` и построенные на них роли). Без неё роль видит основные метаданные только для таблиц, которые она может читать, писать или видеть в списке, и только по SQL. |
| `glossary_read` | Чтение бизнес-глоссария. |
| `data_product_read` | Просмотр продуктов данных. |
| `usage` | Выполнение запросов к управляемым данным. |
| `chat` | Пользоваться чатами Provisa, которые расходуют модель ИИ организации. Другим ИИ-клиентам это право не нужно. |
| `query_development` | Использование функций разработки запросов. Для чтения данных она не нужна. |
| `full_results` | Получение полных результатов вместо выборки. |
| `write` | Запись данных, когда у роли есть ограничение записи. |
| `command_execution` | Запуск команд, назначенных роли, в перечисленных ею доменах. Сама по себе данных не читает. Команды каталога только для чтения в домене meta требуют вместо неё `catalog_read`. |
| `no_aggregations` | Лишает роль агрегатных запросов. |
| `create_view` | Создание представлений. |
| `materialize_view` | Создавать материализованное представление, делать представление материализованным или менять запрос материализованного представления — в каждом домене, в котором оно находится или который читает. Материализованное представление сохраняет только собственные правила, поэтому обладатель этого права может вывести данные из-под правил читаемых таблиц. Без этого права сохранение становится запросом, который решает тот, у кого оно есть. |
| `approve_view` | Утверждение представлений. |
| `create_relationship` | Определение связей между таблицами. |
| `approve_relationship` | Утверждение связей. |
| `ignore_relationships` | Соединение таблиц, которые не охватывает ни одна утверждённая связь. |
| `source_registration` | Регистрация источников данных, их изменение и удаление. |
| `table_registration` | Регистрация таблиц из источника, их изменение и удаление. |
| `access_config` | Настройка правил строк и других параметров доступа. |
| `column_grant` | Задание ограничений колонок. |
| `masking_config` | Настройка масок колонок. |
| `sensitive_data` | Пометка колонок как чувствительных и изменение способа их скрытия во всех окружениях. |
| `view_governance` | Просмотр столбцов управления в каталоге: кто может читать колонку, её маски и SQL представления. |
| `user_management` | Управление пользователями организации и их ролями. |
| `assign_entitlements` | Задание списков прав участника в пределах того, что даёт `user_management`. |
| `glossary_rw` | Редактирование глоссария в доменах роли. |
| `org_glossary_rw` | Редактирование любого термина глоссария в организации. |
| `data_product_rw` | Создание, редактирование и удаление продуктов данных. |
| `agent_rw` | Создавать, изменять и удалять агентов. |
| `dq_read` | Чтение проверок качества данных и их результатов. |
| `dq_rw` | Управление проверками качества данных, ожиданиями и обещаниями. |
| `org_settings` | Чтение и изменение настроек организации. |
| `observability` | Просмотр производительности, состояния и трассировок и чтение домена ops. |
| `environment_switch` | Работа в окружениях, отличных от продакшена. |
| `environment_owned_management` | Создание окружений и удаление тех, которыми владеет роль. |
| `environment_management` | Создание и удаление любого окружения. |
| `environment_data` | Изменение выбора данных окружения, например режима данных и привязок источников. |
| `data_residency` | Указание, где хранятся данные таблицы, источника или материализованного представления, для регионов из `residency_values`. |
| `platform_settings` | Чтение и изменение настроек всего развёртывания. |
| `cross_org` | Действие в организациях, участником которых пользователь не является. |

## Правила безопасности на уровне строк (RLS) {: #rls-rules }

```yaml
rls_rules:
  - table_id: orders
    role_id: analyst
    filter: "region = current_setting('provisa.user_region')"
    description: Analysts read only their own region's orders.
```

## Материализованные представления {: #materialized-views }

```yaml
materialized_views:
  - id: mv-orders-customers
    source_tables: [orders, customers]
    join_pattern:
      left_table: orders
      left_column: customer_id
      right_table: customers
      right_column: id
      join_type: left
      # Add via_table with via_left_column/via_right_column (and
      # via_type_column/via_type_value when the junction is discriminated) to
      # cover a two-hop junction traversal instead of a direct join.
    target_catalog: postgresql
    target_schema: mv_cache
    refresh_interval: 300
    enabled: true
```

## Представления (управляемые вычисляемые наборы данных) {: #views-governed-computed-datasets }

Представления — это вычисляемые наборы данных, определённые на SQL, с полным управлением на уровне столбцов. Это управляемый механизм добавления агрегаций, преобразований и производных метрик в модель.

```yaml
views:
  - id: monthly-revenue
    sql: |
      SELECT DATE_TRUNC('month', created_at) AS month,
             region,
             SUM(amount) AS revenue,
             COUNT(*) AS order_count
      FROM orders
      GROUP BY 1, 2
    description: "Monthly revenue by region"
    domain_id: sales-analytics
    materialize: true
    refresh_interval: 3600
    columns:
      - name: month
        visible_to: [admin, analyst]
      - name: region
        visible_to: [admin, analyst]
      - name: revenue
        visible_to: [admin]
      - name: order_count
        visible_to: [admin, analyst]
```

| Поле | Обязательно | Описание |
| ------- | ---------- | ------------- |
| `id` | Да | Уникальный идентификатор представления |
| `sql` | Да | SQL-инструкция SELECT, определяющая представление |
| `domain_id` | Да | Домен для видимости схемы |
| `materialize` | Нет | `true` = периодическое обновление через CTAS, `false` = живое федеративное представление |
| `refresh_interval` | Нет | Секунды между обновлениями (только для материализованных, по умолчанию 300) |
| `description` | Нет | Отображается в SDL GraphQL |
| `alias` | Нет | Переопределяет имя GraphQL |
| `columns` | Да | Определения столбцов с видимостью, маскированием, описаниями |

### Материализованное или живое {: #materialized-vs-live }

- **`materialize: true`**: Provisa создаёт таблицу через CTAS и обновляет её по расписанию. Быстрее запросы, но данные могут устаревать до `refresh_interval` секунд.
- **`materialize: false`**: Provisa создаёт федеративное представление. Запросы всегда возвращают актуальные данные, но могут выполняться медленнее для сложных агрегаций.

Представления проходят тот же конвейер управления, что и таблицы: RLS, маскирование, выборку и видимость по ролям. Поэтому ничто не может добавить в платформу новую семантику без надзора стюарда.

### Представления с историей (путешествие во времени) {: #views-with-history-time-travel }

Таблица или материализованное представление может хранить каждую версию своих строк и читаться на прошлый момент. Для этого вы сопоставляете три столбца источника и объявляете все три или ни одного:

```yaml
views:
  - id: customer-history
    sql: SELECT customer_id, tier, effective_date, updated_at FROM crm.customers
    domain_id: sales
    materialize: true
    business_key: [customer_id]
    valid_time: effective_date
    recorded_time: updated_at
    columns:
      - {name: customer_id, visible_to: [analyst]}
      - {name: tier, visible_to: [analyst]}
      - {name: effective_date, visible_to: [analyst]}
      - {name: updated_at, visible_to: [analyst]}
```

| Поле | Описание |
| ------- | ------------- |
| `business_key` | Столбцы, которые обозначают одно и то же во всех версиях, например `transaction_id`. Все версии записи имеют этот ключ. |
| `valid_time` | Столбец с датой, которую ваш бизнес даёт записи: когда её согласовали, провели или она вступила в силу. |
| `recorded_time` | Столбец с моментом, когда эта версия записи была введена или изменена, например `updated_at`. |

Каждый из них называет столбец таблицы или представления. Представление, которое их объявляет, задаёт `materialize: true`, и Provisa выбирает, как хранить версии. Запись в `tables:` принимает те же три ключа.

У двух времён есть и другие названия: время записи (recorded time), которое в литературе о темпоральных базах данных называют временем транзакции, а в SQL:2011 системным временем; действительное время (valid time), которое в SQL:2011 называют временем приложения, или дата вступления в силу.

Для одной и той же версии они могут различаться:

| Пример | `valid_time` | `recorded_time` |
| ------- | ------------ | --------------- |
| Платёж 100 за 3 октября исправлен на 120; исправление внесено 5 октября. | Исправление сохраняет 3 октября. | Исправление получает 5 октября. |
| Полевое измерение, сделанное 3 октября в 14:10, введено 6 октября. Опечатку в нём исправили 7 октября. | 3 октября 14:10, сохраняется при исправлении. | 6 октября. Исправление получает 7 октября. |
| Сделка проведена при исполнении с датой сделки 3 октября. 4 октября количество оказалось неверным и было исправлено. | Дата сделки 3 октября, сохраняется при исправлении. | 3 октября 10:02. Исправление получает 4 октября. |

Прочитанная так, как она была записана на 3 октября, сделка показывает неверное количество. Прочитанная по тому, что известно сейчас, она показывает исправленное.

Версия действует от своего момента до момента следующей версии. Удаление вступает в силу, когда Provisa его записывает.

**Чтение.** Простое чтение отвечает версией каждого ключа, действующей сейчас. Чтобы прочитать другое время, дайте отношению его собственный аргумент `as_of` там, где инструкция его называет: момент или диапазон в виде интервала ISO 8601 `start/end`:

```sql
SELECT * FROM "banking"."view_eod_totals"(as_of => '2026-03-01T00:00:00') AS e
SELECT * FROM "banking"."view_eod_totals"(as_of => '2026-01-01T00:00:00/2026-04-01T00:00:00') AS e
```

Момент отвечает версией каждого ключа, действовавшей тогда. Диапазон отвечает каждой версией, действовавшей в любой момент внутри него, по строке на версию.

**Как записано.** Исправление, записанное позже, меняет то, что представление говорит о прошлом: версия, действующая 30 сентября, — исправленная, как только исправление записано. Чтобы прочитать представление таким, каким Provisa записала его в некий момент, до любых последующих исправлений, добавьте `as_recorded`, один момент ISO 8601:

```sql
SELECT * FROM "banking"."view_eod_totals"(as_of => '2026-09-30T12:00:00', as_recorded => '2026-10-01T00:00:00') AS e
```

Каждая версия, записанная после этого момента, отбрасывается, и as-of затем выбирает версию, действовавшую в его собственное время. С одним `as_recorded` чтение отвечает версией каждого ключа, действовавшей по записи на тот момент. Он принимает один момент времени.

**Где пишутся аргументы.** Каждая ссылка несёт своё время, поэтому одна инструкция может прочитать представление в два момента через две ссылки, а ссылка без аргументов читает текущее состояние. Время может быть и связанным значением, `(as_recorded => $1)`, со значением, переданным в `params` запроса. Аргументы принимает только отношение, хранящее свои версии: таблица или представление с историей и таблица Iceberg или Delta, которая перемещается по своим снапшотам и поэтому принимает только `as_recorded` (снапшот, действовавший в тот момент). Любое другое отношение, неверно заданное время, диапазон для `as_recorded` или `as_of` на таблице Iceberg или Delta отклоняются с HTTP 400 с указанием отношения.

Те же два имени — аргументы поля отношения в GraphQL, на корневых полях и на поле связи, цель которого хранит свои версии, поэтому два псевдонима могут прочитать одно представление в два момента:

```graphql
{
  reported: view_eod_totals(as_recorded: "2026-10-01T17:00:00") { branch net_movement }
  restated: view_eod_totals(as_recorded: "2026-10-12T17:00:00") { branch net_movement }
}
```

REST принимает их как параметры запроса `as_of` и `as_recorded` конечной точки таблицы, а инструмент MCP `describe_table` сообщает, какие аргументы принимает таблица. Поле `resolve` домена `meta` (GraphQL, REST и MCP) тоже принимает `as_of` и `as_recorded`, и переданный ему диапазон отвечает `versions` строки вместо её `row`; так же и вызов gRPC `Resolve`. Билет Arrow Flight принимает их как свои параметры `as_of` и `as_recorded`, а сессия pgwire задаёт значение по умолчанию для выполняемых ею инструкций через `SET provisa.as_of` и `SET provisa.as_recorded`, которое собственные аргументы ссылки переопределяют. Поля выбора «As of» и «As recorded at» обозревателя SQL записывают аргументы в инструкцию. Запись аудита каждой инструкции хранит время, на которое она читала, `as_of` и `as_recorded`, когда она читала на одно время. Права, маски и правила строк применяются как при любом чтении.

Каждое представление с историей возвращает ещё три колонки, предоставляемые так же, как его колонка времени источника (иначе первая ключевая колонка):

| Колонка | Значение |
| ------- | ------- |
| `source_from` | Когда эта версия вступила в силу: её время источника или, при его отсутствии, время загрузки |
| `source_to` | Когда вступила в силу следующая версия; пусто, пока действует эта |
| `recorded_at` | Когда Provisa записал эту версию |

**Время источника из захвата изменений данных.** Таблица, загруженная захватом изменений данных, несёт время своего коммита как `source_committed_at`, чтобы представление с историей указало его как время источника:

- Debezium: время коммита базы данных, которое несёт каждое событие изменения (`source.ts_ms`). У строки, скопированной полной сборкой реплики, нет события изменения, поэтому её `source_committed_at` пуст, пока строка снова не изменится, если только источник не PostgreSQL с включёнными метками времени коммита (следующий пункт).
- PostgreSQL с сигналом изменения `native`: время коммита, которое PostgreSQL хранит для каждой строки (`pg_xact_commit_timestamp(xmin)`), читаемое собственным драйвером источника при сборке реплики. PostgreSQL хранит его только при `track_commit_timestamp = on`. Включите его, чтобы получать время источника с нативным сигналом; без него `source_committed_at` пуст. Включение или выключение параметра пересобирает реплику.

Темы Kafka без конверта Debezium не несут времени коммита.

### Представления по календарю {: #views-on-a-calendar }

Материализованное представление может брать расписание из календаря: оно строится на закрытии каждого окна, которое ему даёт календарь (рабочий день, неделя, месяц, квартал или год), а представление, хранящее историю, помечает каждую версию этим закрытием. Конфигурация объявляет свои календари в `calendars:`:

```yaml
calendars:
  - name: bank
    version: v1
    tz: America/New_York
    day_close: "18:00"
    holidays: [2026-11-26, 2026-12-25]

views:
  - id: daily-totals
    sql: |
      SELECT store, business_date, SUM(amount) AS total
      FROM fin.payments
      GROUP BY store, business_date
    domain_id: finance
    materialize: true
    calendar: bank
    grain: daily
    business_day_grain: true
    columns:
      - {name: store, visible_to: [analyst]}
      - {name: business_date, visible_to: [analyst]}
      - {name: total, visible_to: [analyst]}
```

| Поле | Обязательно | Описание |
| ------- | ---------- | ------------- |
| `name` | Да | Имя, которое представление указывает как свой `calendar` |
| `version` | Да | Метка версии. У одного имени может быть несколько версий, у каждой свои праздники. |
| `base_system` | Нет | `gregorian` (по умолчанию), `fiscal` или `retail_445` |
| `tz` | Нет | Часовой пояс IANA, в котором идут дни календаря (по умолчанию `UTC`) |
| `fiscal_anchor_month`, `fiscal_anchor_day` | Нет | Месяц и день начала финансового года (по умолчанию 1 и 1) |
| `retail_anchor` | Нет | Первая дата эталонного года 4-4-5; она нужна для `retail_445` |
| `week_start` | Нет | День начала недели, от 0 = понедельник до 6 = воскресенье (по умолчанию 0) |
| `holidays` | Нет | Даты, которые не являются рабочими днями |
| `weekend` | Нет | Дни недели, которые не являются рабочими, 0 = понедельник (по умолчанию `[5, 6]`) |
| `day_close` | Нет | Местное время закрытия рабочего дня, `"HH:MM"`. День D тогда идёт от закрытия предыдущего дня до закрытия D. Без него день заканчивается в полночь. Заключайте его в кавычки: YAML читает `18:00` без кавычек как число. |

Календарь сохраняется раньше таблиц, поэтому представления, которые его называют, его находят. Запись, которую отклонила бы мутация `createCalendar`, отклоняется с тем же сообщением `invalid calendar: ...`, и конфигурация не загружается. Экспорт модели записывает каждый календарь в `calendars:`.

Представление называет свой календарь этими ключами. Запись в `tables:` принимает их как `mv_calendar`, `mv_grain`, `mv_business_day_grain`, `mv_allowed_lateness` и `mv_expected_events`.

| Поле | Описание |
| ------- | ------------- |
| `calendar` | `name` календаря |
| `grain` | `daily`, `weekly`, `monthly`, `quarterly` или `annual`; n-й день недели, например `3WE` (третья среда) или `LFR` (последняя пятница); или правило RFC 5545, например `FREQ=WEEKLY;INTERVAL=2;BYDAY=MO` |
| `business_day_grain` | `true`: дневное окно существует только в рабочий день, поэтому в выходной или праздник сборка не выполняется |
| `allowed_lateness` | Сколько секунд после закрытия окна сборка ждёт данных, зафиксированных с опозданием (по умолчанию 0) |
| `expected_events` | Входные данные, которые должны быть актуальны до закрытия окна. Если ключ не указан, все входные данные, которые читает представление; `[]`, никакие. |

Представление, которое называет календарь, не объявленный ни конфигурацией, ни `createCalendar`, отклоняется при запуске цикла событий: `unknown calendar 'ledger'; registered: [...]`.

**Сборка одного рабочего дня.** Аргумент `window` мутации `refreshMv`, дата, строит представление, зафиксированное на закрытие этого рабочего дня:

```graphql
mutation {
  refreshMv(mvId: "daily-totals", window: "2026-10-02") { success message code }
}
```

То, что добавляет сборка, помечается закрытием окна календаря для этой даты, так же как его пометила бы сама сборка на закрытии, поэтому чтение по состоянию записи на это закрытие возвращает его. Представление с историей, построенное так, перестраивает даты, входные данные которых изменились с его последней сборки, поэтому исправление, записанное до сборки следующего дня, учитывается для своей даты. Представление, которое не называет календарь, отклоняется (`schema.mv_window_needs_calendar`), как и дата, на которую в его календаре нет окна, например праздник при гранулярности по рабочим дням.

### Представления только для чтения {: #query-only-views }

И представления с `materialize: true`, и с `materialize: false` предоставляют свой тип GraphQL только для запросов. Для отношений, поддерживаемых `view_sql`, не генерируются мутации insert, upsert, update или delete.

## Кеш {: #cache }

```yaml
cache:
  enabled: true
  redis_url: ${env:REDIS_URL}
  redis_headroom_percent: 10    # share of Redis maxmemory cache writes leave free
  default_ttl: 300
```

### Иерархия кеша {: #cache-hierarchy }

Порядок разрешения TTL (наиболее конкретное значение побеждает): **таблица** > **источник** > **глобальное значение по умолчанию**. Используется первое ненулевое значение.

```yaml
cache:
  enabled: true
  redis_url: ${env:REDIS_URL}
  default_ttl: 300              # global fallback: 5 minutes

sources:
  - id: sales-pg
    cache_enabled: true          # toggle caching for all tables in this source
    cache_ttl: 600               # source override: 10 minutes

tables:
  - source_id: sales-pg
    table: orders
    cache_ttl: 60                # table override: 1 minute (frequently changing)
  - source_id: sales-pg
    table: customers
    # no cache_ttl → inherits source TTL (600s)
```

Установка `cache_enabled: false` на источнике отключает кеширование для всех таблиц этого источника независимо от TTL на уровне таблицы. Ключи кеша всегда включают `role_id` и значения контекста безопасности на уровне строк для разделения по соображениям безопасности.

### Включение для отдельного запроса {: #per-request-opt-in }

Кеш ответов выключен для каждого запроса, который его не запрашивает. Запрос включает его так:

| Интерфейс | Включение |
| --- | --- |
| GraphQL (`/data/graphql`, Arrow Flight) | `@cached` на операции, при необходимости `@cached(ttl: 60)` |
| SQL (pgwire, Flight SQL, `/data/sql`) | строка комментария `-- @provisa cache=true` или `-- @provisa cache_ttl=60` в инструкции |
| Cypher (`/data/cypher`, Neo4j Query API, Bolt, Arrow Flight) | строка комментария `// @provisa cache=true` или `// @provisa cache_ttl=60` в запросе |
| SPARQL (`/data/sparql`) | строка комментария `# @provisa cache=true` или `# @provisa cache_ttl=60` в запросе |
| gRPC (и HTTP-прокси gRPC) | метаданные вызова (заголовки на прокси) `x-provisa-cache: true` или `x-provisa-cache-ttl: 60` |
| REST, JSON:API и, как альтернатива указанию в тексте: GraphQL по HTTP, `/data/cypher`, `/data/sparql`, Neo4j Query API | заголовок запроса `Cache-Control: max-age=60` (или `max-stale=60`) либо `x-provisa-cache: true` / `x-provisa-cache-ttl: 60` |

`ttl`, не являющийся целым числом, приводит к ошибке запроса. Запрос, который указывает включение дважды (в тексте и в заголовке или в двух заголовках) с разными значениями, завершается ошибкой `400`; ни одному значению предпочтение не отдаётся. `Cache-Control: no-cache` или `no-store` означает отсутствие кеша, как без заголовка.

Без подсказки запрос не читает кеш и не пишет в него. С ней по-прежнему решают настройки выше: результат кешируется, только если у каждого читаемого источника `cache_enabled: true`, а разрешённый TTL каждой таблицы больше 0. Запись живёт `ttl` запроса, если он указан, иначе — кратчайший разрешённый TTL прочитанных таблиц.

Подсказка лишь соглашается на более старые данные ради скорости. Она никогда не делает чтение более свежим, чем позволяют настройки оператора: свежесть загрузки и реплики (`cache_ttl`, `change_signal`), `row_materialize`, снимки `load_protected` и проверки свежести действуют для запроса с подсказкой точно так же, как без неё. См. [Свежесть и нагрузка: кто решает](#freshness-and-load-who-decides).

`@noCache` и `-- @provisa no_cache=true` больше не существуют: при выключенном по умолчанию кеше обходить нечего.

Запись делает недействительной каждую запись кеша, которую пишущая организация хранит для записанных таблиц; записи другой организации для той же таблицы не затрагиваются. Если инвалидация не удалась, запрос завершается ошибкой, а не оставляет устаревшие записи.

### Подбор размера Redis для больших ответов GraphQL {: #size-redis-for-large-graphql-answers }

Ответ GraphQL по HTTP передаётся потоком при любом размере. По мере поступления строк от движка Provisa записывает список каждого корневого поля в Redis, указанный в `cache.redis_url`, как строки JSON. Когда все списки записаны, тело выходит из Redis как обычный документ GraphQL. Provisa держит только один пакет строк за раз, поэтому её собственная память остаётся постоянной. Размер ответа важен для Redis.

Так происходит с каждым списком GraphQL, даже при `cache.enabled: false`, поэтому для GraphQL по HTTP Redis должен быть доступен. Кеш определяет, как долго остаются списки. Если запрос включил кеширование, они живут столько же, сколько запись кеша, и попадание передаётся из них. Без включения Provisa удаляет их по окончании тела. Списки, оставшиеся от сервера, который остановился на середине, истекают через 10 минут.

Ответ занимает в Redis примерно столько же, сколько его несжатое тело JSON. Чтобы измерить:

```bash
curl -s -H 'Content-Type: application/json' -H 'X-Provisa-Role: analyst' \
  -d '{"query": "{ orders { id amount } }"}' \
  http://localhost:8001/data/graphql | wc -c
```

Сложите то, что Redis хранит в самый загруженный момент:

| Что | Память |
| --- | --- |
| Кешированные ответы | Размер каждого ответа, хранимого одновременно. Каждое отдельное сочетание запроса, роли и значений безопасности на уровне строк — собственная запись до окончания её TTL |
| Отправляемые ответы | Размер каждого текущего ответа, кешированного или нет |
| Всё остальное в этом Redis | Горячие таблицы, кешированные результаты с других поверхностей, счётчики ограничения частоты и сохранённые запросы |

Десяти кешированным отчётам по 200 МБ и четырём некешированным выгрузкам по 500 МБ, идущим одновременно, нужно около 4 ГБ, плюс последняя строка таблицы.

**Задайте `maxmemory`.** Provisa читает эту настройку Redis перед каждой записью. Держите её ниже памяти, которая действительно есть у хоста или контейнера Redis. При `0`, значении Redis по умолчанию на 64-разрядных хостах, Provisa не видит предела, и достаточно большой ответ может расти, пока операционная система не завершит Redis.

Redis, поставляемый с Provisa, устанавливает `maxmemory` в 75 % от предела памяти контейнера. Остальное — на то, что Redis использует сверх данных, например на перезапись своего файла append-only. Поднимите предел, и `maxmemory` последует за ним:

| Установка | Настройка | Предел по умолчанию |
| --- | --- | --- |
| Чарт Helm | `redis.resources.limits.memory` | 512 MiB |
| Docker Compose (`docker-compose.core.yml`) | `PROVISA_REDIS_MEMORY_MB` | 1024 MiB |

На Redis, которым управляете вы, задайте `maxmemory` в его собственной конфигурации.

**Задайте `maxmemory-policy` как `noeviction`.** Это значение Redis по умолчанию, и поставляемый Redis его устанавливает. Любая другая политика позволяет Redis отбросить ключи, на которые Provisa ещё рассчитывает: строки отправляемого ответа или индекс, который говорит, какие записи кеша должна сделать недействительными запись. При `noeviction` заполненный Redis отклоняет запись, пока записи не истекут или не станут недействительными, поэтому Provisa прекращает кешировать раньше этого момента.

**Запас.** Некоторые запросы не могут выполниться, если Redis чего-то не запишет: запрос, учитываемый в ограничении частоты роли, или запрос, берущий разрешение на источнике с `max_live_concurrency`. Provisa держит свободными 10 % от `maxmemory` для таких записей. Кешированные результаты, горячие таблицы, сохранённые запросы и списки отправляемого ответа записываются, только пока Redis остаётся ниже оставшихся 90 %. Дальше запись в кеш пропускается, и запрос получает ответ без неё. Долю задаёт `cache.redis_headroom_percent` (от 1 до 90) или `PROVISA_REDIS_HEADROOM_PERCENT`. Поднимите её, если несколько процессов Provisa пишут большие результаты в один и тот же момент: каждый процесс видит только собственные текущие записи. Если этим Redis пользуются другие приложения, они всё же могут заполнить запас.

**Что происходит за пределом.** Когда следующий пакет попал бы в запас, Provisa перестаёт писать в Redis и передаёт оставшиеся строки прямо из движка. Клиент всё равно получает весь ответ. Он не кешируется, поэтому тот же запрос выполняется заново, и ни одна другая запись не вытесняется ради него. К этому моменту тело уже началось. Если запрос завершается ошибкой после этого, ответ сохраняет статус `200` и несёт ошибку в `errors`, в конце документа.

**Для регулярных больших ответов используйте удалённый Redis и масштабируйте его вертикально.** Запускайте Redis на собственном хосте или как управляемую службу и переводите его на более крупный узел по мере роста общего объёма. Provisa использует одну конечную точку Redis, поэтому предел — это память этого узла. Дополнительные экземпляры Provisa его не поднимают.

**Для редкого большого ответа достаточно swap.** Дайте хосту Redis место под swap и задайте `maxmemory` выше его оперативной памяти, но в пределах памяти плюс swap. Redis выполняет команды по одной, поэтому команда, ждущая страницу из swap, задерживает все остальные вызовы. Ограничения частоты, горячие таблицы и попадания в кеш замедляются, пока большой ответ пишется и читается. Добавьте оперативной памяти, если это случается часто.

Без `cache.redis_url` или с заданным `PROVISA_REDIS_EMBEDDED` хранилище работает внутри процесса Provisa и не имеет `maxmemory`. Большие ответы тогда расходуют память этого процесса. Настройте сервер Redis, прежде чем их отдавать.

Запрос `cacheStats` в [административном GraphQL API](admin-graphql.md#cache) сообщает `usedMemoryBytes`, `maxMemoryBytes`, `evictedKeys` и `skippedWrites`. `skippedWrites` считает записи в кеш, пропущенные из-за нехватки места всеми процессами Provisa на этом Redis. Если число продолжает расти, результаты отправляются без кеширования, и Redis нужно больше памяти.

## Актуальность и нагрузка: кто решает {: #freshness-and-load-who-decides }

Три стороны влияют на то, насколько свежим будет результат и какую нагрузку запрос создаст на системы за ним.

- **Исходный источник.** В идеале он сам управляет своим противодавлением: лимиты соединений, тайм-ауты операторов, реплики для чтения.
- **Оператор.** Защищает платформу, то есть сам Provisa, от противодавления. Если источник не может защитить себя, оператор защищает и его. Настройки для этого задаются на источниках и таблицах: `load_protected`, `replicate`, `federation_hints` источника, порог перенаправления больших результатов, кластер Kafka, в который пишут sink-и, и зарегистрированный watermark каждой таблицы.
- **Конечный пользователь.** Выбирает между скоростью и актуальностью, запрос за запросом.

Настройки оператора являются нижней границей. Запрос может сдвинуться выше неё, к более старым данным или меньшей нагрузке; включение кэша ответов — обычный пример. Опуститься ниже он не может никогда. Подсказка в запросе, которая сделала бы это, отклоняется с ошибкой, называющей настройку оператора.

| Входные данные запроса | Что разрешено | Отклоняется, когда |
| --- | --- | --- |
| `@route(engine: DIRECT)`, `-- @provisa route=direct` | Выбрать прямой драйвер для одного источника | таблица, которую читает запрос, имеет `load_protected` или `replicate: 0` |
| `@join`, `@reorder`, `@broadcastSize`, `/*+ ... */` | Задать свойство сессии движка, не заданное в `federation_hints` источника | меняет свойство, заданное оператором |
| `X-Provisa-Redirect-Threshold`, `@redirect(threshold:)` | Перенаправить результат раньше | значение выше порога оператора |
| `@sink(broker:)`, брокер в `X-Provisa-Sink` | Повторить брокер оператора | указан другой брокер или `KAFKA_BOOTSTRAP_SERVERS` не настроен |
| `@watermark` в подписке | Повторить зарегистрированный watermark таблицы | указан другой столбец или у таблицы его нет |
| `@cached`, `-- @provisa cache=true` | Отдать более старый результат из кэша | никогда; запись кэша не бывает свежее чтения, которое её сохранило |

Отказы возвращают HTTP 403 с кодом `query.operator_floor`, SQLSTATE `42501` через pgwire и `PERMISSION_DENIED` через Flight и gRPC.

Таблица с `load_protected` или `replicate: 0` никогда не читается запросом напрямую ни через один транспорт. Запросы читают её реплику. Источник читают только репликация и её обновления: обновление выполняется, когда этого требует `cache_ttl` или проверка актуальности; без них реплика строится один раз и далее обновляется только через поток изменений или планировщик. Для такой таблицы с `off_peak_window` (у таблицы или её источника, в часовом поясе `off_peak_tz`) обновление выполняется только пока окно открыто: обновление, наступившее или запрошенное вне окна, ждёт его следующего открытия, а окно без `cache_ttl` обновляет таблицу один раз за открытие. Первое построение никогда не откладывается, потому что чтения таблицы ждут его.

### Настройка `replicate` {: #the-replicate-setting }

`replicate` — целое число на таблице. Таблица без значения берёт значение своего источника, а если не задано ни то ни другое, действует глобальный порог. Реплика — это копия таблицы источника, хранящаяся в хранилище движка и обновляемая по настройкам актуальности таблицы; это не непрерывный поток изменений.

| Значение | Название | Смысл |
| --- | --- | --- |
| не задано | По умолчанию | Действует глобальный порог |
| `-1` | Никогда | Читается напрямую везде, где есть прямой путь. Реплицируется только на движке, который не может читать источник на месте |
| `N` больше 0 | Hot-N | Читается напрямую, пока таблица не превысит N проверенных политиками запросов за интервал, затем обслуживается из реплики |
| `0` | Всегда | Чтение идёт из реплики |

Гарантией является только «Всегда». «Никогда» и значения Hot действуют по возможности. `load_protected` вместе с `replicate: -1` отклоняется при загрузке конфигурации и при сохранении. У источника с `replicate: 0` нет прямого подключения ни на одном движке, поэтому каждая его таблица обслуживается из своей реплики.

Нижняя граница оценивается по таблицам, которые читает запрос. Запрос, не читающий ни одной таблицы, обслуживаемой из реплики, сохраняет прямой маршрут, даже если у его источника есть другие реплицируемые таблицы.

Реплика индексируется по объявленному первичному ключу и по столбцам, по которым соединяются объявленные связи; индексы строятся после её загрузки. Где эти индексы ускоряют соединения, где хранить реплики и как выбирать их актуальность — см. [Replicas](replicas.md).

### Репликация на уровне строк {: #row-level-replication }

Очень большая таблица плохо подходит для реплики всей таблицы: копия долго строится, занимает много места, а большая её часть может никогда не читаться. Задайте для такой таблицы `row_materialize: true`, и Provisa скопирует только те строки, которые запрашивают.

```yaml
tables:
  - source_id: orders-db
    domain_id: sales
    schema: shop
    table: orders
    row_materialize: true
    cache_ttl: 300
    columns:
      - name: order_id
        data_type: bigint
        is_primary_key: true
        visible_to: [analyst]
      - name: region
        data_type: varchar
        visible_to: [analyst]
      - name: amount
        data_type: decimal(12,2)
        visible_to: [analyst]
```

В интерфейсе администрирования это **Replicate row by row** в форме редактирования таблицы. Форма предлагает это, когда тип источника умеет получать строки по ключу.

Первый запрос заказа 42 читает эту строку из источника и сохраняет её. Последующие запросы заказа 42 читают сохранённую строку, пока не истечёт её TTL. Заранее ничего не копируется.

#### Что должна объявить таблица {: #what-the-table-must-declare }

- **Первичный ключ.** Отметьте столбец `is_primary_key: true`. Provisa доверяет объявленному вами ключу и не ищет в источнике дубликатов.
- **`cache_ttl`** у таблицы или её источника. Глобальное значение по умолчанию не считается.
- **Источник, который умеет получать строки по ключу.** См. таблицу в разделе [Какие фильтры принимает каждый источник](#which-filters-each-source-accepts).

`row_materialize` нельзя сочетать с `materialize: true`. Таблица, нарушающая одно из этих правил, отклоняется при загрузке конфигурации и при сохранении таблицы.

#### Когда это применяется {: #when-it-applies }

Репликация на уровне строк предназначена для источника, который движок не может подключить. В разделе [Что меняет движок](engines.md#what-an-engine-changes) перечислено, что подключает каждый движок. Там, где движок может подключить источник, он читает таблицу напрямую и игнорирует `row_materialize`.

Запрос к одному источнику, который Provisa отправляет прямо драйверу этого источника, тоже читает его напрямую. Сохранённые строки обслуживают запросы, которые выполняет движок, например соединение с таблицей из другого источника.

#### Каждому запросу нужен фильтр {: #every-query-needs-a-filter }

Когда движок выполняет запрос, читающий таблицу, запрос должен сузить её одним из трёх способов:

- **По ключу.** `order_id = 42`, `order_id IN (42, 43)` или несколько таких равенств, соединённых через `OR`. Ключу из нескольких столбцов нужно значение для каждого столбца.
- **По соединению.** `FROM customers c JOIN orders o ON o.customer_id = c.id`. Provisa выясняет, какие значения `customer_id` нужны соединению, и получает эти заказы. Таблица с репликацией на уровне строк — та, что названа после `JOIN`, она присоединяется один раз, её условие `ON` — одно равенство между двумя столбцами, а её первичный ключ — один столбец. Такой таблице, названной после `FROM`, нужен собственный фильтр. `LIMIT` в таком соединении не уменьшает то, что запрашивается у источника. `RIGHT` или `FULL JOIN`, которому нужны все строки таблицы, отклоняется, пока вы не добавите фильтр по ней.
- **По другому столбцу.** `region = 'east' AND amount > 100`. Сравнение идёт с литералом или связанным параметром с помощью `=`, `<>`, `<`, `<=`, `>`, `>=`, `IN`, `BETWEEN`, `LIKE` или `IS NULL`, в сочетании с `AND`, `OR` и `NOT`.

Фильтр ставится в тот `SELECT`, который называет таблицу. Фильтр во внешнем или вложенном запросе не считается.

Запрос без фильтра отклоняется до выполнения, на каждом протоколе. HTTP возвращает статус 400 с кодом `data.row_level_filter_required`:

```text
Table 'orders' is replicated row by row because it is large, so it is not read whole: add a filter on its columns, or join it on its key to a relation that is filtered.
```

Фильтр всё же может соответствовать большей части таблицы. Тогда Provisa получает все эти строки, пакетами, в пределах лимита времени запроса.

Материализованное представление не может читать таблицу с репликацией на уровне строк, потому что в таблице есть только те строки, которые запрашивали.

#### Какие фильтры принимает каждый источник {: #which-filters-each-source-accepts }

| Источник | По ключу или соединению | По другому столбцу |
| --- | --- | --- |
| Базы данных и хранилища SQL, читаемые собственным драйвером, например MySQL, Oracle, SQL Server, Snowflake и BigQuery | Да | Да |
| PostgreSQL через PgBouncer | Да | Нет |
| Cassandra, Cosmos DB, Druid, Elasticsearch, Kafka, MongoDB, Neo4j, Pinot | Да | Нет |
| Redis | Да, хотя каждое получение просматривает все ключи таблицы | Нет |
| Delta Lake, Hive, Iceberg | Да | Нет |
| Файлы, SharePoint, Splunk, Salesforce, ServiceNow, Jira, CloudOps | Да | Нет |
| Удалённый GraphQL, удалённый gRPC, OpenAPI | По ключу, когда ключ — один столбец и у API есть операция, возвращающая строки по списку ключей | Нет |

Фильтр, который источник не может применить, отклоняется с кодом `data.row_level_filter_not_pushable`. Фильтруйте по ключу.

#### Актуальность {: #freshness }

У строки, полученной по ключу или по соединению на ключе, свой возраст. Запрос повторно использует сохранённую строку, пока она новее TTL читающего, то есть большего из `cache_ttl` таблицы и `role_ttl` роли. Более старая строка получается заново, и только она. Ключ, которого в источнике больше нет, удаляется из хранилища.

Соединение по любому другому столбцу работает по значениям. При `JOIN orders o ON o.customer_id = c.id` первый запрос, которому нужен клиент 5, получает все заказы клиента 5, и их возраст — возраст этого получения. Уже сохранённый заказ клиента 5, запрошенный по ключу, не заменяет остальные. Когда получение старше TTL, все заказы клиента 5 получаются заново и заменяются вместе. Заказ, который в источнике с тех пор перешёл к клиенту 6, остаётся в хранилище с новым значением, поэтому он не пропадает из заказов клиента 6.

Строки, полученные по другому фильтру, имеют общий возраст этого получения. Тот же фильтр с теми же значениями получает ответ из хранилища, пока не истечёт TTL; другой фильтр идёт к источнику, даже если выбирает часть тех же строк. Повторное получение фильтра заменяет все выбранные им строки за один шаг, поэтому читающий видит либо старый набор, либо новый.

У источника Kafka или таблицы с `change_signal: debezium` либо `change_signal: kafka` изменение сохранённой строки заставляет Provisa заново получить эту строку в фоне. Поэтому чтение по ключу и соединения на ключе продолжают использовать сохранённую строку и после истечения её TTL. Изменение строки, которую никто не запрашивал, игнорируется. Из-за этого соединения и фильтры по другим столбцам по-прежнему следуют TTL.

При любом другом сигнале изменений каждое чтение следует TTL. Это касается и `change_signal: native` в MongoDB, Cosmos DB и PostgreSQL: из этих потоков Provisa узнаёт, что таблица изменилась, но не какая строка.

### Hot-репликация {: #hot-replication }

Таблица, у которой `replicate` не задан или равен `N` больше 0, читается напрямую, пока не станет загруженной.

```yaml
replication:
  hot_threshold: 100       # statements per interval for a table left at Default
  hot_interval: 60         # seconds: the window the count is taken over, and how often it is judged
  hot_max_rows: 10000000   # a larger table is not replicated for being busy
```

| Настройка | Переменная окружения | По умолчанию |
| --- | --- | --- |
| `replication.hot_threshold` | `PROVISA_REPLICATION_HOT_THRESHOLD` | 100 |
| `replication.hot_interval` | `PROVISA_REPLICATION_HOT_INTERVAL` | 60 |
| `replication.hot_max_rows` | `PROVISA_REPLICATION_HOT_MAX_ROWS` | 10000000 |

Все три — настройки оператора: admin UI показывает их в разделе Hot Tables, а сохранённое значение применяется при следующей оценке.

Как считается таблица:

- Проверенный политиками запрос засчитывает каждую читаемую таблицу один раз, сколько бы раз он её ни читал.
- Запрос, обслуженный из кэша ответов, не засчитывается. Он не нагрузил источник.
- Запрос, отклонённый политиками доступа, не засчитывается.

Таблица повышается, когда её счётчик достигает её порога (её собственного `N`, иначе порога её источника, иначе `hot_threshold`), и понижается, когда счётчик опускается ниже половины порога. Повышение запрашивает построение реплики; до его завершения таблица читается напрямую, затем из реплики. Понижение сразу возвращает чтение к источнику.

Таблица не повышается, если в ней больше строк, чем `hot_max_rows`, если её сигнал изменений — `ttl` или `ttl_probe`, а ни у неё, ни у её источника не объявлен `cache_ttl`, или если её уже ведёт горячий уровень Redis. Сводка таблицы в admin UI указывает, какой из случаев имеет место.

Счётчики хранятся в Redis. При общем Redis (`cache.redis_url`) они охватывают все процессы развёртывания. При встроенном Redis они ведутся по процессам, поэтому повышение работает только когда запросы обслуживает один рабочий процесс; при нескольких рабочих процессах и без общего Redis ничего не повышается, о чём говорится в сводке.

## Аутентификация {: #authentication }

```yaml
auth:
  provider: simple           # none, firebase, keycloak, oauth, simple
  superuser:
    username: admin
    password: ${env:PROVISA_SUPERUSER_PASSWORD}
  simple:
    allow: true
    jwt_secret: ${env:PROVISA_JWT_SECRET}
    users:
      - username: admin
        password_hash: "$2b$12$..."
        roles: [admin]
  role_mapping:
    - claim: groups
      contains: data-analysts
      provisa_role: analyst
    default_role: analyst
```

### Типы провайдеров аутентификации {: #auth-provider-types }

| Провайдер | Сценарий использования | Проверка токена |
| ---------- | ---------- | ----------------- |
| `simple` | Локальная разработка/тестирование. Пользователи определены в YAML. | JWT, подписанный `PROVISA_JWT_SECRET` |
| `firebase` | Firebase Authentication (все методы). | `verify_id_token()` SDK `firebase-admin` |
| `keycloak` | Keycloak OIDC. Сопоставление тенанта и клиентских ролей. | Проверка JWT на основе JWKS |
| `oauth` | Обобщённый OIDC (Okta, Azure AD, Auth0, PingFederate). | JWKS с discovery URL |
| `basic` | Автономные развёртывания. Учётные записи хранятся в собственном хранилище Provisa. | Пароль bcrypt или SCRAM-SHA-256 на pgwire |

Учётные данные суперпользователя (блок `superuser`) работают с любым провайдером и всегда разрешаются в роль admin со всеми возможностями. Используется для первоначальной настройки до подключения внешней аутентификации.

### SCRAM-SHA-256 (`auth.scram`)

```yaml
auth:
  provider: basic
  scram: true
```

Заставляет pgwire объявлять SASL с `SCRAM-SHA-256`, чтобы пароль доказывался и никогда не передавался открытым текстом. Это работает только для провайдера `basic`, потому что ни один другой провайдер не хранит верификаторы RFC 5802, нужные SCRAM, а channel binding не предлагается.

Верификаторы нельзя получить из существующих хешей bcrypt. Верификатор записывается всякий раз, когда пароль проходит в открытом виде, поэтому первое SCRAM-соединение каждого пользователя следует за его следующей регистрацией, входом, сменой пароля или сбросом администратором. До этого момента соединения этого пользователя используют резервный обмен открытым текстом по TLS; протокол не раскрывает, кто уже перешёл на SCRAM.

### Ограничение частоты попыток входа (`auth.login_throttle`) {: #login-throttling-authlogin_throttle }

```yaml
auth:
  login_throttle:
    max_attempts: 5      # failures within the window before lockout
    window_seconds: 300  # how far back failures are counted
    lockout_seconds: 900 # how long a locked-out subject is refused
```

Включено по умолчанию с указанными значениями; блок только настраивает их. Счётчик находится на уровне проверки учётных данных, поэтому неудачи через HTTP, pgwire и Bolt накапливаются для одного и того же субъекта, и блокировка действует на всех поверхностях. Она действует в рамках процесса: несколько воркеров API каждый допускают до `max_attempts`.

### Персональные токены доступа {: #personal-access-tokens }

PAT не нужен блок конфигурации. Они принимаются всегда, а их хранилище создаётся вместе с остальной схемой плоскости управления. Настраивается срок действия, который пользователь может запросить при выпуске: от 1 до 366 дней или без срока, для токена, который не истекает. См. [Модель безопасности](security.md#personal-access-tokens).

### Взаимный TLS (Mutual TLS) {: #mutual-tls }

Проверка клиентских сертификатов настраивается переменными окружения, рядом с настройками TLS-сертификата, которые она расширяет, и в `provisa.yaml` ей места нет.

| Переменная | По умолчанию | Значение |
| ---------- | --------- | --------- |
| `PROVISA_MTLS_CLIENT_CA` | не задано | Пакет PEM с CA, которым разрешено подписывать клиентские сертификаты. Установка этой переменной включает проверку клиентских сертификатов |
| `PROVISA_MTLS_MODE` | `required`, как только задан CA | `required` или `optional` |
| `PROVISA_MTLS_BIND_PRINCIPAL` | `false` | Требовать, чтобы общее имя (common name) сертификата совпадало с именем пользователя, от имени которого аутентифицируется соединение |

Каждая принимает переопределение для отдельного протокола, названное так же, как настройки TLS. Режим без CA или режим, отличный от `required` и `optional`, останавливает запуск, поэтому сервер никогда не обслуживает соединения, которые оператор считает проверенными, хотя они таковыми не являются.

### Адресация организации через TLS {: #addressing-an-org-over-tls }

Настраивать ничего не нужно. В развёртывании с несколькими организациями pgwire и Bolt читают организацию из имени хоста, к которому обратился клиент, переданного в TLS ClientHello, точно так же, как HTTP читает его из заголовка `Host`. Клиент, подключающийся к `acme.provisa.dev`, запрашивает организацию `acme`; запрос отклоняется, если аутентифицированный субъект не является её участником. Подключение по IP-адресу не запрашивает организацию, что соответствует любому соединению в развёртывании с одной организацией.

### Полный пример конфигурации аутентификации (закомментировано) {: #full-auth-config-example-commented-out }

```yaml
# auth:
#   provider: firebase
#
#   superuser:
#     username: admin
#     password: ${env:PROVISA_SUPERUSER_PASSWORD}
#
#   firebase:
#     project_id: ${env:FIREBASE_PROJECT_ID}
#     service_account_key: ${env:FIREBASE_SERVICE_ACCOUNT}
#
#   # keycloak:
#   #   server_url: https://keycloak.example.com
#   #   # kc-tenant: set to your Keycloak tenant name (e.g. provisa)
#   #   client_id: provisa-app
#   #   client_secret: ${env:KEYCLOAK_CLIENT_SECRET}
#
#   # oauth:
#   #   discovery_url: https://login.example.com/.well-known/openid-configuration
#   #   client_id: provisa
#   #   client_secret: ${env:OAUTH_CLIENT_SECRET}
#   #   role_claim: groups
#   #   audience: provisa-api
#
#   role_mapping:
#     - claim: custom_claims.role
#       value: admin
#       provisa_role: admin
#     - claim: groups
#       contains: data-analysts
#       provisa_role: analyst
#     default_role: analyst
```

## Мутации Upsert {: #upsert-mutations }

Для таблиц с первичным ключом Provisa генерирует поля мутаций `upsert_<table>`. Они компилируются в upsert на целевом диалекте: `INSERT ... ON CONFLICT (pk) DO UPDATE SET ...` в PostgreSQL, `ON DUPLICATE KEY UPDATE` в MySQL.

```graphql
mutation {
  upsert_orders(objects: [{id: 1, amount: 150.00, region: "us"}]) {
    affected_rows
  }
}
```

Столбцы конфликта выводятся из метаданных первичного ключа. Применяются все правила видимости столбцов и разрешений на запись.

## Distinct On

Аргумент `distinct_on` выбирает первую строку для каждого отдельного значения указанных столбцов. Доступен для корневых полей запроса.

```graphql
{
  orders(distinct_on: [region], order_by: [{region: asc, created_at: desc}]) {
    region
    amount
    created_at
  }
}
```

Компилируется в `SELECT DISTINCT ON (region) ...` в PostgreSQL. Для диалекта без `DISTINCT ON` Provisa записывает тот же результат оконной функцией, полифиллом поведения PostgreSQL. [Страницы полифиллов](conformance/polyfill/index.md) перечисляют полифиллы каждого движка.

## Пресеты ограничений на запись {: #write-restriction-presets }

Разрешение на запись само задаёт колонки при вставке и обновлении. Пресеты объявляются в списке `presets` разрешения, для каждой роли и операции.

```yaml
tables:
  - source_id: sales-pg
    domain_id: sales-analytics
    schema: public
    table: orders
    columns:
      - {name: amount, visible_to: [analyst]}
      - {name: created_by, visible_to: [analyst]}
      - {name: created_at, visible_to: [analyst]}
      - {name: source_system, visible_to: [analyst]}
    write_grants:
      - role: analyst
        operation: insert
        columns: [amount]
        presets:
          - {column: created_by, source: session, name: user_id}   # from the request's session
          - {column: created_at, source: now}                      # time of the write
          - {column: source_system, source: literal, value: provisa}
```

| Источник | Поведение |
| -------- | ---------- |
| `session` | Подставляет значение указанной переменной сеанса (`name`) запроса |
| `now` | Подставляет момент записи |
| `literal` | Подставляет константу (`value`) |

Пресеты добавляются к инструкции при компиляции, до генерации SQL. Инструкция не может передать колонку с пресетом, и колонки с пресетом нет во входном типе мутации.

## Наследуемые роли {: #inherited-roles }

Права и списки ролей наследуются по-разному.

| | Дочерняя роль получает |
|---|---|
| **Права** (возможности, домены, регионы) | То, что дано дочерней роли, суженное до того, чем обладают её родительские роли |
| **Списки ролей** (ограничения колонок и роли, которые называют метрика, функция или вебхук) | Каждый список, называющий родительскую роль, допускает и дочернюю, наряду со списками, которые называют дочернюю |

Роль называет роли, от которых наследуется, в `parents`, по порядку. Роль обладает тем, что ей дано, суженным до объединения того, чем обладают её родительские роли. Роль без родителей обладает ровно тем, что ей дано. Сужение родительской роли доходит до каждого потомка и внука под ней. `"*"` означает каждый домен данных: родительская роль с `"*"` принимает любой домен, который называет дочерняя, а дочерняя роль с `"*"` достигает того, что достигают её родительские роли. Родительская роль, называющая домен, обладает и доменами под ним в дереве доменов.

Дочерняя роль читает только те строки, которые могли читать её родительские роли. Предикат строк дочерней роли — это её собственное правило И ИЛИ правил каждого родителя. Родительская роль без правила строк допускает каждую строку. Когда у дочерней роли нет собственного правила строк, она читает по объединённым правилам своих родительских ролей. Результат — один простой предикат на роль, право и таблицу.

Provisa поставляется со стандартными ролями (`viewer`, `analyst`, `data_writer`, `developer`, `modeler`, `data_product_owner`, `data_steward`, `security_admin`, `dq_steward`, `source_admin`, `member_admin`, `org_operator`, `org_admin`, `platform_admin` и `sandbox` для посетителей Try it Out). [Модель доступа](access-model.md#capabilities) перечисляет, что добавляет каждая из них. Они принадлежат Provisa и не могут быть изменены или объявлены в файле конфигурации; расширяйте одну из них собственной ролью, называющей её в `parents`.

```yaml
roles:
  - id: sales_analyst
    description: Queries the sales analytics domain.
    parents: [analyst]
    capabilities: [usage, query_development, glossary_read, data_product_read]
    domain_access: [sales-analytics]
  - id: junior_analyst
    description: A new analyst, who reads the data and does not develop queries.
    parents: [sales_analyst]        # holds usage and glossary_read, and reads the columns restricted to sales_analyst
    capabilities: [usage, glossary_read]
    domain_access: [sales-analytics]
  - id: auditor
    description: Reads the sales analytics domain's records for audit.
    capabilities: []
    domain_access: [sales-analytics]
    parents: [viewer]
  - id: audit_lead
    description: Leads audits; holds both roles' capabilities and reads what each reads.
    capabilities: []
    domain_access: [sales-analytics]
    parents: [junior_analyst, auditor]
```

Каждый родитель должен быть существующей ролью, названной один раз, не самой ролью, и не может замыкать цикл; каждое из этих условий отклоняется при сохранении.

## Запланированные триггеры {: #scheduled-triggers }

Триггеры на основе cron, вызывающие URL вебхука по расписанию. Использует APScheduler.

```yaml
scheduled_triggers:
  - name: daily-report
    cron: "0 8 * * *"           # 8:00 AM daily
    webhook_url: https://hooks.example.com/daily-report
    enabled: true
  - name: hourly-sync
    cron: "0 * * * *"           # every hour
    webhook_url: https://hooks.example.com/sync
    enabled: false
```

Запланированные задачи управляются через панель администрирования (переключатель включения/выключения) или административную мутацию `toggle_scheduled_task`.

Триггер может срабатывать по зарегистрированной таблице вместо расписания: `on: {table, event}` называет таблицу в виде `source_id.schema.table` и событие, `change`, `error` или `quarantine`. Триггер `command` запускает зарегистрированную команду от своей роли `role`, через собственную управляемую диспетчеризацию команды, и передаёт ей в аргументах то, что его вызвало. Изменение передаёт `table` и, где сигнал изменений его несёт (Kafka, Debezium), загруженный пакет как `changes`. Событие `error` или `quarantine` передаёт `table`, `event`, `reason` и `error`. Триггер, команда которого объявляет аргумент, не передаваемый триггером, отклоняется при сохранении. Изменение срабатывает один раз на каждую серию, о которой сообщает сигнал изменений, или когда поступает запись, сделанная через Provisa; таблица, обслуживаемая из реплики, срабатывает, когда сборка загружает строки, отличающиеся от прошлых. Собственная запись команды — это изменение, поэтому триггеры выстраиваются в цепочку. Каждый запуск записывается со временем, результатом (`succeeded`, `refused` или `failed`), ошибкой и тем, что его вызвало, и административный запрос `scheduledTasks` его показывает. Срабатывают только триггеры prod, и в исходной базе данных ничего не устанавливается.

```yaml
scheduled_triggers:
  - id: bronze_to_silver
    on: {table: bronze_pg.public.bronze, event: change}
    command: promote_to_silver
    role: loader
  - id: alert_on_quarantine
    on: {table: bronze_pg.public.bronze, event: quarantine}
    command: notify_steward      # declares arguments table, reason
    role: loader
```

## Формат OrderBy {: #orderby-format }

OrderBy использует формат `{column: direction}` с перечислением направления из 6 значений:

```graphql
{
  orders(order_by: [{created_at: desc_nulls_last}, {amount: asc}]) {
    id
    created_at
    amount
  }
}
```

| Направление | SQL |
| ----------- | ----- |
| `asc` | `ASC` |
| `desc` | `DESC` |
| `asc_nulls_first` | `ASC NULLS FIRST` |
| `asc_nulls_last` | `ASC NULLS LAST` |
| `desc_nulls_first` | `DESC NULLS FIRST` |
| `desc_nulls_last` | `DESC NULLS LAST` |

Сортировка по связям поддерживается через вложенные объекты:

```graphql
{
  orders(order_by: [{customer: {name: asc}}]) {
    id
    customer { name }
  }
}
```

## Наблюдаемость {: #observability }

```yaml
observability:
  endpoint: "http://localhost:4319"   # OTLP collector; env OTEL_EXPORTER_OTLP_ENDPOINT overrides
  service_name: provisa               # env OTEL_SERVICE_NAME overrides
  sample_rate: 1.0                    # 0.0–1.0; TraceIdRatioBased sampler
  log_level: WARNING                  # env OTEL_LOG_LEVEL overrides
  compact_batch_size: 1000
  telemetry_filter:
    redact_sql_literals: false        # strip literal values from db.statement before export
    redact_attributes: []             # attribute keys dropped entirely before export
  # support_endpoint: ""              # env PROVISA_SUPPORT_OTLP_ENDPOINT; off by default
  support_telemetry_filter:
    redact_sql_literals: true         # default on — strip literals before sending to support
    redact_attributes: []             # additional keys dropped before sending to support
```

### Фильтры телеметрии {: #telemetry-filters }

Provisa ведёт два независимых пути экспорта OTLP: ваш внутренний collector и необязательный endpoint поддержки Provisa. У каждого пути свой фильтр. Фильтры срабатывают до того, как спаны покинут процесс, а исходные объекты спанов никогда не изменяются.

**`telemetry_filter`** — управляет тем, что попадает в ваш внутренний коллектор.

| Ключ | Тип | По умолчанию | Описание |
| ----- | ------ | --------- | ------------- |
| `redact_sql_literals` | bool | `false` | Заменяет строковые и числовые литералы в `db.statement` на `?` |
| `redact_attributes` | list[str] | `[]` | Ключи атрибутов, полностью удаляемые из каждого спана |

**`support_telemetry_filter`** — управляет тем, что попадает на эндпоинт поддержки Provisa. Удаление SQL-литералов по умолчанию включено (`true`) на этом пути, поскольку данные запросов принадлежат вам.

| Ключ | Тип | По умолчанию | Описание |
| ----- | ------ | --------- | ------------- |
| `redact_sql_literals` | bool | `true` | Заменяет строковые и числовые литералы в `db.statement` на `?` |
| `redact_attributes` | list[str] | `[]` | Ключи атрибутов, полностью удаляемые из каждого спана |

Пример редактирования `db.statement`. При `redact_sql_literals: true` этот атрибут спана:

```yaml
db.statement: SELECT * FROM orders WHERE region = 'us-west' AND amount > 500
```

становится:

```yaml
db.statement: SELECT * FROM orders WHERE region = ? AND amount > ?
```

### Эндпоинт поддержки {: #support-endpoint }

`support_endpoint` (или переменная окружения `PROVISA_SUPPORT_OTLP_ENDPOINT`) пересылает телеметрию в поддержку Provisa для диагностики. Если он не задан, по этому пути никакие данные не покидают вашу инфраструктуру. Фильтр поддержки работает независимо от внутреннего, поэтому можно скрыть SQL-литералы в обоих экспортах и всё равно передавать поддержке тайминги спанов и данные об ошибках.

### Определение протокола эндпоинта {: #endpoint-protocol-detection }

Provisa выбирает OTLP/HTTP или OTLP/gRPC на основе схемы URL эндпоинта. URL, начинающиеся с `http://` или `https://`, используют OTLP/HTTP, с автоматическим добавлением `/v1/traces`, `/v1/metrics` и `/v1/logs`. Любая другая схема использует OTLP/gRPC с `insecure=True`.

### Отправка телеметрии вашему провайдеру {: #sending-telemetry-to-your-own-provider }

Вы можете отправлять телеметрию Provisa в Datadog, Honeycomb, Grafana Cloud или любому другому провайдеру с поддержкой OTLP и сохранить собственные таблицы трассировок Provisa. Какая настройка работает, зависит от того, как ваш движок федерации получает строки трассировок.

Каждый спан также попадает в буфер внутри процесса, не зависящий ни от какого экспортёра. Список последних трассировок в Admin > Observability читает этот буфер, поэтому он работает при любом `endpoint` или при его отсутствии.

Таблица ops `traces` — это запись, к которой отчёт `queries` присоединяется по `trace_id` ради времён этапов, маршрута, движка и результата кэша. Её заполняют два пути:

- **Движки с каталогом `otel` (Trino).** Строки приходят только через сборщик OpenTelemetry Provisa. Его экспортёр `otlphttp/parquet` пишет Parquet, а задание уплотнения загружает его в Iceberg. Оставьте `observability.endpoint` на этом сборщике и добавьте своего провайдера как ещё один экспортёр в конвейеры сборщика. Если направить `endpoint` прямо на провайдера, сборщик никогда не увидит спаны. Таблица `traces` перестанет заполняться, а отчёт `queries` потеряет присоединение трассировок.
- **Нативные движки (DuckDB).** Provisa сама пишет строки `traces`, каким бы ни был `endpoint`. Вы можете направить `endpoint` на своего провайдера. Если вместо этого вы запускаете приёмник `otlp2sql` (см. [Развёртывание](deployment.md#telemetry-backend-otlp2sql)), `endpoint` должен оставаться на этом приёмнике.

Чтобы добавить провайдера в сборщик, определите ещё один экспортёр в `observability/otel-collector-config.yaml` и перечислите его в конвейере `traces` рядом с `otlphttp/parquet`:

```yaml
exporters:
  otlphttp/provider:
    endpoint: https://YOUR_PROVIDER_OTLP_ENDPOINT
    headers:
      # The header name and value format are your provider's.
      Authorization: ${env:YOUR_PROVIDER_API_KEY}

service:
  pipelines:
    traces:
      receivers: [otlp]
      processors: [filter/parquet_traces, batch]
      exporters: [otlphttp/parquet, otlphttp/provider, debug]
```

Задайте `YOUR_PROVIDER_API_KEY` в окружении сборщика и перезапустите сборщик. Конвейер `traces` запускает процессор `filter/parquet_traces`, поэтому ваш провайдер получает те же спаны, что и таблица `traces`: собственные спаны Provisa, без спанов инструкций базы данных хранилища модели. Чтобы отправлять всё, что принимает сборщик, добавьте второй конвейер, например `traces/provider`, с приёмником `otlp`, процессором `batch` и только экспортёром провайдера.

Admin > Observability предупреждает, когда эндпоинт задан, а таблица `traces` не получала строк десять минут. Если Provisa простаивала, это ожидаемо. В остальных случаях проверьте, что эндпоинт указывает на сборщик Provisa.

## Движок федерации {: #federation-engine }

Настраивать движок федерации необязательно. По умолчанию используется `duckdb`: без настройки, внутри процесса, без внешних сервисов. Выберите другой движок, когда нужен масштаб MPP или хочется использовать уже имеющееся хранилище.

Приоритет: переменная окружения `PROVISA_ENGINE` → сохранённое поле конфигурации `federation_engine` в панели администрирования → `duckdb`. Изменения вступают в силу при перезапуске сервиса.

### Обзор движков {: #engine-overview }

| Ключ движка | Название | Диалект | MPP | Механизм внешней связи | Аутентификация |
| ----------- | ------- | --------- | ----- | ------------------------ | ------ |
| `trino` | Provisa Federation Engine | Trino SQL | Да | Каталоги Trino (широкий набор коннекторов) | Учётные данные JDBC |
| `trino-byo` | Trino | Trino SQL | Да | Так же, как `trino`; неуправляемый координатор | Учётные данные JDBC |
| `pg` | PostgreSQL | PostgreSQL | Нет | FDW / pg_duckdb | Учётные данные PostgreSQL |
| `duckdb` | DuckDB | DuckDB | Нет | Нативный ATTACH расширения | Нет (в процессе) |
| `clickhouse` | ClickHouse (встроенный) | ClickHouse | Да | Табличные движки S3 / IcebergS3 / DeltaLake | chdb (в процессе, без аутентификации) |
| `clickhouse-server` | ClickHouse (сервер / облако) | ClickHouse | Да | Табличные движки S3 / IcebergS3 / DeltaLake | Учётные данные ClickHouse |
| `snowflake` | Snowflake | Snowflake | Да | Внешний stage + внешняя таблица | `PROVISA_ENGINE_URL` |
| `databricks` | Databricks | Databricks SQL | Да | Внешние таблицы Unity Catalog через REST | `PROVISA_ENGINE_URL` (bearer-токен + `http_path`) |
| `bigquery` | BigQuery | BigQuery | Да | Внешние таблицы BigQuery / BigLake | `GOOGLE_APPLICATION_CREDENTIALS` |
| `fabric` | Microsoft Fabric | T-SQL | Да | OneLake shortcuts → OPENROWSET | Azure AD (`az login` или управляемое удостоверение) |
| `synapse` | Azure Synapse | T-SQL | Да | ADLS OPENROWSET / внешние таблицы | Azure AD |
| `mysql` | MySQL | По диалекту | Нет | Нет (только приземление данных) | Учётные данные по диалекту |
| `mariadb` | MariaDB | По диалекту | Нет | Нет (только приземление данных) | Учётные данные по диалекту |
| `oracle` | Oracle Database | По диалекту | Нет | Нет (только приземление данных) | Учётные данные по диалекту |
| `mssql` | Microsoft SQL Server | По диалекту | Нет | Нет (только приземление данных) | Учётные данные по диалекту |
| `db2` | IBM Db2 | По диалекту | Нет | Нет (только приземление данных) | Учётные данные по диалекту |
| `redshift` | Amazon Redshift | По диалекту | Нет | Нет (только приземление данных) | Учётные данные по диалекту |
| `greenplum` | Greenplum | По диалекту | Нет | Нет (только приземление данных) | Учётные данные по диалекту |
| `cockroachdb` | CockroachDB | По диалекту | Нет | Нет (только приземление данных) | Учётные данные по диалекту |
| `yugabytedb` | YugabyteDB | По диалекту | Нет | Нет (только приземление данных) | Учётные данные по диалекту |
| `opengauss` | openGauss | По диалекту | Нет | Нет (только приземление данных) | Учётные данные по диалекту |
| `tidb` | TiDB | По диалекту | Нет | Нет (только приземление данных) | Учётные данные по диалекту |
| `singlestore` | SingleStore | По диалекту | Нет | Нет (только приземление данных) | Учётные данные по диалекту |
| `vertica` | Vertica | По диалекту | Нет | Нет (только приземление данных) | Учётные данные по диалекту |
| `exasol` | Exasol | По диалекту | Нет | Нет (только приземление данных) | Учётные данные по диалекту |
| `saphana` | SAP HANA | По диалекту | Нет | Нет (только приземление данных) | Учётные данные по диалекту |
| `monetdb` | MonetDB | По диалекту | Нет | Нет (только приземление данных) | Учётные данные по диалекту |
| `firebird` | Firebird | По диалекту | Нет | Нет (только приземление данных) | Учётные данные по диалекту |
| `sqlalchemy` | Другая реляционная база данных (по URL подключения) | По диалекту | Нет | Нет (только приземление данных) | Учётные данные по диалекту |

### Справочник по движкам {: #engine-reference }

#### trino / trino-byo

`trino` — управляемый координатор Provisa; `trino-byo` подключается к вашему собственному кластеру Trino. Оба используют Trino SQL и обладают самым широким охватом типов источников.

```bash
PROVISA_ENGINE=trino
TRINO_HOST=trino.internal
TRINO_PORT=8080
```

Хранилище материализации по умолчанию — `TENANT_DATABASE_URL` (PostgreSQL).

#### pg

Выполняет федерацию через расширения postgres_fdw (SQL/MED) и pg_duckdb. Однонодовый режим; без MPP. Лучше всего подходит, если ваши данные уже находятся в PostgreSQL и вы хотите соединять несколько удалённых источников.

```bash
PROVISA_ENGINE=pg
# Connection uses the standard PG_* env vars
```

Хранилище материализации по умолчанию — `TENANT_DATABASE_URL`.

#### duckdb

В процессе; без внешнего сервиса. Движок по умолчанию. `PROVISA_DATA_DIR` определяет, где находится встроенное хранилище (по умолчанию `~/.provisa`).

```bash
PROVISA_ENGINE=duckdb   # or omit — this is the default
```

Хранилище материализации по умолчанию: `~/.provisa/materialize.duckdb`. Это единственный движок, у которого хранилище по умолчанию не PostgreSQL.

#### clickhouse (встроенный) / clickhouse-server {: #clickhouse-embedded-clickhouse-server }

`clickhouse` использует chdb (в процессе). `clickhouse-server` подключается к внешнему экземпляру ClickHouse или ClickHouse Cloud. Оба читают Delta Lake, Iceberg и Hudi напрямую через нативные табличные движки ClickHouse.

```bash
# External server
PROVISA_ENGINE=clickhouse-server
PROVISA_ENGINE_URL="clickhouse://user:pass@host:8123/db"
```

Хранилище материализации по умолчанию — `TENANT_DATABASE_URL`.

#### snowflake

Движок как хранилище данных: Snowflake выполняет запросы; Provisa передаёт данные источников через внешние stage.

```bash
PROVISA_ENGINE=snowflake
PROVISA_ENGINE_URL="snowflake://user:pass@account/db/schema?warehouse=WH"
```

Хранилище материализации по умолчанию — `TENANT_DATABASE_URL`.

#### databricks

Внешние таблицы Unity Catalog соединяют источники, управляемые Provisa, с Databricks SQL.

```bash
PROVISA_ENGINE=databricks
PROVISA_ENGINE_URL="databricks://token:TOKEN@my-workspace.azuredatabricks.net?http_path=/sql/1.0/warehouses/xxxx"
```

Хранилище материализации по умолчанию — `TENANT_DATABASE_URL`.

#### bigquery

Внешние таблицы BigQuery и BigLake. Проект берётся из URL или `GOOGLE_CLOUD_PROJECT`; аутентификация через ключ сервисного аккаунта.

```bash
PROVISA_ENGINE=bigquery
PROVISA_ENGINE_URL="bigquery://my-project?location=US"
# GOOGLE_APPLICATION_CREDENTIALS=/path/to/key.json
```

Хранилище материализации по умолчанию — `TENANT_DATABASE_URL`.

#### fabric / synapse

Оба используют T-SQL поверх TDS с аутентификацией Azure AD (`az login` или управляемое удостоверение). Опустите `PROVISA_ENGINE_URL`, чтобы читать данные подключения из переменных окружения.

```bash
PROVISA_ENGINE=fabric
# FABRIC_SQL_SERVER=...   FABRIC_DATABASE=...
# or: PROVISA_ENGINE_URL set explicitly

PROVISA_ENGINE=synapse
# SYNAPSE_SQL_SERVER=...  SYNAPSE_DATABASE=...
```

Хранилище материализации по умолчанию — `TENANT_DATABASE_URL`.

#### Реляционные движки (mysql, mariadb, oracle, mssql, db2, redshift, greenplum, cockroachdb, yugabytedb, opengauss, tidb, singlestore, vertica, exasol, saphana, monetdb, firebird) и `sqlalchemy` {: #relational-database-engines-mysql-mariadb-oracle-mssql-db2-redshift-greenplum-cockroachdb-yugabytedb-opengauss-tidb-singlestore-vertica-exasol-saphana-monetdb-firebird-and-sqlalchemy }

Один ключ на каждую реляционную базу данных, доступную по сети, все работают на одной и той же среде выполнения "только приземление" (без федерации к внешним источникам): каждый источник приземляется в хранилище и запрашивается там же. Ключ выбирает базу данных; `PROVISA_ENGINE_URL` несёт DSN в формате, который принимает её диалект. `sqlalchemy` — универсальный вариант для базы данных без собственного ключа. Встроенные в файл хранилища (SQLite, Access) не предлагаются, потому что сервер должен быть доступен по сети.

```bash
PROVISA_ENGINE=mysql
PROVISA_ENGINE_URL="mysql+pymysql://user:pass@host:3306/db"
```

Некоторым из этих баз данных нужны диалект SQLAlchemy и драйвер, которые базовая установка не содержит. Каждый поставляется как pip extra с именем ключа движка, а `all-drivers` устанавливает все:

| Ключ движка | Установка | Пример `PROVISA_ENGINE_URL` |
| --- | --- | --- |
| `cockroachdb` | `pip install 'provisa[cockroachdb]'` | `cockroachdb://user:pass@host:26257/db` |
| `db2` | `pip install 'provisa[db2]'` | `db2+ibm_db://user:pass@host:50000/db` |
| `exasol` | `pip install 'provisa[exasol]'` | `exa+websocket://user:pass@host:8563/schema` |
| `firebird` | `pip install 'provisa[firebird]'` | `firebird+firebird://user:pass@host:3050/path/to/db.fdb` |
| `monetdb` | `pip install 'provisa[monetdb]'` | `monetdb://user:pass@host:50000/db` |
| `opengauss` | `pip install 'provisa[opengauss]'` | `opengauss://user:pass@host:5432/db` |
| `saphana` | `pip install 'provisa[saphana]'` | `hana+hdbcli://user:pass@host:39015/db` |
| `vertica` | `pip install 'provisa[vertica]'` | `vertica+vertica_python://user:pass@host:5433/db` |

Firebird также требует клиентскую библиотеку Firebird на хосте. Если extra для выбранного ключа отсутствует, сборка движка завершается ошибкой, называющей команду для запуска, например `the 'vertica' federation engine needs the 'vertica' extra (module 'sqla_vertica_python' is not installed): pip install 'provisa[vertica]'`. Список движков федерации в интерфейсе администратора показывает этот ключ как недоступный с той же подсказкой.

Хранилище материализации по умолчанию — `TENANT_DATABASE_URL`.

### Хранилище материализации {: #materialization-store }

Когда источник не может подключиться напрямую (нет коннектора ATTACH для выбранного движка), он приземляется в хранилище материализации движка. Порядок разрешения: явный `PROVISA_MATERIALIZE_URL` → объявленное значение по умолчанию движка → явная ошибка (без незаметного резервного варианта).

Хранилище движка `pg` — это база данных, в которой он работает. Остальные движки объявляют собственное значение по умолчанию, чаще всего `TENANT_DATABASE_URL` (PostgreSQL). Переопределить можно для любого движка, кроме `pg`, через `PROVISA_MATERIALIZE_URL`. На `pg` хранилище, называющее любую другую базу данных, останавливает сервер при запуске.

Хранилище определяет, что индексы реплики дают соединениям: хранилище PostgreSQL индексирует реплики, и движок, выполняющий в нём SQL, читает эти индексы, тогда как DuckDB соединяет реплики своего встроенного файла поверх копии, создаваемой на каждый запрос. См. [Replicas](replicas.md#use-a-relational-database-as-the-replica-store-where-the-engine-runs-sql-in-it).

### Подсказки федерации для отдельных источников {: #per-source-federation-hints }

Расширенные параметры подключения, которые не помещаются в стандартные поля host/port/user/password, задаются в `federation_hints` источника. Ключи подсказок для конкретных типов см. в справочнике по типам источников выше. Сводный пример:

```yaml
sources:
  - id: my-databricks
    type: databricks
    host: my-workspace.azuredatabricks.net
    password: ${env:DATABRICKS_TOKEN}
    federation_hints:
      http_path: /sql/1.0/warehouses/xxxx   # required for Databricks sources

  - id: my-snowflake
    type: snowflake
    host: org.snowflakecomputing.com
    username: svc_provisa
    password: ${env:SNOWFLAKE_PASSWORD}
    federation_hints:
      account: myorg-myaccount
      warehouse: COMPUTE_WH

  - id: my-clickhouse
    type: clickhouse
    host: ch.example.com
    port: 8123
    password: ${env:CLICKHOUSE_PASSWORD}
    federation_hints:
      secure: "true"           # enable TLS on the HTTP interface

  - id: r2-parquet
    type: parquet
    path: s3://my-bucket/data/events.parquet
    federation_hints:
      access_key_id: ${env:R2_ACCESS_KEY}
      secret_access_key: ${env:R2_SECRET}
      account_id: ${env:R2_ACCOUNT_ID}   # Cloudflare R2 account (S3-compatible)
```

Для источников Google Cloud задайте `GOOGLE_APPLICATION_CREDENTIALS` как путь к файлу ключа сервисного аккаунта. Для Fabric и Synapse входите через `az login` (разработка) или управляемое удостоверение (продакшен); движок читает учётные данные через `DefaultAzureCredential` из `azure-identity`.

## Переменные окружения {: #environment-variables }

| Переменная | По умолчанию | Описание |
| ---------- | --------- | ------------- |
| `PROVISA_CONFIG` | `config/provisa.yaml` | Путь к файлу конфигурации |
| `TENANT_DATABASE_URL` | `postgresql+psycopg://provisa:provisa@localhost:5432/provisa` | URI хранилища плоскости управления (SQLAlchemy async); принимает `sqlite+pysqlite://…` / `duckdb://…` для встроенного desktop-хранилища |
| `PLATFORM_DATABASE_URL` | — | URI реестра платформы (каталог тенантов, реестр движков); обязателен при запуске, без резервного варианта |
| `PROVISA_REDIS_HEADROOM_PERCENT` | `10` | Доля `maxmemory` Redis в процентах, которую записи в кеш оставляют свободной; задаёт `cache.redis_headroom_percent`, когда значение не сохранено |
| `PROVISA_REDIS_EMBEDDED` | — | `1`/`true` использует встроенный fakeredis вместо сервера Redis — без Docker |
| `PG_HOST` | `localhost` | Хост PostgreSQL |
| `PG_PORT` | `5432` | Порт PostgreSQL |
| `PG_DATABASE` | `provisa` | База данных PostgreSQL |
| `PG_USER` | `provisa` | Пользователь PostgreSQL |
| `PG_PASSWORD` | `provisa` | Пароль PostgreSQL |
| `PROVISA_ENGINE` | `duckdb` | Ключ движка федерации |
| `PROVISA_ENGINE_URL` | — | URL подключения для движков, управляемых через URL (Snowflake, Databricks, ClickHouse Server, BigQuery, SQLAlchemy) |
| `PROVISA_MATERIALIZE_URL` | — | Переопределяет DSN хранилища материализации (по умолчанию — объявленное значение движка) |
| `PROVISA_DATA_DIR` | `~/.provisa` | Каталог данных для встроенного хранилища DuckDB |
| `TRINO_HOST` | `localhost` | Хост координатора Trino |
| `TRINO_PORT` | `8080` | HTTP-порт координатора Trino |
| `PROVISA_ENGINE_FILES_GID` | `1000` | Группа, от которой Trino читает свои секретные файлы (настройки SASL источника Kafka, клиентский ключ хоста кода), когда Provisa работает не от root и не от пользователя Trino, как нативное приложение рядом с контейнером Trino. Пользователь Provisa должен входить в неё, иначе файл отклоняется. |
| `PROVISA_PG_ENGINE_FILES_GID` | `999` | То же для сервера движка Postgres, читающего клиентский ключ хоста кода |
| `GOOGLE_APPLICATION_CREDENTIALS` | — | Путь к JSON-ключу сервисного аккаунта GCP (движок/источник BigQuery) |
| `GOOGLE_CLOUD_PROJECT` | — | Проект GCP по умолчанию (BigQuery; переопределяется URL) |
| `FABRIC_SQL_SERVER` | — | SQL-эндпоинт Fabric Warehouse (альтернатива `PROVISA_ENGINE_URL`) |
| `FABRIC_DATABASE` | — | Имя базы данных Fabric Warehouse |
| `SYNAPSE_SQL_SERVER` | — | Serverless SQL-эндпоинт Synapse |
| `SYNAPSE_DATABASE` | — | Имя базы данных Synapse |
| `REDIS_URL` | — | URL подключения к Redis |
| `PROVISA_SAMPLE_SIZE` | `10000` | Ограничение выборки по умолчанию |
| `PROVISA_DEFAULT_ROW_LIMIT` | `100` | Ограничение количества строк, когда запрос не задаёт явный `LIMIT` |
| `PROVISA_RETRY_BUDGET_SECS` | `30` | Бюджет повторных попыток чтения уровня 1 в секундах; экспоненциальная задержка с полным джиттером |
| `ZAYCHIK_PORT` | `8480` | Порт прокси Zaychik Flight SQL |
| `FLIGHT_PORT` | `8815` | Порт сервера Provisa Arrow Flight |
| `GRPC_PORT` | `50051` | Порт сервера Provisa Protobuf gRPC |
| `PROVISA_REDIRECT_ENABLED` | `false` | Включает серверное перенаправление по порогу |
| `PROVISA_REDIRECT_THRESHOLD` | `100000` | Пороговое значение количества строк по умолчанию |
| `PROVISA_EXACT_DECIMALS` | `false` | Записывать десятичное число в JSON строкой его точных цифр; если не задано или `false` — числом. Задаёт `responses.exact_decimals`, когда значение не сохранено. См. [Настройки времени выполнения](admin.md#runtime-settings) |
| `PROVISA_REDIRECT_FORMAT` | `parquet` | Формат перенаправления по умолчанию |
| `PROVISA_REDIRECT_BUCKET` | `provisa-results` | Bucket S3 для перенаправленных результатов |
| `PROVISA_REDIRECT_ENDPOINT` | — | URL S3-совместимого эндпоинта |
| `PROVISA_REDIRECT_ACCESS_KEY` | — | Ключ доступа S3 |
| `PROVISA_REDIRECT_SECRET_KEY` | — | Секретный ключ S3 |
| `PROVISA_REDIRECT_TTL` | `3600` | TTL подписанного URL (секунды) |
| `PROVISA_MTLS_CLIENT_CA` | — | Пакет PEM с CA, которым разрешено подписывать клиентские сертификаты; установка этой переменной включает проверку клиентских сертификатов на pgwire, Bolt, gRPC и Flight |
| `PROVISA_MTLS_MODE` | `required`, как только задан CA | `required` или `optional`; любое другое значение приводит к отказу от запуска |
| `PROVISA_MTLS_BIND_PRINCIPAL` | `false` | Требовать, чтобы общее имя (common name) сертификата совпадало с аутентифицирующимся именем пользователя |
| `PROVISA_BOLT_ALLOWED_ORIGINS` | — | Список сайтов через запятую, которым разрешено открывать WebSocket-соединение Bolt из браузера; если не задано, отклоняется любое происхождение (origin) браузера |
| `PROVISA_EXTRAS` | `firebase,vector` | Extras Pyproject, встроенные в образ приложения; `scripts/provisa` выводит их из `dq_checker` в `~/.provisa/config.yaml` |
| `HF_ENDPOINT` | `https://huggingface.co` | Хаб Hugging Face, из которого скачивается локальная модель эмбеддингов; задаёт `embedding.hub_endpoint`, если значение не сохранено. См. [Runtime Settings](admin.md#runtime-settings) |
| `PROVISA_DQ_CHECKER` | `none` | Только для установщика: `none`/`soda`/`gx`, считывается `first-launch.sh` в неинтерактивном режиме и записывается в `config.yaml` как `dq_checker` |
| `ANTHROPIC_API_KEY` | — | Ключ Anthropic, используемый, когда организация не сохранила своего, только в установке одной организации. Переменные других поставщиков: [Откуда берётся ключ ИИ](secrets.md#where-an-ai-key-comes-from) |
| `ANTHROPIC_CUSTOM_HEADERS`, `OPENAI_CUSTOM_HEADERS` | — | Оставьте незаданными при `multitenancy: true`. SDK поставщика отправляет эти заголовки при каждом вызове, поэтому пока задан любой из них, каждый вызов через этот SDK отклоняется с `ai.server_environment_sets` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | — | Переопределяет `observability.endpoint` |
| `OTEL_SERVICE_NAME` | `provisa` | Переопределяет `observability.service_name` |
| `OTEL_LOG_LEVEL` | `WARNING` | Переопределяет `observability.log_level` |
| `OTEL_COMPACT_BATCH_SIZE` | `10` | Переопределяет `observability.compact_batch_size` |
| `OTEL_SPAN_EXPORT_DELAY_MILLIS` | `1000` | Задержка сброса пакетного процессора спанов |
| `PROVISA_SUPPORT_OTLP_ENDPOINT` | — | Переопределяет `observability.support_endpoint` |
