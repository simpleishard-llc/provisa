# Comandos {: #commands }

Un comando es una función registrada y gobernada que pone el cómputo externo bajo la gobernanza, la auditoría y el linaje de Provisa. El motor de federación maneja SQL de forma nativa. Un comando cubre el cómputo que SQL no puede expresar, como un microservicio de enriquecimiento, un modelo de Python, un script de shell o un procedimiento almacenado nativo de la base de datos. Lo registra una vez, y cada superficie de cliente (GraphQL, SQL por pgwire, REST, Arrow Flight, gRPC, Bolt/Cypher) puede invocarlo con idéntica gobernanza.

Los comandos son una de las formas de escribir lógica de negocio en Provisa. Vea [La lógica de negocio en Provisa](business-logic.md).

Un comando es un **RPC gobernado**. Sus entradas y salidas están declaradas, tipadas, validadas, trazadas y conectadas al linaje. Un paso de ETL improvisado, una llamada curl sin gobierno o un subproceso no tienen nada de eso.

Cada comando devuelve un conjunto de datos, una lista de filas tipadas. Las filas de una mutación describen lo que cambió. Un comando declarado sin columnas de salida devuelve un conjunto de datos vacío.

## Tipos de implementación {: #implementation-kinds }

Estos son los valores de `impl_kind` que más se registran:

| `impl_kind` | Transporte |
| --- | --- |
| `source_procedure` | Procedimiento almacenado nativo en un origen registrado |
| `source_operation` | Una operación de escritura de un origen OpenAPI, GraphQL remoto o gRPC, pasada tal cual (véase [Operación de escritura de un origen remoto](#a-remote-sources-write-operation)) |
| `source_query` | El propio lenguaje de consulta del origen: un pipeline de agregación de MongoDB, o SQL nativo en un origen relacional (véase [SQL nativo en un origen relacional](#native-sql-on-a-relational-source)) |
| `script` | Subproceso local alimentado con JSON por stdin, lee JSON desde stdout |
| `http` | Endpoint HTTP/S; cuerpo de solicitud JSON, respuesta JSON |
| `grpc` | gRPC unario; puente JSON sin proto |
| `python` | Invocable Python en proceso (`module:attr`) |

`script` y `python` son código de host: se ejecutan en el propio host del servidor, y un despliegue solo los permite cuando su operador activa el código de host (consulte [Código de host](#host-code)).

El direccionamiento (el `name` del catálogo y `function_name`) está desacoplado del `binding`
(transporte y ubicación). Cambie el binding y el gobierno, el linaje y los contratos del llamador
del comando permanecen sin cambios.

## Tipos de argumento {: #argument-kinds }

Cada argumento declara un `arg_kind`:

| `arg_kind` | Comportamiento |
| --- | --- |
| `column_value` | Escalar; se pasa directamente en la carga de la solicitud |
| `table_ref` | Perezoso; Provisa pasa el nombre de la tabla; el servicio obtiene los datos |
| `result_set` | Eager; Provisa lee la relación y envía sus filas |

Los comandos `http` y `grpc` **deben** declarar al menos un argumento `table_ref` o `result_set`.

Un argumento de relación dado como tabla la nombra por su nombre lógico, el `schema.table` con el que una sentencia SQL la lee (por ejemplo `pet_store.pets`). Una tabla `result_set` se lee a través del pipeline gobernado como el rol que llama, de modo que se aplican los filtros de filas, las máscaras y la visibilidad de columnas de ese rol, y solo se leen las columnas declaradas del argumento. Una referencia física `source.schema.table`, o cualquier nombre con el que SQL no sirve ninguna tabla, se rechaza con HTTP 400 indicando la forma que espera. Un `result_set` también puede darse como una consulta, que se ejecuta de la misma manera, o como un array JSON de filas.

El `@command` o `@query` de un código fuente lee por sí mismo un `table_ref`. La referencia que recibe contiene el nombre de la tabla, sus columnas declaradas, `connection` (una conexión PostgreSQL: `host`, `port`, `user`, `password`, `database`, `sslmode`) y `sql`, la sentencia que lee esas columnas. La contraseña es un token acuñado para esta sola llamada y vinculado al rol que llama, de modo que la tabla se lee a través del pipeline gobernado como ese rol y una columna que el rol no puede ver no está disponible. La conexión va al listener de tokens acuñados, `server.minted_pgwire_port`, que no acepta nada más; es el único puerto de Provisa al que puede llegar el sandbox de un código fuente, y a un host remoto, como un clúster de Spark, se le da la dirección `server.hostname`. Un código fuente en Go declara estos campos en su propia estructura `TableRef`.
Un comando externo que solo reciba argumentos escalares se invocaría una vez por fila, lo que
anula el batching. El dispatcher rechaza esta configuración en el momento de la llamada (422).

Un argumento puede declarar un `default`. Una llamada en cualquier superficie puede omitir ese argumento, y toma el valor por defecto; un argumento sin él es obligatorio, y una llamada que lo omite se rechaza nombrándolo. El valor por defecto se comprueba contra el tipo del argumento cuando se guarda el comando.

```yaml
    arguments:
      - name: config
        type: json
        default: {}
```

Un comando que devuelve un conjunto (declarado mediante `output_columns` y `return_schema`) es una
función de valor tabular. Úselo en una cláusula `FROM` o en un `JOIN`.

## Invocar comandos {: #calling-commands }

Los ejemplos de abajo usan `label_pets` y `random_python_set`, dos comandos `python` de la demo.
`random_python_set` recibe argumentos primitivos y devuelve filas fabricadas. `label_pets` recibe
un argumento `result_set` (una relación de mascotas) más argumentos escalares opcionales, y devuelve columnas derivadas.

### 1. Solo argumentos primitivos {: #1-primitive-arguments-only }

Pase un literal SQL donde un comando espera un escalar. Provisa lo lee como PostgreSQL lee un literal de tipo desconocido: con la propia función de entrada del parámetro declarado. `random_python_set('10')` lee `'10'` como entero, la conversión que realiza `SELECT '10'::integer`. El literal `'5.5'` pasado a un parámetro `double` se convierte en el flotante `5.5`.

```sql
-- random_python_set(rows integer, seed integer)
SELECT * FROM random_python_set('5');
SELECT * FROM random_python_set('5', '42');  -- seed for reproducible output
```

Un literal que no se puede convertir lanza con el código de error de PostgreSQL:

| SQLSTATE | Significado | Ejemplo |
| --- | --- | --- |
| `22P02` | Sintaxis de entrada no válida para el tipo | `random_python_set('abc')` → no es un entero |
| `22003` | Valor fuera de rango para el tipo | `random_python_set('99999999999')` → demasiado grande para `integer` |
| `22008` | Valor de campo de fecha/hora fuera de rango | un comando de fecha llamado con `'2026-13-01'` |

Los valores que no son literales, como una cadena de Cypher o un `TRUE` de SQL, se comprueban tal cual contra el tipo declarado.

### 2. Un argumento de conjunto de datos {: #2-one-dataset-argument }

Un argumento `result_set` acepta tres formas, todas las cuales leen solo las columnas declaradas del argumento y aplican la seguridad a nivel de fila y las máscaras de columna del rol que llama.

Provisa lee la relación entera, hasta el tope estricto de filas de quien llama. Para los roles con un límite `max_rows` se aplica ese tope; para los roles sin uno se aplica el límite por defecto del servidor. Una relación que supera el tope se rechaza antes de que se ejecute el comando.

**Nombre lógico servido.** El nombre debe ser `schema.table`, el nombre con el que SQL la lee en el modelo servido. Los nombres físicos de tres partes (`source.schema.table`) se rechazan.

```sql
SELECT * FROM label_pets('pet_store.pets');
```

**Texto de consulta.** Sirve cualquier expresión `SELECT`, `WITH` o `VALUES`. La consulta se ejecuta por el
mismo pipeline gobernado, como el rol que llama. Si no hay ningún rol vinculado a la llamada, pasar una consulta
falla con `functions.relation_query_no_role`.

```sql
SELECT * FROM label_pets(
  'SELECT id, name FROM pet_store.pets WHERE available = TRUE'
);
```

**Filas JSON.** Pase un array JSON de objetos de fila cuando los datos ya están en memoria o llegan
de un origen externo.

```sql
SELECT * FROM label_pets(
  '[{"id": 1, "name": "Buddy"}, {"id": 2, "name": "Luna"}]'
);
```

Las mismas tres formas funcionan sobre GraphQL, pgwire, REST, gRPC, Bolt, Arrow Flight y MCP. Pase el valor como cadena bajo el nombre del argumento.

Un argumento `table_ref` funciona de otra manera: acepta solo un nombre `schema.table`. Provisa pasa ese nombre (más un token acuñado y los detalles de conexión) al invocable, que obtiene los datos por sí mismo. Pasar una cadena de consulta o un array JSON a un argumento `table_ref` falla con `functions.table_ref_not_a_table`.

### Componer una consulta como argumento de conjunto de datos {: #composing-a-query-as-a-dataset-argument }

Una llamada a un comando también sirve como valor en forma de consulta de un argumento `result_set`. La consulta interna se ejecuta primero; sus filas se pasan como un `result_set` materializado al comando externo.

```sql
-- Feed a filtered query result directly into label_pets.
SELECT * FROM label_pets(
  (SELECT id, name FROM pet_store.pets WHERE available = TRUE)
);
```

Cada comando se ejecuta con su propia comprobación de contrato de E/S. El resultado de la consulta interna se convierte en un diccionario `{"kind": "result_set", "columns": [...], "rows": [...]}` que el comando externo recibe como su argumento `input`.

### 3. Varios argumentos de conjunto de datos {: #3-multiple-dataset-arguments }

Cuando un comando declara más de un argumento `result_set`, cada uno llega en la carga de Python
bajo su propio nombre. La función los lee de forma independiente y puede unirlos o combinarlos como
necesite.

```python
def match_pets_to_vets(payload, session):
    pets = payload["pets"]     # {"kind": "result_set", "columns": [...], "rows": [...]}
    vets = payload["vets"]

    vet_map = {v["specialty"]: v for v in vets["rows"]}
    result = []
    for row in pets["rows"]:
        vet = vet_map.get(row["species"], {})
        result.append({**row, "vet_name": vet.get("name")})
    return result
```

Registrado con dos argumentos `result_set`:

```yaml
arguments:
  - name: pets
    type: String
    arg_kind: result_set
    columns:
      - {name: id, type: integer}
      - {name: name, type: text}
      - {name: species, type: text}
  - name: vets
    type: String
    arg_kind: result_set
    columns:
      - {name: id, type: integer}
      - {name: name, type: text}
      - {name: specialty, type: text}
```

Llámelo con dos referencias de tabla, una por argumento:

```sql
SELECT * FROM match_pets_to_vets('pet_store.pets', 'pet_store.vets');
```

En GraphQL y REST, pase cada argumento por su nombre:

```json
{ "pets": "pet_store.pets", "vets": "pet_store.vets" }
```

### 4. Un conjunto de datos más argumentos primitivos {: #4-a-dataset-plus-primitive-arguments }

Mezcle libremente argumentos `result_set` y `column_value`. Provisa prepara cada argumento de tipo
relación materializando o referenciando la tabla nombrada, y pasa los escalares sin cambios.

```yaml
arguments:
  - name: input
    type: String
    arg_kind: result_set
    columns:
      - {name: id, type: integer}
      - {name: name, type: text}
  - name: prefix
    type: text
    default: "P-"
  - name: min_score
    type: integer
    default: 0
```

La llamada SQL pasa la tabla como primer argumento y los escalares como literales tipados después:

```sql
SELECT * FROM label_pets('pet_store.pets', 'PET-', '30');
```

Si deja fuera los argumentos que tienen valores por defecto, toman sus valores declarados:

```sql
SELECT * FROM label_pets('pet_store.pets');  -- prefix = 'P-', min_score = 0
```

### 5. El argumento de sesión {: #5-the-session-argument }

Los comandos de Python reciben un segundo argumento junto a la carga: un objeto de sesión que lleva
el contexto de la invocación. Úselo para etiquetar las filas de salida con el id de traza, ramificar según el rol que llama,
o escribir información de auditoría que se une de vuelta a la traza de la invocación.

```python
def label_pets(payload, session):
    rows = []
    for row in payload["input"]["rows"]:
        score_pct = (int(row["id"]) * 37) % 100
        rows.append({
            "id": int(row["id"]),
            "score": round(score_pct / 100.0, 2),
            "label": f"{payload.get('prefix', 'P-')}{row['name']}",
            # Tag each output row with the trace id.
            # Audit rows written during this call carry the same id,
            # so they join back to this invocation in the trace log.
            "trace_id": session.correlation_id,
        })

    # Restrict output for roles without full access.
    if session.role_id not in ("data_steward", "org_admin"):
        rows = [r for r in rows if r["score"] > 0.3]

    return rows
```

El objeto de sesión tiene cuatro campos:

| Campo | Tipo | Descripción |
| --- | --- | --- |
| `correlation_id` | `str` | El id de traza de la invocación. Las filas de auditoría se unen de vuelta a él. |
| `identity` | `str` | `"definer"` o `"invoker"`: la identidad bajo la que se ejecuta la llamada. |
| `role_id` | `str \| None` | El id del rol que llama. |
| `token` | `str` | Un token de corta duración para la sesión de pgwire acuñada. |

La sesión es de solo lectura. No se puede cambiar su rol ni su token desde dentro del comando.

## El contrato del conjunto de datos {: #the-dataset-contract }

Cada argumento `table_ref` o `result_set` puede declarar un **contrato de columnas de entrada**:
una lista ordenada y tipada por IR de columnas en `FunctionArgument.columns`. El propio comando
declara un **contrato de columnas de salida** en `Function.output_columns`.

Ambos contratos se validan de forma estricta (fail-loud) en cada invocación:

- **Entrada (solo result_set):** tras la materialización, Provisa valida las filas contra las columnas declaradas. Los campos adicionales, los campos faltantes y los tipos incorrectos generan un HTTP 422.

- **Salida:** las filas devueltas por el comando se validan contra `output_columns` antes de
  llegar al llamador.
- **Proyección estrecha:** cuando se declara un contrato de entrada, la lectura de una tabla proyecta
  **solo esas columnas** (`SELECT "pets"."id", "pets"."name" FROM "pet_store"."pets"`)
  en lugar de `SELECT *`.

### El vocabulario de tipos IR {: #the-ir-type-vocabulary }

Los tipos de columna de los contratos usan los nombres de tipo IR canónicos:

`smallint` `integer` `bigint` `text` `boolean` `float` `double` `numeric`
`date` `timestamp` `time` `uuid` `bytea` `json`

Los alias comunes se resuelven automáticamente (`varchar` → `text`, `int4` → `integer`,
`jsonb` → `json`, etc.).

`return_schema` es la **proyección GraphQL** de `output_columns`. La fuente de verdad es `output_columns`, así que declárelo para la validación y el linaje, y añada `return_schema` para generar los tipos GraphQL.

## Cómo crear un comando {: #authoring-a-command }

### Archivo de configuración {: #config-file }

Este ejemplo es un comando `python`, así que solo se carga donde el código de host está permitido (consulte [Código de host](#host-code)).

```yaml
functions:
  - name: label_pets
    description: Label pets with a prefix and score threshold
    domain_id: pet-store
    kind: query
    impl_kind: python
    source_id: ""
    function_name: label_pets
    returns: ""
    binding:
      callable: demo.py_functions:label_pets
    arguments:
      - name: input
        type: String
        arg_kind: result_set
        columns:
          - {name: id, type: integer}   # narrow input contract
          - {name: name, type: text}
      - name: prefix
        type: text
        default: "P-"
      - name: min_score
        type: integer
        default: 0
    visible_to: [data_steward]
    output_columns:
      - {name: id, type: integer}
      - {name: score, type: double}
      - {name: label, type: text}
    return_schema:
      type: array
      items:
        type: object
        properties:
          id: {type: integer}
          score: {type: number}
          label: {type: string}
```

La variante gRPC (`enrich_grpc_set`) sigue el mismo patrón pero especifica `impl_kind: grpc` y un
`binding` con las claves `target` y `method` en lugar de `callable`:

```yaml
  - name: enrich_grpc_set
    impl_kind: grpc
    binding:
      target: ${env:DEMO_GRPC_TARGET:-localhost:50071}
      method: /provisa.demo.Enrich/EnrichRows
    arguments:
      - name: input
        type: String
        arg_kind: result_set
        columns:
          - {name: id, type: integer}
          - {name: region, type: text}
    output_columns:
      - {name: id, type: integer}
      - {name: embedding, type: text}
      - {name: geo, type: text}
```

### Lo que un comando dice de sí mismo {: #command-hints }

Quien llama a menudo quiere saber cómo es un comando antes de llamarlo, sobre todo cuando quien llama es un modelo de IA. Puede declarar cuatro cosas, cada una `true` o `false`:

| Pista | Significado cuando es verdadera |
|---|---|
| `deterministic` | La misma entrada da la misma respuesta |
| `idempotent` | Llamarlo dos veces no hace más que llamarlo una vez |
| `reversible` | Lo que cambia se puede deshacer |
| `reaches_outside` | Llama a un servicio que Provisa no opera |

```yaml
functions:
  - name: label_pets
    hints:
      deterministic: true
      reaches_outside: false
```

Una pista omitida se lee como no declarada. Las pistas solo informan a quien llama. Ningún derecho ni aprobación depende de una. Los clientes MCP reciben `idempotent`, `reversible` y `reaches_outside` como anotaciones de herramienta. En SQL las cuatro son columnas de `meta.tracked_functions` y `meta.tracked_webhooks`.

Un [agente](define-an-agent.md) llamado como comando nunca declara `deterministic`. Provisa lo deduce de los pasos del agente.

Provisa añade lo que puede ver por sí misma. Sabe si el comando escribe y si se usó un modelo en él, y las llamadas anteriores dan el tiempo y el costo habituales. Las dos clases se ven juntas en la página Commands.

### UI de administración {: #admin-ui }

El formulario de comandos en **Configuración → Comandos** incluye un editor de columnas de
entrada por conjunto de datos (una fila por columna declarada, con un selector de tipo IR) y un
editor de columnas de salida. Guarde el formulario para registrar o actualizar el comando sin
recargar la configuración.

## Composición inline {: #inline-composition }

Los comandos pueden aparecer **dentro** de una sentencia SQL mayor, donde los une, los usa en subconsultas o los proyecta; `SELECT * FROM fn(args)` es solo la forma más simple. La excepción es la operación de escritura de una fuente remota, porque se invoca sola (vea [Por qué no se puede componer](#why-it-cannot-be-composed)).

```sql
-- Label pets inline and join the result back to the source table.
SELECT p.id, p.name, lp.score, lp.label
FROM   pet_store.pets p
JOIN   label_pets('pet_store.pets') lp ON p.id = lp.id
WHERE  lp.score > 0.8;
```

Antes de que se ejecute el gobierno, la validación o el enrutamiento, el pipeline detecta las
llamadas a comandos registrados, ejecuta cada una a través del ejecutor gobernado compartido (de
modo que el contrato de E/S y el modelo de identidad se aplican exactamente igual que en una
llamada directa) y reescribe el sitio de la llamada como una relación local tipada.

La sustitución se adapta al tamaño: hasta 1000 filas, el resultado se incorpora inline como una
lista `VALUES` tipada; por encima de ese umbral, se registra como una relación local con nombre en
el motor.

Una instrucción localizada se enruta con normalidad. Las consultas de un solo origen permanecen en
el origen; solo las consultas genuinamente entre orígenes van al motor de federación.

## Operación de escritura de un origen remoto {: #a-remote-sources-write-operation }

Un origen OpenAPI, GraphQL remoto o gRPC ofrece operaciones de escritura. Registrar una como comando la hace invocable, gobernada y auditada desde todas las superficies. Añadir el origen no registra ninguna; usted registra las que desea, una por una, igual que registra tablas. El registro es la curación.

Qué ofrece un origen:

| Tipo de origen | Operaciones ofrecidas | Nombre de la operación |
| --- | --- | --- |
| `openapi` | Toda operación que no sea GET de la especificación | El `operationId` |
| `graphql_remote` | Todo campo del tipo `Mutation` remoto | El nombre del campo |
| `grpc_remote` | Todo método clasificado como mutación | `Service.Method` |

### Registrar una {: #register-one }

1. Abra **Modelo → Comandos** y añada un comando.
2. Elija el origen remoto. El formulario cambia a un selector de operaciones que lista lo que ofrece el origen.
3. Elija la operación, un dominio y los roles que pueden invocarla.
4. Opcionalmente active **Requiere aprobación** y rellene el campo **Escribe en la tabla**.

A través de la API GraphQL de administración, `availableFunctions(sourceId, schemaName)` lista las operaciones. El nombre del esquema es `openapi`, `graphql` o `grpc_remote`, según el tipo de origen.

Todo lo demás se deriva de la operación, envíe lo que envíe el formulario. Provisa sobrescribe estos campos:

```python
body.implKind = "source_operation"
body.kind = "mutation"
body.schemaName = OPERATION_SCHEMA[source_type]
body.returns = ""
body.binding = {}
body.materialize = False
body.arguments = [{"name": a, "type": "json"} for a in operation.arguments]
```

Cada argumento es de tipo `json`. Los argumentos de la operación son sus parámetros de ruta de OpenAPI (más `body` cuando la operación admite un cuerpo de solicitud), sus argumentos de mutación de GraphQL o sus campos de solicitud de gRPC. Una operación que el origen no ofrece se rechaza con 422, `functions.operation_not_offered`.

### Invocación {: #calling-it }

Provisa no da forma, tipo ni valida la entrada. Cada argumento va al servicio remoto sin cambios, con la credencial del origen, y la respuesta del servicio remoto vuelve sin cambios. Provisa gobierna quién puede invocar, en qué dominio, si se necesita aprobación, y registra la llamada.

Cómo recibe el servicio remoto los argumentos:

- **OpenAPI.** Los parámetros de ruta rellenan la plantilla de la ruta. `body` es el cuerpo JSON de la solicitud. Cualquier otro argumento va en la cadena de consulta.
- **GraphQL.** Los argumentos se envían como variables tipadas, cada una declarada con el tipo que le da el esquema remoto. La mutación pide de vuelta los campos escalares y de enumeración de la respuesta, y los de los objetos que contiene hasta dos niveles de profundidad.
- **gRPC.** Los argumentos pasan a ser el mensaje de solicitud de `Service.Method`.

La respuesta son las filas del comando: un objeto es una fila, una lista de objetos son sus filas, cualquier otra cosa es una fila `{"result": ...}`.

En GraphQL el comando es un campo de mutación y su respuesta es el escalar JSON.

```graphql
mutation {
  createIssue(input: {repositoryId: "R_kgDO...", title: "Crash on save"})
}
```

En las superficies SQL (pgwire y las demás que pasan SQL) escriba cada argumento como un literal JSON dentro de una cadena. `'{"title": "x"}'` es un objeto, `'"text"'` una cadena, `'3'` un número. Un literal que no es JSON válido falla con 422, `functions.json_argument_invalid`.

```sql
SELECT * FROM create_issue('{"repositoryId": "R_kgDO...", "title": "Crash on save"}');
```

En REST, envíe por POST un objeto JSON de argumentos a `/data/rest/{domain}/commands/{command}`. Un argumento `json` se documenta en la especificación generada como cualquier valor.

```bash
curl -X POST https://acme.provisa.org/data/rest/engineering/commands/create_issue \
  -H "Content-Type: application/json" \
  -d '{"input": {"repositoryId": "R_kgDO...", "title": "Crash on save"}}'
```

### Rechazos {: #refusals }

El rechazo del servicio remoto vuelve tal como lo formuló.

| Servicio remoto | Provisa responde |
| --- | --- |
| Rechaza la llamada (HTTP 4xx, `errors` de GraphQL, una llamada gRPC rechazada) | 422, `functions.remote_refused`, con `remote_status` y `answer` |
| Falla (HTTP 5xx) | 502, `functions.remote_refused` |

Si la credencial del origen puede ejecutar la operación lo decide el servicio remoto, cuando se invoca la operación. Provisa no puede probar una escritura al registrar sin ejecutarla.

### Aprobación {: #approval }

Active **Requiere aprobación** y cada llamada se somete al hook de aprobación del despliegue antes de ejecutarse. Solo se ejecuta si el hook la aprueba.

- Sin hook configurado: 403, `functions.approval_unavailable`.
- El hook deniega: 403, `functions.approval_denied`, con el motivo del hook.

El hook recibe al invocador, el rol, el nombre del comando y sus argumentos. Véase [Hook de aprobación ABAC](security.md#abac-approval-hook). La marca se almacena como `Function.requires_approval`, y la comprobación se aplica a cualquier comando que la active.

### Escribe en la tabla {: #writes-table }

Indique en el campo **Escribe en la tabla** la tabla en la que escribe la operación, como `schema.table`. Debe ser una tabla registrada del propio origen del comando; de lo contrario, el guardado se rechaza con 422, `actions.written_table_not_registered`. El ajuste es opcional.

Tras cada llamada que el servicio remoto acepta, Provisa la trata como una escritura en esa tabla. Descarta las respuestas en caché de la tabla, marca como obsoletas las vistas materializadas sobre ella, emite el evento de cambio, ejecuta los comandos que corren cuando cambia y recarga la tabla cuando se mantiene en caliente.

Cuando la tabla se lee de su réplica completa (la configuración del operador la pone allí, o el motor no puede leer su origen en su sitio), tras la llamada se pide una construcción de la réplica, con el motivo `write`. Los lectores conservan la réplica antigua hasta que la nueva la sustituye. Una tabla replicada fila a fila, o una con una columna de parámetro, no tiene una réplica completa que reconstruir.

### Por qué no se puede componer {: #why-it-cannot-be-composed }

Una operación de escritura es una acción. No transforma datos, y una vista o vista materializada que contuviera una ejecutaría la escritura cada vez que se leyera o refrescara. Por eso la llamada va sola. `SELECT * FROM create_issue(...)` por sí sola la ejecuta, y la misma llamada dentro de una sentencia mayor se rechaza esté donde esté, ya sea en un join, una subconsulta o una proyección.

Una vista o vista materializada cuya definición invoca una se rechaza al guardarla. Una definición que no se puede analizar también se rechaza mientras haya alguna operación de escritura registrada, ya que no se puede demostrar que no invoca ninguna.

```text
command 'create_issue' writes to its source and is called on its own: it cannot be composed in a query, a view or a materialized view
```

Una operación de fuente tampoco es un nodo de linaje. El linaje se lee del SQL de vistas y consultas, donde un comando aparece como nodo, y ninguna definición guardada puede llamar a una operación de fuente.

## SQL nativo en un origen relacional {: #native-sql-on-a-relational-source }

Un comando `source_query` en un origen relacional contiene SQL escrito en el dialecto propio de ese origen. Se ejecuta directamente en el origen, sobre la conexión que Provisa ya tiene para él. El motor de federación nunca ve el texto, ni tampoco la capa semántica. Úselo cuando el trabajo pertenece al SQL propio del origen, como una escritura de varios pasos o una extensión de un proveedor.

El binding contiene el texto como `sql`. Puede ser una sentencia o varias, separadas por punto y coma:

```yaml
functions:
  - name: add_pair
    source_id: sales-pg
    function_name: add_pair
    returns: ""
    kind: mutation
    impl_kind: source_query
    domain_id: sales
    visible_to: [writer]
    writes_table: public.orders
    arguments:
      - {name: a, type: integer}
      - {name: b, type: integer}
      - {name: r, type: text}
    output_columns:
      - {name: id, type: integer}
      - {name: region, type: text}
    binding:
      sql: |
        INSERT INTO public.orders (id, region) VALUES ({{a}}, {{r}});
        INSERT INTO public.orders (id, region) VALUES ({{b}}, {{r}});
        SELECT id, region FROM public.orders WHERE id IN ({{a}}, {{b}}) ORDER BY id
```

En la UI de administración, elija **Native SQL (relational source)** como implementación, y luego el origen y el SQL.

### Argumentos {: #arguments }

Escriba un argumento como `{{name}}`, como en un comando de pipeline y en un comando de sentencia. Cada llamada convierte el valor al tipo declarado del argumento y lo envía a la base de datos como parámetro enlazado. Un valor nunca se escribe en el texto SQL, así que `it's; DROP TABLE public.orders; --` se guarda como esa cadena. Puede usar un argumento tantas veces como quiera; cada aparición enlaza el mismo valor.

### Una transacción {: #one-transaction }

Las sentencias se ejecutan en orden, en una transacción en el origen. Si alguna sentencia falla, ninguna se confirma. Cuando todas tienen éxito, todas se confirman. La llamada responde con las filas de la última sentencia, comprobadas contra las columnas de salida declaradas del comando como las de cualquier comando. Un comando que no declara columnas de salida (`output_columns: []`) no responde nada.

El comando abre y confirma su propia transacción. Un `BEGIN` o `COMMIT` que un cliente envíe alrededor de la llamada no hace nada, como ocurre con todo comando. Una llamada llega a un solo origen.

### Tipo y tabla escrita {: #kind-and-written-table }

Provisa no analiza el SQL nativo para decidir qué hace. El comando es una consulta o una mutación porque usted lo declara así, y la tabla en la que escribe es la que nombra en `writes_table`. Tras una llamada a un comando que nombra una, Provisa trata la llamada como una escritura en esa tabla, como hace con la [operación de escritura de un origen remoto](#writes-table). Se descartan las respuestas en caché de la tabla y se marcan como obsoletas las vistas materializadas sobre ella.

### Una consulta lee y una mutación escribe {: #a-query-reads-and-a-mutation-writes }

Un comando declarado como consulta se ejecuta en una transacción de solo lectura, así que la propia base de datos le impide escribir. Si su texto contiene un `INSERT`, `UPDATE`, `DELETE` o cualquier otra escritura, PostgreSQL lo rechaza con `read_only_sql_transaction` (SQLSTATE 25006). La llamada falla con ese error y no se confirma nada. El ajuste de solo lectura termina con la transacción, así que la siguiente llamada en la misma conexión empieza en lectura y escritura. Un comando declarado como mutación se ejecuta en lectura y escritura.

### Un comando que escribe se llama solo {: #a-writing-command-is-called-on-its-own }

Un comando de SQL nativo declarado como mutación no se puede componer en una sentencia SQL mayor, como una unión o una subconsulta, ni en la definición de una vista o de una vista materializada. Escribiría cada vez que se lee la sentencia o se refresca la vista, así que Provisa rechaza la sentencia o la definición y nombra el comando. Llámelo por sí solo, como en `SELECT * FROM add_pair(10, 11, 'north')`. Un comando de SQL nativo declarado como consulta sí se puede componer.

### Gobierno {: #governance }

La llamada se gobierna como una llamada a un procedimiento almacenado. El rol debe tener `command_execution`, tener asignado el comando y llegar a su dominio. Con **Requires approval** activado, el hook de aprobación del despliegue decide cada llamada. Provisa no comprueba las sentencias una por una.

### Qué se rechaza al guardarlo {: #what-is-refused-when-you-save-it }

El texto se divide en sentencias con el propio tokenizador del dialecto del origen. Un punto y coma dentro de una cadena entrecomillada, un cuerpo entre signos de dólar o un comentario no termina una sentencia. Un comando se rechaza con 422, `actions.native_sql_invalid`, cuando:

| El texto | Por qué |
| --- | --- |
| Nombra `{{x}}` y el comando no declara ningún argumento `x` | Todo nombre debe ser un argumento |
| Nunca nombra un argumento declarado | Todo argumento debe usarse |
| Contiene `{{x}}` dentro de una cadena entrecomillada | Solo podría rellenarse escribiendo el valor en el texto |
| Contiene un parámetro de driver como `$1` | Escriba el argumento como `{{name}}` |
| Tiene una sentencia que empieza por `BEGIN`, `START`, `COMMIT`, `ROLLBACK`, `END` o `ABORT` | El comando ejecuta su propia transacción |
| No puede leerlo el tokenizador, como una cadena sin cerrar | No se puede dividir en sentencias |
| Está en un origen que no es relacional | El SQL nativo se ejecuta en un origen relacional |
| Está en un tipo de origen relacional en el que los comandos de SQL nativo aún no se ejecutan | El mensaje nombra el tipo |

Los comandos de SQL nativo se ejecutan en orígenes PostgreSQL.

## Comandos y linaje {: #commands-and-lineage }

Dado que cada comando declara sus columnas de entrada y salida, el linaje a nivel de columna
**se cierra a través del límite opaco del comando**. El motor de linaje aplica un cierre de
contaminación (taint closure): cada columna de salida declarada se deriva de cada columna de
entrada declarada.

**La consecuencia práctica:** la anchura de su contrato de entrada fija la precisión de ese cierre. Una entrada estrecha, con solo las columnas que el comando necesita, produce un cono de linaje ajustado y legible. Declarar cada columna de la relación de origen abre el abanico sobre cada salida. Sigue siendo correcto, porque no se pierde linaje, pero difumina la trazabilidad.

**Regla general:** pase la proyección mínima que el comando necesita y devuelva solo columnas derivadas. Las entradas devueltas sin cambios ensanchan el cono de contaminación, así que déjelas fuera.

Consulte [Linaje](lineage.md) para saber cómo aparecen los nodos de comando en el DAG y cómo
interpretarlos.

## Lista de permitidos de salida (egress) {: #egress-allowlist }

Los comandos `http` y `grpc` llaman a endpoints externos. Cada host de destino debe figurar en la `udf_egress_allowlist` del despliegue. El loopback (`localhost`, `127.0.0.1`, `::1`) siempre está permitido. Sin lista de permitidos, toda salida externa se deniega con HTTP 403, y no hay ningún valor por defecto silencioso.

## Código de host {: #host-code }

Un comando `python` llama a un `module:attr` dentro del proceso del servidor, y un comando `script` ejecuta un subproceso en el host del servidor. Cualquiera de los dos se ejecuta con todo lo que el servidor puede alcanzar: su memoria, sus credenciales, sus archivos y su red. Un código malicioso, defectuoso o voraz puede leer cualquiera de ellos, dejar sin recursos al servidor o tumbarlo. La entrada del comando en el modelo solo contiene una referencia al código (`module:attr`, o la ruta del script), así que el código en sí no viaja con el modelo cuando el modelo se promueve a otro entorno.

El ajuste de despliegue `commands.allow_host_code` rige ambos tipos. Está desactivado por defecto. Mientras está desactivado:

- registrar un comando de cualquiera de los dos tipos se rechaza, ya sea desde la API de administración o desde un archivo de configuración;
- actualizar un comando a cualquiera de los dos tipos se rechaza;
- llamar a un comando existente de cualquiera de los dos tipos se rechaza, con HTTP 403 y el código
  `functions.host_code_refused`.

Solo el operador puede establecerlo. Está en la página de ajustes de despliegue, en Seguridad, y también se puede establecer en el archivo de configuración o en el entorno:

```yaml
server:
  commands:
    allow_host_code: true
```

```bash
PROVISA_COMMANDS_ALLOW_HOST_CODE=true
```

Los [orígenes de código](code-sources.md) son la alternativa gobernada: su código se ejecuta en un sandbox, está fijado a una versión y se promueve con el modelo.

### Sandbox de código fuente frente a Python en proceso {: #code-source-sandbox-vs-python-in-process }

Un worker de código fuente se ejecuta bajo el sandbox de procesos del sistema operativo. En macOS, `sandbox-exec`
aplica un perfil de denegación total que permite solo lecturas de los directorios declarados y acceso a la red
a través del proxy de salida (egress). En Linux, Landlock restringe el acceso al sistema de archivos y un filtro seccomp
bloquea la creación de nuevos sockets salvo TCP. En ambos casos, un worker no puede leer archivos arbitrarios, escribir
en el sistema de archivos ni marcar una dirección fuera de la lista de permitidos del proxy de salida.

Un comando `python` (`impl_kind: python`) funciona de otra manera. Se ejecuta en proceso en el servidor,
sin worker y sin sandbox. Tiene el mismo acceso que el propio proceso del servidor. Use comandos `python`
solo cuando controle y confíe en el invocable. Los códigos fuente son la elección correcta para código aportado por usuarios
o cualquier código que quiera que esté en un sandbox, versionado y promovido con el modelo.

## Trazado de invocaciones {: #invocation-tracing }

Cada invocación emite una traza, sea cual sea el resultado. La traza contiene el nombre del comando, el tipo de transporte, el modelo de identidad (DEFINER o INVOKER), las referencias a relaciones de entrada, el id de rol y la cardinalidad de salida. La emite el despachador, así que ningún `impl_kind` puede saltársela.

## Abrir en los exploradores {: #opening-in-the-explorers }

Cuando sigue el enlace de Cypher o SPARQL de un comando desde la página Comandos o desde la lista de comandos
de una tabla, la consulta se ejecuta de inmediato. Ve los resultados al instante sin un paso Run adicional.

Un comando de mutación se abre en el explorador de Cypher sin ejecutarse. El explorador lo mantiene sin ejecutar
porque ejecutarlo de inmediato realizaría la escritura. Rellene los parámetros que haga falta y ejecútelo
deliberadamente.

## Declaraciones de código fuente {: #code-source-declarations }

Las exportaciones de un código fuente se convierten en comandos y tablas mediante etiquetas en sus comentarios de documentación.
Una exportación etiquetada con `@command` es una mutación; `@query` es una lectura.

En Node.js, las etiquetas son líneas de comentario JSDoc sobre la función:

```typescript
/**
 * @command Refund an order.
 * @param order_id - The order to refund.
 */
export async function refundOrder(inputs: { order_id: number }): Promise<{ ok: boolean }> {
  // ...
}

/**
 * @query Score orders for a region.
 */
export function scoreOrders(
  inputs: { factor: number },
  orders: TableRef<{ id: number; region: string }>
): Array<{ id: number; score: number }> {
  // ...
}
```

En Python, Go y Rust, las etiquetas son líneas dentro del docstring o del comentario de documentación:

```python
def label_pets(payload, session):
    """@query Label pets with a prefix and score."""
    ...

def refund_order(payload, session):
    """@command Refund an order and return the updated row."""
    ...
```

Una etiqueta no reconocida es un error en el momento de leer el paquete. El origen se rechaza y cada etiqueta
desconocida se lista por su nombre. Las etiquetas JSDoc estándar (`@param`, `@returns`, etc.) se aceptan junto a las de
Provisa en los orígenes de Node.js; Python, Go y Rust aceptan solo las etiquetas de Provisa.

La descripción que escribe en el docstring o en el comentario JSDoc se convierte en la descripción del comando
en la UI y en la documentación de API generada.

## CLI: provisa metadata export

`provisa metadata export` es un trabajo del nivel de shell y se ejecuta fuera de la vía de RPC gobernado. Lanza la publicación de metadatos bajo demanda del servidor en ejecución enviando a `/admin/syncing/publish`, la publicación que ejecuta **Publish now** en la página Context Sync, hacia cada entrada cuya dirección incluye Export.

Úselo para lanzar exportaciones programadas desde cron o CI cuando la planificación configurada en
`reconcile_cron` no tenga suficiente granularidad:

```bash
provisa metadata export --api https://acme.provisa.org --token "$PROVISA_API_TOKEN"
```

Salida 0 = publicación completa. Salida 1 = publicación parcial o fallo de conexión.

Para la referencia completa de flags, las opciones de autenticación, el nombrado de hosts en
multiinquilino y un ejemplo de cron, consulte [Exportación de metadatos — Desde la línea de comandos](metadata-export.md#from-the-command-line).

Los comandos aparecen en la proyección git de cada entorno. Consulte [Entornos](environments.md) para saber cómo un comando y sus asignaciones de etiquetas sobreviven a un merge y a un pull.

## Crear command bindings para una biblioteca que ya usa {: #creating-command-bindings-for-a-library-you-already-use }

### Qué es un command binding {: #what-a-command-binding-is }

Un command binding es el nombre que un comando o función usa en un lenguaje concreto. Cada comando recibe un binding por defecto generado en cada superficie que expone Provisa: SQL, Cypher, GraphQL, REST, MCP, SPARQL y las demás. Renombrar un binding en un lenguaje, o excluir el comando de un lenguaje por completo, es hacer una declaración explícita. Si omite un lenguaje de la declaración, el comando aparece allí con su nombre generado.

SPARQL llama a un comando mediante una cláusula `SERVICE` que nombra su vinculación SPARQL:

```sparql
SELECT ?step ?label ?key ?relationship WHERE {
  SERVICE <urn:provisa:command:provisa.shortest_path> {
    [] provisa:start_label "Customers" ; provisa:start_key "1" ;
       provisa:end_label "Products" ; provisa:end_key "7"
  }
} ORDER BY ?step
```

Cada tripleta da a un argumento un valor literal, y un argumento con valor por defecto se puede omitir. Cada columna de salida que declara el comando enlaza la variable de su nombre, y un null deja esa variable sin enlazar. Un comando que cambia datos, o que no declara columnas de salida, se rechaza, igual que cualquier otro servicio.

SQL es el único lenguaje que no se puede excluir. Todas las demás superficies se compilan a SQL, así que un comando dirigido solo a Cypher sigue teniendo un binding de SQL.

Una variante que devuelve una forma de resultado distinta es su propio comando. Cuando `apoc.text.join` de APOC devuelve una cadena simple pero su comando general `text_join` devuelve un conjunto de filas, son dos comandos con dos implementaciones. Producir los resultados en la forma que espera quien llama es responsabilidad de quien desarrolla el comando. Un command binding es un nombre. Los argumentos, el gobierno y las concesiones se declaran una vez en el comando, y todos los bindings los comparten.

Un término que conviene mantener aparte: un term binding asocia un término de la ontología a una columna, visible en la pestaña **Bound columns** de la columna. Es un mecanismo distinto. Escriba siempre «command binding» completo.

### Una plantilla para el resultado {: #a-template-for-the-result }

La vinculación MCP de un comando puede nombrar una plantilla: un archivo HTML en el que se muestra el resultado del comando, con las columnas de salida que necesita. Establézcala en la pestaña Bindings del comando, o en el archivo de configuración:

```yaml
functions:
  - name: change_map
    # ...
    output_columns:
      - {name: initiative, type: text}
      - {name: group, type: text}
      - {name: severity, type: integer}
    language_bindings:
      mcp:
        template:
          name: change_map.html
          columns: [initiative, group, severity]
          html: |
            <ul id="map"></ul>
            <script>
              window.addEventListener("message", (event) => {
                if (event.data.method !== "ui/notifications/tool-result") return;
                for (const row of event.data.params.structuredContent.rows) {
                  const item = document.createElement("li");
                  item.textContent = `${row.initiative}: ${row.severity}`;
                  document.getElementById("map").append(item);
                }
              });
            </script>
```

El guardado se rechaza, nombrando la columna, cuando el comando no devuelve una que la plantilla necesita. Una columna con alias se pide por su alias, el nombre que llevan las filas.

Un cliente que admite MCP Apps abre la plantilla con las filas que puede leer quien llama, y lo mismo hace el chat de Provisa. Todo cliente recibe además esas filas como tabla en la respuesta de la herramienta. Un comando con plantilla aparece como herramienta tanto en la lista corta de herramientas como en la completa.

La plantilla muestra lo que devolvió el comando. Sus scripts y estilos deben estar dentro del archivo: la página se sirve con una política de contenido que bloquea toda dirección externa, y una petición que haga al cliente se rechaza.

### ¿Cuánto trabajo supone? {: #how-much-work-is-it }

Depende de dónde se ejecute la biblioteca.

| Biblioteca | Tipo de comando | Esfuerzo |
| --- | --- | --- |
| Una expresión escalar SQL pura | Plantilla de expresión SQL | Minutos |
| Una biblioteca de Python | Comando `python` | Pequeño |
| Cualquier cosa que se pueda llamar desde la línea de comandos | Comando `script` | Pequeño |
| Un servicio existente en otro lenguaje | Comando `http` o `grpc` | Moderado; usted ejecuta el servicio |
| Un plugin atado a otro runtime (p. ej., una extensión de Neo4j en Java) | Registre ese sistema como origen de Provisa y consúltelo en su sitio | Depende |

Un ejemplo trabajado por fila.

**Plantilla de expresión SQL.** `apoc.text.join(list, sep)` de APOC une una lista en una cadena. El equivalente en SQL es `array_to_string`. Declárelo como una función con una plantilla de expresión SQL, dé al command binding de Cypher su nombre APOC y deje que el transpilador haga el resto:

```yaml
functions:
  - name: text_join
    kind: query
    impl_kind: sql_expression
    binding:
      sql: "array_to_string({list}, {sep})"
    arguments:
      - name: list
        type: String
      - name: sep
        type: String
    language_bindings:
      cypher:
        name: apoc.text.join
```

El transpilador reescribe `{list}` y `{sep}` al dialecto de cada motor cuando se guarda la función. Una plantilla rota falla al guardarla.

**Biblioteca de Python.** Suponga que quiere que `langdetect` sea accesible como función gobernada. Apunte un comando `python` a un invocable de su código:

```yaml
functions:
  - name: detect_language
    kind: query
    impl_kind: python
    binding:
      callable: myapp.text_functions:detect_language
    arguments:
      - name: text
        type: String
    output_columns:
      - {name: language, type: text}
      - {name: confidence, type: double}
```

Los comandos `python` se ejecutan en proceso en el host del servidor. El operador debe activar primero el código de host (consulte [Código de host](#host-code)).

**Comando script.** `pdfinfo` es una herramienta de línea de comandos. Un comando `script` la envuelve:

```yaml
functions:
  - name: pdf_info
    kind: query
    impl_kind: script
    binding:
      argv: ["pdfinfo", "/mnt/files/{file_path}"]
    arguments:
      - name: file_path
        type: String
    output_columns:
      - {name: pages, type: integer}
      - {name: title, type: text}
```

Como `python`, los comandos `script` requieren el ajuste `allow_host_code` del operador.

**Servicio HTTP o gRPC.** Un modelo de puntuación de sentimiento está detrás de un endpoint HTTP. Regístrelo como un comando `http` y añada su host a la lista de permitidos de salida (egress):

```yaml
functions:
  - name: score_sentiment
    kind: query
    impl_kind: http
    binding:
      url: https://ml.internal/sentiment
      method: POST
    arguments:
      - name: reviews
        type: String
        arg_kind: result_set
        columns:
          - {name: id, type: integer}
          - {name: body, type: text}
    output_columns:
      - {name: id, type: integer}
      - {name: sentiment, type: text}
      - {name: score, type: double}
```

**Otro runtime.** Cuando un procedimiento está incrustado en otro sistema, como un recorrido de grafo escrito como extensión de Neo4j en Java, el camino directo es registrar ese sistema como origen de Provisa y consultarlo en su sitio. Provisa federa los resultados con el resto de su modelo sin copiar datos.

### Gobierno {: #governance_1 }

Cada comando se ejecuta bajo sus propias concesiones. Quien llama debe tener derechos tanto sobre el dominio como sobre el comando. Una función declarada como plantilla de expresión SQL es distinta: se ejecuta dentro de la consulta gobernada en lugar de como una llamada aparte, con exactamente la misma seguridad a nivel de fila que el resto de la sentencia. En cualquier caso, una biblioteca de terceros que llama a una función emulada nunca lee filas que el rol de quien llama no puede ver.

### El conjunto APOC que distribuye Provisa {: #the-apoc-set-provisa-ships }

Las herramientas de Cypher y los marcos de agentes llaman a APOC antes de escribir Cypher. La integración de LangChain con Neo4j, por ejemplo, lee el esquema del grafo con `apoc.meta.data`. Provisa distribuye las llamadas APOC que hacen estas herramientas como declaraciones de comando sobre este mismo mecanismo, en `provisa/core/apoc_commands.yaml`. Cada una está vinculada en Cypher a su nombre APOC, se ofrece en SQL con su propio nombre y se excluye de GraphQL, REST, MCP y SPARQL.

| Tipo | Nombres APOC | Cómo se ejecuta |
| --- | --- | --- |
| Introspección | `apoc.meta.data`, `apoc.meta.schema`, `apoc.schema.nodes` | Un comando `builtin`, respondido a partir del mapa de etiquetas del rol que actúa |
| Funciones | `apoc.text.join`, `capitalize`, `decapitalize`, `lpad`, `rpad`, `indexOf`; `apoc.coll.sum`, `max`, `min`, `contains`, `toSet`, `union`, `flatten`; `apoc.map.fromLists`; `apoc.date.currentTimestamp`; `apoc.convert.toString`, `toInteger`, `toFloat`, `toBoolean`, `toJson` | Una función `sql_expression`, empujada hacia abajo con la consulta |
| Recorrido | `apoc.path.expand`, `apoc.path.subgraphNodes` | Compilado al patrón de longitud variable que recorren, el mismo SQL recursivo |
| Rutas | `apoc.path.spanningTree`, `apoc.algo.dijkstra`, `apoc.algo.allSimplePaths` | Un comando `builtin`, que lee las relaciones paso a paso con el rol que actúa |
| Nodos y relaciones virtuales | `apoc.create.vNode`, `apoc.create.vNodes`, `apoc.create.vRelationship`, `apoc.create.virtual.fromNode`, `apoc.path.elements` | Parte del lenguaje Cypher, compilada en el SQL de la sentencia |

Un comando `builtin` ejecuta código que se distribuye con Provisa, nombrado en su binding:

```yaml
functions:
  - name: apoc_meta_data
    kind: query
    impl_kind: builtin
    binding:
      callable: apoc.meta.data
    arguments:
      - name: config
        type: json
    language_bindings:
      cypher:
        name: apoc.meta.data
      graphql:
        exclude: true
      rest:
        exclude: true
      mcp:
        exclude: true
      sparql:
        exclude: true
```

Un argumento puede declarar un valor por defecto, de modo que una llamada pueda omitirlo: `apoc.meta.data()` sin argumento toma su configuración por defecto, como lo llaman las versiones anteriores de LangChain.

Un comando llamado dentro de una sentencia de Cypher mayor nombra las columnas que produce, y el resto de la sentencia las lee. Esta es la sentencia que envía LangChain:

```cypher
CALL apoc.meta.data({sample: $SAMPLE})
YIELD label, other, elementType, type, property
WHERE NOT type = 'RELATIONSHIP' AND elementType = 'node'
  AND NOT label IN $EXCLUDED_LABELS
WITH label AS nodeLabel, collect({property: property, type: type}) AS properties
RETURN {label: nodeLabel, properties: properties} AS output
```

El modelo de gobierno hace el filtrado. Un rol que puede leer `Employees` pero no `Payroll` ve `Employees` y sus relaciones en el resultado. `Payroll` está ausente, y el Cypher que LangChain genere a continuación no puede referenciarlo. Los recuentos de la respuesta son nulos, porque una lectura de esquema nunca recorre los datos.

Los procedimientos de ruta toman un nodo inicial que la sentencia ha emparejado con una etiqueta, una etiqueta en la que termina el recorrido y una profundidad acotada. Un tipo de relación se recorre hacia fuera (`TYPE>`), hacia dentro (`<TYPE`), o en ambos sentidos cuando el recorrido termina en la propia etiqueta del inicio:

```cypher
MATCH (p:Person {name: 'Ada'})
CALL apoc.path.subgraphNodes(p, {relationshipFilter: 'KNOWS>', labelFilter: '+Person', maxLevel: 3})
YIELD node
RETURN DISTINCT node.name
```

Un nodo o una relación virtual existe solo en la respuesta de la sentencia que lo crea. Úselo para dibujar una ruta como una sola arista:

```cypher
MATCH (p:Pets)-[:BREED_INFO]->()-[:BREED_ASSIGNMENTS]->()-[:ASSIGNMENT_EMPLOYEE]->(e:Employees)
RETURN p, e, apoc.create.vRelationship(p, 'CARED_FOR_BY', {}, e) AS r
```

No se escribe nada, ni en el modelo ni en la sesión de grafo, así que la sentencia no necesita ningún derecho de escritura. Las propiedades que da son los valores que lee su rol, con las máscaras aplicadas. Los extremos pueden ser nodos del modelo, nodos de su sesión de grafo u otros nodos virtuales. La página Graph dibuja un elemento virtual como cualquier otro, y su detalle dice que es virtual.

| Nombre | Argumentos | Formas |
| --- | --- | --- |
| `apoc.create.vNode` | `labels`, `props` | Función, y procedimiento que produce `node` |
| `apoc.create.vNodes` | `labels`, una lista de `props` | Procedimiento que produce un `node` por cada mapa |
| `apoc.create.vRelationship` | `from`, `relType`, `props`, `to` | Función, y procedimiento que produce `rel` |
| `apoc.create.virtual.fromNode` | `node`, `propertyNames` | Función: una copia virtual de un nodo con las propiedades que nombre |
| `apoc.path.elements` | `path` | Función: los nodos y las relaciones de la ruta en una sola lista, en orden |

Cada elemento virtual tiene un id propio, un número negativo que no tiene ningún nodo ni relación almacenados. Dos con el mismo tipo, extremos y propiedades son el mismo elemento. En Neo4j cada llamada crea uno nuevo, y `apoc.create.virtual.fromNode` conserva el id del nodo que copia.

Una función con espacio de nombres a la que no está vinculada ninguna función, como `apoc.util.sleep`, se rechaza. Los procedimientos que actúan fuera del modelo figuran en la página de conformidad de Cypher con sus alternativas. Son el resto de `apoc.create.*`, que pone etiquetas y almacena nodos, `apoc.periodic.iterate` y `apoc.load.*`.
