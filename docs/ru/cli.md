# Справочник CLI {: #cli-reference }

Команда `provisa` является единственной точкой входа во встроенный уровень, установленный через pip. Она запускает среду выполнения, управляет лицензиями, запускает публикацию метаданных, развёртывает модели, запрашивает экземпляр на любом из языков, на которых он говорит, и управляет баннером обслуживания. Вам не нужны ни Docker, ни Node, ни внешние сервисы.

Provisa есть на PyPI. Установите его с дополнением `embedded`, которое также подтягивает офлайн-расширения DuckDB
и встроенную плоскость управления PostgreSQL:

```bash
pip install 'provisa[embedded]'
```

В Linux добавьте также CPU-индекс PyTorch:

```bash
pip install 'provisa[embedded]' \
  --extra-index-url https://download.pytorch.org/whl/cpu
```

С uv или Poetry добавьте `provisa[embedded]` как любой другой пакет PyPI (`uv add 'provisa[embedded]'`,
`poetry add 'provisa[embedded]'`). В Linux берите torch из CPU-индекса PyTorch. С uv добавьте
`torch` и как прямую зависимость, потому что uv применяет источник только к прямой зависимости:

```toml
[[tool.uv.index]]
name = "pytorch-cpu"
url = "https://download.pytorch.org/whl/cpu"
explicit = true

[tool.uv.sources]
torch = [{ index = "pytorch-cpu", marker = "sys_platform == 'linux'" }]
```

Дополнение несёт библиотеку эмбеддингов для модели эмбеддингов по умолчанию (sentence-transformers на PyTorch только для CPU), как и каждый установщик. Linux-колесо PyTorch на PyPI — сборка с CUDA, которая тянет около 2,5 ГБ GPU-библиотек, никогда не загружаемых Provisa; CPU-индекс их исключает. Колёса для macOS и Windows на PyPI уже только для CPU, поэтому там хватает обычной команды.

Библиотека эмбеддингов добавляет к установке около 700 МБ, большую часть занимает PyTorch. Сама модель по умолчанию (около 180 МБ) скачивается с хаба Hugging Face при первом использовании. За межсетевым экраном направьте это скачивание на зеркало настройкой `embedding.hub_endpoint`; см. [Runtime Settings](admin.md#runtime-settings).

**Требования к платформе.** `provisa run` требует Python 3.12 и платформу с колесом (wheel) pgserver:
linux x86_64, macOS или Windows x86_64. У Linux aarch64 нет ни колеса pgserver, ни исходного
дистрибутива, поэтому встраиваемый уровень там не работает. Используйте контейнерный уровень на aarch64.

---

## Общие параметры {: #shared-options }

Несколько подкоманд вызывают HTTP API Provisa. Они разделяют три флага и две переменные
окружения.

| Флаг | По умолчанию | Резервная переменная окружения |
| --- | --- | --- |
| `--api <url>` | `http://127.0.0.1:8000` | `PROVISA_API_URL` |
| `--token <token>` | _(отсутствует)_ | `PROVISA_API_TOKEN` |
| `--timeout <seconds>` | 300 (30 для `maintenance`) | _(отсутствует)_ |

`--api` задаёт базовый URL работающего экземпляра Provisa. В многоарендном режиме хост называет организацию, поэтому `https://acme.provisa.org` ведёт к арендатору acme. `--token` задаёт токен Bearer. Если он пуст, заголовок `Authorization` не отправляется, и именно этого ждёт развёртывание без аутентификации.

Задайте обе переменные в вашем окружении CI, чтобы не повторять их при каждом вызове:

```bash
export PROVISA_API_URL=https://acme.provisa.org
export PROVISA_API_TOKEN=<token>
```

Подкоманды, принимающие эти флаги: `api`, `query`, `explain`, `metadata export`, каждая подкоманда `env` (`list`, `show`, `create`, `delete`, `bind`, `diff`, `merge`, `deploy`, `revert`, `redo`, `fetch`, `push`, `pull`), `maintenance on`, `maintenance off`, `maintenance status`.

---

## start-ui-install.sh --faulthandler {: #start-ui-installsh-faulthandler }

`./start-ui-install.sh --faulthandler` запускает бэкенд с `PYTHONFAULTHANDLER=1` и регистрирует `SIGUSR1` в процессе бэкенда и его дочерних процессах перезагрузки. Пока бэкенд завис, `kill -USR1 <pid>` записывает стек каждого потока в журнал бэкенда (`backend.log` в каталоге журналов), а процесс продолжает работать. При запуске скрипт печатает pid бэкенда и команду. Дочерний процесс перезагрузки печатает свой pid в журнал при старте. Без флага ничего не меняется. Он сочетается с другими флагами, например `--demo --faulthandler`.

---

## provisa run

Запускает встроенную систему Provisa в одном процессе: сервер API и сервер статических файлов и прокси интерфейса. Docker, Node и внешние сервисы не участвуют.

```
provisa run [--demo] [--host HOST] [--api-port PORT] [--ui-port PORT]
            [--no-browser] [--reset] [--data-dir DIR]
```

### Флаги {: #flags }

| Флаг | По умолчанию | Примечания |
| --- | --- | --- |
| `--demo` | выкл | Загрузить встроенную демонстрацию — примеры доменов pet-store и shelter поверх встроенного SQLite |
| `--host` | `127.0.0.1` | Адрес привязки для обоих серверов |
| `--api-port` | `8000` | Порт API-сервера |
| `--ui-port` | `3000` | Порт статического/прокси-сервера интерфейса |
| `--no-browser` | выкл | Пропустить открытие браузера при готовности интерфейса; URL всё равно выводится |
| `--reset` | выкл | Удалить и пересоздать хранилище встроенной плоскости управления перед запуском; используйте после обновления Provisa, если запуск сообщает о несоответствии схемы |
| `--data-dir` | `~/.provisa/native` | Каталог, содержащий встроенный кластер PostgreSQL и кеш расширений DuckDB |
| `--mode` | `every` | Режим процесса: `every` обслуживает запросы и выполняет фоновую работу; `query` только обслуживает запросы; `coordinator` только выполняет фоновую работу. См. [Как масштабировать](how-to-scale.md) |
| `--region` | _(нет)_ | Регион платформы, который обслуживает этот узел. Обязателен, когда платформа объявляет регионы; отклоняется, когда не объявляет ни одного. Задаётся через `PROVISA_REGION` |

### Переменные окружения {: #environment-variables }

`provisa run` читает несколько дополнительных переменных перед запуском HTTP-серверов.
Задайте их, чтобы переопределить значения по умолчанию, которые иначе применил бы `load_profile("native", ...)`.

| Переменная | Эффект |
| --- | --- |
| `TRINO_HOST` / `TRINO_PORT` | Заменяет встроенный движок DuckDB на предоставленный клиентом координатор Trino |
| `PROVISA_ENGINE_URL` | Альтернативный способ указать на внешний федеративный движок |
| `PROVISA_CONFIG` | Файл конфигурации для загрузки; `--demo` устанавливает его во встроенную демонстрационную конфигурацию |
| `PROVISA_DEMO` | Устанавливается в `1` флагом `--demo`; помечает сессию как демонстрационный запуск |
| `PROVISA_DEMO_DIR` | Путь к каталогу примеров данных для демонстрации; устанавливается флагом `--demo` |
| `PROVISA_DUCKDB_EXT_DIR` | Заранее подготовленный каталог расширений DuckDB; заполняется один раз командой `python -m provisa.runtime_deps.stage_assets` при первом запуске; в исходном репозитории отсутствие означает собственный каталог пользователя DuckDB, заполняемый `scripts/stage_duckdb_extensions.py`. Во время работы ничего не скачивается |
| `PROVISA_MODE` | Режим процесса для этого узла: `every`, `query` или `coordinator`. Устанавливается автоматически через `--mode`; задавайте напрямую для запусков контейнера или ВМ, обходящих CLI |
| `PROVISA_REGION` | Регион платформы для этого узла. Устанавливается автоматически через `--region`; действуют те же правила |

### Последовательность запуска {: #startup-sequence }

1. Проверка платформы — прерывает работу с понятным сообщением при неподдерживаемом Python или отсутствующем pgserver.
2. `--reset` (если запрошен) — удаляет встроенный кластер PostgreSQL; он пересоздаётся на следующем шаге.
3. Демонстрационная конфигурация (если `--demo`) — устанавливает `PROVISA_CONFIG` и `PROVISA_DEMO_DIR`.
4. Встроенное окружение — запускает плоскость управления PostgreSQL, разрешает её URL сокета и
   подготавливает офлайн-расширения DuckDB, если установлен `provisa-duckdb-ext`.
5. Проверка расхождения схемы — сканирует действующую плоскость управления на предмет отсутствующих столбцов. Если такие найдены,
   выводится подсказка о `--reset`, и работа завершается с кодом 1. В V1 нет миграций; столбец, добавленный в
   более новом релизе, требует сброса.
6. Оба сервера запускаются одновременно. Индикатор готовности опрашивает `GET /ready` (не `/health`, потому что конечная точка `/ready` подтверждает, что хранилище подключено и движок прогрет) и открывает браузер, когда получает 200.

### Коды завершения {: #exit-codes }

| Код | Значение |
| --- | --- |
| 0 | Чистое завершение (Ctrl-C) |
| 1 | Ошибка запуска (не пройдена проверка платформы, отсутствует демонстрационная конфигурация, обнаружено расхождение схемы) |

### Пример {: #example }

```bash
# Start with the demo data
provisa run --demo

# Start on non-default ports, no browser
provisa run --api-port 8080 --ui-port 4000 --no-browser

# Upgrade: reset the model store first, then start
provisa run --reset

# Point at an external Trino cluster instead of the embedded DuckDB engine
TRINO_HOST=trino.internal TRINO_PORT=8080 provisa run

# Run as a query node in a scaled deployment
provisa run --mode query

# Run as a coordinator node
provisa run --mode coordinator

# Query node in a regional deployment
provisa run --mode query --region us-east-1
```

---

## provisa license apply

Проверить и установить файл лицензии офлайн. Файл — это `license.json`, выданный
provisa.dev.

```
provisa license apply <file>
```

| Аргумент | Примечания |
| --- | --- |
| `file` | Путь к файлу лицензии; применяется раскрытие `~` |

Код завершения 0 означает, что лицензия действительна и установлена. Код завершения 1 означает, что она была отклонена;
причина выводится в stderr.

```bash
provisa license apply ~/Downloads/license.json
```

---

## provisa license status

Показать идентификатор машины, состояние пробного периода, прошедшие дни и действительность лицензии.

```
provisa license status
```

Флагов нет. Выводит пять строк (ID машины, дата первого появления, прошедшие дни, состояние пробного периода и состояние лицензии) и завершается с кодом 0.

```
Machine ID:   a1b2c3d4e5f6...
First seen:   2026-07-01
Elapsed:      83.0 days
Trial:        active
Licensed:     no (no license installed)
```

---

## provisa metadata export

Запускает публикацию метаданных по запросу на работающем сервере. Команда отправляет запрос на `POST /admin/syncing/publish`, ту же конечную точку, которую вызывает кнопка **Publish now** на вкладке Admin, поэтому оба пути отправляют один и тот же полный снимок.

```
provisa metadata export [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| Флаг | По умолчанию | Примечания |
| --- | --- | --- |
| `--api` | `$PROVISA_API_URL`, затем `http://127.0.0.1:8000` | В условиях многоарендности имя хоста называет организацию |
| `--token` | `$PROVISA_API_TOKEN` | Bearer-токен для идентификации, обладающей `org_settings`; опустите на неавторизованных развёртываниях |
| `--timeout` | `300` | Секунды до отмены HTTP-вызова |

| Код завершения | Значение |
| --- | --- |
| 0 | Все активы опубликованы |
| 1 | Частичная публикация или сбой подключения; ошибки по каждому активу выводятся в stderr |

```bash
provisa metadata export \
  --api  https://acme.provisa.org \
  --token "$PROVISA_API_TOKEN"

# Cron example — daily at 06:00
# 0 6 * * *  provisa metadata export --api https://acme.provisa.org >> /var/log/provisa-export.log 2>&1
```

Полный справочник по конфигурации, включая провайдеров, учётные данные, `reconcile_cron` и содержимое снимка, находится в разделе [Экспорт метаданных](metadata-export.md#from-the-command-line).

---

## provisa api {: #provisa-api }

Вызовите любую конечную точку работающего экземпляра. Одна универсальная команда покрывает каждый маршрут API без отдельного кода на каждую возможность. Проверки сервера действуют так же, как для любого другого вызывающего.

```
provisa api METHOD PATH [--data BODY] [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| Аргумент / флаг | Примечания |
| --- | --- |
| `METHOD` | Один из `GET`, `POST`, `PUT`, `PATCH`, `DELETE` |
| `PATH` | Путь на экземпляре, включая любую строку запроса; базовый URL экземпляра добавляется спереди |
| `--data` | Тело запроса в JSON. Передайте текст напрямую, `@file` чтобы прочитать файл или `@-` чтобы читать stdin |
| `--api` | См. [Общие параметры](#shared-options) |
| `--token` | Токен Bearer; по умолчанию `$PROVISA_API_TOKEN` |
| `--timeout` | По умолчанию 30 с |

Stdout — тело ответа байт в байт, и при отказе, и при успехе, так что код ошибки отказа можно прочитать. Статус HTTP не выводится, если это не ошибка: тогда в stderr печатается `HTTP <status>`.

| Код выхода | Значение |
| --- | --- |
| 0 | Экземпляр ответил статусом успеха |
| 1 | Экземпляр ответил статусом ошибки или недоступен |
| 2 | Ошибка использования; вызов не выполнялся |

```bash
# Read the acting org's settings
provisa api GET /admin/settings \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

# Apply a config update from a file
provisa api PUT /admin/config \
  --data @./config/provisa.yaml \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

# Trigger a metadata publish and pipe the JSON response through jq
provisa api POST /admin/syncing/publish \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN" | jq .
```

---

## provisa query {: #provisa-query }

Отправьте инструкцию на любом языке работающему экземпляру и прочитайте ответ. Она проходит через ту же конечную точку, что и у клиента (SQL по HTTP или pgwire, GraphQL, Cypher по Bolt, SPARQL, Arrow Flight, gRPC, REST или MCP), поэтому права роли, правила строк, маски и отказы — это решения сервера.

Интерактивного режима нет. Используйте psql через pgwire для SQL и cypher-shell через Bolt для Cypher.

```
provisa query LANGUAGE [STATEMENT] [--file FILE] [--arguments JSON]
              --role ROLE [--org ORG] [--expect-refused CODE]
              [--api URL] [--token TOKEN] [--mcp-url URL] [--timeout SECONDS]
```

| Аргумент / флаг | Примечания |
| --- | --- |
| `LANGUAGE` | Один из `sql`, `graphql`, `cypher`, `sparql`, `grpc`, `rest`, `mcp` |
| `STATEMENT` | Текст инструкции (`sql`, `graphql`, `cypher`, `sparql`), имя типа gRPC (`grpc`), путь и строка запроса (`rest`) или имя инструмента (`mcp`). Передайте `-`, чтобы читать из stdin |
| `--file` | Прочитать инструкцию из этого файла |
| `--arguments` | Объект JSON: переменные GraphQL, параметры Cypher, тело запроса gRPC или аргументы инструмента MCP |
| `--role` | Обязателен. Роль, от имени которой выполняется инструкция; задаёт `X-Provisa-Role` |
| `--org` | Организация; задаёт `X-Org-Provisa` |
| `--expect-refused CODE` | Выход 0 только когда инструкция отклонена с именно этим кодом ошибки |
| `--api` | См. [Общие параметры](#shared-options) |
| `--token` | Токен Bearer; по умолчанию `$PROVISA_API_TOKEN` |
| `--mcp-url` | Конечная точка MCP; по умолчанию `$PROVISA_MCP_URL` |
| `--timeout` | По умолчанию 300 с |

Stdout — один документ JSON с отсортированными ключами. Stderr несёт строку статуса (`refused: <code>: <detail>` или `failed: <code>: <detail>`).

| Код выхода | Значение |
| --- | --- |
| 0 | Ответ получен или отказ с кодом, названным в `--expect-refused` |
| 1 | Отказ: экземпляр отклонил инструкцию (HTTP 4xx) |
| 2 | Ошибка использования |
| 3 | `--expect-refused` не выполнено: инструкция получила ответ или отклонена с другим кодом |
| 4 | Сбой: экземпляр недоступен или ответил 5xx |

Передавайте `--expect-refused` с полным кодом ошибки. Инструкция с опечаткой тоже отклоняется, и утверждение без кода на ней прошло бы.

```bash
# Run a SQL query as the analyst role
provisa query sql "SELECT id, name FROM customers LIMIT 5" \
  --role analyst --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

# GraphQL query with variables
provisa query graphql 'query GetOrders($limit: Int) { orders(limit: {value: $limit}) { id } }' \
  --arguments '{"limit": 10}' \
  --role analyst

# Cypher query from a file
provisa query cypher --file queries/find_account.cypher \
  --arguments '{"id": "acct_42"}' \
  --role analyst

# Assert that a restricted role is refused on a column it cannot see
provisa query sql "SELECT ssn FROM customers LIMIT 1" \
  --role viewer \
  --expect-refused governance.column_not_visible

# MCP tool call
provisa query mcp list_tables \
  --role analyst --mcp-url "$PROVISA_MCP_URL"
```

---

## provisa explain {: #provisa-explain }

Покажите SQL, который порождает инструкция на любом языке. Применимы все те же флаги, что и у `query`; сервер выполняет каждый шаг компиляции и управления доступом, а затем возвращает план вместо выполнения.

```
provisa explain LANGUAGE [STATEMENT] [--file FILE] [--arguments JSON]
                --role ROLE [--org ORG]
                [--analyze] [--expect-refused CODE]
                [--api URL] [--token TOKEN] [--mcp-url URL] [--timeout SECONDS]
```

Флаг `--analyze` выполняет инструкцию и сообщает реальные тайминги рядом с планом. Без него ничего не выполняется.

Stdout — один документ JSON с ключами:

| Ключ | Содержимое |
| --- | --- |
| `semantic` | Инструкция в том виде, как её разобрал компилятор, с раскрытыми представлениями |
| `governed` | Инструкция после применения правил управления доступом |
| `optimized` | Инструкция после оптимизатора, с сработавшими правилами |
| `route` | Какой движок её выполнит и почему |
| `native` | Инструкция на диалекте SQL целевого движка |
| `engine_plan` | Собственный план запроса движка (когда доступен) |
| `timings` | Реальные тайминги выполнения (только `--analyze`) |

Инструкция, которую роли не разрешено выполнять, печатает отказ и завершается с кодом 1.

Коды выхода те же, что у `provisa query`.

```bash
# See the SQL an analyst's GraphQL query becomes
provisa explain graphql \
  'query { orders { id customer { name } } }' \
  --role analyst

# Check what SQL a Cypher path produces, then run it and time it
provisa explain cypher \
  "MATCH (c:Customer)-[:PLACED]->(o:Order) RETURN c.name, count(o)" \
  --role analyst --analyze
```

---

## provisa env

Выполняет жизненный цикл окружений против работающего Provisa. Каждая подкоманда — это вызов
API администратора, который вызывает интерфейс; CLI ничего не решает. Список того, что переносит копия, правила
слияния и удаления, привязка, защита и права вызывающего принадлежат серверу, поэтому действуют
независимо от того, как вызвана операция.

```
provisa env {list,show,create,delete,bind,diff,merge,deploy,revert,redo,fetch,push,pull} --org ORG ...
```

### Флаги, которые принимает каждая подкоманда {: #flags-every-subcommand-takes }

| Флаг | Обязательный | Примечания |
| --- | --- | --- |
| `--org` | да | Организация, которой принадлежит окружение |
| `--json` | нет | Печатает ответ API как JSON, для скрипта |
| `--api` | нет | См. [Общие параметры](#shared-options) |
| `--token` | нет | Bearer-токен идентичности, которой разрешена операция |
| `--timeout` | нет | Секунды; по умолчанию 300 |

Подкоманды, действующие на одно окружение, также принимают `--env ENV` (обязательно). `list`, `diff`,
`merge` и `fetch` — нет; `diff` и `merge` называют свои окружения через `--from` и `--into`.

### Коды выхода {: #exit-codes_1 }

| Код | Значение |
| --- | --- |
| 0 | Готово, или пробный запуск, который ничего не применил |
| 1 | Отклонено. Код отклонившего правила печатается в stderr как `refused (<code>): <detail>`; с `--json` это `{"refused": {...}}` в stdout |
| 2 | Предложено, не применено: целевое окружение защищено, и изменение ждёт одобрения |

Код выхода 2 намеренный. Конвейер, который считал бы ожидающее одобрение выпущенным развёртыванием,
ошибался бы.

### provisa env list

Перечисляет окружения организации с состоянием каждого и сборкой, на которой оно находится. Состояние — `absent`, `present, inert` (модель есть, но ни один её источник не привязан) или `ready` с числом привязанных источников. Никаких флагов, кроме общих.

```
provisa env list --org ORG [--json]
```

### provisa env show

Показывает одно окружение, его состояние и его текущую сборку. Завершается с 1 и `environments.unknown`, если окружение не существует.

```
provisa env show --org ORG --env ENV [--json]
```

### provisa env create

Создаёт окружение, содержащее модель другого, с данными, выбранными при создании. API
решает, какой выбор может сделать вызывающий.

```
provisa env create --org ORG --env NAME --data-mode MODE
                   [--from SOURCE] [--mutation-handling HANDLING] [--expires-at ISO8601]
```

| Флаг | Обязательный | Примечания |
| --- | --- | --- |
| `--env` | да | Имя нового окружения |
| `--from` | нет | Окружение, от которого начинать; по умолчанию `prod` |
| `--data-mode` | да | `inherit`, `unbound`, `test_fake` или `test_synthetic`: подключения окружения `--from`, скопированные в том виде, в каком они там записаны, никаких, пока оно не привяжет свои, или тестовые данные |
| `--mutation-handling` | нет | `refused`, `reversible` или `direct`; по умолчанию `refused` |
| `--expires-at` | нет | Момент ISO-8601, после которого окружение удаляется |

```bash
provisa env create --org acme --env feature-x --from prod --data-mode test_fake
```

### provisa env delete

Выводит окружение из эксплуатации. Его ветки удаляются, только если названы.

```
provisa env delete --org ORG --env ENV [--delete-branch] [--delete-remote-branch]
```

| Флаг | Примечания |
| --- | --- |
| `--delete-branch` | Удаляет также его ветку |
| `--delete-remote-branch` | Удаляет также его ветку на удалённом репозитории |

### provisa env bind

Задаёт, куда подключается один из источников окружения. Привязка применяется сразу, а удостоверению нужна возможность `environment_data`.

```
provisa env bind --org ORG --env ENV --source SOURCE --binding {own,copied,unbound}
                 [--host HOST] [--port PORT] [--database DATABASE] [--username USERNAME]
                 [--path PATH] [--password-env VAR]
```

| Флаг | Обязателен | Примечания |
| --- | --- | --- |
| `--env` | да | Окружение, источник которого привязывается. `prod` отклоняется с `environments.prod_immutable` |
| `--source` | да | Id привязываемого источника |
| `--binding` | да | `own` даёт окружению собственное подключение, `copied` снова копирует подключение родителя, а `unbound` оставляет источник без подключения |
| `--host` | нет | Хост собственного подключения окружения |
| `--port` | нет | Порт собственного подключения окружения, целое число |
| `--database` | нет | База данных собственного подключения окружения |
| `--username` | нет | Пользователь собственного подключения окружения |
| `--path` | нет | Путь к файлу собственного подключения окружения, для файлового источника |
| `--password-env VAR` | нет | Имя переменной окружения, содержащей пароль |

Флаги подключения и `--password-env` идут вместе с `--binding own`. Указывайте подключение целиком: из прежнего подключения источника ничего не берётся, поэтому пропущенный флаг сохраняется пустым. Подключение, которому не хватает чего-то нужного типу источника, отклоняется с `environments.data_refused` и называет недостающее, а источник сохраняет прежнюю привязку. Источнику PostgreSQL, например, нужны `--host`, `--port` и `--database`. Некоторым типам нужны настройки, для которых здесь нет флага, например HTTP-путь хранилища Databricks или регистрация REST API. Такие источники редактируйте на странице Sources окружения.

Отправка флага подключения или `--password-env` с `copied` или `unbound` отклоняется с `environments.data_refused`. Поскольку `copied` показывает настоящие строки родителя, удостоверение должно также иметь право читать их там.

Флага `--password` нет, потому что любой процесс на хосте может прочитать аргументы команды. Поместите пароль в переменную окружения и передайте имя переменной. Если эта переменная не задана или пуста, команда завершается с 1 до вызова API. Каждая привязка `own` заменяет сохранённый пароль, поэтому передавайте `--password-env` каждый раз, когда подключению нужен пароль; без него сохранённый пароль пуст.

| Код завершения | Значение |
| --- | --- |
| 0 | Привязано |
| 1 | Отклонено API, или переменная `--password-env` не задана или пуста |
| 2 | Ошибка использования, например отсутствующий флаг или неизвестный `--binding`; вызова не было |

```bash
# STAGING_DB_PASSWORD is set by the CI secret store
provisa env bind --org acme --env staging --source orders --binding own \
  --host db.staging.internal --port 5432 --database orders --username app \
  --password-env STAGING_DB_PASSWORD

# Copy the parent's connection again
provisa env bind --org acme --env staging --source orders --binding copied
```

### provisa env diff

Сообщает, что сделало бы слияние одного окружения в другое. Это GET `merge-preview`, поэтому
он не может писать; отдайте его раннеру, который не должен ничего менять.

```
provisa env diff --org ORG --from SOURCE --into TARGET [--removals] [--select PATH ...]
```

| Флаг | Обязательный | Примечания |
| --- | --- | --- |
| `--from` | да | Окружение, из которого сливают |
| `--into` | да | Окружение, в которое сливают |
| `--removals` | нет | Удаляет также из цели то, чего больше нет в источнике |
| `--select PATH` | нет | Ограничивает слияние этим объектом по его пути в модели (`metrics/revenue.yaml`); повторите для других. То, что ему нужно и чего нет в цели, переносится вместе с ним и перечисляется |

### provisa env merge

Сливает одно окружение в другое, по идентичности.

```
provisa env merge --org ORG --from SOURCE --into TARGET
                  [--removals] [--select PATH ...] [--dry-run] [--message MSG]
                  [--retire-source] [--retire-remote]
```

| Флаг | Обязательный | Примечания |
| --- | --- | --- |
| `--from` | да | Окружение, из которого сливают |
| `--into` | да | Окружение, в которое сливают |
| `--removals` | нет | Удаляет также из цели то, чего больше нет в источнике |
| `--select PATH` | нет | Ограничивает слияние этим объектом по его пути в модели (`metrics/revenue.yaml`); повторите для других. То, что ему нужно и чего нет в цели, переносится вместе с ним и перечисляется |
| `--dry-run` | нет | Печатает отчёт о слиянии и ничего не применяет |
| `--message` | нет | Что делает слияние; обязательно для применения |
| `--retire-source` | нет | Удаляет источник, когда его работа попала в цель |
| `--retire-remote` | нет | С `--retire-source` удаляет также ветку источника на удалённом репозитории |

### provisa env deploy

Развёртывает модель по ссылке git в окружение, делая это дерево текущей моделью окружения
. Это команда, которую запускает конвейер развёртывания; развёртывание — всегда
вызов с идентичностью против названной плоскости управления.

```
provisa env deploy --org ORG --env ENV --ref REF [--dry-run] [--message MSG]
```

| Флаг | Обязательный | Примечания |
| --- | --- | --- |
| `--env` | да | Окружение, которое будет содержать развёрнутую модель |
| `--ref` | да | Ветка или коммит в репозитории организации |
| `--dry-run` | нет | Сообщает, что сделало бы развёртывание; ничего не применяет |
| `--message` | нет | Заметка, переносимая в запрос на одобрение, когда цель защищена |

Загрузка в существующее окружение никогда не применяет роли. `--seed` нет: API отклоняет seed
с `environments.seed_only_at_creation`.

```bash
# Fetch remote branches, then deploy
provisa env fetch --org acme --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"

provisa env deploy \
  --org acme --env prod --ref "origin/main" \
  --message "release: $GIT_COMMIT_MSG" \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
```

### provisa env revert

Возвращает окружение к предыдущей сборке. Без `--to` отступает на один коммит
в собственной истории окружения. С `--to` это обычное развёртывание этой сборки.

```
provisa env revert --org ORG --env ENV [--to BUILD] [--message MSG]
```

| Флаг | Обязательный | Примечания |
| --- | --- | --- |
| `--env` | да | Окружение для возврата |
| `--to` | нет | Сборка для развёртывания; по умолчанию предшествующая текущей |
| `--message` | нет | Заметка, переносимая в запрос на одобрение |

### provisa env redo

Снова идёт вперёд к сборке, от которой ушёл возврат.

```
provisa env redo --org ORG --env ENV
```

### provisa env fetch

Получает удалённые ветки организации в её репозиторий Provisa. Запускайте перед развёртыванием,
когда хотите указать `origin/<branch>`. Provisa никогда не запускает его по таймеру.

```
provisa env fetch --org ORG
```

Печатает по строке на полученную ветку, `origin/<name>  <sha12>`.

```bash
provisa env fetch --org acme --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
# origin/main  a1b2c3d4e5f6
# origin/dev   9f8e7d6c5b4a
```

### provisa env push

Отправляет ветку окружения в удалённый репозиторий организации. Печатает `nothing to send`, когда
отправлять нечего.

```
provisa env push --org ORG --env ENV
```

### provisa env pull

Применяет то, что удалённый репозиторий содержит для окружения. Печатает
`<env> already holds what the remote does`, когда применять нечего. Код выхода 2 действует так же,
как для deploy.

```
provisa env pull --org ORG --env ENV
```

Полное объяснение классов окружений, правил защиты, отчётов о слиянии и
жизненного цикла одобрений см. в разделе [Окружения](environments.md#the-env-cli-commands).

---

## provisa maintenance on

Поднимает баннер плановых работ в развёртывании. Выполняйте это перед плановыми работами, которые останавливают плоскость данных. Пример: переключение `var.engine_cluster_mode`, которое заменяет кластер движка и каждый шард на нём.

```
provisa maintenance on [--message MSG] [--ends-at ISO8601]
                       [--api URL] [--token TOKEN] [--timeout SECONDS]
```

| Флаг | Примечания |
| --- | --- |
| `--message` | Переопределить стандартную формулировку развёртывания; по умолчанию — стандартное сообщение сервера |
| `--ends-at` | Момент в формате ISO-8601, к которому ожидается завершение работ, например `2026-08-14T22:30:00Z`; по умолчанию оценка отсутствует |
| `--api` | См. [Общие параметры](#shared-options) |
| `--token` | Bearer-токен для идентификации, обладающей `platform_settings` |
| `--timeout` | По умолчанию 30 с |

Выводит итоговое состояние баннера и завершается с кодом 0. Вызывает `SystemExit` при сбое HTTP или подключения.

```bash
provisa maintenance on \
  --message "Engine cluster rolling upgrade" \
  --ends-at "2026-09-22T03:00:00Z" \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
```

---

## provisa maintenance off

Очистить баннер обслуживания по завершении работ.

```
provisa maintenance off [--api URL] [--token TOKEN] [--timeout SECONDS]
```

Выводит итоговое состояние баннера (active: false) и завершается с кодом 0.

```bash
provisa maintenance off --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
# Maintenance notice: OFF
```

---

## provisa maintenance status

Показать текущее состояние баннера обслуживания, не изменяя его.

```
provisa maintenance status [--api URL] [--token TOKEN] [--timeout SECONDS]
```

Выводит состояние баннера и завершается с кодом 0.

```
Maintenance notice: ON
  Message:  Engine cluster rolling upgrade
  Since:    2026-09-22T01:15:00Z
  Ends at:  2026-09-22T03:00:00Z
```

---

## Краткий справочник {: #quick-reference }

| Команда | Что делает |
|---|---|
| `provisa run` | Запустить встроенные API + интерфейс |
| `provisa run --demo` | Запустить с примерами данных pet-store / shelter |
| `provisa run --reset` | Пересобрать хранилище модели перед запуском |
| `provisa run --mode query` | Запустить как узел только для запросов (масштабируемое развёртывание) |
| `provisa run --mode coordinator` | Запустить как узел только для фоновой работы (масштабируемое развёртывание) |
| `provisa run --mode query --region REGION` | Запустить как узел запросов в названном регионе |
| `provisa license apply <file>` | Установить файл лицензии офлайн |
| `provisa license status` | Показать идентификатор машины и состояние пробного периода / лицензии |
| `provisa metadata export` | Опубликовать снимок метаданных по требованию |
| `provisa api METHOD PATH` | Вызвать любую конечную точку работающего экземпляра |
| `provisa query LANG STATEMENT --role ROLE` | Выполнить инструкцию так, как это сделал бы клиент |
| `provisa explain LANG STATEMENT --role ROLE` | Показать SQL, который порождает инструкция |
| `provisa explain LANG STATEMENT --role ROLE --analyze` | Показать план и замерить его |
| `provisa env list --org ORG` | Перечисляет окружения организации и их сборки |
| `provisa env show --org ORG --env ENV` | Показывает одно окружение |
| `provisa env create --org ORG --env ENV --data-mode MODE` | Создаёт окружение из другого |
| `provisa env delete --org ORG --env ENV` | Выводит окружение из эксплуатации |
| `provisa env bind --org ORG --env ENV --source SOURCE --binding BINDING` | Привязать один из источников окружения |
| `provisa env diff --org ORG --from A --into B` | Предпросмотр слияния (только чтение) |
| `provisa env merge --org ORG --from A --into B` | Сливает одно окружение в другое |
| `provisa env deploy --org ORG --env ENV --ref REF` | Развёртывает ссылку в окружение |
| `provisa env revert --org ORG --env ENV [--to BUILD]` | Отступает на один коммит или развёртывает сборку |
| `provisa env redo --org ORG --env ENV` | Снова идёт вперёд |
| `provisa env fetch --org ORG` | Получает удалённые ветки в репозиторий Provisa |
| `provisa env push --org ORG --env ENV` | Отправляет ветку окружения в удалённый репозиторий |
| `provisa env pull --org ORG --env ENV` | Применяет то, что содержит удалённый репозиторий |
| `provisa maintenance on` | Поднять баннер обслуживания |
| `provisa maintenance off` | Очистить баннер обслуживания |
| `provisa maintenance status` | Показать текущее состояние баннера |

## См. также {: #see-also }

- [Окружения](environments.md) — модель окружений, защищённые окружения, жизненный цикл утверждения развёртывания
- [Экспорт метаданных](metadata-export.md) — провайдеры каталога, конфигурация и содержимое снимка
- [Развёртывание](deployment.md) — контейнерный уровень и облачное развёртывание
- [Как масштабировать](how-to-scale.md) — режимы процесса, узлы запросов, координаторы и регионы
