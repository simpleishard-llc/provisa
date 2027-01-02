# Ontología {: #ontology }

La ontología es un vocabulario vivo sobre su modelo de datos. Cada columna física se resuelve en un término, y las columnas que tienen el mismo significado comparten un término, por distinto que lo escriban. Cada término puede tener una definición, relaciones tipadas con otros términos, una lista de expertos en la materia y etiquetas como `pii` que lleva cada columna con ese significado.

Es un grafo de conceptos, sus definiciones y las relaciones entre ellos. Provisa lo asigna a las tablas y columnas que contienen los valores, y eso le permite responder preguntas sobre sus datos. Un término es un borrador hasta que un steward lo aprueba, y si alcanza datos se deduce del grafo. La ontología está separada de las métricas. Un término dice qué es un concepto, y una métrica dice cómo se calcula un número.

Ese vocabulario compartido conecta el lenguaje del negocio con los datos físicos. Un cliente de IA que sabe que «customer» nombra cada columna con un identificador de cliente no tiene que adivinar cuál de `cust_id`, `customerId` y `CUSTOMER_KEY` es la correcta. Todas se resuelven en el mismo término, y el término lleva la definición.

## Clases, propiedades y conceptos {: #classes-properties-and-concepts }

Cada término tiene exactamente un rol, derivado de lo que ancla. Usted nunca lo establece.

| Rol | Anclado en | Ejemplo |
| --- | --- | --- |
| **Clase** | Una o más tablas o vistas. Sus instancias son sus filas. | `customer`, que ancla `customers` y `crm_contacts` |
| **Propiedad** | Columnas que no son claves. | `customer email`, que contiene `customers.email` |
| **Concepto** | Nada directamente. Alcanza los datos a través de sus relaciones. | `revenue`, con aristas `PART_OF` desde `order amount` y `refund amount` |

Un término es una cosa u otra. Provisa se niega a anclar una tabla en un término que contiene columnas que no son claves, y se niega a mover una columna que no es clave a un término anclado en tablas. Cada rechazo nombra el término y lo que ya contiene.

### Cada tabla con clave propone una clase {: #every-keyed-table-proposes-a-class }

Cuando se guarda una tabla con clave primaria, Provisa la ancla en un término de clase en borrador con el nombre del concepto de la tabla: `orders` propone `order`, `order_lines` propone `order line`. Las tablas del mismo concepto comparten una clase. Una tabla sin clave primaria no puede ser una clase, y su anclaje se rechaza nombrando la tabla.

Un anclaje que hace usted mismo, en la UI, en la configuración o mediante Polly, es curado. La sincronización nunca lo mueve, y anclar una tabla en un término curado reemplaza su propuesta en borrador. Cuando un concepto ya es una propiedad con columnas que no son claves, sus tablas no reciben propuesta; la ontología las lista en cambio en **Por revisar**.

### Las claves pertenecen a la clase {: #keys-belong-to-the-class }

Una clave primaria no tiene término propio. Cada una de sus columnas, incluidas las partes de una clave compuesta, pone su referencia en la clase de su tabla.

Una clave foránea funciona igual. Cada columna del lado múltiple de una relación declarada pone su referencia en la clase de la tabla de destino, se llame como se llame la columna. `manager_id` en `employees`, que apunta de vuelta a `employees`, va a parar a `employee`; el rol «manager» vive en el nombre de la relación. Una columna sin relación declarada es una propiedad, aunque su nombre coincida con una clase.

Provisa coloca las referencias de clave solo por derivación, cada vez que una tabla se sincroniza, cambia una relación o cambia la clase de una tabla. No puede mover una columna de clave a mano, y el rechazo nombra la columna, su tabla y su clase. Ancle una tabla en otro término y sus claves la siguen de inmediato.

### Columnas identificadoras que reclama una clase {: #identifier-columns-a-class-claims }

Una columna con la etiqueta de identificador nombra una instancia sin ser una clave declarada. `pets.name` es una: el nombre de una mascota identifica a una mascota, aunque dos mascotas puedan compartirlo. Cuando una columna etiquetada no es ni una clave ni una clave foránea, cualquier clase puede reclamarla, desde cualquier tabla.

Dónde cae determina lo que es. En una de las tablas propias de la clase, la columna reclamada es un identificador de la clase. En cualquier otra tabla es una referencia a la clase: `visits.pet_name`, reclamada por `pet`, indica de qué mascota trata una visita. El formulario de edición etiqueta cada una como **Identificador** o **Referencia de identificador**.

Para reclamar una, abra la clase en el formulario de edición y elíjala en **Reclamar columnas identificadoras**, que ofrece solo columnas con la etiqueta de identificador. **Mover a término**, junto a una columna identificadora, ofrece solo clases. Mover a una clase una columna de valor sin etiqueta se rechaza, y el rechazo nombra la clase y sus tablas.

Quite la etiqueta de identificador y la columna deja la clase. Entonces una propiedad puede contenerla.

### La misma entidad en varias tablas {: #the-same-entity-in-several-tables }

Las instancias de tablas distintas son distintas de forma predeterminada. Provisa deriva automáticamente la misma entidad para cualquier relación que sea uno a uno, directa, de tipo identidad, anclada en la misma clase en ambos extremos y unida sobre una clave de cada tabla. Usted confirma el tipo; el hecho de misma entidad se deriva de él.

El detalle de Relaciones muestra la misma entidad como una propiedad derivada de solo lectura. Cuando una relación uno a uno no cumple los requisitos, nombra la condición que falta: una clase distinta en un extremo, o un tipo distinto de identidad.

Una clase anclada en varias tablas que las relaciones de misma entidad no conectan todas se señala en **Por revisar** como *tablas no vinculadas*.

### Entidades cerradas y fuentes canónicas {: #closed-entities-and-canonical-sources }

[Resolución de entidades y datos maestros](entity-resolution.md) explica qué es una entidad, las tablas que Provisa construye para ella, cómo coinciden los registros y cómo encaja un MDM externo. Las secciones desde aquí hasta [Registros maestros](#golden-records) son la referencia de su configuración.

La fila del hub de una entidad reúne las filas que describen una misma cosa en todas sus tablas. Una fuente canónica es un anclaje de nombre o de identificador que usted ordena por rango. El primer anclaje clasificado vinculado a una fila del hub le da su nombre visible y sus identificadores de referencia. Si ninguno está clasificado, el nombre visible sigue la regla de supervivencia de la entidad.

Un rol ve el nombre de una fila del hub solo cuando lee la fuente de la que procede el nombre. Cada construcción registra esa fuente. Un hub construido por una versión anterior de Provisa conserva las fuentes que esa versión registró hasta la siguiente actualización de la entidad, y actualizar Provisa no inicia ninguna. Actualice la entidad tras actualizar Provisa para aplicar las reglas actuales a sus nombres.

Una entidad es **abierta** de forma predeterminada: las filas de cualquier fuente pueden crear una fila del hub. Active **Cerrada** y solo las fuentes canónicas crean filas del hub. Las filas de cualquier otra fuente se vinculan a una fila del hub de una fuente canónica o se listan como sin coincidencia.

[GLEIF y Wikidata](entities-gleif-wikidata.md) muestra ambos registros configurados como fuentes canónicas de una entidad de empresa. La tabla maestra de un MDM se configura [de la misma manera](entity-resolution.md#use-the-mdms-names), y su crosswalk se traduce a la [tabla de crosswalk de MDM canónica](entity-resolution.md#the-canonical-mdm-crosswalk-table).

### Tipos de identificador y claves foráneas {: #identifier-kinds-and-foreign-keys }

Un anclaje toma un rol: nombre, identificador, alias o clave autoritativa. Cualquier otra columna de una tabla en la que está anclada la clase de la entidad es un **Atributo**: su valor se conserva en el registro maestro y nada se empareja por él. **Excluir** no hace ninguna de las dos cosas. Volver a elegir Atributo recupera una columna que se había excluido. Un anclaje de identificador toma además un tipo, como `lei` o `email_address`. Los valores de un mismo tipo coinciden exactamente entre fuentes. Elija un tipo conocido o escriba uno nuevo para crearlo. Una columna entera solo admite un tipo de código numérico.

Una columna que es una clave foránea hacia la propia fila del hub de la entidad no toma ningún rol. La página de la entidad la lista como referencia, a través de la relación que lleva la clave.

### Columnas de alias {: #alias-columns }

Un anclaje de alias contiene otros nombres del nombre en la misma fila. Cada alias se normaliza con las reglas de nombre de la entidad y se compara como un nombre.

- Una columna de matrices de texto se lee como lista: cada elemento es un alias.
- Una columna de texto admite un separador opcional. Cada valor se divide en ese texto exacto, cada fragmento se recorta y se descartan los fragmentos vacíos. Sin separador, cada valor es un alias.

Cuando una tabla aparte empareja cada alias con el nombre al que representa, use en su lugar **Añadir lista de alias** en el formulario de edición de la entidad. Elija la columna canónica y la columna de alias y, opcionalmente, una columna de puntuación con un umbral. Sus filas solo aportan alias y nunca son registros de la entidad.

### Sugerencias de alias {: #alias-suggestions }

La pestaña **Revisión de alias** de la página Entidades lista nombres que pueden ser otros nombres de una entidad, con la mejor puntuación primero. Provisa los sugiere y no aplica ninguno. Proceden de tres lugares:

- el nombre de una fila de origen que la coincidencia aproximada puntuó frente al nombre de otro registro;
- un nombre que el análisis de texto encontró y que se parece al nombre de un registro, cuando su tipo [se resuelve contra](#resolve-against) la entidad;
- un alias que las columnas de alias de la entidad asignan a dos nombres distintos.

La puntuación es la media geométrica de las señales que hay detrás de la sugerencia, de modo que una sola señal débil la hace bajar. Señale la puntuación para verlas.

**Aceptar** convierte el nombre en un alias del nombre canónico que elija, como si lo hubiera escrito usted. A partir de ese momento el analizador de texto también lo busca. **Rechazar** pide un motivo y lo convierte en un nombre que nunca coincide con la entidad en ningún sitio, así que no se vuelve a sugerir. Para deshacer cualquiera de las dos cosas, quite el nombre de los alias de la entidad.

Los stewards del dominio Entidades deciden las sugerencias. Un nombre que solo aparece en dominios que usted no puede leer se cuenta y no se muestra.

### Configuración de entidad {: #entity-settings }

Una entidad no es un objeto aparte. Es un término marcado como entidad. Cualquier término puede serlo, ya sea una clase, una propiedad o un concepto.

La configuración de entidad del término contiene el tipo de la entidad, los roles de anclaje, la fuente autoritativa, los alias y alias negativos, las reglas de normalización, los umbrales y la opción de cerrada. Se almacena y versiona con el término, se exporta con él y lo acompaña a las ramas de entorno y a los paquetes de demostración. En `config.yaml` está bajo la clave `entity:` del término. Retirar o eliminar un término se lleva consigo su configuración de entidad.

#### Entidades resueltas y con clave {: #resolved-and-keyed-entities }

Un término se convierte en entidad en cuanto tiene al menos un anclaje de nombre o de identificador. Esa es una entidad **resuelta**: Provisa empareja registros entre fuentes sobre esos valores, una fila del hub por cada cosa distinta del mundo real.

Una entidad **con clave** no tiene identificador. El steward designa una fuente como autoritativa; su clave primaria pasa a ser la identidad de la entidad, una fila del hub por cada fila de la fuente autoritativa, sin paso de emparejamiento entre fuentes. Otra fuente se une a una entidad con clave solo mediante una relación de identidad con la tabla autoritativa, o mediante un nombre o un identificador igual al de una de sus filas. Las entidades con clave obtienen aristas de entidad a partir de las relaciones entre tablas, como cualquier entidad resuelta.

Estado del contexto cuenta las entidades con clave por separado y nunca las señala como no resueltas ni sospechosas.

### Registros maestros {: #golden-records }

Cada entidad tiene un registro maestro, `<entity>__golden`, en el dominio Entidades. Es una vista del hub y de la tabla de valores, así que no almacena nada y siempre muestra sus filas actuales. Un atributo añadido a la entidad se convierte en una columna en la siguiente actualización. Si dos de los valores de una entidad tomaran el mismo nombre de columna, la entidad no tiene registro maestro hasta que se cambie el nombre de uno de ellos, y el registro del servidor nombra la entidad y la columna.

Cada tabla de origen de la entidad tiene una relación con el registro maestro a través de la tabla de vínculos de su dominio, y el hub tiene una sobre `hub_key`. Cada una lleva el nombre de la vista, como `IS_COMPANY_GOLDEN`, y tiene su inversa. [Relaciones con el registro maestro](entity-resolution.md#relationships-to-the-golden-record) las muestra en una consulta.

Un dominio adopta los registros de una entidad como registros maestros materializándolos como una vista de su propiedad. Abra la entidad, elija **Adoptar como registros maestros** en **Registros maestros** e indique el dominio que adopta, el nombre de la vista y su intervalo de actualización en segundos. Los esquemas en estrella, los productos y los informes de ese dominio usan la vista. No se escribe nada de vuelta en las fuentes.

Ambas vistas tienen una fila por cada registro de la entidad en servicio. Los registros excluidos y retirados quedan fuera. Sus columnas son:

- `hub_key`, la clave del registro y la clave primaria de la vista;
- `display_name`;
- `aliases`, los nombres normalizados que llevan sus fuentes, unidos por `; `;
- `sources`, las tablas con una fila emparejada con él, unidas por `, `;
- una columna por tipo de identificador, como `lei`;
- una columna por atributo, con su valor superviviente;
- `authoritative_key`, para una entidad con clave.

Todas las columnas son de texto. Las columnas de una vista adoptada se fijan al crearla, así que un atributo añadido después a la entidad se añade a la vista editándola.

La adopción también relaciona la vista con las tablas de origen y el hub de la entidad, en ambos sentidos. Las relaciones llevan el nombre de la vista, precedido del nombre del dominio cuando una entidad o su registro maestro ya usan ese nombre. La página de la entidad lista las que usted puede leer.

La vista registra la elección: la entidad de la que se creó, quién la creó y cuándo, junto a su intervalo de actualización. La página de la entidad lista cada vista creada a partir de ella y cuenta las que están en dominios que usted no puede leer. Editar la vista conserva este registro mientras siga materializada. En `config.yaml` es la clave `golden_record:` de la tabla.

Necesita acceso al dominio Entidades y el derecho de crear una vista en el dominio que adopta. La entidad debe haberse actualizado al menos una vez. Un nombre que ya está en uso se rechaza.

### Análisis de texto {: #text-scanning }

Provisa lee la prosa en busca de entidades. Un modelo estadístico de lenguaje (spaCy) encuentra en el texto los nombres de personas, organizaciones, lugares y otras cosas, y cada nombre se convierte en una fila de una entidad integrada como **Persona (del texto)**. No hay que crear nada antes. Usted elige qué ocurre con cada tipo y dónde se ejecuta el modelo.

Solo se leen las columnas etiquetadas. Ponga la etiqueta `natural_language` en una columna de texto, o deje que el sistema lo haga en la columna `body` de una tabla de documentos de la biblioteca. Una etiqueta sin más busca en la columna todas las entidades, términos del glosario y nombres registrados de tablas y columnas. `natural_language:customer,vendor` la limita a las entidades y términos que usted nombre.

#### Identificadores en el texto {: #identifiers-in-text }

Si un registro contiene un identificador, como un LEI, un CIK, un número de identificación fiscal o un símbolo bursátil, el análisis vincula con el registro todo texto que contenga ese identificador. El texto no tiene que nombrar el registro. Para esto no hace falta ningún modelo de lenguaje. Se leen las columnas que usted confirmó como identificadores de una entidad.

Se ignoran las mayúsculas y minúsculas, los espacios y la puntuación, así que `94-2404110` y `942404110` son el mismo identificador. Un CIK coincide también sin sus ceros iniciales.

| Identificador | Coincide |
| --- | --- |
| Una dirección de correo electrónico, u ocho o más caracteres que mezclan letras y dígitos, como un LEI o un número de IVA | En cualquier parte del texto |
| Solo dígitos, o un código corto | Justo después de su tipo: `CIK 320193`, `EIN: 94-2404110`, `DUNS 060704780` |
| Un símbolo bursátil, en mayúsculas | Justo después de la palabra «ticker», de una bolsa o de un signo de dólar: `NASDAQ: AAPL`, `$AAPL` |

Provisa conoce los nombres habituales de los tipos comunes. Un tipo que usted nombra se reconoce por ese nombre: un valor de `supplier_code` coincide después de «supplier code».

Un identificador que ningún registro contiene no se vincula con nada y no crea ningún registro.

#### Mantener el texto buscable {: #keeping-the-text-searchable }

La misma etiqueta hace que una columna se pueda buscar por significado. Provisa incrusta su texto en segundo plano, empezando cuando usted pone la etiqueta, y puede seguir trabajando mientras tanto. La tabla necesita una clave primaria.

Cada 15 minutos Provisa lee las filas nuevas o modificadas. Cómo encuentra una fila editada depende de lo que le diga la tabla:

| Qué tiene la tabla | Qué ediciones se encuentran |
| --- | --- |
| Eventos de cambio que llevan la fila (Kafka, Debezium) | Cada fila que nombran los eventos |
| Una columna etiquetada `nl_timestamp` | Cada fila con una hora posterior en esa columna a la última leída |
| Una columna de marca de agua y ninguna etiqueta `nl_timestamp` | Cada fila con una hora posterior en la columna de marca de agua |
| Nada de esto | Ninguna hasta una comprobación completa. Las filas nuevas se siguen encontrando, por sus claves |

Ponga `nl_timestamp` en la columna que indica cuándo cambió por última vez el texto de una fila. Admite una columna de fecha y hora (`timestamp` o `timestamptz`), y una tabla tiene como máximo una. Su aplicación tiene que establecer la columna en cada edición: un texto editado sin una hora nueva solo se encuentra con una comprobación completa. La etiqueta solo afecta a la incrustación. La copia de la tabla se sigue actualizando por su columna de marca de agua.

Una columna etiquetada puede recibir más adelante otro tipo, de su mano o de su fuente. La etiqueta se queda, pero la columna ya no dice cuándo cambió un texto, así que las ediciones esperan a una comprobación completa y el estado de incrustación de la columna nombra la columna. Vuelva a darle un tipo de fecha y hora, o mueva la etiqueta.

Una comprobación completa lee cada texto de la tabla e incrusta lo que difiere. Ejecútela con el comando `provisa.check_embeddings` y el id de la tabla. Para comprobar una tabla con regularidad, cree un disparador que llame al mismo comando con la programación que quiera.

Las filas eliminadas se limpian aparte, una vez al día, comparando claves. Por eso una fila eliminada puede permanecer en las incrustaciones hasta un día. La misma comparación encuentra cualquier fila nueva que una actualización anterior pasó por alto. Si la tabla no se puede leer, o no devuelve ningún texto, no se elimina nada y el estado de la columna da el motivo. Una fila que su columna de borrado lógico marca como eliminada pierde su incrustación antes, en la primera actualización que lee el cambio.

La configuración está en la página Entidades, en **Análisis de texto**. Cualquiera que llegue al dominio Entidades puede leerla, y los administradores de la organización la guardan.

#### Tratamiento {: #handling }

Cada tipo tiene un tratamiento.

| Tratamiento | Qué ocurre con un nombre que encuentra el modelo |
| --- | --- |
| **Añadir** | Se añade de inmediato, marcado como encontrado por el modelo, y su mención se vincula con la confianza del modelo. Un nombre que podría ser uno de varias de sus entidades espera en cambio en la pestaña **Nombres encontrados**. |
| **Revisar** | Espera en la pestaña **Nombres encontrados** de la página Entidades, con la opción esperada sugerida. |
| **Ignorar** | No se conserva ninguna mención. |

El tratamiento se aplica a un nombre que no coincide con nada. Un nombre que coincide con una fila o un alias se vincula a ella sin revisión.

Organización, persona, lugar y producto empiezan en Añadir. Nacionalidad o grupo, evento, obra de arte, ley e idioma empiezan en Ignorar. Las fechas, los importes y otros números nunca se ofrecen. Una etiqueta limitada a algunas entidades usa solo los tipos cuya entidad de texto, o entidad contra la que se resuelven, nombra.

#### Resolver contra {: #resolve-against }

Un tipo también puede resolverse contra sus entidades basadas en tablas, listadas por orden. Organización contra `company` es el caso habitual. Un nombre que coincide con un valor o un alias de una entidad listada se vincula a su fila. Un nombre puede ser una fila de varias entidades, como una veterinaria que también es clienta, y se vincula a cada una.

Lo que ocurre con un nombre que no coincide con ninguna depende de la lista:

| La lista | Añadir | Revisar |
| --- | --- | --- |
| Una entidad, abierta | El nombre se convierte en una fila de esa entidad | Espera, con esa entidad sugerida |
| Varias entidades, al menos una abierta | Espera, sin sugerencia | Espera, sin sugerencia |
| Vacía, o todas las entidades cerradas | El nombre se convierte en una fila de la entidad de texto | Espera, con la entidad de texto sugerida |

El orden decide qué entidad se ofrece primero en la revisión. Un tipo configurado en Ignorar no tiene nada que resolver.

Cuando cambia un tipo a **Añadir**, o cambia su lista, el siguiente análisis aplica esta tabla a los nombres que ningún steward ha decidido, tanto los que esperan como los añadidos antes. Un cambio a **Revisar** devuelve solo los nombres que se añadieron a la entidad de texto y que ahora se esperan en otra, o que podrían estar en varias. Un nombre que decidió un steward se queda como se decidió.

#### Nombres encontrados {: #found-names }

La pestaña **Nombres encontrados** lista cada nombre encontrado, primero los que esperan. Un steward del dominio Entidades selecciona nombres y elige una de estas opciones:

| Opción | En qué se convierte el nombre |
| --- | --- |
| **Aceptar sugerencias** | Lo que sugiere la columna **Se resuelve en** |
| **Añadir a…** | Una fila de cada entidad abierta que elija |
| **Alias de…** | Otro nombre de una fila existente, en una entidad listada, abierta o cerrada, o en la propia entidad de texto |
| **Conservar como su tipo** | Una fila de la entidad de texto |
| **Rechazar** | Nada. No se vuelve a añadir |

La decisión se mantiene para documentos posteriores: el siguiente análisis vincula las menciones del nombre, y lo mismo hace cada análisis posterior. Un nombre ya decidido se puede volver a decidir. Hacer que los nombres de la entidad de texto sean alias unos de otros reúne las grafías de una persona en una sola fila.

Un nombre añadido a una entidad solo se muestra a los lectores que pueden leer las columnas de texto de las que procede.

#### Menciones {: #mentions }

Una fila cuyo texto se analizó queda relacionada con cada registro de entidad que nombra el texto. La fila no tiene que ser ella misma un registro de entidad: una consulta cuyo mensaje nombra una mascota llega a esa mascota. La relación pasa por la tabla de vínculos de entidad del dominio y aparece en la página Relaciones, marcada como generada. En Cypher es `MENTIONS` de la fila al registro, y `MENTIONED_IN` del registro de vuelta a cada fila que lo nombra. Cuando un dominio ha adoptado los registros maestros de la entidad, la fila llega al registro adoptado de la misma manera, así que el dominio ve sus menciones sin el dominio Entidades. El `score` de la coincidencia es una de sus propiedades.

Cuando las filas son ellas mismas registros de una entidad, como documentos, cada mención también vincula los dos registros. Ese vínculo es una arista de entidad de tipo `MENTIONS`, del documento al registro que nombra. Se sirve como las demás aristas de entidad: en SQL y GraphQL, en Cypher y en el grafo de registros. Lleva dónde está el nombre en el texto (`span`), cómo está escrito allí (`spelling`) y el `score` de la coincidencia.

`MENTIONS` está reservado. No procede de ninguna relación entre tablas ni de ninguna arista de término, y una mención nunca propone una arista de término.

#### Ubicación y presupuesto {: #placement-and-budget }

**Ubicación** indica dónde se ejecuta el modelo. **Servidor de Provisa** lo ejecuta en el proceso de Provisa. **Trabajador remoto emparejado** lo coloca en un trabajador.

**Presupuesto** es el número de textos que el analizador lee de nuevo en un ciclo, un número entero de al menos 1. Cada ciclo rota por las columnas etiquetadas, así que un corpus grande se cubre en varios ciclos. El presupuesto empieza en 200 para el servidor y en 5000 para el trabajador remoto.

**Minutos entre análisis** es cada cuánto empieza un ciclo, un número entero de 1 a 525600 (un año). Empieza en 5. Un valor nuevo se aplica al guardarlo, y cambiarlo nunca hace que se vuelva a analizar un texto. La página **Disparadores** muestra el análisis con su intervalo, cuándo se ejecutó por última vez y cómo terminó, y cuándo se ejecutará la próxima. Allí es de solo lectura: el intervalo se cambia aquí.

**Analizar ahora**, en la página Entidades, analiza a la vez cada elemento etiquetado, fuera del presupuesto. La línea de estado de al lado informa del progreso del analizador.

Una configuración que nombra un tipo de valor, un tipo, tratamiento o ubicación desconocidos, una entidad que no está basada en tablas, un presupuesto inferior a 1 o un intervalo fuera de su rango se rechaza con el motivo.

### Tipos de relación {: #relationship-kinds }

Toda relación registrada tiene un tipo. Provisa sugiere uno a partir de la cardinalidad de la relación. Un steward lo confirma o lo cambia con el mismo permiso que la propia relación.

| Tipo | Qué indica | Inferencia |
| --- | --- | --- |
| **Identidad** | La columna que referencia nombra lo mismo que la columna referenciada. Una tabla de correspondencia, una asignación de igualdad o una clave foránea donde la fila que referencia _es_ esa entidad. | Equivalencia: simétrica y transitiva. Una cadena de relaciones de identidad nombra una sola cosa. La planificación de consultas y el lenguaje natural tratan la unión como un solo sujeto. |
| **Referencia** | Muchos a uno sobre la clave de la tabla referenciada; la fila referenciada describe un valor de la fila que referencia. Una tabla de códigos de estado, una tabla de referencia de países. | Las columnas de la fila referenciada pasan a ser atributos de la entidad que referencia; la unión nunca multiplica filas. |
| **Jerárquica** | El lado uno es el padre y el lado muchos es el hijo, sea cual sea el sentido en que se declara la clave foránea. Las jerarquías muchos a muchos se apoyan en una tabla de unión. Toda jerarquía es transitiva y acíclica; las jerarquías muchos a uno además tienen un solo padre. | Ancestros y descendientes a cualquier profundidad. Una relación uno a uno no puede ser jerárquica y se rechaza por su nombre. |
| **Relacionada** | Dos cosas distintas, sin implicación estructural más allá de la arista. | Nada más allá de la propia unión. |

La cardinalidad indica a Provisa qué tipo sugerir. Una columna que referencia uno a uno propone identidad: las filas describen lo mismo en dos lugares. Una columna muchos a uno, una autounión y toda propuesta de tabla de unión o de dimensión compartida sugieren relacionada o jerárquica. El descubrimiento siempre propone un tipo; a toda relación existente sin tipo se le asigna su tipo sugerido al arrancar, sin confirmar.

Las comprobaciones de tipo se ejecutan cuando abre Estado del contexto y de forma programada. Buscan relaciones cuyo tipo contradice los datos: una clave de referencia que se repite o falta, una jerarquía con ciclos o un hijo con dos padres en una jerarquía muchos a uno, y relaciones de tabla con el mismo nombre que discrepan en el tipo. Cada hallazgo nombra la relación.

#### Aristas de término propuestas a partir de los tipos de relación {: #term-edges-proposed-from-relationship-kinds }

Una relación entre tablas jerárquica o de referencia entre dos tablas ancladas propone una arista del glosario entre sus términos. El tipo decide la clase de arista:

| Tipo | Arista propuesta |
| --- | --- |
| Jerárquica | `PART_OF`: el término del lado uno es el todo |
| Referencia | `VALID_VALUE_OF` |
| Relacionada | Ninguna. La página del término lista la propia relación |
| Identidad | Ninguna: se resuelve en un solo sujeto |

Por muchas relaciones de tabla que expresen el mismo par, los dos términos comparten una sola arista de cada tipo. Un steward confirma o rechaza la propuesta en la lista de aristas del término; confirmarla registra quién decidió y cuándo. Un steward nunca elige un tipo de arista de término para una relación de tabla concreta: lo hace el tipo de relación.

`RELATED_TO` es para que lo indique una persona o lo traiga una importación. Ninguna relación entre tablas lo propone.

#### Relaciones entre tablas en la página de un término {: #table-relationships-on-a-terms-page }

La sección **Relaciones** de un término también lista las relaciones en las que participan sus tablas, marcadas **De los datos**. Cada una muestra su propio nombre y la tabla o tabla de unión de la que procede: `pet TREATED_BY vet, from pet_visits`. No hay nada que aprobar. Usted ve una relación cuando puede leer todas las tablas que hay detrás, incluida la tabla de unión.

#### Mapa de entidades {: #entity-map }

El mapa de entidades es el ERD en su vista **Entidades**. **Ver ERD**, en la página Entidades, lo abre, limitado a la entidad abierta si hay una. El ERD de Tablas, Relaciones y Esquema tiene el mismo selector **Tablas** y **Entidades**, y cada página recuerda su propia elección.

Cada entidad es un cuadro que representa todas las tablas cuyas filas son esa entidad, sea cual sea su origen o dominio. El botón del cuadro lo expande a sus tablas y lo vuelve a contraer. Una tabla que solo hace referencia a una entidad, como un pedido con la clave de un cliente, sigue siendo una tabla, dibujada solo con contorno y unida al cuadro por una línea discontinua. Una tabla que no pertenece a ninguna entidad se dibuja como siempre.

Las líneas son las relaciones entre tablas, dibujadas desde el cuadro y con el nombre de la relación. Varias con el mismo nombre entre los mismos dos cuadros son una sola línea con su número. Una tabla de unión se pliega en su línea, y al elegir la línea se muestran la tabla de unión y sus columnas. Una arista entre términos, por sí sola, no dibuja ninguna línea. Solo ve las tablas que puede leer.

El mapa es el esquema de entidades. Para ver un registro, elija una entidad y use **Buscar un registro** en su panel, como describe [Buscar y comprobar un registro](entity-resolution.md#find-and-check-a-record).

## Cómo se derivan los términos {: #how-terms-are-derived }

Provisa crea automáticamente un término en borrador a partir de cada nombre de columna, con una regla de normalización determinista: unificación de mayúsculas y minúsculas, separación por separadores y camelCase, expansión de abreviaturas y eliminación de tokens sustitutos finales.

**La expansión de abreviaturas** asigna las abreviaturas empresariales comunes a su forma completa: `cust` → `customer`, `txn` → `transaction`, `qty` → `quantity`, etcétera. Tanto `id` como `key` se expanden a `identifier`. La tabla es fija y prudente. Las abreviaturas ambiguas como `st`, `min` y `no` se quedan como están, para no adivinar nada mal.

**La eliminación de tokens sustitutos** quita un token final `identifier`, `code`, `index` o `reference`. Una columna llamada `cust_id` no nombra el identificador en sí; nombra a un cliente mediante un valor sustituto. Al quitar el sustituto, `cust_id` y `customerId` van a parar al término `customer`. Solo se quitan los tokens finales, y nunca el último que queda, de modo que una columna `id` sola se expande a `identifier` y ahí se queda.

**La deduplicación** es el objetivo. La regla es determinista, así que `cust_id`, `customerId` y `CUSTOMER_KEY` producen todos `customer`. Cada columna recibe una referencia en ese único término, y la curación tiene un solo lugar donde añadir la definición en vez de tres.

Las columnas de clave se saltan esta regla. Sus referencias van a una clase, como se describe arriba.

### Frases genéricas {: #generic-phrases }

Algunas frases normalizadas son demasiado genéricas para ser un concepto por sí mismas. Una columna `name`, `date` o `identifier` sola nombra un atributo del concepto de su tabla, que no existe fuera de esa tabla. Los empleados tienen nombres y los productos tienen nombres, pero no son lo mismo.

Cuando una frase está en el conjunto genérico y hay un contexto de tabla disponible, el término se califica como `<table concept> <phrase>`: `employees.first_name` se normaliza a `employee first name`.

El conjunto genérico abarca sustantivos de atributo (`name`, `date`, `status`, `type`, `amount`, `quantity`), frases de pista de auditoría (`created_at`, `modified_by`, `submitted_timestamp`) y unas cuantas más que aparecen en casi todas las tablas.

### Los términos siguen el nombre de negocio {: #terms-follow-the-business-name }

Un término derivado sigue el **nombre de negocio** de la columna: su alias cuando el modelador definió uno, y su nombre físico en caso contrario. Cuando `usr_nm` tiene el alias `user name`, el término derivado es `user name`, donde expandir `usr_nm` podría haber dado `user number`.

Poner un alias a una columna es la corrección más fuerte. Un alias llega a cada superficie que lee la columna (SQL, GraphQL, clientes de IA, el catálogo), así que el modelo se describe correctamente en todas partes. Renombrar el término corrige una entrada del catálogo y deja la columna como `usr_nm` para el siguiente lector. Ponga primero un alias a la columna, y renombre el término solo cuando el nombre de la columna sea correcto y el vocabulario no.

Cambiar el alias de una columna vuelve a derivar su término en borrador, así que la ontología sigue al modelo y nunca pide dos veces la misma corrección. Una vez que un curador ha añadido a un término una definición, una relación, un experto o una etiqueta, una edición del alias deja la columna donde está, porque ese trabajo es del curador y se queda.

### Nombres de tabla de ruta de acceso {: #access-path-table-names }

Algunos nombres de tabla describen una ruta de acceso en lugar de un concepto: `user_by_name` es un usuario al que se llega por una búsqueda por nombre, no un tipo de entidad aparte. Cuando Provisa deriva el concepto de una tabla, corta el nombre en el conector, así que `user_by_name` se convierte en `user` y `orders_by_customer` en `order`.

Sin el corte, `user_by_name` propondría una clase `user name` que chocaría con el atributo real `users.name`. El corte se aplica solo a los conceptos de tabla. En un nombre de columna, `by` forma parte del sustantivo compuesto, así que `pet_by_name` y `pet_name` se normalizan en el mismo término, `pet name`.

## Por qué importan la aprobación y el anclaje {: #why-approval-and-grounding-matter }

La IA y otra automatización encuentran los datos con los que trabajan a través de la ontología, y la citan. La IA parte de un término que una persona aprobó. Sigue una ruta hasta datos cuya fiabilidad puede ver, anclados o todavía pendientes de una aprobación. Llega a tablas y columnas que lee bajo los permisos, las reglas de fila y las máscaras de su rol. Cada paso de esa ruta tiene un nombre que la IA puede poner en una cita.

Así que dos hechos sobre un término deciden qué puede hacer la IA con él. Las personas fijan su **estado**. Provisa calcula su **anclaje**. La página los muestra como dos chips separados, y usted filtra por cada uno.

## Estado {: #status }

Una persona fija el estado de un término. Tiene uno a la vez.

| Estado | Significado | Cómo llega ahí |
| --- | --- | --- |
| **Borrador** | Aún no aprobado. | Todo término derivado empieza aquí, y también todo término que usted crea. |
| **Aprobado** | La decisión de un steward: este es vocabulario con el que trabajar. | Un steward lo aprueba. La aprobación requiere una definición. |
| **Obsoleto** | De salida. | Un curador marca obsoleto un término aprobado, o un término curado pierde su última columna. |
| **Retirado** | Fuera de servicio, conservado como registro. | Un curador lo retira y nombra un sucesor. |

Una definición por sí sola no aprueba nada. Apruebe un término cuando su definición diga lo que el negocio entiende por él.

## Anclaje {: #grounding }

El anclaje dice si un término alcanza datos. Nadie lo fija. Provisa lo calcula a partir de las relaciones del término cada vez que cambia el grafo.

El anclaje de un término mira hacia abajo por sus propias rutas hacia los datos. Una ruta va desde el término, por sus relaciones, hasta el primer término que contiene una columna o una tabla, el término del extremo de datos, que tiene la vinculación. Solo cuentan los términos estrictamente entre los dos extremos. El término mismo nunca cuenta contra su propio anclaje, ni tampoco nada por encima de él.

| Anclaje | Marca | Significado |
| --- | --- | --- |
| **Anclado** | icono ⏚ verde | Alguna ruta hacia abajo no tiene ningún término en borrador entre el término y el extremo de datos. |
| **Anclado · a través de un borrador** | icono ⏚ atenuado | Cada ruta hacia abajo tiene un término en borrador en medio. Pase el cursor sobre el icono: dice «Alcanza datos, pero solo a través de términos aún no aprobados». |
| **No anclado** | ninguna | Ninguna ruta alcanza datos. |

El icono es el símbolo eléctrico de tierra. Aparece junto a **Anclaje** en el panel de un término, antes del nombre del término en los grafos y en la leyenda del grafo. Mientras hay un término abierto, la lista de términos reducida lo muestra tras el nombre de cada concepto. Una clase o una propiedad contiene datos propios, así que la lista omite el icono en ellas. Sin ningún término abierto, la columna **Anclado en** de la lista lo dice con palabras. El texto emergente de un término anclado dice hasta dónde llega, por ejemplo «Anclado: alcanza datos en 3 columnas»; un lector de pantalla lee las mismas palabras.

Algunos casos se siguen directamente de la regla:

- Un concepto en borrador que usted redacta sobre una cadena aprobada está anclado. Su chip de estado sigue diciendo Borrador, y los términos de debajo no cambian.
- Un término derivado de una columna es un borrador en el extremo de datos. Nunca deja pendiente la cadena que tiene encima.
- Un término en borrador en medio de la única ruta deja ⏚ atenuado a cada término por encima. Aprobar ese único borrador los ancla.
- Basta una segunda ruta limpia. Un borrador al lado no cambia nada.
- Los términos obsoletos y retirados rompen la cadena. Un término cuya única ruta pasaba por uno deja de estar anclado, y sus chips y filtros lo dicen.

## Lo que ve la IA {: #what-an-agent-sees }

La búsqueda de términos de MCP, el vocabulario de SPARQL y cualquier otra superficie para la IA le muestran la misma porción de la ontología:

- un término aprobado en una ruta hacia los datos;
- un término en borrador definido en una ruta hacia los datos que contiene al menos un término aprobado, marcado como borrador;
- un término sin definir en una ruta así solo como paso anónimo, sin nombre ni definición. Cada paso sigue siendo distinto, así que la forma de la ruta no cambia.

Nada más llega a la IA. Una cadena sin ningún término aprobado queda oculta, igual que los términos que no alcanzan datos y los términos obsoletos o retirados. Las personas ven todos los términos en la página Ontología, con su estado y su anclaje.

Cada resultado de búsqueda lleva el estado y el anclaje del término, sus columnas y tablas, sus expertos y sus rutas hacia los datos. Cada paso de una ruta es un término con nombre o un paso anónimo, y el extremo de datos lista aquello a lo que está vinculado. Esa ruta es la que la IA sigue y cita.

### Marcar un término como obsoleto {: #deprecating-a-term }

Marque como obsoleto un término aprobado cuando esté de salida. Usted da un motivo, que es obligatorio, y opcionalmente una fecha de retiro prevista, hoy o más adelante. En esa fecha el planificador lo retira. Un término obsoleto rompe la cadena que pasa por él desde el momento en que lo marca, así que conviene leer antes la vista previa del impacto.

Un término cuyo retiro ya toca y que aún contiene columnas o tablas no puede retirarse por fecha, porque solo un sucesor puede quedárselas. Espera, y **Por revisar** lo lista como *retiro bloqueado* hasta que usted lo retire con un sucesor.

Un término curado que pierde su última columna se marca automáticamente como obsoleto y se conserva. Sale de servicio, conserva el contenido que aportaron sus editores y vuelve si reaparece la misma columna. Un término no curado sin columnas se elimina.

### Retirar un término {: #retiring-a-term }

Retirar un término mueve todo lo que tiene asociado a un **sucesor** y luego lo pone fuera de servicio.

- Las columnas de una propiedad pasan al sucesor. Debe ser una propiedad o un concepto.
- Las tablas de una clase pasan al sucesor, y sus claves las siguen. Debe ser una clase o un concepto.
- Un concepto no contiene nada, así que su sucesor es opcional.

El retiro necesita un motivo, y escribe una arista `REPLACES` del sucesor al término retirado. El término retirado se queda como registro inerte: su definición, etiquetas, relaciones, expertos y el motivo. No conduce nada. El sucesor conserva su propio estado; un retiro nunca lo aprueba.

Como sus columnas ahora pertenecen al sucesor, el panel de un término retirado muestra a qué **se aplicó por última vez**: sus columnas y tablas tal como el modelo las tenía en el commit anterior al retiro. Su panel también enlaza con el término que lo reemplaza.

### Restaurar un término {: #restoring-a-term }

**Restaurar** deshace lo que afirmó un curador. Un término obsoleto vuelve a estar aprobado. Un término retirado vuelve como concepto vacío y en borrador, ya que sus columnas pasaron a su sucesor, y su arista `REPLACES` se elimina.

### Qué hace que un término sea curado {: #what-makes-a-term-curated }

Un término nacido de la normalización de columnas empieza en blanco. Pasa a ser curado cuando tiene cualquiera de estos:

- una definición guardada
- una arista de relación
- un experto en la materia asignado
- una etiqueta, como `pii`
- un retiro

Los términos curados se conservan cuando sus columnas se van. La sincronización nunca vuelve a derivar en otro lugar las columnas de un término curado.

## Volver a sincronizar desde las tablas {: #re-syncing-from-tables }

Cada vez que una tabla se guarda o se recarga, Provisa concilia las columnas de esa tabla con la ontología. Las columnas nuevas crean o vinculan términos, las columnas que desaparecen sueltan sus referencias, y todo término que se queda sin referencias se elimina o se marca obsoleto según la regla anterior. Las columnas de clave van a su clase, y una tabla con clave sin clase propone una.

Solo se vuelven a derivar los términos no curados. Si pone un alias a una columna y su término en borrador cambia, la columna pasa al término nuevo. Si el término es curado, la columna se queda, porque una edición del alias no anula la decisión de un curador.

Cuando eliminar un término dejaría un concepto sin ruta hacia los datos, Provisa marca ese término como obsoleto en su lugar, de modo que la estructura que usted construyó sobrevive hasta que la vuelva a conectar.

## Relaciones {: #relationships }

Los términos se relacionan con otros términos mediante aristas tipadas.

| Tipo | Significado |
| --- | --- |
| `KIND_OF` | El término de origen es un tipo del término de destino. |
| `PART_OF` | El término de origen es un componente del término de destino. |
| `SYNONYM_OF` | Los dos términos son intercambiables en este dominio. |
| `RELATED_TO` | Dos temas distintos que van juntos, cuando ningún otro tipo encaja. Guarda un lugar y no ancla. |
| `VALID_VALUE_OF` | El origen es un valor permitido de la enumeración o del dominio de destino. |
| `DERIVED_FROM` | El origen se calcula u obtiene a partir del destino. |
| `REPLACES` | El origen sustituye al destino. Retirar un término escribe una desde su sucesor. |
| `PREFERRED_TERM_FOR` | El origen es el término preferido frente al destino desaconsejado. |
| `TRANSLATION_OF` | El origen es una traducción del destino a un idioma o configuración regional. |
| `ANTONYM_OF` | El origen es el opuesto semántico del destino. |

Las relaciones tienen dirección. La UI muestra tanto las aristas salientes (este término → otro) como las entrantes (otro término → este término), y etiqueta cada dirección con su propia frase en lenguaje llano.

Las aristas viven en una tabla asociativa declarada como relación de unión. Su columna de tipo de relación es el discriminador, así que cada tipo de arriba es un tipo de relación Cypher distinto entre dos nodos de término. Nada de esto es propio de la ontología: se declara como declararía una unión sobre sus propias tablas, y el mismo código la lee.

## Construir un glosario que ancle {: #building-a-glossary-that-grounds }

Un término solo ayuda a la IA cuando está anclado, es decir, cuando alguna ruta de relaciones lleva de él a una columna o una tabla. La IA solo ve los términos de esas rutas, como describe [Lo que ve la IA](#what-an-agent-sees). Un término anclado le dice dónde viven sus datos. Uno no anclado nombra una idea y le deja a usted encontrar los datos.

Los tipos de relación que elige deciden si esa ruta existe. El anclaje va de un término más amplio hacia uno más estrecho. `revenue` alcanza datos porque `order amount` es parte de él y `order amount` contiene una columna. Nunca va en sentido contrario, así que `order amount` no gana nada por ser parte de `revenue`.

### Pruebe cada tipo antes de elegirlo {: #test-each-type-before-you-pick-it }

Lea una arista con X como el término del que parte e Y como el término al que apunta. Después aplique las pruebas en este orden y quédese con la primera que se cumpla.

| Tipo | Prueba | Ejemplo | Qué ancla |
| --- | --- | --- | --- |
| **Tipo de** | Todo X es un Y. | Todo cliente corporativo es un cliente. | Y alcanza los datos de X. |
| **Parte de** | Un Y tiene un X. | Un pedido tiene un importe del pedido. | Y alcanza los datos de X. |
| **Valor válido de** | X es uno de los valores permitidos de Y. | Platino es un nivel de cliente. | Y alcanza los datos de X. |
| **Sinónimo de** | X e Y significan lo mismo. | Cliente y comprador. | Cada uno alcanza los datos del otro. |
| **Relacionado con** | X e Y son temas distintos que van juntos, y ninguno es un tipo, una parte o un valor del otro. | La tarta y las velas. | Nada. |

Derivado de, Sustituye a, Término preferido para, Traducción de y Antónimo de registran cada uno un hecho sobre dos términos. Ninguno ancla.

Una propiedad que describe un concepto es parte de él. El inicio de turno describe un turno, así que es **Parte de** la cobertura de turno. Nunca está simplemente relacionado con ella.

Cuando añade una relación o cambia su tipo, el selector de tipos lista primero Tipo de, Parte de y Valor válido de, cada uno con su prueba debajo. Relacionado con va al final, con su prueba y el recordatorio de que no ancla. El enlace **Elegir una relación que ancle** bajo el selector abre esta sección.

### «Relacionado con» guarda un lugar {: #related-to-holds-a-place }

Relacionado con es el último recurso. Como no ancla, un término cuyos únicos vínculos son Relacionado con no alcanza datos, tenga los que tenga. Trate cada uno como un marcador de posición para un par que aún no ha resuelto.

Para trabajar los marcadores de posición, marque **Relacionado con** encima de la lista de términos, junto a **Anclaje** y **Visibles para la IA**. La lista se reduce a los términos con al menos un vínculo Relacionado con, en cualquiera de los dos extremos. El icono del libro junto a la casilla abre esta sección.

Un término que no alcanza datos y solo tiene vínculos Relacionado con muestra una nota en su página. La nota dice que al par puede faltarle un término intermedio y nombra las formas que lo resolverían. Es solo una orientación. Nada del término queda bloqueado.

### Resuelva un par con un término nuevo {: #resolve-a-pair-with-one-new-term }

A la mayoría de los pares Relacionado con les falta un término intermedio. Un término nuevo convierte el marcador de posición en dos aristas que anclan, y cinco formas lo consiguen. Estas son para la tarta y las velas, de la más ajustada a la más amplia:

| Forma | Término nuevo | Aristas |
| --- | --- | --- |
| **Tipo de componente** | decoración de tarta | velas Tipo de decoración de tarta; decoración de tarta Parte de tarta |
| **Especialización** | tarta de cumpleaños | velas Parte de tarta de cumpleaños; tarta de cumpleaños Tipo de tarta |
| **Todo común** | fiesta | tarta Parte de fiesta; velas Parte de fiesta |
| **Género común** | artículos de fiesta | tarta Tipo de artículos de fiesta; velas Tipo de artículos de fiesta |
| **Enumeración común** | tipo de artículo de fiesta | tarta Valor válido de tipo de artículo de fiesta; velas Valor válido de tipo de artículo de fiesta |

Siga el anclaje hacia abajo en cada fila. En las dos primeras formas, tarta alcanza los datos de velas a través del término nuevo. En las tres últimas, el término nuevo es el extremo más amplio de ambas aristas, así que alcanza los datos de las dos. Ni tarta ni velas alcanza los de la otra.

A veces el término intermedio ya existe y solo hace falta cambiar el tipo de los vínculos. La demo del refugio que se incluye tiene un concepto, `shift coverage`, definido como la franja y el lugar en que un miembro del personal tiene turno asignado. Sus partes `shift start`, `shift end` y `schedule location` contienen una columna cada una. Vinculado a ellas con Relacionado con, shift coverage no alcanzaba datos. Con cada una de las tres vinculada como Parte de shift coverage, queda anclado a través de las tres columnas. Es un todo común, que estuvo ahí desde el principio.

### Prefiera la forma más ajustada {: #prefer-the-tightest-shape }

Cuanto más amplio es el término nuevo, menos le dice su anclaje a quien lo lee. Fiesta conecta la tarta y las velas con la misma seguridad que decoración de tarta. Pero un nodo tan amplio también está por encima de la lista de invitados, el local y la música, así que su anclaje ya no dice qué datos responden a una pregunta sobre las velas. Decoración de tarta le da a la IA una ruta corta hacia las columnas correctas. Fiesta le da una ruta larga hacia muchas.

Empiece por el tipo de componente y baje por la lista solo cuando no encaje una forma más ajustada. Use un género común o una enumeración común cuando el par no comparta nada más estrecho.

### Cuando elige «Relacionado con» {: #when-you-choose-related-to }

Elegir **Relacionado con** para un vínculo que está añadiendo abre un cuadro de diálogo, por ejemplo «¿Vincular velas y tarta con «Relacionado con»?». Cambiar a Relacionado con el tipo de un vínculo existente también lo abre. La interrupción es deliberada, porque es el momento en que corregir el vínculo cuesta menos.

El cuadro de diálogo explica primero por qué Relacionado con es la arista menos útil. No ancla, así que el término sigue sin poder alcanzar datos a través de ella. Debajo dibuja las cinco formas para sus dos términos, de la más ajustada a la más amplia. Cada forma muestra un nombre para el término nuevo, sugerido por el modelo de IA de su organización, por ejemplo velas → decoración de tarta → tarta. Si el modelo no sugiere nombres, el cuadro de diálogo dice por qué, y usted escribe el nombre.

Luego elige una de tres acciones.

- **Empezar** junto a una forma abre el formulario de término nuevo. El nombre sugerido aparece rellenado, y **Relaciones que se añaden con él** lista las dos aristas. Cambie el nombre del término, añada una definición y sus dominios, y haga clic en **Crear**. Crear añade el término. La arista que toca el término que está editando se incorpora a su formulario y se guarda con él. La otra arista se escribe de inmediato.
- **Añadir «Relacionado con» de todos modos** añade el vínculo con un clic. Se suma a los marcadores de posición que lista el filtro **Relacionado con**.
- **Cancelar** no cambia nada.

### Cómo elige el asistente de relaciones {: #how-the-relationship-assistant-chooses }

**Relaciones** en el menú ✨ pide al modelo de IA de su organización relaciones entre todos los términos de sus dominios. Las instrucciones del modelo llevan las mismas pruebas. Prefiere Tipo de, Parte de y Valor válido de siempre que uno encaje, y vincula una propiedad con el concepto que describe mediante Parte de. Propone Relacionado con solo cuando dos términos van claramente juntos y ningún otro tipo encaja.

El asistente vincula términos que ya existen, y nunca añade un término. Para cada Relacionado con que añade, nombra términos candidatos para cada forma que encaje. Cuando termina, **Vínculos «Relacionado con» por revisar** lista cada uno de esos pares con sus formas, de la más ajustada a la más amplia, y los candidatos de cada una. Haga clic en cualquiera de los dos términos para abrirlo. Si un par necesita un término nuevo, y cómo llamarlo, lo decide usted.

### Mida el glosario {: #measure-the-glossary }

El informe **Ontology quality** mide el glosario a partir del modelo, por dominio y por steward. Ábralo en el [visor de informes](admin.md#reports-viewer). Informa de:

- la proporción de términos en servicio que están anclados, contando aparte los totalmente anclados y los pendientes de aprobación;
- la proporción de términos aprobados y anclados, que son los que la IA puede usar;
- los marcadores de posición sin resolver, es decir, los vínculos Relacionado con y los términos cuyos únicos vínculos son Relacionado con;
- la precisión del anclaje, como los pasos de cada término a los datos y el número de rutas que pasan por un término nodo amplio;
- los términos anclados solo a través de borradores, cada uno con el término cuya aprobación lo anclaría del todo;
- los términos sin definir en rutas hacia los datos;
- la deriva, los términos que perdieron o ganaron anclaje desde el periodo anterior.

Cada fila enlaza con su término, y cada fila de marcador de posición con los vínculos Relacionado con de ese término para revisarlos. Como todo informe, se lee a través del pipeline gobernado bajo su rol, y puede exportarlo.

La deriva se muestra debajo del informe y se calcula a partir del historial de versiones del modelo en lugar de leerse de una vista, así que no se exporta con las filas del informe. El periodo anterior es el último mes natural completo: la base de comparación es el último commit de la rama del entorno en el primero del mes pasado o antes (UTC), y se compara con el modelo actual. Un término presente en la base de comparación que pasó entre anclado, anclado con su ruta pendiente de aprobación y no anclado aparece como perdido o ganado, y un término que entonces no existía aparece como nuevo. Los términos se emparejan por nombre, así que un cambio de nombre aparece como un término perdido y uno nuevo. Si la rama no tiene ningún commit tan antiguo, la deriva aparece como sin historial, no como cero. Solo se listan los términos que puede leer, y un término eliminado desde entonces se lista solo si su acceso no tiene límite de dominio.

## Conceptos {: #concepts }

Un concepto no tiene columnas ni tablas propias. Use uno para una idea de negocio que abarca varios términos concretos, y conéctelo después con los términos que sí contienen datos. `revenue`, por ejemplo, podría ser un concepto, con aristas `PART_OF` desde `order amount`, `adjustment amount` y `refund amount`.

Un concepto que no puede alcanzar ninguna columna ni tabla a través del grafo de relaciones no nombra datos. No aparece en la búsqueda de términos de la IA ni en la exportación de metadatos, y **Por revisar** lo lista como *sin datos*. Los dominios se aplican solo a un concepto. Cualquier otro término toma sus dominios de las tablas que ancla o de las columnas que contiene.

## PII según el significado {: #pii-on-meanings }

La PII es una propiedad de lo que significa una columna, así que Provisa le permite marcarla una vez, en el término, y cubre cada columna con ese significado, incluidas las que se registren más tarde.

La etiqueta `pii` va en una columna o en un término de propiedad, nunca en una fuente, una tabla, una clase o un concepto. Un término debe estar definido y no retirado para recibirla. Marcar un término en borrador se rechaza con «Defina *término* para marcarlo», y no puede borrar la definición de un término etiquetado hasta que lo desmarque.

Cada columna de un término etiquetado lleva `pii`, y `sensitive` con ella, allí donde se leen etiquetas: gobernanza, enmascaramiento, sensibilidad, exportación y las vistas de etiquetas. No se copia nada a las columnas. Una columna movida al término lleva la etiqueta de inmediato, y una movida fuera de él deja de llevarla. Cada columna dice de dónde viene su etiqueta: puesta en la columna, con su motivo, o a través de un término, que nombra.

Cuando marca una columna cuyo término es una propiedad, la UI pregunta si marcar las otras columnas que significan lo mismo.

- **Sí** pone la etiqueta en el término.
- **Solo esta** marca solo la columna, y pregunta por qué.

Una columna que es PII a través de su término no puede desmarcarse por sí sola. Desmarque el término, o mueva la columna al término que corresponde a lo que contiene.

### Movimientos que pierden etiquetas {: #moves-that-lose-tags }

Mover una columna a otro término puede quitarle una etiqueta. Mover `customers.email` de `customer email` (etiquetado `pii`) a un término sin etiqueta dejaría sin protección la columna de correo electrónico. Cada movimiento que hace una persona se comprueba antes. Eso abarca reclamar o mover una columna, retirar un término, y guardar o eliminar una relación que reubica columnas de clave.

Cuando una columna dejaría de llevar `pii` por completo, el movimiento se rechaza hasta que usted decida. La UI muestra un resumen de lo que cada columna movida pierde y gana, primero las pérdidas.

- **Mover** sigue adelante, con cada etiqueta perdida confirmada.
- **Mover y marcar** lleva las etiquetas perdidas al término al que van las columnas, en el mismo cambio.
- **Cancelar** no mueve nada.

Una columna que conserva la etiqueta por su propia marca no necesita confirmación. Los movimientos que hace el propio modelo, como volver a derivar las columnas de un borrador, nunca cambian una etiqueta heredada.

## Por revisar {: #to-review }

La ontología informa de lo que necesita su atención como hallazgos. Un término con algún hallazgo está **Por revisar**, y la lista de términos filtra por ello. Un simple borrador no es un hallazgo; los borradores son el estado ordinario de la ontología. Un término que alcanza datos solo a través de borradores sí lo es, porque una sola aprobación lo pondría delante de la IA.

| Hallazgo | Qué significa | La solución |
| --- | --- | --- |
| Tablas no vinculadas | Una clase ancla varias tablas que las relaciones de misma entidad no unen todas. | Marque relaciones de misma entidad entre ellas. |
| Clase y atributo | Una clase contiene columnas que no son sus claves, o una tabla con clave no tiene clase porque su concepto es una propiedad. | Mueva las columnas a una propiedad, o vuelva a anclar la tabla. |
| Etiqueta en el tipo equivocado | Un término que no es una propiedad lleva una etiqueta que solo una propiedad transmite a las columnas. | Quite la etiqueta. |
| Retiro bloqueado | Un término obsoleto ha pasado su fecha de retiro prevista pero aún contiene columnas o tablas. | Retírelo con un sucesor. |
| Sin datos | Un concepto en borrador no alcanza datos. | Relaciónelo con un término que contenga datos. |
| Aprobado, no anclado | Un término aprobado no alcanza datos, así que la IA no lo ve. | Relaciónelo con un término que contenga datos. |
| Anclado · ruta pendiente de aprobación | Cada ruta hacia los datos pasa por un borrador. El hallazgo nombra el borrador cuya aprobación ancla el término. | Abra ese término y apruébelo. |

Los hallazgos informan; no cambian nada hasta que usted actúa.

## Exportación de metadatos {: #metadata-export }

La ontología se publica en catálogos de datos externos como parte de la exportación de metadatos. Se publican los términos aprobados, cada uno con su anclaje: `grounded`, `grounded_pending` o `not_grounded`. Un borrador nunca sale de Provisa. El anclaje para la exportación se juzga sobre las columnas y tablas que realmente se publican. Un término cuyas columnas se retienen todas de la exportación, porque sus tablas no son productos de datos o porque los filtros técnicos las excluyen, se retiene con ellas.

Un término aprobado que un curador ha marcado después como obsoleto se publica con su estado, su motivo y su fecha de retiro prevista, para que cada catálogo pueda asignarlo a su propio marcador de obsolescencia.

Las aristas de relación se publican solo cuando se publican sus dos términos extremos. Los activos de columna se exportan de forma independiente, así que excluir un término no oculta los datos subyacentes.

### Excluir un término de la exportación {: #excluding-a-term-from-export }

Algunas columnas llevan datos auxiliares de la canalización, como identificadores de lote ETL, versiones de fila y marcas de tiempo de ingesta. Un término derivado de una columna así puede tener una definición exacta y aun así no ser vocabulario de negocio. El control **Excluir de la exportación de metadatos** retiene el término, y cualquier arista de relación que termine en él, de los catálogos en los que publica Provisa. Las columnas siguen exportándose como activos.

Lo que cuenta es si el negocio usa la palabra. Un identificador de lote ETL tiene un significado claro que pertenece a la ontología para los ingenieros, pero no a un catálogo de negocio junto a `customer` y `revenue`.

## Trabajar con la ontología {: #working-with-the-ontology }

Abra **Contexto** en la barra de navegación y luego **Ontología**. Sin ningún término abierto, la lista de términos ocupa todo el ancho de la página:

| Columna | Qué muestra |
| --- | --- |
| **Término** | El icono del rol del término y su nombre, con un icono de ojo cuando el término está Por revisar. |
| **Definición** | La primera línea de la definición. |
| **Estado** | Borrador, Aprobado, Obsoleto o Retirado. |
| **Anclado en** | La tabla o columna en la que está anclado el término, como enlace, y cuántas más hay, por ejemplo `+2`. Un término sin tabla ni columna propia muestra en su lugar su anclaje: Anclado, Anclado · a través de un borrador o No anclado. |
| **Relaciones** | Cuántas relaciones tiene el término. |

Cuando la página es demasiado estrecha para todas las columnas, se oculta primero **Definición** y después **Relaciones**.

Estos controles reducen la lista y se combinan:

- **Buscar** encuentra cualquier texto que muestre una fila, y la definición entera.
- Las píldoras de estado junto al cuadro de búsqueda cuentan los términos de cada estado. Haga clic en una para listar solo ese estado.
- La píldora **Por revisar**, tras las píldoras de estado, reduce la lista a los términos con hallazgos. Solo aparece cuando los hay, o mientras está activa.
- **Anclaje** reduce la lista a un anclaje.
- **Visibles para la IA** la reduce a los términos que la IA puede ver.
- **Relacionado con** la reduce a los términos con un vínculo Relacionado con.

Haga clic en un término para abrir su panel a la derecha. La lista se reduce a los nombres, y un término obsoleto o retirado conserva su estado junto a su nombre. Haga clic en otro nombre para cambiar de término. Cierre el panel, o vuelva a hacer clic en el término abierto, y la lista completa vuelve con la misma página, orden y filtros.

Haga clic en un término relacionado en el panel para abrirlo allí. **Volver a** y el nombre del término anterior, en la parte superior del panel, le devuelven al término del que venía. La dirección de la página siempre nombra el término abierto, así que puede copiarla como enlace. Si tiene cambios sin guardar, Provisa pregunta antes de salir del término.

El panel muestra el rol, el estado y el anclaje del término. Para una propiedad, el botón PII de la parte superior del panel muestra si el término está marcado, y su descripción emergente da el número de columnas que cubre la marca. Un término ⏚ atenuado nombra los borradores cuya aprobación lo anclaría. Un término obsoleto o retirado muestra quién cambió su estado y por qué. Un término con hallazgos se abre con una sección **Por revisar**: haga clic en un hallazgo para ver qué se encontró y la acción que lo corrige.

### Resumen de stewardship {: #stewardship-summary }

El resumen de stewardship está en la parte superior de **Contexto**, luego **Estado del contexto**. Tiene tres listas: los términos que la IA puede ver, los términos ⏚ atenuados que esperan cada uno una aprobación, con el término que hay que aprobar, y los términos aprobados que no alcanzan datos. Cada lista tiene su propio filtro, y cada término enlaza a su panel en la página Ontología.

**Aprobar borradores definidos y anclados** lista cada borrador que tiene definición y está anclado; desmarque aquellos cuya definición no sea correcta, y apruebe el resto a la vez. Necesita la capacidad `glossary_rw` para ver el botón.

### Ver primero el impacto {: #seeing-the-impact-first }

Aprobar, retirar y vincular un término cambian cada uno lo que alcanza datos. Antes de cualquiera de ellos, la página muestra lo que cambiaría la acción: cuántos términos pasan a estar anclados, ⏚ atenuados o no anclados, y a cuántas tablas gana o pierde ruta la IA. Por ejemplo, «Aprobar region ancla 3 términos y da a la IA una ruta a 2 tablas más». **Aprobar** abre la vista previa con su botón de confirmación, **Retirar** la muestra bajo el sucesor que elija, y anclar una tabla en el formulario de edición la muestra bajo la tabla antes de guardar.

**Editar** abre el término entero en un solo formulario. Guardar aplica todos los cambios juntos.

- **Cambie el nombre** del término para cambiar su redacción sin mover sus columnas. El nombre de un término debe ser único dentro de cada uno de sus dominios; crear o renombrar un término se rechaza solo cuando otro término con el mismo nombre ya pertenece a uno de sus dominios. Dos términos pueden llevar el mismo nombre cuando pertenecen a dominios distintos.
- **Añada una definición** escribiéndola, o haga clic en el botón de borrador de IA para generar un punto de partida. Al asistente se le dan la descripción y el tipo de cada columna vinculada, el nombre y la descripción de su tabla, y unos pocos valores de muestra leídos como usted a través de la vía gobernada (con máscaras y ocultación aplicadas, y ninguno para una columna sensible). También se le dan las definiciones de los términos relacionados que tienen una. El borrador define el concepto de negocio, no la columna, y no se guarda hasta que guarde el formulario. Cuando no se puede leer la tabla de una columna vinculada para obtener muestras (su origen no es accesible, o su rol no puede leerla), el asistente redacta sin las muestras de esa tabla y nombra las tablas que no dieron ninguna.
- **Reclame columnas** para mover columnas de otros términos a este, o elija **Mover a término** junto a una de sus propias columnas. Cada columna pertenece a un término. Las columnas de clave siguen a su clase y no pueden moverse. Una clase reclama en su lugar las columnas con etiqueta de identificador, en **Reclamar columnas identificadoras**, como describe [Columnas identificadoras que reclama una clase](#identifier-columns-a-class-claims).
- **Ancle tablas** en una clase, o quítelas.
- **Marque PII** en una propiedad.
- **Añada una relación**, eligiendo su tipo. Cambie el tipo de una arista existente en el sitio en lugar de eliminarla y volver a añadirla.
- **Asigne expertos** por ID de usuario, como `expert` o `author`.

Junto a Editar, el panel ofrece las acciones de estado que permite el término: **Aprobar** un borrador definido, **Marcar obsoleto** un término aprobado, **Retirar** cualquier término en servicio, y **Restaurar** uno obsoleto o retirado.

Desde el menú ✨, **Definiciones** rellena cada definición vacía en una pasada y nunca sobrescribe el texto de una persona. **Relaciones** añade aristas tipadas en toda la lista de términos; se descartan las propuestas que nombran términos desconocidos, el mismo término dos veces o un tipo no reconocido. Cada Relacionado con que añade se lista para revisión, como describe [Cómo elige el asistente de relaciones](#how-the-relationship-assistant-chooses). Ambos asistentes trabajan dentro de los dominios seleccionados en ese momento en el filtro de dominio: lo que leen, proponen y escriben se limita a esos dominios.

Pase el cursor sobre el estado **Borrador** en el panel de un término para ver si el término aún necesita una definición (ponga un alias a la columna o añada una) o solo su aprobación. Cuando un término en borrador o aprobado no alcanza datos, una nota bajo **Anclaje** lo dice. Relacione el término con uno que tenga datos.

### Encontrar términos en documentos y tablas {: #finding-terms-in-documents-and-tables }

**Find terms**, en el menú ✨, propone términos nuevos a partir de una fuente en la que su organización ya escribe sus definiciones. Cada propuesta llega a una cola de revisión como borrador, con los pasajes de los que procede. Nada se une a la ontología hasta que lo acepta. Necesita el derecho de curar el glosario.

Elija de dónde vienen los términos y luego los dominios en los que trabaja. Los términos nuevos se colocan en esos dominios.

| Fuente | Qué se lee | Modelo de IA |
| --- | --- | --- |
| **Un documento**, de la biblioteca de referencia | Un documento que ya está en la biblioteca | Sí |
| **Un documento**, como archivo nuevo | PDF, Word (`.docx`), Markdown, HTML, texto sin formato o XML de eCFR. Se une a la biblioteca de referencia como propuesto | Sí |
| **Un documento**, como URL | Una página o archivo servido por `http` o `https`, obtenido una vez. Se une a la biblioteca de referencia como propuesto | Sí |
| **Una tabla**, Terms and definitions | Una fila por término: una columna de término y una columna de definición | No |
| **Una tabla**, Text to read | Un pasaje por fila: una columna de ID y una columna de texto | Sí |

**Documentos.** El modelo de IA lee los pasajes del documento en busca de los conceptos que define y usa, como conceptos de negocio, roles, políticas y normativas. Nunca propone una persona ni una empresa con nombre. Las variantes de un mismo concepto se convierten en sinónimos de un solo candidato. La definición de un candidato lleva la insignia **Defined in the document** cuando un pasaje la define de forma explícita, o **Synthesized** cuando se extrae de varios pasajes. Una normativa publicada en eCFR se puede leer directamente de su API XML, citada por sección y por cada término definido:

```text
https://www.ecfr.gov/api/versioner/v1/full/2026-10-15/title-31.xml?part=1010&section=1010.311
```

**Una tabla de términos y definiciones.** Úsela para un diccionario de datos, un glosario de negocio guardado como filas, o cualquier tabla registrada que ya empareje un término con su definición. Elija su dominio, la tabla, la columna de término y la columna de definición. No se consulta ningún modelo, así que no hace falta configurar ninguno y nada cuenta contra el presupuesto de IA de su rol. Cada fila se ofrece como un término cuya definición lleva la insignia **Defined in the table**. Las filas que nombran el mismo término se convierten en un candidato: la definición de la primera fila es su definición, y las demás se conservan como pasajes de apoyo. El análisis termina en cuanto lo inicia.

**Una tabla de texto.** Úsela para documentación guardada como filas, como texto de políticas o artículos de una base de conocimiento. Elija el dominio, la tabla, una columna de ID y una columna de texto. El modelo lee cada fila como un pasaje, y cada propuesta cita las filas de las que procede por su ID. Deje fuera el texto transaccional, como los tickets de soporte. Rara vez define un término.

En ambos casos una tabla se lee como la lee su rol activo, así que se aplican sus reglas de filas y sus máscaras, y ningún texto que usted no pueda leer llega al modelo. Un análisis de tabla no añade nada a la biblioteca de referencia. Si un límite de filas corta la lectura, el análisis se rechaza y nombra el límite, porque un análisis de parte de una tabla dejaría filas fuera sin decirlo.

**El modelo y su presupuesto.** Un análisis que lee texto usa el modelo de IA que su organización eligió para **Find terms** en **Admin → AI Models**. Hasta que se elija uno, el análisis se rechaza y el mensaje indica dónde configurarlo. Un análisis de texto cuenta contra el presupuesto de IA de su rol, y una tabla cuyas filas no cabrían en el presupuesto se rechaza antes de que empiece el análisis. Un análisis en curso muestra su modelo y su progreso, y **Cancel scan** lo detiene.

**Revisión.** La cola de revisión de cada análisis lista cada candidato como un término nuevo, un duplicado de un término existente, u otro nombre de uno. **Accept** añade un término nuevo, **Merge** integra un candidato en el término con el que coincide, y **Reject** lo descarta. **Accept selected** decide muchos a la vez, como cada uno propone. **Propose relationships** ejecuta después el asistente de relaciones sobre la ontología, incluidos los términos que acaba de aceptar. **Scan again** vuelve a leer el documento o la tabla. Las decisiones anteriores se mantienen, y el nuevo análisis muestra solo lo que la ontología aún no tiene y lo que coincide con sus términos.

## Consultar la ontología {: #querying-the-ontology }

La ontología es un esquema que puede consultar, llamado `ontology`, junto al esquema `meta` que describe la estructura del modelo. Sus tablas empiezan con un guion bajo, así que la tabla propia de una clase nunca comparte nombre con una de ellas.

| Tabla | Una fila por |
|---|---|
| `_terms` | Término, con su estado, su anclaje, su definición y si es una clase, una propiedad o ambas |
| `_term_refs` | Vinculación de una propiedad a una columna, con la tabla y el dominio de la columna |
| `_term_edges` | Relación entre dos términos, con su tipo |
| `_domains` | Dominio al que pertenece un término |
| `_experts` | Experto o autor asignado a un término |
| `_axioms` | Enunciado de la ontología en RDFS, OWL y SKOS |
| `_closure` | Término emparejado con cada término del que es un tipo, a cualquier profundidad, y consigo mismo |

Una vinculación enlaza un término con una columna del esquema `meta`, así que puede unir `ontology._term_refs` con `meta.table_columns` y `meta.registered_tables`. Las tablas de la ontología son de solo lectura. Cambian a medida que usted cura términos.

Solo lee un término cuando alcanza uno de sus dominios. Un término sin dominio es visible para todos, igual que un término de empresa (`*`). Una relación o un axioma es visible cuando lo son sus dos términos.

### La ontología en SPARQL {: #the-ontology-in-sparql }

SPARQL devuelve la ontología en los vocabularios estándar, así que una herramienta RDF la lee como lee cualquier ontología OWL:

- una clase es una `owl:Class`, y una relación de tipo entre clases es `rdfs:subClassOf`;
- una propiedad es una `owl:DatatypeProperty`, o una `owl:ObjectProperty` cuando cada columna que vincula es una clave hacia una tabla con clase;
- el `rdfs:domain` de una propiedad es la clase de cada tabla de la que vincula una columna, y su `rdfs:range` es la clase a la que llevan sus claves o el tipo XML Schema de sus columnas;
- una relación de tipo entre propiedades es `rdfs:subPropertyOf`;
- cada término tiene su nombre como `skos:prefLabel` y su definición como `skos:definition`.

Un término se nombra por su IRI de vocabulario, `<your Provisa address>/vocab/term/<name>`, la IRI que tipa las filas de las tablas que ancla. Un término retirado ya no es ahí una clase ni una propiedad. Conserva su etiqueta y su definición, enuncia `owl:deprecated` con el valor `true` y apunta a su sucesor con `dcterms:isReplacedBy` cuando un curador nombró uno.

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl:  <http://www.w3.org/2002/07/owl#>
PREFIX skos: <http://www.w3.org/2004/02/skos/core#>

SELECT ?class ?parent ?label WHERE {
  ?class a owl:Class ; rdfs:subClassOf ?parent .
  ?parent skos:prefLabel ?label .
}
```

Una consulta puede unir la ontología con las filas que usted lee. Las instancias de una clase incluyen las de cada clase que es un tipo de ella, a cualquier profundidad:

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX term: <https://your-provisa/vocab/term/>

SELECT ?party ?class WHERE {
  ?party a ?class .
  ?class rdfs:subClassOf* term:Party .
}
```

Una propiedad funciona igual: `?x ?p ?v . ?p rdfs:subPropertyOf* term:amount` lee los valores de cada propiedad que es un tipo de `amount`. Obtiene las instancias de las tablas que lee, así que una clase cuyas tablas no puede leer no añade ninguna.

Los mismos enunciados son filas de `ontology._axioms` en SQL, y los pares de tipo, cerrados a cualquier profundidad, son filas de `ontology._closure`. GraphQL, Cypher y los demás lenguajes de consulta no ofrecen estas dos tablas.

### Filtro de dominio y comodines {: #domain-filter-and-wildcards }

El filtro de dominio, en la barra superior de cada superficie de consulta, selecciona los dominios en los que trabaja una sesión. Tiene dos efectos distintos según cómo se haga referencia a los objetos.

Un comodín (un patrón de nodo o de relación de Cypher sin etiqueta ni tipo, una ruta de longitud variable (`[*]` o `[*1..n]`), una tripleta SPARQL con un predicado o una clase sin vincular, una búsqueda, o un listado de esquema o de catálogo) alcanza solo los objetos de los dominios seleccionados (incluidos los dominios del sistema). Lo que su rol pueda leer en otros dominios queda fuera de alcance.

Una referencia explícita (una etiqueta, un tipo de relación, una tabla, una columna, una clase o un predicado con nombre) alcanza lo que su rol pueda leer, independientemente de los dominios seleccionados. El filtro nunca amplía el acceso; solo restringe lo que alcanzan los comodines.

Una consulta que genera el producto no contiene comodines. Cuando abre una vista como consulta, o cuando Polly o la superficie de lenguaje natural escribe una, cada etiqueta, tipo de relación, tabla y predicado se expande a partir de la vista o del filtro en el momento de generarla. La consulta devuelve el mismo resultado para cualquier persona cuyo rol pueda leer esos nombres, sea cual sea su filtro de dominio.

## Véase también {: #see-also }

- [Resolución de entidades y datos maestros](entity-resolution.md) trata las entidades, los registros maestros y los sistemas MDM externos.
- [Exportación de metadatos](metadata-export.md) explica cómo se publican los términos y las relaciones en catálogos de datos externos.
- [Linaje a nivel de columna](lineage.md) explica el explorador de linaje y cómo una columna física informa de los términos vinculados a ella.

## El esquema de la ontología {: #the-ontology-schema }

El esquema de sistema `ontology` permite consultar el vocabulario desde SQL, GraphQL, Cypher, REST y MCP, las mismas superficies que usa para sus propios datos. Está junto a `meta`, que contiene la estructura del modelo; `ontology` contiene su significado.

El esquema tiene dos partes: vistas de definición y tablas de clase.

### Vistas de definición {: #definition-views }

Cinco vistas exponen el contenido del glosario:

| Vista | Contenido |
| --- | --- |
| `_terms` | Cada término: su nombre, rol (clase, propiedad, concepto), definición, estado y anclaje. |
| `_term_refs` | Cada vinculación de término a columna: el nombre del término, la fuente, la tabla y la columna. |
| `_term_edges` | Cada arista de relación: término de origen, tipo de arista y término de destino. |
| `_domains` | Pertenencia a dominios: el nombre del término y cada dominio al que pertenece. |
| `_experts` | Asignaciones de expertos: el nombre del término, el ID de usuario y el rol (`expert` o `author`). |

Una sexta vista, `_axioms`, contiene cada tripleta RDFS/OWL/SKOS que el esquema puede expresar, una fila por tripleta, con las columnas `subject`, `predicate`, `object`, `object_iri` y `object_literal`. `object` nombra el objeto cuando es un término; `object_iri` lo contiene cuando es una IRI, y `object_literal` cuando es un literal. Una de las tres contiene el valor en cada fila. Las herramientas que prefieren tripletas a filas tabulares leen de aquí.

Una **vinculación de término**, es decir, un término vinculado a una columna y registrado en `_term_refs`, es distinta de una vinculación de comando. Una vinculación de término dice qué significa una columna; una vinculación de comando conecta una función al pipeline de consultas.

### Tablas de clase {: #class-tables }

Cada término de clase que no está retirado se convierte en una vista del esquema `ontology` con el nombre de ese término, con los espacios sustituidos por guiones bajos. Una clase anclada en una tabla produce una vista; una clase anclada en varias tablas produce la unión de esas tablas.

Una tabla que requiere un parámetro queda fuera de la vista, porque no se puede leer sin un valor. Puede seguir consultándola por su propio nombre. Una tabla cuyos parámetros son todos opcionales se incluye. Una clase anclada solo en tablas que requieren un parámetro no tiene vista; `GET /admin/glossary/terms` devuelve el motivo en el campo `class_refused` del término.

En una vista de unión aparecen las filas de cada tabla incluida. La columna `_source_table` identifica de qué tabla viene cada fila, ya que contiene el nombre calificado de la tabla, `domain.table`. Una columna de propiedad que una tabla de origen no vincula es `NULL` para sus filas. Una propiedad vinculada a varias columnas de una misma tabla se convierte en una columna de matriz.

Cada columna de una vista de clase corresponde a una propiedad vinculada. La vista se gobierna mediante el mismo pipeline que cualquier otra lectura.

**Ejemplo.** Una clase `customer` anclada en `sales.customers` y `crm.contacts`, con una propiedad `name` vinculada a `customers.name` y `contacts.full_name`, y una propiedad `segment` vinculada solo a `customers.segment`:

```sql
-- rows from both tables; segment is NULL for crm.contacts rows
SELECT _source_table, name, segment
FROM ontology.customer
WHERE segment = 'enterprise';
```

### Derechos de lectura {: #read-rights }

Aquí se aplican las mismas reglas de gobernanza que a sus propias tablas.

Un término aparece en las vistas de definición solo si usted alcanza al menos uno de sus dominios. Un término sin dominio es visible para todos. Una fila de vinculación aparece solo cuando su columna se le sirve. Una arista aparece solo cuando sus dos términos le son visibles. Una columna de propiedad en una vista de clase aparece solo cuando se sirven sus columnas subyacentes.

No hace falta ningún acceso especial. Si puede consultar una tabla, puede consultar los términos de clase que la incluyen, en todos los lenguajes de consulta. La capacidad `glossary_read` abre las vistas de definición, no las tablas de clase.

### SPARQL {: #sparql }

El punto de acceso SPARQL sirve el esquema `ontology` como una ontología RDFS/OWL/SKOS estándar. Cada término de clase se convierte en una `owl:Class`, cada arista de tipo en `rdfs:subClassOf`, cada término de propiedad en `owl:DatatypeProperty` u `owl:ObjectProperty` con `rdfs:domain` y `rdfs:range`, las aristas de subpropiedad en `rdfs:subPropertyOf`, los nombres en `skos:prefLabel` y las definiciones en `skos:definition`. Se aplican los mismos derechos de lectura.

La IRI base de todos los términos se deriva del ajuste `server.public_url`, bajo la ruta `/vocab/term/`. Un término de clase llamado `customer` tiene la IRI `{public_url}/vocab/term/customer`.

Tres consultas que escribiría un ontólogo:

**Encontrar todos los subtipos de Party, a cualquier profundidad:**

```sparql
PREFIX : <{public_url}/vocab/term/>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>

SELECT ?c WHERE {
  ?c rdfs:subClassOf* :Party .
}
```

**Encontrar clientes con un valor de segmento, usando la IRI del término:**

```sparql
PREFIX : <{public_url}/vocab/term/>

SELECT ?x ?s WHERE {
  ?x a :Customer ;
     :segment ?s .
}
```

**Listar todas las propiedades declaradas en Customer con sus rangos:**

```sparql
PREFIX : <{public_url}/vocab/term/>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>

SELECT ?p ?range WHERE {
  ?p rdfs:domain :Customer ;
     rdfs:range ?range .
}
```

Sustituya `{public_url}` por la dirección pública de su despliegue, tal como esté configurada en `server.public_url`.
