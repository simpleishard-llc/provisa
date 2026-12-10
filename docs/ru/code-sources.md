=== "Docstring"

    

=== "SDK"

    # Резолверы кода

Бизнес-логика на Python, Node, Go или Rust.

Если вы писали сервер GraphQL, этот шаблон вам знаком. Резолвер кода — это функция, которая отвечает за один тип объекта. В GraphQL функция с тегом `@table` *и есть* резолвер для типа своей таблицы. Provisa вызывает её с аргументами запроса и управляет тем, что она возвращает.

Чем это отличается от резолвера, написанного вручную:

- **Под управлением.** Видимость, маски и правила строк применяются к строкам, которые возвращает функция, как и для любой таблицы.
- **Пакетами.** Функция `@loader` получает все ключи соединения за один вызов, по шаблону DataLoader.
- **Знает, о чём спрашивает чтение.** Фильтры, порядок, лимит и столбцы чтения доходят до вашей функции как контекст чтения, чтобы она использовала их или игнорировала.
- **Доступна везде.** Одна и та же функция отвечает на GraphQL, SQL (через HTTP, pgwire и Arrow Flight), Cypher (через HTTP и Bolt), gRPC, REST, JSON:API и MCP.


Резолверы кода — один из трёх способов писать бизнес-логику в Provisa. См. [Бизнес-логика в Provisa](business-logic.md).

## Первый резолвер {: #an-example }

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Region:
        code: str
        name: str


    def regions() -> list[Region]:
        """Sales regions.

        @table
        """
        return [
            Region(code="emea", name="Europe, Middle East and Africa"),
            Region(code="amer", name="Americas"),
            Region(code="apac", name="Asia Pacific"),
        ]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class Region:
        code: str
        name: str


    @table
    def regions() -> list[Region]:
        """Sales regions."""
        return [
            Region(code="emea", name="Europe, Middle East and Africa"),
            Region(code="amer", name="Americas"),
            Region(code="apac", name="Asia Pacific"),
        ]
    ```

Чтобы её обслужить:

1. Добавьте источник `python` и укажите ему код: пакет PyPI, коммит Git, загрузку или папку (см. [Откуда берётся код](#where-the-code-comes-from)).
2. Сохраните его. Provisa устанавливает код, читает его и предлагает `regions` как таблицу со столбцами `code` и `name`.
3. Стюард регистрирует таблицу в домене, здесь `sales`, и выдаёт права, как для любой другой.

Затем прочитайте её в GraphQL:

```graphql
{
  regions {
    code
    name
  }
}
```

Или в SQL:

```sql
SELECT code, name
FROM sales.regions
```

Node работает так же, с тегами JSDoc и типами TypeScript; см. [Node](#node).

Каждый пример сначала показывает тег в docstring или JSDoc. Вкладка **SDK** показывает ту же функцию, написанную с необязательным SDK Provisa: `provisa-sdk` для Python, `@provisa/sdk` для TypeScript или `provisa.dev/sdk/go` для Go, где каждый тег — декоратор, обёртка или регистрация. Provisa читает обе формы как одну и ту же функцию. SDK добавляет одно: ваш анализатор типов проверяет функцию по правилам её тега, пока вы её пишете, так что `@table`, возвращающий один объект, или `@loader` без контекста чтения не проходит в вашем редакторе, а не тогда, когда Provisa читает код. Код, не импортирующий ничего от Provisa, продолжает работать, а форма docstring остаётся.

## Сборка {: #build }

### Чем становится функция {: #what-a-function-becomes }

Provisa читает собственные объявления вашего кода: docstring и подсказки типов в Python, теги JSDoc и типы TypeScript в Node.

| Тег | Становится |
|---|---|
| `@table` | Таблицей. Функция возвращает список или итерируемый объект, и каждый элемент — строка. |
| `@command` | Командой, выполняемой по запросу. |
| `@stream` | Живой таблицей. Функция — генератор, и каждая строка отправляется по мере её выдачи. |
| `@columns` | Преобразованием столбцов: на входе пакет строк, на выходе один результат на строку. См. [Преобразования столбцов](#column-transforms). |

- Функция без тега игнорируется.
- Тег, неизвестный Provisa, отклоняется, как и тип, который не удаётся сопоставить. Отказ перечисляет все проблемы сразу, так что вы исправляете их за один проход.

Тип строки задаёт столбцы:

- Текст, числа, булевы значения, даты и метки времени сопоставляются со своими типами столбцов. Списки остаются списками, а вложенные объекты становятся именованными типами.
- В Python тип строки — это dataclass, `TypedDict`, `NamedTuple`, модель Pydantic или любой класс с аннотированными полями. Строки модели Pydantic отправляются в том виде, в каком их выдаёт `model_dump(by_alias=True)`, поэтому поле с псевдонимом становится столбцом, названным по псевдониму.
- В TypeScript тип строки — это interface, псевдоним типа или класс.
- Функция `@table` может также вернуть или выдать Arrow вместо строк: `Table`, `RecordBatch` или `RecordBatchReader` pyarrow в Python либо `Table` или `RecordBatch` apache-arrow в Node. Arrow отправляется как есть, его столбцы сопоставляются со столбцами типа строки по имени, а любой столбец, которого тип строки не объявляет, отбрасывается. Python приводит каждый столбец к объявленному типу; в Node каждый столбец уже должен его иметь.
- Десятичный столбец хранит до 29 целых цифр и 9 десятичных знаков. Значение с большим числом знаков отклоняется по имени и никогда не округляется.
- Собственная документация поля становится описанием его столбца при регистрации таблицы: `Field(description=...)` в Pydantic или комментарий документации к свойству TypeScript.
- Слабый тип строки (`Any` или `dict` в Python, `any`, `unknown` или `Record` в TypeScript) не имеет столбцов для чтения, поэтому отклоняется с названием функции. Объявите типизированную строку, поля которой — столбцы. Одно поле типизированной строки может быть слабым; оно становится столбцом JSON.

### Теги таблицы {: #table-tags }

Строка `@table` может нести теги таблицы: `@table tags=a,b,c`. Provisa применяет их при первой регистрации таблицы как теги, которые предоставил её источник. Синтаксис одинаков на каждом языке. Каждый SDK пишет ту же строку из списка имён: `@table(tags=["a", "b"])` в Python, `table(fn, { tags: ["a", "b"] })` в TypeScript, `provisa.Tags("a", "b")`, передаваемый в `provisa.Table`, в Go и `table!(f, tags = ["a", "b"])` в Rust.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran.

        @table tags=technical
        """
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    @table(tags=["technical"])
    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran."""
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

- Каждое имя — это уже существующий тег, встроенный или созданный вашей организацией, применимый к таблице. Регистрация отклоняет любой другой тег, называя источник и тег.
- Они применяются один раз, при первой регистрации таблицы. Последующая синхронизация кода не применяет их повторно и не снимает, поэтому снятый кем-то тег остаётся снятым.
- Записывайте `tags=` один раз на функцию, имена разделяйте запятыми без пробелов. Второй `tags=`, пустое имя, имя, записанное дважды, или другой текст после `@table` отклоняется с названием функции.
- Теги относятся к таблице. Столбец таким способом тег не получает.

### Параметры {: #parameters }

Функция `@table` или `@stream` принимает до двух параметров в таком порядке:

- **Её входы**: один объект, поля которого — параметры таблицы. В Python это dataclass, `TypedDict`, `NamedTuple` или модель Pydantic; в TypeScript — interface или псевдоним типа.
- **Её контекст чтения**: `ReadContext`, то, чего чтение требует от строк (см. [Контекст чтения](#read-context)).

Любой из них можно опустить. Любая другая сигнатура отклоняется с названием функции. Эта оценивает один счёт:

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Risk:
        score: float
        reasons: list[str]


    @dataclass
    class RiskInputs:
        account_id: str


    def churn_risk(inputs: RiskInputs) -> list[Risk]:
        """Churn risk of one account.

        @table
        """
        return [Risk(score=0.82, reasons=["no logins in 30 days"])]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class Risk:
        score: float
        reasons: list[str]


    @dataclass
    class RiskInputs:
        account_id: str


    @table
    def churn_risk(inputs: RiskInputs) -> list[Risk]:
        """Churn risk of one account."""
        return [Risk(score=0.82, reasons=["no logins in 30 days"])]
    ```

Каждое поле объекта входов — параметр. В GraphQL параметр — аргумент поля:

```graphql
{
  churnRisk(account_id: "A-1042") {
    score
    reasons
  }
}
```

В SQL это условие `_nf_`:

```sql
SELECT score, reasons
FROM accounts.churn_risk
WHERE _nf_account_id = 'A-1042'
```

- Поле без значения по умолчанию обязательно. Чтение, пропускающее его, отклоняется до запуска вашего кода.
- Поле со значением по умолчанию необязательно. Опустите его, и применится ваше значение по умолчанию.
- Собственная документация поля (`Field(description=...)` в Pydantic, комментарий документации к свойству TypeScript) становится описанием его параметра.
- Стюард всё равно может сделать необязательный параметр обязательным.
- Параметр — это вход, а не фильтр. Поле, названное как возвращаемый столбец, например `region`, — это вход `_nf_region`. Условие на столбец `region` доходит до вашей функции через её контекст чтения.

Команды и функции `@columns` сохраняют собственные параметры, каждый — отдельный аргумент.

### Что получает ваша функция {: #what-reaches-your-function }

Вызов получает входы чтения и его контекст чтения, и больше ничего из запроса. Ваша функция никогда не видит, кто спрашивает. Личность и роли вызывающего остаются у Provisa, которая управляет строками, возвращаемыми вашей функцией.

### Контекст чтения {: #read-context }

Функция, объявляющая параметр `ReadContext`, узнаёт, чего чтение требует от её строк:

| Поле | Содержит |
|---|---|
| `filters` | Каждое условие, которое чтение накладывает на возвращаемый столбец: `column`, `op` (`eq`, `ne`, `gt`, `gte`, `lt`, `lte`, `in`, `like`) и `value` |
| `order_by` | Ключи сортировки чтения: `column`, `descending`, `nulls_first` |
| `limit` | Наибольшее число строк, которое оставляет чтение, со смещением; отсутствует, когда важна каждая строка |
| `columns` | Возвращаемые столбцы, которые называет чтение |
| `keys` | Ключи соединения `@loader` (см. [Пакетные ключи](#batched-keys)); иначе отсутствует |

=== "Docstring"

    ```python
    from collections.abc import Iterator
    from dataclasses import dataclass

    from provisa_services import ReadContext


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderInputs:
        region: str = "EU"


    def orders(inputs: OrderInputs, context: ReadContext) -> Iterator[Order]:
        """Orders of one region.

        @table
        """
        query = api.orders(region=inputs.region)
        for f in context.filters:
            if f.column == "status" and f.op == "eq":
                query = query.where(status=f.value)  # fetch only what the read keeps
        yield from query
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Stream, table
    from provisa_services import ReadContext


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderInputs:
        region: str = "EU"


    @table
    def orders(inputs: OrderInputs, context: ReadContext) -> Stream[Order]:
        """Orders of one region."""
        query = api.orders(region=inputs.region)
        for f in context.filters:
            if f.column == "status" and f.op == "eq":
                query = query.where(status=f.value)  # fetch only what the read keeps
        yield from query
    ```

В TypeScript: `import type { ReadContext } from "@provisa/services"`. В Go параметр после структуры входов — `provisa_services.ReadContext`, его поля `Filters`, `OrderBy`, `Limit` (nil, когда важна каждая строка), `Columns` и `Keys`.

Всё в контексте — подсказка. Provisa применяет всю инструкцию к строкам, которые возвращает ваша функция, поэтому функция может игнорировать любую часть контекста или ослаблять фильтр и всё равно вернуть правильный ответ. Для лимита действует одно правило:

- **Если вы применяете лимит, сначала примените каждый фильтр и порядок.** Иначе игнорируйте его. Функция, обрезающая до лимита до фильтра, оставила бы Provisa слишком мало строк.

Provisa передаёт лимит, только когда чтение ограничивает собственные строки таблицы: чтение одной таблицы, без группировки, агрегата, окна и `DISTINCT`, где каждое условие — один из фильтров, а каждый ключ сортировки — столбец. Фильтр передаётся, когда он сравнивает возвращаемый столбец со значением, в условии, соединённом с остальными через `AND`. Условие под `OR` или `NOT` или над выражением не передаётся, и лимит после него тоже.

Контекст действует для чтения, идущего прямо к вашей функции, и для чтения, которое движок отправляет на хост собранного источника. Чтение, попадающее на вашу таблицу, даёт пустой контекст, и ваша функция возвращает всю таблицу для своих входов (см. [Чтение таблицы](#reading-a-table)).

### Пакетные ключи: `@loader` {: #batched-keys }

Соединение может достичь кодовой таблицы, когда строки другой таблицы поставляют её параметры: например, клиенты, соединённые со своей оценкой оттока. По умолчанию Provisa вызывает функцию один раз для каждого различного набора входов, который дают соединяемые строки, и отправляет все эти вызовы рабочему процессу одним запросом.

Функция с тегом `@loader` вместо этого вызывается один раз на пакет — по шаблону, который сделал знакомым DataLoader GraphQL.

- **Что она получает.** Ключи пакета приходят в её контексте чтения, `context.keys`: хеш, словарь (объект в TypeScript) от устойчивого хеша каждого ключа к самому ключу. Ключ — это объект JSON со значениями соединяемых строк для входов функции. Сам объект входов остаётся со значениями по умолчанию.
- **Без повторов.** Каждая различная комбинация значений встречается один раз.
- **Разрежен.** Поле без значения опускается из ключа, поэтому действует собственное значение функции по умолчанию, как при одиночном вызове.
- **Что она возвращает.** Хеш от каждого полученного ключа к строкам этого ключа: обычные строки таблицы, ни одной или много. Provisa отдаёт строки каждого ключа каждой соединяемой строке, делившей этот ключ.
- **Сопоставление по хешу.** Функция заполняет недостающие поля разреженного ключа значениями по умолчанию, поэтому значения, которые она видит, отличаются от значений соединяемой строки. Хеш вычисляет Provisa, а функция лишь возвращает полученные ключи.
- **Типизирован как обычно.** Функция по-прежнему объявляет только тип строки, список строк. В Go нет объединения списка и хеша, поэтому загрузчик на Go объявляет `map[string][]T` (см. [Go](#go)).
- **Размер пакета.** Ограничьте его, как `maxBatchSize` в DataLoader, записав `@loader 100` вместо `@loader`. Тогда Provisa делит ключи на пакеты такого размера и объединяет ответы по хешу. Без размера один пакет содержит каждый ключ.
- **Отклоняется.** `@loader` без параметра `ReadContext`, размер, не являющийся положительным целым числом, два размера на одной функции и `@loader` на чём-либо, кроме `@table`.

Используйте `@loader`, когда один вызов на много ключей лучше многих вызовов на один:

- Оценка модели по всему пакету за один векторизованный проход.
- Пакетирование запросов к API или языковой модели, принимающей много входов сразу.
- Однократная подготовка на пакет, например загрузка модели или открытие подключения.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None
        plan: str = "basic"
        region: str = "US"


    @dataclass
    class Score:
        customer_id: str
        score: float


    def churn_score(
        inputs: ScoreInputs, context: ReadContext
    ) -> list[Score] | dict[str, list[Score]]:
        """Churn score of each customer in the batch.

        @table
        @loader
        """
        given = {"customer_id": inputs.customer_id, "plan": inputs.plan, "region": inputs.region}
        keys = context.keys or {"": given}
        rows = {h: {"plan": "basic", "region": "US", **key} for h, key in keys.items()}
        scores = MODEL.predict(features(list(rows.values())))  # one vectorized call for the batch
        out = {h: [Score(r["customer_id"], s)] for (h, r), s in zip(rows.items(), scores)}
        return out if context.keys else out[""]  # a loader call returns the hash of key to rows
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table
    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None
        plan: str = "basic"
        region: str = "US"


    @dataclass
    class Score:
        customer_id: str
        score: float


    @table(loader=True)
    def churn_score(
        inputs: ScoreInputs, context: ReadContext
    ) -> list[Score] | dict[str, list[Score]]:
        """Churn score of each customer in the batch."""
        given = {"customer_id": inputs.customer_id, "plan": inputs.plan, "region": inputs.region}
        keys = context.keys or {"": given}
        rows = {h: {"plan": "basic", "region": "US", **key} for h, key in keys.items()}
        scores = MODEL.predict(features(list(rows.values())))  # one vectorized call for the batch
        out = {h: [Score(r["customer_id"], s)] for (h, r), s in zip(rows.items(), scores)}
        # A loader call returns the hash of each key to its rows; a single call returns the rows.
        return out if context.keys else out[""]
    ```

    `@table(loader=100)` — это `@loader 100`.

Соединённый с таблицей клиентов, его контекст содержит ключи вида `{"9f2c...": {"customer_id": "637", "plan": "pro", "region": "EU"}, "41ab...": {"customer_id": "638"}, ...}`. Второй ключ несёт только `customer_id`, поэтому его план и регион принимают значения по умолчанию. Функция возвращает `{"9f2c...": [...], "41ab...": [...], ...}`.

### Преобразования столбцов: `@columns` {: #column-transforms }

Функция с тегом `@columns` вычисляет новые столбцы из столбцов уже имеющихся строк, например разбирает адрес на части, классифицирует описание или обогащает имя. Она принимает пакет строк и возвращает один результат на строку в том же порядке.

Каждый параметр — один входной столбец, заданный списком значений этого пакета в порядке строк. Функция возвращает список с одним объектом на входную строку, а поля объекта — выходные столбцы. В Python:

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Address:
        street: str
        city: str
        country: str


    def clean_address(raw_address: list[str]) -> list[Address]:
        """Each raw address of the batch, as its parts.

        @columns
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Batch, Results, columns


    @dataclass
    class Address:
        street: str
        city: str
        country: str


    @columns
    def clean_address(raw_address: Batch[str]) -> Results[Address]:
        """Each raw address of the batch, as its parts."""
        ...
    ```

В TypeScript объявите её как `clean_address(raw_address: string[]): Promise<Address[]>` с `@columns` в её JSDoc.

Вы регистрируете её как команду, по одной, как любую другую. На странице **Commands** выберите источник, и его функции `@columns` предлагаются на выбор. Объявление функции задаёт входные и выходные столбцы. Зарегистрируйте её в домене с ролями, которым разрешено ею пользоваться.

Примените её в списке выбора, и её выходные столбцы займут место вызова:

```sql
SELECT id, clean_address(raw_address) FROM suppliers
```

Это отвечает `id, street, city, country`. Переименуйте выходы во внешнем запросе, если нужны другие имена. Вызов должен быть элементом собственного списка выбора инструкции или списка выбора CTE (см. [Преобразования столбцов в CTE](#column-transforms-in-ctes) ниже). Вызов в `WHERE`, `JOIN`, `GROUP BY` или внутри другого выражения отклоняется, как и псевдоним на вызове. Каждый выходной столбец — именованный шаг происхождения проекции.

**Потоковая передача.** Преобразования столбцов передаются потоком. Инструкция читает вход как пакеты записей Arrow; каждый пакет режется на 1000 строк перед отправкой рабочему процессу, а выходные столбцы рабочего процесса передаются дальше, как только этот пакет получил ответ. Результат никогда не материализуется целиком, поэтому память остаётся ровной при любом числе строк, а первые строки доходят до вызывающего раньше, чем прочитаны последние. Порядок сохраняется.

Рабочие процессы выполняют пакеты параллельно, когда вы задаёте больше одного в форме источника (`workers` в его сопоставлении, см. [Режим dev и рабочие процессы](#workers)); каждый добавленный рабочий процесс добавляет пропускную способность. Больше всего выигрывает функция, не хранящая состояния между вызовами. Пакет, на который ответили другим числом результатов, чем строк, отклоняется с названием функции.

Функция может вызывать сервисы Provisa, в том числе сервис LLM, поэтому один вызов модели может очистить, классифицировать или обогатить целый пакет. Каждый вызов учитывается и ограничивается по источнику, как любой другой её вызов ([Вызов модели](#calling-a-model)).

Представление, применяющее преобразование столбцов, посадочное, независимо от того, объявляете вы его материализованным представлением или нет. Provisa строит его так же, как материализованное представление, вызывая функцию на строках представления пакетами и сохраняя результат, а представление читается из этой сохранённой таблицы. Затем инструкция может фильтровать, соединять или группировать по выходным столбцам, как по любым другим. Выходы вычисляются заново при каждом обновлении представления, как объявляет его свежесть. Собственного расписания у них нет.

#### Преобразования столбцов в CTE {: #column-transforms-in-ctes }

Преобразование столбцов может появиться и в обобщённом табличном выражении (CTE). CTE становится промежуточным шагом. Provisa выполняет его сначала самостоятельно: читает его вход, отправляет строки функции пакетами по 1000 строк и помещает обогащённые строки во временную таблицу сессии. Остальная часть инструкции затем выполняется над этой таблицей.

```sql
WITH enriched AS (
    SELECT id, region, clean_address(raw_address) FROM suppliers
)
SELECT region, COUNT(*) AS n
FROM enriched
WHERE country = 'DE'
GROUP BY region
```

Фильтр `WHERE country = 'DE'` не может быть передан дальше преобразования (столбец вычисляется), поэтому выполняется после подготовки CTE. Но условия на входные столбцы могут быть переданы вглубь чтения CTE, а ключ соединения из другой части инструкции может ограничить строки CTE до вызова функции, так что обогащаются только строки, которые инструкция действительно использует.

Действуют два правила передачи:

- Условие на входной столбец, значение которого известно до запуска инструкции (литерал, связанный параметр, переменная сессии), сразу передаётся в чтение CTE.
- Когда CTE внутренне соединяется с другим отношением по своим входным столбцам, эта сторона выполняется первой, а её ключи ограничивают чтение CTE.

Каждое правило применяется, только когда оставляет ответ неизменным. Условие на вычисляемый выходной столбец, условие под `OR` и внешнее соединение передачу не запускают.

Инструкции без преобразования столбцов компилируются и выполняются точно так же, как всегда; логика подготовки вступает в действие, только когда вызывается преобразование.

### Запись в таблицу: команды {: #writes }

Записи SQL и GraphQL в кодовую таблицу идут в команды её источника. `@command` привязывается к операции таблицы по своему типу входа:

| Операция | Что принимает команда |
|---|---|
| `INSERT` | `rows`: список типа строки таблицы |
| `UPDATE` | `keys` и `changes`: список значений первичного ключа таблицы, затем объект с некоторыми полями типа строки, каждое необязательное |
| `DELETE` | `keys` |

Значение ключа — объект из ключевых столбцов таблицы или само значение, когда ключ — один столбец. Для обновления или удаления таблице нужен первичный ключ.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderChanges:
        status: str | None = None
        total: float | None = None


    def add_orders(rows: list[Order]) -> int:
        """@command"""
        return api.create(rows)


    def set_orders(keys: list[int], changes: OrderChanges) -> int:
        """@command"""
        return api.update(keys, changes)


    def remove_orders(keys: list[int]) -> int:
        """@command"""
        return api.delete(keys)
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import command


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @dataclass
    class OrderChanges:
        status: str | None = None
        total: float | None = None


    @command
    def add_orders(rows: list[Order]) -> int:
        return api.create(rows)


    @command
    def set_orders(keys: list[int], changes: OrderChanges) -> int:
        return api.update(keys, changes)


    @command
    def remove_orders(keys: list[int]) -> int:
        return api.delete(keys)
    ```

Запись работает так же, как для любой таблицы:

- Запись управляется, как любая запись: ограничение записи роли называет столбцы, которые она может задавать, а её правила строк добавляются в `WHERE` обновления или удаления.
- Строки `INSERT` доходят до команды вставки пакетами.
- `UPDATE` или `DELETE` сначала читает затрагиваемые строки: обычное чтение ключевых столбцов таблицы по собственным `FROM` и `WHERE` инструкции, включая соединения, с маршрутизацией, как у любого чтения. Затем команда вызывается с этими ключами. Обновление, чей `SET` вычисляется по строкам (`SET total = total * 2`), вызывается один раз для каждого различного набора изменений.
- Число затронутых строк — это число записанных строк или переданных ключей.
- Мутация GraphQL над таблицей идёт тем же путём.
- Чтение и вызов — не одна транзакция, поэтому строка может измениться между ними.

Когда одной операции подходят две команды, пометьте нужную тегом `@insert <table>`, `@update <table>` или `@delete <table>`, где `<table>` — функция `@table` таблицы. Две подходящие без тега отклоняются при регистрации таблицы, как и тег на неподходящей команде. Запись в таблицу без привязанной к ней команды отклоняется с названием операции.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    def import_orders(rows: list[Order]) -> int:
        """The insert of orders.

        @command
        @insert orders
        """
        return api.create(rows)
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import command


    @dataclass
    class Order:
        id: int
        status: str
        total: float


    @command(insert="orders")
    def import_orders(rows: list[Order]) -> int:
        """The insert of orders."""
        return api.create(rows)
    ```

    `@command(update="orders")` и `@command(delete="orders")` — две остальные.

### Связывание двух таблиц: резолверы кода {: #code-resolvers }

Иногда равные значения столбцов не говорят, какие строки двух таблиц связаны. Магазин находится в регионе, документ похож на другой, имя почти совпадает. Резолвер кода решает это вашим собственным алгоритмом. Это `@query`, принимающий исходную и целевую таблицы как два табличных параметра, в этом порядке, и возвращающий одну строку на совпадение. Каждая строка несёт ключ каждой стороны и любой другой вычисляемый вами столбец, например оценку.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int
        lat: float
        lon: float


    @dataclass
    class Region:
        id: int
        polygon: str


    @dataclass
    class Match:
        store_id: int
        region_id: int
        score: float


    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        """@query"""
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import query
    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int
        lat: float
        lon: float


    @dataclass
    class Region:
        id: int
        polygon: str


    @dataclass
    class Match:
        store_id: int
        region_id: int
        score: float


    @query
    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        ...
    ```

Зарегистрируйте функцию как команду. Затем на странице Relationships добавьте связь с целевым типом **Code resolver**. Выберите исходную таблицу и её ключ, целевую таблицу и её ключ, резолвер и столбцы его строк, хранящие каждый ключ. Provisa сохраняет выбор как объекты уже существующих видов:

- материализованное представление над вызовом резолвера, `SELECT * FROM stores_in_regions('retail.stores', 'geo.regions') AS m`, названное выданным вами id;
- `<id>`, связь-соединение от исходной таблицы к целевой через это представление. Cypher обслуживает её как одно ребро, названное id в верхнем регистре, с остальными столбцами совпадения как его свойствами: `MATCH (s)-[m:STORE_REGIONS]->(r) RETURN s.id, m.score, r.name`. GraphQL обслуживает её как поле, названное id, которое достигает совпавших строк целевой таблицы: `stores { store_regions { name } }`. Оценка не является полем GraphQL; читайте её в Cypher. Представление не является узлом Cypher.

- **Посадочное.** Совпадения хранятся как таблица. Provisa вычисляет их заново, когда меняется любая из таблиц, и самое позднее через интервал обновления. Представление над вызовом команды учитывает таблицы, переданные вызову как входы. Совпадения нельзя вычислять при каждом чтении: Provisa выполняет вызов команды до того, как раскрывает представления, которые читает инструкция, поэтому представление, хранимое только как SQL, никогда не вызвало бы свой резолвер.
- **Управляемое.** Сборка читает обе таблицы от имени администратора организации, как сборка любого материализованного представления. Столбец представления виден ролям, видящим оба ключа. Переход по `<id>` читает представление и целевую таблицу под собственными правилами строк и видимостью столбцов читателя.
- **Отклоняется.** Команда, не являющаяся кодовым `@query`, не принимающая ровно две таблицы, принимающая любой другой аргумент или чьи строки не содержат какого-либо из ключей, отклоняется при сохранении связи с указанием причины.
- **Одно целое.** Представление и связь несут id набора, и менять или выводить из обращения их можно только как набор. Страница Relationships предлагает на связи **Change code resolver** и **Retire code resolver**. Правка или удаление любого из них на его собственной странице отклоняется с названием набора. Вывод набора из обращения выводит оба, а их имена остаются занятыми.

#### Постепенное сохранение совпадений: `@change` {: #code-resolver-change }

По умолчанию каждое обновление снова запускает резолвер и заменяет все совпадения. Когда это слишком дорого, добавьте вторую функцию в тот же источник с тегом `@change`. Тогда Provisa запрашивает у неё только совпадения, изменившиеся с прошлого запуска.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int


    @dataclass
    class Region:
        id: int


    @dataclass
    class Changed:
        store_id: int
        region_id: int
        removed: bool
        seq: int


    def store_regions_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``.

        @change table=store_regions
        @change key=store_id,region_id
        @change removed=removed
        @change cursor=seq
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import change
    from provisa_services import TableRef


    @dataclass
    class Store:
        id: int


    @dataclass
    class Region:
        id: int


    @dataclass
    class Changed:
        store_id: int
        region_id: int
        removed: bool
        seq: int


    @change(table="store_regions", key=["store_id", "region_id"], removed="removed", cursor="seq")
    def store_regions_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``."""
        ...
    ```

Собственные `Store` и `Region` функции называют только ключевые столбцы, которые она читает.

Четыре строки тегов задают то, что знаете только вы.

| Строка | Задаёт |
|---|---|
| `table=` | Посадочную таблицу, которую эта функция поддерживает свежей. Для резолвера кода это id, который вы дали набору. |
| `key=` | Столбцы, идентифицирующие одно совпадение, через запятую. |
| `removed=` | Столбец, истинный, когда совпадение больше не действует. |
| `cursor=` | Столбец, значение которого упорядочивает изменения. |

Функция принимает две таблицы резолвера и ещё один параметр — курсор. Provisa передаёт наибольшее значение курсора, которое сохранила после последнего успешного запуска. Ваша функция возвращает совпадения, изменившиеся после него. Provisa добавляет или обновляет каждую возвращённую строку по её ключу и удаляет ключ строки, чей столбец removed истинен. Функция никогда не узнаёт, где хранятся совпадения.

При первом запуске и при каждой полной перестройке Provisa не передаёт курсор, и ваша функция возвращает каждое совпадение. Одна функция обслуживает оба случая, поэтому напишите ветку без курсора так, чтобы она возвращала полный результат.

Включите это в форме резолвера кода на странице Relationships. Отметьте **Keep matches incrementally**, затем задайте **Whole rebuild every (seconds)**. Интервал обязателен. Полная перестройка исправляет всё, что пропустили изменения, и Provisa не сохранит настройку без него. Полное обновление представления администратором — тоже полная перестройка.

У представления, которое вы определяете сами над кодовой командой, та же настройка находится на вкладке **Load** как **Incremental maintenance** со своим **Whole rebuild every (seconds)**.

- **Недоступно без `@change`.** Когда источник резолвера не объявляет функцию `@change` для таблицы, отметка отключена, а значок справки об этом говорит. Сохранение, включающее её другим путём, например через API, отклоняется с той же причиной.
- **Выключено значит целиком.** При выключенной настройке каждое обновление запускает собственную функцию резолвера, а `@change` никогда не вызывается.
- **Отклонённые результаты.** Обновление завершается сбоем, ничего не применяет и сохраняет прежний курсор, когда в возвращённой строке нет ключевого столбца, когда ключ встречается дважды в одном результате или когда возвращённый курсор раньше сохранённого. Последняя ошибка представления называет функцию и дефект строки.

### Откуда берётся код {: #where-the-code-comes-from }

- **Пакет.** Пакет npm для Node, пакет PyPI для Python или модуль Go для Go, точной версии (у модуля Go это `v1.2.0`).
- **Репозиторий Git.** Полный 40-символьный коммит, с подкаталогом, если код не в корне.
- **Загрузка.** `.zip`, `.tgz` или `.tar.gz` с кодом.
- **Папка на вашей машине.** **Choose folder** упаковывает папку в zip в вашем браузере, исключая `node_modules`, `.venv`, `__pycache__` и `.git`, и загружает её как архив источника. В браузере, который может хранить папку (Chrome, Edge), **Save** упаковывает и отправляет её снова; другой браузер снова спросит у вас папку.
- **Каталог на сервере.** В установке с одной организацией — каталог в числе тех, что разрешил оператор. Он читается на месте, поэтому правку прочитает следующий запрос. Сервер с многими организациями его отклоняет.

Каждое происхождение, кроме каталога сервера, закреплено, поэтому источник выполняет в точности то, что было сохранено.

- **Модуль входа.** Когда у кода на Python больше одного модуля верхнего уровня, назовите тот, с которого входить.
- **Пакет.** Код на Go — это модуль; его функции — функции одного пакета, корневого пакета модуля, если вы не назовёте другой по его каталогу (`feeds`).
- **Открыть в VS Code.** Каталог сервера открывается в вашем установленном VS Code; происхождение Git открывается на своём коммите на vscode.dev. У пакета или загрузки такой ссылки нет.

### Установка зависимостей {: #installing-dependencies }

Коду с зависимостями нужен файл блокировки, и каждая установка точно ему следует. Без него пакет, объявляющий зависимости, отклоняется, и отказ говорит добавить его.

| Среда выполнения | Файл блокировки |
|---|---|
| Node.js | `package-lock.json` или `npm-shrinkwrap.json` |
| Bun | `bun.lock` или `bun.lockb` |
| Deno | `deno.lock` |
| Python | `uv.lock` (с его `pyproject.toml`), `pylock.toml` или `requirements.txt` с `--hash` в каждой строке |
| Go | `go.sum` |

- **Свой или предоставленный.** Код, несущий собственный файл блокировки, устанавливается по нему: репозиторий Git, загрузка или папка с ним, либо пакет npm, автор которого опубликовал `npm-shrinkwrap.json` (npm никогда не публикует `package-lock.json`). Большинство пакетов npm и пакеты Python из PyPI его не несут, поэтому предоставьте файл блокировки рядом с ними.
- **Почему это важно.** Без него две установки одного и того же кода могут различаться, а тест, проходящий сегодня, может упасть завтра из-за новой версии зависимости.
- **Собранный образ уже зафиксирован.** Когда вы [соберёте образ источника](#running-on-a-remote-host), его зависимости внутри него. Файл блокировки важен для режима dev и для каждой новой сборки.
- **Без скриптов установки.** npm устанавливает с `--ignore-scripts`, а Python устанавливает только колёса, никогда не собирая из исходного дистрибутива. Go не выполняет код при загрузке модулей, и каждый модуль проверяется по `go.sum` кода; не покрытый им модуль отклоняется по имени.
- **Ваши реестры.** Пакеты берутся из собственных реестров npm, индексов PyPI, прокси модулей Go и хостов Git вашей организации, вводимых один раз в **Admin → Package registries**. Публичному реестру npm, PyPI и прокси модулей Go запись не нужна. См. [Реестры пакетов](package-registries.md).
- **Кешируется.** Установка кешируется по хешу содержимого кода, поэтому один и тот же код устанавливается один раз.

Форма источника показывает ссылку на раздел справочника по выбранному вами языку: Python, Node, Go, Rust или Spark. Ссылка открывается на странице Docs внутри приложения на этом разделе.

### Node {: #node }

- Код Node выполняется на Node.js, Bun или Deno, на выбор.
- Теги пишутся в JSDoc, а типы берутся из TypeScript.

Оцениваемый счёт на TypeScript:

=== "JSDoc"

    ```typescript
    export interface Risk {
      score: number;
      reasons: string[];
    }

    export interface RiskInputs {
      account_id: string;
    }

    /** Churn risk of one account.
     * @table
     */
    export async function churnRisk(inputs: RiskInputs): Promise<Risk[]> {
      return [{ score: 0.82, reasons: ["no logins in 30 days"] }];
    }
    ```

=== "SDK"

    ```typescript
    import { table } from "@provisa/sdk";

    export interface Risk {
      score: number;
      reasons: string[];
    }

    export interface RiskInputs {
      account_id: string;
    }

    /** Churn risk of one account. */
    export const churnRisk = table(async function churnRisk(inputs: RiskInputs): Promise<Risk[]> {
      return [{ score: 0.82, reasons: ["no logins in 30 days"] }];
    });
    ```

    Каждая обёртка возвращает переданную ей функцию. Её тип несёт тег, и это всё, что от него сохраняют объявления, поэтому экспорт — `const`.

Пакетный `churnScore` на TypeScript:

=== "JSDoc"

    ```typescript
    import type { ReadContext } from "@provisa/services";

    declare function predict(rows: object[]): Promise<number[]>; // your model client

    export interface ScoreInputs {
      customer_id?: string;
      plan?: string;
      region?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch.
     * @table
     * @loader
     */
    export async function churnScore(
      { customer_id = "", plan = "basic", region = "US" }: ScoreInputs,
      context: ReadContext,
    ): Promise<Score[] | Record<string, Score[]>> {
      const keys = context.keys ?? { "": { customer_id, plan, region } };
      const rows = Object.entries(keys).map(([h, key]) => ({
        h,
        customer_id: String(key.customer_id),
        plan: String(key.plan ?? "basic"),
        region: String(key.region ?? "US"),
      }));
      const scores = await predict(rows); // one call for the whole batch
      const out: Record<string, Score[]> = Object.fromEntries(
        rows.map((row, i) => [row.h, [{ customer_id: row.customer_id, score: scores[i] }]]),
      );
      // A loader call returns the hash of each key to its rows; a single call returns the rows.
      return context.keys ? out : out[""];
    }
    ```

=== "SDK"

    ```typescript
    import { table, type ReadContext } from "@provisa/sdk";

    declare function predict(rows: object[]): Promise<number[]>; // your model client

    export interface ScoreInputs {
      customer_id?: string;
      plan?: string;
      region?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch. */
    export const churnScore = table(
      async function churnScore(
        { customer_id = "", plan = "basic", region = "US" }: ScoreInputs,
        context: ReadContext,
      ): Promise<Score[] | Record<string, Score[]>> {
        const keys = context.keys ?? { "": { customer_id, plan, region } };
        const rows = Object.entries(keys).map(([h, key]) => ({
          h,
          customer_id: String(key.customer_id),
          plan: String(key.plan ?? "basic"),
          region: String(key.region ?? "US"),
        }));
        const scores = await predict(rows); // one call for the whole batch
        const out: Record<string, Score[]> = Object.fromEntries(
          rows.map((row, i) => [row.h, [{ customer_id: row.customer_id, score: scores[i] }]]),
        );
        // A loader call returns the hash of each key to its rows; a single call returns the rows.
        return context.keys ? out : out[""];
      },
      { loader: true },
    );
    ```

    `{ loader: 100 }` — это `@loader 100`.

### Go {: #go }

- Код Go выполняется как одна программа: Provisa компилирует ваш пакет в свой хост один раз для каждой версии кода с закреплённым набором инструментов Go (1.27.3). `go.mod`, требующий более новый Go, отклоняется.
- Теги пишутся в комментарии документации, каждый на своей строке, а типы берутся из сигнатуры функции. Экспортируемая функция предлагается; метод или неэкспортируемая функция — нет.
- Функция принимает первым необязательный `context.Context`, отменяемый, когда чтение прекращается, затем одну структуру своих входов, затем контекст чтения — `provisa_services.ReadContext`. Любой из трёх можно опустить. Поле-указатель входов — необязательный вход; любое другое поле обязательно.
- Поле называется так, как его называет `encoding/json`: по его тегу `json`, иначе по имени в Go.
- `@table` возвращает `[]T`, `([]T, error)`, `iter.Seq[T]` или `iter.Seq2[T, error]`. `@stream` возвращает `iter.Seq2[T, error]`; строка, выданная с ошибкой, завершает поток этой ошибкой.
- Тип `string` с собственными константами — это перечисление из них; `time.Time` — метка времени.
- `@loader` принимает контекст чтения и возвращает `map[string][]T`, хеш каждого полученного ключа к строкам этого ключа, с ошибкой или без. В Go нет объединения списка и словаря, поэтому чтение, не являющееся соединением, не даёт ключей, и строки загрузчика — это строки каждого ключа, на который он отвечает.
- `@discover` для Go не предлагается: он читается только из источника кода на Python.

Оцениваемый счёт на Go:

=== "Doc comment"

    ```go
    package scoring

    import "context"

    type Risk struct {
    	Score   float64  `json:"score"`
    	Reasons []string `json:"reasons"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    //
    // @table
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82, Reasons: []string{"no logins in 30 days"}}}, nil
    }
    ```

=== "SDK"

    ```go
    package scoring

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    type Risk struct {
    	Score   float64  `json:"score"`
    	Reasons []string `json:"reasons"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82, Reasons: []string{"no logins in 30 days"}}}, nil
    }

    var _ = provisa.Table[RiskInputs, Risk](ChurnRisk)
    ```

Вкладка SDK регистрирует функцию через `provisa.dev/sdk/go`, обычный модуль, который требует ваш `go.mod` и закрепляет `go.sum`. Регистрация — это `var _ =` уровня пакета, значение которого называет экспортируемую функцию верхнего уровня пакета; Provisa читает её как теги, которые она представляет, под каким бы именем ни импортировался пакет:

| Регистрация | Тег |
|---|---|
| `provisa.Table[I, R](F)`, `provisa.Stream[I, R](F)` | `@table`, `@stream` |
| `provisa.Command(F)`, `provisa.Query(F)`, `provisa.Columns(F)` | `@command`, `@query`, `@columns` |
| `provisa.OnStart(F)`, `provisa.OnStop(F)`, `provisa.Health(F)` | `@on-start`, `@on-stop`, `@health` |
| `provisa.Change(F, "t", []string{"k"}, "removed", "seq")` | `@change table=t`, `key=k`, `removed=removed`, `cursor=seq` |
| опция `provisa.Requires("NAME")`, `provisa.Requires("NAME", provisa.Secret)` | `@requires NAME`, `@requires NAME:secret` |
| опция таблицы `provisa.Loader()`, `provisa.Loader(N)` | `@loader`, `@loader N` |
| опция команды `provisa.Insert("t")`, `provisa.Update("t")`, `provisa.Delete("t")` | `@insert t`, `@update t`, `@delete t` |

- `I` — структура входов, `provisa.NoInputs`, когда функция их не принимает, а `R` — строка. Go не выводит ни то, ни другое через ограничения SDK, поэтому вы пишете их сами.
- Компилятор проверяет сигнатуру функции `Table`, `Stream`, `OnStart`, `OnStop` или `Health` по правилам её тега. Команда, запрос, преобразование столбцов или функция изменения может принимать любые параметры, поэтому Provisa проверяет их, когда читает код.
- Аргументы каждой опции — константы. Регистрация, называющая замыкание, метод или переменную, опция, не являющаяся константой, и вызов SDK вне регистрации уровня пакета отклоняются с указанием каждого.
- `provisa.TableRef[Row]` — таблица, которую принимает команда или запрос. Источник с комментариями документации вместо этого объявляет собственный обобщённый тип `TableRef`; Provisa знает любой из них по имени.
- Псевдонимы столбцов `provisa.Text`, `BigInt`, `Double`, `Boolean`, `Timestamp` и `Json` — это типы Go, которые они называют.
- `provisa.ReadContext` — контекст чтения, который принимает запись через SDK, то же, что `provisa_services.ReadContext`; Provisa принимает у функции любой из них.

### Rust {: #rust }

- Код Rust — это библиотечный крейт. Provisa компилирует ваш крейт в свой хост один раз для каждой версии кода с закреплённым набором инструментов Rust. `rust-version` новее этого набора отклоняется.
- Теги пишутся в комментарии документации `///`, каждый на своей строке, а типы берутся из сигнатуры функции. `pub fn` в корне крейта предлагается; функция в модуле или не `pub` — нет.
- Функция `@table` или `@stream` ничего не принимает, принимает одну структуру своих входов, свой контекст чтения либо свои входы, а затем контекст чтения. Поле `Option` — необязательный вход; любое другое поле обязательно. Команда принимает свои параметры по значению, никогда не по ссылке.
- Контекст чтения — структура, которую вы объявляете и называете `ReadContext`, с теми полями [контекста чтения](#read-context), которые вы читаете. Provisa знает её по имени и передаёт ей контекст, который из неё делает serde.
- Поле называется так, как его называет serde: читаются `rename`, `rename_all`, `skip`, `flatten` и `default`.
- `@table` возвращает `Vec<T>` или `impl Iterator<Item = T>`. `@stream` возвращает итератор; элемент, являющийся `Result`, завершает поток своей ошибкой. Завершающий `Result<T, E>` — способ, которым функция терпит неудачу.
- Перечисление из вариантов-единиц — это перечисление их имён. `DateTime` из chrono — метка времени, `NaiveDate` — дата, `Decimal` из rust_decimal — numeric, а `Value` из serde_json — json.
- Функция не является ни `async`, ни обобщённой.
- `@loader` возвращает словарь от хеша каждого ключа к строкам этого ключа, `HashMap<String, Vec<T>>` или `BTreeMap`. Чтение таблицы, не являющееся соединением, не даёт ключей, и Provisa берёт строки каждого ключа, на который отвечает функция.
- `@discover` читается только из источника кода на Python.

Оцениваемый счёт на Rust:

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize)]
    pub struct Risk {
        pub score: f64,
        pub reasons: Vec<String>,
    }

    #[derive(Deserialize)]
    pub struct RiskInputs {
        pub account_id: String,
    }

    /// The churn risk of one account.
    ///
    /// @table
    pub fn churn_risk(inputs: RiskInputs) -> Result<Vec<Risk>, String> {
        let _ = inputs.account_id;
        Ok(vec![Risk { score: 0.82, reasons: vec!["no logins in 30 days".into()] }])
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize)]
    pub struct Risk {
        pub score: f64,
        pub reasons: Vec<String>,
    }

    #[derive(Deserialize)]
    pub struct RiskInputs {
        pub account_id: String,
    }

    /// The churn risk of one account.
    pub fn churn_risk(inputs: RiskInputs) -> Result<Vec<Risk>, String> {
        let _ = inputs.account_id;
        Ok(vec![Risk { score: 0.82, reasons: vec!["no logins in 30 days".into()] }])
    }

    provisa_sdk::table!(churn_risk);
    ```

Вкладка SDK регистрирует функцию через крейт `provisa-sdk`, обычную зависимость в вашем `Cargo.toml` без собственных зависимостей. Регистрация — макрос, вызываемый в корне крейта и называющий `pub fn` в корне крейта. Provisa читает её как теги, которые она представляет:

| Регистрация | Тег |
|---|---|
| `table!(f)`, `stream!(f)` | `@table`, `@stream` |
| `command!(f)`, `query!(f)`, `columns!(f)` | `@command`, `@query`, `@columns` |
| `on_start!(f)`, `on_stop!(f)`, `health!(f)` | `@on-start`, `@on-stop`, `@health` |
| `change!(f, table = "t", key = ["k"], removed = "r", cursor = "c")` | `@change table=t`, `key=k`, `removed=r`, `cursor=c` |
| опция `requires = "NAME"`, `secret = "NAME"` | `@requires NAME`, `@requires NAME:secret` |
| опция команды `insert = "t"`, `update = "t"`, `delete = "t"` | `@insert t`, `@update t`, `@delete t` |
| опция таблицы `loader = true`, `loader = N` | `@loader`, `@loader N` |

- Provisa узнаёт регистрацию по её пути: `provisa_sdk::table!`, имя, которое ваш `Cargo.toml` даёт зависимости (`p = { package = "provisa-sdk", ... }` делает его `p::table!`), `use provisa_sdk as p;` в корне или имя, которое приносит корневой `use provisa_sdk::{table}` или `use provisa_sdk::*`. Собственный `use` модуля не отслеживается.
- Компилятор проверяет сигнатуру функции `table!`, `stream!`, `columns!`, `on_start!`, `on_stop!` или `health!` по правилам её тега и то, что каждая опция — из тех, что принимает её регистрация. Ваш `ReadContext` — ваш собственный тип, поэтому Provisa проверяет, что функция чтения принимает его после своих входов, когда читает код. Команда, запрос или функция изменения может принимать любые параметры, поэтому Provisa проверяет их, когда читает код.
- Значение каждой опции — литерал. Регистрация, называющая что-либо кроме функции по её имени, опция, не являющаяся литералом, и макрос SDK, вызванный внутри модуля или функции, отклоняются с указанием каждого.
- Псевдонимы `Rows<T>`, `Batch<T>` и `Results<T>` — это `Vec<T>`, а `Stream<T>` — `Box<dyn Iterator<Item = T>>`. Псевдонимы столбцов `Text`, `BigInt`, `Double` и `Boolean` — это `String`, `i64`, `f64` и `bool`.
- В SDK нет `TableRef` и `ReadContext`: хост декодирует каждый аргумент и контекст чтения через serde, а у SDK нет зависимости от serde. Объявите собственный обобщённый тип `TableRef` и собственный `ReadContext`, как это делает источник с комментариями документации; Provisa знает каждый по имени.

## Развёртывание {: #deployment }

### Режим dev и рабочие процессы {: #workers }

По умолчанию источник выполняется на сервере Provisa; это режим dev.

- Ваш код выполняется в собственном рабочем процессе, по одному на источник и версию его кода в каждом процессе Provisa, запускаемом при первом вызове.
- Рабочий процесс, который падает, обрывает вызовы в полёте, называя источник и функцию. Следующий вызов запускает новый.
- Вызов отменяется, когда проходит срок запроса. Рабочему процессу говорят остановить его, а ожидающий запрос освобождается сразу.

### Чтение таблицы {: #reading-a-table }

Как чтение доходит до вашей функции, зависит от того, что ещё оно читает:

- **Чтение только таблиц одного источника кода** идёт прямо к вашей функции. Ничего не размещается. Provisa вызывает её со входами чтения и его контекстом чтения и применяет всю инструкцию к возвращённым строкам.
- **Чтение, соединяющее другие таблицы**, — дело движка федерации. Таблица источника в режиме dev для него размещается. Ваша функция получает входы чтения и пустой контекст и возвращает для них всю таблицу, которая хранится под этими входами в течение TTL кеша таблицы.
- **Таблица собранного источника** в таком соединении читается вживую с её удалённого хоста, который движок подключает как каталог Postgres. Хост передаёт вашей функции контекст чтения той части инструкции, которую движок ему отправляет. Она размещается вместо этого, когда её источник реплицируется или имеет нижнюю границу, когда таблица хранится постоянно, когда она объявляет TTL размещения больше 0 или на движке, не способном подключить хост.

В любом случае видимость, маски и правила строк применяются к строкам, как для любой таблицы. Аргументы вы передаёте так же, как любой параметр таблицы: условия `_nf_` в SQL, аргументы полей в GraphQL.

### Запуск на удалённом хосте {: #running-on-a-remote-host }

Когда вашему коду нужна машина, которой не является сервер, например с GPU или хост в другой сети, соберите его образ и запустите там. Тогда источник работает в собранном режиме, а его таблицы, права и читатели остаются теми же.

**Соберите образ.**

- Сначала сохраните источник в режиме dev, чтобы его код был прочитан и закреплён.
- В разделе **Remote host** его формы выберите архитектуру (Linux x86-64 или ARM64) и куда идёт образ: в один из реестров контейнеров вашей организации (**Admin → Container registries**) или на скачивание.
- Provisa собирает образ сама, на минимальной базе, без демона Docker: код с закреплённым хешем, его зависимости, установленные для этой платформы по файлу блокировки через ваши реестры пакетов, закреплённая среда выполнения и программа удалённого хоста. Ничто в образе не выполняется во время сборки.
- Тег образа несёт хеш кода и версию Provisa, а его метки называют среду выполнения, хеш кода и экспорты.

**Запустите его.** Форма показывает сервис compose для образа. Сначала загрузите скачанный образ командой `docker load -i <file>`. Контейнер слушает порт 7443 и хранит свою идентичность на своём томе. Порт хоста вы выбираете через `PROVISA_HOST_PORT`; без него сервис не запустится.

```yaml
services:
  provisa-code-rates:
    image: ghcr.io/example/provisa-code-rates:3f9a1c2e7b40-0.1.0
    restart: unless-stopped
    ports:
      - "${PROVISA_HOST_PORT:?set PROVISA_HOST_PORT to a free port on this host}:7443"
    volumes:
      - provisa-code-rates-state:/var/lib/provisa
      - provisa-code-rates-spill:/var/lib/provisa-spill
volumes:
  provisa-code-rates-state: {}
  # Size this volume to codesource.duckdb_spill_cap_mb with the platform's quota
  # (Kubernetes ephemeral-storage or an emptyDir sizeLimit, an xfs project quota, or a
  # volume driver's size option). Without a quota the disk the image spills to is not
  # bounded.
  provisa-code-rates-spill: {}
```

При первом запуске контейнер печатает в своём журнале строку, начинающуюся с `pairing code:`.

**Его память и диск.** Контейнер отвечает на каждую инструкцию встроенным DuckDB, ограниченным тремя настройками: `codesource.duckdb_memory_mb`, `codesource.duckdb_threads` и `codesource.duckdb_spill_cap_mb`. Provisa передаёт их контейнеру при сопряжении и с каждым вызовом, а контейнер хранит последние на своём томе состояния, поэтому после перезапуска он снова ограничен. Инструкция, которой нужно больше памяти, сбрасывает данные на том сброса. Предел действует, только когда вы задаёте этому тому размер по квоте вашей платформы. Инструкция, заполняющая том, отклоняется, и отказ называет `codesource.duckdb_spill_cap_mb`. Источник в режиме dev выполняет свои инструкции в собственном DuckDB Provisa, с теми же памятью и потоками, и сбрасывает данные в каталог данных без ограничения.

**Подключите его.**

- В форме введите хост, по которому Provisa достигает контейнера, опубликованный вами порт и код сопряжения. В общей сети Docker или в Kubernetes введите имя контейнера или Service и 7443, ничего не публикуя.
- Provisa сопрягается с контейнером по взаимному TLS. Код используется один раз; с тех пор каждая сторона принимает только другую.
- Provisa проверяет, что контейнер выполняет код источника и предлагает его экспорты, затем переключает источник в собранный режим.
- Каждый процесс Provisa держит собственные 8 подключений к хосту, по одному на каждый одновременно выполняемый вызов, и подключается заново, если хост перестаёт отвечать. Пока он не отвечает, чтение таблиц источника завершается ошибкой, называющей хост.

**Если код меняется.**

- Контейнер, вернувшийся с другим кодом, отклоняется, пока стюард не проверит код и не закрепит его заново из формы.
- Чтобы изменить сам код, переключите источник обратно в dev, сохраните новый код и соберите снова.

### Сервисы Provisa {: #provisas-services }

Ваш код может импортировать один модуль, который Provisa всегда предоставляет на сервере: `provisa_services` в Python и Go, `@provisa/services` в Node.js, Bun и Deno. Устанавливать ничего не нужно, и его нет ни в одном реестре пакетов. Вне Provisa он не существует, поэтому ваши тесты подменяют его.

```python
import provisa_services as ps

region = ps.settings.get("region")
rates = ps.cache.get("rates") or fetch_rates()
ps.cache.set("rates", rates, ttl=3600)
```

```typescript
import { settings, cache } from "@provisa/services";

const region = await settings.get("region");
const rates = (await cache.get("rates")) ?? (await fetchRates());
await cache.set("rates", rates, 3600);
```

```go
import ps "provisa_services"

func Rates(ctx context.Context, in RatesInputs) ([]Rate, error) {
	region, err := ps.Settings.Get(ctx, "region")
	if err != nil {
		return nil, err
	}
	cached, err := ps.Cache.Get(ctx, "rates")
	// ...
	err = ps.Cache.Set(ctx, "rates", rates, 3600)
	// ...
}
```

В Go вызовы называются так же, с заглавной буквы (`ps.Cache.Set`, `ps.HTTP.Get`, `ps.LLM.BaseURL`, `ps.DQ.Dataset`, `ps.Log`, `ps.Audit`), и каждый возвращает `error` последним. Каждый вызов, кроме `ps.LLM.BaseURL`, принимает первым `context.Context`: дайте своей функции ведущий `context.Context` и передавайте именно его, потому что он связывает вызов с запросом, который обслуживает ваш код. Вашему `go.mod` не нужно называть модуль. Чтобы компилировать вне Provisa, направьте его на собственную подмену через `replace provisa_services => ./mock`; на сервере его место занимает модуль Provisa.

| Вызов | Что делает |
|---|---|
| `secrets.get(name)` | Один из объявленных секретов источника, читаемый из хранилища сейчас. См. [Секреты](#secrets). |
| `settings.get(name, default)`, `settings.all()` | Настройки источника из **Settings** его формы, которые стюард может менять, не меняя код. Отсутствующая настройка без значения по умолчанию вызывает исключение. |
| `cache.get(key, default)`, `cache.set(key, value, ttl)`, `cache.delete(key)` | Собственный кеш источника, общий для каждого его рабочего процесса. Значение — всё, что может хранить JSON, до 1 МБ, хранится `ttl` секунд или до замены. |
| `vectors.upsert(items, model)`, `vectors.search(query, k, model)`, `vectors.embed(texts, model)`, `vectors.delete(ids)` | Собственная векторная коллекция источника для его собственных справочных данных. Элемент имеет `id` и `text` или `vector`; текст встраивается одной из векторных моделей вашей организации. Она не может искать по вашим управляемым таблицам, чьи данные доходят до кода только как параметры. |
| `http.get(url)`, `http.post(url, ...)` | Выборка, которую Provisa делает для кода через исходящий прокси развёртывания и его центры сертификации. Хост должен быть в списке разрешённых исходящего трафика, а каждая выборка записывается в журнал аудита. |
| `llm.chat(model, messages)`, `llm.embeddings(model, input)`, `llm.base_url()` (`llm.baseUrl()` в JavaScript) | Сервис LLM Provisa. См. [Вызов модели](#calling-a-model). |
| `dq.dataset(name)`, `dq.product(id)` | Качество данных набора (`domain.table` или id его таблицы) или продукта данных в том виде, в каком его показывает домен meta роли запроса, который обслуживает ваш код. Для набора: таблицы-проверяющие, сканирующие его, каждая с описанием, контрактом, назначенным продуктом и последним запуском (его исходом, временем и проваленными проверками), и его профили с последним запуском каждого. Для продукта: его обещания, ожидания, проверки партнёров и сироты. |
| `log(message, level, fields)`, `metric(name, value, kind, attributes)` | Строка журнала и точка метрики с именем `code_source.<name>`, привязанные к запросу, который обслуживает ваш код. |

- Вызов, который сервис отклоняет, вызывает `ServiceError`, называющий сервис и объясняющий причину.
- Сервисы отвечают коду, выполняемому на сервере Provisa. На удалённом хосте каждый вызов вызывает исключение.

#### Секреты {: #secrets }

Ключ для платного API принадлежит хранилищу вашей организации, а не коду.

- В разделе **Secrets** формы источника выберите секреты организации, которые код может читать. В файле конфигурации перечислите их в сопоставлении источника:

    ```yaml
    mapping:
      secrets: [openrouter]
    ```

- Имя само по себе — секрет организации с этим именем. Чтобы вместо этого читать переменную окружения развёртывания, задайте ссылку: `secrets: {openrouter: "${env:OPENROUTER_API_KEY}"}`.
- Список ссылается на хранилище и никогда не копирует значение, поэтому конфигурация, называющая секрет, который никто ещё не сохранил, всё равно загружается.

Ваш код читает секрет через `secrets.get(name)` или прямо из `$PROVISA_SERVICES/secrets/<name>`:

```python
import os, urllib.request
key = urllib.request.urlopen(f"{os.environ['PROVISA_SERVICES']}/secrets/openrouter").read().decode()
```

```typescript
const key = await (await fetch(`${process.env.PROVISA_SERVICES}/secrets/openrouter`)).text();
```

- `PROVISA_SERVICES` — единственная переменная окружения, которую получает ваш код. Запрос идёт через тот же исходящий прокси, что и остальной его трафик, и прокси отвечает на него сам; ничто другое в Provisa таким путём недостижимо.
- Адрес несёт токен, которым обладает только рабочий процесс этого источника. Он читает только имена, перечисленные источником, и перестаёт работать, когда рабочий процесс останавливается.
- Каждое чтение разрешает секрет в хранилище в этот момент, поэтому ротированный секрет вступает в силу при следующем чтении.
- Имя, которого нет в списке источника, отклоняется, как и секрет, который не удаётся разрешить. Отказ называет секрет, но никогда не его значение.
- Каждое чтение записывается в журнал аудита организации с источником, именем и временем. Никакое значение никогда не записывается в журнал.
- Хост, на котором находится API, всё равно должен быть в списке разрешённых исходящего трафика.

#### Вызов модели {: #calling-a-model }

Ваш код может вызывать языковую модель через Provisa, не храня ключ поставщика. `$PROVISA_SERVICES/llm/v1` — конечная точка, совместимая с OpenAI, поэтому работает любой SDK OpenAI с базовым URL, направленным туда. Адрес и есть учётные данные, поэтому ключом, который просит SDK, может быть любой текст.

```python
import os
from openai import OpenAI

client = OpenAI(base_url=f"{os.environ['PROVISA_SERVICES']}/llm/v1", api_key="unused")
reply = client.chat.completions.create(
    model="provisa:sql_generation",
    messages=[{"role": "user", "content": "Summarise this account's last quarter."}],
)
```

```typescript
import OpenAI from "openai";

const client = new OpenAI({ baseURL: `${process.env.PROVISA_SERVICES}/llm/v1`, apiKey: "unused" });
const reply = await client.chat.completions.create({
  model: "provisa:sql_generation",
  messages: [{ role: "user", content: "Summarise this account's last quarter." }],
});
```

- **По роли.** Назовите модель как `provisa:<role>`, и вы получите ту модель, которую ваша организация назначает этой роли в **Admin → AI Models**; она следует этому выбору, когда администратор его меняет. Вы можете также назвать модель напрямую, когда она назначена роли.
- **Эмбеддинги.** `$PROVISA_SERVICES/llm/v1/embeddings` принимает любую из векторных моделей вашей организации.
- Любая другая модель отклоняется.
- Вызов уходит через собственных поставщиков, конечные точки и ключи вашей организации, а то, что он отправляет, сначала проходит правила редактирования Provisa.
- Потоковая передача не предлагается. Отправляйте `stream: false`, это значение по умолчанию.

## Защитные механизмы {: #safeguards }

### Песочница {: #the-sandbox }

- Ваш код выполняется в собственном рабочем процессе, в песочнице. Он может читать свой установленный код и ничего больше на диске.
- Он может обращаться только к хостам из списка разрешённых исходящего трафика развёртывания, через прокси, который запускает Provisa, и никогда к собственным портам Provisa.
- Хост, не способный предоставить песочницу, отказывается запускать рабочий процесс и называет недостающее; код никогда не выполняется без ограничений. В Windows источники кода отклоняются.
- На удалённом хосте границей исходящего трафика кода служит сетевая политика контейнера. Список разрешённых исходящего трафика сервера применяется к режиму dev.

### Отказы {: #refusals }

Каждое из этого отклоняется, где возможно — до запуска вашего кода:

- Неизвестный тег или тип, который Provisa не может сопоставить, все проблемы функции сразу.
- Чтение, пропускающее обязательный параметр.
- Функция `@table` или `@stream`, параметры которой не `(inputs, context)`, и объявление `@loader`, которое она не может принять.
- Запись в кодовую таблицу без привязанной к ней команды, обновление или удаление таблицы без первичного ключа и две команды, подходящие одной операции, без тега между ними.
- Пакет с зависимостями и без файла блокировки.
- Каталог сервера вне разрешённых или на сервере с многими организациями.
- Удалённый хост, выполняющий другой код, чем тот, к которому закреплён источник.
- Секрет, которого нет в списке источника, недопустимая модель, вызов сервиса, на который сервис не ответит.

### Учёт и лимиты {: #metering }

- Каждый вызов модели записывается для источника, с моделью, её токенами и стоимостью по записи модели в **Polly model prices**, и пишется в журнал аудита организации.
- Чтобы ограничить расходы источника, задайте **LLM monthly cap** в его форме, в USD. В файле конфигурации он идёт в сопоставление:

    ```yaml
    mapping:
      llm: {cap_usd: 20}
    ```

- Источник с лимитом может вызывать только модели, у которых там есть цена.
- Как только его расходы за месяц (UTC) достигают лимита, его вызовы отклоняются до смены месяца. Вызовы, уже идущие в момент достижения лимита, всё равно завершаются, поэтому месяц может закончиться чуть выше лимита.

### Управление результатами {: #governance }

- Строки вашей функции проверяются по столбцам таблицы.
- Затем к ним для каждого читателя применяются видимость, маски и правила строк, как для любой таблицы.
- Ваш код видит данные управляемой таблицы только как параметры, которые даёт ему чтение.

### Трассировка {: #tracing }

- Каждый вызов вашего кода трассируется как часть запроса, который его вызвал: функция, её вид, сколько аргументов она получила (никогда не их значения), возвращённые строки и пакеты, длительность и CPU рабочего процесса.
- Каждый вызов сервиса трассируется так же.
- При обычной детализации трассировки эти факты находятся на спане запроса; при детализации debug каждый вызов — отдельный спан.
- Если ваш код использует OpenTelemetry, его спаны входят в ту же трассировку.

## Справочник по языкам {: #language-reference }

Справочник каждого языка перечисляет каждую аннотацию, декоратор, макрос и тип, которые могут использовать его резолверы, с примером.

### Справочник Python {: #python-reference }

Резолвер на Python — это модуль, функции которого несут теги в docstring. Ничего от Provisa не импортируйте, если вам не нужны контекст чтения, `TableRef` или необязательный SDK.

#### Теги

Пишите каждый тег на отдельной строке внутри docstring функции или используйте декоратор `provisa_sdk`, который добавляет ту же строку в docstring за вас.

**`@table`**

Функция возвращает строки таблицы как любой итерируемый объект: список, генератор или асинхронный итерируемый объект. Столбцы берутся из полей возвращаемого типа.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Region:
        code: str
        name: str


    def regions() -> list[Region]:
        """Sales regions.

        @table
        """
        return [Region(code="emea", name="Europe, Middle East and Africa")]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class Region:
        code: str
        name: str


    @table
    def regions() -> list[Region]:
        """Sales regions."""
        return [Region(code="emea", name="Europe, Middle East and Africa")]
    ```

**`@table tags=a,b,c`**

`@table`, таблица которого регистрируется с тегами `a`, `b` и `c` (см. [Теги таблицы](#table-tags)).

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran.

        @table tags=technical
        """
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table


    @dataclass
    class AuditRow:
        load_id: str
        rows: int


    @table(tags=["technical"])
    def load_audit() -> list[AuditRow]:
        """Each load the pipeline ran."""
        return [AuditRow(load_id="2026-12-01", rows=1200)]
    ```

**`@loader` / `@loader N`**

Помечает функцию `@table` как пакетный загрузчик. Provisa вызывает её один раз на пакет ключей соединения и передаёт ключи в контексте чтения. С `@loader N` каждый пакет содержит не более `N` ключей.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None


    @dataclass
    class Score:
        customer_id: str
        score: float


    def churn_score(inputs: ScoreInputs, context: ReadContext) -> list[Score] | dict[str, list[Score]]:
        """@table
        @loader
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import table
    from provisa_services import ReadContext


    @dataclass
    class ScoreInputs:
        customer_id: str | None = None


    @dataclass
    class Score:
        customer_id: str
        score: float


    @table(loader=True)   # or loader=50 for a batch of fifty
    def churn_score(inputs: ScoreInputs, context: ReadContext) -> list[Score] | dict[str, list[Score]]:
        ...
    ```

**`@stream`**

Функция — генератор. Каждая строка доставляется по мере её выдачи, на поверхностях, обслуживающих подписки.

=== "Docstring"

    ```python
    from collections.abc import Iterator
    from dataclasses import dataclass


    @dataclass
    class AuditInputs:
        actor: str | None = None


    @dataclass
    class AuditEvent:
        actor: str
        action: str


    def audit_events(inputs: AuditInputs) -> Iterator[AuditEvent]:
        """@stream"""
        for event in tail_log():
            yield event
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Stream, stream


    @dataclass
    class AuditInputs:
        actor: str | None = None


    @dataclass
    class AuditEvent:
        actor: str
        action: str


    @stream
    def audit_events(inputs: AuditInputs) -> Stream[AuditEvent]:
        for event in tail_log():
            yield event
    ```

**`@command`**

Функция выполняется как мутация.

=== "Docstring"

    ```python
    def cancel_order(order_id: int) -> bool:
        """@command"""
        return api.cancel(order_id)
    ```

=== "SDK"

    ```python
    from provisa_sdk import command


    @command
    def cancel_order(order_id: int) -> bool:
        return api.cancel(order_id)
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

Привязывает команду к одному виду записи SQL в `TABLE`. Используйте, когда две команды подходят одной сигнатуре записи и Provisa нужно знать, какая из них какая.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Order:
        order_id: int
        amount: float


    def add_orders(rows: list[Order]) -> int:
        """@command
        @insert orders
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import command


    @dataclass
    class Order:
        order_id: int
        amount: float


    @command(insert="orders")
    def add_orders(rows: list[Order]) -> int:
        ...
    ```

**`@query`**

Команда, вид которой — `query`. Используется для резолверов кода и для команд, возвращающих строки.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Match:
        store_id: str
        region_id: str


    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        """@query"""
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import query
    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Match:
        store_id: str
        region_id: str


    @query
    def stores_in_regions(stores: TableRef[Store], regions: TableRef[Region]) -> list[Match]:
        ...
    ```

**`@columns`**

Пакетное преобразование столбцов. Каждый параметр — один входной столбец, список значений в порядке строк, а функция возвращает один объект результата на входную строку.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Address:
        street: str
        city: str


    def parse_address(raw: list[str]) -> list[Address]:
        """@columns"""
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import Batch, Results, columns


    @dataclass
    class Address:
        street: str
        city: str


    @columns
    def parse_address(raw: Batch[str]) -> Results[Address]:
        ...
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

Помечает функцию, которая постепенно поддерживает свежей посадочную таблицу резолвера кода. Каждый аргумент идёт на отдельной строке тега.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Changed:
        store_id: str
        region_id: str
        removed: bool
        seq: int


    def store_region_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``.

        @change table=store_regions
        @change key=store_id,region_id
        @change removed=removed
        @change cursor=seq
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import change
    from provisa_services import TableRef


    @dataclass
    class Store:
        store_id: str
        country: str


    @dataclass
    class Region:
        region_id: str
        country: str


    @dataclass
    class Changed:
        store_id: str
        region_id: str
        removed: bool
        seq: int


    @change(table="store_regions", key=["store_id", "region_id"], removed="removed", cursor="seq")
    def store_region_changes(
        stores: TableRef[Store], regions: TableRef[Region], since: int | None = None
    ) -> list[Changed]:
        """Store-region matches changed since ``since``."""
        ...
    ```

**`@on-start`**

Вызывается один раз при запуске кода. Ничего не принимает или принимает словарь установочных значений источника.

=== "Docstring"

    ```python
    def setup(values: dict) -> None:
        """@on-start"""
        ...
    ```

=== "SDK"

    ```python
    from provisa_sdk import on_start


    @on_start
    def setup(values: dict) -> None:
        ...
    ```

**`@on-stop`**

Вызывается один раз при остановке кода. Ничего не принимает.

=== "Docstring"

    ```python
    def teardown() -> None:
        """@on-stop"""
        ...
    ```

=== "SDK"

    ```python
    from provisa_sdk import on_stop


    @on_stop
    def teardown() -> None:
        ...
    ```

**`@health`**

Возвращает состояние кода как текст. Вызывается периодически для проверки рабочего процесса.

=== "Docstring"

    ```python
    def status() -> str:
        """@health"""
        return "ok"
    ```

=== "SDK"

    ```python
    from provisa_sdk import health


    @health
    def status() -> str:
        return "ok"
    ```

**`@requires NAME` / `@requires NAME:secret`**

Объявляет установочное значение, которое нужно коду. Заполняет его тот, кто добавляет источник. Пишите по одному на значение. С `:secret` значение считается учётными данными и никогда не показывается в интерфейсе.

=== "Docstring"

    ```python
    from dataclasses import dataclass


    @dataclass
    class Inputs:
        account: str


    @dataclass
    class Row:
        account: str
        balance: float


    def fetch(inputs: Inputs) -> list[Row]:
        """@table
        @requires REGION
        @requires API_KEY:secret
        """
        ...
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    from provisa_sdk import requires, table


    @dataclass
    class Inputs:
        account: str


    @dataclass
    class Row:
        account: str
        balance: float


    @requires("API_KEY", secret=True)
    @requires("REGION")
    @table
    def fetch(inputs: Inputs) -> list[Row]:
        ...
    ```

**`@discover`**

Одна функция, чьё возвращаемое значение — `provisa_services.Discovered` — порождает таблицы, запросы и команды во время чтения. Порождённые элементы делят один обработчик на каждый вид.

В SDK нет декоратора `@discover`: пишите его в docstring. `@discover` доступен только в Python.

```python
from provisa_services import Discovered


def discover_feeds() -> Discovered:
    """@discover"""
    ...
```

#### Типы параметров

| Параметр | Тип | Примечания |
|---|---|---|
| Входы | Dataclass, `TypedDict`, `NamedTuple`, модель Pydantic или любой класс с аннотированными полями | Каждое поле — параметр таблицы. Поле без значения по умолчанию обязательно. |
| Контекст чтения | `provisa_services.ReadContext` | Несёт `filters`, `order_by`, `limit`, `columns` и `keys`. |
| Аргумент-таблица | `provisa_services.TableRef[Row]` | Только для `@command` и `@query`. Поля типа строки объявляют входные столбцы. |

#### Типы столбцов

| Тип Python | Тип столбца |
|---|---|
| `str` | text |
| `int` | bigint |
| `float` | double |
| `decimal.Decimal` | numeric |
| `datetime.datetime` | timestamp |
| `datetime.date` | date |
| `bool` | boolean |
| `Any` (только одно поле) | json |

#### Псевдонимы типов результата

Они из `provisa_sdk`; каждый — псевдоним своего стандартного эквивалента Python.

| Псевдоним | Раскрывается в | Применение |
|---|---|---|
| `Rows[R]` | `Iterable[R]` | возвращаемый тип `@table` |
| `AsyncRows[R]` | `AsyncIterable[R]` | асинхронный возвращаемый тип `@table` |
| `Stream[R]` | `Iterator[R]` | возвращаемый тип `@stream` |
| `AsyncStream[R]` | `AsyncIterator[R]` | асинхронный возвращаемый тип `@stream` |
| `Batch[T]` | `list[T]` | тип параметра `@columns` |
| `Results[R]` | `list[R]` | возвращаемый тип `@columns` |

---

### Справочник Node {: #node-reference }

Резолвер на Node — это пакет TypeScript. Теги пишутся в комментариях JSDoc; типы берутся из TypeScript. Необязательный пакет `@provisa/sdk` оборачивает каждую функцию типом с меткой, чтобы ваш анализатор типов мог проверить её по правилам тега до того, как Provisa прочитает код.

#### Теги

**`@table`**

=== "JSDoc"

    ```typescript
    export interface Region {
      code: string;
      name: string;
    }

    /** Sales regions.
     * @table
     */
    export async function regions(): Promise<Region[]> {
      return [{ code: "emea", name: "Europe, Middle East and Africa" }];
    }
    ```

=== "SDK"

    ```typescript
    import { table } from "@provisa/sdk";

    export interface Region {
      code: string;
      name: string;
    }

    /** Sales regions. */
    export const regions = table(async function regions(): Promise<Region[]> {
      return [{ code: "emea", name: "Europe, Middle East and Africa" }];
    });
    ```

**`@loader` / `@loader N`**

=== "JSDoc"

    ```typescript
    import type { ReadContext } from "@provisa/services";

    export interface ScoreInputs {
      customer_id?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch.
     * @table
     * @loader
     */
    export async function churnScore(
      inputs: ScoreInputs,
      context: ReadContext,
    ): Promise<Score[] | Record<string, Score[]>> {
      const keys = context.keys ?? { "": { customer_id: inputs.customer_id } };
      const out: Record<string, Score[]> = {};
      for (const [h, key] of Object.entries(keys)) {
        out[h] = [{ customer_id: String(key.customer_id), score: 0.5 }];
      }
      return context.keys ? out : out[""];
    }
    ```

=== "SDK"

    ```typescript
    import { table, type ReadContext } from "@provisa/sdk";

    export interface ScoreInputs {
      customer_id?: string;
    }

    export interface Score {
      customer_id: string;
      score: number;
    }

    /** Churn score of each customer in the batch. */
    export const churnScore = table(
      async function churnScore(
        inputs: ScoreInputs,
        context: ReadContext,
      ): Promise<Score[] | Record<string, Score[]>> {
        const keys = context.keys ?? { "": { customer_id: inputs.customer_id } };
        const out: Record<string, Score[]> = {};
        for (const [h, key] of Object.entries(keys)) {
          out[h] = [{ customer_id: String(key.customer_id), score: 0.5 }];
        }
        return context.keys ? out : out[""];
      },
      { loader: true },
    );
    ```

`{ loader: 50 }` — это `@loader 50`.

**`@stream`**

Функция — асинхронный генератор.

=== "JSDoc"

    ```typescript
    export interface AuditInputs {
      user?: string;
    }

    export interface AuditEvent {
      user: string;
      action: string;
    }

    /** Audit events as they happen.
     * @stream
     */
    export async function* auditEvents(inputs: AuditInputs): AsyncGenerator<AuditEvent> {
      yield { user: inputs.user ?? "admin", action: "login" };
    }
    ```

=== "SDK"

    ```typescript
    import { stream } from "@provisa/sdk";

    export interface AuditInputs {
      user?: string;
    }

    export interface AuditEvent {
      user: string;
      action: string;
    }

    /** Audit events as they happen. */
    export const auditEvents = stream(async function* auditEvents(
      inputs: AuditInputs,
    ): AsyncGenerator<AuditEvent> {
      yield { user: inputs.user ?? "admin", action: "login" };
    });
    ```

**`@command`**

=== "JSDoc"

    ```typescript
    /** Cancels an order.
     * @command
     */
    export async function cancelOrder(orderId: number): Promise<boolean> {
      return orderId > 0;
    }
    ```

=== "SDK"

    ```typescript
    import { command } from "@provisa/sdk";

    /** Cancels an order. */
    export const cancelOrder = command(async function cancelOrder(orderId: number): Promise<boolean> {
      return orderId > 0;
    });
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

=== "JSDoc"

    ```typescript
    export interface Order {
      id: number;
      status: string;
    }

    /** Adds orders.
     * @command
     * @insert orders
     */
    export async function addOrders(rows: Order[]): Promise<number> {
      return rows.length;
    }
    ```

=== "SDK"

    ```typescript
    import { command } from "@provisa/sdk";

    export interface Order {
      id: number;
      status: string;
    }

    /** Adds orders. */
    export const addOrders = command(
      async function addOrders(rows: Order[]): Promise<number> {
        return rows.length;
      },
      { insert: "orders" },
    );
    ```

**`@query`**

=== "JSDoc"

    ```typescript
    import type { TableRef } from "@provisa/services";

    export interface Store {
      id: number;
      region: string;
    }

    export interface Match {
      store_id: number;
      region: string;
    }

    /** The stores in one region.
     * @query
     */
    export async function storesInRegion(stores: TableRef<Store>, region: string): Promise<Match[]> {
      return [{ store_id: stores.columns.length, region }];
    }
    ```

=== "SDK"

    ```typescript
    import { query, type TableRef } from "@provisa/sdk";

    export interface Store {
      id: number;
      region: string;
    }

    export interface Match {
      store_id: number;
      region: string;
    }

    /** The stores in one region. */
    export const storesInRegion = query(async function storesInRegion(
      stores: TableRef<Store>,
      region: string,
    ): Promise<Match[]> {
      return [{ store_id: stores.columns.length, region }];
    });
    ```

**`@columns`**

=== "JSDoc"

    ```typescript
    export interface Address {
      street: string;
      city: string;
    }

    /** Splits a raw address.
     * @columns
     */
    export async function parseAddress(raw: string[]): Promise<Address[]> {
      return raw.map((r) => ({ street: r.split(",")[0], city: r.split(",")[1] ?? "" }));
    }
    ```

=== "SDK"

    ```typescript
    import { columns } from "@provisa/sdk";

    export interface Address {
      street: string;
      city: string;
    }

    /** Splits a raw address. */
    export const parseAddress = columns(async function parseAddress(raw: string[]): Promise<Address[]> {
      return raw.map((r) => ({ street: r.split(",")[0], city: r.split(",")[1] ?? "" }));
    });
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

Пишите каждую строку в комментарии JSDoc. Обёртки SDK нет.

```typescript
import type { TableRef } from "@provisa/services";

export interface Store {
  id: number;
}

export interface Region {
  code: string;
}

export interface Changed {
  store_id: number;
  region_id: string;
  removed: boolean;
  seq: number;
}

/** Store-region matches changed since `since`.
 * @change table=store_regions
 * @change key=store_id,region_id
 * @change removed=removed
 * @change cursor=seq
 */
export async function storeRegionChanges(
  stores: TableRef<Store>,
  regions: TableRef<Region>,
  since?: number,
): Promise<Changed[]> {
  return [];
}
```

**`@on-start`**

Функция ничего не принимает или принимает установочные значения: значения, которые называют её теги `@requires`.

=== "JSDoc"

    ```typescript
    /** Connects.
     * @on-start
     */
    export async function setup(values: Record<string, string>): Promise<void> {}
    ```

=== "SDK"

    ```typescript
    import { onStart } from "@provisa/sdk";

    /** Connects. */
    export const setup = onStart(async function setup(values: Record<string, string>): Promise<void> {});
    ```

**`@on-stop`**

=== "JSDoc"

    ```typescript
    /** Disconnects.
     * @on-stop
     */
    export async function teardown(): Promise<void> {}
    ```

=== "SDK"

    ```typescript
    import { onStop } from "@provisa/sdk";

    /** Disconnects. */
    export const teardown = onStop(async function teardown(): Promise<void> {});
    ```

**`@health`**

=== "JSDoc"

    ```typescript
    /** Returns the code's status.
     * @health
     */
    export function status(): string {
      return "ok";
    }
    ```

=== "SDK"

    ```typescript
    import { health } from "@provisa/sdk";

    /** Returns the code's status. */
    export const status = health(function status(): string {
      return "ok";
    });
    ```

**`@requires NAME` / `@requires NAME:secret`**

=== "JSDoc"

    ```typescript
    export interface Inputs {
      account: string;
    }

    export interface Row {
      account: string;
      balance: number;
    }

    /** Balances.
     * @table
     * @requires REGION
     * @requires API_KEY:secret
     */
    export async function balances(inputs: Inputs): Promise<Row[]> {
      return [{ account: inputs.account, balance: 0 }];
    }
    ```

=== "SDK"

    ```typescript
    import { table } from "@provisa/sdk";

    export interface Inputs {
      account: string;
    }

    export interface Row {
      account: string;
      balance: number;
    }

    /** Balances. */
    export const balances = table(
      async function balances(inputs: Inputs): Promise<Row[]> {
        return [{ account: inputs.account, balance: 0 }];
      },
      { requires: ["REGION", "API_KEY:secret"] },
    );
    ```

**`@discover`**

Node читает каждый тег, который читает Python, кроме `@discover`, который читается только из источника кода на Python.

#### Типы параметров

| Параметр | Тип | Примечания |
|---|---|---|
| Входы | Любой interface или псевдоним типа TypeScript | Каждое свойство — параметр таблицы. Необязательное свойство (`?`) или свойство со значением по умолчанию можно опустить. |
| Контекст чтения | `ReadContext` из `@provisa/services` | Несёт `filters`, `order_by`, `limit`, `columns` и `keys`. |
| Аргумент-таблица | `TableRef<Row>` из `@provisa/services` | Только для `@command` и `@query`. |

#### Псевдонимы типов столбцов

Они из `@provisa/sdk`; каждый — псевдоним своего эквивалента TypeScript.

| Псевдоним | Тип TypeScript | Тип столбца |
|---|---|---|
| `Text` | `string` | text |
| `Double` | `number` | double |
| `BigInt` | `bigint` | bigint |
| `Boolean` | `boolean` | boolean |
| `Timestamp` | `Date` | timestamp |
| `Json` | `unknown` | json |

#### Псевдонимы типов результата

| Псевдоним | Раскрывается в | Применение |
|---|---|---|
| `Rows<R>` | `Iterable<R>` | возвращаемый тип `@table` |
| `AsyncRows<R>` | `AsyncIterable<R>` | асинхронный возвращаемый тип `@table` |
| `Batch<T>` | `T[]` | тип параметра `@columns` |

---

### Справочник Go {: #go-reference }

Резолвер на Go — это пакет. Теги пишутся в комментарии документации; типы берутся из сигнатуры функции. Экспортируемые функции верхнего уровня предлагаются; методы и неэкспортируемые функции — нет. Необязательный модуль `provisa.dev/sdk/go` регистрирует функции вместе с их тегами, чтобы компилятор мог проверять сигнатуры при сборке.

Функция, принимающая `provisa_services.ReadContext` (или `provisa.ReadContext` из SDK) после структуры входов, получает контекст чтения. Go не предлагает `@discover`.

#### Теги

**`@table`**

Функция `@table` принимает первым необязательный `context.Context`, затем структуру входов и свой контекст чтения, каждый можно опустить; она возвращает `[]T`, `([]T, error)`, `iter.Seq[T]` или `iter.Seq2[T, error]`.

=== "Doc comment"

    ```go
    package scoring

    import "context"

    type Risk struct {
    	Score float64 `json:"score"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    //
    // @table
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82}}, nil
    }
    ```

=== "SDK"

    ```go
    package scoring

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    type Risk struct {
    	Score float64 `json:"score"`
    }

    type RiskInputs struct {
    	AccountID string `json:"account_id"`
    }

    // ChurnRisk is the churn risk of one account.
    func ChurnRisk(ctx context.Context, in RiskInputs) ([]Risk, error) {
    	return []Risk{{Score: 0.82}}, nil
    }

    var _ = provisa.Table[RiskInputs, Risk](ChurnRisk)
    ```

**`@table tags=a,b,c`**

`@table`, таблица которого регистрируется с тегами `a`, `b` и `c` (см. [Теги таблицы](#table-tags)).

=== "Doc comment"

    ```go
    package audit

    type AuditRow struct {
    	LoadID string `json:"load_id"`
    	Rows   int64  `json:"rows"`
    }

    // LoadAudit is each load the pipeline ran.
    //
    // @table tags=technical
    func LoadAudit() []AuditRow {
    	return []AuditRow{{LoadID: "2026-12-01", Rows: 1200}}
    }
    ```

=== "SDK"

    ```go
    package audit

    import provisa "provisa.dev/sdk/go"

    type AuditRow struct {
    	LoadID string `json:"load_id"`
    	Rows   int64  `json:"rows"`
    }

    // LoadAudit is each load the pipeline ran.
    func LoadAudit() []AuditRow {
    	return []AuditRow{{LoadID: "2026-12-01", Rows: 1200}}
    }

    var _ = provisa.Table[provisa.NoInputs, AuditRow](LoadAudit, provisa.Tags("technical"))
    ```

**`@loader` / `@loader N`**

`@loader` — это `@table`, принимающий контекст чтения, чьи `Keys` — ключи соединения, хеш каждого ключа к его входам. Он возвращает `map[string][]T`, каждый хеш к строкам этого ключа. С `@loader N` каждый пакет содержит не более `N` ключей.

=== "Doc comment"

    ```go
    package scoring

    import ps "provisa_services"

    type Score struct {
        CustomerID string  `json:"customer_id"`
        Score      float64 `json:"score"`
    }

    type ScoreInputs struct {
        CustomerID *string `json:"customer_id"`
    }

    // ChurnScore scores every key of a batch at once.
    //
    // @table
    // @loader
    func ChurnScore(in ScoreInputs, read ps.ReadContext) (map[string][]Score, error) {
        out := map[string][]Score{}
        for hash, key := range read.Keys {
            id, _ := key["customer_id"].(string)
            out[hash] = []Score{{CustomerID: id, Score: 0.5}}
        }
        return out, nil
    }
    ```

=== "SDK"

    ```go
    package scoring

    import provisa "provisa.dev/sdk/go"

    type Score struct {
        CustomerID string  `json:"customer_id"`
        Score      float64 `json:"score"`
    }

    type ScoreInputs struct {
        CustomerID *string `json:"customer_id"`
    }

    // ChurnScore scores every key of a batch at once.
    func ChurnScore(in ScoreInputs, read provisa.ReadContext) (map[string][]Score, error) {
        out := map[string][]Score{}
        for hash, key := range read.Keys {
            id, _ := key["customer_id"].(string)
            out[hash] = []Score{{CustomerID: id, Score: 0.5}}
        }
        return out, nil
    }

    var _ = provisa.Table[ScoreInputs, Score](ChurnScore, provisa.Loader()) // or provisa.Loader(50)
    ```

**`@stream`**

Функция `@stream` возвращает `iter.Seq2[T, error]`. Элемент, выданный с ошибкой не nil, завершает поток.

=== "Doc comment"

    ```go
    package audit

    import (
    	"context"
    	"iter"
    )

    type AuditEvent struct {
    	ID     int64  `json:"id"`
    	Action string `json:"action"`
    }

    type AuditInputs struct {
    	System string `json:"system"`
    }

    // AuditEvents streams audit events.
    //
    // @stream
    func AuditEvents(ctx context.Context, in AuditInputs) iter.Seq2[AuditEvent, error] {
    	return func(yield func(AuditEvent, error) bool) {
    		yield(AuditEvent{ID: 1, Action: "login"}, nil)
    	}
    }
    ```

=== "SDK"

    ```go
    package audit

    import (
    	"context"
    	"iter"

    	provisa "provisa.dev/sdk/go"
    )

    type AuditEvent struct {
    	ID     int64  `json:"id"`
    	Action string `json:"action"`
    }

    type AuditInputs struct {
    	System string `json:"system"`
    }

    // AuditEvents streams audit events.
    func AuditEvents(ctx context.Context, in AuditInputs) iter.Seq2[AuditEvent, error] {
    	return func(yield func(AuditEvent, error) bool) {
    		yield(AuditEvent{ID: 1, Action: "login"}, nil)
    	}
    }

    var _ = provisa.Stream[AuditInputs, AuditEvent](AuditEvents)
    ```

**`@command`**

=== "Doc comment"

    ```go
    package orders

    // CancelOrder cancels one order.
    //
    // @command
    func CancelOrder(orderID int) (bool, error) {
    	return true, nil
    }
    ```

=== "SDK"

    ```go
    package orders

    import provisa "provisa.dev/sdk/go"

    // CancelOrder cancels one order.
    func CancelOrder(orderID int) (bool, error) {
    	return true, nil
    }

    var _ = provisa.Command(CancelOrder)
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

`@update` и `@delete` пишутся так же, с `provisa.Update` и `provisa.Delete`.

=== "Doc comment"

    ```go
    package orders

    type Order struct {
    	ID    int64   `json:"id"`
    	Total float64 `json:"total"`
    }

    // AddOrders inserts orders.
    //
    // @command
    // @insert orders
    func AddOrders(rows []Order) (int, error) {
    	return len(rows), nil
    }
    ```

=== "SDK"

    ```go
    package orders

    import provisa "provisa.dev/sdk/go"

    type Order struct {
    	ID    int64   `json:"id"`
    	Total float64 `json:"total"`
    }

    // AddOrders inserts orders.
    func AddOrders(rows []Order) (int, error) {
    	return len(rows), nil
    }

    var _ = provisa.Command(AddOrders, provisa.Insert("orders"))
    ```

**`@query`**

=== "Doc comment"

    ```go
    package stores

    // TableRef is a governed table the function takes; Provisa knows it by its name.
    type TableRef[Row any] struct {
    	Ref string `json:"ref"`
    }

    type Store struct {
    	ID     int64  `json:"id"`
    	Region string `json:"region"`
    }

    type Region struct {
    	Code string `json:"code"`
    }

    type Match struct {
    	StoreID int64  `json:"store_id"`
    	Region  string `json:"region"`
    }

    // StoresInRegions matches stores to regions.
    //
    // @query
    func StoresInRegions(stores TableRef[Store], regions TableRef[Region]) ([]Match, error) {
    	return nil, nil
    }
    ```

=== "SDK"

    ```go
    package stores

    import provisa "provisa.dev/sdk/go"

    type Store struct {
    	ID     int64  `json:"id"`
    	Region string `json:"region"`
    }

    type Region struct {
    	Code string `json:"code"`
    }

    type Match struct {
    	StoreID int64  `json:"store_id"`
    	Region  string `json:"region"`
    }

    // StoresInRegions matches stores to regions.
    func StoresInRegions(stores provisa.TableRef[Store], regions provisa.TableRef[Region]) ([]Match, error) {
    	return nil, nil
    }

    var _ = provisa.Query(StoresInRegions)
    ```

**`@columns`**

=== "Doc comment"

    ```go
    package addresses

    import "strings"

    type Address struct {
    	Street string `json:"street"`
    	City   string `json:"city"`
    }

    // ParseAddress parses raw addresses.
    //
    // @columns
    func ParseAddress(raw []string) ([]Address, error) {
    	out := make([]Address, len(raw))
    	for i, line := range raw {
    		street, city, _ := strings.Cut(line, ",")
    		out[i] = Address{Street: street, City: strings.TrimSpace(city)}
    	}
    	return out, nil
    }
    ```

=== "SDK"

    ```go
    package addresses

    import (
    	"strings"

    	provisa "provisa.dev/sdk/go"
    )

    type Address struct {
    	Street string `json:"street"`
    	City   string `json:"city"`
    }

    // ParseAddress parses raw addresses.
    func ParseAddress(raw []string) ([]Address, error) {
    	out := make([]Address, len(raw))
    	for i, line := range raw {
    		street, city, _ := strings.Cut(line, ",")
    		out[i] = Address{Street: street, City: strings.TrimSpace(city)}
    	}
    	return out, nil
    }

    var _ = provisa.Columns(ParseAddress)
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

=== "Doc comment"

    ```go
    package stores

    // TableRef is a governed table the function takes; Provisa knows it by its name.
    type TableRef[Row any] struct {
    	Ref string `json:"ref"`
    }

    type Store struct {
    	ID int64 `json:"id"`
    }

    type Region struct {
    	ID int64 `json:"id"`
    }

    type Changed struct {
    	StoreID  int64 `json:"store_id"`
    	RegionID int64 `json:"region_id"`
    	Removed  bool  `json:"removed"`
    	Seq      int64 `json:"seq"`
    }

    // StoreRegionChanges returns matches changed since the cursor.
    //
    // @change table=store_regions
    // @change key=store_id,region_id
    // @change removed=removed
    // @change cursor=seq
    func StoreRegionChanges(stores TableRef[Store], regions TableRef[Region], since *int64) ([]Changed, error) {
    	return nil, nil
    }
    ```

=== "SDK"

    ```go
    package stores

    import provisa "provisa.dev/sdk/go"

    type Store struct {
    	ID int64 `json:"id"`
    }

    type Region struct {
    	ID int64 `json:"id"`
    }

    type Changed struct {
    	StoreID  int64 `json:"store_id"`
    	RegionID int64 `json:"region_id"`
    	Removed  bool  `json:"removed"`
    	Seq      int64 `json:"seq"`
    }

    // StoreRegionChanges returns matches changed since the cursor.
    func StoreRegionChanges(stores provisa.TableRef[Store], regions provisa.TableRef[Region], since *int64) ([]Changed, error) {
    	return nil, nil
    }

    var _ = provisa.Change(StoreRegionChanges, "store_regions", []string{"store_id", "region_id"}, "removed", "seq")
    ```

**`@on-start`**

=== "Doc comment"

    ```go
    package life

    import "context"

    var region string

    // Setup runs once on start.
    //
    // @on-start
    func Setup(ctx context.Context, values map[string]string) error {
    	region = values["region"]
    	return nil
    }
    ```

=== "SDK"

    ```go
    package life

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    var region string

    // Setup runs once on start.
    func Setup(ctx context.Context, values map[string]string) error {
    	region = values["region"]
    	return nil
    }

    var _ = provisa.OnStart(Setup)
    ```

**`@on-stop`**

=== "Doc comment"

    ```go
    package life

    import "context"

    // Teardown runs once on stop.
    //
    // @on-stop
    func Teardown(ctx context.Context) error {
    	return nil
    }
    ```

=== "SDK"

    ```go
    package life

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    // Teardown runs once on stop.
    func Teardown(ctx context.Context) error {
    	return nil
    }

    var _ = provisa.OnStop(Teardown)
    ```

**`@health`**

=== "Doc comment"

    ```go
    package life

    import "context"

    // Status returns the code's health.
    //
    // @health
    func Status(ctx context.Context) (string, error) {
    	return "ok", nil
    }
    ```

=== "SDK"

    ```go
    package life

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    // Status returns the code's health.
    func Status(ctx context.Context) (string, error) {
    	return "ok", nil
    }

    var _ = provisa.Health(Status)
    ```

**`@requires NAME` / `@requires NAME:secret`**

=== "Doc comment"

    ```go
    package feeds

    import "context"

    type Row struct {
    	ID int64 `json:"id"`
    }

    type Inputs struct {
    	AccountID string `json:"account_id"`
    }

    // Fetch fetches rows.
    //
    // @table
    // @requires REGION
    // @requires API_KEY:secret
    func Fetch(ctx context.Context, in Inputs) ([]Row, error) {
    	return []Row{{ID: 1}}, nil
    }
    ```

=== "SDK"

    ```go
    package feeds

    import (
    	"context"

    	provisa "provisa.dev/sdk/go"
    )

    type Row struct {
    	ID int64 `json:"id"`
    }

    type Inputs struct {
    	AccountID string `json:"account_id"`
    }

    // Fetch fetches rows.
    func Fetch(ctx context.Context, in Inputs) ([]Row, error) {
    	return []Row{{ID: 1}}, nil
    }

    var _ = provisa.Table[Inputs, Row](Fetch, provisa.Requires("REGION"), provisa.Requires("API_KEY", provisa.Secret))
    ```

**`@discover`**

Для Go не предлагается: `@discover` читается только из источника кода на Python, а функция на Go с этим тегом отклоняется по имени.

#### Именование полей

Поля называются так, как их называет `encoding/json`: по тегу структуры `json` или по имени поля в Go, когда тега нет. Тип `string` с именованными константами — перечисление этих значений. `time.Time` — метка времени.

#### Псевдонимы типов столбцов

Они из `provisa.dev/sdk/go`.

| Псевдоним | Тип Go | Тип столбца |
|---|---|---|
| `Text` | `string` | text |
| `BigInt` | `int64` | bigint |
| `Double` | `float64` | double |
| `Boolean` | `bool` | boolean |
| `Timestamp` | `time.Time` | timestamp |
| `Json` | `any` | json |

#### Особые типы

`provisa.NoInputs` заменяет `I`, когда функция `Table` или `Stream` не принимает структуру входов. `provisa_services.ReadContext`, или `provisa.ReadContext` в записи через SDK, — контекст чтения. `provisa.TableRef[Row]` — тип аргумента управляемой таблицы; источник с комментариями документации вместо этого объявляет собственный обобщённый тип `TableRef`, который Provisa тоже знает по имени.

---

### Справочник Rust {: #rust-reference }

Резолвер на Rust — это библиотечный крейт. Теги пишутся в комментариях документации `///`; типы берутся из сигнатуры функции. Предлагаются только элементы `pub fn` в корне крейта. Необязательный крейт `provisa-sdk` регистрирует функции вместе с их тегами как константы времени компиляции, и компилятор проверяет форму каждой функции по её тегу.

Функции Rust не являются ни `async`, ни обобщёнными. Rust читает каждый тег, который читает Python, кроме `@discover`, который читается только из источника кода на Python.

#### Теги

Пишите каждый тег на отдельной строке комментария документации функции или зарегистрируйте функцию макросом SDK в корне крейта.

**`@table`**

Функция возвращает строки таблицы: `Vec<T>`, `impl Iterator<Item = T>` или любое из них внутри `Result`. Она ничего не принимает, принимает структуру входов, свой контекст чтения либо структуру входов, а затем контекст чтения.

=== "Doc comment"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Region {
        pub code: String,
        pub name: String,
    }

    /// Sales regions.
    ///
    /// @table
    pub fn regions() -> Vec<Region> {
        vec![Region { code: "emea".into(), name: "Europe, Middle East and Africa".into() }]
    }
    ```

=== "SDK"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Region {
        pub code: String,
        pub name: String,
    }

    /// Sales regions.
    pub fn regions() -> Vec<Region> {
        vec![Region { code: "emea".into(), name: "Europe, Middle East and Africa".into() }]
    }

    provisa_sdk::table!(regions);
    ```

**`@loader` / `@loader N`**

Помечает функцию `@table` как пакетный загрузчик. Provisa вызывает её один раз на пакет ключей соединения и передаёт ключи в `keys` контекста чтения, хеш каждого ключа к ключу. С `@loader N` каждый пакет содержит не более `N` ключей.

Загрузчик на Rust возвращает словарь от хеша каждого ключа к строкам этого ключа, `HashMap<String, Vec<T>>` или `BTreeMap`. Чтение таблицы, не являющееся соединением, не даёт ключей; функция отвечает на свои входы под любым одним ключом, а Provisa берёт строки каждого ключа.

=== "Doc comment"

    ```rust
    use std::collections::HashMap;

    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct ScoreInputs {
        pub customer_id: Option<String>,
    }

    #[derive(Serialize)]
    pub struct Score {
        pub customer_id: String,
        pub score: f64,
    }

    /// The read context, as much of it as this code reads.
    #[derive(Deserialize)]
    pub struct ReadContext {
        pub keys: Option<HashMap<String, HashMap<String, String>>>,
    }

    /// Churn score of each customer in the batch.
    ///
    /// @table
    /// @loader
    pub fn churn_score(inputs: ScoreInputs, context: ReadContext) -> HashMap<String, Vec<Score>> {
        let keys = match context.keys {
            Some(keys) => keys,
            None => HashMap::from([(String::new(), inputs.customer_id.map(|id| ("customer_id".to_string(), id)).into_iter().collect())]),
        };
        keys.into_iter()
            .filter_map(|(hash, key)| {
                let id = key.get("customer_id")?.clone();
                Some((hash, vec![Score { customer_id: id, score: 0.82 }]))
            })
            .collect()
    }
    ```

=== "SDK"

    ```rust
    use std::collections::HashMap;

    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct ScoreInputs {
        pub customer_id: Option<String>,
    }

    #[derive(Serialize)]
    pub struct Score {
        pub customer_id: String,
        pub score: f64,
    }

    /// The read context, as much of it as this code reads.
    #[derive(Deserialize)]
    pub struct ReadContext {
        pub keys: Option<HashMap<String, HashMap<String, String>>>,
    }

    /// Churn score of each customer in the batch.
    pub fn churn_score(inputs: ScoreInputs, context: ReadContext) -> HashMap<String, Vec<Score>> {
        let keys = match context.keys {
            Some(keys) => keys,
            None => HashMap::from([(String::new(), inputs.customer_id.map(|id| ("customer_id".to_string(), id)).into_iter().collect())]),
        };
        keys.into_iter()
            .filter_map(|(hash, key)| {
                let id = key.get("customer_id")?.clone();
                Some((hash, vec![Score { customer_id: id, score: 0.82 }]))
            })
            .collect()
    }

    provisa_sdk::table!(churn_score, loader = true); // or loader = 50 for a batch of fifty
    ```

**`@stream`**

Функция возвращает итератор, и каждая строка доставляется по мере её выдачи, на поверхностях, обслуживающих подписки. Элемент `Result<T, E>` завершает поток своей ошибкой. Она принимает то же, что функция `@table`.

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct AuditInputs {
        pub since: i64,
    }

    #[derive(Serialize)]
    pub struct AuditEvent {
        pub seq: i64,
        pub action: String,
    }

    /// Audit events, each as it happens.
    ///
    /// @stream
    pub fn audit_events(inputs: AuditInputs) -> impl Iterator<Item = Result<AuditEvent, String>> {
        (inputs.since..).map(|seq| Ok(AuditEvent { seq, action: "login".into() }))
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct AuditInputs {
        pub since: i64,
    }

    #[derive(Serialize)]
    pub struct AuditEvent {
        pub seq: i64,
        pub action: String,
    }

    /// Audit events, each as it happens.
    pub fn audit_events(inputs: AuditInputs) -> impl Iterator<Item = Result<AuditEvent, String>> {
        (inputs.since..).map(|seq| Ok(AuditEvent { seq, action: "login".into() }))
    }

    provisa_sdk::stream!(audit_events);
    ```

**`@command`**

Команда принимает свои параметры по значению, каждый декодируется через serde. Завершающий `Result` — способ, которым она терпит неудачу.

=== "Doc comment"

    ```rust
    /// Cancel one order.
    ///
    /// @command
    pub fn cancel_order(order_id: i64) -> Result<bool, String> {
        if order_id < 0 {
            return Err(format!("there is no order {order_id}"));
        }
        Ok(true)
    }
    ```

=== "SDK"

    ```rust
    /// Cancel one order.
    pub fn cancel_order(order_id: i64) -> Result<bool, String> {
        if order_id < 0 {
            return Err(format!("there is no order {order_id}"));
        }
        Ok(true)
    }

    provisa_sdk::command!(cancel_order);
    ```

**`@insert TABLE` / `@update TABLE` / `@delete TABLE`**

Привязывает `@command` к таблице кода как вставку, обновление или удаление этой таблицы.

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize, Deserialize)]
    pub struct Order {
        pub id: i64,
        pub total: f64,
    }

    /// Every order.
    ///
    /// @table
    pub fn orders() -> Vec<Order> {
        Vec::new()
    }

    /// Insert orders.
    ///
    /// @command
    /// @insert orders
    pub fn add_orders(rows: Vec<Order>) -> Result<i64, String> {
        Ok(rows.len() as i64)
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Serialize, Deserialize)]
    pub struct Order {
        pub id: i64,
        pub total: f64,
    }

    /// Every order.
    pub fn orders() -> Vec<Order> {
        Vec::new()
    }

    /// Insert orders.
    pub fn add_orders(rows: Vec<Order>) -> Result<i64, String> {
        Ok(rows.len() as i64)
    }

    provisa_sdk::table!(orders);
    provisa_sdk::command!(add_orders, insert = "orders");
    ```

**`@query`**

Команда, вид которой — запрос. Параметр типа `TableRef<Row>` принимает управляемую таблицу, её столбцы — поля `Row`. Объявите `TableRef` в своём крейте; Provisa знает его по имени.

=== "Doc comment"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
        pub region: String,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Match {
        pub store_id: i64,
        pub region: String,
    }

    /// Match stores to regions.
    ///
    /// @query
    pub fn stores_in_regions(stores: TableRef<Store>, regions: TableRef<Region>) -> Result<Vec<Match>, String> {
        let _ = (stores.name, regions.name);
        Ok(Vec::new())
    }
    ```

=== "SDK"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
        pub region: String,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Match {
        pub store_id: i64,
        pub region: String,
    }

    /// Match stores to regions.
    pub fn stores_in_regions(stores: TableRef<Store>, regions: TableRef<Region>) -> Result<Vec<Match>, String> {
        let _ = (stores.name, regions.name);
        Ok(Vec::new())
    }

    provisa_sdk::query!(stores_in_regions);
    ```

**`@columns`**

Пакетное преобразование столбцов: каждый параметр — значения одного входного столбца, `Vec`, а результат содержит одну строку на входную строку.

=== "Doc comment"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Address {
        pub street: String,
        pub city: String,
    }

    /// Parse raw addresses.
    ///
    /// @columns
    pub fn parse_address(raw: Vec<String>) -> Result<Vec<Address>, String> {
        raw.iter()
            .map(|line| match line.split_once(',') {
                Some((street, city)) => Ok(Address { street: street.trim().into(), city: city.trim().into() }),
                None => Err(format!("{line} has no city")),
            })
            .collect()
    }
    ```

=== "SDK"

    ```rust
    use serde::Serialize;

    #[derive(Serialize)]
    pub struct Address {
        pub street: String,
        pub city: String,
    }

    /// Parse raw addresses.
    pub fn parse_address(raw: Vec<String>) -> Result<Vec<Address>, String> {
        raw.iter()
            .map(|line| match line.split_once(',') {
                Some((street, city)) => Ok(Address { street: street.trim().into(), city: city.trim().into() }),
                None => Err(format!("{line} has no city")),
            })
            .collect()
    }

    provisa_sdk::columns!(parse_address);
    ```

**`@change table=T key=COLS removed=COL cursor=COL`**

Функция, поддерживающая свежей посадочную таблицу `T`, получает курсор своего последнего запуска. Каждый аргумент идёт на отдельной строке `@change`.

=== "Doc comment"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Changed {
        pub store_id: i64,
        pub region_id: String,
        pub removed: bool,
        pub seq: i64,
    }

    /// Matches changed since the cursor.
    ///
    /// @change table=store_regions
    /// @change key=store_id,region_id
    /// @change removed=removed
    /// @change cursor=seq
    pub fn store_region_changes(
        stores: TableRef<Store>,
        regions: TableRef<Region>,
        since: Option<i64>,
    ) -> Result<Vec<Changed>, String> {
        let _ = (stores.name, regions.name, since);
        Ok(Vec::new())
    }
    ```

=== "SDK"

    ```rust
    use std::marker::PhantomData;

    use serde::{Deserialize, Serialize};

    /// A governed table argument, declared by the code; Provisa knows it by its name.
    #[derive(Deserialize)]
    pub struct TableRef<T> {
        pub name: String,
        #[serde(skip)]
        pub rows: PhantomData<T>,
    }

    #[derive(Deserialize)]
    pub struct Store {
        pub id: i64,
    }

    #[derive(Deserialize)]
    pub struct Region {
        pub code: String,
    }

    #[derive(Serialize)]
    pub struct Changed {
        pub store_id: i64,
        pub region_id: String,
        pub removed: bool,
        pub seq: i64,
    }

    /// Matches changed since the cursor.
    pub fn store_region_changes(
        stores: TableRef<Store>,
        regions: TableRef<Region>,
        since: Option<i64>,
    ) -> Result<Vec<Changed>, String> {
        let _ = (stores.name, regions.name, since);
        Ok(Vec::new())
    }

    provisa_sdk::change!(
        store_region_changes,
        table = "store_regions",
        key = ["store_id", "region_id"],
        removed = "removed",
        cursor = "seq",
    );
    ```

**`@on-start`**

Вызывается один раз при запуске кода, без аргументов либо с установочными значениями как одним словарём от имени к значению.

=== "Doc comment"

    ```rust
    use std::collections::HashMap;

    /// Called once on start.
    ///
    /// @on-start
    pub fn setup(values: HashMap<String, String>) -> Result<(), String> {
        match values.get("REGION") {
            Some(_) => Ok(()),
            None => Err("no REGION is set up".into()),
        }
    }
    ```

=== "SDK"

    ```rust
    use std::collections::HashMap;

    /// Called once on start.
    pub fn setup(values: HashMap<String, String>) -> Result<(), String> {
        match values.get("REGION") {
            Some(_) => Ok(()),
            None => Err("no REGION is set up".into()),
        }
    }

    provisa_sdk::on_start!(setup);
    ```

**`@on-stop`**

Вызывается один раз при остановке кода. Ничего не принимает.

=== "Doc comment"

    ```rust
    /// Called once on stop.
    ///
    /// @on-stop
    pub fn teardown() {}
    ```

=== "SDK"

    ```rust
    /// Called once on stop.
    pub fn teardown() {}

    provisa_sdk::on_stop!(teardown);
    ```

**`@health`**

Возвращает состояние кода как текст. `ok` или `healthy` — исправен; любой другой текст говорит, что не так.

=== "Doc comment"

    ```rust
    /// Returns the code's status.
    ///
    /// @health
    pub fn status() -> &'static str {
        "ok"
    }
    ```

=== "SDK"

    ```rust
    /// Returns the code's status.
    pub fn status() -> &'static str {
        "ok"
    }

    provisa_sdk::health!(status);
    ```

**`@requires NAME` / `@requires NAME:secret`**

Объявляет установочное значение, которое нужно коду, или секрет. В SDK `requires` и `secret` — опции любой регистрации, кроме `on_stop!` и `health!`.

=== "Doc comment"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct Inputs {
        pub region: String,
    }

    #[derive(Serialize)]
    pub struct Row {
        pub id: i64,
    }

    /// Fetch rows.
    ///
    /// @table
    /// @requires REGION
    /// @requires API_KEY:secret
    pub fn fetch(inputs: Inputs) -> Result<Vec<Row>, String> {
        let _ = inputs.region;
        Ok(Vec::new())
    }
    ```

=== "SDK"

    ```rust
    use serde::{Deserialize, Serialize};

    #[derive(Deserialize)]
    pub struct Inputs {
        pub region: String,
    }

    #[derive(Serialize)]
    pub struct Row {
        pub id: i64,
    }

    /// Fetch rows.
    pub fn fetch(inputs: Inputs) -> Result<Vec<Row>, String> {
        let _ = inputs.region;
        Ok(Vec::new())
    }

    provisa_sdk::table!(fetch, requires = "REGION", secret = "API_KEY");
    ```

#### Типы параметров

| Параметр | Тип | Примечания |
|---|---|---|
| Входы | Структура, выводящая `Deserialize` | Для `@table` и `@stream`. Каждое поле — параметр таблицы; поле `Option` необязательно. |
| Контекст чтения | Структура, которую код объявляет и называет `ReadContext` | Для `@table` и `@stream`, после входов. Объявите те из полей `filters`, `order_by`, `limit`, `columns` и `keys`, которые вы читаете. |
| Аргумент-таблица | Обобщённая структура, которую код объявляет и называет `TableRef<Row>` | Только для `@command` и `@query`. Поля типа строки объявляют входные столбцы. |
| Параметр команды | Любой тип, который декодирует serde, принимаемый по значению | Никогда не по ссылке. |

#### Именование полей

Поля называются так, как их называет serde: читаются `rename`, `rename_all`, `skip`, `flatten` и `default`. Перечисление из вариантов-единиц становится перечислением имён своих вариантов (или их значений `rename`).

#### Псевдонимы типов столбцов

Они из `provisa-sdk`.

| Псевдоним | Тип Rust | Тип столбца |
|---|---|---|
| `Text` | `String` | text |
| `BigInt` | `i64` | bigint |
| `Double` | `f64` | double |
| `Boolean` | `bool` | boolean |

Для столбцов timestamp, date, numeric и json используйте напрямую `chrono::DateTime`, `chrono::NaiveDate`, `rust_decimal::Decimal` и `serde_json::Value`.

#### Псевдонимы типов результата и потока

| Псевдоним | Раскрывается в | Применение |
|---|---|---|
| `Rows<T>` | `Vec<T>` | возвращаемый тип `@table` |
| `Stream<T>` | `Box<dyn Iterator<Item = T>>` | возвращаемый тип `@stream` |
| `Batch<T>` | `Vec<T>` | тип параметра `@columns` |
| `Results<T>` | `Vec<T>` | возвращаемый тип `@columns` |

В SDK нет зависимости от serde, поэтому он не объявляет ни `TableRef`, ни `ReadContext`. Объявите каждый в своём крейте; Provisa знает их по имени.

---

### Справочник Spark {: #spark-reference }

У источника Spark нет скрипта. Это подключение к кластеру, и то, что кластер содержит, обслуживается из его каталога. Логика, которой в кластере нет, — обычный источник кода на Python: его функции открывают сессию источника Spark по имени источника и выполняются на кластере этого источника.

Источнику кода на Python нужен клиент Spark Connect среди собственных зависимостей: `pyspark-client` версии Spark кластера. PyPI несёт его только как sdist, а источник кода устанавливает только колёса, поэтому поставьте его колесо вместе с кодом, названное по пути и хешу в `requirements.txt` кода, или отдавайте колесо из индекса пакетов организации. Рабочий процесс достигает кластера через свой исходящий прокси, поэтому хост кластера должен быть в списке разрешённых исходящего трафика ([песочница](#the-sandbox)), как для любого адреса, который вызывает код.

#### Открытие сессии

`provisa_services.spark.session(name)` возвращает `SparkSession` на кластере источника Spark `name`: собственном кластере источника или кластере Spark организации по умолчанию, когда источник его не называет, с его сохранёнными учётными данными. Provisa записывает каждую открытую сессию в журнал аудита организации.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps


    @dataclass
    class SalesRow:
        region: str
        amount: float


    def sales() -> list[SalesRow]:
        """Daily sales by region.

        @table
        """
        spark = ps.spark.session("lakehouse")
        df = spark.sql("SELECT region, SUM(amount) AS amount FROM delta.sales GROUP BY region")
        return [SalesRow(r.region, r.amount) for r in df.collect()]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps
    from provisa_sdk import table


    @dataclass
    class SalesRow:
        region: str
        amount: float


    @table
    def sales() -> list[SalesRow]:
        """Daily sales by region."""
        spark = ps.spark.session("lakehouse")
        df = spark.sql("SELECT region, SUM(amount) AS amount FROM delta.sales GROUP BY region")
        return [SalesRow(r.region, r.amount) for r in df.collect()]
    ```

#### Управляемые таблицы на кластере

`@query` может принимать управляемые таблицы Provisa как параметры `TableRef`. `provisa_services.spark.dataframe(session, table)` читает таблицу по Arrow Flight SQL от имени вызывающей роли и передаёт её строки сессии как `DataFrame`, поэтому кластер видит только строки и столбцы, которые эта роль может читать.

=== "Docstring"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps
    from provisa_services import TableRef


    @dataclass
    class Order:
        region: str
        amount: float


    @dataclass
    class Total:
        region: str
        amount: float


    def regional_totals(orders: TableRef[Order]) -> list[Total]:
        """Totals of governed orders by region.

        @query
        """
        spark = ps.spark.session("lakehouse")
        frame = ps.spark.dataframe(spark, orders).groupBy("region").sum("amount")
        return [Total(r[0], r[1]) for r in frame.collect()]
    ```

=== "SDK"

    ```python
    from dataclasses import dataclass

    import provisa_services as ps
    from provisa_sdk import query
    from provisa_services import TableRef


    @dataclass
    class Order:
        region: str
        amount: float


    @dataclass
    class Total:
        region: str
        amount: float


    @query
    def regional_totals(orders: TableRef[Order]) -> list[Total]:
        """Totals of governed orders by region."""
        spark = ps.spark.session("lakehouse")
        frame = ps.spark.dataframe(spark, orders).groupBy("region").sum("amount")
        return [Total(r[0], r[1]) for r in frame.collect()]
    ```

#### Вызовы

| Вызов | Что он даёт |
|---|---|
| `provisa_services.spark.session(name)` | `SparkSession` на кластере источника Spark `name` с его сохранёнными учётными данными. |
| `provisa_services.spark.dataframe(session, table)` | Аргумент управляемого `TableRef` как `DataFrame` в этой сессии, прочитанный по Arrow Flight SQL от имени вызывающей роли. |

#### Типы столбцов

Действуют те же сопоставления типов Python, что и для любого резолвера на Python. См. таблицу типов столбцов в [справочнике Python](#python-reference).

