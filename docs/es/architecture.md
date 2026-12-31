# Arquitectura de Provisa {: #provisa-architecture }

## Visión general {: #overview }

Provisa es un plano de control de datos: un compilador y un entorno de ejecución que convierten los orígenes, motores y herramientas que ya tiene en un data fabric gobernado y neutral respecto a proveedores, on-premise, en la nube o abarcando ambos bajo un único modelo. Federación, métricas, ontología y gobierno desde un único modelo, para equipos pequeños y grandes empresas. Proporciona una API unificada sobre orígenes de datos heterogéneos con gobierno, seguridad y optimización de rendimiento. Los clientes consultan mediante SQL, GraphQL o Cypher; las tres reciben el mismo gobierno.

El modelo es el único lugar donde se añade significado. Para ampliarlo, registre nuevos orígenes de datos o agregados en la capa de virtualización de datos. Eso mantiene una separación limpia, porque nada puede añadir semántica fuera de la plataforma, y es lo que hace posible una gobernanza de datos real. Lo impone el compilador: el catálogo de relaciones aprobadas es la fuente de verdad, sea cual sea el lenguaje de consulta.

Una sola plataforma atiende lecturas operativas y analíticas. Una consulta que toca una fuente va directamente a esa fuente por su driver nativo, y suele volver en menos de 100 ms, y una consulta que une fuentes se ejecuta en el motor de federación que eligió para la escala analítica.

```text
Config YAML → PG Metadata → Federation Catalogs
                               ↓
         Federation engine metadata → Schema Generator → SDL / SQL catalog / Cypher labels / gRPC proto (per role)
                                     ↓
                     Query → Parser → SQL Compiler → Transpiler
                                     ↓
                             Router (Smart Dispatch)
                         /           |            \
                    Federation  Direct PG      Direct MySQL/etc.
                         \           |            /
                              Executor Pool
                                     ↓
                         ┌───── Inline ─────┐     ┌──── Redirect ────┐
                         │  JSON (HTTP)     │     │  CTAS → S3       │
                         │  Arrow (Flight)  │     │  (Parquet, ORC)  │
                         │  Protobuf (gRPC) │     │  Provisa → S3    │
                         └─────────────────-┘     │  (JSON, CSV, …)  │
                                                  └─────────────────-┘
```

## Interfaces de consulta {: #query-interfaces }

Cada interfaz es un transporte distinto, y las cuatro aplican el mismo pipeline de seguridad (RLS, enmascaramiento, muestreo, comprobación de roles). Los clientes nunca hablan directamente con el motor de federación. El lenguaje de consulta (SQL, GraphQL o Cypher) es independiente del transporte, y varios lenguajes pueden llegar por el mismo transporte.

| Puerto | Transporte | Lenguajes de consulta aceptados | Caso de uso |
| ------ | ----------- | -------------------------- | ---------- |
| 8001 | HTTP | GraphQL, SQL, Cypher | Clientes web, herramientas de BI, curl, consumidores REST |
| 8815 | Arrow Flight (gRPC) | SQL (mediante Arrow Flight SQL) | Herramientas de datos (Pandas, DuckDB, Spark, ADBC) |
| 50051 | Protobuf gRPC | RPC proto generados por rol | Servicio a servicio con contratos tipados |
| configurable¹ | Protocolo de red de PostgreSQL (pgwire) | SQL | psql, DBeaver, SQLAlchemy, cualquier cliente compatible con PG |

¹ Defina `PROVISA_PGWIRE_PORT` (p. ej., 5433). Deshabilitado si no está definido o es `0`.

### HTTP (puerto 8001) {: #http-port-8001 }

Múltiples endpoints bajo el mismo puerto, distinguidos por ruta:

| Ruta | Lenguaje | Notas |
| ------ | ---------- | ------- |
| `POST /data/graphql` | GraphQL | Lecturas y mutaciones; se acepta el hash de APQ mediante `extensions.persistedQuery` |
| `POST /data/sql` | SQL | Read-only; no capability gate — governed by object visibility + RLS + masking |
| `POST /data/query` | Cypher | Solo lectura; rol estándar |
| `POST /query/nl` | Lenguaje natural | Traduce a SQL/GraphQL/Cypher según el tipo de origen |
| `GET /data/subscribe/{table}` | GraphQL | Flujo de suscripción SSE |
| `POST /db/{database}/query/v2` | Cypher (compatible con Neo4j) | Capa de compatibilidad con la API HTTP de Neo4j |
| `POST /admin/graphql` | GraphQL | API de administración (requiere rol de superusuario o administrador) |

Todas las rutas devuelven JSON por defecto. `Accept: text/csv`, `application/vnd.apache.parquet`, `application/vnd.apache.arrow.stream` y `application/octet-stream` (binario sin procesar) se admiten mediante negociación de contenido. Los resultados que superan el umbral de tamaño configurado se redirigen automáticamente a una URL firmada de S3.

### Arrow Flight (puerto 8815) {: #arrow-flight-port-8815 }

Transporte columnar nativo de Arrow sobre gRPC. Los clientes envían un ticket JSON:

```json
{"query": "SELECT name, email FROM customers", "role": "analyst"}
```

y reciben RecordBatches de Arrow transmitidos de forma diferida. Cuando el proxy Zaychik de Arrow Flight SQL está disponible, los datos fluyen como un flujo de lotes de registros de Arrow de extremo a extremo:

```text
Client ←(Arrow batches)← Provisa Flight Server ←(Arrow batches)← Zaychik ←(JDBC)← Federation Engine
```

El resultado completo nunca se guarda en la memoria de Provisa: los lotes se reenvían según llegan. Eso convierte Arrow Flight en una vía sin límite, apta para resultados de cualquier tamaño.

### Protobuf gRPC (puerto 50051) {: #protobuf-grpc-port-50051 }

`.proto` autogenerado a partir del esquema de datos, generado por rol. Consultas en flujo (streaming) (un mensaje por fila), mutaciones unarias. Reflexión del servidor habilitada. El rol se transmite mediante la clave de metadatos `x-provisa-role`. La reflexión describe a cada llamante el servicio de su propio rol.

### Protocolo de cable de PostgreSQL / pgwire (puerto configurable) {: #postgresql-wire-protocol-pgwire-configurable-port }

Implementa el protocolo de cable frontend/backend de PostgreSQL usando la biblioteca `buenavista`. Cualquier cliente compatible con PostgreSQL (`psql`, DBeaver, SQLAlchemy con `psycopg2`, JDBC) puede conectarse sin modificaciones. Solo acepta SQL. El pipeline de gobierno completo (RLS, enmascaramiento, permisos de dominio) se aplica de manera idéntica a las conexiones pgwire. Se habilita configurando `PROVISA_PGWIRE_PORT` en un puerto distinto de cero.

## Pipeline de solicitudes {: #request-pipeline }

Se aceptan tres lenguajes de consulta, y los tres confluyen en la gobernanza tras sus propios pasos de análisis y compilación. Los tres pueden además escribir: las mutaciones de GraphQL, `INSERT`, `UPDATE`, `DELETE`, `MERGE` y `TRUNCATE` de SQL y `CREATE`, `SET` y `DELETE` de Cypher se convierten en SQL y pasan por la misma admisión de escrituras. Consultar no tiene en sí ninguna barrera de capacidad. Cualquier identidad autenticada puede consultar en cualquier lenguaje, y los datos se gobiernan solo con la visibilidad de objetos, RLS y el enmascaramiento.

| Interfaz | Lecturas | Escrituras | Control de consultas |
| --- | --- | --- | --- |
| GraphQL (`/data/graphql`) | Yes | Yes (mutations) | None — data-layer governance only |
| SQL (`/data/sql`) | Yes | No | None — data-layer governance only |
| Cypher (`/data/query`) | Yes | No | None — data-layer governance only |

```mermaid
flowchart TD
    A[GraphQL Request] --> B[Auth / Role Resolution]
    A2[SQL Request] --> B
    A3[Cypher Request] --> B
    B --> E[APQ Hash Check]
    E --> F[Parse & Validate]
    F --> G[Extract Directives / Hints]
    G --> H{Cache Hit?}
    H -- yes --> R
    H -- no --> I{Input Type}
    I -- GraphQL --> I1[Compile → Semantic SQL]
    I -- SQL --> I2[Parse & Validate SQL\nApply Namespace / Source Binding]
    I -- Cypher --> I3[Translate Cypher → SQL\nResolve Node / Rel Mappings]
    I1 --> J[Governance: RLS + Masking + Visibility + Sampling]
    I2 --> J
    I3 --> J
    J --> K[MV Rewrite]
    K --> L{Route}
    L -- Direct --> M[Transpile → Source Dialect\nExecute via Driver]
    L -- Federation --> N[Transpile → Federation SQL\nInject Session Hints\nExecute via Federation Engine / Flight]
    L -- Materialize --> O[Fetch from REST / GraphQL / gRPC\nMaterialize → S3 Parquet\nPost-filter via Federation Engine]
    L -- Mutation --> P[RLS Injection\nTranspile → Source Dialect\nExecute via Driver\nInvalidate Cache + MV\nEmit Change Event]
    M --> Q{Redirect?}
    N --> Q
    O --> Q
    Q -- yes --> S[Upload to S3\nReturn Signed URL]
    Q -- no --> R[Serialize: JSON / CSV / Parquet / Arrow]
    R --> T[Store in Cache]
    T --> U[Return to Client]
    P --> U
```

**Decisiones de enrutamiento:**

| Ruta | Cuándo |
| --- | --- |
| **Cache** | Result cache hit — evaluated first, serves the stored result with no execution |
| **Cheap-count** | `count(*)`-shaped query over an unmaterialized source that exposes an exact native count — routed to the native count call instead of materializing to count |
| **Directa** | Un solo origen + tiene driver nativo + tiene conector de federación |
| **Federación** | Federación de varios orígenes, o el origen tiene conector pero no driver |
| **Materialize** | Source has no federation connector — fetch and cache to S3/PG first |
| **Mutación** | Una escritura: el driver propio del origen cuando lo tiene; si no, el motor, mediante un conector que escribe en el origen |

El enrutamiento consume la salida de la etapa de optimización posterior al gobierno. El gobierno puede AGREGAR orígenes (predicados de subconsulta RLS); la etapa de optimización puede ELIMINARLOS (incorporación de VALUES-CTE para tablas activas, reescrituras de caché de API, poda de ramas de unión). Por lo tanto, una consulta federada que se reduce a un único origen activo tras la incorporación se vuelve a enrutar como directa.

### Consultas de raíz múltiple {: #multi-root-queries }

Las consultas GraphQL con varios campos raíz (p. ej., `{ orders { id } customers { name } }`) se compilan en consultas SQL independientes y se ejecutan por separado. Las solicitudes SQL y Cypher son de raíz única por definición. Los resultados se combinan en una sola respuesta:

- Los campos por debajo del umbral de redirección se devuelven en línea en `data`
- Los campos por encima del umbral se redirigen, con entradas por campo en `redirects`
- Los formatos binarios (Parquet, Arrow) solo se admiten para consultas de raíz única

## Canal de consulta {: #query-pipeline }

Toda lectura pasa por cinco etapas. GraphQL, Cypher, SPARQL, gRPC y SQL son puntos de entrada, no etapas — cada uno compila o traduce a SQL semántico antes de que comience la canalización.

```mermaid
flowchart TD
    REST[REST and JSON:API] --> GQL[GraphQL]
    GQL --> SEM[Semantic SQL]
    GRPC[gRPC] --> GQL
    CY[Cypher] --> GP[Graph pattern form]
    SP[SPARQL] --> GP
    GP --> SEM
    SQL[SQL] --> SEM
    SEM --> GOV[Governed SQL]
    GOV --> OPT[Optimized SQL]
    OPT --> ROUTE{Plan and route}
    ROUTE -- "one source, direct driver" --> DIRECT[Native SQL in the source's dialect]
    ROUTE -- "otherwise" --> ENGINE[Native SQL in the engine's dialect]
```

### Front-ends {: #front-ends }

Un front-end analiza un lenguaje y nombra lo que lee en los términos del modelo. GraphQL se compila directamente a SQL semántico. Los endpoints REST que describe el documento OpenAPI, los endpoints JSON:API y gRPC construyen una consulta GraphQL a partir de cada petición y la compilan de la misma forma. La única excepción es `page[total]` de JSON:API, el número total de filas, que compone el propio transporte JSON:API. Cypher y SPARQL se analizan en una misma forma de patrón de grafo que comparten ambos lenguajes de grafos, y esa forma se compila a SQL semántico. El SQL que usted escribe sobre las tablas del modelo ya es SQL semántico, así que entra en la etapa siguiente. Ningún front-end decide quién puede leer qué.

### SQL semántico {: #semantic-sql }

El SQL semántico lee el modelo. Sus tablas están calificadas por dominio (`sales.orders`), sus columnas son las que el modelo publica y sus joins son las relaciones declaradas. No dice nada de dónde están los datos.

Una lectura anidada se compila a un único pipeline canónico de CTE, el mismo para todos los motores y construido solo a partir de las relaciones declaradas. Una CTE raíz lee la tabla raíz con su filtro, su orden, su límite y su desplazamiento. Cada nivel a-muchos es una CTE propia. Une su tabla a la CTE del padre por las claves de la relación, toma las primeras filas de cada padre con `ROW_NUMBER() OVER (PARTITION BY ...)` y las agrega en una lista JSON por padre. El `SELECT` final lee la CTE raíz y une cada nivel con un left join por la clave del padre. Las lecturas GraphQL, Cypher y SPARQL que hacen la misma pregunta se compilan a la misma sentencia.

El traductor de Cypher escribe una CTE por cada etapa `WITH`; alinear esas formas con la canalización canónica es trabajo pendiente. Hasta que concluya, lecturas equivalentes en Cypher y GraphQL no siempre compilan al mismo SQL semántico. El compilador GraphQL escribe campos anidados con argumentos como `LEFT JOIN LATERAL` por padre. Ambas formas actuales aparecen en el ejemplo siguiente.

### SQL gobernado {: #governed-sql }

La gobernanza trabaja sobre toda la sentencia semántica a la vez. Cada `SELECT` que contiene recibe las reglas de visibilidad, la seguridad a nivel de fila y las máscaras del rol que lee, de modo que cada nivel anidado se filtra en su propia profundidad. Una regla de fila cuya condición es una subconsulta lee otra tabla, así que la gobernanza puede añadir orígenes a una sentencia.

### SQL optimizado {: #optimized-sql }

La etapa optimizada reescribe la sentencia gobernada de formas que valen en cualquier motor. Vuelve a introducir las vistas materializadas donde responden parte de la sentencia, incrusta como `VALUES` las tablas pequeñas y muy leídas, y elimina las ramas de caché de API y de unión que la sentencia no puede alcanzar. Nada aquí sabe qué motor ejecutará la sentencia. Estas reescrituras pueden quitar orígenes. Una lectura federada cuyos demás orígenes quedan todos incrustados se queda con un único origen en vivo.

### Planificar y enrutar {: #plan-and-route }

Aterrizar en el motor de federación es la opción predeterminada, y el enrutamiento lee los orígenes optimizados. Una sentencia solo se ejecuta directamente en su origen cuando supera las seis puertas en orden. La primera que falla nombra el motivo.

| Puerta | Qué verifica |
|---|---|
| `one_source` | Lee un origen tras la optimización, o lee orígenes que comparten una base de datos física |
| `dialect_supports` | El dialecto de ese origen admite cada construcción de la sentencia |
| `access_path` | Existe un controlador directo, un llamador de API o una función de código para el origen |
| `colocated_login` | Los orígenes contados como una sola base de datos comparten la misma credencial de acceso |
| `not_forced` | No se aplica ningún límite de operador, columna falsa o condición que requiera el motor |
| `trusted_to_answer` | Un origen no SQL puede responder el conjunto de datos completo sin más filtrado en proceso |

Los casos de caché, réplica y steward están en [Pipeline de solicitudes](#request-pipeline).

### SQL nativo {: #native-sql }

La etapa nativa escribe la sentencia enrutada en el dialecto del origen para una lectura directa y en el del motor para una federada. Elige la grafía de las funciones de agregado y de objeto JSON, escribe la lista vacía para un padre sin filas, convierte `DISTINCT ON` en `ROW_NUMBER()` donde el dialecto no lo tiene y elige formas propias de cada motor, como un join `LATERAL` por padre o una indicación de materialización de CTE.

### Un ejemplo completo {: #a-worked-example }

Esta lectura GraphQL pide un cliente y sus tres pedidos de mayor importe:

```graphql
{
  customers(where: { name: { eq: "Acme" } }) {
    id
    name
    orders(order_by: { amount: desc }, limit: 3) {
      id
      amount
    }
  }
}
```

En la forma canónica, se compila a este SQL semántico:

```sql
WITH customers AS (
  SELECT c.id, c.name
  FROM sales.customers AS c
  WHERE c.name = 'Acme'
),
customers_orders AS (
  SELECT ranked.customer_id,
         JSON_AGG(JSON_OBJECT('id', ranked.id, 'amount', ranked.amount)
                  ORDER BY ranked.amount DESC, ranked.id) AS orders
  FROM (
    SELECT o.customer_id, o.id, o.amount,
           ROW_NUMBER() OVER (PARTITION BY o.customer_id
                              ORDER BY o.amount DESC, o.id) AS rn
    FROM sales.orders AS o
    JOIN customers AS p ON o.customer_id = p.id
  ) AS ranked
  WHERE ranked.rn <= 3
  GROUP BY ranked.customer_id
)
SELECT customers.id, customers.name, customers_orders.orders
FROM customers
LEFT JOIN customers_orders ON customers_orders.customer_id = customers.id
```

El id del pedido deshace los empates en la clasificación, así que dos pedidos del mismo importe vuelven siempre en el mismo orden. Un cliente sin pedidos no tiene fila en `customers_orders`; la etapa nativa escribe para él la lista vacía.

La misma lectura en Cypher localiza al cliente y lee los tres pedidos mayores en una subconsulta:

```cypher
MATCH (a:Customers)
WHERE a.name = 'Acme'
CALL {
  WITH a
  OPTIONAL MATCH (a)-[:HAS_ORDERS]->(b:Orders)
  RETURN b.id AS id, b.amount AS amount
  ORDER BY b.amount DESC
  LIMIT 3
}
RETURN a.id, a.name, id AS orders__id, amount AS orders__amount
```

En la forma canónica, esta lectura Cypher y la lectura GraphQL se compilan a la sentencia de arriba. En eso se apoya Abrir como consulta: una lectura GraphQL pasa a la página de Cypher y devuelve la misma respuesta.

Hoy el compilador GraphQL escribe el nivel anidado como un lateral join por padre:

```sql
SELECT "t0"."id", "t0"."name", "t1"."id" AS "orders__id", "t1"."amount" AS "orders__amount"
FROM (SELECT * FROM "sales"."customers" "t0" WHERE "t0"."name" = $2 LIMIT 100) "t0"
LEFT JOIN LATERAL (
  SELECT * FROM "sales"."orders" WHERE "customer_id" = "t0"."id" ORDER BY "amount" DESC LIMIT $1
) "t1" ON TRUE
```

Puede ver el SQL semántico de cualquier lectura GraphQL en el panel Provisa de la página GraphQL.

## Rutas de ejecución de federación {: #federation-execution-paths }

| Ruta | Transporte | Mediante | Cuándo se usa |
| ------ | ----------- | ----- | ----------- |
| REST | federation engine client (HTTP :8080) | Direct query | Default, always available |
| Flight SQL | `adbc-driver-flightsql` (gRPC :8480) | Zaychik proxy → Trino client protocol | When Zaychik is running |
| CTAS | cliente del motor de federación (HTTP :8080) | Escritura directa, de Iceberg a S3 | Redirección Parquet/ORC |

### Proxy Zaychik de Arrow Flight SQL {: #zaychik-arrow-flight-sql-proxy }

El motor de federación no admite de forma nativa el protocolo Arrow Flight SQL. [Zaychik](https://github.com/Raiffeisen-DGTL/zaychik-trino-proxy) es un proxy Java que implementa la interfaz gRPC de Arrow Flight SQL, La imagen de Provisa lo parchea para que ejecute cada sentencia mediante el protocolo de cliente de Trino y transmita los resultados de vuelta como lotes de registros de Arrow.

```text
ADBC client → gRPC :8480 → Zaychik → Trino client protocol :8080 → Federation Engine → JSON pages → Arrow batches → client
```

Trino entrega los resultados solo como JSON, paginados o en spool. Zaychik los convierte a Arrow una sola vez, en Java, así que ningún Python toca las filas; esa decodificación es el costo restante de una lectura de Trino. Toda lectura de Trino en Provisa, de filas o de Arrow, pasa por esta vía.

El servidor Flight de Provisa (puerto 8815) se conecta a Zaychik como cliente ADBC, de modo que Arrow se transmite de extremo a extremo y los resultados nunca se materializan.

### Catálogo de resultados Iceberg {: #iceberg-results-catalog }

La redirección CTAS usa un conector Iceberg (catálogo `results`) respaldado por un catálogo JDBC en la instancia de PostgreSQL existente. Iceberg escribe archivos Parquet/ORC directamente en MinIO/S3 mediante el sistema de archivos nativo de S3 (`fs.native-s3.enabled=true`).

## Motores de federación {: #federation-engines }

Provisa elige el motor de federación al arrancar a partir de la variable de entorno `PROVISA_ENGINE`, la configuración guardada desde la UI de administración o el valor predeterminado. Si no hay nada definido, el predeterminado es DuckDB, totalmente dentro del proceso y sin servicios externos. Consulte cómo funciona la selección en [Configuración](configuration.md#federation-engine).

Cada motor es una instancia de `FederationEngine` definida en `provisa/federation/engine.py`. La instancia posee una colección de conectores que determina qué tipos de origen puede leer el motor en vivo (ATTACH) frente a cuáles deben aterrizar primero en el almacén de materialización del motor.

### Clases de driver {: #driver-classes }

| Clase | Significado | Ejemplos |
| ------- | --------- | --------- |
| `BROAD` | Alcanza muchos tipos de origen externos mediante conectores nativos | Trino |
| `PARTIAL` | Alcanza un subconjunto (relacionales, archivos, objetos y lakes en la nube) y aterriza todo lo demás | DuckDB, PostgreSQL, ClickHouse, Databricks, Snowflake, BigQuery, Fabric, Synapse |
| `SELF_ONLY` | Alcanza solo su propio almacén; todos los demás orígenes aterrizan en él | SQLAlchemy |

### Motores disponibles {: #available-engines }

| Clave del motor | Dialecto | MPP | Mecanismo de enlace externo | Autenticación |
| ----------- | --------- | ----- | ------------------------ | ------ |
| `trino` / `trino-byo` | Trino SQL | Sí | Catálogos de Trino (amplio conjunto de conectores) | Credenciales JDBC |
| `pg` | PostgreSQL | No | FDW / pg_duckdb | Credenciales de PostgreSQL |
| `duckdb` | DuckDB | No | ATTACH nativo de la extensión | Ninguna (en el proceso) |
| `clickhouse` / `clickhouse-server` | ClickHouse | Sí (shards) | Motores de tabla S3 / IcebergS3 / DeltaLake | Credenciales de ClickHouse |
| `snowflake` | Snowflake | Sí | Stage externo + tabla externa | `PROVISA_ENGINE_URL` |
| `databricks` | Databricks SQL | Sí | Tablas externas de Unity Catalog mediante REST | Token bearer (`http_path` en `federation_hints`) |
| `bigquery` | BigQuery | Sí (Dremel) | Tablas externas / BigLake de BigQuery | Clave de cuenta de servicio en `GOOGLE_APPLICATION_CREDENTIALS` |
| `fabric` | T-SQL | Sí | Accesos directos de OneLake → OPENROWSET | Azure AD (`az login` / identidad administrada) |
| `synapse` | T-SQL | Sí | OPENROWSET de ADLS / tablas externas | Azure AD |
| `sqlalchemy` | Cualquier dialecto de SQLAlchemy | No | Ninguno (solo aterrizaje) | Credenciales por dialecto |

### Predeterminado sin configuración: DuckDB {: #zero-config-default-duckdb }

Cuando `PROVISA_ENGINE` no está definido, Provisa usa el motor DuckDB totalmente embebido en proceso. El almacén de materialización de DuckDB es un archivo DuckDB embebido en `$PROVISA_DATA_DIR/materialize.duckdb` (por defecto, `~/.provisa/materialize.duckdb`). No se requiere ninguna base de datos ni servicio externo.

DuckDB permite un solo escritor por archivo, así que `store_connection.py` escribe en el almacén embebido a través de la propia conexión del motor y nunca abre una segunda conexión independiente. Es el único caso en que el motor y el almacén de materialización comparten un descriptor de archivo por diseño.

### Transporte de lectura nativo de Arrow {: #arrow-native-read-transport }

ClickHouse, DuckDB, Snowflake, Databricks, BigQuery, Fabric y Synapse anuncian todos `EngineCapability.ARROW` y `EngineCapability.ARROW_STREAM`. Las consultas contra estos motores devuelven RecordBatches de Arrow directamente: la ruta de serialización por fila se omite por completo. El servidor Flight transmite esos lotes a los clientes sin materializar el resultado completo en la memoria de proceso de Provisa. Para Trino, la transmisión de Arrow depende del proxy Zaychik; para los motores de almacén de datos, la API nativa de Arrow del propio motor (Cloud Fetch para Databricks, Storage Read API para BigQuery, `fetch_arrow_table` para DuckDB y Snowflake) alimenta el flujo Flight.

### Enlaces de datos externos (ATTACH) {: #external-data-links-attach }

Cada motor de almacén de datos puede escanear datos de objetos/lagos en la nube in situ sin aterrizar una copia. Los archivos Parquet, CSV, Iceberg y Delta Lake en S3, GCS o OneLake se adjuntan directamente al motor como si fueran tablas nativas. La estrategia (ATTACH para escanear in situ, o LAND para copiar en el almacén) la determina el `Mechanism` declarado del conector; no existe ramificación específica por motor en el planificador. Un conector `Mechanism.ATTACH_R` activa un escaneo sin copia; un conector `Mechanism.DIRECT` o la ausencia de conector activa un aterrizaje.

Attach aprovisiona automáticamente todos los prerrequisitos en el momento de adjuntar:

| Motor | Formatos de objeto/lake | Mecanismo | Aprovisionamiento automático |
| -------- | ------------------- | ---------- | ---------------------------------- |
| Databricks | parquet, csv, iceberg, delta_lake | UC external table (`ATTACH_R`) | REST installs Unity Catalog storage credential + external location, then `CREATE TABLE … USING <format> LOCATION …` — live-verified over Cloudflare R2 |
| BigQuery | parquet, csv, json, iceberg, delta_lake | BigQuery external / BigLake table (`ATTACH_R`) | `CREATE OR REPLACE EXTERNAL TABLE … OPTIONS(format=…, uris=[…])` — live-verified |
| ClickHouse | csv, parquet, iceberg, delta_lake | S3 / IcebergS3 / DeltaLake table engine (`ATTACH_R`) | Validation probe executed at attach time — live-verified over Cloudflare R2 |
| Fabric | parquet, csv, iceberg, delta_lake | OneLake shortcut → OPENROWSET (`ATTACH_R`) | REST creates an `AmazonS3Compatible` connection + lakehouse + shortcut; returns the OneLake `BULK` path — live-verified reading R2 through Fabric |
| Snowflake | parquet, csv, json, iceberg, delta_lake | External stage + external table (`ATTACH_R`) | `CREATE STAGE … URL=… CREDENTIALS=…`, then `CREATE OR REPLACE EXTERNAL TABLE … LOCATION=@stage FILE_FORMAT=(TYPE=…)` — implemented; not live-tested (no account available) |

Las credenciales para el almacenamiento en la nube viajan en el `federation_hints` del origen (consulte [Sources](sources.md#warehouses-as-named-sources)). Cualquier tipo de origen que no pueda hacer ATTACH aterriza primero en el almacén de materialización del motor.

### Escrituras de materialización columnar {: #columnar-materialization-writes }

`Connection.bulk_copy` en `provisa/core/database.py` elige la ruta de ingesta masiva más rápida según el dialecto del almacén: `COPY` binario (`copy_records_to_table` de asyncpg) para almacenes PostgreSQL, y una única sentencia preparada `executemany` para el resto de almacenes relacionales. El almacén embebido de DuckDB aterriza a través de `land_duckdb_native` en `store_connection.py`: una única llamada `executemany` para todo el lote.

## Redirección de resultados grandes {: #large-result-redirect }

Los resultados que superan un umbral de filas se redirigen a almacenamiento compatible con S3 (MinIO) en lugar de devolverse en línea.

Una respuesta GraphQL en JSON sobre HTTP es la excepción. Se transmite en línea sea cual sea su tamaño y solo se redirige cuando la petición lo pide. Provisa escribe la lista de cada campo raíz en Redis a medida que llegan las filas, y después transmite el cuerpo desde allí. Consulte [Dimensionar Redis para respuestas GraphQL grandes](configuration.md#size-redis-for-large-graphql-answers).

### Modos de redirección {: #redirect-modes }

| Modo | Cómo funciona | ¿Los datos pasan por Provisa? |
| ------ | ------------- | ---------------------- |
| **CTAS** (Parquet, ORC) | El motor de federación escribe directamente en S3 mediante `CREATE TABLE AS SELECT` | No |
| **Carga de Provisa** (JSON, NDJSON, CSV, Arrow IPC) | Provisa serializa y carga mediante boto3 | Sí |

En los formatos nativos de CTAS, Provisa nunca toca los datos: el motor de federación escribe los archivos directamente en MinIO/S3. Es la vía preferible para exportaciones analíticas grandes.

### Sin almacén de objetos {: #with-no-object-store }

Un resultado va al almacén de objetos cuando hay uno configurado (un endpoint, o credenciales para AWS S3) y el motor escribe allí él mismo el formato solicitado. Si no, se escribe en un archivo de la carpeta de la organización, `<data directory>/orgs/<org>/results/`. Un almacén configurado en el que escribe el motor pero que no puede alcanzar hace fallar la solicitud por su nombre. El resultado no se escribe en la carpeta en su lugar.

| Motor | Escribe el archivo él mismo | Formatos |
| ------ | ---------------------- | ------- |
| DuckDB | `COPY (query) TO '<file>'` | parquet, csv, json, ndjson |
| PostgreSQL | `COPY (query) TO STDOUT`, transmitido al archivo en el host de Provisa | csv |
| Cualquier otro formato o motor | Provisa lo escribe a partir de las filas | parquet, orc, csv, arrow, json, ndjson |

El identificador tiene las mismas claves que el del almacén de objetos, con `"sink": "local"` y una `redirect_url` de `/data/redirect-file/<name>`, una ruta en el servidor que respondió. Solo el usuario que pidió el resultado puede obtenerlo. Cada obtención compara la identidad propia de la solicitud con el propietario registrado junto al archivo, y responde 403 a cualquier otro y 401 a una solicitud sin identidad.

Un archivo más antiguo que `redirect.ttl` se responde con 404 y se elimina. Un temporizador lo elimina al expirar, como se eliminan los resultados del almacén de objetos. Cada nuevo resultado también barre la carpeta de resultados de la organización, lo que quita los archivos cuyo temporizador terminó con un reinicio.

### Encabezados de redirección {: #redirect-headers }

| Encabezado | Efecto |
| -------- | -------- |
| `X-Provisa-Redirect-Format: <mime>` | Redirige en este formato (implica forzar, salvo que se fije un umbral) |
| `X-Provisa-Redirect-Threshold: N` | Redirigir si el resultado supera N filas; si no, responder en línea. N no puede superar el umbral del operador |
| `X-Provisa-Redirect: true` | Forzar la redirección con cualquier tamaño, en el formato por defecto salvo que se nombre uno |

Estas cabeceras implementan la redirección controlada por el cliente. Se aplican a `/data/graphql`, `/data/sql`, `/data/rest`, `/data/jsonapi` y `/data/cypher`. Las cabeceras de formato y de umbral no necesitan ninguna otra cabecera. gRPC toma los mismos nombres como metadatos de la llamada, y Bolt toma `provisa_redirect`, `provisa_redirect_format` y `provisa_redirect_threshold` como metadatos de la transacción. En GraphQL, `@redirect(format:, threshold:)` en la operación hace lo mismo que las cabeceras.

**Respuesta:**

```json
{
  "data": {"orders": null},
  "redirect": {
    "redirect_url": "https://minio:9000/provisa-results/results/abc.parquet?...",
    "row_count": 50000,
    "expires_in": 3600,
    "content_type": "application/vnd.apache.parquet"
  }
}
```

### Configuración del servidor {: #server-configuration }

| Variable de entorno | Valor por defecto | Propósito |
| --------- | --------- | --------- |
| `PROVISA_REDIRECT_ENABLED` | `false` | Activa la redirección por umbral en el servidor |
| `PROVISA_REDIRECT_THRESHOLD` | `100000` | Umbral de filas por defecto |
| `PROVISA_REDIRECT_FORMAT` | `parquet` | Formato de redirección por defecto |
| `PROVISA_REDIRECT_BUCKET` | `provisa-results` | Nombre del bucket de S3 |
| `PROVISA_REDIRECT_ENDPOINT` |  | URL del endpoint compatible con S3 |
| `PROVISA_REDIRECT_TTL` | `3600` | TTL de la URL prefirmada (segundos) |

## Árbol de decisión de enrutamiento {: #routing-decision-tree }

```text
Multi-source query? → Federation engine
NoSQL source (MongoDB, Cassandra)? → Federation engine
Uses path columns on non-PG source? → Federation engine
Single RDBMS with driver? → Direct (sub-100ms target)
Single RDBMS without driver? → Federation engine
Steward hint "federated"? → Federation engine (override)
Steward hint "direct"? → Direct (if possible)
Redirect to Parquet/ORC? → Federation engine (CTAS, regardless of source count)
```

## Optimización de consultas de federación {: #federation-query-optimization }

Provisa prepara automáticamente el optimizador basado en costes del motor de federación, para que los planes de consultas entre orígenes se basen en la distribución real de los datos y no en valores fijos por defecto.

### Estadísticas automáticas (`ANALYZE`) {: #automatic-statistics-analyze }

Al registrar un origen, Provisa ejecuta `ANALYZE catalog.schema.table` para cada tabla publicada. Esto recopila:

- Recuento de filas
- Por columna: fracción de nulos, recuento de valores distintos, mín/máx, histogramas (según el conector)

El optimizador usa estos datos para estimar la selectividad de las consultas filtradas. Sin estadísticas, recurre a valores predeterminados fijos (p. ej., 10 % de selectividad para predicados de igualdad), que producen planes de unión deficientes en datos sesgados o de alta cardinalidad. Con estadísticas, las estimaciones son lo suficientemente precisas para tomar decisiones correctas de unión por difusión (broadcast) frente a particionada en la mayoría de las cargas de trabajo.

**Cobertura**: el soporte de estadísticas depende del conector. PostgreSQL, MySQL, Hive, Iceberg y Delta Lake admiten `ANALYZE` por completo; MongoDB y Cassandra lo admiten en parte o nada. Un catálogo cuyo conector no recoge estadísticas se omite, y un `ANALYZE` que falla se registra en el log y se pasa por alto, así que el registro nunca se bloquea.

**Límites de selectividad**: las estadísticas proporcionan estimaciones por columna. Para predicados correlacionados (`WHERE region = 'US' AND city = 'Seattle'`), el optimizador asume independencia entre columnas, lo que puede subestimar el recuento de filas. Esta es una limitación conocida de las estadísticas a nivel de columna en todos los optimizadores basados en costos.

**Orígenes API**: las tablas `api_cache_{table_name}` en PostgreSQL se analizan automáticamente después de cada ciclo de actualización de caché, de modo que el optimizador dispone de estimaciones de filas actuales al unir orígenes respaldados por API con orígenes relacionales.

### Administración: actualizar estadísticas {: #admin-refresh-statistics }

Vuelva a ejecutar la recopilación de estadísticas bajo demanda mediante la API de administración:

```graphql
mutation {
  refreshSourceStatistics(sourceId: "sales-pg") {
    tablesAnalyzed
    failures { table message }
  }
}
```

Útil cuando un origen ha recibido datos nuevos significativos desde su registro.

## Vistas materializadas {: #materialized-views }

Las MV aceleran las consultas costosas calculando sus resultados por adelantado. Las consultas las aprovechan sin ningún cambio.

### Relaciones como sugerencias de MV {: #relationships-as-mv-hints }

Una declaración de relación es un artefacto de gobernanza y también la descripción estructural de la forma de un join. Esa forma (las tablas, las columnas, el tipo de join) es justo lo que necesita el optimizador de MV, así que una relación puede guiar la materialización directamente.

En las **relaciones entre orígenes** esto ocurre automáticamente al arrancar: cada relación con `materialize: true` cuyas patas caen en más de un origen genera una MV `JoinPattern` (`auto-mv-<rel_id>`), sin configuración de MV aparte. Cuando el compilador ve ese join en una consulta, el reescritor coloca el resultado prematerializado sin que quien llama lo note. Las relaciones de un mismo origen no generan nada, porque esos JOIN ya son rápidos con la ejecución directa.

Una **relación respaldada por tabla de unión** materializa todo su recorrido. La tabla asociativa es una tercera pata, así que el patrón lleva el salto de origen, el salto de unión y el discriminador que fija las filas a un tipo de arista, con las columnas propias de la unión en la vista junto a las del destino. Como la unión cuenta como pata, una arista cuya tabla de unión está en un origen distinto del de las dos tablas que enlaza es entre orígenes aunque esas dos compartan origen. El reescritor reconoce los dos saltos como una cadena, en la que el segundo debe partir del alias que introdujo el primero. Por eso una consulta que llega a las mismas dos tablas sin pasar por la unión lee las tablas base, y una vista hecha para un valor del discriminador nunca responde a un recorrido filtrado por otro.

La consecuencia práctica: los stewards que aprueban una relación están decidiendo implícitamente si la unión es una buena candidata para materialización. El acto de gobierno y la sugerencia de optimización son la misma declaración.

### Modos {: #modes }

| Modo | Configuración | Comportamiento |
| ------ | -------- | ---------- |
| **Patrón de join** | `join_pattern` en la configuración de la MV | Reescribe los JOIN que coinciden para leer de la tabla de la MV |
| **SQL personalizado** | `sql` en la configuración de la MV | SELECT arbitrario, expuesto opcionalmente en el SDL |
| **Relación materializada automáticamente** | relación entre orígenes (automática) | Genera automáticamente una MV de patrón de join; no requiere configuración |
| **Steward-materialized relationship** | `materialize: true` on same-source relationship | Explicit opt-in for hot same-source join paths |

### Materialización automática {: #auto-materialization }

Los JOIN entre orígenes son las consultas más costosas (siempre federadas). Las relaciones entre orígenes generan automáticamente definiciones de MV en el arranque:

```yaml
relationships:
  - id: orders-to-reviews
    source_table_id: orders        # sales-pg
    target_table_id: product_reviews  # reviews-mongo
    source_column: product_id
    target_column: product_id
    cardinality: one-to-many
    materialize: true              # auto-create MV
    refresh_interval: 600          # refresh every 10 minutes
```

Solo las relaciones entre orígenes generan MV (los JOIN del mismo origen ya son rápidos mediante ejecución directa). La MV comienza en estado `STALE` y el bucle de actualización en segundo plano la actualiza antes de que el optimizador de consultas la utilice.

### Ciclo de vida de actualización {: #refresh-lifecycle }

```text
STALE → (refresh loop picks up) → REFRESHING → FRESH
  ↑                                                |
  └──── mutation hits source table ────────────────┘
```

El bucle de actualización se ejecuta cada 30 segundos, verifica `get_due_for_refresh()` y ejecuta `CREATE TABLE AS SELECT` (primera ejecución) o `DELETE + INSERT` (ejecuciones posteriores) contra la tabla de destino de la MV a través del motor de federación.

## Mapa de módulos {: #module-map }

| Módulo | Propósito |
| -------- | --------- |
| `api/` | App FastAPI, routers, middleware, gestión del ciclo de vida |
| `api/flight/` | Servidor Arrow Flight (gRPC, puerto 8815) |
| `api/admin/` | Strawberry GraphQL admin API — config, discovery, views |
| `api/rest/` | Endpoints REST generados automáticamente a partir de las tablas registradas |
| `api/jsonapi/` | Endpoints JSON:API generados automáticamente, con paginación y manejo de errores |
| `api/data/subscribe.py` | SSE subscriptions — LISTEN/NOTIFY, polling, Debezium CDC |
| `compiler/` | Analizadores de GraphQL/SQL, generador de SQL semántico, RLS, enmascaramiento, muestreo, gobierno en dos etapas (`stage2.py`) |
| `cypher/` | Traductor de Cypher a SQL, analizador, mapa de etiquetas, traductor de escrituras para mutaciones Cypher |
| `pgwire/` | Servidor del protocolo de red de PostgreSQL; `catalog.py` intercepta pg_catalog/information_schema para la visibilidad de objetos por rol |
| `vector/` | Vector search — model registry, embedding providers (openai/ollama/huggingface), `cosine_similarity()` translation, HNSW index on a replica's embedding column, declarative embedding generation |
| `compiler/federation.py` | Compatibilidad con subgrafos de Apollo Federation v2 |
| `transpiler/` | Transpilación de dialectos, lógica de enrutamiento |
| `executor/` | Ejecución federada/directa, serialización, formatos de salida |
| `executor/drivers/` | Drivers directos a orígenes (PostgreSQL, MySQL, DuckDB, Snowflake, Databricks, ClickHouse, …) |
| `executor/trino_flight.py` | Cliente ADBC Flight SQL para el motor de federación |
| `executor/ctas_write.py` | Redirección basada en CTAS (el motor de federación escribe en S3) |
| `executor/redirect.py` | Lógica de redirección a S3, carga del lado de Provisa |
| `federation/engine.py` | `FederationEngine`, `DriverClass`, `_ENGINE_BUILDERS`, `ENGINE_REGISTRY`, `build_engine` |
| `federation/connector.py` | Connector abstractions — Trino, ClickHouse; `Mechanism`, `WarehouseNativeConnector` |
| `federation/connector_duckdb.py` | Definiciones de conectores FDW de DuckDB y PostgreSQL |
| `federation/snowflake_connectors.py` | Conectores ATTACH de stage externo + tabla externa de Snowflake |
| `federation/databricks_connectors.py` | Conectores ATTACH de tablas externas de UC de Databricks |
| `federation/bigquery_connectors.py` | Conectores ATTACH externos / BigLake de BigQuery |
| `federation/databricks_uc.py` | Aprovisionamiento automático de credenciales y ubicaciones externas de Unity Catalog |
| `federation/databricks_backend.py` | Backend de ejecución del almacén SQL de Databricks |
| `federation/snowflake_backend.py` | Backend de ejecución de Snowflake |
| `federation/bigquery_backend.py` | Backend de ejecución de BigQuery (transporte Arrow de la Storage Read API) |
| `federation/mssql_warehouse_backend.py` | Backends de ejecución de Fabric Warehouse + Synapse (T-SQL sobre ODBC) |
| `federation/mssql_warehouse_connectors.py` | Conectores ATTACH con OPENROWSET para Fabric / Synapse |
| `federation/fabric_shortcuts.py` | Aprovisionamiento automático de accesos directos de OneLake (conexión → lakehouse → acceso directo) |
| `federation/clickhouse_backend.py` | Backend de ejecución de ClickHouse |
| `federation/duckdb_backend.py` | Backend de ejecución de DuckDB en el proceso |
| `federation/pg_backend.py` | Backend de ejecución de PostgreSQL |
| `federation/store_connection.py` | Cara de escritura del almacén de materialización nativo de DuckDB |
| `registry/` | Registro de consultas persistidas, gobierno |
| `security/` | Visibilidad, derechos, enmascaramiento de columnas |
| `cache/` | Caché de resultados de consulta respaldada por Redis (nivel activo) |
| `mv/` | Registro de vistas materializadas, actualización, reescritor de SQL |
| `events/` | Eventos de cambio de conjuntos de datos y despacho de disparadores |
| `webhooks/` | Ejecución de webhooks salientes para mutaciones y eventos |
| `scheduler/` | APScheduler-based background job management — cron and interval triggers that fire webhooks and mutations, and the polls of live Kafka outputs |
| `apq/` | Apollo APQ wire protocol — Redis-backed query hash cache; separate from result caching |
| `compiler/cursor.py` | Relay-style cursor pagination — `first`/`after`/`last`/`before` arguments and `pageInfo` generation on all list queries |
| `compiler/aggregate_gen.py` | Tipos de consulta `{table}_aggregate` generados automáticamente con subcampos `count`, `sum`, `avg`, `min`, `max` y acceso filtrado a `nodes` |
| `compiler/enum_detect.py` | Enum type auto-detection — PostgreSQL native enum types (`pg_enum`) exposed as GraphQL enum types rather than string scalars |
| `compiler/hints.py` | Federation performance hints — query-level routing directives embedded as SQL comments (`-- @provisa route=federated`) that override automatic routing |
| `compiler/mutation_gen.py` | Mutation compiler; column presets — server-side static or session-variable values applied on insert/update, not exposed in the mutation input type |
| `auth/approval_hook.py` | ABAC approval hook — pluggable external authorization called before query execution; webhook, gRPC, and unix_socket transports; per-table/source/global scope; configurable fallback policy |
| `subscriptions/` | Estado y entrega de suscripciones SSE |
| `discovery/` | Descubrimiento de relaciones con LLM (Claude API) |
| `grpc/` | Generación de proto, servidor gRPC, reflexión |
| `api_source/` | Orígenes de API REST/GraphQL/gRPC con caché en PG |
| `kafka/` | Orígenes de temas de Kafka, sink, Schema Registry |
| `auth/` | Proveedores de autenticación conectables, middleware, asignación de roles |
| `core/` | Configuración, modelos, base de datos, repositorios, secretos; el modelo de roles admite `parents` y `flatten_roles()` para la herencia de roles; `standard_roles.yaml` define los roles estándar |
| `hasura_v2/` | Convertidor de metadatos de Hasura v2 → configuración de Provisa |
| `ddn/` | Convertidor de supergrafo de Hasura DDN → configuración de Provisa |
| `mongodb/` | Conector de origen MongoDB |
| `elasticsearch/` | Conector de origen Elasticsearch |
| `cassandra/` | Conector de origen Cassandra |
| `prometheus/` | Conector de origen de métricas de Prometheus |
| `source_adapters/` | Capa de adaptadores genérica para conexiones a orígenes |

## API de administración {: #admin-api }

La API GraphQL de administración de Strawberry está montada en `/admin/graphql` (puerto HTTP 8001). Es independiente del endpoint GraphQL de datos y requiere rol de superusuario o administrador.

| Capacidad | Descripción |
| ----------- | ------------- |
| Descarga/carga de configuración | Exportar o reemplazar toda la configuración YAML de Provisa |
| Editor de relaciones | Crear, actualizar y eliminar definiciones de relaciones |
| Descubrimiento de FK con IA | Lanzar el análisis de candidatos a FK con Claude |
| Introspección del esquema | Explorar tablas, columnas y roles publicados |
| Gestión de vistas | Registrar y gestionar definiciones de vistas materializadas |

## Configuración de modelos de IA {: #ai-models-configuration }

`GET /admin/ai-models` y `PUT /admin/ai-models` configuran el pipeline de LLM para cada organización.

Los ajustes son **por organización**: lo que elige cada organización se superpone a la configuración del despliegue y se aplica desde la siguiente petición, sin reiniciar.

**Asignaciones de modelo por operación.** Ocho operaciones tienen cada una un proveedor y una cadena de modelo configurables:

| Operación | Qué impulsa |
| --------- | -------------- |
| `table_description` | Descripciones de tabla generadas por LLM |
| `column_description` | Descripciones de columna generadas por LLM |
| `relationship_inference` | Descubrimiento de candidatos de clave foránea |
| `sql_generation` | Generación de NL → SQL |
| `table_selection` | Elección de qué tablas incluir en el prompt de NL |
| `mcp_chat` | El bucle de uso de herramientas del panel del asistente de chat |
| `glossary_term_finding` | Buscar términos. No tiene valor por defecto: un análisis se rechaza hasta que se elija uno |
| `library_pdf_structure` | Leer un PDF sin estructura o un documento de texto plano en la biblioteca de referencia. No tiene valor por defecto: consulte [Leer un PDF sin estructura](#reading-an-unstructured-pdf) |

El campo de proveedor acepta cualquier proveedor compatible con `aisuite` (`anthropic`, `openai`, `groq`, `mistral`, `cohere`, entre otros) o un endpoint local (`ollama`, `lmstudio`). Una cadena de modelo en blanco elimina la anulación de la organización y revierte al valor predeterminado del despliegue.

**Límite de tasa de NL.** Un tope opcional de solicitudes por período aplicado por rol. Las solicitudes que exceden el límite devuelven `429` con `Retry-After`.

**Registro de modelos vectoriales.** Una lista de modelos de embedding (campos: `id`, `provider`, `dimensions`, opcionalmente `api_key_env` y `base_url`, indicador `enabled`). Reemplazo de lista completa: cada entrada debe tener `id`, `provider` y `dimensions`, o la escritura se rechaza con `400`.

**Claves de API.** La clave de API de LLM de cada proveedor se guarda cifrada mediante `provisa.core.org_secrets` (vea más abajo). La respuesta de `GET` solo indica si hay clave para cada proveedor y nunca devuelve el valor. Enviar una cadena vacía para un proveedor borra su clave. En una instalación de una sola organización, las llamadas a ese proveedor usan entonces la variable de entorno del despliegue. En un servidor de muchas organizaciones el proveedor no tiene clave, y sus llamadas se rechazan. Consulte [De dónde viene una clave de IA](secrets.md#where-an-ai-key-comes-from).


### Leer un PDF sin estructura {: #reading-an-unstructured-pdf }

Esta sección abarca los documentos de texto plano (`.txt`) además de los PDF.

Un PDF con marcadores, con números de encabezado consecutivos o con encabezados claramente diferenciados del cuerpo se lee solo con las reglas de la biblioteca de referencia. El texto plano se lee con las mismas reglas, con las señales que puede llevar: una línea corta aislada, todo en mayúsculas, una línea subrayada por una fila de `=` o `-`, una línea que termina en dos puntos sobre un bloque sangrado, y líneas en blanco entre bloques. Un documento sin nada de esto se lee por posición, y sus secciones son conjeturas. Para un documento así, el modelo de la organización puede decidir cómo se lee.

Al modelo se le muestran una muestra de las líneas del documento y las reglas de lectura, y responde con el perfil de lectura del documento:

- dónde está su tabla de contenido, o que no hay;
- dónde está su índice, o que no hay;
- qué marca cada nivel de encabezado.

Un PDF y un texto plano difieren en cómo el perfil sitúa estos elementos:

|  | PDF | Texto plano |
|---|---|---|
| Cada línea de la muestra lleva | su página, texto, estilo (tamaño, negrita, cursiva, fuente, mayúsculas), número de encabezado y si está aislada | su número de línea, texto, señales, número de palabras, si abre un bloque y número de encabezado |
| La tabla de contenido y el índice se sitúan por | página | línea |
| Un nivel de encabezado se marca por | tamaño, negrita, cursiva, todo en mayúsculas, número de encabezado, fuente | todo en mayúsculas, número de encabezado, subrayado (`=` o `-`), línea aislada, dos puntos sobre un bloque sangrado, máximo de palabras |

Por ejemplo, el nivel 1 de un PDF puede ser negrita, 14 pt y todo en mayúsculas, y su nivel 2 numerado 1.2 y en negrita. El nivel 1 de un texto plano puede ir todo en mayúsculas y subrayado con `=`, y su nivel 2 numerado 1.2.

Las reglas aplican después ese perfil a cada línea. La tabla de contenido y el índice quedan fuera de las secciones y los pasajes, como en cualquier otro documento. Un perfil que no encaja con el documento no se usa, y las reglas leen el documento por sí solas. Un perfil no encaja cuando:

- un nivel de encabezado nombra una señal que el formato no lleva, como un tamaño de fuente en texto plano;
- sitúa su tabla de contenido o su índice por página en texto plano, o por línea en un PDF;
- su tabla de contenido o su índice pasa del final del documento;
- su tabla de contenido y su índice se solapan;
- no nombra ninguna tabla de contenido, ningún índice ni ningún nivel de encabezado;
- deja fuera todas las páginas o todas las líneas;
- un nivel de encabezado tiene el estilo del cuerpo, sin número de encabezado que lo distinga;
- ninguna línea del documento tiene el estilo de un nivel de encabezado;
- convierte en encabezados más de un tercio de las líneas del cuerpo.

El perfil se guarda con el documento según su contenido, así que un archivo sin cambios no se vuelve a enviar nunca y sus secciones siguen siendo las mismas entre análisis. Un steward puede corregir el perfil en el panel de detalle del documento: la corrección de un PDF da páginas y estilos de letra, la de un texto plano da líneas y señales de texto. La corrección se comprueba del mismo modo y sustituye al perfil del modelo hasta que el archivo cambia.

Dos ajustes en **Admin → AI Models** lo activan:

- un modelo para `library_pdf_structure`, que no tiene valor por defecto;
- **Read the structure of unstructured PDFs and plain text with this model** (`library.pdf_structure_by_model` en `PUT /admin/ai-models`), desactivado por defecto.

Al modelo solo se le pregunta por un PDF o un texto plano en el que las reglas no encuentran estructura, y solo mientras ambos estén establecidos. En los demás casos las reglas leen el documento por sí solas. Cualquier otro formato se lee solo con las reglas. Un modelo nombrado cuyo proveedor no tiene clave hace fallar la indexación del documento con el motivo, igual que una llamada fallida al modelo: las reglas no lo leen en su lugar.

## Secretos cifrados por organización {: #per-org-encrypted-secrets }

`provisa/core/org_secrets.py` almacena credenciales que nunca deben aparecer en texto plano en la base de datos. Guarda las claves de API de los proveedores de IA (`{vendor}_api_key`) y la clave de Jev (`jev_api_key`).

Los valores se cifran con el `encryption_service` de todo el proceso, de `provisa.encryption.runtime`, el mismo mecanismo que `api_sources.auth`.

Se admiten doce proveedores compatibles con `aisuite`: `anthropic`, `openai`, `cohere`, `groq`, `mistral`, `xai`, `deepseek`, `together`, `fireworks`, `nebius`, `sambanova` e `inception`. Google, AWS y Azure quedan excluidos porque requieren configuración más allá de una simple clave de API (IDs de proyecto, roles de IAM, región). Los proveedores de endpoint local (`ollama`, `lmstudio`) no tienen clave y quedan excluidos por la misma razón.

Pasar `value=None` a `write_org_secret` elimina la fila. Los llamadores que leen un secreto lo consumen de inmediato (p. ej., para construir un cliente LLM) y no deben reflejarlo en ninguna respuesta de la API.

## Endpoints REST y JSON:API autogenerados {: #auto-generated-rest-jsonapi-endpoints }

Las tablas registradas se exponen como endpoints REST y JSON:API junto con la interfaz GraphQL.

| Interfaz | Ruta de montaje | Especificación |
| ----------- | ----------- | ------ |
| REST | `/rest/<table-id>` | GET/POST simple con parámetros de consulta |
| JSON:API | `/jsonapi/<table-id>` | [jsonapi.org](https://jsonapi.org) compliant — pagination, relationships, error objects |

Estos endpoints aplican el mismo pipeline de seguridad (RLS, enmascaramiento, verificaciones de rol) que el endpoint GraphQL.

## Suscripciones {: #subscriptions }

Las suscripciones SSE se sirven en `GET /data/subscribe/{table}`. Tres modos de entrega:

| Modo | Mecanismo | Cuándo se usa |
| ------ | ----------- | ----------- |
| **LISTEN/NOTIFY** | `LISTEN` de PostgreSQL en un canal | Orígenes PG con actividad de mutaciones |
| **Sondeo** | Vuelve a ejecutar la consulta a intervalos | Orígenes que no son PG, o cuando no hay CDC disponible |
| **Debezium CDC** | Tema de Kafka del conector Debezium | Flujos de cambios de alta frecuencia |

El cliente recibe `text/event-stream` con un evento JSON por cada fila modificada o diferencia.

## Sistema de eventos y webhooks {: #event-webhook-system }

Las mutaciones de base de datos (INSERT/UPDATE/DELETE) pueden desencadenar eventos salientes mediante los módulos `events/` y `webhooks/`.

```text
Mutation executed → EventDispatcher → match event trigger rules
                                          ↓
                               WebhookExecutor → HTTP POST to configured URL
```

Los disparadores de eventos se definen en la configuración y se emparejan por tabla, tipo de operación y filtro de fila opcional. Las cargas útiles de webhook incluyen el tipo de operación, la fila modificada y el contexto de rol.

## Servicios en segundo plano {: #background-services }

Cuatro bucles en segundo plano se inician durante el ciclo de vida de la aplicación (`api/app.py`):

| Servicio | Intervalo | Propósito |
| --------- | ---------- | --------- |
| Bucle de actualización de MV | 30 s | Sondea `get_due_for_refresh()`, ejecuta CTAS o DELETE+INSERT en las MV obsoletas |
| Evaluación de la replicación de tablas ocupadas | `replication.hot_interval` | Promueve una tabla cuyo recuento de sentencias superó su umbral y solicita su réplica; degrada una que cayó por debajo de la mitad. Se ejecuta en el único proceso que tiene el bloqueo del planificador |
| Refresco de tablas activas | `hot_tables.refresh_interval` | Vuelve a leer de su origen cada tabla mantenida en memoria, y descarta las que no puede leer. Se ejecuta en cada worker, sobre las filas propias de ese worker |
| Sondeador de orígenes de API | Intervalo por origen | Vuelve a obtener y a guardar en caché los orígenes REST/GraphQL/gRPC remotos |

### Tablas activas y tablas replicadas cuando están ocupadas {: #hot-tables-and-replicated-when-busy-tables }

| Nivel | Almacenamiento | Criterios de promoción | Latencia de acceso |
| ------ | --------- | ------------------- | ---------------- |
| Activo | Memoria del proceso | Recuento de filas < umbral, o es destino de una relación | <1 ms |
| Replicado cuando está ocupada | Réplica en el almacén del motor | `replicate` es Default o Hot-N y las sentencias gobernadas que leen la tabla superaron su umbral | La lectura propia que hace el motor de su almacén |
| Frío | Origen remoto | Por defecto | 50–500 ms |

Una tabla está como mucho en uno de los dos: una tabla que gestiona el nivel activo no se replica por estar ocupada.

Una tabla pequeña que lee el motor se responde desde la memoria por defecto. La primera sentencia que el motor ejecuta sobre una tabla con no más de `hot_tables.auto_threshold` filas (1.000 por defecto), o sobre la tabla de destino igual de pequeña de una relación, por ejemplo unida a una tabla de otro origen, la carga entera en la memoria del worker que atendió la lectura. Las sentencias posteriores que el motor ejecuta allí se responden desde esas filas. Una sentencia que va directamente a su propio origen no carga nada, y lee las filas actuales de ese origen incluso mientras la tabla está en memoria.

- **Una escritura a través de Provisa** se ve en la siguiente lectura en todos los workers. La escritura cambia una marca que se guarda para la tabla en el Redis compartido, o en el plano de control cuando el despliegue no tiene Redis compartido o la plataforma tiene varias regiones. Un worker comprueba la marca antes de responder desde la memoria, y lee el origen cuando la marca ha cambiado. La comprobación es un viaje de ida y vuelta a ese almacén por cada sentencia respondida desde una tabla mantenida en memoria.
- **Un cambio hecho en el origen fuera de Provisa** se ve después del intervalo de refresco, `hot_tables.refresh_interval` (la vida por defecto de una vista materializada, 300 segundos, cuando no está establecido).
- **Para desactivarlo en una tabla**, establezca `hot: false` en la tabla en el archivo de configuración. `hot: true` carga la tabla cuando arranca el servidor y responde todas sus lecturas desde la memoria. Ninguna tabla se mantiene más allá de `hot_tables.max_rows` (el límite de tamaño anterior cuando no está establecido) o `hot_tables.max_bytes`.

## Importación de metadatos (Hasura v2 / DDN) {: #metadata-import-hasura-v2-ddn }

Los despliegues existentes de Hasura pueden convertirse a configuración de Provisa sin reescritura manual.

| Módulo | Entrada | Salida |
| -------- | ------- | -------- |
| `hasura_v2/` | `metadata.yaml` de Hasura v2 | `config.yaml` de Provisa |
| `ddn/` | JSON del supergrafo de Hasura DDN | `config.yaml` de Provisa |

Ambos convertidores mapean tablas rastreadas, relaciones, permisos y esquemas remotos. El resultado es una configuración de Provisa completa lista para su despliegue.

## Apollo Federation

`compiler/federation.py` expone Provisa como un subgrafo de Apollo Federation v2. El SDL del subgrafo se autogenera a partir del esquema publicado con directivas `@key` en las columnas de clave primaria y anotaciones `@external`/`@provides` en las relaciones entre subgrafos. Provisa responde a las consultas `_entities` y `_service` requeridas por el gateway de federación.

## Paginación basada en cursor {: #cursor-based-pagination }

Todas las consultas de lista admiten paginación por cursor de estilo Relay mediante `compiler/cursor.py`. Los clientes pasan argumentos `first`/`after` (hacia adelante) o `last`/`before` (hacia atrás). El compilador codifica la posición de la fila como un cursor opaco en base64 e inyecta las cláusulas `WHERE`/`LIMIT` apropiadas. Cada consulta de lista devuelve un objeto `pageInfo`:

| Campo | Tipo | Descripción |
| ------- | ------ | ------------- |
| `hasNextPage` | Boolean | Verdadero si hay más resultados después de esta página |
| `hasPreviousPage` | Boolean | Verdadero si hay resultados antes de esta página |
| `startCursor` | String | Cursor del primer nodo de esta página |
| `endCursor` | String | Cursor del último nodo de esta página |

## Consultas de agregación {: #aggregate-queries }

Cada tabla registrada obtiene un campo raíz `{table}_aggregate` autogenerado (`compiler/aggregate_gen.py`). El tipo de agregación expone `count`, `sum`, `avg`, `min`, `max` por columna numérica, y `nodes` para acceso filtrado a filas con selección de campos completa (mismo RLS/enmascaramiento que la consulta base). Un agregado sobre una tabla, desde cualquier superficie (SQL o compilada), se responde desde una vista materializada fresca que lo preagrega, sin declarar nada: una vista cuyo SQL es un `GROUP BY` de una sola tabla con `SUM`, `COUNT`, `MIN` y `MAX` con nombre sirve los agregados que agrupan por un subconjunto de sus columnas de agrupación y filtran solo por ellas. Cada agregado se vuelve a agregar sobre los almacenados (`COUNT` como la suma de los conteos almacenados, `AVG` a partir de una suma y un conteo almacenados de la misma columna); lo que la vista no puede responder exactamente queda para la tabla. La reescritura se ejecuta después del gobierno, así que un filtro de filas sobre una de las columnas de agrupación de la vista se traslada a la vista, y un filtro de filas sobre cualquier otra columna, o una máscara sobre una columna sumada, deja la lectura a la tabla.

## Consultas persistidas automáticas (APQ) {: #automatic-persisted-queries-apq }

`apq/cache.py` implementa el protocolo de cable APQ de Apollo. Cuando un cliente envía solo un hash de consulta (`extensions.persistedQuery`), Provisa lo busca en Redis. Si no lo encuentra, devuelve un error `PersistedQueryNotFound`; el cliente reintenta con el cuerpo completo de la consulta, que Provisa almacena. Esto es independiente de la caché de resultados (`cache/`).

## Roles heredados {: #inherited-roles }

Los derechos y las concesiones se resuelven de forma distinta en tiempo de ejecución.

Un rol nombra en `parents`, en orden, los roles de los que hereda. En la construcción en tiempo de ejecución, `security/inheritance.py` recorre los ancestros de cada rol en profundidad en ese orden, cada uno una vez, y los pliega en las propias copias de los datos cargados de la construcción, de modo que cada búsqueda posterior sigue indexada por el id del rol actuante.

**Derechos.** Un rol tiene lo que se le da intersecado con la unión de lo que tienen sus roles padre, tanto para capacidades como para dominios y regiones, mediante `effective_rights`. Las capacidades de un rol estándar se suman a las de sus ancestros en lugar de intersecarse.

**Concesiones.** El `visible_to` de una columna, y el `visible_to` de una métrica, función o webhook, rige para un rol hijo cuando cualquier entrada nombra a ese rol hijo o a cualquier rol ancestro de su cadena. `expand_grants` añade el rol hijo a cada lista de concesiones que nombra a un ancestro. La resolución de las entradas de máscara la gestiona aparte `security/masking.resolve`, que recorre la misma cadena.

**Filtros de fila.** La RLS se resuelve por tabla: la regla propia del rol hijo (su regla de tabla antes que su regla de dominio) combinada con AND con las reglas que resuelven sus roles padre, combinadas con OR. Un rol padre sin regla equivale a todas las filas. Las restricciones de escritura se resuelven por operación del mismo modo: sus columnas se unen y sus condiciones de fila y de comprobación se combinan con OR.

**Propiedades.** Una propiedad (límite de tasa, `max_rows`, un valor de sesión) viene del propio rol o, si no, del primer ancestro que la establece, buscado en profundidad en el orden declarado de los padres.

Un rol padre debe existir y nombrarse una sola vez. Un rol no puede ser su propio padre, ni directamente ni a través de un ciclo. Un rol del que heredan otros roles no puede eliminarse hasta que todos sus roles hijo se reasignen a otro padre.

Los roles estándar se definen en `core/standard_roles.yaml`, se escriben en cada esquema del modelo en cada `init_schema` (`db.assert_standard_roles`) y las superficies de administración y el cargador de configuración los rechazan. Cada uno es un trabajo: `viewer`, `analyst`, `data_writer`, `developer`, `modeler`, `data_product_owner`, `data_steward`, `security_admin`, `dq_steward`, `source_admin`, `member_admin`, `org_operator`, `org_admin` y `platform_admin`. Una petición actúa con los roles que nombra, y de cada uno se comprueba que esté asignado en el entorno que la atiende; varios roles actúan como un metarrol, la unión de sus derechos (`security/meta_role.py`). Como los roles y las asignaciones son filas del esquema de cada entorno, lo que una persona puede hacer en un entorno procede solo de lo que está asignado allí, y ningún entorno anula un derecho. El rol de sandbox que tiene un visitante de "Try it Out" es una unión de roles estándar; el visitante lee las columnas de una demo copiada a través de las concesiones que nombran a `viewer` o `data_steward`, que el sandbox hereda.

## Gancho de aprobación ABAC {: #abac-approval-hook }

`auth/approval_hook.py` es un gancho de autorización enchufable invocado antes de la ejecución de la consulta, después de RLS y enmascaramiento. Se integra con motores de políticas externos (OPA, servicios ABAC personalizados).

| Ajuste | Descripción |
| --------- | ------------- |
| Transport | `webhook` (HTTP POST), `grpc`, or `unix_socket` |
| Ámbito | Por tabla, por origen o global |
| Política de respaldo | `allow` o `deny` cuando el endpoint del hook no es accesible |

## Detección automática de tipos enumerados {: #enum-type-auto-detection }

`compiler/enum_detect.py` examina los tipos enum nativos de PostgreSQL (`pg_enum`) al generar el esquema. Una columna de un tipo enum de PostgreSQL definido por el usuario pasa a ser un tipo enum de GraphQL, y sus valores pasan a ser miembros del enum en lugar de escalares de cadena.

## Disparadores programados {: #scheduled-triggers }

`scheduler/jobs.py` usa APScheduler para ejecutar trabajos en segundo plano definidos como disparadores cron o de intervalo. Cada trabajo puede hacer POST a una URL de webhook o ejecutar una mutación contra el endpoint de datos; la salida Kafka en vivo de una tabla (`live.outputs`) se sondea en el mismo planificador. Los disparadores se configuran mediante la API de administración (mutaciones `scheduledTrigger`) o la clave `scheduled_triggers` en la configuración YAML.

## Sugerencias de rendimiento de federación {: #federation-performance-hints }

`compiler/hints.py` analiza las sugerencias de steward incorporadas en las consultas como comentarios, usando la sintaxis de comentarios de Provisa. El formato de la sugerencia varía según el lenguaje de consulta:

```graphql
# @provisa route=federated
{ orders { id amount } }
```

```sql
-- @provisa route=federated
SELECT id, amount FROM orders
```

```cypher
// @provisa route=federated
MATCH (o:Order) RETURN o.id, o.amount
```

| Indicación | Efecto |
| ------ | -------- |
| `route=federated` | Fuerza la federación mediante el motor de federación, sin pasar por el enrutamiento de driver directo |
| `route=direct` | Fuerza la ejecución con driver directo |
| `cache=true` | Activar la caché de respuestas para esta consulta (forma de comentario SQL: `-- @provisa cache=true`) |
| `cache_ttl=N` | Activarla y conservar el resultado en caché N segundos (`-- @provisa cache_ttl=N`) |

La caché de respuestas se activa por solicitud: GraphQL usa la directiva `@cached(ttl: Int)`, SQL y Cypher el comentario `cache`/`cache_ttl`, y gRPC los metadatos de llamada `x-provisa-cache` / `x-provisa-cache-ttl`. La indicación se aplica en cada transporte que lleva el lenguaje (Cypher sobre HTTP, Bolt y Arrow Flight; GraphQL sobre HTTP y Arrow Flight). Una solicitud sin ella nunca lee ni escribe la caché, y ninguna forma lee datos más recientes de lo que permiten los ajustes de origen y tabla del operador. Consulte [Caché](configuration.md#per-request-opt-in).

## Restricciones de escritura y presets en mutaciones {: #write-restrictions-and-presets-in-mutations }

Los `write_grants` de una tabla indican, por rol y operación, qué columnas puede nombrar una escritura, qué filas puede tocar y qué valores establece el propio permiso. `compiler/write_admission.py` admite cada escritura en la etapa de gobierno, así que GraphQL, SQL, Cypher y las demás superficies obtienen la misma respuesta: el derecho `write`, el permiso del rol para la operación, las columnas, los presets añadidos a la sentencia, el predicado `rows` combinado con AND en el `WHERE` y el `check` evaluado sobre las filas nuevas antes de que nada llegue a un origen. Los presets provienen de una variable de sesión, un literal o el momento de la escritura. La sentencia no puede suministrar una columna con preset, de modo que los presets no están en el tipo de entrada de mutación de GraphQL generado.

## Explorador de esquemas GraphQL Voyager {: #graphql-voyager-schema-explorer }

La UI de administración (`provisa-ui/src/pages/SchemaExplorer.tsx`) incrusta GraphQL Voyager como visualización interactiva del esquema. Dibuja el esquema limitado al rol como un diagrama entidad-relación que se puede desplazar, ampliar y recorrer con clics, con las tablas como nodos y las relaciones como aristas. El esquema que muestra siempre está filtrado por el rol seleccionado en ese momento.

## Orden de aplicación de la seguridad {: #security-enforcement-order }

Consultar no tiene barrera de capacidad; la gobernanza sale por completo de controles en la capa de datos. Una petición de SQL en bruto se rechaza (HTTP 403) para cualquier tabla fuera del ámbito de objetos del rol antes de que se ejecute la gobernanza.

1. **Visibilidad de objetos**: el esquema por rol oculta las tablas/columnas no autorizadas; las tablas fuera de alcance en SQL sin procesar se rechazan
2. **Aplicación de relaciones**: los recorridos deben existir en el catálogo de relaciones aprobado, a menos que el rol tenga `ignore_relationships`: entre los roles de sistema precargados, solo `modeler` lo tiene. En el modo de alta seguridad la capacidad se ignora y ningún recorrido escapa del catálogo
3. **RLS**: inyección de cláusula WHERE por tabla y por rol
4. **Enmascaramiento de columnas**: transformación de datos por columna y por rol
5. **Límite de filas (LIMIT)**: tope de recuento de filas para roles sin `full_results`; el muestreo estadístico aleatorio es una función de consulta de usuario independiente

Las cuatro interfaces de consulta (HTTP, Flight, gRPC, pgwire) aplican el mismo pipeline de gobierno de Etapa 2; ninguna ruta de cliente puede evitarlo sin evitar el servidor.

## Límites de escalabilidad {: #scalability-limits }

Provisa es una capa fina de compilación y enrutamiento, y añade milisegundos de un solo dígito a la latencia de las consultas. Las vías en las que Provisa serializa los datos del resultado sí están limitadas por la memoria del proceso. Dos vías no tienen límite alguno:

| Ruta | ¿Limitada por memoria? | Adecuada para |
| ------ | -------------- | ------------- |
| JSON en línea (HTTP) | Sí | Resultados pequeños y medianos |
| **Arrow Flight streaming (gRPC :8815)** | **No** | **Unbounded — streaming via Zaychik or warehouse Arrow API** |
| Protobuf gRPC en línea (:50051) | Sí | Resultados medianos, servicio a servicio |
| Redirección: carga de Provisa (JSON, CSV, NDJSON, Arrow IPC) | Sí | Resultados medianos, descarga de archivos |
| **Redirect: CTAS (Parquet, ORC)** | **No** | **Unbounded — federation engine writes to S3** |

### Sondeo de umbral {: #threshold-probing }

Para la redirección basada en umbral, Provisa inyecta `LIMIT threshold + 1` en la consulta como sonda. Si el resultado tiene menos filas, se devuelve en línea (resultado completo, sin trabajo desperdiciado). Si el resultado alcanza el límite, la sonda se descarta y la consulta completa se vuelve a ejecutar mediante CTAS o carga de Provisa. Esto evita `SELECT COUNT(*)` (que algunos orígenes no optimizan) y funciona en cualquier origen.

Para cargas de trabajo analíticas grandes, use una de las siguientes opciones:

- **Arrow Flight** (puerto 8815) para transmisión a herramientas de datos: los lotes fluyen a través de Provisa sin materializarse
- **Redirección a Parquet/ORC** para exportaciones basadas en archivos: el motor de federación escribe directamente en S3, Provisa devuelve una URL prefirmada

## Infraestructura {: #infrastructure }

| Servicio | Imagen | Puerto | Propósito |
| --------- | ------- | ------ | --------- |
| API de Provisa | (proceso del host) | 8001 | Endpoint HTTP/REST |
| Provisa Flight | (proceso del host) | 8815 | Servidor gRPC de Arrow Flight |
| Provisa gRPC | (proceso del host) | 50051 | Servidor gRPC de Protobuf |
| Federation Engine | `trinodb/trino` (default) or external warehouse | 8080 / varies | Query federation engine — Trino for the embedded stack; Snowflake/Databricks/BigQuery/Fabric/Synapse/DuckDB for warehouse targets |
| Zaychik | `provisa-zaychik` (compilado desde el código fuente) | 8480 | Proxy Arrow Flight SQL para Trino; no se necesita con motores de almacén de datos |
| PostgreSQL | `pgvector/pgvector:pg16-trixie` | 5432 | Metadatos de configuración + catálogo Iceberg |
| MongoDB | `mongo:7` | 27017 | Origen de datos NoSQL de demostración |
| MinIO | `minio/minio` | 9000/9001 | Almacenamiento de objetos compatible con S3 |
| Redis | `redis:7-alpine` | 6379 | Caché de resultados de consulta |
| PgBouncer | `edoburu/pgbouncer` | 6432 | Agrupación de conexiones para PG |
| Kafka | `confluentinc/cp-kafka:7.6.0` | 9092 | Orígenes de datos en streaming |
| Schema Registry | `confluentinc/cp-schema-registry:7.6.0` | 8081 | Gestión de esquemas Avro/Protobuf |
