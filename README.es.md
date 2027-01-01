# Provisa

**Conecte Postgres, Snowflake y Salesforce. Consulte con SQL, GraphQL o su agente de IA. En 5 minutos.**

Gobernado desde la primera consulta.

---

Provisa es un data fabric neutral respecto a proveedores y nativo de IA, creado para cargas de trabajo mixtas (operativas y analíticas, lecturas y escrituras). Por debajo hay un plano de control de datos: un compilador y un entorno de ejecución que convierten los componentes que ya tiene en ese data fabric, on-premise, en la nube o abarcando ambos bajo un único modelo. Usted declara un pequeño conjunto de primitivas semánticas y toda la API gobernada se sigue de ellas.

Está construido como se construye un sistema operativo. Los controladores de fuentes, de motores y de secretos se enchufan y se cambian sin reinstalar, los enlaces de comandos responden a las llamadas de otras herramientas y los clientes se conectan por protocolos estándar.

Las primitivas son [fuentes](docs/sources.md), [tablas](docs/configuration.md#tables), [relaciones](docs/configuration.md#relationships), [términos](docs/ontology.md), [roles](docs/access-model.md), [capacidades](docs/access-model.md#capabilities), [concesiones](docs/access-model.md#grants), [alcance](docs/access-model.md#scope), [productos](docs/data-products.md) y contratos.

Todo lenguaje se compila a una única IR. La gobernanza se aplica ahí y se empuja hacia abajo, hasta la consulta nativa que ejecuta su motor.

Provisa compila cada petición y se la entrega a su motor. Los resultados vuelven en flujo. Escala horizontal y verticalmente para sostener sus cargas de trabajo, y el cómputo pesado se delega en su motor.

De un único modelo se siguen cuatro cosas:

- **Consultas entre fuentes.** Cualquier base de datos SQL, API o almacén de archivos puede ser una fuente, incluidos Salesforce, ServiceNow y Stripe. Los sistemas SaaS con los que funciona su negocio se leen como tablas junto a sus bases de datos, en su sitio, sin una canalización previa hacia un almacén. La federación se declara en el modelo; la ejecuta el motor que usted elija.
- **Métricas.** Una métrica es un agregado con nombre y gobernado. Se define una vez, y cada herramienta y lenguaje que la pide recibe la misma definición.
- **Ontología.** El glosario de negocio es un grafo de conceptos, sus definiciones y cómo se relacionan. Provisa lo asigna a las tablas y columnas que contienen los valores. Un concepto sigue siendo un borrador hasta que llega a los datos. El glosario dice qué es un concepto; una métrica dice cómo se calcula un número.
- **Gobernanza.** Seis capas de comprobaciones se compilan en cada plan de consulta, en cada lenguaje y por cada protocolo. Cada petición se registra igual: quién consultó qué, con qué rol, bajo qué política. Las trazas, métricas y registros están registrados como tablas consultables junto a sus datos de negocio.

Puede usarlo de dos maneras, y se combinan:

- **Para modernizar.** Modele su conjunto de datos, deje que Provisa genere el SQL nativo de cada fuente y luego tome ese SQL y adóptelo en el sistema de destino. Provisa es el puente para la transición, y puede prescindir de él después.
- **Para gobernar de forma permanente.** Manténgalo como el camino que sigue cada consulta, para que definición, aplicación y auditoría sigan juntas mientras exista el conjunto de datos.

## Probar una demo {: #try-a-demo }

Lo más rápido es una demo en vivo en el navegador, sin instalar nada: [provisa.dev/demos](https://provisa.dev/demos). Cada una abre un sandbox privado con una visita guiada.

Desde una copia de este repositorio puede ejecutar cualquier demo en su propia máquina:

```bash
./start-ui-install.sh --list-demos     # the demos you can run, and which are published
./start-ui-install.sh --demo weblogs   # start one, with its tour
```

Una demo publicada se descarga como un paquete listo; las demás se ejecutan desde `demo/named/<name>/`. Ejecutar desde una copia del repositorio requiere Rust (`cargo`): antes de que arranque la API, el script de inicio compila `provisa._encoders`, los codificadores Rust que usan pgwire, gRPC y JSON, con `rust/build-local.sh` cuando falta `provisa/_encoders.so` o es más antiguo que sus fuentes en `rust/`, y se detiene si falta `cargo` o la compilación falla. Consulte [docs/sales-engineer-demos.md](docs/sales-engineer-demos.md) para ver todas las opciones.

## El modelo {: #the-model }

Cuatro ideas sostienen todo el diseño. Cada fuente se reduce a tablas. Cada consulta se reduce a una forma similar a SQL. La alcanzabilidad decide qué se consulta en vivo y qué se copia primero. Y una estrategia de frescura mantiene cada copia, y cada conjunto de datos derivado, tan actual como haga falta.

Empecemos por las fuentes. Cada una se expresa como un conjunto de tablas bidimensionales sobre un único sistema de tipos compartido, y ese es el único contrato que una fuente debe cumplir para entrar en el conjunto. Una tabla de MySQL o PostgreSQL ya lo es. El resultado de una consulta GraphQL lo es en cuanto se aplana. Los almacenes de tripletas SPARQL y Neo4j no se parecen en nada a una tabla, pero usted aporta una consulta con resultado tabular y la consulta se convierte en el adaptador. Sea cual sea la fuente, el conjunto ve filas, columnas y tipos. Incorporar un tipo nuevo de fuente es cumplir ese único contrato, a veces con algo de ayuda humana. Nadie escribe una integración a medida.

Las consultas reciben el mismo trato. SQL, con todos sus dialectos, es el lenguaje del análisis sobre tablas, y eso hace de una forma similar a SQL el destino común natural. Así que cada petición, llegue en el lenguaje que llegue, se reduce primero a esa forma. SQL y GraphQL se reducen con facilidad. Los caminos y la semántica de grafos de Cypher cuestan trabajo de verdad, pero llegan. Como todo pasa por una forma antes de que ocurra nada más, la gobernanza se aplica en un solo sitio, sea cual sea el lenguaje de la petición.

Con fuentes tabulares y una sola forma de consulta, el modelo cubre tanto la consulta en vivo como el almacenamiento, que es lo que hace un motor de consultas en vivo como Trino más la materialización en la que esos motores se apoyan. La **alcanzabilidad** une ambas cosas. Para cualquier fuente, ¿puede el motor consultarla donde está, o hay que copiar antes sus datos a un lugar consultable? La respuesta divide el patrimonio entre lo que se lee en vivo y lo que se copia.

La mayoría de las bases de datos ya tienen algún tipo de enlace en vivo: `ATTACH` de DuckDB, `postgres_fdw` de PostgreSQL, los enlaces externos de Databricks. Así que la mayoría puede actuar como motor de federación hasta cierto punto. Ninguna lo cubre todo. Cada una llega a un conjunto concreto de fuentes y copia el resto, y ninguna dice con claridad qué es cada cosa. El modelo hace explícita la alcanzabilidad, como un conjunto definido de métodos por fuente que dicen qué alcanza el motor en vivo y, por descarte, qué hay que copiar.

Queda la frescura. Para cada fuente que el motor no alcanza, ¿qué tan actual debe ser su copia? En la práctica hay pocas respuestas: a demanda, según una programación, ante una señal de cambio (CDC, una marca de agua, una instantánea) o fijada. Elegir una por fuente es toda la política de frescura.

Los conjuntos de datos derivados encajan en la misma forma: tablas derivadas, agregados, la salida de una transformación. Se escriben en la misma forma, así que el linaje viene de serie. El camino desde cada sistema de origen hasta una salida final es la definición que la produjo, legible de principio a fin. Construirlos plantea la pregunta de frescura un paso más allá: ¿se actualiza el conjunto según una programación, solo cuando se cumplen sus condiciones previas, de forma continua o como una instantánea histórica fijada? Las opciones son el mismo pequeño conjunto que para la copia de una fuente, así que la política de construcción de un conjunto derivado usa el mismo vocabulario.

Los modelos dimensionales se derivan directamente. Los hechos y dimensiones de un esquema en estrella son conjuntos de datos derivados como cualquier otro. Una dimensión es una proyección conformada y deduplicada, y una tabla de hechos es una unión y agregación reducida a un grano, cada una con su propia política de construcción y frescura. Las dimensiones de cambio lento no necesitan nada especial, ya que una instantánea fijada es historia de Tipo 2 y una reconstrucción programada es de Tipo 1. Como el esquema se define en el modelo y no está atado a las tablas de un almacén, los mismos hechos y dimensiones pueden construirse en Oracle, en Databricks, o dejarse virtuales sobre un motor MPP, sin remodelar.

Data Vault encaja igual, una capa antes. Los hubs son conjuntos de datos deduplicados por clave de negocio, los enlaces son las relaciones registradas entre ellos, y los satélites son conjuntos de atributos de solo inserción y con marca de tiempo que conservan el historial. Un satélite es un conjunto de datos derivado con la estrategia de señal de cambio. Su fecha de carga más el hashdiff es captura de cambios aplicada a atributos descriptivos, y su historial de solo inserción es la estrategia de instantánea fijada. Las tablas de punto en el tiempo y de puente son más conjuntos de datos derivados, construidos para la velocidad de consulta. Así, un raw vault es un conjunto de conjuntos de datos derivados en el modelo, y un esquema en estrella es una proyección a partir de él, ambos generados y ambos portables entre motores. Usted sigue decidiendo qué se convierte en hub, el grano de un satélite y cómo dividir. Una vez decidido, la decisión vive en el modelo, y ningún ETL la suelda a un único almacén.

Ambos patrones se declaran con **dos atajos** en lugar de vistas escritas a mano. Son las piezas con las que se construyen todos los esquemas en estrella y todas las Data Vault, y no le atan a ninguno de los dos métodos:

- **`entity`** es una proyección de una fuente con clave y deduplicada que puede guardar historia. Declare la clave, los atributos y un modo de historia, y Provisa construye una vista materializada. Si pide historia, construye en su lugar una **MV bitemporal** (`scd2` → delta, `snapshot` → snapshot). Una sola construcción le da una **dimensión** de Kimball (SCD1 o SCD2) o un **hub con satélite** de Data Vault.
- **`fact`** se une a claves de entidad, reduce a un grano declarado y agrega medidas. Provisa construye una MV de agregado más las relaciones registradas con las entidades. Una sola construcción le da una **tabla de hechos** en estrella o un **link** de Data Vault; un hecho sin medidas es un link de conjunto de claves puro.

Cada `entity` o `fact` se convierte exactamente en las vistas materializadas, los ajustes bitemporales y las relaciones que un modelador escribiría a mano, de modo que el almacén se queda en el modelo y pasa de un motor a otro sin remodelar. Declare uno en la interfaz de administración (el formulario **Model**) o por la API de administración (`registerEntity` / `registerFact`). El modelo le genera una estrella de Kimball o una Data Vault; no impone ninguna.

### Viaje en el tiempo {: #time-travel }

Viajar en el tiempo significa guardar cada versión de una fila en lugar de sobrescribirla, para poder preguntar cómo eran los datos en cualquier momento pasado. Los motores difieren mucho en la eficiencia con que pueden hacerlo, así que Provisa lo convierte en parte de la **definición** de la vista materializada, sea cual sea el motor de almacenamiento. Se declara una vez y funciona en cualquier almacén que pueda guardar una vista materializada.

Lo que lo mantiene portable es que es **de solo anexado**. Una versión, una vez escrita, nunca se actualiza ni se borra. El truco bitemporal habitual de cerrar una fila escribiendo de vuelta una fecha de «válido hasta» necesita un UPDATE, que muchos motores no pueden hacer de forma barata, o en absoluto, sobre un almacén distribuido. Así que cada actualización **anexa** en su lugar, y qué versión estaba vigente en un momento dado se calcula al leer a partir del registro. Hay dos maneras de anexar:

- **Snapshot** anexa todo el conjunto recién obtenido, marcado con la hora de sistema de la actualización. No hay comparación de diferencias y es correcto en todos los motores, pero el almacenamiento crece una copia completa por actualización.
- **Delta** anexa solo lo que cambió, más lápidas para las claves eliminadas. El propio motor calcula el delta, con anti-joins dentro de un `INSERT … SELECT`. Provisa nunca lo combina fila a fila. Es más pequeño y necesita una clave de entidad.

Provisa gestiona así el tiempo de sistema, cuándo registró una versión. El tiempo de validez, cuándo un hecho es cierto en el negocio, viene del propio SELECT de la vista y se conserva. Los motores que pueden hacerlo mejor, como las instantáneas nativas de Iceberg o un MERGE que toca menos filas, pueden usarse tras la misma declaración; el camino de solo anexado es el mínimo que es correcto en todas partes.

La lectura no necesita sintaxis especial. Una consulta simple sobre una MV bitemporal devuelve el estado **actual**, reconstruido a partir del registro. Para volver atrás en el tiempo, envíe una cabecera `X-Provisa-As-Of: <timestamp>` y toda la consulta se responde tal como estaba el conjunto en ese momento, igual en todos los almacenes. Añada `X-Provisa-As-Recorded` para leer los datos tal como Provisa los tenía registrados en un momento, de modo que una corrección registrada después no cambie la reproducción del pasado. Actívelo para cualquier vista materializada en la interfaz de administración (el control **Time Travel**: desactivado, snapshot o delta, más una clave de entidad) o por la API de administración.

La alcanzabilidad y la frescura juntas definen qué es vivo, qué se copia y cuán fresca se mantiene cada copia, con independencia de lo que cualquier motor pueda alcanzar. El modelo es portable, así que su patrimonio no queda atado al alcance que casualmente cubra más fuentes hoy en el producto de un proveedor.

## Funciones {: #features }

### Interfaces de consulta {: #query-interfaces }

Estos son los lenguajes y las API estructuradas en los que escribe consultas. Cada uno tiene su propia sintaxis y semántica. La gobernanza (RLS, enmascaramiento, visibilidad de columnas, aplicación de relaciones) se aplica de la misma manera a todos, sea cual sea el protocolo de red que los entregue.

- **GraphQL.** Esquemas por rol con visibilidad por campo, filtrado, paginación basada en cursor y consultas de agregación (`count`, `sum`, `avg`, `min`, `max`). El esquema ofrece solo relaciones registradas, así que toda consulta es estructuralmente válida por construcción, y GraphQL es el camino más rápido hacia una consulta simple correcta. Incluye Apollo APQ. Las consultas se codifican con un hash y se registran en el servidor, las llamadas posteriores envían solo el hash por HTTP GET, y las respuestas pasan a ser almacenables en CDN sin cambios en el cliente. Las tablas de búsqueda por debajo de un umbral configurable de filas aparecen como tipos enum.
- **SQL.** SQL completo sobre todas las fuentes, sin restricciones y más expresivo que GraphQL. Escriba SQL estándar, subconsultas correlacionadas incluidas, y se ejecuta entre fuentes sin cambios. Una consulta de una sola fuente se enruta directa al controlador (menos de 100 ms).
- **Cypher.** El lenguaje de consulta de grafos se ejecuta sobre el mismo modelo. Puede recorrer relaciones como aristas de grafo, unir fuentes y seguir rutas de longitud variable. La gobernanza se aplica como en GraphQL y SQL.
- **API de modelo gRPC.** Un `.proto` generado a partir del esquema registrado, con RPC tipadas de consulta e inserción para cada tabla en la raíz del esquema de un rol, y respuestas en flujo. Como GraphQL, se guía por el esquema, con el modelo de registro como contrato y protobuf como codificación de red. Es una interfaz de consulta completa por tabla, mientras que Arrow Flight es un transporte de streaming columnar.
- **JSON:API.** Una API de consulta estructurada en `/data/jsonapi/{table}`, solo HTTP por diseño. Admite JSON:API 1.1 con conjuntos de campos dispersos (`fields[table]=col1,col2`), expresiones de filtro (`filter[field][op]=value`), documentos compuestos (`include=relation`) y ordenación. Consulta una tabla a la vez con una sintaxis de filtro estándar, así que use SQL o GraphQL cuando necesite un lenguaje de consulta de propósito general.
- **Explorador de lenguaje de consulta.** Escriba una consulta GraphQL y vea traducciones en vivo a **SQL semántico** y **Cypher** en paneles laterales; copie cualquiera de ellas o salte directamente al editor de SQL o de grafos. Un flujo de trabajo práctico es esbozar fragmentos de consulta en GraphQL y luego integrar el SQL resultante en vistas o informes complejos.

El Explorador muestra una consulta GraphQL junto a sus traducciones en vivo a SQL y Cypher:

![Explorador de lenguaje de consulta](docs/images/query-explorer.png)

El modelo también se muestra como un grafo vivo, con etiquetas de dominio y de nodo, tipos de relación y recorridos de longitud variable:

![Visualización de grafo](docs/images/graph-view.png)

### Herramientas de composición de consultas {: #query-composition-tools }

Estas herramientas le ayudan a escribir consultas en los lenguajes anteriores. No son lenguajes de consulta en sí mismas.

- **Consulta en lenguaje natural.** Un pipeline NL→SQL/Cypher/GraphQL que se ejecuta sobre Claude. Describa lo que quiere en lenguaje natural, y el pipeline escribe una consulta en el lenguaje que elija, con un bucle de validación interactivo antes de que se ejecute nada.

![Consulta en lenguaje natural](docs/images/natural-language.png)

### Protocolos de transporte {: #wire-protocols }

Estos son los protocolos de conexión. SQL, GraphQL y Cypher viajan sobre ellos, y el protocolo que elija no cambia ni la interfaz de consulta ni el comportamiento de la gobernanza.

- **pgwire.** Cualquier cliente de PostgreSQL (psql, DBeaver, DataGrip, asyncpg, SQLAlchemy, pandas `read_sql`) se conecta al puerto 5439 como si fuera un servidor Postgres. Acepta solo SQL, y se aplica el pipeline de gobernanza completo. Provisa responde a `pg_catalog` e `information_schema` desde un catálogo en memoria, de modo que los exploradores de esquemas funcionan sin un viaje de ida y vuelta al catálogo. TLS es opcional.
- **Bolt (Neo4j).** Cualquier cliente de Neo4j (Neo4j Browser, Bloom, controladores oficiales) se conecta por el protocolo Bolt y ejecuta Cypher sobre el esquema registrado. Cada rol que tiene el usuario aparece como una base de datos `provisa_<role>`. La gobernanza es la misma que en cualquier otro transporte, y TLS es opcional.
- **Arrow Flight.** Streaming columnar de alto rendimiento sobre gRPC, con GraphQL o SQL como entrada de consulta. Los conjuntos de resultados no tienen límite, nada se materializa en el servidor y no necesita infraestructura aparte.
- **JDBC.** Conecta herramientas de BI como Tableau, Power BI y DBeaver.
- **WebSocket / SSE.** Las suscripciones entregan eventos de cambio casi en tiempo real, respaldados por PG nativo, MongoDB nativo, CDC o sondeo. También se exponen por Kafka.

### Orígenes de datos {: #data-sources }

- **Cualquier base de datos SQL, API o almacén de archivos.** Los conectores genéricos (resolutores de código, GraphQL, OpenAPI y JDBC) llegan mucho más allá de los nombrados, igual que los servicios PostgreSQL alojados y los formatos de archivo del File Crawler. PostgreSQL, MySQL, MongoDB, Cassandra, Elasticsearch, Neo4j, triplestores SPARQL, Kafka, Google Sheets, Kaggle, Salesforce, ServiceNow, Stripe y el resto están detrás de una sola API. Las fuentes de grafos y RDF están al mismo nivel que las relacionales.
- **Enrutamiento inteligente.** Una consulta de una sola fuente se enruta directa al controlador (menos de 100 ms). Una consulta multifuente se enruta por el motor, en su propio clúster o en los workers integrados.
- **Orígenes de API.** Registre endpoints REST, GraphQL, gRPC, WebSocket o RSS como tablas consultables, con ayudantes SPARQL incluidos. Las uniones entre fuentes de orígenes de API y relacionales no necesitan configuración adicional.
- **Introspección de esquemas remotos.** Apunte a cualquier endpoint GraphQL, OpenAPI o gRPC, y sus operaciones documentadas aparecen como tablas consultables, nodos y aristas de grafo con gobernanza completa aplicada encima.
- **Orígenes de archivo.** Los archivos CSV, Parquet y SQLite se convierten en tablas consultables, desde rutas locales o almacenamiento de objetos remoto (`s3://`, `ftp://`, `sftp://`).
- **Conjuntos de datos de Kaggle.** Busque en el catálogo público de Kaggle con una búsqueda en vivo autenticada por token y registre un conjunto de datos sin descarga manual. Se registra como un único origen de archivo cuyas tablas se descubren automáticamente. Solo se admiten paquetes CSV y Parquet.
- **Integración con Kafka.** Los topics se leen como tablas de solo lectura, y los resultados de consulta pueden ir a sumideros de Kafka.
- **Disparadores programados.** Los disparadores cron y de intervalo (APScheduler) lanzan webhooks, mutaciones o publicaciones en sumideros de Kafka.
- **Sugerencias de enrutamiento de consultas.** Los comentarios SQL anulan las decisiones de enrutamiento automático.

![Orígenes de datos](docs/images/data-sources.png)

Usted registra orígenes, archivos y endpoints remotos como tablas gobernadas desde la interfaz:

![Registro de tablas](docs/images/table-registration.png)

### Seguridad y gobierno {: #security-governance }

- **Seguridad de nivel de fila.** Provisa inyecta una cláusula WHERE por tabla y por rol.
- **Enmascaramiento de columnas.** Cada columna puede enmascararse por regex, constante o truncamiento, con omisión por rol.
- **Preajustes de columna.** El servidor inyecta valores estáticos o de variables de sesión en insert y update. No aparecen en los tipos de entrada de las mutaciones.
- **Permisos de escritura.** `writable_by` controla el acceso de mutación por columna.
- **Roles heredados.** Los roles heredan RLS, visibilidad y enmascaramiento de un rol padre de forma recursiva.
- **Funciones y webhooks rastreados.** Las funciones de BD y los webhooks salientes se exponen como mutaciones GraphQL con formas de retorno tipadas.
- **Hook de aprobación ABAC.** Un hook autoriza las peticiones antes de ejecutarlas. Funciona por transporte webhook, gRPC o unix_socket, con alcance de tabla, origen o global, y con una política de reserva configurable.
- **Autenticación conectable.** Firebase, Keycloak, OAuth 2.0, o autenticación simple para pruebas.

![Roles de seguridad](docs/images/security-roles.png)

### Entrega y rendimiento {: #delivery-performance }

- **Vistas materializadas como transformaciones registradas.** Una MV registra su forma de unión o su SQL, las señales de entrada por origen con las que se construyó (instantánea de Iceberg, marca de agua de RDB) y una comprobación de determinismo en el registro. Como la transformación queda registrada, Provisa puede reescribir una consulta, o parte de ella, sobre una MV fresca sin que usted cambie la consulta. La coincidencia funciona sobre patrones de unión y acepta coincidencias parciales, así que una MV que cubre un subconjunto de las uniones sigue aplicándose, y se conservan las uniones restantes.
- **Inlining de tablas activas.** Las tablas de búsqueda pequeñas y unidas con frecuencia se incrustan como CTE VALUES en el plan de consulta, lo que elimina los viajes de ida y vuelta entre fuentes para los datos de dimensión.
- **Caché de consultas.** Una caché de resultados en Redis se particiona por rol y RLS, y se incluye una caché de hash APQ.
- **Observabilidad como datos.** Las trazas distribuidas, métricas y registros se recogen mediante OpenTelemetry, se compactan en Iceberg sobre S3 y se registran como tablas consultables (`traces`, `metrics`, `logs`, `queries`) en el esquema. Consúltelas con SQL, GraphQL o Cypher junto a sus datos de negocio. Una, por ejemplo, la tabla `customers` con `queries` para ver quién ejecutó qué y cuánto tardó.

### Administración e integración {: #administration-integration }

- **API de administración.** GraphQL en `/admin/graphql` cubre la carga y descarga de configuración, la edición de relaciones y la aprobación de consultas.
- **Visor de informes.** `/admin/reports` lista las vistas de gestión de ops integradas y los informes personalizados registrados. Requiere la capacidad `observability`.
- **Vista previa de tablas.** Cada tabla registrada tiene un visor de datos gobernado paginado en el servidor, con filtros empujados hacia abajo, agrupación de varios niveles y exportación a CSV.
- **GraphQL Voyager.** Una vista interactiva, acotada al rol, del esquema como diagrama entidad-relación.
- **Descubrimiento de relaciones por LLM.** Claude sugiere candidatas a clave foránea.
- **Cliente Python.** `pip install provisa-client` le da resultados de GraphQL y SQL como DataFrames, resultados de Arrow Flight como tablas pyarrow, un dialecto SQLAlchemy y compatibilidad con ADBC.
- **Ingesta de datos.** Los endpoints HTTP aceptan datos de eventos JSON enviados.
- **Importación de Hasura v2 / DDN.** Convierta metadatos de Hasura v2 o YAML de supergrafo DDN a configuración de Provisa.
- **Federación Apollo.** Exponga Provisa como un subgrafo de Apollo Federation v2.

GraphQL Voyager dibuja el esquema de un rol como diagrama entidad-relación:

![Esquema Voyager](docs/images/schema-voyager.png)

Las relaciones se registran, aprueban y aplican como las únicas rutas JOIN legales:

![Relaciones](docs/images/relationships.png)

## Modelo de seguridad {: #security-model }

Provisa aplica un único modelo de seguridad por capas a cada lenguaje de consulta (GraphQL, SQL, Cypher) y a cada transporte (REST, gRPC, Arrow Flight, JDBC, pgwire, Bolt, WebSocket), y ninguna ruta de consulta lo esquiva. Nadie tiene que acordarse de nada. Añada una fuente, una columna o una relación, y todas las capas se le aplican a la vez sin nada extra que registrar.

Las capas se aplican en orden, y una petición tiene que superar cada una antes de que se compruebe la siguiente.

### Capa 0 — Filtrado de introspección {: #layer-0-introspection-filtering }

El esquema y el catálogo que ve un rol contienen solo las tablas de su lista `domain_access` y las columnas que pasan sus reglas `visible_to`. Lo que queda fuera del acceso del rol no se puede consultar, autocompletar ni siquiera inferir que exista. Esto abarca el esquema GraphQL, el catálogo SQL y el explorador de esquemas del editor de consultas.

### Capa 1 — Acceso público {: #layer-1-public-access }

Las tablas de dominios sin restricción `domain_access` son visibles para toda identidad autenticada, sin nada más que configurar.

### Capa 2 — Acceso por dominio {: #layer-2-domain-access }

Cada rol lleva una lista `domain_access` de ID de dominio, y una consulta que toca una tabla fuera de esos dominios se rechaza antes de ejecutarse. Este es el límite amplio de propiedad. Un rol de RR. HH. no puede alcanzar tablas de finanzas, sea cual sea la forma de escribir el SQL.

### Capa 3 — Seguridad de nivel de fila {: #layer-3-row-level-security }

Una vez confirmado el acceso al dominio, se añaden predicados `WHERE` por tabla y por rol a cada `SELECT` en el momento de la ejecución, y se evalúan sobre los datos sin procesar. Una gerente regional que consulta una tabla de pedidos compartida solo ve las filas de su región, incluso con `SELECT *`.

### Capa 4 — Visibilidad y enmascaramiento de columnas {: #layer-4-column-visibility-and-masking }

Las columnas cuya lista `visible_to` no incluye al rol que pregunta se quitan de la salida. Las columnas con una regla de enmascaramiento ven sus valores sustituidos por redacción con regex, una constante o un truncado antes de que los resultados salgan del servidor. El enmascaramiento se aplica en todo lenguaje de consulta y todo formato de salida.

### Capa 5 — Guardia de predicados {: #layer-5-predicate-guard }

Las columnas enmascaradas se rechazan en las cláusulas `WHERE` y `HAVING`. Si no, quien consulta podría averiguar el valor real buscándolo por bisección en un filtro, aunque la salida esté enmascarada. El rechazo ocurre al analizar la consulta, antes de que se ejecute nada.

### Gobierno de relaciones {: #relationship-governance }

En SQL, una condición JOIN tiene que coincidir con una relación registrada y aprobada entre las tablas, y una unión no aprobada se rechaza. Cada relación lleva un motivo y una descripción legibles, que explican a las personas y a la IA por qué existe la ruta. Esto es política de gobernanza. No es un límite de seguridad estricto. Las capas 2 a 5 se mantienen sea cual sea la forma de la unión, así que una evasión deliberada no expone nada que el rol no pudiera alcanzar con dos consultas separadas, y cada intento se registra para auditoría.

Ningún join inválido se ejecuta nunca sobre sus datos. Los roles están gobernados por defecto, y salir de ello significa conceder a propósito el derecho `ignore_relationships` a un rol de confianza. El token OAuth de un cliente de IA corresponde a un rol, así que el cliente recibe las mismas capas que una persona. Los catálogos de datos con una capa de contexto le dicen a la IA lo que debería hacer; Provisa impone lo que puede hacer.

---

Un rol con acceso a dominios, RLS y columnas enmascaradas tiene todas las capas activas a la vez, porque cada capa se configura por separado y se aplica a cualquier consulta que toque un objeto gobernado.

## Inicio rápido {: #quick-start }

### pip (cualquier sistema operativo) {: #pip-any-os }

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install provisa
provisa run --demo
```

Provisa funciona con Python 3.12. Los extras añaden capacidades: `provisa[vector]` añade la biblioteca sobre la que se ejecutan los modelos de embeddings locales (la búsqueda en el catálogo, la biblioteca de referencia) y `provisa[demo]` el verificador que ejecuta el análisis de calidad de datos de la demo. En Linux, añada `--extra-index-url https://download.pytorch.org/whl/cpu` a una instalación con `vector` para obtener torch solo para CPU. `provisa run --demo` inicia la API en el puerto 8000 y la interfaz en el puerto 3000, despliega la demo incluida de la tienda de mascotas y abre su navegador. Ejecute una primera consulta contra ella:

```bash
curl -X POST http://localhost:8000/data/sql \
  -H "Content-Type: application/json" \
  -d '{"sql": "SELECT * FROM pet_store.inquiries LIMIT 5"}'
```

### macOS

1. Descargue [Provisa-macOS.dmg](https://provisa.dev/dl/macos) (siempre la última versión)
2. Arrastre **Provisa.app** a `/Applications` y haga doble clic para iniciarlo
3. El primer inicio completa una configuración única (~2 min, sin necesidad de internet)
4. Abra Terminal:

```bash
provisa start   # start all services
provisa open    # open the UI in your browser
```

### Linux

1. Descargue [Provisa-linux-x86_64.AppImage](https://provisa.dev/dl/linux) (siempre la última versión)
2. Hágalo ejecutable y ejecútelo. El primer inicio completa una configuración única (sin necesidad de internet):

```bash
chmod +x Provisa-*-linux-x86_64.AppImage
./Provisa-*-linux-x86_64.AppImage
provisa start && provisa open
```

### Windows

1. Descargue [Provisa-windows-x64.exe](https://provisa.dev/dl/windows) (siempre la última versión)
2. Ejecute el instalador. No necesita derechos de administrador.
3. Abra **Provisa First Launch** desde el Menú Inicio. Completa una configuración única (~5 min, sin necesidad de internet).
4. Abra una nueva terminal:

```bash
provisa start
```

### Primera consulta {: #first-query }

En desarrollo local (`PROVISA_MODE=test`) no hacen falta credenciales. En producción, se autentica con un token Bearer, y Provisa lee el rol de él.

```bash
# Local dev — no auth required, role defaults to admin
curl -X POST http://localhost:8000/data/graphql \
  -H "Content-Type: application/json" \
  -d '{"query": "{ orders { id amount region } }"}'

# Ad-hoc SQL works the same way
curl -X POST http://localhost:8000/data/graphql \
  -H "Content-Type: application/json" \
  -d '{"query": "SELECT id, amount, region FROM orders"}'

# Production — authenticate with a Bearer token; role is derived from the token
curl -X POST https://provisa.example.com/data/graphql \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"query": "{ orders { id amount region } }"}'
```

### JDBC (Tableau, DBeaver, Power BI)

Descargue [provisa-jdbc.jar](https://provisa.dev/dl/jdbc) (siempre la última versión) y añádalo a la ruta de drivers de su herramienta de BI.

```text
# Provisa installed on this machine
jdbc:provisa://localhost:8000?flight_port=8815
# a server with an https address
jdbc:provisa:https://provisa.example.com
```

La URL indica el puerto de la API, donde el controlador inicia sesión. `flight_port` es el puerto de Arrow Flight, desde el que se transmiten los resultados. Con una dirección https, ambas conexiones usan TLS.

Autentíquese con su usuario y contraseña de Provisa, y el servidor le asigna su rol.

Consulte [docs/integrations.md](docs/integrations.md) para los pasos de configuración de Tableau y Power BI.

### Protocolo de cable de PostgreSQL (pgwire) {: #postgresql-wire-protocol-pgwire }

Provisa habla el protocolo de red de PostgreSQL en el puerto 5439. Cualquier cliente que pueda conectarse a Postgres se conecta a Provisa sin controlador ni adaptador y sin cambios en sus herramientas existentes.

**El nombre de usuario de PostgreSQL selecciona el rol de Provisa.** Con `provider: none` (modo de confianza), la contraseña se ignora y se acepta como nombre de usuario cualquier nombre de rol configurado. Conéctese como `analyst`, `admin` o cualquier otro rol para ver la vista gobernada de los datos de ese rol. Con `provider: simple`, la contraseña se valida con bcrypt. Otros proveedores (`firebase`, `keycloak`, `oauth`) no se admiten por pgwire.

```bash
# psql — connect as analyst role
psql -h localhost -p 5439 -U analyst

# psql — connect as admin role
psql -h localhost -p 5439 -U admin

# asyncpg (Python) — role = username, password ignored in trust mode
conn = await asyncpg.connect(host="localhost", port=5439, user="analyst", password="x")
rows = await conn.fetch("SELECT id, amount FROM orders WHERE region = 'west'")

# SQLAlchemy
engine = create_engine("postgresql+psycopg2://analyst:x@localhost:5439/provisa")

# pandas
df = pd.read_sql("SELECT * FROM orders", engine)
```

Cada consulta pasa por el pipeline de gobernanza completo, así que el acceso a dominios, RLS, el enmascaramiento y la protección de predicados se aplican igual que en GraphQL y REST. Los navegadores de esquemas (DBeaver, DataGrip, pgAdmin) funcionan sin configuración. Provisa responde sus consultas a `pg_catalog` e `information_schema` desde un catálogo en memoria limitado al acceso a dominios del rol, así que los usuarios solo ven las tablas y columnas que pueden consultar.

Aquí DataGrip recorre el esquema gobernado y su diagrama de claves foráneas por pgwire, sin controlador ni adaptador:

![Provisa en DataGrip sobre pgwire](docs/images/pgwire-datagrip.png)

TLS se habilita configurando `PROVISA_PGWIRE_CERT` y `PROVISA_PGWIRE_KEY`. El puerto es configurable mediante `PROVISA_PGWIRE_PORT` (por defecto `5439`).

### Bolt (protocolo de cable de Neo4j) {: #bolt-neo4j-wire-protocol }

Provisa también habla el protocolo **Bolt** de Neo4j, así que las herramientas nativas de grafos se conectan directamente y ejecutan Cypher sobre el esquema registrado. No se exporta nada y no necesita una base de datos de grafos aparte. Apunte **Neo4j Browser** o **Bloom** a Provisa y recorra relaciones entre fuentes bajo la misma gobernanza (acceso a dominios, RLS, enmascaramiento).

Aquí Neo4j Browser ejecuta Cypher contra Provisa. Sus etiquetas de nodo, tipos de relación y claves de propiedad provienen todas del esquema registrado:

![Provisa en Neo4j Browser sobre Bolt](docs/images/bolt-neo4j-browser.png)

Actívelo definiendo `PROVISA_BOLT_PORT` (el valor por defecto de Neo4j es `7687`), y active TLS con `PROVISA_BOLT_CERT` y `PROVISA_BOLT_KEY`. Cada rol de Provisa que tiene el usuario autenticado aparece como una base de datos seleccionable `provisa_<role>` (el selector `provisa_admin` de arriba). Elegir una restringe la sesión a los derechos de dominio de ese rol, y el usuario nunca puede ir más allá de los roles que tiene.

### Cliente Python {: #python-client }

```bash
pip install provisa-client                       # core
pip install "provisa-client[pandas]"             # + DataFrame support
pip install "provisa-client[sqlalchemy]"         # + SQLAlchemy dialect
pip install "provisa-client[adbc]"               # + ADBC over Arrow Flight
```

```python
from provisa_client import ProvisaClient, connect

# GraphQL → DataFrame
client = ProvisaClient("http://localhost:8000", username="alice", password="secret")
df = client.query_df("{ orders { id amount region } }")

# SQL → DataFrame
df = client.query_df("SELECT id, amount, region FROM orders WHERE region = 'west'")

# Arrow Flight → pyarrow Table (high-throughput columnar)
table = client.flight("{ orders { id amount region } }")

# DB-API 2.0 (PEP 249) — GraphQL or SQL, detected automatically
with connect("http://localhost:8000", username="alice", password="secret") as conn:
    cur = conn.cursor()

    # GraphQL
    cur.execute("{ orders { id amount region } }")
    rows = cur.fetchall()

    # SQL (routed through governance engine — RLS and masking applied)
    cur.execute("SELECT id, amount FROM orders WHERE region = %s", ("west",))
    rows = cur.fetchall()

# SQLAlchemy dialect — provisa+http:// or provisa+https://
from sqlalchemy import create_engine, text
import pandas as pd

engine = create_engine("provisa+http://alice:secret@localhost:8000")

# pandas read_sql — GraphQL or SQL
df = pd.read_sql("{ orders { id amount region } }", engine)
df = pd.read_sql("SELECT id, amount, region FROM orders WHERE region = 'west'", engine)

# raw execute
with engine.connect() as conn:
    rows = conn.execute(text("SELECT id, amount FROM orders")).fetchall()

# role URL parameter
engine = create_engine(
    "provisa+http://alice:secret@localhost:8000?role=analyst"
)

# ADBC — Arrow-native streaming via Flight
from provisa_client.adbc import adbc_connect
with adbc_connect("http://localhost:8000", user="alice", password="secret") as conn:
    with conn.cursor() as cur:
        cur.execute("{ orders { id amount } }")
        table = cur.fetch_arrow_table()
```

Consulte [docs/python-client.md](docs/python-client.md) para la referencia completa.

## Documentación {: #documentation }

| Tema | Documento |
| --- | --- |
| Guía de inicio rápido para desarrolladores (ejecución desde el código fuente) | [docs/quickstart.md](docs/quickstart.md) |
| Referencia completa de configuración YAML | [docs/configuration.md](docs/configuration.md) |
| Referencia de endpoints (GraphQL, REST, Flight, gRPC) | [docs/api-reference.md](docs/api-reference.md) |
| Diseño del sistema y mapa de componentes | [docs/architecture.md](docs/architecture.md) |
| Modelo de seguridad (RLS, enmascaramiento, autenticación) | [docs/security.md](docs/security.md) |
| Almacenamiento de secretos y referencias `${secret:NAME}` | [docs/secrets.md](docs/secrets.md) |
| Glosario de negocio y curación de términos | [docs/ontology.md](docs/ontology.md) |
| Entornos (dev / staging / prod) | [docs/environments.md](docs/environments.md) |
| Crear entornos de prueba (perfilado, datos falsos, datos sintéticos) | [docs/test-data.md](docs/test-data.md) |
| Referencia de métodos de datos falsos | [docs/fake-methods.md](docs/fake-methods.md) |
| Ejecutar y crear demos en un portátil (ingenieros de ventas) | [docs/sales-engineer-demos.md](docs/sales-engineer-demos.md) |
| Tipos de origen soportados | [docs/sources.md](docs/sources.md) |
| Suscripciones SSE | [docs/subscriptions.md](docs/subscriptions.md) |
| JDBC, herramientas de BI, clientes Arrow Flight, Apollo Federation | [docs/integrations.md](docs/integrations.md) |
| Cliente Python (`provisa-client`) | [docs/python-client.md](docs/python-client.md) |
| API de administración | [docs/admin.md](docs/admin.md) |
| Despliegue (Docker Compose, Kubernetes, macOS) | [docs/deployment.md](docs/deployment.md) |
| Importación de Hasura v2 / DDN | [docs/import.md](docs/import.md) |
| Cómo un cambio se convierte en una versión | [docs/release-process.md](docs/release-process.md) |
| Flujo de trabajo de publicación (etiquetas alpha/beta/stable) | [docs/releasing.md](docs/releasing.md) |

## Dimensionamiento {: #sizing }

Provisa incluye workers de consulta integrados para consultas multifuente. En el primer inicio elige un presupuesto de RAM; Provisa deriva automáticamente el número de workers.

| RAM del host | Workers | Carga de trabajo típica |
| --- | --- | --- |
| < 24 GB | 0 | Desarrollo, consultas de un solo origen, equipos pequeños |
| 24–47 GB | 1 | Equipo pequeño, consultas moderadas entre orígenes |
| 48–95 GB | 2 | Despliegue departamental, uso mixto de BI + notebook |
| 96 GB+ | 4 | Departamento grande, cargas de trabajo concurrentes intensivas entre fuentes |

El número de workers puede cambiarse en cualquier momento editando `~/.provisa/config.yaml` (`federation_workers: N`) y ejecutando `provisa restart`. Establézcalo en `0` para ejecutar solo la coordinación (nodo único).

### Escalado más allá de una sola máquina {: #scaling-beyond-a-single-box }

**Escalado horizontal.** Ejecute varias instancias de Provisa detrás de un balanceador de carga. Cada instancia es un sistema completo. Todas deben apuntar a la misma base de datos de configuración (configure `CONFIG_DB_HOST` en las máquinas secundarias), y pueden compartir una instancia de Redis (`REDIS_URL`) para una única caché. La mayoría de las consultas se reparten entre instancias sin cambios. Una unión entre fuentes muy grande puede superar una instancia, y entonces necesita una máquina mayor o un clúster de motor externo.

**Redis compartido.** Configure `REDIS_URL` en cada instancia para apuntar a un Redis externo. Las entradas de caché de una instancia pasan entonces a estar disponibles para todas, lo que mejora las tasas de acierto en todo el clúster.

**Traiga su propio clúster de motor.** Apunte Provisa a un clúster de motor externo existente en lugar de a los workers integrados. Lo recomendamos para despliegues a gran escala o en la nube, y [docs/deployment.md](docs/deployment.md) cubre la configuración.

## Contribuir {: #contributing }

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/simpleishard-llc/provisa?quickstart=1)

Abra el repositorio en el dev container y podrá ejecutar las pruebas sin ninguna otra configuración. En VS Code, instale la extensión Dev Containers y ejecute **Dev Containers: Reopen in Container**. En GitHub, elija **Code → Codespaces → Create codespace**. El contenedor trae las cadenas de herramientas fijadas de Python, Rust, Go y Node, y Docker para las pruebas que inician sus propios contenedores. Es un único contenedor: las pruebas unitarias ejecutan PostgreSQL (con pgvector) integrado, desde la rueda pgserver. Esa rueda no tiene compilación para Linux aarch64 ([docs/cli.md](docs/cli.md)), así que en un contenedor local en Apple silicon las pruebas que necesitan PostgreSQL no pueden iniciarlo; Codespaces se ejecuta en x86_64 y lo tiene. La primera compilación sincroniza las dependencias de Python, compila los codificadores Rust e instala los paquetes de la interfaz.

Cuando termina, este comando ejecuta la suite unitaria:

```bash
pytest tests/unit -n auto
```

Para las pruebas unitarias de la interfaz, ejecute `npm run test:unit` en `provisa-ui`.

Para trabajar en Provisa, clone `main`. Para ejecutarlo, instale una versión. Una funcionalidad o corrección parte de `main` y aterriza en `main`, y [docs/release-process.md](docs/release-process.md) explica cómo se cortan las versiones a partir de ella. Consulte [CONTRIBUTING.md](https://github.com/simpleishard-llc/provisa/blob/main/CONTRIBUTING.md) para la versión corta.

## Licencia {: #license }

Business Source License 1.1 (sin modificar, según los pactos de Licenciante de MariaDB). Cada
versión publicada se convierte a la Licencia de Cambio (GPL v2.0 o posterior) en el 4.º
aniversario de su publicación pública; el código actual y reciente permanece bajo BSL.
El uso en producción por encima de los umbrales de la Concesión de Uso Adicional (menos de 100
empleados/contratistas y menos de $1M en ingresos del año anterior) requiere una licencia
comercial. Consulte [LICENSE](LICENSE).

El Licenciante no consiente el uso de esta obra para entrenamiento de IA/ML. Consulte
[NOTICE](NOTICE), [ai.txt](ai.txt) y [robots.txt](robots.txt). Para licencias comerciales
o de entrenamiento de IA: <support@provisa.dev>
