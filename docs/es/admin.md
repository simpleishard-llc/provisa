# Admin API

La Admin API es un endpoint de Strawberry GraphQL en `POST /admin/graphql`. Requiere un rol de superusuario o admin y es independiente del endpoint de GraphQL de datos.

## Autenticación {: #authentication }

Pase sus credenciales en el encabezado `Authorization` usando el proveedor de autenticación estándar de Provisa:

```yaml
Authorization: Bearer <token>
```

El acceso admin se rige por la capacidad `admin` asignada a un rol.

### Tokens de acceso personal {: #personal-access-tokens }

Un token de acceso personal se acepta en cualquier lugar donde se acepte un token bearer, incluido este endpoint. Usted emite y revoca los suyos, porque un token es la credencial propia de quien lo tiene. Por eso vive en su perfil en la UI de administración, junto a salir de una organización y eliminar su cuenta. Un administrador nunca emite un token en nombre de otra persona.

| Ruta | Efecto |
| ------- | -------- |
| `POST /auth/tokens` | Acuña un token para quien llama. Cuerpo: `name`, `scopes` (los roles como los que puede actuar el token, al menos uno) y, opcionalmente, `expires_in_days` (1–366). La respuesta es el único lugar donde el secreto aparece alguna vez |
| `GET /auth/tokens` | Los tokens activos de quien llama en esta organización: prefijo de visualización, nombre, marcas de tiempo del ciclo de vida y el hash que identifica un token para revocarlo. Nunca una credencial utilizable |
| `DELETE /auth/tokens/{token_hash}` | Revoca uno de los tokens de quien llama. 404 cuando no es suyo o ya está revocado |

Los `scopes` de un token son nombres de rol. Cada uno debe ser un rol que usted tenga al emitirlo; un scope que no tiene se rechaza y se registra como evento de seguridad, y no se emite un token sin scopes. El token actúa solo como un scope que usted siga teniendo, en todos los protocolos: nunca alcanza otro de sus roles, y un scope cuyo rol pierde deja de funcionar. La revocación también ocurre de forma implícita. Retirar la pertenencia de un usuario a una organización revoca sus tokens para esa organización. Para la credencial en sí, consulte [Modelo de seguridad](security.md#personal-access-tokens).

## Capacidades {: #capabilities }

### Gestión de Configuración {: #config-management }

Descargue la configuración en ejecución actual:

```http
GET /admin/config
```

Devuelve el `config.yaml` completo como archivo YAML. Suba una nueva configuración:

```http
PUT /admin/config
```

Provisa valida el YAML, recarga los catálogos y regenera los esquemas. El cambio llega a cada worker de un servidor en ejecución [dentro del intervalo de propagación](environments.md#changing-the-model-of-a-running-server). En producción, [despliegue el cambio y reinicie](environments.md#changing-a-production-model).

### Configuración en Tiempo de Ejecución {: #runtime-settings }

Lea y escriba la configuración de la plataforma en tiempo de ejecución sin editar el archivo de configuración:

```http
GET  /admin/settings
PUT  /admin/settings
```

La superficie de configuración abarca la redirección de resultados grandes, el muestreo predeterminado y el límite de filas, el TTL de la caché de respuestas, la convención de nomenclatura, el auto-rastreo de FK de relaciones, el DSN del almacén de materialización, la memoria del motor de federación (`jvm_heap_gb`, `query_max_memory`, `query_max_memory_per_node`, `query_max_total_memory`, `fault_tolerant_execution`, `fault_tolerant_task_memory`, `exchange_spool_dir`) y toda la superficie de ajuste del pipeline de trazas de OpenTelemetry. Los límites de recorrido de GraphQL remoto y la configuración de nivel cálido/caché de lectura también se exponen.

La tarjeta **Servidores de conectores** nombra, para cada conector con un servidor incluido (File Crawler, SharePoint, Salesforce, ServiceNow, Cloud Inventory, Splunk, AskAmerica), una carpeta que contiene un paquete de servidor construido para este host (`connectors.<connector>.bundle_dir`, variable de entorno `PROVISA_PGWIRE_BUNDLE_<CONNECTOR>`). Vacía, el servidor del conector se obtiene desde la versión fijada de `simpleishard-llc/calcite`. Establecida, la carpeta se usa tal como está: su lanzador debe estar en `bin/pgwire-<connector>`, y una carpeta sin él impide que el servidor del conector arranque con un error que nombra la configuración; la versión nunca se obtiene en su lugar. La configuración se lee cada vez que el servidor de un conector arranca.

**Decimales en JSON.** `responses.exact_decimals`, en la tarjeta **Responses** de Admin → Settings, dice cómo se escribe un decimal en una respuesta JSON. Viene desactivado.

| `responses.exact_decimals` | `numeric(10,2)` con 12.5 | Qué hace un cliente |
| --- | --- | --- |
| desactivado | `12.50` | Lo lee como número. Un cliente que lee los números como dobles, como hace JavaScript, lo redondea más allá de unos 15 dígitos. |
| activado | `"12.50"` | Lee los dígitos exactos, y convierte la cadena donde necesita un número. |

Los dígitos son los mismos en ambos casos: los que escribe PostgreSQL, con los ceros de la escala de la columna y sin exponente. `NaN` y los infinitos son cadenas en ambos. La forma se aplica a GraphQL, `/data/sql`, Cypher sobre HTTP, REST, JSON:API y los flujos de eventos, en el nivel superior y dentro de objetos y listas anidados. El esquema GraphQL y los documentos OpenAPI declaran un decimal como `Float` o `number` cuando el ajuste está desactivado, y como `String` o `string` cuando está activado, así que los clientes generados a partir de ellos tienen que volver a generarse después de un cambio.

Estos conservan su propia forma:

- OData y RDF escriben la forma que nombran sus estándares.
- gRPC, Bolt, Arrow Flight y pgwire no responden en JSON y no cambian.
- El JSON que construye su propio SQL (`to_json`, `json_build_object`, `json_agg`) es el de PostgreSQL.
- El resultado de una herramienta MCP escribe un decimal como su doble más cercano mientras el ajuste está desactivado.
- Un nodo o una relación que una consulta Cypher devuelve entero (`RETURN n`) escribe sus propiedades como números en ambos casos. `RETURN n.amount` sigue el ajuste.

Un cambio se aplica a la siguiente petición, y ninguna respuesta guardada en caché con un valor se entrega con el otro. Admin → Settings le pide que lo confirme. Donde nadie inicia sesión (`auth.provider: none`), establézcalo en el archivo de configuración o con `PROVISA_EXACT_DECIMALS`:

```yaml
server:
  responses:
    exact_decimals: true
```

La postura de seguridad, `security.mode` (`standard` | `high`), se aplica al reiniciar:

```http
GET  /admin/security
PUT  /admin/security
```

Las asignaciones de modelos de IA, el registro de modelos de embeddings y vectores y el límite de frecuencia de NL surten efecto en la siguiente petición, sin reiniciar:

```http
GET  /admin/ai-models
PUT  /admin/ai-models
```

**Dirección del hub de Hugging Face.** `embedding.hub_endpoint` nombra el hub de Hugging Face del que se descarga un modelo de embeddings local. Su valor por defecto es `https://huggingface.co`. Detrás de un firewall, póngalo en un espejo dentro de su red. Está en la tarjeta Network and TLS de Admin → Settings, y también puede establecerlo con la variable de entorno `HF_ENDPOINT` o en `embedding.hub_endpoint` del archivo de configuración:

```yaml
embedding:
  hub_endpoint: https://hf-mirror.internal.example.com
```

Un valor guardado en Admin → Settings prevalece sobre `HF_ENDPOINT`, que prevalece sobre el archivo de configuración. El ajuste se lee en cada descarga de modelo, así que un cambio se aplica a la siguiente sin reiniciar. Un modelo ya descargado y cargado no se vuelve a obtener mientras el servidor se ejecuta.

**Un modelo cuya biblioteca falta detiene el arranque.** Toda instalación incluye sentence-transformers, la biblioteca sobre la que se ejecuta un modelo de embeddings `huggingface`. Sin ella, un archivo de configuración que registre un modelo `huggingface` en `vector_models` detiene el arranque, y el error nombra el modelo:

```text
The embedding model sentence-transformers/all-MiniLM-L6-v2 uses the huggingface provider, which needs the vector extra (module sentence_transformers is not installed): pip install 'provisa[vector]'.
```

Instale el extra que nombra, añadiendo `--extra-index-url https://download.pytorch.org/whl/cpu` en Linux, o quite el modelo de `vector_models`. La comprobación se ejecuta esté o no habilitado el modelo.

La pestaña de cifrado de administración obtiene su lista de proveedores en vivo del registro de cifrado; los proveedores no disponibles aparecen, pero no se pueden seleccionar.

`GET`/`HEAD /health` y `GET /setup/status` nunca exigen autenticación. Se saltan el requisito de `Authorization: Bearer` aunque haya un proveedor de autenticación configurado.

### Motor de federación {: #federation-engine }

Lea o cambie qué motor usa el despliegue:

```http
GET  /admin/federation-engine
PUT  /admin/federation-engine
```

`GET` devuelve la clave del motor activo y los campos de configuración que necesita. `PUT` acepta un cuerpo con `engine` (la clave) y cualquier campo específico del motor; la selección se persiste en la configuración de la plataforma y se vincula en el siguiente reinicio del servicio.

### Editor de Relaciones {: #relationship-editor }

Liste las relaciones:

```graphql
query {
  relationships {
    id
    sourceTableId
    targetTableId
    sourceColumn
    targetColumn
    cardinality
    materialize
  }
}
```

Cree una relación. Un id que ya existe se rechaza; una relación se cambia con `updateRelationship`, que toma la misma entrada:

```graphql
mutation {
  createRelationship(input: {
    id: "orders-to-customers"
    sourceTableId: "orders"
    targetTableId: "customers"
    sourceColumn: "customer_id"
    targetColumn: "id"
    cardinality: "many_to_one"
  }) {
    success
  }
}
```

Declare una relación respaldada por una tabla de unión:

```graphql
mutation {
  createRelationship(input: {
    id: "pets-bonded-pair"
    sourceTableId: "pets"
    targetTableId: "pets"
    sourceColumn: "id"
    targetColumn: "id"
    cardinality: "one-to-many"
    viaTable: "pet_companions"
    viaSourceColumn: "pet_id"
    viaTargetColumn: "companion_pet_id"
    viaTypeColumn: "companion_type"
    viaTypeValue: "bonded pair"
    viaLabelSource: "column"
  }) {
    success
  }
}
```

Una tabla asociativa se declara como arista; Provisa nunca la descubre. `viaTable` nombra una tabla registrada. Sus dos columnas clave llevan la arista, y cada columna restante pasa a ser un atributo de la relación, filtrable como cualquier campo. `viaTypeColumn` / `viaTypeValue` dividen una tabla de unión en varios tipos de arista. Por ejemplo, las filas de `pet_companions` cuyo `companion_type` es `bonded pair`, `littermate` o `shares enclosure` dan tres relaciones distintas sobre el mismo par de tablas.

`viaLabelSource` indica de dónde sale el nombre expuesto, y Cypher recibe cada forma en mayúsculas con guiones bajos. `column` usa `viaTypeValue` (`BONDED_PAIR`), `table` usa el nombre propio de la tabla de unión (`PET_COMPANIONS`) y `fixed` usa el `alias` declarado. Una tabla de unión declarada así es una arista. Provisa la quita de las etiquetas de nodo, así que nunca aparece como píldora de nodo en la UI del grafo.

Relacione dos tablas con un resolver de código. Un `@query` de código decide qué filas coinciden (consulte [resolvers de código](code-sources.md#code-resolvers)). Provisa mantiene una vista materializada de las coincidencias, una relación de junction a través de ella (la arista de Cypher) y dos relaciones simples hacia y desde ella (los niveles de GraphQL), que se guardan, cambian y retiran como una sola:

```graphql
mutation {
  createCodeResolver(input: {
    id: "store_regions"
    resolver: "stores_in_regions"
    sourceTable: "stores"
    sourceColumn: "id"
    sourceMatch: "store_id"
    targetTable: "regions"
    targetColumn: "id"
    targetMatch: "region_id"
  }) {
    success
    message
  }
}
```

`updateCodeResolver` recibe la misma entrada y cambia el conjunto. `retireCodeResolver(id: "store_regions")` retira la vista y sus tres relaciones. `codeResolvers` lista los conjuntos en servicio. Cada relación de un conjunto lleva su id en `codeResolver`, y `updateRelationship`, `deleteRelationship`, `updateTable`, `deleteTable` y `setTableDraft` rechazan un objeto de un conjunto, nombrándolo.

### Descubrimiento de relaciones {: #relationship-discovery }

El diálogo de descubrimiento de la página Relaciones encuentra candidatos estructurales de join a partir de los nombres de columna de sus tablas y de las declaraciones de claves foráneas, y luego los clasifica por la solidez de la evidencia. Ejecútelo sobre un dominio, una tabla o todo el patrimonio.

Una ejecución recorre cada par de columnas que encuentra dentro de los dominios seleccionados. Cada par se responde y se puntúa. Los únicos pares que se dejan fuera son los que ya están registrados como relación y los que una ejecución anterior marcó para no recomendarlos de nuevo. Ninguna otra regla descarta un par de los resultados.

Cada fila muestra cuatro números. Key match es el solapamiento de valores de clave: la proporción de los valores distintos de una columna que se encuentran en la otra. Esta medida se ejecuta como una consulta gobernada por par a través del pipeline de acceso de Provisa. Se aplican las reglas de filas, las máscaras y la ocultación de su rol. Solo se omite para estas consultas candidatas la comprobación de que un join sigue una relación aprobada, ya que el par candidato aún no tiene relación. Un par cuyas tablas su rol no puede leer queda sin puntuar y dice por qué; no detiene el resto de la ejecución.

Confidence es la valoración propia del modelo, vacía cuando el modelo no nombró el par. Jev es la nueva puntuación de Jev, vacía cuando no hay configurada ninguna clave de Jev. Score es la media geométrica de los números que tiene un par, así que un no rotundo del modelo o de Jev rebaja un key match fuerte. Solo Score ordena la lista y decide qué filas empiezan marcadas para aceptar. Dos tipos de fila nunca empiezan marcadas: una puntuada solo por su key match, y una probable coincidencia fortuita, en la que ambas columnas son los ids enteros de sus propias tablas (`id` o `<table>_id`), cada valor leído es distinto y el modelo no nombró el par. Dos tablas cuyos ids cuentan ambos desde 1 se solapan así sin que haya ninguna relación entre ellas.

El resultado es una lista estándar. Por defecto muestra los pares con un Score del 10 % o más, y cada columna tiene su propio filtro, desde el score y la cardinalidad hasta los nombres de las columnas coincidentes. Cambie el umbral de Score o cualquier otro filtro para afinar la vista. Cada fila muestra lo que encontró la evidencia; un steward acepta un candidato para registrarlo como relación, o lo rechaza para mantenerlo fuera de futuras ejecuciones.

**Alcance.** El descubrimiento trabaja dentro de los dominios seleccionados en ese momento en el filtro de dominio. Lo que comprueba y lo que propone se limita a esos dominios.

**API.** Inicie una ejecución:

```bash
curl -X POST http://localhost:8001/admin/discover/relationships \
  -H "Content-Type: application/json" \
  -d '{"scope": "domain", "domain_id": "sales", "kinds": ["foreign_keys", "semantics"]}'
```

Acepte un candidato:

```bash
curl -X POST http://localhost:8001/admin/discover/candidates/{id}/accept \
  -H "Content-Type: application/json" \
  -d '{"name": "orders_to_customers"}'
```

### Introspección de Esquemas {: #schema-introspection }

Explore las tablas publicadas en todos los orígenes:

```graphql
query {
  tables {
    id
    sourceId
    columns {
      columnName
      unmaskedTo
    }
    writeGrants {
      role
      operation
      columns
      rows
      check
      presets { column source name value }
    }
  }
}
```

### Verificación de dependencias de columnas {: #column-dependency-check }

Antes de guardar una edición de tabla que renombra el alias SQL de una columna o elimina una
columna, pregunte qué más la referencia:

```graphql
query {
  columnDependents(tableId: "42", renamed: ["order_total"], removed: ["legacy_code"]) {
    columnName
    dependents { kind name detail breaksOn }
  }
}
```

Renombrar un alias rompe todo artefacto escrito contra el nombre expuesto: vistas, MVs, expresiones de métricas, predicados RLS y contratos de DQ. Quitar una columna rompe también esos, más los artefactos que guardan el `column_name` físico, que son relaciones, vínculos del glosario y asignaciones de etiquetas. `breaksOn` dice cuál. La página de tablas ejecuta esta comprobación al guardar y muestra el resultado como un diálogo de aviso. [Linaje](lineage.md) explica qué cubre la consulta y qué no.

### Gestión de Vistas {: #view-management }

Registre una vista materializada:

```graphql
mutation {
  registerTable(input: {
    viewSql: "SELECT o.id, o.amount, c.name FROM orders o JOIN customers c ON o.customer_id = c.id"
    mvRefreshInterval: 300
    materialize: true
  }) {
    success
  }
}
```

Active una actualización manual:

```graphql
mutation {
  refreshMv(mvId: "orders-with-customers") {
    success
  }
}
```

### Registro de Orígenes de Grafo {: #graph-source-registration }

Registre un origen Neo4j o SPARQL y sus tablas con la API GraphQL de administración, como hacen los formularios Sources y Register Table. Cada tabla lleva la consulta que produce sus filas.

**Neo4j:**

```graphql
# 1. Register the Neo4j source
mutation {
  createSource(input: {
    id: "graph"
    type: "neo4j"
    host: "neo4j"
    port: 7473
    database: "neo4j"
    username: "reader"
    password: "${secret:graph_password}"
    federationHintsJson: "{\"use_https\": \"true\"}"
    cacheTtl: 300
  }) {
    success
    message
  }
}
```

`use_https` es la casilla HTTPS del formulario. Si se omite, las peticiones y las credenciales que llevan van por http sin cifrar. Un origen declarado en la configuración lo toma en `federation_hints`, o una dirección `https://` como su `base_url`, pero no ambos.

```graphql
# 2. Preview a Cypher query (validates scalar projections)
query {
  neo4jPreview(
    sourceId: "graph"
    cypher: "MATCH (p:Person) RETURN p.name AS name, p.age AS age"
  ) {
    rows
    columns { name dataType }
    error
  }
}
```

```graphql
# 3. Register a table
mutation {
  registerTable(input: {
    sourceId: "graph"
    domainId: "people"
    schemaName: "neo4j"
    tableName: "people"
    queryTemplate: "MATCH (p:Person) RETURN p.name AS name, p.age AS age"
    cacheTtl: 300
    columns: [
      { name: "name", dataType: "text", visibleTo: ["analyst"] }
      { name: "age", dataType: "integer", visibleTo: ["analyst"] }
    ]
  }) {
    success
    message
  }
}
```

**SPARQL:** las mismas llamadas con `type: "sparql"`, la URL del endpoint como `host`, y una consulta `SELECT` como `queryTemplate` de la tabla. Su vista previa es `sparqlPreview(sourceId, query)`.

Un `updateSource` que cambia la dirección o las credenciales mueve todas las tablas ya registradas en el origen. Ninguna se registra de nuevo.

Una vez registradas, las tablas aparecen en el esquema de GraphQL y son consultables como cualquier otro origen.

### Importación de Hasura / DDN {: #hasura-ddn-import }

Convierta un proyecto existente de Hasura v2 o de Hasura DDN en configuración de Provisa desde la interfaz de administración (Admin → Migraciones) o la API, sin que nada aterrice hasta que usted lo apruebe.

```http
POST /admin/import/hasura/preview
POST /admin/import/hasura/apply
```

**La vista previa** convierte el archivo cargado y devuelve el `config_yaml` propuesto, una lista de advertencias y un resumen de lo encontrado (recuentos de orígenes, dominios, tablas, columnas, roles, relaciones y RLS). No se escribe nada en la base de datos del inquilino. Cuerpo de la solicitud:

```json
{
  "filename": "my-hasura-project.zip",
  "content_b64": "<base64-encoded archive>",
  "flavor": "auto",
  "domain_map": {"public": "sales"},
  "source_overrides": {}
}
```

`flavor` es `"auto"` (detectado a partir de la estructura del archivo), `"hasura_v2"` o `"ddn"`.

**La aplicación** carga el YAML que revisó, y editó si quiso, en la organización que actúa. Usa la misma vía de recarga en caliente que `PUT /admin/config`. Cuerpo de la petición: `{"config_yaml": "<yaml string>"}`.

La vista previa nunca almacena en caché el YAML convertido en el servidor; la aplicación toma el YAML que usted proporciona, así que lo que se aplica es exactamente lo que se revisó.

### Intercambio con Apache Ossie {: #apache-ossie-interchange }

Provisa interopera con Apache Ossie (en incubación) como frontera de importación y exportación.

```http
GET  /admin/ossie
POST /admin/ossie/import
```

**La exportación** (`GET /admin/ossie`) construye el documento YAML de Ossie a partir del modelo gobernado vivo en cada petición. No se guarda nada en caché, así que el documento nunca está desfasado. La respuesta es `text/yaml` con una cabecera `Content-Disposition: attachment`. El documento es un modelo con `version`, `name`, `datasets`, `relationships` y `metrics` en su raíz. Las tablas pasan a ser objetos `dataset`, las columnas objetos `field`, y las relaciones se corresponden con objetos `relationship` de Ossie. Un modelo sin tablas se rechaza con un `422`.

**La importación** (`POST /admin/ossie/import`) acepta un documento de Ossie en YAML o JSON y detecta el formato por sí sola. Analiza el documento y devuelve como objeto JSON los registros propuestos de tablas, relaciones y métricas. No se registra nada. Solo lee la forma plana del documento, y un documento que envuelve su modelo en `semantic_model` se rechaza. En la UI de administración, la pantalla de revisión le permite aceptar o recortar propuestas antes de que cambie nada.

### Almacenamiento de objetos {: #object-storage }

Un administrador de la organización lee la huella de almacenamiento de la organización:

```http
GET  /admin/org-storage
```

`GET` informa de cuánta asignación de almacenamiento de la plataforma usa la organización.

Un administrador de la plataforma asigna el almacén propio de una organización:

```http
GET  /admin/platform/orgs/{org_id}/storage
PUT  /admin/platform/orgs/{org_id}/storage
```

`PUT` registra el DSN de almacenamiento propio de la organización (cifrado en reposo). `GET` nunca lo devuelve. Una vez establecido, las materializaciones de la organización aterrizan en su propio bucket y dejan de contar contra la asignación de la plataforma. Enviar `storage_url: null` lo borra y devuelve la organización al almacén de la plataforma.

### Cifrado de la organización {: #org-encryption }

Establezca o rote la clave de cifrado en reposo de la organización:

```http
GET  /admin/org-encryption
PUT  /admin/org-encryption
```

`GET` devuelve la huella, el id y la procedencia de la clave, y nunca material de clave. `PUT` fija o rota la clave. Indique `key_b64` (32 bytes en bruto, codificados en base64) para traer su propia clave, u omítalo y Provisa genera una. No hay borrado, porque retirar la última clave dejaría ilegible cada carga que envolvió.

## GraphiQL

La Admin API incluye GraphiQL en `GET /admin/graphql` en el navegador. Úselo para recorrer el esquema admin completo y probar llamadas.

## Panel de administración {: #admin-dashboard }

La primera página de Admin le dice si hay algo que arreglar y cómo se está usando el sistema. El selector de la parte superior fija el período en las últimas 24 horas, 7 días o 30 días.

**Needs attention** aparece solo cuando hay algo sobre lo que actuar. Avisa de que el almacén de auditoría no está aceptando registros, de que faltan registros o siguen a la espera de anotarse, o de que el despliegue tiene un único administrador de la plataforma. Cada aviso tiene un botón que abre la página donde se arregla.

**System health** tiene un mosaico para el motor de federación, la base de datos de metadatos, la caché, el bucle que refresca las vistas materializadas y los protocolos. Si un protocolo se ha detenido, su mosaico lo nombra. Un mosaico enlaza con sus detalles, y la tabla completa está debajo.

**Model** cuenta sus orígenes, dominios, tablas, vistas, relaciones, roles y reglas de seguridad de fila.

**Use** compara el período con el anterior:

| Tarjeta | Qué muestra |
| --- | --- |
| Consultas | Cuántas sentencias se ejecutaron, con una barra por hora |
| Tasa de aciertos de caché | La proporción de lecturas cacheables que respondió la caché, y la consulta que más veces falló en ella |
| Tiempo de consulta del percentil 95 | El tiempo dentro del cual terminó el 95 % de las sentencias, y el origen más lento |

Estas cifras proceden del registro de auditoría de consultas. Mientras ese registro está desactivado no hay nada que contar, y las tarjetas lo dicen. Leerlas necesita el derecho `observability`, y los programas pueden obtenerlas de `GET /admin/dashboard/usage?period=7d`.

## Vistas de gestión del dominio ops {: #ops-domain-management-views }

Cada instalación siembra ocho vistas SQL en el dominio integrado `ops`. Exponen el registro de auditoría de consultas como tablas gobernadas. Usted las consulta por SQL (pgwire), GraphQL y Cypher, con las mismas reglas de acceso al dominio, RLS y enmascaramiento que cualquier tabla de negocio.

`org_admin` queda designado como responsable del dominio ops en el momento de la siembra, de modo que el dominio nunca aparece como una laguna de gobernanza en `stale_metadata`.

| Vista | A qué responde |
| --- | --- |
| `usage_ranking` | Número de consultas y usuarios distintos por tabla registrada; las tablas sin ningún acceso emergen como candidatas a desaprobación |
| `deprecated_usage` | Cada acceso a una tabla o columna con la etiqueta `deprecated`, lo que muestra los consumidores activos que impiden una retirada segura |
| `pii_access` | Cada acceso a una tabla o columna con la etiqueta `pii`: quién consultó, bajo qué rol y por qué superficie |
| `policy_denials` | Todos los intentos de acceso que la gobernanza rechazó (HTTP 401/403) |
| `surface_mix` | Número diario de consultas y usuarios distintos por superficie de protocolo (SQL, GraphQL, Cypher, gRPC, etc.) |
| `query_health` | Número diario de errores y latencia media/máxima por superficie |
| `stale_metadata` | Tablas y columnas sin descripción; dominios sin responsable |
| `join_hotspots` | Pares de tablas consultadas juntas con más frecuencia, como candidatas a materialización o caché |

La granularidad llega hasta la tabla. El registro de auditoría guarda `table_ids`, y no las columnas concretas que leyó una consulta. El texto de las consultas está cifrado y queda fuera de todas estas vistas; solo la vía autorizada de descifrado de administración puede leerlo.

Un rol necesita acceso al dominio `ops` para que estas vistas sean visibles. Concédalo igual que concede el acceso a cualquier otro dominio.

```sql
-- Which tables have never been queried?
SELECT table_name, domain_id
FROM ops.usage_ranking
WHERE query_count = 0;

-- Who accessed PII-tagged data in the last 7 days?
SELECT user_id, role_id, source, pii_column, logged_at
FROM ops.pii_access
WHERE logged_at >= CURRENT_DATE - INTERVAL '7 days'
ORDER BY logged_at DESC;

-- Where does traffic originate by protocol?
SELECT source, day, query_count, distinct_users
FROM ops.surface_mix
ORDER BY day DESC, query_count DESC;
```

Como las vistas son tablas gobernadas, puede escribir las mismas consultas en GraphQL o Cypher.

## Visor de informes {: #reports-viewer }

El visor de informes está en `/admin/reports`. Los roles sin la capacidad `observability` no pueden llegar a él.

El panel izquierdo lista cada tabla registrada del dominio `ops`, ordenada por alias. Las ocho vistas de gestión sembradas aparecen ahí automáticamente. Haga clic en cualquier informe para cargarlo en el visor de datos gobernado de la derecha.

**Añadir un informe propio.** El botón "Add report" abre un diálogo donde indica un nombre, una descripción opcional y una sentencia SELECT. Al guardar, la vista se registra como tabla derivada gobernada en el dominio `ops`. Queda catalogada, con control de acceso y consultable desde cualquier superficie, junto a las vistas sembradas.

**Eliminar.** El icono de papelera solo aparece en los informes propios. Las vistas de gestión sembradas no se pueden eliminar desde esta interfaz.

### Para qué sirven las etiquetas {: #what-tags-are-for }

Una etiqueta es una marca con nombre que se aplica a un objeto del modelo: un origen, dominio, tabla, columna, relación, comando, columna de salida de comando, producto de datos, término de glosario, regla de filas, rol, métrica o agente, o a un documento de la biblioteca o una de sus secciones. Registra qué obligación lleva el objeto, quién es responsable de ella y en qué estado está. Cada asignación puede incluir un motivo, una sección de política citada, una caducidad y un parámetro.

**Flujos de trabajo ad hoc.** Una etiqueta de flujo de trabajo es un conjunto ordenado de pasos, cada uno con un responsable. Asignar la etiqueta a un objeto lo coloca en el primer paso. El responsable lo completa y el objeto pasa al siguiente. Los pasos registran quién actuó, cuándo y una nota, de modo que el historial es la pista de auditoría del flujo. Ejemplo: un flujo `pending-steward-review` con dos pasos, `open` y luego `reviewed`. Aplíquelo a toda tabla que carezca de propietario de dominio. El informe de etiquetas muestra cada tabla en su paso actual y señala las vencidas.

**Trazabilidad de políticas.** La definición de una etiqueta puede citar la sección del documento de la biblioteca que justifica su existencia, y cada asignación puede citar por qué esa etiqueta corresponde a un objeto concreto. Cuando el texto de la sección citada cambia después de hacer la cita, la cita se marca para revisión. Ejemplo: una etiqueta de gobierno `customer-data` cuya definición cita la sección 2.1 de su política de clasificación de datos. Asígnela a `customers.email`. Cuando se revisa la sección 2.1, `meta.tag_citations` marca esa cita como `drifted`, y `meta.policy_coverage` lista cada columna y tabla que cae bajo esa cláusula de la política.

**Estado de desarrollo.** Las etiquetas son datos consultables. Una etiqueta de ciclo de vida `needs-docs` en una columna cuyo término de glosario falta aparece en `tags_report` junto a todas las demás asignaciones de etiquetas. Consúltela en SQL, pregunte a Polly, o llegue a ella desde una tabla en el explorador de Cypher.

**Encontrar tablas por etiqueta.** En las páginas Tables y Views, escriba `tag:NAME` en el cuadro de filtro para listar las tablas que llevan una etiqueta: `tag:fact`, `tag:entity_links`, `tag:pii`. Encuentra las etiquetas que Provisa deriva y las que asignan las personas, en la tabla o en cualquiera de sus columnas. Ponga `-` delante para dejar fuera esas tablas, y `or` entre dos elementos para aceptar cualquiera de ellos. El menú de etiquetas junto al cuadro escribe este texto por usted. Elija una etiqueta para añadirla y elíjala de nuevo para quitarla. **Not generated** añade `-tag:entity_links -tag:library`, que deja fuera las vistas que genera Provisa.

### Informe de etiquetas {: #tags-report }

Use `tags_report` para vigilar el progreso de los flujos de trabajo, seguir el estado de desarrollo y encontrar objetos a los que faltan etiquetas requeridas o cuyas citas han derivado.

`tags_report` tiene una fila por cada etiqueta de cada objeto. También tiene una fila por cada etiqueta requerida que falta en un objeto de un tipo al que se aplica la etiqueta. Polly y los clientes MCP leen las mismas filas de la tabla meta `meta.tag_instances`. El informe cubre las etiquetas que alguien asignó, las que una columna hereda de su término de glosario, las que Provisa deriva del estado registrado de un objeto, y las secciones de la biblioteca que cita cada una. Las atestaciones, las puertas y las personas detrás de cada etiqueta no están en él, y muestra solo el estado actual.

Cada fila lleva el tipo, el id, el dominio y el propietario del objeto. Su nombre viene de la tabla de nombres de la última compilación del modelo, y está vacío para los tipos que esa tabla no nombra, como los roles. La fila también lleva la definición de la etiqueta, si la etiqueta es requerida y si sus asignaciones deben citar una sección de la biblioteca. Una fila asignada añade el parámetro, el motivo, la caducidad, el propósito, la fecha de revisión, y quién la asignó y cuándo.

La columna `via` dice cómo llegó la etiqueta al objeto. `assigned` significa que alguien la puso. `inherited` significa que la lleva el término de glosario de la columna. `derived` significa que Provisa la calcula a partir del estado registrado del objeto, como hace con `fact`. `missing` marca una etiqueta requerida que le falta al objeto.

Provisa calcula las columnas de citas y el estado cada vez que lee el informe y no guarda ninguna. `citations_broken` cuenta las secciones citadas que ya no existen. `citations_drifted` cuenta las secciones cuyo texto cambió después de citarlas. `citation_missing` es verdadero cuando la etiqueta exige una cita y la asignación no tiene ninguna. `expired` es verdadero una vez pasada la fecha de caducidad. Una fila con cualquiera de ellos, una fila `missing`, o cuya definición de etiqueta cita una sección que cambió, tiene el estado `needs attention`, y `status_reason` indica por qué. Toda otra fila es `clean`.

Ve una fila exactamente cuando la administración de etiquetas le mostraría esa asignación. Una etiqueta en una tabla, columna, relación, comando, producto de datos o regla de filas necesita todos los dominios que toca el objeto. Una etiqueta en un dominio necesita ese dominio. Una etiqueta en un origen necesita uno de los dominios permitidos del origen, si nombra alguno. Una etiqueta en un término de glosario o en un documento de la biblioteca se lee como se lee el término o el documento. Una etiqueta en una regla de filas necesita además el derecho `access_config`. Una etiqueta en un rol necesita `user_management`, salvo que el rol sea el suyo. Una etiqueta en una métrica necesita que la lista de roles de la métrica nombre su rol.

Agrupe por `base_tag_id` para ver la calidad de cada etiqueta, o por `domain_id` u `object_key` para ver qué necesita atención allí.

### Lectores de un documento de la biblioteca {: #readers-of-a-library-document }

Los lectores de un documento son los dominios en los que se lee. Los roles que leen uno de esos dominios leen el documento y se apoyan en él. Toda la organización va sola en la lista.

En la página de detalle del documento, el selector de lectores ofrece solo los dominios en los que tiene el derecho de registrar tablas. Cambie el conjunto allí y guarde, y la edición se aplica de inmediato.

¿Necesita un dominio fuera de ese conjunto? Elija **Request a change of readers** y escoja el conjunto completo que debería tener el documento. La solicitud va a los administradores de la organización y aparece en la página Requests. Cuando un administrador la aprueba, el nuevo conjunto se aplica al mismo documento, que conserva su id.

### Etiquetas, secciones de la biblioteca y objetos {: #tags-library-sections-and-objects }

Consulte estas cuatro vistas para rastrear qué secciones de política gobiernan qué objetos, y para encontrar qué citas necesitan atención después de revisar un documento.

Cuatro tablas meta conectan la biblioteca de referencia con el modelo. Las consulta por SQL, GraphQL o Cypher como cualquier otra tabla meta, y Polly y los clientes MCP las leen del mismo modo.

`meta.library_documents` tiene una fila por documento de la biblioteca: su título, origen, estado y los dominios en los que se lee.

`meta.tag_citations` tiene una fila por cita de un documento o sección de la biblioteca. `citer` es `definition` cuando la definición de una etiqueta cita el lugar, y `assignment` cuando la asignación de la etiqueta a un objeto lo cita. La fila de una asignación nombra el objeto como lo hace `tag_instances`. `state` es `current`, `drifted` cuando el texto de la sección cambió después de citarla, o `broken` cuando la sección o el documento ya no existen. `needs_review` es verdadero para cualquier estado distinto de `current`.

`meta.section_tags` tiene una fila por etiqueta en un documento o en una sección de uno. `section_heading` y `section_page` están vacíos cuando la etiqueta está en el documento entero. La fila lleva el motivo, la caducidad, el propósito y la fecha de revisión de la asignación.

`meta.policy_coverage` tiene una fila por camino de un documento o sección a un objeto. La columna `link` dice cómo discurre el camino:

| `link` | El camino |
|---|---|
| `shared tag` | La sección lleva una etiqueta que el objeto también lleva. |
| `tag cites it` | La definición de una etiqueta que lleva el objeto cita la sección. |
| `assignment cites it` | La asignación de la etiqueta al objeto cita la sección. |

Cada fila de cobertura nombra el objeto por tipo, clave, id, nombre, dominio y tabla, como lo hace `tag_instances`, con `via` diciendo cómo llegó la etiqueta al objeto. El camino de una cita también lleva el estado de la cita en `citation_state`.

Ve un documento, y cualquier fila sobre él, solo donde lee ese documento. Una fila que nombra un objeto necesita además que lea la etiqueta en ese objeto, según la regla que usa el informe de etiquetas. Una cita de la definición de una etiqueta necesita solo el documento.

Para encontrar las columnas relevantes para el documento 12:

```sql
SELECT DISTINCT object_name, column_key, link, section_heading
FROM meta.policy_coverage
WHERE document_id = 12 AND object_kind = 'column'
ORDER BY object_name, column_key;
```

Para encontrar las etiquetas cuya definición cita una sección que cambió:

```sql
SELECT tag_id, document_title, section_heading, section_page, state
FROM meta.tag_citations
WHERE citer = 'definition' AND state <> 'current';
```

En GraphQL y Cypher, un documento llega a sus filas de cobertura, a las etiquetas de sus secciones y a sus citas, y cada una de ellas llega de vuelta al documento. Una fila de cobertura y una cita también llegan a su fila de `tag_instances`, a su etiqueta, y a la tabla y columna registradas que el objeto es o a las que pertenece. Así puede recorrer de un documento a su cobertura y de ahí a cada columna. Una sección etiquetada llega a los objetos cubiertos desde ella. Una tabla, una columna y una instancia de etiqueta llegan a los caminos que las cubren.

El mismo recorrido en SQL:

```sql
SELECT DISTINCT c.column_key, p.link
FROM meta.library_documents d
JOIN meta.policy_coverage p ON p.document_id = d.id
JOIN meta.table_columns c ON c.column_key = p.column_key
WHERE d.title = 'Privacy policy';
```

## Vista previa de tabla {: #table-preview }

Despliegue cualquier fila de tabla en la página Tablas. La sección **Identity** muestra un enlace por cada superficie de consulta en la que la tabla está expuesta, con los iconos que se ven en la sección Access de un producto de datos y en el panel de detalle de la relación. Cada enlace abre el editor Explore de esa superficie con una consulta lista para ejecutar sobre la tabla, con un límite de filas, usando los nombres que ve el rol. Una superficie en la que la tabla no está expuesta no muestra ningún enlace.

El botón **Vista previa** abre un modal al 90 % de ancho con los datos gobernados en vivo de la tabla.

Las tablas respaldadas por APIs con parámetros de ruta obligatorios bloquean la vista previa hasta que se suministran esos valores. Un formulario en línea recoge cada parámetro obligatorio antes de que se ejecute la primera consulta; los parámetros de consulta opcionales aparecen en el mismo formulario.

## Visor de datos gobernado {: #governed-data-viewer }

El mismo componente de visor impulsa el modal de vista previa y el visor de informes. Su comportamiento es idéntico en ambos contextos.

**Paginación en el servidor.** Cada página es su propio `SELECT *` gobernado con `LIMIT 101 OFFSET n`. Aparecen 100 filas por página; la número 101 indica si hay más. El conjunto de datos completo nunca se carga en el navegador.

**Filtros y ordenaciones empujados a la fuente.** Cada cabecera de columna tiene un campo de filtro. Un término de filtro se convierte en un predicado `WHERE LOWER(CAST(col AS VARCHAR)) LIKE LOWER('%term%')`, y un clic de ordenación produce una cláusula `ORDER BY`. Ambos se ejecutan en la base de datos. Un filtro sobre una tabla de mil millones de filas recorre la fuente, y su alcance nunca se limita a la página de 100 filas que tiene delante.

**Agrupación de varios niveles.** El icono de capas de cualquier cabecera de columna incorpora esa columna a la agrupación. Las columnas de agrupación encabezan el `ORDER BY`, de modo que los miembros de un grupo caen en la misma página que su cabecera al cruzar los límites de página. Las columnas de clave primaria se añaden al final como desempate estable. Las filas de cabecera de grupo se pueden contraer; contraerlas oculta los miembros sin lanzar una nueva consulta.

**Preferencias persistentes.** Los ajustes de filtro, orden y agrupación se guardan en `localStorage` bajo `provisa.grid.table:<domain>.<table>` y se restauran en la siguiente visita.

**Exportación.** Descargue la página actual como CSV o cópiela al portapapeles como texto separado por tabuladores. La exportación abarca solo la página visible.
