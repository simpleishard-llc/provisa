=== "Docstring"

    

=== "SDK"

    # Resolvers de código

Lógica de negocio en Python, Node, Go o Rust.

Si ha escrito un servidor GraphQL, conoce este patrón. Un resolver de código es una función que responde por un tipo de objeto. En GraphQL, una función marcada con `@table` *es* el resolver del tipo de su tabla. Provisa la llama con los argumentos de la consulta y gobierna lo que devuelve.

Lo que cambia respecto a un resolver escrito a mano:

- **Gobernado.** La visibilidad, las máscaras y las reglas de fila se aplican a las filas que devuelve su función, como a cualquier tabla.
- **Por lotes.** Una función `@loader` recibe todas las claves de un join en una sola llamada, el patrón DataLoader.
- **Informado de lo que pide la lectura.** Los filtros, el orden, el límite y las columnas de la lectura llegan a su función como su contexto de lectura, para que los use o los ignore.
- **Servido en todas partes.** La misma función responde a GraphQL, SQL (sobre HTTP, pgwire y Arrow Flight), Cypher (sobre HTTP y Bolt), gRPC, REST, JSON:API y MCP.


Los resolvers de código son una de las tres formas de escribir lógica de negocio en Provisa. Vea [La lógica de negocio en Provisa](business-logic.md).

## Un primer resolver {: #an-example }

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

Para servirlo:

1. Añada un origen `python` y apúntelo al código: un paquete de PyPI, un commit de Git, una subida o una carpeta (vea [De dónde viene el código](#where-the-code-comes-from)).
2. Guárdelo. Provisa instala el código, lo lee y ofrece `regions` como una tabla con las columnas `code` y `name`.
3. Un steward registra la tabla en un dominio, aquí `sales`, y la concede como cualquier otra.

Después léala en GraphQL:

```graphql
{
  regions {
    code
    name
  }
}
```

O en SQL:

```sql
SELECT code, name
FROM sales.regions
```

Node funciona igual, con etiquetas JSDoc y tipos de TypeScript; vea [Node](#node).

Cada ejemplo muestra primero la etiqueta en un docstring o en JSDoc. Su pestaña **SDK** muestra la misma función escrita con el SDK opcional de Provisa, `provisa-sdk` para Python, `@provisa/sdk` para TypeScript o `provisa.dev/sdk/go` para Go, donde cada etiqueta es un decorador, un envoltorio o un registro. Provisa lee las dos como la misma función. El SDK añade una cosa: su comprobador de tipos somete la función a las reglas de su etiqueta mientras la escribe, así que un `@table` que devuelve un solo objeto o un `@loader` sin contexto de lectura falla en su editor en lugar de cuando Provisa lee el código. El código que no importa nada de Provisa sigue funcionando, y la forma con docstring se mantiene.

## Construir {: #build }

### En qué se convierte una función {: #what-a-function-becomes }

Provisa lee las propias declaraciones de su código: docstrings e indicaciones de tipo en Python, etiquetas JSDoc y tipos de TypeScript en Node.

| Etiqueta | Se convierte en |
|---|---|
| `@table` | Una tabla. La función devuelve una lista o un iterable, y cada elemento es una fila. |
| `@command` | Un comando, que se ejecuta a petición. |
| `@stream` | Una tabla en vivo. La función es un generador, y cada fila se envía cuando se produce. |
| `@columns` | Una transformación de columnas: entra un lote de filas y sale un resultado por fila. Vea [Transformaciones de columnas](#column-transforms). |

- Una función sin etiqueta se ignora.
- Una etiqueta que Provisa no conoce se rechaza, igual que un tipo que no sabe asignar. El rechazo lista todos los problemas a la vez, así que los corrige en una sola pasada.

El tipo de fila da las columnas:

- El texto, los números, los booleanos, las fechas y las marcas de tiempo se asignan a sus tipos de columna. Las listas siguen siendo listas, y los objetos anidados se convierten en tipos con nombre.
- En Python un tipo de fila es una dataclass, un `TypedDict`, un `NamedTuple`, un modelo de Pydantic o cualquier clase con campos anotados. Las filas de un modelo de Pydantic se envían tal como las da `model_dump(by_alias=True)`, así que un campo con alias se convierte en una columna con el nombre del alias.
- En TypeScript un tipo de fila es una interfaz, un alias de tipo o una clase.
- Una función `@table` también puede devolver o producir Arrow en lugar de filas: un `Table`, `RecordBatch` o `RecordBatchReader` de pyarrow en Python, o un `Table` o `RecordBatch` de apache-arrow en Node. Arrow se envía tal cual, con sus columnas emparejadas por nombre con las del tipo de fila, y cualquier columna que el tipo de fila no declare se descarta. Python convierte cada columna a su tipo declarado; en Node cada columna ya debe tenerlo.
- Una columna decimal admite hasta 29 dígitos enteros y 9 decimales. Un valor con más se rechaza por su nombre y nunca se redondea.
- La documentación propia de un campo se convierte en la descripción de su columna cuando registra la tabla: un `Field(description=...)` de Pydantic, o un comentario de documentación en una propiedad de TypeScript.
- Un tipo de fila laxo (`Any` o un `dict` en Python, `any`, `unknown` o un `Record` en TypeScript) no tiene columnas que leer, así que se rechaza, nombrando la función. Declare una fila tipada cuyos campos sean las columnas. Un solo campo de una fila tipada puede ser laxo; se convierte en una columna JSON.

### Etiquetas de una tabla {: #table-tags }

Una línea `@table` puede llevar las etiquetas de la tabla: `@table tags=a,b,c`. Provisa las aplica cuando la tabla se registra por primera vez, como etiquetas suministradas por su origen. La sintaxis es la misma en todos los lenguajes. Cada SDK escribe la misma línea a partir de una lista de nombres: `@table(tags=["a", "b"])` en Python, `table(fn, { tags: ["a", "b"] })` en TypeScript, `provisa.Tags("a", "b")` dado a `provisa.Table` en Go y `table!(f, tags = ["a", "b"])` en Rust.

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

- Cada nombre es una etiqueta que ya existe, integrada o creada por su organización, y que se aplica a una tabla. El registro rechaza cualquier otra etiqueta, nombrando el origen y la etiqueta.
- Se aplican una sola vez, en el primer registro de la tabla. Una sincronización posterior del código no las vuelve a aplicar ni las quita, de modo que una etiqueta que alguien quita sigue quitada.
- Escriba `tags=` una vez por función, con los nombres separados por comas y sin espacios. Un segundo `tags=`, un nombre vacío, un nombre escrito dos veces u otro texto después de `@table` se rechaza, nombrando la función.
- Las etiquetas son de la tabla. Una columna no recibe ninguna etiqueta de este modo.

### Parámetros {: #parameters }

Una función `@table` o `@stream` admite hasta dos parámetros, en este orden:

- **Sus entradas**: un objeto cuyos campos son los parámetros de la tabla. En Python es una dataclass, un `TypedDict`, un `NamedTuple` o un modelo de Pydantic; en TypeScript, una interfaz o un alias de tipo.
- **Su contexto de lectura**: un `ReadContext`, lo que la lectura pide de las filas (vea [El contexto de lectura](#read-context)).

Cualquiera de los dos puede omitirse. Cualquier otra firma se rechaza, nombrando la función. Esta puntúa una cuenta:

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

Cada campo del objeto de entradas es un parámetro. En GraphQL un parámetro es un argumento del campo:

```graphql
{
  churnRisk(account_id: "A-1042") {
    score
    reasons
  }
}
```

En SQL es una condición `_nf_`:

```sql
SELECT score, reasons
FROM accounts.churn_risk
WHERE _nf_account_id = 'A-1042'
```

- Un campo sin valor predeterminado es obligatorio. Una lectura que lo omite se rechaza antes de que se ejecute su código.
- Un campo con valor predeterminado es opcional. Si lo omite, se aplica su valor predeterminado.
- La documentación propia de un campo (un `Field(description=...)` de Pydantic, un comentario de documentación en una propiedad de TypeScript) se convierte en la descripción de su parámetro.
- Un steward puede seguir haciendo obligatorio uno opcional.
- Un parámetro es una entrada, nunca un filtro. Un campo con el nombre de una columna devuelta, como `region`, es la entrada `_nf_region`. Una condición sobre la columna `region` llega a su función a través de su contexto de lectura.

Los comandos y las funciones `@columns` conservan sus propios parámetros, cada uno como su propio argumento.

### Qué llega a su función {: #what-reaches-your-function }

Una llamada recibe las entradas de la lectura y su contexto de lectura, y nada más de la petición. Su función nunca ve quién pregunta. La identidad y los roles de quien llama se quedan en Provisa, que gobierna las filas que devuelve su función.

### El contexto de lectura {: #read-context }

A una función que declara un parámetro `ReadContext` se le dice qué pide la lectura de sus filas:

| Campo | Contiene |
|---|---|
| `filters` | Cada condición que la lectura pone sobre una columna devuelta: `column`, `op` (`eq`, `ne`, `gt`, `gte`, `lt`, `lte`, `in`, `like`) y `value` |
| `order_by` | Las claves de ordenación de la lectura: `column`, `descending`, `nulls_first` |
| `limit` | El máximo de filas que conserva la lectura, con su desplazamiento sumado; ninguno cuando cuentan todas las filas |
| `columns` | Las columnas devueltas que nombra la lectura |
| `keys` | Las claves de join de un `@loader` (vea [Claves por lotes](#batched-keys)); ninguna en otro caso |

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

En TypeScript, `import type { ReadContext } from "@provisa/services"`. En Go, el parámetro que sigue a la struct de entradas es un `provisa_services.ReadContext`, con los campos `Filters`, `OrderBy`, `Limit` (nil cuando cuentan todas las filas), `Columns` y `Keys`.

Todo lo que hay en el contexto es una indicación. Provisa aplica la sentencia completa a las filas que devuelve su función, así que una función puede ignorar cualquier parte, o relajar un filtro, y seguir devolviendo la respuesta correcta. Para el límite rige una regla:

- **Si aplica el límite, aplique antes todos los filtros y el orden.** Si no, ignórelo. Una función que recorta al límite antes de un filtro dejaría a Provisa con demasiadas pocas filas.

Provisa solo da un límite cuando la lectura limita las propias filas de la tabla: una lectura de la tabla sola, sin agrupación, agregado, ventana ni `DISTINCT`, donde cada condición es uno de los filtros y cada clave de ordenación es una columna. Un filtro se da cuando compara una columna devuelta con un valor, en una condición unida a las demás con `AND`. Una condición bajo `OR` o `NOT`, o sobre una expresión, no se da, y tampoco un límite que venga después.

El contexto vale para una lectura que va directamente a su función, y para una que un motor envía al host de un origen construido. Una lectura que aterriza su tabla da un contexto vacío, y su función devuelve la tabla completa para sus entradas (vea [Leer una tabla](#reading-a-table)).

### Claves por lotes: `@loader` {: #batched-keys }

Un join puede llegar a una tabla de código, con las filas de otra tabla aportando sus parámetros: por ejemplo, clientes unidos a su puntuación de abandono. De forma predeterminada Provisa llama a la función una vez por cada conjunto distinto de entradas que dan las filas que se unen, y envía todas esas llamadas al worker en una sola petición.

Una función marcada con `@loader` se llama en cambio una vez por lote, el patrón que popularizó DataLoader de GraphQL.

- **Lo que recibe.** Las claves del lote llegan en su contexto de lectura, `context.keys`: un hash, un dict (un objeto en TypeScript) que va de un hash estable de cada clave a la propia clave. Una clave es un objeto JSON que contiene los valores de las filas que se unen para las entradas de la función. El propio objeto de entradas queda con sus valores predeterminados.
- **Sin duplicados.** Cada combinación distinta de valores aparece una vez.
- **Dispersas.** Un campo sin valor se omite de la clave, así que se aplica el valor predeterminado propio de la función, como en una llamada individual.
- **Lo que devuelve.** Un hash de cada clave que recibió a las filas de esa clave: filas normales de la tabla, ninguna o muchas. Provisa da las filas de cada clave a cada fila que se une y comparte la clave.
- **Emparejadas por hash.** La función rellena con valores predeterminados los campos que faltan en una clave dispersa, así que los valores que ve difieren de los de la fila que se une. Provisa calcula el hash, y la función solo devuelve las claves que recibió.
- **Tipadas como siempre.** La función sigue declarando solo su tipo de fila, una lista de filas. Go no tiene una unión de lista y hash, así que un loader de Go declara `map[string][]T` (vea [Go](#go)).
- **Tamaño de lote.** Limítelo, como hace `maxBatchSize` de DataLoader, con `@loader 100` en lugar de `@loader`. Provisa divide entonces las claves en lotes de ese tamaño y combina las respuestas por hash. Sin tamaño, un solo lote contiene todas las claves.
- **Rechazados.** Un `@loader` sin parámetro `ReadContext`, un tamaño que no es un entero positivo, dos tamaños en una función, y `@loader` en cualquier cosa que no sea un `@table`.

Use `@loader` cuando una llamada sobre muchas claves funciona mejor que muchas llamadas sobre una:

- Puntuar un modelo sobre un lote entero en una sola pasada vectorizada.
- Agrupar peticiones a una API o a un modelo de lenguaje que acepta muchas entradas a la vez.
- Preparar algo una vez por lote, como cargar un modelo o abrir una conexión.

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

    `@table(loader=100)` equivale a `@loader 100`.

Unida a una tabla de clientes, su contexto contiene claves como `{"9f2c...": {"customer_id": "637", "plan": "pro", "region": "EU"}, "41ab...": {"customer_id": "638"}, ...}`. La segunda clave solo lleva `customer_id`, así que su plan y su región toman los valores predeterminados. La función devuelve `{"9f2c...": [...], "41ab...": [...], ...}`.

### Transformaciones de columnas: `@columns` {: #column-transforms }

Una función marcada con `@columns` calcula columnas nuevas a partir de las columnas de filas que ya tiene, como dividir una dirección en sus partes, clasificar una descripción o enriquecer un nombre. Recibe un lote de filas y devuelve un resultado por fila, en el mismo orden.

Cada parámetro es una columna de entrada, que llega como una lista de los valores de ese lote en el orden de las filas. La función devuelve una lista con un objeto por fila de entrada, y los campos del objeto son las columnas de salida. En Python:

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

En TypeScript, declárela como `clean_address(raw_address: string[]): Promise<Address[]>` con `@columns` en su JSDoc.

Se registra como un comando, de una en una como cualquier otro. En la página **Comandos**, elija el origen y se le ofrecerán sus funciones `@columns` para elegir. La declaración de la función aporta las columnas de entrada y de salida. Regístrela en un dominio con los roles que pueden usarla.

Aplíquela en una lista de selección, y sus columnas de salida ocupan el lugar de la llamada:

```sql
SELECT id, clean_address(raw_address) FROM suppliers
```

Esto responde `id, street, city, country`. Renombre las salidas en una consulta externa si necesita otros nombres. La llamada tiene que ser un elemento de la propia lista de selección de la sentencia o de la lista de selección de una CTE (vea [Transformaciones de columnas en CTE](#column-transforms-in-ctes) más abajo). Una llamada en un `WHERE`, un `JOIN`, un `GROUP BY` o dentro de otra expresión se rechaza, igual que un alias sobre la llamada. Cada columna de salida es un paso con nombre del linaje de la proyección.

**Streaming.** Las transformaciones de columnas funcionan en streaming. La sentencia lee su entrada como lotes de registros Arrow; cada lote se recorta a 1.000 filas antes de enviarse a un worker, y las columnas de salida del worker se transmiten en cuanto se responde ese lote. El resultado nunca se materializa entero, así que la memoria se mantiene estable sea cual sea el número de filas, y las primeras filas llegan a quien llama antes de que se lean las últimas. Se conserva el orden.

Los workers ejecutan lotes en paralelo cuando define más de uno en el formulario del origen (`workers` en su mapeo, vea [Modo dev y workers](#workers)); cada worker añadido aumenta el rendimiento. Una función que no guarda estado entre llamadas es la que más se beneficia. Un lote respondido con un número de resultados distinto del de filas que recibió se rechaza, nombrando la función.

La función puede llamar a los servicios de Provisa, entre ellos el servicio de LLM, así que una sola llamada a un modelo puede limpiar, clasificar o enriquecer un lote entero. Cada llamada se mide y se limita contra el origen como cualquiera de sus otras llamadas ([Llamar a un modelo](#calling-a-model)).

Una vista que aplica una transformación de columnas se aterriza, la declare o no como vista materializada. Provisa la construye como construye una vista materializada, llamando a la función sobre las filas de la vista por lotes y guardando el resultado, y la vista se lee de esa tabla guardada. Una sentencia puede entonces filtrar, unir o agrupar por las columnas de salida como por cualquier otra. Las salidas se vuelven a calcular cada vez que se refresca la vista, según declare su frescura. No tienen calendario propio.

#### Transformaciones de columnas en CTE {: #column-transforms-in-ctes }

Una transformación de columnas también puede aparecer en una expresión de tabla común (CTE). La CTE se convierte en un paso preparado. Provisa la ejecuta antes por sí sola, leyendo su entrada, enviando las filas a la función en lotes de 1.000 filas y aterrizando las filas enriquecidas en una tabla temporal de la sesión. El resto de la sentencia se ejecuta después contra esa tabla.

```sql
WITH enriched AS (
    SELECT id, region, clean_address(raw_address) FROM suppliers
)
SELECT region, COUNT(*) AS n
FROM enriched
WHERE country = 'DE'
GROUP BY region
```

El filtro `WHERE country = 'DE'` no puede pasar más allá de la transformación (la columna es calculada), así que se ejecuta después de preparar la CTE. Pero las condiciones sobre columnas de entrada sí pueden bajar a la lectura de la CTE, y una clave de join de otra parte de la sentencia puede restringir las filas de la CTE antes de llamar a la función, de modo que solo se enriquecen las filas que la sentencia usa de verdad.

Se aplican dos reglas de delegación:

- Una condición sobre una columna de entrada cuyo valor se conoce antes de ejecutar la sentencia (un literal, un parámetro vinculado, una variable de sesión) se delega de inmediato a la lectura de la CTE.
- Cuando la CTE se une con un inner join a otra relación por sus columnas de entrada, ese lado se ejecuta primero y sus claves restringen la lectura de la CTE.

Cada regla se aplica solo donde deja la respuesta sin cambios. Una condición sobre una columna de salida calculada, una condición bajo `OR` y un outer join no activan ninguna delegación.

Las sentencias sin transformación de columnas se compilan y ejecutan exactamente como siempre; la lógica de preparación solo entra en juego cuando se llama a una transformación.

### Escribir en una tabla: comandos {: #writes }

Las escrituras de SQL y GraphQL en una tabla de código van a los comandos de su origen. Un `@command` se vincula a una operación de una tabla por su tipo de entrada:

| Operación | El comando recibe |
|---|---|
| `INSERT` | `rows`: una lista del tipo de fila de la tabla |
| `UPDATE` | `keys` y `changes`: una lista de los valores de clave primaria de la tabla, y después un objeto con algunos de los campos del tipo de fila, todos opcionales |
| `DELETE` | `keys` |

Un valor de clave es un objeto con las columnas clave de la tabla, o el propio valor cuando la clave es una sola columna. La tabla necesita una clave primaria para una actualización o un borrado.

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

La escritura funciona como en cualquier tabla:

- Una escritura se gobierna como cualquier escritura: la restricción de escritura del rol nombra las columnas que puede establecer, y sus reglas de fila se añaden al `WHERE` de una actualización o un borrado.
- Las filas de un `INSERT` llegan al comando de inserción por lotes.
- Un `UPDATE` o un `DELETE` lee primero las filas que toca: una lectura normal de las columnas clave de la tabla sobre el propio `FROM` y `WHERE` de la sentencia, joins incluidos, enrutada como cualquier lectura. Después se llama al comando con esas claves. Una actualización cuyo `SET` se calcula por fila (`SET total = total * 2`) se llama una vez por cada conjunto distinto de cambios.
- El recuento de filas afectadas es el número de filas escritas o de claves entregadas.
- Una mutación de GraphQL sobre la tabla sigue el mismo camino.
- La lectura y la llamada no son una sola transacción, así que una fila puede cambiar entre las dos.

Cuando dos comandos encajan en una operación, marque el que corresponde con `@insert <table>`, `@update <table>` o `@delete <table>`, donde `<table>` es la función `@table` de la tabla. Dos que encajan sin etiqueta se rechazan al registrar la tabla, igual que una etiqueta en un comando que no encaja. Una escritura en una tabla sin comando vinculado para ella se rechaza, nombrando la operación.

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

    `@command(update="orders")` y `@command(delete="orders")` son los otros dos.

### Relacionar dos tablas: resolvers de código {: #code-resolvers }

A veces los valores iguales de una columna no dicen qué filas de dos tablas van juntas. Una tienda está dentro de una región, un documento se parece a otro, o un nombre casi coincide. Un resolver de código lo decide con su propio algoritmo. Es un `@query` que recibe la tabla de origen y la tabla de destino como sus dos parámetros de tabla, en ese orden, y devuelve una fila por coincidencia. Cada fila lleva la clave de cada lado y cualquier otra columna que usted calcule, como una puntuación.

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

Registre la función como comando. Después, en la página Relaciones, añada una relación cuyo tipo de destino sea **Resolver de código**. Elija la tabla de origen y su clave, la tabla de destino y su clave, el resolver, y las columnas de sus filas que contienen cada clave. Provisa guarda la elección como objetos de tipos que ya tiene:

- una vista materializada sobre la llamada al resolver, `SELECT * FROM stores_in_regions('retail.stores', 'geo.regions') AS m`, con el nombre del id que usted da;
- `<id>`, una relación de unión de la tabla de origen a la tabla de destino a través de esa vista. Cypher la sirve como una arista con el id en mayúsculas como nombre, con las demás columnas de la coincidencia como propiedades: `MATCH (s)-[m:STORE_REGIONS]->(r) RETURN s.id, m.score, r.name`. GraphQL la sirve como un campo con el nombre del id que llega a las filas de destino coincidentes: `stores { store_regions { name } }`. La puntuación no es un campo de GraphQL; léala en Cypher. La vista no es un nodo de Cypher.

- **Aterrizado.** Las coincidencias se guardan como una tabla. Provisa las vuelve a calcular cuando cambia cualquiera de las dos tablas y, como muy tarde, tras el intervalo de refresco. Una vista sobre una llamada a un comando cuenta como entradas las tablas que recibe la llamada. Las coincidencias no se pueden calcular cada vez que se leen: Provisa ejecuta una llamada a un comando antes de expandir las vistas que lee una sentencia, así que una vista guardada solo como SQL nunca llamaría a su resolver.
- **Gobernado.** La construcción lee ambas tablas como el administrador de la organización, como hace la construcción de cualquier vista materializada. Una columna de la vista es visible para los roles que ven ambas claves. Seguir `<id>` lee la vista y la tabla de destino bajo las propias reglas de fila y la visibilidad de columnas de quien lee.
- **Rechazado.** Un comando que no es un `@query` de código, que no recibe exactamente dos tablas, que recibe cualquier otro argumento o cuyas filas carecen de alguna de las claves se rechaza al guardar la relación, con el motivo.
- **Una sola cosa.** La vista y la relación llevan el id del conjunto, y solo se cambian o retiran como conjunto. La página Relaciones ofrece **Cambiar resolver de código** y **Retirar resolver de código** en la relación. Editar o borrar cualquiera de las dos en su propia página se rechaza, nombrando el conjunto. Retirar el conjunto retira ambas, y sus nombres siguen ocupados.

#### Mantener las coincidencias de forma incremental: `@change` {: #code-resolver-change }

De forma predeterminada cada refresco vuelve a ejecutar el resolver y sustituye todas las coincidencias. Cuando eso cuesta demasiado, añada una segunda función al mismo origen, marcada con `@change`. Provisa le pide entonces solo las coincidencias que cambiaron desde la última ejecución.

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

Los `Store` y `Region` propios de la función solo nombran las columnas clave que lee.

Las cuatro líneas de etiqueta indican lo que solo usted sabe.

| Línea | Indica |
|---|---|
| `table=` | La tabla aterrizada que esta función mantiene fresca. Para un resolver de código es el id que dio al conjunto. |
| `key=` | Las columnas que identifican una coincidencia, separadas por comas. |
| `removed=` | La columna que es verdadera cuando una coincidencia ya no se cumple. |
| `cursor=` | La columna cuyo valor ordena los cambios. |

La función recibe las dos tablas del resolver y un parámetro más, el cursor. Provisa pasa el mayor valor de cursor que guardó tras la última ejecución correcta. Su función devuelve las coincidencias que cambiaron después de él. Provisa hace upsert de cada fila devuelta por su clave y borra la clave de una fila cuya columna de eliminación es verdadera. La función nunca sabe dónde se guardan las coincidencias.

En la primera ejecución y en cada reconstrucción completa Provisa no pasa ningún cursor, y su función devuelve todas las coincidencias. Una sola función sirve para ambos casos, así que escriba la rama sin cursor para que devuelva el resultado completo.

Actívelo en el formulario del resolver de código de la página Relaciones. Marque **Mantener las coincidencias de forma incremental** y defina **Reconstrucción completa cada (segundos)**. El intervalo es obligatorio. Una reconstrucción completa corrige lo que los cambios hayan pasado por alto, y Provisa no guarda el ajuste sin él. Un refresco completo de la vista hecho por un administrador también es una reconstrucción completa.

Una vista que usted define sobre un comando de código tiene el mismo ajuste en su pestaña **Carga**, como **Mantenimiento incremental** con su propio **Reconstrucción completa cada (segundos)**.

- **No disponible sin `@change`.** Cuando el origen del resolver no declara ninguna función `@change` para la tabla, la casilla está desactivada y su icono de ayuda lo indica. Un guardado que la activa por otra vía, como la API, se rechaza con el mismo motivo.
- **Desactivado significa completo.** Con el ajuste desactivado, cada refresco ejecuta la función propia del resolver y nunca se llama a `@change`.
- **Resultados rechazados.** Un refresco falla, no aplica nada y conserva el cursor anterior cuando una fila devuelta carece de una columna clave, cuando una clave aparece dos veces en un resultado o cuando un cursor devuelto es anterior al guardado. El último error de la vista nombra la función y el fallo de la fila.

### De dónde viene el código {: #where-the-code-comes-from }

- **Un paquete.** Un paquete npm para Node, un paquete de PyPI para Python o un módulo de Go para Go, en una versión exacta (la de un módulo de Go es `v1.2.0`).
- **Un repositorio Git.** Un commit completo de 40 caracteres, con un subdirectorio si el código no está en la raíz.
- **Una subida.** Un `.zip`, `.tgz` o `.tar.gz` del código.
- **Una carpeta de su máquina.** **Elegir carpeta** comprime la carpeta en su navegador, sin `node_modules`, `.venv`, `__pycache__` ni `.git`, y la sube como archivo del origen. En un navegador que puede conservar la carpeta (Chrome, Edge), **Guardar** la comprime y la envía de nuevo; otro navegador le vuelve a pedir la carpeta.
- **Un directorio del servidor.** En una instalación de una sola organización, un directorio dentro de los que permite el operador. Se lee donde está, así que la siguiente consulta lee cualquier edición. Un servidor de muchas organizaciones lo rechaza.

Todos los orígenes salvo el directorio del servidor quedan fijados, así que el origen ejecuta exactamente lo que se guardó.

- **Módulo de entrada.** Cuando el código Python tiene más de un módulo de nivel superior, nombre aquel por el que se entra.
- **Paquete.** El código Go es un módulo; sus funciones son las de un paquete, el paquete raíz del módulo salvo que nombre otro por su directorio (`feeds`).
- **Abrir en VS Code.** Un directorio del servidor se abre en su VS Code instalado; un origen Git se abre en su commit en vscode.dev. Un paquete o una subida no tiene ese enlace.

### Instalar dependencias {: #installing-dependencies }

El código con dependencias necesita un lockfile, y cada instalación lo sigue exactamente. Sin él, un paquete que declara dependencias se rechaza, y el rechazo le indica que añada uno.

| Entorno de ejecución | Lockfile |
|---|---|
| Node.js | `package-lock.json` o `npm-shrinkwrap.json` |
| Bun | `bun.lock` o `bun.lockb` |
| Deno | `deno.lock` |
| Python | `uv.lock` (con su `pyproject.toml`), `pylock.toml`, o un `requirements.txt` con `--hash` en cada línea |
| Go | `go.sum` |

- **Incluido o aportado.** El código que incluye su propio lockfile se instala a partir de él: un repositorio Git, una subida o una carpeta que lo tenga, o un paquete npm cuyo autor publicó `npm-shrinkwrap.json` (npm nunca publica `package-lock.json`). La mayoría de los paquetes npm, y los paquetes de Python de PyPI, no incluyen ninguno, así que aporte un lockfile junto a ellos.
- **Por qué importa.** Sin él, dos instalaciones del mismo código pueden diferir, y una prueba que pasa hoy puede fallar mañana por una nueva versión de una dependencia.
- **Una imagen construida ya está fijada.** Una vez que [construye la imagen del origen](#running-on-a-remote-host), sus dependencias están dentro. Un lockfile importa para el modo dev y para cada nueva construcción.
- **Sin scripts de instalación.** npm instala con `--ignore-scripts`, y Python solo instala wheels, sin compilar nunca desde una distribución de código fuente. Go no ejecuta ningún código mientras obtiene módulos, y cada módulo se comprueba contra el `go.sum` del código; uno que no cubre se rechaza por su nombre.
- **Sus registros.** Los paquetes vienen de los registros npm, índices de PyPI, proxies de módulos de Go y hosts Git propios de su organización, introducidos una vez en **Admin → Registros de paquetes**. El registro npm público, PyPI y el proxy de módulos de Go no necesitan entrada. Vea [Registros de paquetes](package-registries.md).
- **En caché.** Una instalación se guarda en caché por el hash del contenido del código, así que el mismo código se instala una vez.

El formulario del origen muestra un enlace a la sección de referencia del lenguaje que elija: Python, Node, Go, Rust o Spark. El enlace abre la página Docs de la aplicación en esa sección.

### Node {: #node }

- El código Node se ejecuta en Node.js, Bun o Deno, el que elija.
- Las etiquetas van en JSDoc, y los tipos vienen de TypeScript.

La cuenta puntuada en TypeScript:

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

    Cada envoltorio devuelve la función que recibe. Su tipo lleva la etiqueta, que es todo lo que las declaraciones conservan de ella, así que la exportación es un `const`.

El `churnScore` por lotes en TypeScript:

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

    `{ loader: 100 }` equivale a `@loader 100`.

### Go {: #go }

- El código Go se ejecuta como un solo programa: Provisa compila su paquete dentro de su host una vez por versión del código, con la cadena de herramientas de Go fijada (1.27.3). Un `go.mod` que pide un Go más nuevo se rechaza.
- Las etiquetas van en el comentario de documentación, cada una en su propia línea, y los tipos vienen de la firma de la función. Se ofrece una función exportada; un método o una función no exportada, no.
- Una función recibe primero un `context.Context` opcional, que se cancela cuando se detiene la lectura, después una struct con sus entradas y después el contexto de lectura, un `provisa_services.ReadContext`. Cualquiera de los tres puede omitirse. Un campo puntero de las entradas es una entrada opcional; cualquier otro campo es obligatorio.
- Un campo recibe el nombre que le da `encoding/json`: su etiqueta `json` o, si no, su nombre en Go.
- Un `@table` devuelve `[]T`, `([]T, error)`, `iter.Seq[T]` o `iter.Seq2[T, error]`. Un `@stream` devuelve `iter.Seq2[T, error]`; una fila que produce con un error termina el flujo con ese error.
- Un tipo `string` con constantes propias es un enum de ellas; `time.Time` es una marca de tiempo.
- Un `@loader` recibe el contexto de lectura y devuelve `map[string][]T`, el hash de cada clave que recibió a las filas de esa clave, con o sin error. Go no tiene una unión de lista y mapa, así que una lectura que no es la de un join no da claves, y las filas del loader son las de todas las claves que responde.
- `@discover` no se ofrece para Go: solo se lee de un origen de código Python.

La cuenta puntuada en Go:

=== "Comentario de documentación"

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

La pestaña SDK registra la función con `provisa.dev/sdk/go`, un módulo normal que su `go.mod` requiere y su `go.sum` fija. Un registro es un `var _ =` a nivel de paquete cuyo valor nombra una función exportada de nivel superior del paquete; Provisa lo lee como las etiquetas que representa, sea cual sea el nombre que reciba la importación:

| Registro | Etiqueta |
|---|---|
| `provisa.Table[I, R](F)`, `provisa.Stream[I, R](F)` | `@table`, `@stream` |
| `provisa.Command(F)`, `provisa.Query(F)`, `provisa.Columns(F)` | `@command`, `@query`, `@columns` |
| `provisa.OnStart(F)`, `provisa.OnStop(F)`, `provisa.Health(F)` | `@on-start`, `@on-stop`, `@health` |
| `provisa.Change(F, "t", []string{"k"}, "removed", "seq")` | `@change table=t`, `key=k`, `removed=removed`, `cursor=seq` |
| opción `provisa.Requires("NAME")`, `provisa.Requires("NAME", provisa.Secret)` | `@requires NAME`, `@requires NAME:secret` |
| opción de tabla `provisa.Loader()`, `provisa.Loader(N)` | `@loader`, `@loader N` |
| opción de comando `provisa.Insert("t")`, `provisa.Update("t")`, `provisa.Delete("t")` | `@insert t`, `@update t`, `@delete t` |

- `I` es la struct de entradas, `provisa.NoInputs` cuando la función no recibe ninguna, y `R` es la fila. Go no infiere ninguna de las dos a través de las restricciones del SDK, así que hay que escribirlas.
- El compilador comprueba la firma de una función `Table`, `Stream`, `OnStart`, `OnStop` o `Health` contra las reglas de su etiqueta. Una función de comando, consulta, transformación de columnas o cambio puede recibir cualquier parámetro, así que Provisa las comprueba al leer el código.
- Los argumentos de cada opción son constantes. Un registro que nombra una closure, un método o una variable, una opción que no es una constante y una llamada al SDK fuera de un registro a nivel de paquete se rechazan, nombrando cada uno.
- `provisa.TableRef[Row]` es una tabla que recibe un comando o una consulta. Un origen con comentarios de documentación declara en su lugar su propio tipo genérico `TableRef`; Provisa reconoce cualquiera de los dos por su nombre.
- Los alias de columna `provisa.Text`, `BigInt`, `Double`, `Boolean`, `Timestamp` y `Json` son los tipos de Go que nombran.
- `provisa.ReadContext` es el contexto de lectura que recibe una forma escrita con el SDK, igual que `provisa_services.ReadContext`; Provisa da a una función cualquiera de los dos.

### Rust {: #rust }

- El código Rust es un crate de biblioteca. Provisa compila su crate dentro de su host una vez por versión del código, con la cadena de herramientas de Rust fijada. Un `rust-version` más nuevo que esa cadena de herramientas se rechaza.
- Las etiquetas van en el comentario de documentación `///`, cada una en su propia línea, y los tipos vienen de la firma de la función. Se ofrece un `pub fn` en la raíz del crate; una función dentro de un módulo, o una que no es `pub`, no.
- Una función `@table` o `@stream` no recibe nada, recibe una struct con sus entradas, su contexto de lectura, o sus entradas y después su contexto de lectura. Un campo `Option` es una entrada opcional; cualquier otro campo es obligatorio. Un comando recibe sus parámetros por valor, nunca prestados.
- El contexto de lectura es una struct que usted declara y llama `ReadContext`, con los campos del [contexto de lectura](#read-context) que lee. Provisa la reconoce por su nombre y le da el contexto que serde construye a partir de ella.
- Un campo recibe el nombre que le da serde: se leen `rename`, `rename_all`, `skip`, `flatten` y `default`.
- Un `@table` devuelve un `Vec<T>` o un `impl Iterator<Item = T>`. Un `@stream` devuelve un iterador; un elemento que es un `Result` termina el flujo con su error. Un `Result<T, E>` final es la forma en que falla una función.
- Un enum de variantes unitarias es un enum de sus nombres. El `DateTime` de chrono es una marca de tiempo, `NaiveDate` una fecha, el `Decimal` de rust_decimal un numérico y el `Value` de serde_json un json.
- Una función no es ni `async` ni genérica.
- Un `@loader` devuelve un mapa del hash de cada clave a las filas de esa clave, un `HashMap<String, Vec<T>>` o un `BTreeMap`. Una lectura de la tabla que no es la de un join no da claves, y Provisa toma las filas de todas las claves que responde la función.
- `@discover` solo se lee de un origen de código Python.

La cuenta puntuada en Rust:

=== "Comentario de documentación"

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

La pestaña SDK registra la función con el crate `provisa-sdk`, una dependencia normal en su `Cargo.toml` sin dependencias propias. Un registro es una macro invocada en la raíz del crate que nombra un `pub fn` en la raíz del crate. Provisa lo lee como las etiquetas que representa:

| Registro | Etiqueta |
|---|---|
| `table!(f)`, `stream!(f)` | `@table`, `@stream` |
| `command!(f)`, `query!(f)`, `columns!(f)` | `@command`, `@query`, `@columns` |
| `on_start!(f)`, `on_stop!(f)`, `health!(f)` | `@on-start`, `@on-stop`, `@health` |
| `change!(f, table = "t", key = ["k"], removed = "r", cursor = "c")` | `@change table=t`, `key=k`, `removed=r`, `cursor=c` |
| opción `requires = "NAME"`, `secret = "NAME"` | `@requires NAME`, `@requires NAME:secret` |
| opción de comando `insert = "t"`, `update = "t"`, `delete = "t"` | `@insert t`, `@update t`, `@delete t` |
| opción de tabla `loader = true`, `loader = N` | `@loader`, `@loader N` |

- Provisa reconoce un registro por su ruta: `provisa_sdk::table!`, el nombre que su `Cargo.toml` da a la dependencia (`p = { package = "provisa-sdk", ... }` lo convierte en `p::table!`), un `use provisa_sdk as p;` en la raíz, o un nombre que introduce un `use provisa_sdk::{table}` o `use provisa_sdk::*` en la raíz. No se sigue el `use` propio de un módulo.
- El compilador comprueba la firma de una función `table!`, `stream!`, `columns!`, `on_start!`, `on_stop!` o `health!` contra las reglas de su etiqueta, y que cada opción sea una que admite su registro. Su `ReadContext` es un tipo suyo, así que Provisa comprueba al leer el código que una función de lectura lo recibe después de sus entradas. Una función de comando, consulta o cambio puede recibir cualquier parámetro, así que Provisa las comprueba al leer el código.
- El valor de cada opción es un literal. Un registro que nombra cualquier cosa que no sea una función por su nombre, una opción que no es un literal y una macro del SDK invocada dentro de un módulo o de una función se rechazan, nombrando cada uno.
- Los alias `Rows<T>`, `Batch<T>` y `Results<T>` son `Vec<T>`, y `Stream<T>` es `Box<dyn Iterator<Item = T>>`. Los alias de columna `Text`, `BigInt`, `Double` y `Boolean` son `String`, `i64`, `f64` y `bool`.
- El SDK no tiene `TableRef` ni `ReadContext`: el host decodifica cada argumento y el contexto de lectura con serde, y el SDK no depende de serde. Declare su propio tipo genérico `TableRef` y su propio `ReadContext`, como hace un origen con comentarios de documentación; Provisa reconoce cada uno por su nombre.

## Despliegue {: #deployment }

### Modo dev y workers {: #workers }

De forma predeterminada un origen se ejecuta en el servidor de Provisa; este es el modo dev.

- Su código se ejecuta en un proceso worker propio, uno por origen y versión de su código en cada proceso de Provisa, que arranca en su primera llamada.
- Un worker que falla hace fallar las llamadas en curso, nombrando el origen y la función. La siguiente llamada arranca uno nuevo.
- Una llamada se cancela cuando vence el plazo de su petición. Se le dice al worker que la detenga, y la petición en espera se libera de inmediato.

### Leer una tabla {: #reading-a-table }

Cómo llega una lectura a su función depende de qué más lee:

- **Una lectura solo de las tablas de un origen de código** va directamente a su función. No se aterriza nada. Provisa la llama con las entradas de la lectura y su contexto de lectura, y aplica la sentencia completa a las filas que devuelve.
- **Una lectura que une otras tablas** es del motor de federación. La tabla de un origen en modo dev se aterriza para ella. Su función recibe las entradas de la lectura y un contexto vacío, y devuelve la tabla completa para ellas, que se conserva bajo esas entradas durante el TTL de caché de la tabla.
- **La tabla de un origen construido** en un join así se lee en vivo desde su host remoto, que el motor adjunta como un catálogo de Postgres. El host da a su función el contexto de lectura de la parte de la sentencia que le envía el motor. Se aterriza en cambio cuando su origen está replicado o fijado, cuando la tabla se conserva para siempre, cuando declara un TTL de aterrizaje mayor que 0, o en un motor que no puede adjuntar un host.

En cualquier caso, la visibilidad, las máscaras y las reglas de fila se aplican a las filas, como en cualquier tabla. Los argumentos se pasan como cualquier parámetro de tabla: condiciones `_nf_` en SQL, argumentos de campo en GraphQL.

### Ejecutar en un host remoto {: #running-on-a-remote-host }

Cuando su código necesita una máquina que no es el servidor, como un equipo con GPU o un host dentro de otra red, construya su imagen y ejecútela allí. El origen pasa entonces al modo construido, y sus tablas, concesiones y lectores siguen siendo los mismos.

**Construir la imagen.**

- Guarde primero el origen en modo dev, para que su código se lea y quede fijado.
- En **Host remoto** de su formulario, elija la arquitectura (Linux x86-64 o ARM64) y adónde va la imagen: uno de los registros de contenedores de su organización (**Admin → Registros de contenedores**) o una descarga.
- Provisa monta la imagen por sí mismo, sobre una base mínima, sin daemon de Docker: el código en su hash fijado, sus dependencias instaladas para esa plataforma a partir de su lockfile a través de sus registros de paquetes, el entorno de ejecución fijado y el programa del host remoto. Nada de la imagen se ejecuta mientras se construye.
- La etiqueta de la imagen lleva el hash del código y la versión de Provisa, y sus labels nombran el entorno de ejecución, el hash del código y las exportaciones.

**Ejecutarla.** El formulario muestra un servicio compose para la imagen. Cargue antes una imagen descargada con `docker load -i <file>`. El contenedor escucha en el 7443 y guarda su identidad en su volumen. El puerto del host se elige con `PROVISA_HOST_PORT`; el servicio no arranca sin él.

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

En su primer arranque el contenedor escribe en su log una línea que empieza por `pairing code:`.

**Su memoria y su disco.** El contenedor responde cada sentencia con un DuckDB embebido, acotado por tres ajustes: `codesource.duckdb_memory_mb`, `codesource.duckdb_threads` y `codesource.duckdb_spill_cap_mb`. Provisa se los da al contenedor al emparejarse y con cada llamada, y el contenedor guarda los últimos en su volumen de estado, así que vuelve a estar acotado tras un reinicio. Una sentencia que necesita más memoria vuelca al volumen de volcado. El límite solo se cumple si dimensiona ese volumen a él con la cuota de su plataforma. Una sentencia que llena el volumen se rechaza, y el rechazo nombra `codesource.duckdb_spill_cap_mb`. Un origen en modo dev ejecuta sus sentencias en el propio DuckDB de Provisa, con la misma memoria y los mismos hilos, y vuelca al directorio de datos sin límite.

**Conectarlo.**

- En el formulario, introduzca el host en el que Provisa llega al contenedor, el puerto que publicó y el código de emparejamiento. En una red Docker compartida o en Kubernetes, introduzca el nombre del contenedor o del Service y 7443, sin publicar nada.
- Provisa se empareja con el contenedor mediante TLS mutuo. El código se usa una vez; a partir de entonces cada lado solo acepta al otro.
- Provisa comprueba que el contenedor ejecuta el código del origen y ofrece sus exportaciones, y después pasa el origen al modo construido.
- Cada proceso de Provisa mantiene sus propias 8 conexiones con el host, una por cada llamada que ejecuta a la vez, y vuelve a conectar si el host deja de responder. Mientras no responde, las lecturas de las tablas del origen fallan y nombran el host.

**Si el código cambia.**

- Un contenedor que vuelve ejecutando otro código se rechaza hasta que un steward revisa el código y lo vuelve a fijar desde el formulario.
- Para cambiar el propio código, vuelva a pasar el origen a dev, guarde el código nuevo y construya de nuevo.

### Los servicios de Provisa {: #provisas-services }

Su código puede importar un módulo que Provisa siempre proporciona en el servidor: `provisa_services` en Python y Go, `@provisa/services` en Node.js, Bun y Deno. No hay que instalar nada, y no está en ningún registro de paquetes. Fuera de Provisa no existe, así que sus pruebas lo simulan.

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

En Go las llamadas tienen los mismos nombres, en mayúscula (`ps.Cache.Set`, `ps.HTTP.Get`, `ps.LLM.BaseURL`, `ps.DQ.Dataset`, `ps.Log`, `ps.Audit`), y cada una devuelve un `error` al final. Todas las llamadas salvo `ps.LLM.BaseURL` reciben primero un `context.Context`: dé a su función un `context.Context` inicial y páselo, porque es lo que vincula la llamada a la petición que atiende su código. Su `go.mod` no necesita nombrar el módulo. Para compilar fuera de Provisa, apúntelo a su propio mock con un `replace provisa_services => ./mock`; en el servidor el módulo de Provisa ocupa su lugar.

| Llamada | Qué hace |
|---|---|
| `secrets.get(name)` | Uno de los secretos declarados del origen, leído de la bóveda en ese momento. Vea [Secretos](#secrets). |
| `settings.get(name, default)`, `settings.all()` | Los ajustes del origen, desde **Ajustes** en su formulario, que un steward puede cambiar sin cambiar el código. Uno que falta sin valor predeterminado lanza un error. |
| `cache.get(key, default)`, `cache.set(key, value, ttl)`, `cache.delete(key)` | La caché propia del origen, compartida por todos sus workers. Un valor es cualquier cosa que quepa en JSON, de hasta 1 MB, que se conserva `ttl` segundos o hasta que se sustituye. |
| `vectors.upsert(items, model)`, `vectors.search(query, k, model)`, `vectors.embed(texts, model)`, `vectors.delete(ids)` | La colección de vectores propia del origen, para sus propios datos de referencia. Un elemento tiene un `id` y un `text` o un `vector`; un texto lo vectoriza uno de los modelos vectoriales de su organización. No puede buscar en sus tablas gobernadas, cuyos datos solo llegan al código como parámetros. |
| `http.get(url)`, `http.post(url, ...)` | Una petición que Provisa hace por el código, a través del proxy de salida y las autoridades de certificación del despliegue. El host debe estar en la lista de salida permitida, y cada petición se registra en el registro de auditoría. |
| `llm.chat(model, messages)`, `llm.embeddings(model, input)`, `llm.base_url()` (`llm.baseUrl()` en JavaScript) | El servicio de LLM de Provisa. Vea [Llamar a un modelo](#calling-a-model). |
| `dq.dataset(name)`, `dq.product(id)` | La calidad de datos de un conjunto de datos (`domain.table` o el id de su tabla) o de un producto de datos, tal como la muestra el dominio meta al rol de la petición que atiende su código. Para un conjunto de datos: las tablas de comprobación que lo examinan, cada una con su descripción, contrato, producto asignado y última ejecución (su resultado, hora y comprobaciones fallidas), y sus perfiles con la última ejecución de cada uno. Para un producto: sus promesas, expectativas, comprobaciones de socios y huérfanos. |
| `log(message, level, fields)`, `metric(name, value, kind, attributes)` | Una línea de log, y un punto de métrica llamado `code_source.<name>`, asociados a la petición que atiende su código. |

- Una llamada que el servicio rechaza lanza un `ServiceError` que nombra el servicio y dice por qué.
- Los servicios responden al código que se ejecuta en el servidor de Provisa. En un host remoto cada llamada lanza un error.

#### Secretos {: #secrets }

La clave de una API de pago va en la bóveda de su organización, no en el código.

- En **Secretos** del formulario del origen, elija los secretos de la organización que el código puede leer. En un archivo de configuración, enumérelos en el mapeo del origen:

    ```yaml
    mapping:
      secrets: [openrouter]
    ```

- Un nombre solo es el secreto de la organización con ese nombre. Para leer en su lugar una variable de entorno del despliegue, dé la referencia: `secrets: {openrouter: "${env:OPENROUTER_API_KEY}"}`.
- La lista hace referencia a la bóveda y nunca copia un valor, así que una configuración que nombra un secreto que nadie ha guardado todavía se carga igualmente.

Su código lee un secreto con `secrets.get(name)`, o directamente de `$PROVISA_SERVICES/secrets/<name>`:

```python
import os, urllib.request
key = urllib.request.urlopen(f"{os.environ['PROVISA_SERVICES']}/secrets/openrouter").read().decode()
```

```typescript
const key = await (await fetch(`${process.env.PROVISA_SERVICES}/secrets/openrouter`)).text();
```

- `PROVISA_SERVICES` es la única variable de entorno que recibe su código. La petición pasa por el mismo proxy de salida que el resto de su tráfico, y el propio proxy la responde; nada más de Provisa es accesible por esa vía.
- La dirección lleva un token que solo tiene el worker de este origen. Solo lee los nombres que enumera el origen, y deja de funcionar cuando se detiene el worker.
- Cada lectura resuelve el secreto en la bóveda en ese momento, así que un secreto rotado surte efecto en la siguiente lectura.
- Un nombre que el origen no enumera se rechaza, igual que un secreto que no se puede resolver. El rechazo nombra el secreto, nunca su valor.
- Cada lectura se registra en el registro de auditoría de la organización con el origen, el nombre y la hora. Ningún valor se escribe nunca en un log.
- El host donde está la API tiene que seguir estando en la lista de salida permitida.

#### Llamar a un modelo {: #calling-a-model }

Su código puede llamar a un modelo de lenguaje a través de Provisa en lugar de tener una clave de proveedor. `$PROVISA_SERVICES/llm/v1` es un endpoint compatible con OpenAI, así que cualquier SDK de OpenAI funciona con su URL base apuntada allí. La dirección es la credencial, así que la clave que pide el SDK puede ser cualquier texto.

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

- **Por función.** Nombre un modelo como `provisa:<role>` y obtendrá el modelo que su organización asigne a esa función en **Admin → Modelos de IA**; sigue esa elección cuando un administrador la cambia. También puede nombrar un modelo directamente cuando está asignado a una función.
- **Embeddings.** `$PROVISA_SERVICES/llm/v1/embeddings` admite cualquiera de los modelos vectoriales de su organización.
- Cualquier otro modelo se rechaza.
- La llamada sale a través de los proveedores, endpoints y claves propios de su organización, y lo que envía pasa antes por las reglas de redacción de Provisa.
- No se ofrece streaming. Envíe `stream: false`, que es el valor predeterminado.

## Salvaguardas {: #safeguards }

### El sandbox {: #the-sandbox }

- Su código se ejecuta en su propio proceso worker, en un sandbox. Puede leer su propio código instalado y nada más del disco.
- Solo puede llegar a los hosts de la lista de salida permitida del despliegue, a través de un proxy que ejecuta Provisa, y nunca a los puertos propios de Provisa.
- Un host que no puede proporcionar el sandbox se niega a arrancar el worker y nombra lo que falta; el código nunca se ejecuta sin confinar. En Windows, los orígenes de código se rechazan.
- En un host remoto, la política de red del contenedor es el límite de salida del código. La lista de salida permitida del servidor se aplica al modo dev.

### Rechazos {: #refusals }

Cada uno de estos casos se rechaza, antes de que se ejecute su código donde es posible:

- Una etiqueta desconocida o un tipo que Provisa no sabe asignar, con todos los problemas de una función a la vez.
- Una lectura que omite un parámetro obligatorio.
- Una función `@table` o `@stream` cuyos parámetros no son `(inputs, context)`, y una declaración `@loader` que no admite.
- Una escritura en una tabla de código sin comando vinculado para ella, una actualización o un borrado en una sin clave primaria, y dos comandos que encajan en una operación sin etiqueta que los distinga.
- Un paquete con dependencias y sin lockfile.
- Un directorio del servidor fuera de los permitidos, o en un servidor de muchas organizaciones.
- Un host remoto que ejecuta un código distinto del que tiene fijado el origen.
- Un secreto que el origen no enumera, un modelo que no está permitido, una llamada a un servicio que el servicio no responde.

### Medición y límites {: #metering }

- Cada llamada a un modelo se registra para el origen, con el modelo, sus tokens y su coste según la entrada del modelo en **Precios de modelos de Polly**, y se escribe en el registro de auditoría de la organización.
- Para limitar lo que gasta un origen, defina **Límite mensual de LLM** en su formulario, en USD. En un archivo de configuración va en el mapeo:

    ```yaml
    mapping:
      llm: {cap_usd: 20}
    ```

- Un origen con límite solo puede llamar a modelos que tengan un precio allí.
- Una vez que su gasto del mes (UTC) alcanza el límite, sus llamadas se rechazan hasta que cambia el mes. Las llamadas ya en curso cuando se alcanza el límite terminan igualmente, así que el mes puede cerrar ligeramente por encima del límite.

### Gobierno sobre los resultados {: #governance }

- Las filas de su función se comprueban contra las columnas de la tabla.
- Después se les aplican la visibilidad, las máscaras y las reglas de fila para cada lector, como en cualquier tabla.
- Su código solo ve los datos de una tabla gobernada como los parámetros que le da una lectura.

### Trazas {: #tracing }

- Cada llamada a su código se traza como parte de la petición que la desencadenó: la función, su tipo, cuántos argumentos recibió (nunca sus valores), las filas y lotes que devolvió, su duración y la CPU del worker.
- Cada llamada a un servicio se traza del mismo modo.
- Con el nivel de detalle de trazas normal, estos datos están en el span de la petición; con el nivel de depuración, cada llamada es un span propio.
- Si su código usa OpenTelemetry, sus spans se unen a la misma traza.

## Referencia del lenguaje {: #language-reference }

La referencia de cada lenguaje enumera cada anotación, decorador, macro y tipo que pueden usar sus resolvers, con un ejemplo.

### Referencia de Python {: #python-reference }

Un resolver de Python es un módulo cuyas funciones llevan etiquetas en el docstring. No importe nada de Provisa salvo que quiera el contexto de lectura, `TableRef` o el SDK opcional.

#### Etiquetas

Escriba cada etiqueta en su propia línea dentro del docstring de la función, o use el decorador de `provisa_sdk`, que añade la misma línea al docstring por usted.

**`@table`**

La función devuelve las filas de una tabla como cualquier iterable: una lista, un generador o un iterable asíncrono. Las columnas vienen de los campos del tipo devuelto.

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

Un `@table` cuya tabla se registra con las etiquetas `a`, `b` y `c` (vea [Etiquetas de una tabla](#table-tags)).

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

Marca una función `@table` como cargador por lotes. Provisa la llama una vez por lote de claves de join y pasa las claves en el contexto de lectura. Con `@loader N`, cada lote tiene como mucho `N` claves.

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

La función es un generador. Cada fila se entrega cuando se produce, en las superficies que sirven suscripciones.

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

La función se ejecuta como una mutación.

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

Vincula un comando a un tipo de escritura SQL sobre `TABLE`. Úselo cuando dos comandos encajan en la misma firma de escritura y Provisa necesita saber cuál es cuál.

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

Un comando de tipo `query`. Se usa para resolvers de código y para comandos que devuelven filas.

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

Una transformación de columnas por lotes. Cada parámetro es una columna de entrada (una lista de valores en el orden de las filas), y la función devuelve un objeto de resultado por fila de entrada.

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

Marca la función que mantiene fresca de forma incremental la tabla aterrizada de un resolver de código. Cada argumento va en su propia línea de etiqueta.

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

Se llama una vez cuando arranca el código. No recibe nada, o recibe un mapeo con los valores de configuración del origen.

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

Se llama una vez cuando se detiene el código. No recibe nada.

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

Devuelve el estado del código como texto. Se llama periódicamente para comprobar el worker.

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

Declara un valor de configuración que necesita el código. Quien añade el origen lo rellena. Ponga uno por valor. Con `:secret`, el valor se trata como una credencial y nunca se muestra en la interfaz.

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

Una sola función cuyo valor devuelto (un `provisa_services.Discovered`) genera tablas, consultas y comandos en el momento de la lectura. Los elementos generados comparten una función manejadora por tipo.

El SDK no tiene decorador `@discover`: escríbalo en el docstring. `@discover` solo está disponible en Python.

```python
from provisa_services import Discovered


def discover_feeds() -> Discovered:
    """@discover"""
    ...
```

#### Tipos de parámetro

| Parámetro | Tipo | Notas |
|---|---|---|
| Entradas | Dataclass, `TypedDict`, `NamedTuple`, modelo de Pydantic o cualquier clase con campos anotados | Cada campo es un parámetro de la tabla. Un campo sin valor predeterminado es obligatorio. |
| Contexto de lectura | `provisa_services.ReadContext` | Lleva `filters`, `order_by`, `limit`, `columns` y `keys`. |
| Argumento de tabla | `provisa_services.TableRef[Row]` | Solo para `@command` y `@query`. Los campos del tipo de fila declaran las columnas de entrada. |

#### Tipos de columna

| Tipo de Python | Tipo de columna |
|---|---|
| `str` | text |
| `int` | bigint |
| `float` | double |
| `decimal.Decimal` | numeric |
| `datetime.datetime` | timestamp |
| `datetime.date` | date |
| `bool` | boolean |
| `Any` (solo un campo) | json |

#### Alias de tipos de resultado

Vienen de `provisa_sdk`; cada uno es un alias de su equivalente estándar de Python.

| Alias | Se expande a | Uso |
|---|---|---|
| `Rows[R]` | `Iterable[R]` | Tipo devuelto de `@table` |
| `AsyncRows[R]` | `AsyncIterable[R]` | Tipo devuelto asíncrono de `@table` |
| `Stream[R]` | `Iterator[R]` | Tipo devuelto de `@stream` |
| `AsyncStream[R]` | `AsyncIterator[R]` | Tipo devuelto asíncrono de `@stream` |
| `Batch[T]` | `list[T]` | Tipo de parámetro de `@columns` |
| `Results[R]` | `list[R]` | Tipo devuelto de `@columns` |

---

### Referencia de Node {: #node-reference }

Un resolver de Node es un bundle de TypeScript. Las etiquetas van en comentarios JSDoc; los tipos vienen de TypeScript. El paquete opcional `@provisa/sdk` envuelve cada función con un tipo marcado, para que su comprobador de tipos la someta a las reglas de su etiqueta antes de que Provisa lea el código.

#### Etiquetas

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

`{ loader: 50 }` equivale a `@loader 50`.

**`@stream`**

La función es un generador asíncrono.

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

Escriba cada línea en el comentario JSDoc. No hay envoltorio del SDK.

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

La función no recibe nada, o recibe los valores de configuración: los valores que nombran sus etiquetas `@requires`.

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

Node lee todas las etiquetas que lee Python salvo `@discover`, que solo se lee de un origen de código Python.

#### Tipos de parámetro

| Parámetro | Tipo | Notas |
|---|---|---|
| Entradas | Cualquier interfaz o alias de tipo de TypeScript | Cada propiedad es un parámetro de la tabla. Una propiedad opcional (`?`) o una con valor predeterminado puede omitirse. |
| Contexto de lectura | `ReadContext` de `@provisa/services` | Lleva `filters`, `order_by`, `limit`, `columns` y `keys`. |
| Argumento de tabla | `TableRef<Row>` de `@provisa/services` | Solo para `@command` y `@query`. |

#### Alias de tipos de columna

Vienen de `@provisa/sdk`; cada uno es un alias de su equivalente de TypeScript.

| Alias | Tipo de TypeScript | Tipo de columna |
|---|---|---|
| `Text` | `string` | text |
| `Double` | `number` | double |
| `BigInt` | `bigint` | bigint |
| `Boolean` | `boolean` | boolean |
| `Timestamp` | `Date` | timestamp |
| `Json` | `unknown` | json |

#### Alias de tipos de resultado

| Alias | Se expande a | Uso |
|---|---|---|
| `Rows<R>` | `Iterable<R>` | Tipo devuelto de `@table` |
| `AsyncRows<R>` | `AsyncIterable<R>` | Tipo devuelto asíncrono de `@table` |
| `Batch<T>` | `T[]` | Tipo de parámetro de `@columns` |

---

### Referencia de Go {: #go-reference }

Un resolver de Go es un paquete. Las etiquetas van en el comentario de documentación; los tipos vienen de la firma de la función. Se ofrecen las funciones exportadas de nivel superior; los métodos y las funciones no exportadas, no. El módulo opcional `provisa.dev/sdk/go` registra las funciones con sus etiquetas para que el compilador pueda comprobar las firmas al compilar.

A una función que recibe un `provisa_services.ReadContext` (o el `provisa.ReadContext` del SDK) después de su struct de entradas se le da el contexto de lectura. Go no ofrece `@discover`.

#### Etiquetas

**`@table`**

Una función `@table` recibe primero un `context.Context` opcional, después su struct de entradas y su contexto de lectura, cada uno omitido o no; devuelve `[]T`, `([]T, error)`, `iter.Seq[T]` o `iter.Seq2[T, error]`.

=== "Comentario de documentación"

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

Un `@table` cuya tabla se registra con las etiquetas `a`, `b` y `c` (vea [Etiquetas de una tabla](#table-tags)).

=== "Comentario de documentación"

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

Un `@loader` es un `@table` que recibe el contexto de lectura, cuyas `Keys` son las claves del join, del hash de cada clave a sus entradas. Devuelve `map[string][]T`, de cada hash a las filas de esa clave. Con `@loader N`, cada lote tiene como mucho `N` claves.

=== "Comentario de documentación"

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

Una función `@stream` devuelve `iter.Seq2[T, error]`. Un elemento producido con un error no nil termina el flujo.

=== "Comentario de documentación"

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

=== "Comentario de documentación"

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

`@update` y `@delete` se escriben del mismo modo, con `provisa.Update` y `provisa.Delete`.

=== "Comentario de documentación"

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

=== "Comentario de documentación"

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

=== "Comentario de documentación"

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

=== "Comentario de documentación"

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

=== "Comentario de documentación"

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

=== "Comentario de documentación"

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

=== "Comentario de documentación"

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

=== "Comentario de documentación"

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

No se ofrece para Go: `@discover` solo se lee de un origen de código Python, y una función de Go marcada con ella se rechaza por su nombre.

#### Nombres de campo

Los campos reciben el nombre que les da `encoding/json`: la etiqueta de struct `json`, o el nombre del campo en Go cuando no la hay. Un tipo `string` con constantes con nombre es un enum de esos valores. `time.Time` es una marca de tiempo.

#### Alias de tipos de columna

Vienen de `provisa.dev/sdk/go`.

| Alias | Tipo de Go | Tipo de columna |
|---|---|---|
| `Text` | `string` | text |
| `BigInt` | `int64` | bigint |
| `Double` | `float64` | double |
| `Boolean` | `bool` | boolean |
| `Timestamp` | `time.Time` | timestamp |
| `Json` | `any` | json |

#### Tipos especiales

`provisa.NoInputs` representa a `I` cuando una función `Table` o `Stream` no recibe struct de entradas. `provisa_services.ReadContext`, o `provisa.ReadContext` en una forma escrita con el SDK, es el contexto de lectura. `provisa.TableRef[Row]` es el tipo de un argumento de tabla gobernada; un origen con comentarios de documentación declara en su lugar su propio tipo genérico `TableRef`, que Provisa también reconoce por su nombre.

---

### Referencia de Rust {: #rust-reference }

Un resolver de Rust es un crate de biblioteca. Las etiquetas van en comentarios de documentación `///`; los tipos vienen de la firma de la función. Solo se ofrecen los elementos `pub fn` de la raíz del crate. El crate opcional `provisa-sdk` registra las funciones con sus etiquetas como constantes en tiempo de compilación, y el compilador somete cada función a la forma de su etiqueta.

Las funciones de Rust no son ni `async` ni genéricas. Rust lee todas las etiquetas que lee Python salvo `@discover`, que solo se lee de un origen de código Python.

#### Etiquetas

Escriba cada etiqueta en su propia línea del comentario de documentación de la función, o registre la función con una macro del SDK en la raíz del crate.

**`@table`**

La función devuelve las filas de una tabla: un `Vec<T>`, un `impl Iterator<Item = T>`, o cualquiera de los dos dentro de un `Result`. No recibe nada, recibe su struct de entradas, su contexto de lectura, o su struct de entradas y después su contexto de lectura.

=== "Comentario de documentación"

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

Marca una función `@table` como cargador por lotes. Provisa la llama una vez por lote de claves de join y pasa las claves en el campo `keys` del contexto de lectura, del hash de cada clave a la clave. Con `@loader N`, cada lote tiene como mucho `N` claves.

Un loader de Rust devuelve un mapa del hash de cada clave a las filas de esa clave, un `HashMap<String, Vec<T>>` o un `BTreeMap`. Una lectura de la tabla que no es la de un join no da claves; la función responde a sus propias entradas bajo una clave cualquiera, y Provisa toma las filas de todas las claves.

=== "Comentario de documentación"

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

La función devuelve un iterador, y cada fila se entrega cuando se produce, en las superficies que sirven suscripciones. Un elemento `Result<T, E>` termina el flujo con su error. Recibe lo mismo que una función `@table`.

=== "Comentario de documentación"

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

Un comando recibe sus parámetros por valor, cada uno decodificado con serde. Un `Result` final es la forma en que falla.

=== "Comentario de documentación"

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

Vincula un `@command` a una tabla del código como inserción, actualización o borrado de esa tabla.

=== "Comentario de documentación"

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

Un comando de tipo consulta. Un parámetro de tipo `TableRef<Row>` recibe una tabla gobernada, cuyas columnas son los campos de `Row`. Declare `TableRef` en su crate; Provisa lo reconoce por su nombre.

=== "Comentario de documentación"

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

Una transformación de columnas por lotes: cada parámetro son los valores de una columna de entrada, un `Vec`, y el resultado contiene una fila por fila de entrada.

=== "Comentario de documentación"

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

La función que mantiene fresca la tabla aterrizada `T`, dado el cursor de su última ejecución. Cada argumento va en su propia línea `@change`.

=== "Comentario de documentación"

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

Se llama una vez cuando arranca el código, sin nada o con los valores de configuración como un mapa de nombre a valor.

=== "Comentario de documentación"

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

Se llama una vez cuando se detiene el código. No recibe nada.

=== "Comentario de documentación"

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

Devuelve el estado del código como texto. `ok` o `healthy` significa sano; cualquier otro texto dice qué falla.

=== "Comentario de documentación"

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

Declara un valor de configuración que necesita el código, o un secreto. En el SDK, `requires` y `secret` son opciones de cualquier registro salvo `on_stop!` y `health!`.

=== "Comentario de documentación"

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

#### Tipos de parámetro

| Parámetro | Tipo | Notas |
|---|---|---|
| Entradas | Una struct que deriva `Deserialize` | Para `@table` y `@stream`. Cada campo es un parámetro de la tabla; un campo `Option` es opcional. |
| Contexto de lectura | Una struct que el código declara y llama `ReadContext` | Para `@table` y `@stream`, después de las entradas. Declare los campos que lee de `filters`, `order_by`, `limit`, `columns` y `keys`. |
| Argumento de tabla | Una struct genérica que el código declara y llama `TableRef<Row>` | Solo para `@command` y `@query`. Los campos del tipo de fila declaran las columnas de entrada. |
| Parámetro de comando | Cualquier tipo que decodifique serde, recibido por valor | Nunca prestado. |

#### Nombres de campo

Los campos reciben el nombre que les da serde: se leen `rename`, `rename_all`, `skip`, `flatten` y `default`. Un enum de variantes unitarias se convierte en un enum de los nombres de sus variantes (o de sus valores `rename`).

#### Alias de tipos de columna

Vienen de `provisa-sdk`.

| Alias | Tipo de Rust | Tipo de columna |
|---|---|---|
| `Text` | `String` | text |
| `BigInt` | `i64` | bigint |
| `Double` | `f64` | double |
| `Boolean` | `bool` | boolean |

Para columnas timestamp, date, numeric y json: use directamente `chrono::DateTime`, `chrono::NaiveDate`, `rust_decimal::Decimal` y `serde_json::Value`.

#### Alias de tipos de resultado y de flujo

| Alias | Se expande a | Uso |
|---|---|---|
| `Rows<T>` | `Vec<T>` | Tipo devuelto de `@table` |
| `Stream<T>` | `Box<dyn Iterator<Item = T>>` | Tipo devuelto de `@stream` |
| `Batch<T>` | `Vec<T>` | Tipo de parámetro de `@columns` |
| `Results<T>` | `Vec<T>` | Tipo devuelto de `@columns` |

El SDK no depende de serde, así que no declara ni `TableRef` ni `ReadContext`. Declare cada uno en su crate; Provisa los reconoce por su nombre.

---

### Referencia de Spark {: #spark-reference }

Un origen Spark no tiene script. Es una conexión a un clúster, y lo que contiene el clúster se sirve desde su catálogo. La lógica que el clúster no contiene es un origen de código Python normal: sus funciones abren la sesión de un origen Spark por el nombre del origen y se ejecutan en el clúster de ese origen.

El origen de código Python necesita el cliente de Spark Connect entre sus propias dependencias: `pyspark-client`, en la versión de Spark del clúster. PyPI solo lo ofrece como sdist, y un origen de código solo instala wheels, así que incluya su wheel con el código, nombrado por ruta y hash en el `requirements.txt` del código, o sirva el wheel desde el índice de paquetes de la organización. El worker llega al clúster a través de su proxy de salida, así que el host del clúster debe estar en la lista de salida permitida ([el sandbox](#the-sandbox)), como cualquier dirección a la que llame el código.

#### Abrir una sesión

`provisa_services.spark.session(name)` devuelve una `SparkSession` en el clúster del origen Spark `name`: el clúster propio del origen, o el clúster Spark predeterminado de la organización cuando el origen no nombra ninguno, con su credencial guardada. Provisa registra cada sesión abierta en el registro de auditoría de la organización.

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

#### Tablas gobernadas en el clúster

Un `@query` puede recibir tablas gobernadas de Provisa como parámetros `TableRef`. `provisa_services.spark.dataframe(session, table)` lee la tabla mediante Arrow Flight SQL con el rol que llama y entrega sus filas a la sesión como un `DataFrame`, así que el clúster solo ve las filas y columnas que ese rol puede leer.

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

#### Llamadas

| Llamada | Qué le da |
|---|---|
| `provisa_services.spark.session(name)` | Una `SparkSession` en el clúster del origen Spark `name`, con su credencial guardada. |
| `provisa_services.spark.dataframe(session, table)` | Un argumento `TableRef` gobernado como un `DataFrame` en esa sesión, leído mediante Arrow Flight SQL con el rol que llama. |

#### Tipos de columna

Se aplican las mismas asignaciones de tipos de Python que en cualquier resolver de Python. Vea la tabla de tipos de columna de la [referencia de Python](#python-reference).
