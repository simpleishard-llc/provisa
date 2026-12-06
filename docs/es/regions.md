# Regiones {: #regions }

Una región es una definición lógica y un clúster vinculado a ella. El clúster tiene su propio motor y sus propios almacenes; la definición dice para qué sirve la región.

Orígenes, tablas, relaciones, roles, reglas de filas y columnas, vistas y ajustes de frescura se declaran una vez y son los mismos en todas las regiones. El motor y los almacenes son propios de cada región.

La asignación de región asigna una tabla a un clúster concreto. Su réplica se construye y se actualiza allí, y las lecturas desde otras regiones pasan por esa réplica. Las reglas de filas y columnas que usted escribe deciden lo que pueden ver quienes leen en otras regiones.

## Una región es un motor con sus almacenes en un lugar {: #a-region-is-an-engine-and-its-stores-in-a-place }

Cada región guarda sus datos en seis roles de almacén.

| Almacén | Qué contiene |
| --- | --- |
| `engine` | El motor de federación que ejecuta sentencias en esta región |
| `replicas` | Réplicas de las tablas asignadas aquí y de las tablas sin región que esta región copia |
| `views` | Las copias de vistas materializadas de esta región |
| `cache` | Respuestas en caché |
| `state` | Estado de construcción y actualización |
| `record` | El registro de cada solicitud atendida aquí |

Un cambio en el modelo llega a cada región con la misma marca. Cada región converge después en él según su propio calendario.

## Declarar y asignar regiones {: #declaring-and-assigning-regions }

Las **regiones de plataforma** las declara en la página Platform el administrador de la plataforma. Cada región tiene un `id`, una `description`, uno o más `purposes` y una lista opcional de `data_addresses` para el selector de nodo de datos de la UI (se explica abajo). El id va en minúsculas y tiene hasta 40 caracteres. La descripción y los propósitos aparecen dondequiera que se lista la región, en la UI y en los mensajes de error.

Cinco propósitos describen por qué existe una región:

| Propósito | Significado |
| --- | --- |
| `residency` | Los datos deben permanecer en una jurisdicción concreta |
| `workload` | Separa una categoría de carga de trabajo de las demás |
| `latency` | Colocada cerca de los usuarios o de los orígenes para una respuesta más rápida |
| `resilience` | Una ubicación de conmutación por error o de recuperación |
| `dedicated` | Infraestructura reservada para una organización, para su propia soberanía |

Use estos valores para describir para qué sirve cada región. Las reglas de filas y columnas que usted escribe son donde reside la distinción; las regiones `residency` y `workload` enrutan y almacenan de forma idéntica.

Las **regiones de organización** las concede el administrador de la plataforma, también en la página Platform. El administrador de la plataforma concede una o más regiones de plataforma a una organización y fija el almacén de cada rol en cada región concedida. Toda organización nueva recibe una concesión por defecto, así que una organización de autoservicio empieza con una región operativa sin ninguna configuración manual.

El administrador de la organización ve sus regiones y sus almacenes, de solo lectura, en **Admin > Regions**. Dentro de esas regiones concedidas, el administrador de la organización puede fijar dónde se asignan las tablas y los orígenes, y puede configurar concesiones `data_residency` en los roles y la región por defecto de los objetos recién registrados.

Un nodo arranca en una región con `provisa run --region <id>` y sirve esa región para cada organización que la usa. Con regiones declaradas, un nodo arrancado sin `--region` se niega a arrancar e imprime los ids de región disponibles.

```yaml
platform:
  regions:
    - id: eu
      description: "EU data residency cluster, Frankfurt"
      purposes: [residency, latency]
    - id: us
      description: "US operations cluster, Virginia"
      purposes: [workload, latency]

stores:
  - { id: eu_engine, url: "${secret:eu-trino-url}", kind: trino }
  - { id: us_engine, url: "${secret:us-trino-url}", kind: trino }
  - { id: eu_data,   url: "${secret:eu-pg-url}" }
  - { id: us_data,   url: "${secret:us-pg-url}" }
  - { id: eu_cache,  url: "${secret:eu-redis-url}" }
  - { id: us_cache,  url: "${secret:us-redis-url}" }

regions:
  - { id: eu, engine: eu_engine, replicas: eu_data, views: eu_data, cache: eu_cache, state: eu_data, record: eu_data }
  - { id: us, engine: us_engine, replicas: us_data, views: us_data, cache: us_cache, state: us_data, record: us_data }
```

Al cargarse, la configuración se rechaza, nombrando el problema, si las regiones no encajan. Una región debe nombrar un almacén declarado para cada rol. Sus `replicas` y `views` deben ser el mismo almacén, y su almacén de motor debe nombrar un `kind` de motor. Con más de una región de plataforma, se rechaza un archivo de motor embebido porque las demás regiones no pueden alcanzarlo.

Varias regiones pueden compartir la misma base de datos o el mismo almacenamiento de objetos. Todo esquema y toda clave que guarda una región lleva la región, así que los almacenes no chocan.

Un despliegue que no declara regiones tiene una región implícita y no muestra las regiones en ningún sitio. No aparece ningún campo de región en la UI y no hace falta ningún flag `--region`. Una configuración que nombra una región se rechaza.

**En un sandbox de demostración** la página Platform es visible y de solo lectura, con una nota que explica que allí no se pueden cambiar las regiones. Ábrala para ver cómo se definen las regiones antes de las consultas de residencia.

## Admin > Federation {: #admin-federation }

Cuando una organización usa regiones, **Admin > Federation** muestra una pestaña por región. Cada pestaña es el formulario de configuración del motor para el almacén de motor de esa región. Sin regiones, la página no tiene pestañas y edita el único motor como antes.

## Adónde envía las solicitudes de datos la UI de administración de un coordinador {: #where-a-coordinators-admin-ui-sends-data-requests }

Un nodo arrancado con `provisa run --mode coordinator` sirve la UI de administración pero ninguna solicitud de datos. Por tanto, una UI que sirve envía cada solicitud de datos (todo lo que está bajo `/data`) a un nodo de datos que usted elige, llevando consigo su inicio de sesión. Elíjalo en **Data node** en la barra de navegación. El menú lista las direcciones que ofrece el coordinador para la región de la organización, y puede escribir en su lugar otra dirección `http` o `https`. Su elección se conserva en este navegador para la organización. Una UI servida por un nodo `every`, el modo por defecto, envía las solicitudes de datos a su propia dirección y no muestra el menú **Data node**.

Liste como `data_addresses` las direcciones que se ofrecerán en cada región de plataforma. Cada una es una URL `http` o `https` absoluta sin cadena de consulta, como un balanceador de carga o la dirección de un solo nodo.

```yaml
platform:
  regions:
    - id: eu
      description: "EU data residency cluster, Frankfurt"
      purposes: [residency, latency]
      data_addresses:
        - "https://data.eu.provisa.example"
        - "https://eu-node-2.provisa.example:8001"
```

Una región sin direcciones declaradas ofrece en su lugar sus nodos `query` y `every` registrados y activos. Cada nodo se lista en su `PROVISA_NODE_URL`; los nodos que no tienen una no se ofrecen. En un despliegue sin regiones declaradas, el coordinador ofrece sus propios nodos del mismo modo.

Las solicitudes de datos cruzan entonces de una dirección a otra. Un nodo de datos responde al preflight de origen cruzado del navegador antes de comprobar el inicio de sesión, y sus rechazos siguen siendo legibles entre orígenes.

## Asignación de región: una tabla nombra su región de origen {: #region-homing-a-table-names-its-home }

Una tabla puede nombrar una de las regiones de su organización como su región de origen. Solo la región de origen construye y actualiza la réplica de la tabla, y solo ella puede mantener la tabla caliente. Desde todas las demás regiones, las lecturas van a la réplica de la región de origen, en la dirección de almacén que nombra el modelo. Las reglas de filas y columnas de quien lee entran en esa sentencia; el filtrado ocurre en la región de origen, y solo cruza lo que quien lee puede ver.

```yaml
tables:
  - source_id: eu-shop
    schema_name: public
    table_name: customers
    region: eu
```

Siguen algunas consecuencias:

- Ninguna otra región lee el origen de la tabla; solo leen la réplica de la región de origen. Los orígenes que se replican para protegerlos de la carga siguen protegidos.
- Cuando la réplica no se ha construido, o la región de origen no está accesible, la solicitud se rechaza nombrando la región de origen. Solo la réplica de la región de origen puede responder a la lectura.
- Una tabla asignada con `replicate` Never la lee en vivo desde su origen cada región, como cualquier tabla no replicada.
- El recuento caliente de una tabla es solo el tráfico de su región de origen.
- Una vista materializada también puede nombrar una región. Entonces se construye solo allí, y todas las demás regiones leen esa copia del mismo modo.

Para leer la réplica de otra región, el motor de la región debe ser `duckdb`, `motherduck`, `pg`, `trino` o `trino-byo`. El almacén `replicas` de la región de origen debe ser un servidor PostgreSQL. La configuración nombra ambos cuando no encajan.

Un origen puede llevar el nombre de una región. Esa región rellena previamente el formulario cuando usted registra una tabla nueva, y es lo único que hace. Cambiarla después no mueve ninguna tabla existente.

## Las tablas sin región se copian donde se leen {: #unhomed-tables-are-copied-where-they-are-read }

Una tabla que no nombra ninguna región puede copiarse en todas las regiones. Cuando su ajuste `replicate` pide una copia, la región a la que se conectó quien lee construye una en su propio almacén. Para las vistas materializadas que no nombran ninguna región, cada región construye su propia copia en su almacenamiento de vistas.

Cada región construye las vistas materializadas como el administrador de la organización que actúa en esa región. Así, la copia de cada región contiene solo lo que puede ver un administrador allí.

## Por qué usar regiones {: #why-use-regions }

### Rendimiento {: #performance }

Para el rendimiento, no declare reglas entre regiones. El modelo es el mismo que para una sola región; la asignación de región decide dónde ocurre el trabajo.

- **Latencia.** Quienes leen se conectan a la región cercana; su motor y sus copias locales responden con rapidez.
- **Actualidad.** Una tabla asignada donde cambia se actualiza allí, cerca de su origen.
- **Adecuación del motor.** Cada región ejecuta su propio motor. Ajústelo a su centro de datos y a su perfil de hardware.
- **Escala.** Dos regiones idénticas en centros de datos distintos, sin ninguna tabla asignada, atienden cada una a los usuarios más cercanos y se reparten la carga.

**Ejemplo: dos regiones idénticas.** Declare `east` en US-East-1 y `west` en US-West-2, ambas ejecutando Trino sobre almacenamiento de objetos. Cada región atiende a quienes leen más cerca de ella. Construye sus propias copias y guarda en caché sus respuestas. Hay un solo calendario de actualización; ambas regiones empiezan a actualizar según él, pero sus motores pueden no terminar al mismo tiempo. En un momento dado no se garantiza que las dos estén en el mismo estado; quien se mueve de una región a la otra puede ver datos de una frescura distinta. La conmutación por error entre regiones es tarea del balanceador de carga.

### Coste {: #cost }

Las regiones de coste tampoco llevan reglas entre regiones. Mantenga una región en sus instalaciones para las tablas y quienes leen que viven allí, y ejecute otra en la nube para el resto. O ejecute un motor grande en una región para trabajo pesado ocasional y uno pequeño en otra para las lecturas cotidianas; quienes leen eligen según la dirección de datos a la que se conectan. Asignar una tabla grande a una región evita copiarla en todas partes. Quienes leen en otras regiones reciben solo sus filas filtradas de la réplica de origen.

### Soberanía {: #sovereignty }

Las regiones de soberanía sí llevan reglas entre regiones. Una filial asigna sus tablas a su propia región, manteniéndolas procesadas y almacenadas en su propia infraestructura. Lo que lee el resto del grupo lo controlan reglas ordinarias de filas y columnas escritas sobre atributos que dicen dónde está quien lee, o el nodo que hace el trabajo.

`current_setting('provisa.region')` es la región del nodo que responde a la solicitud, cuando la plataforma declara regiones. Un filtro de filas escrito sobre ella mantiene las filas de una región en esa región.

El atributo `region` de un miembro hace que tenga los roles derivados `region` y `region__<value>`. Una máscara o una entrada de concesión puede exigir `analyst+region__eu`. El propio trabajo en segundo plano de un nodo lleva su región del mismo modo. Consulte [Roles: concedidos, derivados y meta](security.md#roles-granted-derived-and-meta).

Para una tabla asignada, los datos personales se almacenan y procesan en la región de origen, y quien lee en otro lugar recibe solo lo que permiten sus reglas, filtrado en origen. Para una vista sin región, la copia de cada región contiene lo que puede ver un administrador en esa región. Las copias pueden diferir. Los datos permitidos en una jurisdicción pueden no poder conservarse en otra; la copia de la región de la UE de una vista agregada puede devolver legítimamente cifras distintas de las de la región de EE. UU.

## Quién puede asignar una tabla {: #who-may-home-a-table }

Cambiar la región de origen de cualquier objeto registrado requiere el derecho `data_residency`, además de ser propietario del objeto a través de su dominio. La concesión enumera las regiones de la organización a las que se aplica, y si también cubre "sin región". Un traslado entre dos regiones concretas necesita una concesión que cubra ambas, y un guardado fuera de la concesión se rechaza nombrando el valor que no cubre.

El derecho solo existe cuando la plataforma declara regiones. La propiedad del dominio sigue decidiendo quién puede editar todo lo demás del objeto. Una región no confiere ningún derecho propio; una organización que quiere que las tablas de una región las gestione la gente de esa región les da dominios propios.

También puede poner una tabla o vista en **borrador**. Un borrador está fuera de servicio y no se ofrece a ningún lector. Una tabla registrada desde la administración empieza como borrador. La vista previa se ejecuta en la región de origen de la tabla. Las tablas sin región se previsualizan donde esté el responsable. La copia que deposita esa vista previa se queda en esa región, lista para la publicación de la tabla. Cuando cambia la región de una tabla, toda copia que otra región construyó antes del cambio se retira y se elimina. El borrador da a un traslado entre regiones un hueco limpio. La parte de la primera región la pone en borrador. El titular de la segunda región la reclama estableciendo su región, y la tabla no se sirve en ningún sitio entretanto.

Consulte también la [demo de dos regiones](regions-demo.md).
