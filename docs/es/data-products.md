# Productos de datos {: #data-products }

Un producto de datos es un conjunto con nombre y propietario de tablas publicadas juntas para su consumo. Es la unidad que el catálogo expone a los consumidores, un conjunto curado de tablas que un dominio ha declarado listo. Los campos siguen el vocabulario de ODPS (Open Data Product Standard) donde Provisa ya tiene la fuente de verdad.

## Regla de propiedad de dominio {: #domain-ownership-rule }

Cada producto de datos pertenece exactamente a un dominio (`domain_id` es un campo obligatorio). Una tabla puede unirse a un producto de datos solo cuando ambos comparten el mismo `domain_id`. La interfaz limita el selector de tablas al dominio del producto; el backend rechaza un miembro cuyo dominio no coincida con el del producto cuando se guardan los miembros del producto.

Un producto que necesita datos de otro dominio debe traer esos datos como una vista de dominio primero y luego incluir la vista como miembro.

## Puertos de salida {: #output-ports }

Las tablas y comandos que son miembros de un producto de datos son sus **puertos de salida**, la superficie consultable que ven los consumidores. La pertenencia es de muchos a muchos: una tabla, vista o comando puede pertenecer a cualquier número de productos de su dominio, y un producto a cualquier número de miembros. Los miembros se añaden y se quitan solo en el producto: con la mutación `setDataProductMembers` (o las listas `tables` y `commands` del producto en la configuración). La página propia de una tabla lista los productos a los que pertenece, de solo lectura.

## Ofertas {: #offers }

El acceso a un producto de datos se da mediante ofertas. Un producto empieza con una oferta, `default`: el rol `viewer`, los datos completos, con resultados de calidad de datos y sin perfiles. No está marcada como abierta. Cualquier otra oferta la añade el propietario.

Cada oferta tiene:

| Campo | Notas |
| --- | --- |
| `name` | Único dentro del producto |
| `role_id` | El rol que otorgan los permisos al aceptar la oferta. Debe ser un rol que el propietario pueda otorgar: uno al que llega su lista de derechos `roles`, a través de un rol con el que actúa que tenga `assign_entitlements` o `user_management`. Guardar cualquier otro rol se rechaza |
| `data_level` | `full` (los conjuntos de datos del producto), `sample` (una o más vistas existentes sobre los conjuntos de datos, nombradas en `sample_views`, que juntas leen todos los conjuntos de datos y nada más) o `synthetic` (todo conjunto de datos debe tener un profiler) |
| `dq_results` | Si se incluyen los resultados de calidad de datos del producto |
| `profiles` | Si se incluyen los perfiles de los conjuntos de datos. Una oferta sintética no tiene ninguno |
| `open` | Solo se permite cuando los datos ya son públicos: el rol es uno que heredan todos los roles de la organización, lee todos los conjuntos de datos y ningún permiso suyo deja un conjunto de datos fuera. Marcar una oferta como abierta en cualquier otro caso se rechaza, indicando qué no es público. Una oferta abierta no es una solicitud: la API informa `query_now` para ella |
| `duration_days` | Cuánto dura lo que otorga aceptar; ninguno significa sin fin |

Los conjuntos de datos de un producto son sus tablas y vistas miembro. Una tabla de comprobación que posee el producto contiene sus resultados de calidad de datos y no es un conjunto de datos.

### Pujas {: #bids }

Un solicitante con sesión iniciada puja por una oferta e indica un propósito. Provisa no decide la puja: la puja dispara el hook de solicitud saliente, y quien lo recibe decide. Si la oferta cambia después de la puja, aceptarla se rechaza y el solicitante puja de nuevo. Rechazar indica un motivo. Un solicitante puede retirar una puja pendiente o cancelar una aceptada; ambas son una cancelación, enviada a través del mismo hook.

### Hooks de solicitud {: #request-hooks }

El hook de solicitud de la organización es una URL y un secreto, que se establecen en `PUT /admin/data-products/request-hook`. El secreto se almacena tal como se introduce, ya sea un valor o una referencia como `${secret:NAME}`, y se resuelve cuando se usa, como cualquier otra credencial. Una respuesta indica solo si el secreto está definido; nunca lo devuelve. Cada solicitud se envía a él como JSON, firmada en `X-Provisa-Signature` (`sha256=` y el HMAC-SHA256 hexadecimal del cuerpo con el secreto), con su id como `Idempotency-Key`:

```json
{"id": "…", "kind": "bid", "requester": "u1", "product": "c360",
 "offer": {"name": "default", "role": "viewer", "data_level": "full", "sample_views": [],
           "dq_results": true, "profiles": false, "duration_days": null},
 "contracts": {"sales.orders": "1.0.0"}, "purpose": "churn study"}
```

Una cancelación lleva los términos y el `purpose` de la puja, `"kind": "cancel"`, su propio `reason` y el id de la solicitud que cancela en `cancels`.

Sin hook configurado y sin un proveedor de identidad que mantenga el acceso, una solicitud llega a la cola propia del producto: el rol propietario la acepta o la rechaza allí, y una cancelación se aplica de inmediato. Donde el proveedor de identidad mantiene el acceso (`auth.assignments_source: claims`), una solicitud sin hook configurado se rechaza.

La decisión vuelve a través de `POST /admin/data-products/decisions`: `request_id`, `outcome` (`accepted` o `declined`), `decider`, `decided_at` y, para un rechazo, `reason`. Quien llama tiene la sesión iniciada y decide como sí mismo, como el rol propietario del producto. Una decisión se rechaza cuando no corresponde a ninguna solicitud pendiente o cuando quien decide no puede otorgar el rol de la oferta. La misma decisión enviada de nuevo se responde con la solicitud tal como está.

Donde Provisa mantiene el acceso, una puja aceptada es una concesión de administración ordinaria de exactamente lo pujado, atribuida a quien decidió. Asigna el rol, o vuelve a otorgar un rol que el solicitante ya tiene, y añade entradas a la lista de derechos `tables` del solicitante para ese rol: los conjuntos de datos (o, para una muestra, solo las vistas, nunca las tablas que hay debajo), más los resultados de calidad de datos y los perfiles cuando la oferta los incluye. Un solicitante que no tenía el rol lo recibe restringido a esas entradas.

Con una duración, las entradas terminan transcurrida esta, y también una concesión de rol que hizo la aceptación. Un rol otorgado de nuevo termina en la última de las caducidades que lo otorgaron, y ningún fin es posterior a ninguna fecha. El resumen de una oferta indica cualquier ampliación que supondría aceptarla, por ejemplo «extends your viewer role from 21 Nov 2026 to no end date».

Una cancelación aceptada quita lo que añadió la concesión de la puja por sí sola: sus entradas, con su caducidad, y el rol si la concesión lo creó. No devuelve una fecha ampliada. Donde el proveedor de identidad mantiene el acceso, una decisión solo actualiza el estado de la solicitud.

Una oferta abierta cuyos datos dejan de ser públicos se lista para revisión (`review`). Aceptar una oferta sintética se rechaza por ahora, porque todavía ninguna lectura sirve a un rol los datos sintéticos del producto.

### Solicitudes de roles y columnas {: #role-and-column-requests }

En **Admin > Requests**, **Request access** pide un rol nuevo, lectura sobre columnas, o ambas cosas en un solo formulario. Las columnas que puede nombrar quien solicita son las que le lista el catálogo.

- Una solicitud de un rol nuevo va a quienes tienen `user_management`. Aceptarla crea el rol y lo asigna a quien lo solicitó. El rol no lee nada hasta que se le conceden columnas.
- Una solicitud de columnas va a los stewards de datos del dominio de las columnas, una solicitud por dominio. Aceptarla añade el rol a los lectores de esas columnas. Un dominio sin steward de datos se rechaza.
- Las solicitudes de columnas enviadas con un rol nuevo se retienen hasta que se acepta ese rol. Rechazar o retirar la solicitud del rol les pone fin.

Con un hook de solicitudes configurado, ambas se le envían como `"kind": "role"` y `"kind": "columns"`, y sus decisiones vuelven por el mismo endpoint de decisión. Una solicitud retenida se envía cuando se libera.

Quien decide una solicitud de columnas o una puja ve hasta dónde llega su rol: las personas que lo tienen y las reglas que lo asignan. Puede rechazarla porque el rol es demasiado amplio. A quien solicitó se le ofrece entonces una solicitud de rol rellena con las mismas columnas.

## Contratos {: #contracts }

Los contratos se derivan de las ofertas. Para cada oferta, cada conjunto de datos tiene un contrato ODCS, los términos de la oferta aplicados a ese conjunto de datos:

- su esquema son las columnas del conjunto de datos tal como las lee el rol de la oferta: una columna que el rol no lee se deja fuera, y una columna enmascarada se declara como enmascarada;
- sus reglas de filas se declaran con palabras (la descripción de cada regla);
- su nivel de datos: el conjunto de datos completo, las vistas de muestra de la oferta sobre él, o sintético;
- las promesas de calidad de datos del producto se declaran siempre, y la oferta indica si sus resultados se pueden leer;
- las tablas de perfil del conjunto de datos se listan cuando la oferta incluye perfiles.

Lo que comparten todos los contratos de un producto se escribe una sola vez en el producto: su propietario, su descripción (`purpose`, `usage`, `limitations`), `freshness` (segundos que una lectura puede ir por detrás de su origen; sin él, se aplica la frescura de caché propia de cada conjunto de datos) y el soporte.

Los contratos de una oferta se derivan de nuevo cada vez que se guarda la oferta. Un contrato cuyos términos cambiaron toma su siguiente versión: un cambio incompatible (una columna quitada o enmascarada, una regla de filas añadida, menos datos, resultados de calidad de datos o perfiles retirados, una duración más corta, una limitación modificada) toma la siguiente versión mayor, y cualquier otro cambio la siguiente menor. Cada versión se conserva con sus diferencias respecto a la anterior.

Los contratos de oferta reemplazan a los contratos por tabla escritos a mano.

La exportación ODPS escribe un puerto de salida por oferta y conjunto de datos, versionado por el contrato de esa oferta y que lo nombra, y lista las ofertas en `customProperties` (`offers`). Cada contrato se sirve en `/data-products/{id}/offers/{offer}/contracts/{source.schema.table}.yaml`, y sus versiones en `.../versions.json`. Cada campo de un contrato nombra su término fundamentado, y los términos que alcanza el producto se sirven como una ontología Apache Ossie en `/data-products/{id}/ontology.ossie.yaml` (véase [Términos fundamentados](metadata-export.md#grounded-terms)).

## API de ofertas {: #offers-api }

| Método y ruta | Quién | Qué |
| --- | --- | --- |
| `GET /admin/data-products/{id}/offers` | `data_product_read` | Las ofertas, cada una con sus contratos y el resumen de ampliación de quien llama |
| `GET /admin/data-products/{id}/grantable-roles` | `data_product_rw` en el dominio | Los roles que quien llama puede poner en una oferta |
| `POST /admin/data-products/{id}/offers`, `PUT .../offers/{offer_id}`, `DELETE .../offers/{offer_id}` | `data_product_rw` en el dominio, y las reglas de filas del producto | Añadir, cambiar o quitar una oferta. Quitar una rechaza sus pujas pendientes |
| `POST /admin/data-products/{id}/offers/{offer_id}/bids` | un solicitante con sesión iniciada | Pujar, indicando `purpose`; dispara el hook de solicitud. Se rechaza para una oferta abierta (`query_now`) |
| `GET /admin/data-products/{id}/bids` | el rol propietario ve todas las pujas, cualquier otro las suyas | Las pujas, de la más reciente a la más antigua |
| `POST /admin/data-products/{id}/bids/{bid_id}/accept`, `.../decline` (con `reason`) | `data_product_read` y el rol propietario del producto | Decidir una puja en la cola local, mediante el hook de decisión |
| `POST /admin/data-products/{id}/bids/{bid_id}/withdraw`, `.../cancel` (con `reason`) | `data_product_read`, como el solicitante | Cancelar una puja pendiente o una aceptada |
| `POST /admin/data-products/decisions` | `data_product_read` y el rol propietario del producto | El hook de decisión |
| `GET`, `PUT /admin/data-products/request-hook` | ajustes de la organización | El hook de solicitud de la organización |
| `GET /admin/data-products/{id}/profiles` | `data_product_read` | El último perfil de cada conjunto de datos, depurado para el rol de quien llama: una columna enmascarada o etiquetada como PII muestra su tipo, su tasa de nulos y su cuenta de valores distintos, y ningún valor |

## Secciones del panel de detalle {: #detail-panel-sections }

Al abrir un producto de datos en la interfaz de administración se muestran estos paneles:

| Panel | Qué muestra |
| --- | --- |
| Output Ports | Tablas miembro y sus columnas; comandos miembro; consultas de ejemplo (GraphQL, SQL, Cypher, gRPC, JSON:API, REST) |
| Contracts | Las ofertas del producto, cada una abierta al contrato que da sobre cada conjunto de datos |
| Related Terms | Términos del glosario vinculados a las tablas miembro del producto |
| Related Tables | Tablas accesibles desde las tablas miembro a través de relaciones aprobadas pero que aún no forman parte del producto |
| Relationships | Relaciones aprobadas entre las tablas miembro de este producto |
| Lineage | Grafo de linaje de columnas que muestra las tablas miembro como punto final publicado más cada tabla ascendente. Requiere la capacidad `view_governance` |
| Input Ports | Entradas a un salto → transformación → salidas derivadas del linaje. Requiere `view_governance` |
| Data Quality | Tablas de comprobación cuyos contratos analizan los puertos de salida de este producto; una fila por comprobación por ejecución. Incluye un modal de reglas y la visualización de etiquetas PII |

## Exportación de metadatos {: #metadata-export }

Solo las tablas asignadas a un producto se publican en catálogos externos de forma predeterminada. `build_snapshot` aplica un filtro `data_products_only`, que retiene las tablas no asignadas junto con sus aristas de relación, aristas de linaje y etiquetas de gobierno. Los orígenes y dominios siempre se publican independientemente.

Un producto sin miembros exportados no se publica: una ficha vacía afirmaría que existe un producto sin nada detrás.

Solo los catálogos con un concepto nativo de producto de datos lo publican como entidad propia; el resto publica las tablas miembro (ya filtradas) sin agrupación de producto:

| Catálogo | Publicado como |
| --- | --- |
| Snowflake Horizon | SHARE + ficha de organización (Data Product nativo); `publish=false` lo mantiene como DRAFT, `publish=true` lo pone en activo. El diccionario de datos de la ficha cubre cada miembro y columna; los primeros cinco miembros se destacan y las columnas enmascaradas se ocultan en la vista previa |
| BigQuery Analytics Hub | Ficha de Analytics Hub (nativo) |
| OpenMetadata | Entidad `DataProduct` (nativa) |
| DataHub | Entidad URN `dataProduct` nativa con sus propios aspectos de propiedades/propiedad |
| Collibra | Activo de tipo de comunidad `Data Product`, relacionado con las tablas miembro |
| Apache Atlas | typedef personalizado `provisa_data_product` con mejor esfuerzo, porque Atlas no tiene tipo nativo de producto de datos |
| Atlan | Suposición de typedef personalizado `DataProduct` con mejor esfuerzo, porque Atlan no tiene un tipo estable documentado para esto |
| OpenLineage | No es una ficha. Las tablas miembro llevan una faceta personalizada `provisa_data_product` que nombra el producto |

## Campos {: #fields }

| Campo | Obligatorio | Notas |
| --- | --- | --- |
| `id` | Sí | Identificador estable legible por máquina, p. ej. `customer_360` |
| `domain_id` | Sí | Dominio propietario; la regla de pertenencia se aplica sobre este campo |
| `name` | Sí | Nombre para mostrar |
| `owner_role` | No | Rol responsable de este producto; distinto del steward del dominio. Nombrar aquí un rol le permite editar los productos que lo nombran (véanse las [reglas de filas](security.md#a-rules-rights)) |
| `team_role` | No | Rol cuyos miembros forman el equipo de trabajo cotidiano; se resuelve en individuos |
| `purpose` | No | Qué publica este producto y por qué |
| `limitations` | No | Restricciones, advertencias o exclusiones conocidas |
| `usage` | No | Cómo consumir este producto |
| `version` | No | p. ej. `1.2.0` |
| `status` | No | `draft`, `live`, `deprecated` o `retired`; por defecto `draft` |
| `support` | No | Orientación de soporte en texto libre |
| `support_contact` | No | Correo electrónico o URL; requerido por los manifiestos de ficha de organización del Catálogo Snowflake Horizon |
| `publish` | No | `true` para publicar fichas del Catálogo Horizon de inmediato; las nuevas fichas son DRAFT por defecto |
| `custom_properties` | No | Metadatos clave-valor arbitrarios no cubiertos por los campos estándar |
| `freshness` | No | Segundos que una lectura puede ir por detrás de su origen, prometidos por todos los contratos del producto |
