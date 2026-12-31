# Resolución de entidades y datos maestros {: #entity-resolution-and-master-data }

Salesforce llama a una empresa Acme Corp. Su ERP la llama ACME Holdings. La resolución de entidades decide que son una sola empresa y da a ambos registros una sola clave, de modo que una consulta pueda ir de un sistema al otro.

Provisa incluye resolución de entidades basada en reglas con controles limitados para el steward. Es completa por sí sola: no necesita ningún sistema externo de gestión de datos maestros (MDM) para resolver entidades, consultarlas o publicar registros maestros. Si ya tiene uno, traduce sus decisiones a [una tabla](#the-canonical-mdm-crosswalk-table) y Provisa las usa primero.

Una entidad se crea a partir de un término del glosario. La página [Ontología](ontology.md#entity-settings) es la referencia de su configuración, y [GLEIF y Wikidata](entities-gleif-wikidata.md) construye una a partir de registros públicos.

## Las tablas que construye Provisa {: #the-tables-provisa-builds }

Tome una entidad llamada `company`, alimentada por una tabla `accounts` del dominio `crm` y una tabla `vendors` del dominio `erp`. El dominio `sales` ha adoptado sus registros maestros.

![Modelo de entidad: las tablas accounts y vendors alimentan cada una la tabla de vínculos de su dominio, ambas tablas de vínculos se unen al hub company por hub_key, la tabla de valores se une al hub por hub_key, y las tablas de vínculos se unen al registro maestro y a la vista adoptada a partir de él por el mismo hub_key. Una tabla de crosswalk de MDM canónica opcional, dibujada con trazos, alimenta las tablas de vínculos](images/entity-model.svg)

| Tabla | Nombre | Qué contiene |
| --- | --- | --- |
| Tablas de origen | El suyo propio | Sus registros. Provisa los lee y no cambia nada en ellos. |
| Tabla de vínculos, una por dominio | `<domain>_entity_links`, en ese dominio | Una fila por cada nombre, identificador o clave por el que se empareja un registro de origen, con el `hub_key` de su registro |
| Hub, uno por entidad | El nombre de la entidad, en el dominio Entidades | Una fila y un `hub_key` por cada cosa real |
| Tabla de valores, una por entidad | `<entity>__values`, en el dominio Entidades | Los nombres, identificadores y valores de atributo que se conservan para cada fila del hub, y las tablas de origen con una fila emparejada con ella |
| Registro maestro, uno por entidad | `<entity>__golden`, en el dominio Entidades | Una fila por registro en servicio, con sus orígenes y una columna por cada tipo de identificador y cada atributo. Es una vista del hub y de la tabla de valores y no almacena nada |
| Registros maestros adoptados | El nombre que usted les dé, en el dominio que los adopta | Las mismas filas, almacenadas en una vista materializada propiedad del dominio |
| Tabla de crosswalk de MDM canónica, solo con un MDM externo | Su vista o tabla, en su dominio | Las decisiones del MDM: qué registros de origen son la misma cosa |

El hub y el registro maestro son cosas distintas. El hub tiene una fila por cada cosa real y dice que existe. El registro maestro son los valores elegidos para esa cosa.

Un dominio cuyas [relaciones](ontology.md#relationship-kinds) conectan los registros de una entidad con los de otra recibe además `<domain>_entity_edges`. Cada una de sus filas une dos claves del hub.

La tabla de vínculos es la unión entre sus registros y todo lo demás. Su `hub_key` llega al hub, y la misma clave llega al registro maestro:

```sql
SELECT a.id, a.name, g.display_name
FROM "crm"."accounts" AS a
JOIN "crm"."crm_entity_links" AS l
  ON l.entity = 'company'
  AND l.source_ref = 'accounts.name'
  AND l.raw_value = a.name
  AND l.match IN ('exact', 'name')
JOIN "entities"."company__golden" AS g ON g.hub_key = l.hub_key
ORDER BY a.id
```

`source_ref` nombra la columna de la que se leyó un vínculo. La condición sobre `match` conserva los vínculos que hicieron que un registro formara parte de la entidad, porque la tabla también lista coincidencias cercanas que no lo hicieron.

La unión es por valor. Si dos cuentas comparten un nombre pero pertenecen a registros distintos, una unión por el nombre devuelve ambos registros para cada cuenta. Cuando una tabla tiene una columna de identificador que alimenta la entidad, una por esa columna en su lugar, como hace la propia relación de Provisa de la tabla al hub.

Todas ellas son tablas gobernadas corrientes. Siguen sus derechos de dominio y de tabla, y un valor leído de una fuente que usted no puede ver por completo se le oculta.

### Relaciones con el registro maestro {: #relationships-to-the-golden-record }

Provisa relaciona cada tabla de origen con el hub y con el registro maestro a través de la tabla de vínculos, y relaciona el hub con el registro maestro. Cada relación tiene su inversa. GraphQL, Cypher y SPARQL las siguen como a cualquier otra:

```cypher
MATCH (a:Crm:Accounts)-[:IS_COMPANY_GOLDEN]->(g) RETURN a.name, g.displayName
```

La consulta SQL que se abre desde la relación de una tabla de origen con el hub o con el registro maestro nombra sus columnas:

- las columnas de la fila de origen;
- `rung`, `match`, `score` y `seen_at` de la tabla de vínculos, que dicen cómo coincidió la fila;
- las columnas del registro maestro, cada una con el prefijo `golden_`, como `golden_email`;
- `first_seen`, `last_seen` y `retired` del hub.

Las columnas maestras están vacías para una fila cuyo registro está retirado o excluido. Las columnas del hub siguen mostrando sus fechas y si está retirado.

La columna `sources` del registro maestro lista las tablas que tienen una fila emparejada con el registro, como `accounts, vendors`. Una tabla se lista aunque no se haya elegido ninguno de sus valores. Un documento que solo menciona la entidad no se lista. En `<entity>__golden` cada lector ve solo las tablas de las que puede leer una columna vinculada. Una vista adoptada almacena la lista completa, así que su propietario decide quién puede leer esa columna.

Un rol ve una relación solo cuando puede leer ambos extremos y la tabla de vínculos, y a través del registro maestro solo lee los nombres y valores que puede leer en el hub y en la tabla de valores.

## Cómo coinciden los registros {: #how-records-match }

Provisa prueba primero la evidencia más fuerte. Un paso posterior puede añadir un registro sin coincidencia a un grupo, pero nunca une dos grupos que formó un paso anterior.

1. **Relaciones de identidad.** Dos filas unidas por una [relación de identidad](ontology.md#relationship-kinds) confirmada son un solo registro. Las filas de una [tabla de crosswalk de MDM canónica](#the-canonical-mdm-crosswalk-table) se aplican aquí también.
2. **Identificadores.** Los valores iguales de un mismo tipo, como un LEI o una dirección de correo electrónico, coinciden exactamente.
3. **Nombres y alias.** Los nombres se comparan tras quitar mayúsculas, puntuación, acentos y sufijos legales. «Acme Corp» y «ACME, Inc.» se convierten ambos en `acme`. Un alias se empareja como el nombre al que representa.

Alguna evidencia es demasiado débil para fusionar por ella. Fije un umbral de coincidencia aproximada y los nombres similares se puntúan y se listan; fije un umbral de nombre común y un nombre que comparten demasiadas filas también se lista. Una relación de identidad que nadie ha confirmado también produce solo candidatos puntuados. Ninguno de ellos se fusiona nunca. Los stewards ven los nombres similares en la pestaña **Revisión de alias**, y aceptar uno lo convierte en alias.

Los identificadores distintos mantienen separados los registros. Cuando dos registros de un dominio tienen valores distintos del mismo tipo de identificador, permanecen separados compartan lo que compartan, incluido un id maestro. **Estado del contexto** lista cada par en **Conflictos de identificadores**.

Cada vínculo conserva en su columna `rung` la evidencia que lo colocó:

| `rung` | El vínculo lo colocó |
| --- | --- |
| `locator` | Una relación de identidad o la tabla de crosswalk de MDM canónica |
| `identifier` | Un identificador igual |
| `key` | La clave autoritativa de una [entidad con clave](ontology.md#resolved-and-keyed-entities) |
| `name` | Un nombre o alias |
| `probabilistic` | Solo una puntuación. El vínculo es un candidato y no se fusionó nada |
| `unresolved` | Nada. El registro está solo, o sin coincidencia en una entidad cerrada |

## Qué controla un steward {: #what-a-steward-controls }

El gobierno de entidades de Provisa es limitado. Cubre las reglas que deciden una coincidencia y se queda corto respecto a lo que se espera de un MDM.

| Un steward puede | Efecto |
| --- | --- |
| Confirmar qué columnas son nombres e [identificadores](ontology.md#identifier-kinds-and-foreign-keys) | Solo se emparejan las columnas confirmadas |
| Confirmar [relaciones de identidad](ontology.md#relationship-kinds) | Las filas que unen se convierten en un solo registro |
| Clasificar [fuentes canónicas](ontology.md#closed-entities-and-canonical-sources) | La fuente mejor clasificada vinculada a un registro le da su nombre |
| Cerrar una entidad | Solo las fuentes canónicas crean registros. Las demás filas se vinculan a uno o quedan sin coincidencia |
| Añadir [alias](ontology.md#alias-columns), y nombres que nunca coinciden | La siguiente actualización los aplica |
| Excluir un vínculo o un registro entero | Queda fuera en cada actualización hasta que se revierta la exclusión |

La pestaña **Coincidencia** de la entidad lista sus exclusiones y las revierte. Una exclusión se crea mediante la API de administración, o aprobando una solicitud que un cliente de IA hizo por MCP.

**Actualizar desde 0.1.0-alpha.521 o anterior.** Esas versiones generaban `hub_key` a partir del propio valor del registro. Ahora las claves son aleatorias, así que una decisión guardada contra una clave antigua no coincide con ningún registro, y Provisa la elimina la primera vez que arranca tras la actualización. Pierde los vínculos y registros excluidos, las relaciones excluidas entre registros y las decisiones sobre dónde menciona un texto un registro. Lo que había excluido vuelve en la siguiente actualización. Antes de actualizar, anote las exclusiones de la pestaña **Coincidencia** de cada entidad y vuelva a crearlas después.

Faltan algunas cosas que podría esperar de un MDM:

- Las coincidencias no se aprueban una a una. Las reglas se aplican a cada registro en cada actualización.
- Nadie escribe a mano un registro maestro. Cada valor maestro se lee de una fuente y lo elige una regla.
- `hub_key` no es un id maestro con historial de fusiones. Es un valor aleatorio que Provisa genera para el registro y conserva entre actualizaciones. Un registro todavía puede recibir otra clave cuando se fusiona con otro o gana un valor. Úselo para unir, pero no lo guarde en otro sistema como id permanente. Cuando dos registros pasan a ser uno, la fila del hub que deja de usarse se marca como `retired`.
- No se escribe nada de vuelta en sus sistemas de origen.

Si necesita esas cosas, ejecute un MDM y deje que Provisa lo lea.

## Con un MDM externo {: #with-an-external-mdm }

Integrar un MDM externo significa traducir sus tablas de crosswalk a la tabla de crosswalk canónica de Provisa. Provisa la usa para construir las tablas de vínculos, que conectan cada registro de origen con su registro del hub. Eso le da un único modelo vinculado entre sus fuentes. Provisa puede ayudar a escribir la traducción, pero no siempre.

Registre la base de datos del MDM como fuente igual que cualquier otra. Provisa la lee y nunca escribe en ella.

### La tabla de crosswalk de MDM canónica {: #the-canonical-mdm-crosswalk-table }

La tabla de crosswalk de MDM canónica tiene una fila por cada registro de origen que conoce el MDM. Las filas con los mismos `entity` y `master_id` son un solo registro.

| Columna | Qué contiene |
| --- | --- |
| `entity` | El nombre de la entidad, como `company` |
| `master_id` | El id del MDM para la cosa real |
| `source` | El id de la fuente en la que está el registro, o `__derived__` para un registro de una vista |
| `table` | El nombre de la tabla, tal como lo escribe en SQL |
| `columns` | Las columnas que identifican la fila, como un array JSON de nombres |
| `keys` | Sus valores en el mismo orden, como un array JSON |

Normalmente se escribe como una vista sobre el crosswalk propio del MDM. En la página **Tablas**, abra la vista, edítela y active **Asignación de MDM** en su sección **API**. En `config.yaml`, ponga `mdm_mapping: true` en la vista. Provisa comprueba las columnas al guardar y nombra las que faltan.

Puede marcar más de una tabla, por ejemplo una por MDM. No se declara nada en la entidad: cada tabla marcada se lee para cada entidad que nombran sus filas.

`columns` puede nombrar cualquier columna que identifique una fila, no solo la clave de la tabla. Cada clave se compara según el tipo de su columna, así que `1007` y `"1007"` encuentran la misma fila de una columna entera. Una clave que es `null` no coincide con nada.

Escriba las claves de texto con los propios caracteres. Dentro de una cadena, solo `\"`, `\\` y `\/` se leen como secuencias de escape, y una fila que usa `\n` o `\u00e9` no se aplica.

### Dejar que el descubrimiento escriba la vista {: #let-discovery-write-the-view }

Primero cree la entidad, con dos o más tablas que la alimenten, y registre la tabla de crosswalk del MDM. Después abra **Relaciones**, pulse **Descubrir** y ejecútelo sobre los dominios que las contienen.

Encima de las sugerencias de la ejecución, Provisa nombra cada tabla que parece la tabla de crosswalk de un MDM externo. Se guía por las claves de la tabla, no por su nombre. Deben cumplirse tres cosas:

- sus claves pertenecen al menos a dos tablas que alimentan la entidad
- cada clave aparece aproximadamente una vez
- los registros que empareja coinciden en un nombre o un identificador

Una lista de pedidos, o de empresas y sus matrices, no pasa. Tampoco una tabla cuyas claves están cifradas con hash o son aleatorias, porque no coinciden con ningún registro.

Pulse **Revisar la vista** para ver:

- cómo se leen las claves de cada sistema, con un ejemplo. Provisa maneja ceros a la izquierda, un texto fijo delante, varias columnas de clave en un solo texto y el nombre del sistema escrito en la clave
- el SQL, que puede editar
- cuántas filas encuentran su registro, y muestras de las que no
- los sistemas del MDM que no están asignados a ninguna tabla de la entidad

Si las claves de un sistema encajan igual de bien en dos tablas, Provisa muestra ambas y usted elige. Si edita el SQL, pulse **Contar de nuevo** antes de crear la vista. **Crear vista** la guarda en el dominio de la tabla del MDM con **Asignación de MDM** activada. La siguiente construcción de la entidad la lee.

### Filas que no se aplican {: #rows-that-are-not-applied }

Provisa nunca adivina. **Estado del contexto** lista cada fila que no pudo aplicar en **Filas del crosswalk de MDM no aplicadas**, con uno de estos motivos:

| Motivo | Qué corregir |
| --- | --- |
| No nombra ninguna entidad en servicio | `entity` está vacío, o no nombra ninguna entidad en servicio, por ejemplo porque está mal escrito |
| Sin id maestro | `master_id` está vacío |
| Ninguna tabla así alimenta la entidad | Ninguna tabla con ese nombre en esa fuente alimenta la entidad |
| No hay tales columnas en la tabla | `columns` no es un array de nombres de columna de la tabla |
| Sus claves no se pueden leer | `keys` no es un array con un valor por cada columna |
| Ninguna fila tiene estas claves | La tabla no contiene tal registro |
| Varias filas tienen estas claves | Las columnas no identifican una sola fila |
| Los MDM no están de acuerdo sobre este registro | Dos tablas marcadas conocen ambas dos registros, y solo una de ellas dice que son el mismo. Ninguna se aplica a esos registros |

Una fila pertenece a la entidad que nombra. Si `entity` está vacío o mal escrito, la fila no pertenece a ninguna y no se aplica. Se lista una vez, bajo la entidad que nombra, o bajo **Sin entidad** cuando `entity` está vacío. Una fila solo se lista tras la actualización de una entidad, así que sin ninguna entidad en servicio no se lista nada.

### Un ejemplo práctico {: #a-worked-example }

Salesforce tiene la cuenta 1007, Acme Corp. NetSuite tiene el proveedor estadounidense 88, ACME Holdings. Son las fuentes `crm` y `erp`. Sus nombres se normalizan a `acme` y `acme holdings`, así que ninguna regla los une. Ambos sistemas tienen también Globex, que coincide por nombre.

```yaml
glossary_terms:
- name: company
  definition: A company we sell to or buy from.
  approve: true
  domains: [crm, erp]
  entity:
    groundings:
    - { table: accounts, column: name, role: name }
    - { table: vendors, column: name, role: name }
    canonical:
    - { table: accounts, column: name }
```

El MDM sabe más. Su propio crosswalk, `mdm.customer_xref`, da a los dos registros de Acme un solo id maestro. Escribe las dos columnas de clave de un proveedor como un solo texto con `|` entre ellas:

| master_id | system | record_key |
| --- | --- | --- |
| M-1 | salesforce | 1007 |
| M-1 | netsuite | US\|88 |

#### Una clave codificada {: #an-encoded-key }

Esta vista divide el texto y nombra las columnas:

```sql
SELECT 'company' AS entity, x.master_id,
       'crm' AS source, 'accounts' AS "table",
       '["id"]' AS "columns",
       '[' || x.record_key || ']' AS "keys"
FROM "mdm"."customer_xref" AS x
WHERE x.system = 'salesforce'
UNION ALL
SELECT 'company', x.master_id,
       'erp', 'vendors',
       '["country","vendor_no"]',
       '["' || split_part(x.record_key, '|', 1) || '",'
            || split_part(x.record_key, '|', 2) || ']'
FROM "mdm"."customer_xref" AS x
WHERE x.system = 'netsuite'
```

Da la tabla de crosswalk de MDM canónica:

| entity | master_id | source | table | columns | keys |
| --- | --- | --- | --- | --- | --- |
| company | M-1 | crm | accounts | ["id"] | [1007] |
| company | M-1 | erp | vendors | ["country","vendor_no"] | ["US",88] |

#### Una clave con hash {: #a-hashed-key }

Algunos MDM almacenan un hash de la clave, aquí en `mdm.customer_xref_hashed`:

| master_id | system | record_hash |
| --- | --- | --- |
| M-1 | netsuite | c507080a1d6b28c7ce037b30381ca208 |

Un hash no se puede convertir de nuevo en la clave. Si sabe cómo lo genera el MDM, genere el mismo hash a partir de sus propias filas y empareje por él. Primero añada una vista, `vendor_hashes`, en el dominio `erp`:

```sql
SELECT v.country, v.vendor_no,
       md5(v.country || '|' || v.vendor_no) AS record_hash
FROM "erp"."vendors" AS v
```

Después registre una relación de `customer_xref_hashed.record_hash` a `vendor_hashes.record_hash`, porque Provisa solo une tablas a lo largo de [relaciones registradas](admin.md#relationship-editor). La vista que marca lee cada clave de `vendor_hashes`:

```sql
SELECT 'company' AS entity, x.master_id,
       'erp' AS source, 'vendors' AS "table",
       '["country","vendor_no"]' AS "columns",
       '["' || v.country || '",' || v.vendor_no || ']' AS "keys"
FROM "mdm"."customer_xref_hashed" AS x
JOIN "erp"."vendor_hashes" AS v ON v.record_hash = x.record_hash
WHERE x.system = 'netsuite'
```

Si no sabe cómo se genera el hash, el MDM tiene que proporcionar las claves. Este es un caso en el que Provisa no puede ayudar a escribir la traducción.

#### Qué cambia {: #what-changes }

Esta consulta lista cada registro de origen con su clave, acortada aquí a ocho caracteres. Las claves del hub son aleatorias, así que las que se muestran abajo son ejemplos y las suyas serán distintas:

```sql
SELECT l.source_ref, l.raw_value AS name, l.rung,
       substring(l.hub_key, 1, 8) AS hub_key, h.display_name
FROM (
  SELECT * FROM "crm"."crm_entity_links"
  UNION ALL
  SELECT * FROM "erp"."erp_entity_links"
) AS l
JOIN "entities"."company" AS h ON h.hub_key = l.hub_key
WHERE l.entity = 'company' AND l.match IN ('exact', 'name')
ORDER BY l.source_ref, l.raw_value
```

Antes de marcar la vista, los dos registros de Acme tienen cada uno una fila del hub:

| source_ref | name | rung | hub_key | display_name |
| --- | --- | --- | --- | --- |
| accounts.name | Acme Corp | unresolved | 0a5fee2c | Acme Corp |
| accounts.name | Globex | name | ec010da3 | Globex |
| vendors.name | ACME Holdings | unresolved | 4de7ab9c | ACME Holdings |
| vendors.name | Globex Inc. | name | ec010da3 | Globex |

Después, comparten una:

| source_ref | name | rung | hub_key | display_name |
| --- | --- | --- | --- | --- |
| accounts.name | Acme Corp | locator | 0a5fee2c | Acme Corp |
| accounts.name | Globex | name | ec010da3 | Globex |
| vendors.name | ACME Holdings | locator | 0a5fee2c | Acme Corp |
| vendors.name | Globex Inc. | name | ec010da3 | Globex |

Dos filas del hub se convirtieron en una. La fila de `acme holdings` sigue en el hub, marcada como `retired`, y la vista del registro maestro la deja fuera. Salesforce es la fuente canónica, así que el registro se llama Acme Corp.

Lo que no cambió importa igual:

- `accounts` y `vendors` contienen lo que contenían antes.
- El modelo tiene los mismos tipos de tabla. El dominio `mdm` recibe una tabla de vínculos como cualquier dominio que alimenta una entidad, y se queda vacía porque una fila del crosswalk es evidencia sobre otros registros.
- `M-1` no es el `hub_key`. Solo dice qué registros van juntos.
- Globex no está en el crosswalk y sigue coincidiendo por nombre.

### Usar los nombres del MDM {: #use-the-mdms-names }

La tabla maestra del MDM contiene los nombres que eligieron sus stewards. Para ponerlos en sus registros maestros, haga que la tabla maestra sea también una fuente de la entidad:

1. Ancle su columna de nombre en la entidad y clasifíquela la primera entre las [fuentes canónicas](ontology.md#closed-entities-and-canonical-sources).
2. Añada a la tabla de crosswalk de MDM canónica una fila por cada registro maestro, con el MDM como su `source`, la tabla maestra como su `table` y el id maestro como `master_id` y como clave.

El registro maestro queda entonces ligado al mismo registro del hub que los registros a los que representa, y les da su nombre. Sus [columnas de alias](ontology.md#alias-columns) funcionan como en cualquier otra fuente.

## Buscar y comprobar un registro {: #find-and-check-a-record }

Abra **Contexto**, luego **Entidades**, y elija una entidad. Su panel se abre en **Registros**, que cuenta los registros de la entidad y las filas de origen que hay detrás. Un steward ve además cuántos alias esperan revisión. **Buscar un registro** busca por nombre, alias o identificador.

La vista del registro se lee de arriba abajo:

- **Registro maestro** muestra cada valor conservado, la columna de la que procede y la regla que lo conservó.
- **Registros de origen** muestra cada fila emparejada con él, con su sistema, tabla y clave y la evidencia que la emparejó. Una coincidencia por la tabla de crosswalk de MDM canónica muestra el id maestro y las claves.
- **Linaje** dibuja la ruta desde esas filas, a través del hub, hasta cada vista de registro maestro.
- **Registros relacionados** dibuja los registros de otras entidades con los que está conectado.

Solo ve las filas y columnas que su rol puede leer. Cada registro tiene su propia dirección, así que puede enviar a alguien un enlace a él.

### Adoptar registros maestros {: #adopt-golden-records }

El hub pertenece al dominio Entidades. Para elaborar informes sobre sus registros, un dominio los adopta con **Adoptar como registros maestros**, y Provisa construye una vista materializada propiedad del dominio. También relaciona la vista con las tablas de origen y el hub de la entidad, en ambos sentidos, y la página de la entidad nombra esas relaciones. Desaparecen cuando se elimina la vista o deja de estar materializada. Las columnas de la vista y los derechos que necesita están en [Registros maestros](ontology.md#golden-records).

### El mapa de entidades {: #the-entity-map }

**Ver ERD**, en la página Entidades, dibuja sus entidades y las relaciones que las conectan. Cada entidad es un cuadro para las tablas que la alimentan, y el botón del cuadro lo expande a ellas. Una tabla que solo hace referencia a una entidad, como un pedido que contiene la clave de un cliente, queda fuera del cuadro, solo con su contorno y unida por una línea discontinua. Elija una entidad para abrir sus registros y fuentes junto al diagrama. Consulte [Mapa de entidades](ontology.md#entity-map).

### Herramientas de entidades para clientes de IA {: #entity-tools-for-ai-clients }

Los clientes de IA llegan a las entidades a través del [servidor MCP](integrations.md#mcp-ai-agents), con el propio rol de quien llama.

| Herramienta | Qué hace |
| --- | --- |
| `list_entities` | Lista las entidades, con sus fuentes y reglas |
| `describe_entity` | Da la definición, las fuentes, los alias y las exclusiones de una entidad |
| `resolve_entity` | Encuentra las claves del hub a las que se resuelve un nombre o identificador, con puntuaciones y motivos |
| `entity_references` | Lista cada valor de origen y mención en texto que hay detrás de una clave del hub |
| `entity_neighbors` | Recorre los registros conectados, con una confianza para cada uno |
| `request_entity_exclusion` | Pide a los stewards de la entidad que excluyan un vínculo o un registro |
| `request_entity_grounding` | Pide a los stewards de una columna que la conviertan en fuente de la entidad |

Un cliente de IA no puede cambiar una entidad. Las dos últimas herramientas generan solicitudes, y un steward las decide.
