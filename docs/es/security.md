# Modelo de seguridad {: #security-model }

Cada consulta pasa por la misma gobernanza, sea cual sea el lenguaje en que se escribe (GraphQL, SQL, Cypher) y la vía por la que llega (REST, gRPC, Arrow Flight, JDBC, WebSocket). No hay forma de rodearla.

Las comprobaciones se hacen en orden. Una petición tiene que superar cada una antes de que se mire la siguiente.

[Modelo de acceso](access-model.md) explica cómo el alcance, las capacidades, las restricciones de lectura y las restricciones de escritura se combinan en los derechos de un rol.

## Siete dimensiones {: #seven-dimensions }

Siete dimensiones gobiernan el acceso a los datos y a las funciones de procesamiento.

| Dimensión | Pregunta que responde | Dónde se define |
|-----------|---------------------|-----------------|
| Capacidades | ¿Qué funciones puede usar un rol? | [Modelo de derechos](#rights-model) |
| Dominios | ¿A qué tablas y entradas del catálogo llega un rol? | [Capa 2: Acceso por dominio](#layer-2-domain-access) |
| Restricciones de columna y restricciones de escritura | ¿Qué columnas puede leer o escribir un rol? | [Modelo de permisos de columna](#column-permission-model) |
| Alcances de columna | ¿Hasta dónde llega una columna más allá de los roles nombrados? | [Modelo de permisos de columna](#column-permission-model) |
| Máscaras | ¿Qué valor le muestra a un rol una columna que lee? | [Enmascaramiento de columnas](#column-level-masking) |
| Reglas de filas | ¿Qué filas de una tabla alcanzable ve un rol? | [Seguridad de nivel de fila (RLS)](#row-level-security-rls) |
| Regiones | ¿Dónde se pueden almacenar y procesar los datos? | [Residencia de datos](#data-residency) |

Quién tiene estos derechos lo decide cómo se tienen los roles: asignados directamente, derivados de los atributos del usuario o montados en el momento de la solicitud como un meta-rol. Consulte [Roles: concedidos, derivados y meta](#roles-granted-derived-and-meta).

Los datos ficticios son una protección del entorno (un entorno de prueba sirve las columnas sensibles falseadas a todos los roles), no una dimensión del acceso.

### La identidad es la frontera {: #identity-is-the-boundary }

Provisa nunca autoriza a una persona. Su proveedor de identidad demuestra quién es alguien. A partir de ahí, una solicitud lleva solo sus roles y sus valores de atributo, más la región por la que llegó. Cada restricción de columna, restricción de escritura, máscara, regla de filas y decisión de residencia se escribe solo sobre eso, así que una regla sigue funcionando cuando las personas cambian de puesto.

Por eso tampoco ninguna restricción de lectura nombra a un individuo. Una regla por persona hay que revisarla cada vez que cambia el puesto de esa persona, y el número de reglas crece con la plantilla en lugar de con el número de puestos. Los derechos escritos sobre roles y atributos crecen con la estructura de la organización. Lo que se concede a una persona es un rol, o un derecho que selecciona dentro del techo del rol. Consulte [Restricciones de lectura y concesiones](access-model.md#read-constraints-and-grants).

Los roles vienen de los claims del proveedor de identidad. Cuando el proveedor no los lleva, vienen del almacén de asignaciones propio de Provisa (`assignments_source`, consulte [Autenticación](#authentication)). Los valores de atributo vienen del proveedor, y el registro propio de una organización sobre un miembro puede sustituir uno.

Para equipos pequeños y desarrollo, Provisa incluye un proveedor de identidad mínimo. El proveedor `basic` mantiene cuentas locales, que se gestionan en Admin › Security › Local users. Hace las veces de proveedor de identidad y no cambia nada de la autorización, así que un equipo puede empezar con cuentas locales y pasar más adelante al proveedor de su organización sin cambiar ninguna regla.

### Jerarquías y herencia {: #hierarchies-and-inheritance }

Las capacidades y los dominios forman jerarquías, cada una con sus propias reglas.

Un rol tiene la unión de sus propias capacidades, restricciones de columna, restricciones de escritura y residencia y las de cada antepasado. Las reglas de filas se combinan de otra forma. La regla propia de un rol se mantiene, y cuando no tiene ninguna, las reglas de sus antepasados se combinan con OR. Añadir un padre nunca levanta una regla de filas. Los límites de tasa y propiedades similares vienen del propio rol o del primer antepasado que defina uno, buscado en profundidad. El alcance de dominio no pasa de un rol a otro; cada rol nombra su propio alcance. Nada en el modelo resta. Consulte [Herencia de roles](#role-inheritance).

Conceder a un rol un dominio padre extiende su alcance a cada dominio que cuelga de él, a cualquier profundidad, incluidos los dominios que se añadan después. El alcance fluye hacia abajo y nunca hacia arriba. El filtro de filas de un dominio padre se combina con AND en las tablas de cada dominio hijo. Las columnas `own-domain` son una excepción: solo se sirven a los roles a los que se concedió directamente el dominio hijo, aunque la restricción de columna nombre a un rol que llega a ese dominio a través de un padre. Consulte [Jerarquía de dominios](access-model.md#domain-hierarchy).


## Modelo por capas {: #layered-model }

### Capa 0: Filtrado de introspección {: #layer-0-introspection-filtering }

A un rol solo se le muestran las tablas a las que llega su `domain_access` y las columnas que permiten sus reglas `visible_to`. Todo lo demás no existe para ese rol. No se puede consultar, autocompletar ni adivinar. El esquema GraphQL, el catálogo SQL y el explorador de esquema del editor de consultas muestran la misma vista acotada.

Consulte [Visibilidad del esquema](#schema-visibility).

### Capa 1: Acceso público {: #layer-1-public-access }

Una columna publicada con el ámbito `public` se sirve a todos los roles de la organización, incluso a uno cuyo `domain_access` no llega al dominio de la tabla. Ese rol ve la tabla con sus columnas públicas y nada más. Una columna con el ámbito `listed` muestra el nombre de su tabla y su propio nombre en el catálogo de cada rol, y no sirve nada. Nada es `listed` ni público hasta que quien registró la tabla lo decide. Consulte [Columnas públicas](#public-columns).

### Capa 2: Acceso por dominio {: #layer-2-domain-access }

Cada rol tiene una lista `domain_access` de ID de dominio, y una consulta que toca una tabla de otro dominio se rechaza antes de ejecutarse. Es la frontera gruesa de propiedad. Un rol de RR. HH. no llega a las tablas de finanzas, se escriba como se escriba el SQL.

Consulte [Modelo de derechos](#rights-model).

### Capa 3: Seguridad a nivel de fila {: #layer-3-row-level-security }

Una vez resuelto el acceso por dominio, el filtro de filas del rol para cada tabla se añade a cada `SELECT` como predicado `WHERE` y se evalúa sobre los datos sin procesar. Un gerente regional que ejecuta `SELECT *` sobre la tabla compartida de pedidos sigue recibiendo solo las filas de su región.

Consulte [Seguridad a nivel de fila (RLS)](#row-level-security-rls).

### Capa 4: Visibilidad y enmascaramiento de columnas {: #layer-4-column-visibility-and-masking }

Una columna cuya lista `visible_to` deja fuera a su rol desaparece del resultado. Una columna enmascarada ve sus valores sustituidos antes de que salgan del servidor, mediante una expresión regular, una constante o un truncamiento. Eso se cumple en todos los lenguajes de consulta y todos los formatos de salida.

Consulte [Modelo de permisos de columna](#column-permission-model) y [Enmascaramiento de columnas](#column-level-masking).

### Capa 5: Protección de predicados {: #layer-5-predicate-guard }

No puede filtrar por una columna enmascarada. `WHERE` y `HAVING` la rechazan al analizar la consulta. De lo contrario, quien llama podría recuperar el valor real por búsqueda binaria, filtro a filtro, aunque cada resultado que viera estuviera enmascarado.

### Gobernanza de relaciones (V002) {: #relationship-governance-v002 }

Un join de SQL tiene que seguir una relación registrada y aprobada, y cualquier otro join se rechaza. Cada relación lleva un motivo y una descripción que explican a las personas y a la IA por qué existe ese camino. Entiéndalo como una política de gobernanza más que como una frontera de seguridad. Las capas 2 a 5 se mantienen sean como sean los joins, así que saltarse la comprobación no expone nada que el rol no pudiera leer con dos consultas separadas. Los intentos de saltársela quedan registrados.

Hay dos formas de pasar V002. La primera es una capacidad: un rol con `ignore_relationships` puede unir relaciones que el catálogo no cubre. De los roles predefinidos solo la tiene `modeler`, porque su trabajo es averiguar el modelo; `analyst` no la tiene.

La segunda necesita dos cosas a la vez:

1. **Indicador del rol**: `relationship_guard: false` en la definición del rol (el valor predeterminado es `true`).
2. **Exclusión por consulta**: el comentario `--relationship-guard=false` en el SQL, o `// relationship-guard=false` en el Cypher.

Cualquiera de las dos por sí sola no hace nada.

**El modo de alta seguridad fija la comprobación.** Con `security.mode: high` ninguna de las dos formas funciona. `ignore_relationships` y `relationship_guard: false` se ignoran, y cada join debe estar en el catálogo aprobado. La redundancia es intencionada, de modo que un rol de producción que recibió la capacidad por error sigue sin poder salirse del modelo.

**GraphQL** omite V002. Sus relaciones vienen del modelo, así que ya están aprobadas.

**SQL y Cypher** aplican V002 de forma predeterminada, con la exclusión de dos condiciones descrita arriba.

**pgwire** aplica la misma comprobación que SQL. El comentario `--relationship-guard=false` se elimina antes de que la consulta llegue a la base de datos.

---

Las capas se suman. Un rol con acceso por dominio, filtros de filas y columnas enmascaradas tiene todo ello en vigor a la vez. Añadir una fuente, una columna o una relación no obliga a tocar cada regla, porque cada capa se configura por separado y se aplica a cualquier consulta que llegue a lo que gobierna.

---

## Modelo de derechos {: #rights-model }

Un rol tiene capacidades, y una capacidad abre una función: consultar, registrar orígenes, editar el glosario, gestionar comprobaciones de calidad de datos. Lo que la función lee o cambia después lo limitan las restricciones de lectura y las restricciones de escritura del rol. Ninguna capacidad va más allá de ellas, y ningún rol es superusuario. Omitir el gobierno de relaciones también es una capacidad, que tiene el rol estándar Modeler, y el modo de alta seguridad la ignora.

Provisa incluye roles estándar, desde Viewer hasta Org admin, y usted crea sus propios roles como hijos de ellos. Cada rol estándar hace un trabajo. Developer redacta el modelo y no escribe datos; Data writer escribe datos; Member admin gestiona los miembros y sus roles. [Modelo de acceso](access-model.md#capabilities) lista cada rol estándar y lo que añade.

Puede tener varios roles y, de forma predeterminada, actúa con su unión. Lo que puede hacer en un entorno viene solo de los roles que se le asignan allí, así que producción se restringe asignando roles más estrechos en ella. [Entornos](environments.md#authorization) muestra cómo.

### Herencia de roles {: #role-inheritance }

Los derechos y las listas de roles se heredan de forma distinta.

| | El rol hijo obtiene |
|---|---|
| **Derechos** (capacidades, dominios, regiones) | Lo que se le da al hijo, acotado a lo que tienen sus roles padre |
| **Listas de roles** (restricciones de columna, y los roles que nombra una métrica, función o webhook) | Cada lista que nombra a un rol padre admite también al hijo, junto a las listas que nombran al hijo |

Un rol nombra a sus padres en la página Seguridad, en "Hereda de". Un rol padre que tiene `query` y `export` puede darle a un rol hijo solo `query`. Ese hijo tiene `query`. Guardar `export` en el rol hijo se rechaza, nombrando ese derecho, porque ningún padre tiene `export`. Un rol sin padres tiene exactamente lo que usted le da.

Solo puede dar a un rol hijo alcance a un dominio si usted mismo tiene ese dominio.

Los filtros de filas siguen la misma lógica. El predicado de filas de un rol hijo es la regla propia del hijo AND el OR de las reglas de cada padre. Un rol padre sin regla de filas permite todas las filas, así que un padre permisivo quita esa restricción al rol hijo.

Las propiedades (límite de tasa, límite de filas, variables de sesión) vienen primero del propio rol. Cuando un rol no define ninguna, la aporta el primer antepasado que la declare. Los padres se recorren en profundidad, en el orden en que se declaran.

Nada en el modelo resta. Un rol al que le debe faltar una capacidad heredada necesita padres más estrechos. [Modelo de acceso](access-model.md#no-deny) trata cada uno de los demás usos de una denegación.

## Roles: concedidos, derivados y meta {: #roles-granted-derived-and-meta }

Tres tipos de rol funcionan juntos en el modelo de acceso de Provisa. La página Roles lista los dos primeros juntos; un meta-rol nunca se lista.

### Roles concedidos {: #granted-roles }

Un rol concedido se asigna directamente a un usuario. Tiene capacidades, acceso por dominio y filtros de filas. Cuando un rol hijo tiene roles padre, el hijo tiene lo que se le da, acotado a lo que tienen los roles padre. Un rol padre que tiene un derecho no lo pasa automáticamente a un rol hijo. Al hijo hay que darle el derecho de forma explícita, y solo se le pueden dar derechos que tenga al menos un padre. Las listas de roles funcionan de otra forma. Una restricción de columna, métrica, función o webhook que nombra a un rol padre admite también a cada rol hijo, sin ninguna acción explícita. Un rol sin capacidades no puede hacer nada con los datos. Puede llevar un nombre o valores de sesión, ser nombrado por un comando o servir de padre al que solo nombran listas de roles.

Para saber cómo se resuelven las entradas de máscara a lo largo de la cadena de roles, consulte [Enmascaramiento de columnas](#column-level-masking).

### Asignaciones que caducan y sin uso {: #expiring-and-unused-grants }

Una asignación que Provisa mantiene puede terminar. Una asignación concedida con caducidad deja de tenerse desde ese instante, en cada solicitud. Un rol puede indicar `inactivity_days`: una asignación de ese rol de la que ninguna solicitud ha dependido durante más tiempo, contado desde el más reciente entre su último uso y su creación, se elimina. Los roles que vienen de las reclamaciones o asignaciones de roles de un proveedor de identidad los limita en el tiempo el proveedor; fije allí su caducidad. Los roles derivados y los meta-roles nunca caducan.

Una solicitud dependió de un rol cuando ese rol la atendió por sí solo o, cuando la solicitud actúa como varios roles, cuando una restricción de columna de una tabla que la sentencia leyó nombra al rol. Actuar como «Todos» no cuenta como usado cada rol que se tiene. El último uso de una asignación se registra como mucho una vez al día.

Cada 15 minutos, el barrido de cada organización elimina las asignaciones caducadas y sin uso y registra cada una en el registro administrativo como `role.expired` o `role.removed_inactive`. Donde el correo saliente está configurado, también en una implantación de una sola organización, el titular y los administradores de la organización reciben un correo `auth.role_grant_notice_days` días (7 por defecto) antes de que termine una asignación, y los administradores reciben otro cuando se elimina; donde no hay correo configurado, la entrada del registro es la constancia. Estos avisos se envían sea cual sea la preferencia de correo del usuario.

### Concesiones por dirección de correo {: #grants-by-email-address }

Una concesión de rol puede nombrar a una persona por su dirección de correo en lugar de por su id de usuario. Cada inicio de sesión registra si el proveedor de identidad verificó la dirección de correo de la persona. Una concesión por correo solo se vincula a una cuenta cuya dirección verificó el proveedor de identidad al iniciar sesión. Una dirección escrita por el titular de una cuenta local, o una que el proveedor nunca verificó, no coincide con nadie. La concesión espera como concesión pendiente hasta que una persona inicia sesión con esa dirección verificada, y en ese momento se vincula.

La concesión va a la persona que avala el proveedor de identidad. Quien controla un nombre de usuario no controla automáticamente las concesiones dirigidas al correo de ese nombre.


### Roles derivados {: #derived-roles }

Un rol derivado procede de los atributos de un usuario. La organización declara qué atributos se convierten en roles (`derived_roles`), cada uno con una descripción. Para cada atributo declarado `a` cuyo valor `v` aportan los atributos del usuario, el usuario tiene el rol padre `a` y su rol de valor `a__v`: `region = eu` da `region` y `region__eu`. Sin valor, no tiene ninguno de los dos roles.

El registro propio de la organización sobre un miembro prevalece sobre lo que aporta el proveedor de identidad. Cuando ambos nombran el mismo atributo, se usa el valor de la organización y el del proveedor se marca como sustituido.

Los roles derivados no llevan derechos y nunca se asignan a mano. Una restricción de columna, una máscara o una regla de filas los nombra exactamente como nombra un rol concedido; una solicitud los nombra en `X-Provisa-Role` y actúa como ellos.

En la página Roles, cada atributo declarado es un rol padre marcado como *derivado*, con sus roles de valor listados debajo a medida que se ven sus valores. **+ Rol → Derivado de un atributo** declara uno. Su panel muestra el atributo, su descripción, los valores vistos hasta ahora y cada máscara, regla de filas y restricción de columna que lo nombra a él o a uno de sus roles de valor. No tiene controles para concederlo. La descripción de un rol de valor se genera: "Se tiene cuando el region del usuario es eu".

Declárelos en la configuración como una lista:

```yaml
derived_roles:
- attribute: region
  description: The subsidiary a member works for; region__eu marks EU staff.
```

Piense en un JWT: sus claims son hechos sobre la persona. Los roles derivados convierten hechos elegidos en roles, de modo que una restricción de columna puede dirigirse a ellos sin crear un rol por combinación.

### Meta-roles

Cuando una solicitud nombra más de un rol, Provisa construye un meta-rol efímero identificado como `meta:<ids sorted, joined by +>`. Es un único hijo de cada rol del conjunto nombrado. Todo el pipeline se ejecuta entonces con él como un rol único normal.

Los derechos son la unión de los de cada miembro. Los filtros de filas son el OR del filtro resuelto de cada miembro; si algún miembro que lee una tabla no tiene filtro, el meta-rol tampoco: sin filtro significa todas las filas. Un meta-rol nunca se guarda, se lista ni se exporta. Se reconstruye a partir de sus miembros cuando cambia el modelo.

Las columnas de cada fila se enmascaran y muestran según los roles cuyo filtro de filas admitió esa fila. De esos roles se aplica la lectura menos restrictiva de la columna, y un rol que no admitió la fila no aporta nada a cómo se lee. Las máscaras se aplican donde se lee la tabla, antes de cualquier join o agregación, de modo que una agregación lee los valores enmascarados. Las escrituras se comprueban del mismo modo: una columna se escribe en una fila solo donde un rol que tiene una restricción de escritura sobre esa columna admite la fila.

El registro de auditoría nombra cada rol que actúa, no el id del meta-rol. Como un meta-rol nunca se guarda, no tiene descripción propia. Dondequiera que se muestre una, su descripción es la de sus miembros, cada id con la suya.

### Descripciones {: #descriptions }

Cada rol y cada regla de filas dice para qué sirve. Una revisión de acceso lee quién puede ver qué y por qué. Un rol o una regla que nadie sabe explicar es uno que nadie puede revisar, así que la descripción es obligatoria. Un rol, un rol padre derivado o una regla de filas con la descripción vacía es rechazado por la carga de configuración, la API de administración y la UI, con el motivo. Las listas Roles y Reglas de filas muestran cada descripción, y sus paneles de detalle la muestran y la editan.

Un rol tiene una descripción, no una por dominio. Si un rol general no describe sus responsabilidades dentro de un dominio concreto, ese dominio necesita un rol propio, normalmente un hijo del rol general, que hereda sus derechos y describe lo que hace allí.

### Cómo nombra roles una solicitud {: #how-a-request-names-roles }

Un cliente envía un rol, o un conjunto separado por comas, en `X-Provisa-Role`. Cada rol nombrado debe tenerse. Un rol que no está asignado a la identidad se rechaza por su nombre.

Los derechos y los datos siguen solo a los roles con los que actúa la solicitud. Tener un rol no es actuar como él. Un rol es ese rol; dos o más actúan como su meta-rol. Un rol que actuara trayendo consigo los derechos de cada rol que se tiene no significaría nada, así que una solicitud obtiene el mínimo privilegio y el registro de auditoría nombra exactamente lo que actuó.

Los roles derivados nombrados entran como calificadores. Un calificador no tiene derechos, acceso por dominio, máscaras ni filtros de filas propios, así que no es miembro de los derechos del meta-rol. Como miembro sin máscaras desenmascararía todas las columnas, y como uno que no lee ninguna tabla acabaría con cualquier OR de filtros de filas. Entra solo en las listas de roles. Una restricción de columna o entrada de máscara que nombra `region__eu` alcanza a una solicitud que nombra ese calificador junto con un rol concedido.

Un cliente MCP nunca actúa más allá de los roles que se le dieron. Un cliente remoto solo nombra roles que posee el principal de su token. Un cliente local por stdio solo nombra roles dentro del conjunto fijado en `mcp.role` (`PROVISA_MCP_ROLE`), y actúa como ese conjunto cuando no nombra ninguno; cualquier otro rol se rechaza por su nombre. Un cliente local actúa en nombre del principal indicado en `mcp.principal` (`PROVISA_MCP_PRINCIPAL`), el id de usuario que lleva el token de inicio de sesión de esa persona, de modo que sus derechos acotan el rol fijado igual que acotan las consultas de esa misma persona en cualquier otro cliente. Un servidor MCP local cuya configuración no nombra ningún principal rechaza toda llamada, nombrando el ajuste; uno que nombra un principal que no está en la organización también rechaza toda llamada.

Un cliente MCP pregunta con qué rol actúa mediante la herramienta MCP `describe_role`. La respuesta es ese rol y para qué sirve (un meta-rol con cada uno de sus miembros), y los roles a los que el cliente puede cambiar, cada uno con su descripción. Nunca incluye una regla de filas, máscara, restricción de columna ni condición. Provisa nunca le dice a un cliente por qué se redujo un resultado, y un resultado no lleva ninguna marca de "filtrado", porque los datos de un rol son toda su vista, y un motivo de lo que falta invitaría a sondearlo.

### Qué significa `+` {: #what-means }

`+` aparece en dos lugares, con significados distintos en cada uno.

**En una entrada de restricción.** `analyst+region__eu` en una lista `visible_to` o `to` significa que el lector los tiene todos: `analyst` Y `region__eu` a la vez. Una entrada que no es un compuesto es un rol único. Entre las entradas de una lista la regla es cualquiera: un lector supera la restricción si tiene cualquier entrada.

**En un id de meta-rol.** `meta:analyst+engineer` es el identificador del servidor para el meta-rol del conjunto {analyst, engineer}. Sus derechos son la unión de ambos. Un cliente nunca nombra directamente el id del meta-rol; nombra los roles que tiene y el servidor construye el meta-rol.

### Reglas de columna ABAC como RBAC simple {: #abac-column-rules-as-plain-rbac }

Una política basada en atributos pregunta: "¿puede este usuario, con estos atributos, ver esta columna?" RBAC pregunta: "¿qué roles pueden ver esta columna?" Las entradas compuestas y los roles derivados las convierten en la misma pregunta.

"Desenmascarar este correo solo para un analista en la UE" es una entrada de máscara `{to: [analyst+region__eu], mask: null}`. Cualquier lector que tenga tanto el rol `analyst` como el rol derivado `region__eu` lee la columna sin enmascarar, sin lenguaje de políticas y sin un rol por combinación.

La contrapartida es cálculo en lugar de enumeración. Un catálogo de roles pequeño mantiene bajo el mantenimiento, pero "¿quién puede ver este correo de la UE?" pasa a ser una respuesta calculada. Las entradas compuestas se evalúan contra las asignaciones y los claims de cada usuario. Provisa puede responder en ambas direcciones porque el modelo es una sola definición. La comprobación de acceso del editor de columnas (`POST /admin/masks/check`) ejecuta esa evaluación para un conjunto de roles elegido.

### Ventajas {: #benefits }

- Una regla de columna ABAC se convierte en una entrada de restricción de columna RBAC.
- Un catálogo de roles pequeño en lugar de un rol por combinación.
- Una definición que coordina las reglas de cada región.
- Mínimo privilegio y un registro de auditoría exacto por solicitud.

### Buenas prácticas {: #best-practices }

- Mantenga el catálogo de roles tan pequeño como lo permita la organización.
- Herede dentro de un eje (antigüedad, nivel de habilitación). Combine entre ejes independientes (rol + región, rol + departamento).
- Ponga primero las entradas de máscara más específicas: una entrada anterior gana aunque el lector tenga una posterior.
- Compruebe el acceso efectivo con `POST /admin/masks/check` antes de desplegar una combinación en producción.

## Modelo de permisos de columna {: #column-permission-model }

Cada columna tiene un modelo de permisos que controla el acceso de lectura, escritura y enmascaramiento por rol.

### Visibilidad en tres niveles {: #three-tier-visibility }

| Nivel | Condición | Resultado |
| ------ | ----------- | -------- |
| **Oculta** | Rol no en `visible_to` | Columna ausente del esquema y del catálogo |
| **Enmascarada** | Rol en `visible_to`; la primera entrada de máscara que tiene lleva una `mask`, o la columna tiene máscaras y no tiene ninguna | Columna visible, valor sustituido en la salida |
| **Sin enmascarar** | Rol en `visible_to`; la primera entrada de máscara que tiene no lleva `mask`, o la columna no tiene máscaras | Acceso completo de lectura |

### Columnas públicas {: #public-columns }

Cada columna tiene un `scope`, definido en el archivo del modelo, la API de administración o la página Tablas. El alcance dice hasta dónde llega una columna más allá del dominio de su tabla, y solo `visible_to` dice quién la lee. En todos los alcances, un `visible_to` vacío significa ningún rol. Quien edita una tabla puede estrechar el alcance de una columna. Ampliarlo sirve la columna a más roles, así que requiere el derecho que requiere un cambio de restricción de columna. Una columna que se está registrando se compara con `domain`, así que registrarla como `public` es una ampliación. En una columna con una etiqueta sensible, cualquier cambio de alcance requiere el derecho de gobernar datos sensibles. Un cambio rechazado nombra la columna y el derecho.

| Alcance | Se sirve a |
| ------- | ----------- |
| `domain` (predeterminado) | Los roles que alcanzan el dominio de la tabla, según diga `visible_to`. Fuera del dominio la columna no existe. |
| `listed` | Los mismos roles. Cada rol de la organización ve además el nombre de la tabla y el nombre de la columna en el catálogo, y nada más sobre ella. |
| `public` | Los mismos roles, y también los que no alcanzan el dominio de la tabla, según diga `visible_to`. Cada rol de la organización ve los nombres y las descripciones. |

Publicar una columna quita la condición de dominio para esa columna y nada más:

- A un rol fuera del dominio se le sirve la tabla solo con sus columnas públicas. Las demás columnas de la tabla, y las tablas que no publican nada, quedan fuera de su esquema, su catálogo y su SQL.
- El propio `visible_to` de la columna sigue decidiendo quién: una columna pública restringida a un rol es pública solo para ese rol.
- Las máscaras, los filtros de filas, los límites de filas y la protección de relaciones se aplican como dentro del dominio. Sin filtro de filas para el rol, las columnas publicadas se leen sin filtrar; un filtro de filas sobre la tabla o su dominio sigue aplicándose.
- Una relación se sirve cuando se sirven las columnas de sus dos extremos.
- Una columna de parámetro de una tabla de API (un argumento de ruta o de consulta) no son datos y no publica nada.

La regla es la misma en toda superficie, porque cada una lee el esquema compilado del rol: GraphQL, SQL (HTTP, pgwire, Flight, JDBC), Cypher y Bolt, gRPC, REST y JSON:API, los catálogos de Flight y MCP y los listados de administración. Un alcance que no es uno de los tres valores se rechaza al guardar una columna.

### Restricciones de escritura {: #write-restrictions }

La lectura de una columna la controla su restricción de columna (`visible_to`). La restricción es una lista de permitidos, y una que no lista ningún rol significa que ningún rol puede leer la columna. Registrar una tabla pone en el `visible_to` de cada columna el rol que la registra y los roles de lectura predeterminados de su organización. Los roles de lectura predeterminados son un ajuste de la organización, Viewer salvo que elija otros, y cambiarlo nunca reescribe una columna ya registrada. La escritura se controla por tabla con `write_grants`. Una tabla no tiene ningún permiso por defecto, así que ningún rol puede escribir en ella.

Una restricción de escritura indica qué puede escribir un rol en una tabla mediante una operación (`insert`, `update` o `delete`):

| Campo | Propósito |
| ------- | --------- |
| `columns` | Las columnas que un `INSERT` puede listar o un `UPDATE` puede establecer |
| `rows` | Las filas que un `UPDATE` o `DELETE` puede tocar (un predicado SQL) |
| `check` | Lo que debe cumplir cada fila que escribe un `INSERT`, o que deja un `UPDATE` (un predicado SQL) |
| `presets` | Columnas que el permiso establece por sí mismo, desde una variable de sesión, un literal o el momento de la escritura. La sentencia no puede suministrarlas. |

Si omite `rows` o `check`, el permiso toma el filtro de filas de lectura del rol sobre la tabla, de modo que un rol escribe las filas que lee. `"TRUE"` significa todas las filas.

Una sola admisión decide cada escritura en cada superficie, en este orden: el rol tiene el derecho `write`; tiene un permiso para la operación sobre la tabla; cada columna que escribe la sentencia está en el permiso; se añaden los presets; `rows` se combina con AND en el `WHERE`; y `check` se evalúa sobre las filas nuevas antes de enviar nada al origen. Un rechazo nombra la tabla, el rol y la operación.

Una escritura que la restricción admite sigue necesitando el derecho de la persona sobre la tabla y sobre cada columna que nombra, y se rechaza en caso contrario.

Las sentencias más amplias necesitan permisos más amplios. `TRUNCATE` necesita un permiso `delete` sobre todas las filas. `MERGE` necesita un permiso `insert` y uno `update` sobre todas las filas. `INSERT ... ON CONFLICT DO UPDATE` necesita un permiso `update` sobre todas las filas sin presets. `COPY` necesita un permiso `insert` sin presets.

GraphQL ofrece a cada rol un campo de mutación solo para las operaciones en las que tiene permisos, con las columnas del permiso. Un rol hijo hereda los permisos de su padre, los propios primero. Un metarrol mantiene el pliegue de los permisos de sus miembros: la unión de las columnas, el OR de `rows` y `check`, y solo los presets que comparten todos los miembros. En la interfaz de administración, la sección **Escrituras** de una tabla lista y edita sus permisos.

### Ejemplo {: #example }

```yaml
tables:
  - source_id: hr-pg
    domain_id: people
    schema: public
    table: employees
    columns:
      - name: id
        visible_to: [hr, viewer]      # every role built on viewer can read
      - name: email
        visible_to: [admin, analyst, viewer]
        masks:
          - to: [admin]               # admin sees raw value (no mask)
          - mask: {type: regex, pattern: "(.).*@", replace: "$1***@"}  # every other reader sees it masked
      - name: salary
        visible_to: [admin, hr]
        masks:
          - to: [admin, hr]           # admin and hr see real value
          - mask: {type: constant, value: 0}  # every other reader sees 0
      - name: created_at
        visible_to: [hr, viewer]      # every role built on viewer can read
    write_grants:
      - role: admin
        operation: update
        columns: [email]
        rows: "TRUE"
      - role: hr
        operation: update
        columns: [salary]
      - role: hr
        operation: insert
        columns: [email, salary]
        presets:
          - {column: created_at, source: now}
```

En este ejemplo:

- `email`: admin ve `alice@example.com` y puede actualizarlo en cualquier fila; analyst y viewer ven `a***@example.com` y no pueden escribir
- `salary`: admin y hr ven el valor real; hr puede actualizarlo en las filas que hr puede leer, porque el permiso no indica `rows`; cualquier otro rol visible ve `0`
- `created_at`: cada rol construido sobre viewer puede leerlo, ningún rol lo suministra, y un insert de hr lo establece al momento de la escritura

## Autorización de mutaciones {: #mutation-authorization }

Una mutación registrada (GraphQL remoto, OpenAPI, gRPC, Hasura) pasa dos comprobaciones. El rol debe tener la capacidad global `write` y el comando debe estar asignado a él mediante `visible_to`; una lista vacía no lo asigna a ningún rol. Un comando no tiene lista `writable_by`, y la configuración rechaza una nombrándola.

Si algo es una escritura lo decide su contrato, no lo que diga quien llama. Un `SELECT` que llama a una función de tipo mutación se trata como escritura y pasa por las mismas dos comprobaciones, así que no puede ejecutar una mutación disfrazándola de lectura. Marcar una mutación como segura para lectura requiere la capacidad `access_config` y queda registrado como decisión de gobernanza. Ninguna petición puede eximirse.

## Visibilidad del esquema {: #schema-visibility }

Cada rol tiene su propio esquema GraphQL. Solo aparecen tablas de los dominios de su `domain_access` (`"*"` son todos), y una columna que no figura en `visible_to` para el rol tampoco aparece en el SDL. Lo que el rol no puede leer, no lo ve.

## Seguridad de nivel de fila (RLS) {: #row-level-security-rls }

Un filtro de filas es un predicado `WHERE` para una tabla y un rol, que se añade tras la compilación y antes de la ejecución.

```yaml
rls_rules:
  - table_id: orders
    role_id: analyst
    filter: "region = current_setting('provisa.user_region')"
    description: Analysts read only their own region's orders.
```

El filtro se une con AND a la cláusula `WHERE` de la consulta, tanto en lecturas como en `UPDATE` y `DELETE`.

### Los derechos de una regla {: #a-rules-rights }

Cada regla contiene un predicado y un conjunto de `rights`, cualquiera de `R`, `U` y `D`, las tres cosas que se pueden hacer con una fila existente. Una regla que no indica ninguno es una regla `R`. Un derecho está como mucho en una regla de un rol sobre una tabla, un dominio, una etiqueta o una acción, y un guardado que lo pone en una segunda se rechaza nombrándolo, venga por la vía que venga. Dos reglas pueden compartir un predicado.

```yaml
rls_rules:
  - table_id: orders
    role_id: analyst
    rights: [U, D]
    filter: "owner_role IN (current_setting('provisa.acting_roles'))"
    description: Analysts update only the orders their own role owns.
```

Una regla solo acota. El R o RW del rol sobre el modelo es el techo, y RW incluye crear, que no tiene ninguna fila que acotar. Cada derecho se resuelve en un predicado simple, así que una lectura sigue siendo un filtro empujado al origen. Las lecturas compilan solo las reglas `R`. La regla `U` de un rol se combina con AND en su `UPDATE`, y su regla `D` en su `DELETE`, junto a su restricción de escritura. Una regla `U` o `D` en un rol que solo tiene R no hace nada. Un rol sin regla para un derecho lo ejerce sobre cada fila que su permiso admite, así que una regla `U` no acota un borrado. Una regla de dominio y una regla de etiqueta llegan a sus tablas como lo hace una regla `R`, y un rol hijo toma las reglas del mismo derecho de sus padres. Las filas de una acción solo se leen, así que la regla de una acción solo contiene `R`. Un `TRUNCATE`, un `MERGE` y un `INSERT ... ON CONFLICT DO UPDATE` no pueden llevar una regla `U` o `D`, así que a un rol que tiene una se le rechazan nombrándolos.

Los objetos semánticos también son modelos. Las tablas de modelo del dominio meta y `_terms` del dominio de ontología admiten reglas `U` y `D`, y el almacén del modelo las aplica a cada escritura de uno de ellos, venga por la vía que venga: GraphQL, REST o MCP. La escritura se rechaza nombrándola cuando una fila que toca queda fuera de la regla, y no escribe nada. Un contrato pertenece a su producto, así que guardarlo se somete a la regla sobre `data_products`. Las columnas de una regla son las del modelo, y una columna que solo tiene su vista `*_meta` o `*_ontology` se lee de la vista. Solo se acota a una persona: una carga de configuración, una reconstrucción, un despliegue y el planificador no tienen persona que actúe, y ninguna regla los limita.

Un producto de datos lo edita un administrador de la organización, que tiene `data_product_rw` sin regla `U` ni `D`, o su propietario. Nadie escribe una regla para ser propietario de un producto. Nombrar un rol en el campo Owner de un producto le da a ese rol `data_product_rw` con reglas `U` y `D` que leen `owner_role IN (current_setting('provisa.acting_roles'))`, y un hijo del rol toma lo mismo. Se calculan a partir de los campos Owner, no se guardan, así que Seguridad no las muestra ni las edita y el campo Owner es la forma de cambiarlas. Un rol que ya no es propietario de ningún producto no tiene ninguna concesión. Eso es solo el comportamiento predeterminado. Un administrador de la organización puede dar a un rol propio `data_product_rw` sin reglas, o con una regla sobre `domain_id`. Un rol que tiene `data_product_rw` de esa forma conserva su concesión y sus propias reglas cuando se le nombra propietario.

Un filtro lee la petición mediante `current_setting('provisa.<name>')`. La petición vincula `user_id` desde la identidad con la que se inició sesión, `role` desde el rol que actúa, `acting_roles` con los roles con los que actúa, y cada claim escalar del token, en minúsculas y con guiones bajos en lugar de guiones. `provisa.user_id` es siempre la identidad que inició sesión, y ningún claim puede sustituirla.

Una petición puede actuar como varios roles, así que `acting_roles` contiene varios valores. Léalo como un miembro de una lista `IN`, `owner_role IN (current_setting('provisa.acting_roles'))`, y se expande a un valor por rol. En cualquier otro sitio son los ids de rol unidos por comas. Contiene los roles con los que se actúa y sus antepasados, así que una regla que nombra un rol propietario admite a un hijo suyo.

Las variables de sesión de Hasura conservan sus nombres. `X-Hasura-User-Id` es `hasura_user_id`, leído del claim `x-hasura-user-id` del token (en el nivel superior o dentro del objeto de claims de Hasura, como `https://hasura.io/jwt/claims`) o del atributo `hasura_user_id` registrado para el miembro. Así, un filtro de Hasura importado sobre `X-Hasura-User-Id` lee `provisa.hasura_user_id`.

Bajo los valores de la petición están los `session_vars` configurados del rol, que la petición sobrescribe. Un rol que hereda toma las constantes de sus antecesores bajo las suyas, y para cada nombre gana el rol más cercano. `user_id`, `role`, `acting_roles`, `region` y `org` vienen de la petición o del nodo y no se pueden configurar como constantes. En modo sin seguridad, una cabecera `x-provisa-session-<name>` vincula `<name>`. Una variable que no se vincula en ningún sitio es NULL, y un filtro sobre ella no coincide con ninguna fila.

Una constante de rol funciona al revés que un rol derivado. Un rol derivado convierte en rol un valor que tiene un miembro. Una constante de rol da un valor a cada petición hecha como ese rol, y una regla de filas lo lee igual que lee un claim. La constante puede ser una referencia `${env:NAME}` o `${secret:NAME}`, que resuelve el mismo resolutor que cualquier otra referencia cuando una consulta la usa. El modelo guarda la referencia, nunca el valor, y una referencia que no se resuelve en nada hace fallar la consulta nombrando la constante. Una vez resuelto, el valor forma parte de la consulta: los registros propios de Provisa quedan cubiertos por la redacción central de datos sensibles, pero los registros propios de una fuente federada quedan fuera del alcance de Provisa.

## Enmascaramiento de columnas {: #column-level-masking }

El enmascaramiento se define como una lista ordenada en cada columna. La primera entrada que tiene el lector decide lo que ve.

| Tipo de máscara | Tipos de columna admitidos | Expresión SQL |
| ----------- | ----------------------- | --------------- |
| `regex` | Cadena (varchar, char, text) | `REGEXP_REPLACE(col, pattern, replace)` |
| `constant` | Cualquiera | Valor literal (`NULL`, `0`, una cadena propia) |
| `truncate` | Fecha/Marca de tiempo | `DATE_TRUNC(precision, col)` |

Cada entrada tiene una lista `to` que nombra a los lectores a los que apunta, y una `mask` opcional. Una entrada sin `mask` significa sin enmascarar para esos lectores. La última entrada de la lista puede omitir `to`; es para cualquier otro lector, y una lista contiene como mucho una entrada así.

La expresión de máscara se lleva a la proyección SQL SELECT. La base de datos devuelve el valor enmascarado; los datos sin enmascarar nunca cruzan la red para los roles enmascarados. Las columnas enmascaradas también se bloquean en las cláusulas `WHERE` y `HAVING` (protección de predicados de la capa 5) para impedir deducir valores mediante filtros.

**Una máscara cubre todos los nombres de la columna, no una columna relacionada.** Una columna se enmascara igual cuando se lee por su alias o por su nombre físico. Una máscara no oculta una clave que una relación aprobada une a una columna que el rol puede ver, porque el join compara los valores reales, así que la columna relacionada muestra lo que contiene la clave enmascarada. Enmascare también la columna relacionada, o no apruebe la relación para ese rol.

**Sin entrada, enmascarado por completo.** Cuando una columna tiene alguna máscara, un lector que no tiene ninguna entrada la lee enmascarada por completo: `****` en una columna de texto, `NULL` en cualquier otro tipo. Solo una entrada da acceso sin máscara. Para que los lectores que la lista no nombra lean sin máscara, termine la lista con una entrada explícita sin `to` ni `mask`. Una columna sin máscaras no cambia.

**Una entrada que ningún lector alcanza se rechaza.** Guardar una lista de máscaras que la contenga se rechaza con `You have defined a mask that is not reachable: ` seguido de las entradas inalcanzables, cada una nombrada por sus roles. Vale para la interfaz de administración, la API de administración y la carga de una configuración.

**Denegar por orden.** Una entrada anterior gana aunque el lector tenga también una posterior más permisiva. Para que los contratistas vean siempre un salario enmascarado, tengan los demás roles que tengan, ponga la entrada de contratistas antes de la entrada sin máscara. Un rol nunca pierde lo que hereda de su padre, pero una entrada de máscara situada antes en la lista se aplica primero.

**Meta-roles.** La cadena de un meta-rol incluye los roles de cada miembro, sus antepasados y los roles derivados nombrados. Una entrada que nombra a cualquier miembro alcanza al meta-rol. Una entrada anterior, que tiene otro miembro, se sigue aplicando primero.

**Comprobar el acceso.** `POST /admin/masks/check` acepta una lista de máscaras y un conjunto opcional de roles, y devuelve qué entrada se aplica para esos roles más las entradas que ningún lector puede alcanzar. Protegido por `masking_config`.

```yaml
# email column: analyst+region__eu sees raw; every other reader sees it masked
masks:
  - to: [analyst+region__eu]          # composite: analyst AND in EU region
  - mask: {type: regex, pattern: "(.).*@", replace: "$1***@"}  # every other reader

# hire_date column: hr sees raw; every other reader sees the year only
masks:
  - to: [hr]
  - mask: {type: truncate, precision: year}
```

## Gobierno de las respuestas de acciones {: #governing-action-responses }

Lo que devuelve una función rastreada o un webhook se gobierna como las filas de una tabla. Provisa vincula las filas devueltas como una relación cuyas columnas son la salida declarada de la acción: `output_columns` para una función, `inline_return_type` para un webhook o las propiedades del objeto del `return_schema` de tipo array de una función. Esa relación pasa luego por la misma etapa de gobernanza que cualquier lectura de tabla, sobre una CTE VALUES que contiene las filas, de modo que la seguridad de filas, el enmascaramiento y la visibilidad no se reimplementan para las acciones.

Se aplican tres reglas, en el mismo orden que para una tabla:

- **Filtro de filas.** La regla RLS del rol guardada para la acción por su nombre (`upsertRlsRule` con `actionName`), o la regla del dominio de la acción si esta no tiene una propia. El predicado se comprueba contra el contrato al guardarlo, como una regla de tabla.
- **Restricciones de columna.** Una columna del contrato que declara `visible_to` se quita para cualquier rol que la lista deje fuera. Una columna que no declara ninguna forma parte de la forma pública de la acción y se queda.
- **Máscaras.** Una columna del contrato lleva `masks`, la misma lista ordenada que lleva una columna de tabla.

La herencia de roles resuelve la cadena para las tres. Si una respuesta devuelve una columna fuera de su contrato declarado, la llamada falla con un 502, así que nada pasa sin gobernar. Una acción que no declara columnas devuelve un escalar, que no tiene nada que vincular, y se devuelve tal cual. La invocación de prueba del administrador informa de qué filtros, exclusiones y máscaras se aplicaron, y la sentencia gobernada va al registro de auditoría de consultas.

## Muestreo {: #sampling }

Cada rol recibe una muestra de los resultados, 100 filas de forma predeterminada, salvo que tenga la capacidad `full_results`. El tamaño se fija con `server.limits.default_row_limit` o la variable de entorno `PROVISA_DEFAULT_ROW_LIMIT`.

## Registro de auditoría {: #audit-logging }

Cada consulta que toca un activo de un dominio se escribe en `query_audit_log`. El registro pertenece a la organización. El registro propio de la plataforma con organizaciones, usuarios e invitaciones no guarda entradas de auditoría. El registro de cada organización es una tabla en su esquema, en el almacén que la organización indica para sus registros en cada región que elige. Una organización sin regiones lo guarda en la base de datos del plano de control del despliegue, junto a su modelo.

Una fila guarda `tenant_id` (la organización), `user_id`, `role_id`, un hash SHA-256 del texto de la consulta, el propio texto de la consulta (cifrado), `table_ids` y `table_names`, `source`, `status_code`, `duration_ms`, la ruta y el número de filas, lo que se aplicó a la sentencia y `logged_at`. El texto se cifra con la clave de la organización si la ha configurado y, si no, con la del despliegue. Un despliegue sin proveedor de cifrado lo guarda sin cifrar. En ningún caso aparece en las tablas de operaciones consultables, y solo se descifra para lecturas autorizadas de administración.

El registro solo admite añadir, en la propia base de datos: las reglas de PostgreSQL convierten `DELETE` y `UPDATE` sobre `query_audit_log` en operaciones nulas. Dos índices, `(tenant_id, logged_at)` y `(user_id, logged_at)`, hacen rápidas las consultas de cumplimiento por organización y por usuario dentro de un intervalo de tiempo.

### Cuando no se puede guardar una entrada {: #when-a-record-cannot-be-saved }

El ajuste `audit.failure_level` indica qué hace una sentencia cuando no se puede guardar su entrada de auditoría. Está en la tarjeta Seguridad de la página de configuración, en la API de configuración y en el archivo de configuración como `audit.failure_level` (`PROVISA_AUDIT_FAILURE_LEVEL` en el entorno). Solo un administrador de la plataforma puede cambiarlo. Cada cambio hecho allí queda anotado en el historial administrativo, igual que un cambio del nivel que venga del modo de seguridad o de una configuración subida.

| | Mejor esfuerzo (predeterminado) | Garantizado |
|---|---|---|
| Cuándo se crea la entrada | Cuando termina la sentencia, en memoria. Un escritor en segundo plano la guarda, normalmente en una vigésima de segundo. | Antes de que se ejecute la sentencia. Se guardan quién, qué y cuándo, y la solicitud espera a que se haga. El resultado (estado, filas, duración) llega después, en segundo plano. |
| El almacén de auditoría está caído | Las sentencias siguen ejecutándose. Hasta 10.000 entradas del registro de cada organización esperan en la memoria de cada worker, y las posteriores se descartan y se cuentan. | Las sentencias se rechazan al instante con el error `query.audit_unavailable`. Vuelven a ejecutarse en cuanto el almacén regresa. |
| Cómo se entera usted | Un error en el registro del servidor, la métrica `provisa.audit.records_dropped` y un aviso en `/health` y en el resumen de administración. Cuando el almacén regresa, el registro recibe una entrada de hueco: cuándo empezó y terminó el hueco y cuántas entradas faltan. | Un error en el registro del servidor, la métrica `provisa.audit.statements_refused` y un aviso en `/health` y en el resumen de administración. |
| Un servidor se detiene o se reinicia de forma ordenada | Provisa escribe primero lo que hay en memoria. Si el almacén sigue caído, el número de entradas que faltan y las denegaciones sin guardar se conservan en la carpeta de datos del servidor. Se escriben tras el reinicio, en cuanto la organización está en uso. | Lo mismo, para los resultados que no se pudieron guardar. El inicio de una sentencia que se ejecutó nunca queda esperando en memoria. |
| Se mata un proceso del servidor | Se pierden las entradas que seguían en memoria, y también su cuenta de entradas descartadas. Ninguna entrada de hueco lo indica. | Toda sentencia que se ejecutó está en el registro. Aquella cuyo resultado no se guardó muestra «resultado desconocido». |

Ambos niveles cubren lecturas, escrituras, cada sentencia de una solicitud que contiene varias y las respuestas servidas desde la caché, en todos los protocolos.

Garantizado añade a cada sentencia el tiempo de un commit. Las sentencias que llegan a la vez comparten un commit. Cuando el almacén se cuelga en lugar de fallar, las primeras sentencias esperan hasta 6 segundos antes de ser rechazadas, y las posteriores se rechazan al instante. Provisa pregunta una vez por segundo a un almacén caído si vuelve a aceptar entradas, y el aviso desaparece cuando lo hace. El almacén de cada organización se evalúa por separado, así que uno bloqueado solo rechaza las sentencias de su propia organización. Los resultados, las denegaciones y las entradas de hueco se separan del mismo modo: el registro de cada organización tiene su propia cola y su propio escritor en segundo plano. Una llamada a un almacén que nunca responde se termina a los 30 segundos, junto con su conexión, y se reintenta. Si se terminó mientras hacía el commit, Provisa pregunta primero al almacén si el commit se hizo, de modo que ninguna entrada se guarda dos veces. Hasta que el almacén haya terminado ese commit, no se escribe nada más en ese registro.

Una entrada también nombra la etapa de su entorno, que está en el plano de control. Por eso, un registro que una región guarda en un almacén propio necesita también el plano de control. Mientras el plano de control no está disponible, sus entradas esperan, y se descartan y se cuentan, igual que cuando está caído el propio almacén.

Guardada significa confirmada con un commit en la base de datos que contiene el registro de auditoría de la organización. Una entrada confirmada es tan duradera como permita la configuración de esa base de datos: un servidor PostgreSQL con `synchronous_commit` desactivado, o una réplica promovida antes de tener el commit, puede perderla.

En Garantizado, el registro guarda una sentencia en dos filas que comparten un id: su inicio en `query_audit_start` y su resultado en `query_audit_log`. Ninguna de las dos filas se modifica nunca, así que el registro sigue admitiendo solo añadir. Las tablas de operaciones `query_audit_log` y `queries` las unen por usted. Su columna `outcome` dice `recorded`, o `unknown` para una sentencia cuyo resultado no está en el registro: todavía se está ejecutando, o su proceso terminó antes. Las entradas de hueco están en la tabla de operaciones `query_audit_gap`.

Unas pocas sentencias pueden estar en el registro sin haberse ejecutado. Cuando una solicitud desiste mientras se guarda su inicio, el resultado es el rechazo, con estado 503. Cuando desiste antes de eso, el registro no tiene inicio. Una solicitud también puede fallar entre su inicio y el origen. Ese inicio tiene un resultado cuando Provisa pudo decir cómo terminó, y muestra `unknown` en caso contrario. Lo mismo ocurre con uno cuyo commit el almacén nunca confirmó.

El modo de alta seguridad implica Garantizado. Allí el nivel es Garantizado cuando no se fijó ninguno, y un Mejor esfuerzo explícito se rechaza nombrándolo. Garantizado necesita el registro de auditoría de consultas activado, así que desactivar `audit.query_log` se rechaza mientras el nivel sea Garantizado. La misma comprobación se aplica en todas las páginas y en una configuración subida. El modo cambia con un reinicio y el nivel al instante, así que el modo de alta seguridad nunca funciona entretanto en Mejor esfuerzo. Eso vale también en una flota: un servidor que aún funciona en alta seguridad permanece en Garantizado hasta que se reinicia, sea lo que sea lo que se haya guardado desde entonces. Para salir del modo cuando el nivel está fijado en Garantizado, cambie el modo, reinicie y después baje el nivel.

Las denegaciones, y el SQL de motor que ejecuta un administrador, no se descartan en ninguno de los dos niveles. Mientras la cola está llena, su solicitud espera. Si después falla, la entrada se cuenta en la entrada de hueco, así que el registro dice que falta algo. Las que siguen en memoria cuando un servidor se detiene con el almacén caído se conservan íntegras en la carpeta de datos del servidor y se escriben más tarde en el registro, así que ninguna entrada de hueco las cuenta. En Garantizado, el SQL de motor de un administrador se anota antes de ejecutarse, como cualquier otra sentencia, y su resultado no espera a nada. Los recuentos de uso de Provisa se llevan aparte del registro. Que no se puedan guardar no detiene ninguna sentencia.

### Qué conserva un servidor que se detiene {: #what-a-stopping-server-keeps }

Un servidor que se detiene de forma ordenada mientras un almacén de auditoría está caído conserva dos cosas en la carpeta `audit-gaps` de su carpeta de datos: el número de entradas que faltan y las denegaciones que no pudo guardar. Una denegación se conserva como la fila que tendría el registro. Su texto está redactado, y cifrado con la misma clave que el del registro. Un despliegue sin proveedor de cifrado conserva allí el texto sin cifrar, igual que hace su registro. Solo la cuenta con la que se ejecuta el servidor puede leer los archivos.

Los archivos se escriben en cuanto se ordena detener el servidor, antes de cualquier paso que necesite una base de datos, y después cada medio segundo mientras cambian las entradas. Es así aunque una base de datos esté caída o colgada, o aunque una solicitud o suscripción abierta retenga la parada. Si se mata el servidor mientras espera, se pierden las entradas hechas desde la última escritura.

Mientras espera a las solicitudes abiertas, un servidor que se detiene todavía puede aceptar sentencias. No mantiene en memoria más entradas de ellas que de costumbre: las sentencias que pasan de ahí se cuentan como faltantes, y las denegaciones esperan a que haya sitio, como hacen mientras la cola está llena. Las solicitudes y suscripciones abiertas tienen 10 segundos para terminar, o 5 segundos en un sandbox alojado. Las que siguen abiertas entonces se cortan, para que el servidor pueda guardar sus entradas y terminar antes de que Kubernetes lo mate.

Una denegación se cuenta como faltante hasta que su texto está cifrado. Si el servicio de claves de la organización no responde, la denegación permanece en la cuenta. Las entradas de otras organizaciones se conservan de todos modos, y la parada termina igualmente.

Cualquier servidor que use la misma carpeta recoge los archivos, al arrancar y cada pocos segundos después. Un archivo se toma solo cuando el servidor que lo escribió ha terminado, y lo toma un único servidor. Si un almacén regresa mientras hay servidores en marcha, no hace falta reiniciar. También se incorpora un archivo conservado por una versión anterior, y uno conservado por una versión más reciente espera a un servidor de esa versión.

`/health` y el resumen de administración muestran un aviso cuando las entradas conservadas requieren atención. El registro del servidor da el motivo:

- La carpeta no se puede leer, o no se puede escribir nada en ella porque es de solo lectura o está llena. Provisa lo intenta al arrancar y cada pocos segundos después.
- Un archivo de bloqueo (`.lock`) no se puede abrir, por ejemplo porque lo creó otra cuenta. Los demás archivos se incorporan de todos modos.
- Un archivo está dañado, o su escritura se interrumpió. Se le cambia el nombre para que termine en `.damaged`. El aviso permanece hasta que usted retire el archivo.
- Un archivo pertenece a una organización que este servidor no atiende. Se incorpora la próxima vez que se use la organización.

Si la cuenta de una persona se eliminó después de hacerse una denegación, la denegación se incorpora bajo el mismo token `deleted-user-` que el resto de sus entradas. Ambas horas se toman del reloj de la base de datos del plano de control, así que un servidor con el reloj desajustado no cambia nada. Si no se conoce la hora de una denegación según ese reloj, recibe el token. Cuando se incorpora el archivo, también recibe el token cualquier otra entrada de esa persona que el servidor detenido guardara después de la eliminación.

Una eliminación también llega a los archivos que siguen esperando: los servidores que usan la carpeta sustituyen en ellos el identificador de la persona, normalmente en uno o dos minutos. No llega a un archivo de una carpeta que no usa ningún servidor en marcha, a uno conservado por una versión más nueva que la de los servidores ni a uno renombrado para terminar en `.damaged`; un archivo así contiene el identificador hasta que un servidor lo incorpora o usted lo borra.

Una entrada que sigue en la memoria de un servidor cuando se elimina la cuenta se guarda bajo el token. Una que se estaba guardando en ese momento recibe el token unos segundos después.

Un servidor al que se mata durante su parada puede dejar una entrada de hueco que cuenta algunas entradas de más: las guardadas después de conservarse la cuenta por última vez. Lo mismo puede ocurrir con un servidor cuyo último commit el almacén nunca confirmó. Una denegación se incorpora una sola vez incluso entonces: antes de pedir un commit, el archivo nombra su transacción, y nada del archivo se incorpora hasta que el almacén la ha terminado. Un servidor al que se mata mientras escribe el archivo por primera vez deja un archivo cortado, y no se sabe qué habría contado.

En Kubernetes, el disco propio de un pod desaparece con el pod. Por eso el chart de Helm pone la carpeta en un volumen persistente (`provisa.auditGaps.volume`), activado de forma predeterminada porque el registro de auditoría de consultas lo está. Con una réplica de la API, el volumen es `ReadWriteOnce`, que ofrece cualquier clase de almacenamiento. Con varias, lo predeterminado, es `ReadWriteMany` y necesita un almacenamiento que admita bloqueos de archivos entre nodos, como NFSv4. Si su clúster no tiene una clase de almacenamiento así, indique un claim o desactive el volumen. Si está desactivado, un pod que se reemplaza mientras el almacén está caído pierde la cuenta y las denegaciones sin guardar.

Cuando se elimina una organización o un entorno, se descartan las entradas que aún esperaban a su registro. El registro del servidor lo dice una vez por cada servidor, con la cantidad.

### Conservar el registro {: #keeping-the-log }

Las filas se conservan para siempre. Provisa no tiene ajuste de retención y nunca purga el registro, y como `DELETE` no hace nada, borrar filas antiguas significa que un operador elimine o archive los datos de las tablas fuera de Provisa.

El registro son dos tablas, `query_audit_log` y `query_audit_start`. En Garantizado cada sentencia tiene una fila en cada una, así que el registro crece aproximadamente el doble de rápido. Archive las dos juntas y empareje sus filas por `id`. Si archiva solo `query_audit_log`, toda sentencia cuyo inicio quede atrás muestra «resultado desconocido» en los informes.

## Redacción de datos sensibles {: #redaction }

Lo que Provisa registra sobre su propio trabajo, y cada texto de error que envía a un cliente, pasa por una lista de reglas de redacción antes de escribirse en ningún sitio. En los logs, spans y registro de auditoría de Provisa, el texto que coincide con una regla se sustituye por `[REDACTED:<rule>]`, que nombra la regla que coincidió. Un cliente recibe la marca simple `[REDACTED]`. No nombra ninguna regla ni ninguna variable, así que no puede saber con qué secreto coincide una palabra que envió.

La lista tiene cuatro partes:

- **Patrones integrados.** Números de tarjeta que superan la comprobación de Luhn, números de la Seguridad Social de EE. UU., tokens bearer, tokens de acceso de Provisa, claves de AWS, GCP, Azure, GitHub y Slack, tokens web firmados, direcciones de almacenamiento firmadas, claves privadas y lo que ocupe el lugar de una credencial (véase más abajo). Son un conjunto inicial, no una garantía.
- **Las reglas del despliegue**, que se aplican en todas las organizaciones. Cambiarlas requiere el derecho `platform_settings`.
- **Las reglas propias de la organización.** Cambiarlas requiere el derecho `org_settings`.
- **La regla automática** sobre los secretos de la organización: todo valor que el almacén propio de Provisa guarda para la organización, todo `${secret:NAME}` que nombran el modelo y la configuración de la organización (en cualquier backend de secretos), y cada valor `${secret:…}` o `${user:…}` desde que se resuelve por primera vez. Ninguna regla tiene que nombrarlos.

Una regla es una expresión regular con nombre o una referencia `${secret:NAME}` / `${env:NAME}` con nombre, que coincide con el valor al que se resuelve la referencia. Una referencia que no se resuelve se registra en `ERROR` por su nombre y se muestra como no resuelta; las demás reglas siguen aplicándose. Los valores de menos de cuatro caracteres no se detectan.

Cómo se sustituye una credencial depende de lo que sea. Provisa lo decide una vez, cuando tiene el valor por primera vez:

- **Un valor aleatorio largo** se sustituye dondequiera que su texto aparezca como palabra completa, también entre comillas y en formas codificadas.
- **Un valor adivinable** se sustituye solo donde está una credencial. Un valor es adivinable cuando tiene menos de ocho caracteres, se compone solo de palabras comunes (`harvest`, `postgres`, `correct-horse-battery`), se compone solo de dígitos o es igual a su propio nombre de usuario. En otros lugares esa palabra queda tal como se escribió, de modo que una contraseña `postgres` no borra cada mención del usuario o la base de datos `postgres`.

Un valor del que Provisa no puede estar seguro de que sea adivinable, como una palabra seguida de un número, se trata como aleatorio.

Una credencial está después del nombre de un campo de contraseña o de secreto (`password=`, `"client_secret": "…"`, `PASSWORD '…'`), en la parte de usuario de una dirección (`postgresql://user:…@host`) y en un valor de autorización Basic. Lo que haya ahí se sustituye con el nombre de regla `credential_field`, tenga o no Provisa ese valor. Por eso un mensaje de error no sirve para comprobar una conjetura: `password=harvest` se lee `password=[REDACTED]` en todos los casos. Una referencia como `${env:NAME}` sigue siendo legible ahí.

Use contraseñas aleatorias largas. Una adivinable que el error de una fuente repita fuera de esas posiciones se muestra.

Una regla propia que nombra un secreto (`${secret:NAME}`) sustituye el valor de ese secreto dondequiera que aparezca, incluso uno adivinable.

El registro de auditoría mantiene legible cada sentencia. En una sentencia SQL solo se sustituye un valor que está donde estaría una credencial: un literal de cadena, o un valor entre comillas dobles después del campo de una credencial y un operador de unión (`password = "x"`), que MySQL lee como cadena. Los valores aleatorios que Provisa tiene y los patrones integrados se sustituyen también dentro de los literales. Ningún comentario ni comilla en una sentencia puede ocultar las tablas y columnas que leyó. Las líneas de log, los mensajes de error y los atributos de span que llevan SQL los lee el mismo lector, así que cada uno oculta lo que oculta la fila de auditoría; una sentencia con una comilla o un comentario que nunca se cierra se lee además tomando cada comilla tal como viene, y el valor entre comillas de una credencial se oculta en cada lectura.

La credencial de una sentencia SQL se oculta donde la sentencia nombra su posición: después de una palabra clave o una clave de opción (`PASSWORD`, `IDENTIFIED BY`, `SECRET`, un ajuste con puntos como `fs.azure.account.key.<account>.dfs.core.windows.net` con una palabra de credencial en cualquier parte), después de una clave de cadena de conexión o de dirección, en una propiedad de catálogo de Trino cuyo nombre contiene una palabra de credencial (`bigquery.credentials-key`), y en un argumento de función de tabla que la firma documentada de la función convierte en la credencial (ClickHouse `s3` y `remote`, `postgresql`, `mysql` y `mongodb`). Una sentencia dentro de un cuerpo `DO` o de una cadena `EXECUTE` se lee del mismo modo, sea cual sea el entrecomillado del cuerpo.

Un valor que es una credencial solo por su lugar en una lista de argumentos o en una fila `VALUES` no se oculta. Es un límite declarado. Ejemplos son la clave que se pasa a `crypt` o `pgp_sym_encrypt`, una contraseña insertada con `INSERT ... VALUES` y los argumentos de `sp_addlinkedsrvlogin` y `sp_password`. Mantenga esos valores fuera del texto de la sentencia: vincúlelos como parámetros o haga referencia a un secreto.

Una sentencia que es PostgreSQL válido, con todas las comillas y comentarios cerrados, se conserva tal como la lee PostgreSQL. El texto que PostgreSQL lee como parte de una cadena o un comentario no es una posición de credencial en la fila de auditoría, aunque el lector de texto plano de una línea de log lo ocultaría. Es un límite declarado. Tiene una excepción: un valor entre comillas dobles comparado con el campo de una credencial se oculta en toda forma de comparación, igual que uno entre comillas simples, aunque PostgreSQL lo lee como un nombre. Eso cubre `password = "x"`, cada valor de `password IN ("a", "x")`, ambos límites de `password BETWEEN "a" AND "x"` y una cadena escrita junto al valor, como en `password = 'a' "x"`.

Una credencial con la que inicia sesión el almacén propio o una fuente de su organización solo se detecta en el texto de su organización. Solo los inicios de sesión con los que Provisa abre sus propios planos de control se detectan en el texto de todas las organizaciones. A quien llama sin haber iniciado sesión en ninguna organización se le redactan los errores solo con los valores del despliegue, y una petición que no supera la validación (HTTP 422) se responde sin la entrada que envió.

En un sandbox, y en un servidor de muchas organizaciones, las reglas de su organización no pueden usar `${env:NAME}`. Guardar una se rechaza con `redaction.server_reference`. Use en su lugar `${secret:NAME}` de la bóveda de su organización. La organización propia del despliegue conserva `${env:NAME}`.

Los patrones de su organización se comprueban al guardarlos. Provisa rechaza un patrón que usa una referencia hacia atrás, lookaround, un grupo atómico, una repetición posesiva o un condicional (`redaction.pattern_unsupported`). También rechaza uno que anida una repetición dentro de una repetición no acotada, o que pone dentro de una repetición no acotada alternativas que pueden empezar por el mismo carácter (`redaction.pattern_backtracks`). Un patrón que compila demasiado grande se rechaza con `redaction.pattern_too_large`. Las reglas del despliegue conservan la sintaxis completa de expresiones regulares.

En tiempo de ejecución, sus patrones pasan por un comparador que nunca retrocede. Cada búsqueda tiene un límite de pasos que crece con la longitud del texto. Si un patrón lo supera, se retiene todo el texto y se sustituye por la marca de esa regla. Provisa registra la regla por su nombre en `ERROR`, una vez, y `GET /admin/redaction` la lista en `exceeded`. Así, el patrón de una organización no puede detener la escritura de los registros de otra.

Provisa no es responsable de conocer todos los formatos sensibles. Los patrones integrados cubren formas comunes; una organización añade patrones para sus propios formatos, como números de empleado, identificadores de cuenta o nombres de host internos. La redacción se hace en la medida de lo posible: un valor escrito en una forma que ninguna regla describe pasa sin cambios.

Las reglas están en la página **Secretos de la organización**, en **Reglas de redacción**. La página muestra los patrones integrados, las reglas del despliegue (editables con `platform_settings`), las reglas de la organización, los secretos de la regla automática solo por su nombre y toda referencia que no se resuelve. Las reglas se cargan al arrancar el servidor y al construirse el entorno de ejecución de una organización, y se recargan cuando cambian el modelo o la configuración y cuando se guarda o elimina un secreto de la organización.

La lista se aplica en cada salida que escribe Provisa:

- cada span, como una copia redactada que se entrega a cada exportador, y la vista de spans recientes;
- cada registro de log en la canalización de logs de OpenTelemetry de Provisa, y cada línea que escribe un manejador de logging, incluidas la salida estándar y los logs de los contenedores;
- el texto de consulta del registro de auditoría, antes de calcular su hash y cifrarlo, de modo que ni el texto ni su hash revelan un valor detectado; y el detalle del registro administrativo;
- los mensajes de error que recibe un cliente por HTTP, pgwire, gRPC, Arrow Flight, MCP y Bolt. Un error dentro de una respuesta correcta, como una lista `errors` de GraphQL en una respuesta 200 o el último frame de una suscripción, se redacta igual que uno en una respuesta 400;
- el texto que Provisa envía a un modelo, como un prompt o una entrada de embedding, que lleva la marca simple.

Las reglas de su organización se aplican solo al texto que produjo su organización: sus spans, registros de log, entradas de auditoría y registro administrativo, y lo que sus peticiones envían a clientes y modelos. Algunos registros no vienen de ninguna organización, como una línea escrita al arrancar. Esos reciben los patrones integrados, las reglas del despliegue y cada valor secreto que Provisa tiene, de modo que ningún secreto se escribe por falta de una organización. Los secretos de otra organización nunca se detectan en el texto de su organización, tampoco mientras sus propias reglas aún se están cargando. Dos errores pasan sin redactar: un cuerpo de error HTTP de más de 1 MiB y el error de un flujo de Arrow Flight que falla después de empezar a enviar.

Una fuente federada mantiene sus propios logs, que Provisa no escribe ni puede alcanzar. Los registros que una fuente hace de las sentencias que Provisa le envía le corresponde protegerlos a esa fuente.

## Estadística por MCP {: #statistics-over-mcp }

Las herramientas de estadística MCP (`describe`, `correlate`, `regress`, `compare`, `forecast`) ejecutan el SQL que define un cliente MCP por la canalización gobernada con el rol del cliente, así que las reglas de filas, el enmascaramiento y la redacción se aplican a lo que analizan. Las herramientas de estadística devuelven solo resultados, así que las filas detrás de un análisis nunca entran en el contexto del modelo. Es minimización de datos por defecto.

El control de acceso es lo que limita lo que la IA puede saber. Para mantener las identidades fuera de su alcance, nombre el rol con el que actúa solo en las restricciones de las columnas que no identifican a nadie; un rol que puede leer una columna puede agregarla, y los agregados sobre grupos pequeños aún pueden identificar a personas.

## Cobertura de columnas sensibles {: #sensitive-column-coverage }

La vista `sensitive_coverage` del dominio meta enumera cada columna sensible de la organización con el valor ficticio y la regla sintética que declara y un estado: `covered`, `no_fake` o `inadequate` cuando falló una de las comprobaciones de adecuación de Provisa. Las comprobaciones buscan un valor ficticio que deja sin cambiar los valores reales, un valor ficticio cuyo tipo no encaja con lo que contiene la columna, y un valor ficticio o una regla que lee el valor real de otra columna sensible. Un responsable de datos ve las columnas sin valor ficticio en el detalle de cada entorno, y un entorno Test (fake) se niega a servir datos hasta que cada columna sensible tenga uno. Las comprobaciones y la vista se describen en [Crear entornos de prueba](test-data.md#coverage-and-adequacy-checks).

## Juicios en revisión {: #judgments-under-review }

Las decisiones de gobierno se basan en el juicio, y el juicio puede ser erróneo o quedar desfasado cuando cambian los hechos en los que se apoyaba. Cada juicio de gobierno puede llevar un **porqué**: una etiqueta sobre un objeto, el valor ficticio y la regla sintética de una columna, una entrada de máscara, una regla de filas y una restricción de escritura. Un porqué contiene la razón en la que se basó, el propósito, las bases nombradas que cita y una fecha de revisión, todo opcional. En una asignación de etiqueta la razón es su propio `reason`; en una regla de filas el propósito es su descripción obligatoria. Provisa registra quién tomó la decisión, cuándo y sobre qué evidencia de perfil: la última ejecución de perfil de la tabla y un resumen de ella. Lo registra en cada guardado que cambia la decisión o su porqué. Un guardado que omite el porqué conserva el almacenado, y un archivo de modelo lleva cada porqué en un bloque `why:`.

Las **bases nombradas** son el contexto que los datos no pueden mostrar: una regulación, una política, una estrategia. Un juicio las cita por id de una lista corta (`/admin/judgments/bases`). Quien tiene `access_config` declara una base cambiada con una nota, y cada juicio que la cita y se decidió antes queda desfasado de inmediato.

La revisión se ejecuta cada hora para cada organización, al final de cada ejecución de perfil para la tabla perfilada y de inmediato cuando se declara cambiada una base. Pone lo que encuentra en una sola cola:

| Categoría | Se detecta cuando |
|---|---|
| Erróneo | falla una comprobación de adecuación del valor ficticio de una columna sensible, o la regla sintética de una columna sensible copia valores reales |
| Desfasado por los datos | el perfil derivó en la columna decidida (según los umbrales del propio perfilador), cambió su tipo plausible, familia o tipo de datos, se añadió una columna a la tabla, se eliminó o se cambió el tipo de la columna decidida, o quien decidió ya no es miembro |
| Desfasado por el contexto | una base citada se declaró cambiada después de la decisión, llegó la fecha de revisión o pasó el `expires_on` de una asignación de etiqueta |
| Sin decidir | una columna sensible no tiene valor ficticio, o se añadió una columna a una tabla con una etiqueta sensible o un valor ficticio |
| Merece una mirada | una credencial de fuente se guarda como valor y no como referencia; la fuente de un entorno de prueba lee la conexión de prod; no hay autenticación configurada; el administrador de arranque no está reclamado; un listener sirve sin TLS; un rol o una fuente alcanza todos los dominios; una asignación de etiqueta caducada sigue vigente |

La última categoría solo se observa. Nada en la revisión rechaza nada. `GET /admin/judgments/findings` enumera los hallazgos abiertos que el llamante puede ver; un hallazgo sobre una columna sensible requiere `sensitive_data` y cualquier otro `view_governance`. *Reafirmar* (`POST /admin/judgments/findings/{id}/reaffirm`) registra de nuevo el juicio con la evidencia de hoy y requiere el derecho que edita la decisión. Un hallazgo de postura se descarta con una nota (`.../dismiss`, `access_config`). Un hallazgo que la revisión ya no ve se cierra. Como evidencia de auditoría, la vista `judgment_review` del dominio ops une cada hallazgo con el porqué de su juicio y se consulta bajo el acceso por rol y dominio.

## Limitación de tasa {: #rate-limiting }

Los límites por rol se fijan en `provisa.yaml`: peticiones por segundo, suscripciones SSE simultáneas y flujos de Arrow Flight simultáneos. Se comprueban en la API, antes de compilar o ejecutar nada, y una petición que supera el límite recibe HTTP 429 con una cabecera `Retry-After`.

Las consultas en lenguaje natural (`POST /query/nl`) tienen su propio límite, `nl.rate_limit`, en peticiones por minuto y por rol. Una petición que lo supera se rechaza antes de hacer ninguna llamada al LLM.

Los recuentos viven en Redis (`cache.redis_url`) como ventanas deslizantes, sin nada guardado por instancia, así que un límite se mantiene por muchas instancias de Provisa que ejecute.

## Límite de complejidad de consulta {: #query-complexity-limit }

Un límite de tasa acota cuántas solicitudes envía un rol. El límite de complejidad acota lo que puede pedir una sentencia.

Cada sentencia tiene una puntuación de complejidad: las relaciones que lee, sus joins, las columnas que selecciona (un `*` cuenta como las columnas que representa) y las consultas anidadas en ella. Una relación leída de un origen de API remoto (OpenAPI, GraphQL remoto, gRPC remoto) cuenta 10, porque cada lectura gasta un presupuesto que el sistema remoto fija para todos los que usan ese origen.

El límite es `max_query_complexity` en el `rate_limit` de un rol. El ajuste de toda la organización `limits.max_query_complexity` es un techo para cada rol. Un rol puede fijar un límite menor, y uno mayor no tiene efecto. Ninguno está definido por defecto.

```yaml
roles:
  - id: analyst
    rate_limit:
      max_query_complexity: 200
```

La puntuación se mide después de analizar una solicitud y antes de gobernarla o ejecutarla, así que un mismo límite se cumple en cada interfaz por la que puede llegar una sentencia: GraphQL, SQL sobre HTTP, pgwire, Arrow Flight, gRPC, Cypher, JSON:API y MCP. Una sentencia por encima del límite se rechaza con su puntuación, el límite y lo que pidió. Las interfaces HTTP responden 413. El rechazo se registra como una denegación de política.

## Autenticación {: #authentication }

Proveedores de autenticación conectables:

| Proveedor | Credencial | Caso de uso |
| ---------- | ----------- | ---------- |
| `none` | Cabecera X-Provisa-Role | Solo desarrollo |
| `basic` | Cuentas locales (bcrypt) + JWT de sesión | Despliegues autónomos |
| `firebase` | Token de ID de Firebase | Producción |
| `keycloak` | JWT de Keycloak | Empresa |
| `oauth` / `oidc` | JWT de OIDC | PingFed, Okta, Azure AD, Auth0 |
| `ldap` | Nombre de usuario y contraseña del directorio (LDAP o Active Directory) | Directorios empresariales |
| `saml` | Aserción firmada SAML 2.0 y luego un JWT de sesión | Inicio de sesión único empresarial |
| `simple` | bcrypt + JWT | Pruebas |

`ldap` inicia la sesión de un usuario mediante búsqueda y enlace: Provisa se enlaza como una cuenta de servicio, encuentra la única entrada que nombra el nombre de usuario y luego se enlaza como esa entrada con la contraseña presentada, de modo que el directorio la comprueba. Los grupos del usuario pasan a ser sus roles. La cuenta y sus grupos se vuelven a leer cada vez que regresa un token de sesión, de modo que un usuario eliminado del directorio, o de un grupo, pierde ese acceso antes de que el token caduque. Se admiten tanto `ldaps://` como StartTLS.

`saml` es Web Browser SSO iniciado por el SP. La firma XML de la respuesta se verifica con los metadatos del proveedor de identidad, y los claims se leen únicamente del elemento firmado. Se comprueban Issuer, Audience, la URL ACS, la caducidad e `InResponseTo`. Se rechazan las respuestas no solicitadas (iniciadas por el IdP), las aserciones cifradas, los documentos con DOCTYPE, las aserciones múltiples y las firmas SHA-1. Una sesión SAML no se vuelve a comprobar con el proveedor de identidad: un usuario eliminado allí conserva el acceso hasta que caduca el token de sesión.

Asignación de roles: claims de identidad → rol de Provisa mediante reglas configurables. El campo `assignments_source` controla de dónde vienen las asignaciones de roles: `claims` las lee de los claims del token JWT (predeterminado), `provisa` las lee del almacén interno de asignaciones de Provisa. Un despliegue multiinquilino (`multitenancy: true`) concede los roles él mismo, por organización, así que debe usar `assignments_source: provisa`. Con `claims` no arranca, y un cambio de ajustes que produjera esa combinación se rechaza. Un despliegue de un solo inquilino puede usar cualquiera.

Un superusuario configurado en `provisa.yaml` (nombre de usuario más una contraseña de un secreto de entorno) recibe siempre el rol admin y todas las capacidades, sea cual sea el proveedor configurado: una vía de arranque para la configuración inicial.

### Cuándo surte efecto un cambio {: #when-a-change-takes-hold }

Retirar una asignación de rol, una membresía, una cuenta o un token de acceso personal rige para toda solicitud nueva en un plazo de 5 segundos tras guardar. Lo mismo vale para un cambio que concede acceso. Es igual en cada superficie, worker e instancia, y ninguna configuración lo cambia.

- **Las solicitudes que ya se están ejecutando** terminan con los derechos con los que empezaron.
- **Las conexiones pgwire y Bolt abiertas** se comprueban antes de cada sentencia. Una conexión cuyos roles cambiaron continúa con los que su usuario tiene ahora y conserva sus sentencias preparadas. Un resultado o cursor que aún estaba leyendo termina con un error que lo indica; ejecute la sentencia de nuevo. Una conexión cuya cuenta, token, membresía o rol nombrado ya no existe se cierra con "not permitted".
- **Un resultado obtenido por partes** se vuelve a comprobar cuando una solicitud posterior pide más filas (un `Execute` de pgwire después de un `Sync`, un `FETCH` de un cursor).
- **Las suscripciones y los sinks de Kafka en ejecución** comprueban el acceso de su propietario cada 30 segundos.
- **Un worker que no puede alcanzar el plano de control** durante 5 segundos rechaza las solicitudes hasta que puede. A una conexión abierta se le indica que lo vuelva a intentar y sigue abierta. Se le indica lo mismo mientras su worker carga un rol creado hace un momento.
- **Una asignación o un token con vencimiento** termina en ese instante. Una conexión pgwire o Bolt abierta que inició sesión con un token (un token de acceso personal, un token de sesión de Provisa o el de un proveedor de identidades) se cierra en su siguiente sentencia después de que el token vence, y el error dice que venció. Una contraseña no vence.

La definición propia de un rol y sus filtros de filas forman parte del modelo. Un cambio en ellos se aplica cuando cada worker carga el modelo, dentro del [intervalo de recarga de la configuración](environments.md#changing-the-model-of-a-running-server).

Las cuentas de un proveedor de identidades externo son de ese proveedor. Deshabilitar una allí impide el siguiente inicio de sesión. Lo que ocurre con una conexión pgwire o Bolt ya abierta depende de si Provisa puede volver a preguntar al proveedor:

- **Las cuentas de LDAP y Firebase, y los grupos de `auth.directory`,** los vuelve a leer la primera sentencia una vez que han pasado 5 segundos desde la última lectura. La conexión tiene entonces lo que recibiría un nuevo inicio de sesión: sus roles, listas de derechos y atributos. Si la cuenta se eliminó o se deshabilitó, la conexión se cierra. En LDAP, Provisa lee en la entrada de la cuenta si está deshabilitada: `userAccountControl` en Active Directory (`msDS-UserAccountDisabled` en su Lightweight Directory Services), `nsAccountLock` en 389 Directory Server y FreeIPA, `pwdAccountLockedTime` con el valor `000001010000Z` en OpenLDAP, y `loginDisabled` en eDirectory. La cuenta de servicio debe poder leer ese atributo; en Active Directory, mientras no puede leer `userAccountControl`, se rechazan las sentencias de una conexión y también toda solicitud de una sesión de navegador (HTTP 503). Una cuenta que ha vencido, o que está bloqueada por un tiempo tras contraseñas incorrectas, se rechaza en su siguiente inicio de sesión y conserva las conexiones que tiene.
- **Un token de Firebase con un claim que la cuenta no tiene, o tiene con otro valor,** cierra la conexión, y el error dice que hay que iniciar sesión de nuevo. Esto vale para los claims personalizados y para el perfil: nombre, dirección de correo electrónico y si está verificada, foto y número de teléfono. Por eso, cambiar un claim de la cuenta, o cambiar su nombre o dirección, obliga a iniciar sesión de nuevo. Ponga los roles, las listas y los atributos en los [claims personalizados de la cuenta](sources.md#authentication).
- **Los demás inicios de sesión con OIDC, OAuth y SAML** no se pueden volver a consultar. Una conexión o un token de sesión funciona hasta que vence su token. Para detener cualquiera de los dos antes, retire en Provisa la membresía o las asignaciones del usuario.

### Superficies y credenciales {: #surfaces-and-credentials }

Cada superficie identifica a quien llama mediante el mismo proveedor, así que una credencial que funciona en una funciona en todas, allí donde el protocolo tenga sitio para llevarla.

| Superficie | Contraseña | Token del proveedor | Token de acceso personal | Certificado de cliente (mTLS) |
| --------- | ---------- | ---------------- | ----------------------- | --------------------------- |
| HTTP (REST, JSON:API, GraphQL) | `Authorization: Basic` | `Authorization: Bearer` | `Authorization: Bearer` | mediante un proxy de terminación |
| pgwire | campo de contraseña (texto plano o SCRAM) | campo de contraseña, despliegues OIDC | campo de contraseña | sí |
| Bolt | esquema `basic` | esquema `bearer` | esquema `bearer` | sí |
| Arrow Flight | — | `token` en el payload del ticket; cabecera de llamada `authorization: Bearer` en `list_flights`, `get_flight_info`, `get_schema` y todas las llamadas de Flight SQL; el handshake no acepta ninguna credencial | igual | sí |
| gRPC | — | metadatos `authorization` | metadatos `authorization` | sí |
| Airport (extensión `airport` de DuckDB, opcional) | — | `authorization: Bearer` (el `auth_token` del secreto) | igual | — |
| MCP | — | `Authorization: Bearer` | `Authorization: Bearer` | mediante un proxy de terminación |

La extensión `airport` de DuckDB solo puede enviar el `auth_token` bearer de su secreto. Un cliente DuckDB pone ahí un token del proveedor o un token de acceso personal y actúa como el rol al que se resuelve su identidad. Cualquier cliente que pueda fijar cabeceras de llamada puede pedir uno de sus roles, o un conjunto separado por comas, en `x-provisa-role`.

Cada superficie le dice qué tipo de rechazo ha recibido. Una credencial ausente, rechazada o inutilizable es un rechazo de autenticación: HTTP 401, gRPC `UNAUTHENTICATED`, Arrow Flight y Airport `Unauthenticated`. Una credencial válida que pide actuar como un rol que su identidad no tiene es un rechazo de autorización, y nombra el rol: HTTP 403, gRPC `PERMISSION_DENIED`, Arrow Flight y Airport `Unauthorized`. Hay una excepción que viene de la biblioteca cliente de Arrow, no del servidor. Cuando se rechaza `get_schema` de Flight, un cliente Python ve un error genérico de Arrow que lleva el motivo del servidor pero no el tipo; `list_flights`, `get_flight_info` y `do_get` sí entregan el tipo.

Un `—` en la tabla significa que el protocolo no tiene campo de nombre de usuario con el que emparejar una contraseña, y las formas de token lo cubren. pgwire es el caso contrario. Su paquete de inicio tiene un único campo secreto y ningún esquema, así que el propio secreto decide el método: un token de acceso personal se reconoce por su prefijo, el secreto se lee como token bearer cuando el proveedor configurado emite tokens, y todo lo demás es una contraseña. Esa elección se hace una vez, y una credencial que rechaza el validador elegido no se prueba con otro.

### Tokens de acceso personal {: #personal-access-tokens }

Un token de acceso personal es un secreto bearer de larga duración que usted genera para un cliente que no puede hacer un inicio de sesión interactivo: un script, una herramienta de BI, un controlador. Lleva su propia organización y sus alcances, los roles con los que puede actuar, y cada superficie lo comprueba con el mismo validador, así que ninguna necesita saber qué es. Solo actúa con un alcance que su propietario siga teniendo: sin ningún rol nombrado actúa como el primero de ellos, y nombrar cualquier otro rol se rechaza como cualquier rol que no se tiene.

En la red es `provisa_pat_` seguido de 43 caracteres base64 seguros para URL. El prefijo es lo que envía un secreto presentado al almacén de tokens en lugar de al proveedor de identidad, y hace que un token filtrado sea fácil de encontrar en registros y repositorios.

Solo se guarda el SHA-256 del secreto. Usted ve el secreto una vez, al crearlo, y después no se puede recuperar; la lista de sus tokens muestra un prefijo de visualización y fechas, nunca una credencial que funcione. Genera, lista y revoca sus propios tokens con `POST /auth/tokens`, `GET /auth/tokens` y `DELETE /auth/tokens/{token_hash}`, o en la sección de tokens de su perfil en la interfaz de administración.

Un token válido se resuelve en la cuenta de su propietario, con id de usuario, correo electrónico y nombre visible, de modo que una fila de auditoría o un informe de uso escritos bajo un token nombran a la persona y no a la credencial. Cuál de sus tokens actuó se registra aparte, en `raw_claims["token_name"]`. Un token puede llevar una caducidad, tras la cual se rechaza, y retirar la membresía de un usuario revoca también sus tokens.

Con un proveedor de identidad externo, un token también sigue el inicio de sesión de su propietario. Con LDAP y Firebase, Provisa vuelve a consultar la cuenta cuando se usa el token. Con Firebase, si las listas de derechos de la cuenta han ganado una entrada desde el último inicio de sesión, el token se rechaza hasta que su propietario inicie sesión de nuevo. A OIDC, OAuth, Keycloak y SAML no se les puede consultar, así que el token usa los roles y las listas de derechos del último inicio de sesión de su propietario. Cuando ese inicio de sesión vence, el token se rechaza hasta que el propietario inicie sesión de nuevo, lo que puede detener un script desatendido. Para evitarlo, haga que Provisa guarde los roles (`assignments_source: provisa`), no incluya listas de derechos en el inicio de sesión y compruebe que el token del proveedor lleva su hora de emisión (`iat`). El token funciona entonces hasta que vence o se revoca, o hasta que su propietario pierde el rol.

**Actualización desde 0.1.0-alpha.521 o anterior.** Esas versiones no registraban los inicios de sesión. Tras la actualización, un token cuyo propietario tiene la cuenta en un proveedor de identidad externo se rechaza hasta que ese propietario inicie sesión una vez. Pida a los propietarios de tokens que inicien sesión antes de la próxima ejecución de sus scripts.

### SCRAM-SHA-256 en pgwire {: #scram-sha-256-on-pgwire }

Con el proveedor `basic`, fijar `auth.scram: true` hace que pgwire anuncie SASL (código de autenticación 10) con el mecanismo `SCRAM-SHA-256`, de modo que una contraseña se demuestra en lugar de enviarse. No se ofrece channel binding (`SCRAM-SHA-256-PLUS`).

SCRAM necesita un verificador RFC 5802, que no se puede derivar de un hash bcrypt. Se escribe un verificador cada vez que una contraseña pasa en texto plano (registro, inicio de sesión, cambio de contraseña, restablecimiento por un administrador), así que un despliegue que activa SCRAM reúne verificadores a medida que sus usuarios se autentican, y la primera conexión SCRAM de cada usuario sigue a su próxima introducción de contraseña. A un usuario sin verificador todavía se le responde con un intercambio simulado indistinguible de uno real, para que la red no revele quién ha migrado.

### TLS mutuo {: #mutual-tls }

La verificación del certificado de cliente traslada la primera comprobación al handshake TLS, así que quien llama sin un certificado firmado por la CA del despliegue nunca llega a la capa de credenciales. Está disponible en pgwire, Bolt, gRPC y Arrow Flight, los cuatro transportes que terminan su propio TLS.

| Variable | Significado |
| ---------- | --------- |
| `PROVISA_MTLS_CLIENT_CA` | Paquete PEM de las CA autorizadas a firmar certificados de cliente |
| `PROVISA_MTLS_MODE` | `required` (el predeterminado una vez definida una CA) u `optional` |
| `PROVISA_MTLS_BIND_PRINCIPAL` | Si es true, el nombre común del certificado debe coincidir con el nombre de usuario con el que luego se autentica la conexión |

Las sustituciones por protocolo siguen la misma nomenclatura que los ajustes TLS. No se deduce nada. Un modo definido sin CA se niega a arrancar, y un modo no reconocido se niega a arrancar en lugar de leerse como el vecino más seguro. Un despliegue que cree exigir certificados de cliente y no lo hace está peor que uno que no arranca.

### Versiones de TLS {: #tls-versions }

Cada listener que Provisa termina (la API HTTP y la UI, pgwire, Bolt, MCP, gRPC y Arrow Flight) acepta TLS 1.2 y TLS 1.3, y rechaza TLS 1.0 y 1.1. Provisa no fija por sí misma ninguna versión de protocolo ni lista de cifrados. Los listeners pgwire y Bolt usan los valores predeterminados de servidor de `ssl` de Python (mínimo TLS 1.2). gRPC y Arrow Flight usan los valores predeterminados de gRPC (mínimo TLS 1.2). Las versiones no son configurables.

**Clientes TLS 1.2 del listener HTTP.** Un listener compilado sirve la API HTTP y la UI. Acepta un cliente TLS 1.2 que ofrezca una suite ECDHE con AES-GCM o ChaCha20-Poly1305, y rechaza uno que ofrezca solo suites de cifrado DHE o CBC. Los clientes TLS 1.3 no se ven afectados, y tampoco los demás listeners. En Windows, el listener HTTP también usa los valores predeterminados de `ssl` de Python.

### Limitación de inicios de sesión {: #login-throttling }

Adivinar contraseñas no depende del protocolo, porque la misma cuenta puede atacarse por HTTP, pgwire y Bolt. Por eso el contador vive en la capa de validación de credenciales, de modo que un bloqueo ganado en cualquier sitio se aplica en todas partes.

Está activada por defecto (cinco fallos en cinco minutos bloquean al sujeto durante quince minutos) y se ajusta en `auth.login_throttle`. Un sujeto bloqueado se rechaza antes de examinar siquiera la credencial, y una autenticación correcta borra el historial de ese sujeto.

La clave es el principal que lleva el protocolo. Una superficie solo bearer no lleva principal, así que la clave es un resumen de la propia credencial; lo que eso impide es que un token incorrecto se reproduzca sin límite. El almacén es por proceso, así que un despliegue con varios workers de API permite hasta `max_attempts` por worker: la limitación frena las adivinanzas, no es una cuota distribuida.

### Sondeo de roles {: #role-probing }

Nombrar un rol que el autor de la llamada no tiene se trata como un evento de seguridad detectado de gravedad alta, en todas las superficies: la API HTTP, MCP, pgwire, Bolt, Arrow Flight, el servicio Flight de airport y gRPC. Un cliente legítimo nombra los roles que se le dieron; uno que nombra otro está roto o está sondeando.

La solicitud se rechaza. Al autor de la llamada solo se le dice «not permitted», nada sobre si el rol existe, y la conexión o sesión termina donde la hay: la conexión pgwire, la sesión Bolt, la llamada gRPC, la sesión MCP. La excepción es la API HTTP con cualquier credencial que no sea un token de acceso personal, porque allí el navegador presenta su sesión o el token de su proveedor de identidad, por lo que el rechazo sigue nombrando el rol.

Lo demás depende de la credencial y del transporte:

| Credencial | Transporte | Se suspende |
|---|---|---|
| El token de un visitante de un sandbox de demo | la API HTTP | nada |
| Token de acceso personal | cualquiera | el token |
| Token firmado por un proveedor de identidad externo | MCP, pgwire, Bolt, Flight, gRPC | el acceso por token del principal a la organización |
| Token firmado por un proveedor de identidad externo | la API HTTP | nada |
| Una sesión o contraseña que este despliegue comprueba | cualquiera | nada |
| Una sesión MCP local (sin bearer) | MCP | nada; el evento va al registro del operador |

La API HTTP es la excepción porque el navegador presenta el mismo token bearer que un cliente de API, de modo que el servidor no puede distinguirlos, y una pestaña que aún nombra un rol que el usuario ha perdido (después de que un administrador cambie sus roles, o tras cambiar de organización) es algo habitual. MCP y los demás transportes nunca son una sesión de navegador. Allí el evento se rechaza, se registra y se notifica como cualquier otro; solo se omite la suspensión. El token de un visitante de un sandbox de demo es un token de acceso personal, pero es la única credencial de la pestaña del navegador del visitante, así que en la API HTTP se trata como una sesión: se rechaza y se registra, nunca se suspende.

Un token suspendido se rechaza como uno revocado. Un principal cuyo acceso por token está suspendido se rechaza en MCP, pgwire, Bolt, Flight y gRPC en esa organización, y aún puede iniciar sesión en la interfaz. Solo un administrador levanta una suspensión; nada la levanta por tiempo. Equipo → Acceso suspendido enumera cada suspensión con el evento que la causó y la levanta (`GET /admin/orgs/{org}/suspensions`, `POST /admin/orgs/{org}/suspensions/lift`).

Cada evento se escribe en el registro de administración de la organización (acción `security.role_probe`) con el principal, el identificador de la credencial, la dirección del cliente, el transporte, el endpoint o la herramienta, el rol nombrado, los roles que tiene, la hora y los identificadores de las sentencias auditadas más recientes del principal. Su texto permanece en el registro de auditoría de consultas y se lee con el derecho `view_governance`.

Los administradores de la organización reciben un correo donde el despliegue envía correo. El evento también se envía como JSON al webhook de seguridad del operador cuando `security.webhook_url` está definido. Lo que sale de la organización nombra el principal, el identificador de la credencial, el transporte, el endpoint, el rol nombrado, la hora y la gravedad, con un enlace a la vista de administración; no incluye ninguna sentencia ni ningún rol que se tenga. Un aviso que no se puede entregar se registra y nunca deshace el rechazo ni la suspensión.

### Nombrar la organización {: #naming-the-org }

En modo multiinquilino cada solicitud nombra la organización para la que es. Pertenecer exactamente a una organización no la nombra: una solicitud que no nombra ninguna se rechaza, y el rechazo dice qué enviar. Cada superficie nombra una organización así:

| Superficie | Cómo nombra un cliente la organización |
| ------- | -------------------------- |
| HTTP (interfaz, REST, GraphQL) | El nombre de host propio de la organización, `acme.provisa.dev`, o la cabecera `X-Org-Provisa` en el host del plano de control |
| pgwire | El nombre de la base de datos (`psql -d acme`, el campo de base de datos de una herramienta de BI), o el nombre de host propio de la organización marcado por TLS |
| Bolt | El nombre de la base de datos, `<org>.provisa_<role>` (o `<org>.provisa_ops_<role>`), o el nombre de host propio de la organización marcado por TLS |
| Arrow Flight | `"org"` en el ticket |
| gRPC | La cabecera de metadatos `x-provisa-org` |
| MCP (transporte HTTP) | El nombre de host propio de la organización, o la cabecera `X-Org-Provisa` |
| Cliente Python | `org=` en `ProvisaClient`, `connect()` y `adbc_connect()`; `?org=` en una URL de SQLAlchemy |

Un cliente pgwire que marca un nombre de host por TLS lo envía en el ClientHello de TLS, y Provisa lee de ahí la organización. Cuando el nombre de host y el nombre de la base de datos nombran ambos una organización y difieren, la conexión se rechaza; no se prefiere ninguno. El nombre de base de datos `provisa`, el predeterminado, no nombra ninguna organización, y una herramienta de BI conectada a una organización muestra
esa organización como su base de datos. En Bolt, `SHOW DATABASES` lista un `<org>.provisa_<role>` por cada organización a la que
pertenece el usuario; un `provisa_<role>` sin más se rechaza en modo multiinquilino, y una sesión se queda en la
organización que nombró primero.

Un nombre es una petición, no una concesión. Llega en todas partes al mismo resolutor, que rechaza una organización de la que el principal autenticado no es miembro ni tiene el derecho entre organizaciones.

Un token de acceso personal se emite para una organización y la nombra él mismo. Solo abre esa organización: una solicitud que nombra otra se rechaza, aunque el propietario del token pertenezca a ambas.

Un despliegue de un solo inquilino no tiene organización que nombrar. Ninguna superficie lee ahí un nombre de host, un nombre de base de datos ni una cabecera para ello.

## Secretos entre organizaciones {: #secrets-across-organizations }

Los secretos de una organización solo los lee esa organización. En el almacén propio de Provisa cada secreto se guarda bajo su organización. En un servicio central (Vault, AWS Secrets Manager, GCP Secret Manager, Azure Key Vault) de un despliegue de muchas organizaciones, cada lectura se hace dentro del prefijo de la organización que lee, y una referencia que lo abandonaría se rechaza. Los prefijos y los pasos para mover los secretos existentes bajo ellos están en [Secretos](secrets.md#one-organizations-secrets-in-a-central-service).

## Telemetría entre organizaciones {: #telemetry-across-organizations }

En un despliegue que comparten muchas organizaciones, las señales operativas (`"ops"."traces"` y, en el motor Trino, las métricas y los registros que lo acompañan) son un único almacén al que llega el trabajo de todas las organizaciones. Cada span registra la organización para la que se inició, guardada como `tenant_id`, y cada lectura de las señales responde solo las filas de la organización que lee, sea cual sea el rol. Un span iniciado fuera del trabajo de cualquier organización (el arranque del servidor, por ejemplo) no pertenece a ninguna y ninguna lo lee. El administrador de la plataforma no tiene acceso a datos en ninguna organización y no lee ninguna a través de Provisa.

Las señales operativas se conservan indefinidamente en ambos motores, como el registro de auditoría: la compactación reescribe los archivos en que se guardan y no elimina ninguna de sus filas. En Trino son las tablas Iceberg del catálogo `otel`. En un motor nativo (DuckDB) el servidor deposita sus propios registros de traza como archivos Parquet en su carpeta de telemetría y el motor los lee con el mismo nombre, `"ops"."traces"`, con la vista de linaje de refrescos `"ops"."mv_refresh_lineage"` sobre ellos; ambos se leen con la misma regla por organización.

Las señales se guardan en claro en su almacén. Una carga de trabajo que necesite más que un límite por organización dentro de un despliegue se ejecuta en un despliegue dedicado; una muy sensible o regulada se autoaloja.

## Trabajo en segundo plano entre organizaciones {: #background-work-across-organizations }

Un proceso que sirve a muchas organizaciones ejecuta el trabajo en segundo plano de cada una como esa organización. El procesamiento de cambios de cada organización (el bucle de eventos que deposita los cambios de las fuentes y refresca las vistas sobre ellos), sus construcciones de réplicas y los disparadores de tabla que activan pertenecen a su propio runtime: un cambio lo procesa el trabajo de su propia organización, lee su fuente con la dirección y la credencial de esa organización y escribe en el almacén de esa organización. Cada entorno de una organización tiene su propio slot de replicación lógica de PostgreSQL y su publicación, nombrados por la organización, el entorno y la fuente, de modo que dos organizaciones que nombran igual una fuente en una misma base de datos leen cada una sus propios cambios.

## Residencia de datos {: #data-residency }

En un despliegue con regiones, una tabla puede nombrar una región como su hogar, y sus datos personales se almacenan y procesan allí.

- Solo la región hogar construye y refresca la réplica de la tabla. Cualquier otra región lee esa réplica en su sitio, con las reglas de fila y columna del lector aplicadas en la región hogar, de modo que solo sale de ella lo que el lector puede ver.
- Una región hogar cuya réplica no está construida, o cuyos almacenes no se pueden alcanzar, rechaza la lectura (`query.home_region_unavailable`). La fuente nunca se lee en vivo desde otra región en su lugar.
- Un borrador solo se previsualiza donde vive. Una tabla en borrador que nombra una región se lee para la vista previa de su responsable solo en los nodos de esa región y se rechaza en otros sitios; la copia que deposita la vista previa se conserva allí para su publicación. Una copia que cualquier región tenga de una tabla, en borrador o publicada, cuyo hogar es ahora otra región se retira y después se elimina.
- Establecer, cambiar o quitar la región de una tabla requiere el derecho `data_residency` para las regiones implicadas, además de ser dueño de la tabla a través de su dominio. Un traslado puede pasar por borrador, de modo que la tabla no se sirve en ningún sitio entretanto.

Las reglas de fila y columna escritas sobre la región del nodo que responde (`current_setting('provisa.region')`) y sobre el atributo `region` de los miembros deciden qué cruza entre regiones. [Regiones](regions.md) describe por completo las regiones, la asignación de hogar y estas reglas.

## Refuerzo del despliegue {: #deployment-hardening }

### Credenciales de los almacenes y dónde escuchan {: #store-credentials-and-where-the-stores-listen }

Los almacenes incluidos no tienen credenciales predeterminadas. El almacén del modelo PostgreSQL, Redis, MinIO, la cuenta de administración de Grafana y el secreto compartido del clúster Trino reciben cada uno un valor generado para el despliegue:

- Los lanzadores (`provisa start`, los instaladores de escritorio y de servidor) los generan una vez y los guardan en `~/.provisa/store-credentials.env` (modo 600). Un valor que ya esté en el entorno se usa tal cual, y un nodo secundario, que usa los almacenes del primario, se niega a iniciar sin los del primario.
- Los módulos de Terraform los generan con `random_password` y entregan los mismos valores a cada nodo. Se conservan en el estado de Terraform, así que proteja el estado como protegería las contraseñas.
- El chart de Helm no fija ninguno. Exige un Secret que usted crea, nombrado por `credentials.existingSecret`, con `pg-password`, `source-pg-password` (la contraseña de `provisa_source`, el inicio de sesión con el que se conectan los orígenes PostgreSQL del chart), `redis-password`, `minio-access-key`, `minio-secret-key`, `grafana-admin-password` y `trino-shared-secret`.

Redis exige su contraseña, y la contraseña del rol de PostgreSQL se vuelve a fijar en cada inicio para que un volumen creado antes siga la contraseña actual del despliegue. Los almacenes, el motor de federación y los servicios de telemetría publican sus puertos en una sola dirección, `PROVISA_STORE_BIND_IP`: `127.0.0.1` en un nodo independiente, o la dirección privada del primario cuando los secundarios se conectan a él. La cuenta de administración de Grafana recibe la contraseña generada; la pila de compose deja que visitantes anónimos vean los paneles, y el chart de Helm no admite ningún visitante anónimo.

### Cifrado en tránsito {: #transport-encryption }

Cada listener que Provisa termina sirve TLS (véase [Versiones de TLS](#tls-versions)). Un nodo servidor usa el certificado de `PROVISA_TLS_CERT`/`PROVISA_TLS_KEY`, o genera uno autofirmado. El chart de Helm sirve TLS de forma predeterminada (`tls.enabled: true`) desde el Secret `kubernetes.io/tls` que nombra `tls.secretName`.

### El PostgreSQL embebido {: #the-embedded-postgresql }

Los niveles de escritorio y nativo ejecutan PostgreSQL embebido. En macOS y Linux escucha en un socket unix dentro de su directorio de datos (modo 700), al que solo llega la cuenta propietaria del directorio. Por TCP (Windows, donde escucha en 127.0.0.1), cada conexión debe dar una contraseña generada para el directorio de datos y guardada en él (`provisa.password`, modo 600). Nunca se inicia como root.

### El motor de federación (Trino) {: #the-federation-engine-trino }

- **Entre nodos.** Un coordinador y sus workers se autentican entre sí con el secreto compartido generado del despliegue (`internal-communication.shared-secret`). Cifrar su tráfico es una opción del operador, desactivada de forma predeterminada. Mientras está desactivada, ese tráfico queda dentro de la red privada o el clúster del despliegue. Actívela donde un requisito de cumplimiento o de confianza cero pida cifrado dentro del despliegue. Trino documenta que ralentiza las consultas con mucho shuffle (joins distribuidos, agregaciones, funciones de ventana) entre un 10 % y más de un 100 %. En un despliegue con compose es el ajuste `engine.trino_internal_tls` (Ajustes del despliegue → Motor), con la red del motor y la dirección fija del coordinador a su lado, y se aplica en el siguiente inicio. Con el chart de Helm es el valor `trino.internalTls`; el chart genera la CA y el certificado que usan los nodos, los conserva entre actualizaciones y direcciona cada nodo por el nombre DNS de su pod. Los motores de la plataforma alojada son coordinadores de un solo nodo, sin tráfico entre nodos, y lo rechazan.
- **Datos volcados.** La ejecución tolerante a fallos cifra los datos de intercambio que vuelca con una clave generada para cada consulta y descartada cuando esta termina (`fault-tolerant-execution.exchange-encryption-enabled=true`, fijado explícitamente). No se usa el volcado a disco heredado.
- **Organizaciones en un motor.** Los catálogos de cada organización son suyos, con el nombre de la organización, y las sentencias de cada organización se ejecutan en su propio grupo de recursos.
- **Los catálogos, y las credenciales que contienen, viven solo en la memoria del motor.** Provisa crea cada catálogo de Trino en tiempo de ejecución, y cada uno guarda las propiedades de conexión de su fuente, contraseñas incluidas. Todo motor que ejecuta Provisa los mantiene en memoria (`catalog.store=memory`): ningún catálogo se escribe en el disco del motor y ninguno se monta desde un archivo. Un coordinador que se reinicia vuelve sin catálogos; cada proceso de Provisa lo nota en su siguiente consulta, y el vigilante del motor en menos de un minuto, y vuelve a crear los catálogos que sirve. Una fuente Kafka con credenciales SASL necesita un archivo: el conector Kafka de Trino lee su configuración de cliente solo de un archivo, así que Provisa la escribe, contraseña incluida, en `kafka-client/<catalog>.properties`. El archivo solo lo lee Trino. Donde Provisa se ejecuta como root, como en la pila de contenedores, es del usuario de Trino (modo 0600 en un directorio 0700). Donde Provisa se ejecuta como otro usuario junto al contenedor de Trino, como en una instalación nativa, se asigna en cambio al grupo de Trino (modo 0640 en un directorio 0750): el grupo es `PROVISA_ENGINE_FILES_GID`, 1000 por defecto, el usuario de Provisa debe pertenecer a él, y una escritura de un usuario ajeno se rechaza por nombre. La clave de cliente de un host de código se escribe igual, y sus certificados, que son públicos, los puede leer cualquiera (modo 0644). En la pila de contenedores el directorio es un volumen en memoria que comparten la API y el motor. En los motores de la plataforma alojada es el propio Secret de Kubernetes del motor, guardado en la memoria del nodo y legible solo por el grupo de Trino (modo 0440). En ambos casos el archivo nunca llega a un disco. En los motores alojados una fuente Kafka debe nombrar un registro de esquemas: una cuyos tópicos tienen columnas que solo declara el modelo se rechaza por nombre al guardarla o aplicarla, ya que sus descripciones de tabla necesitarían un directorio que no se puede dar al motor en ejecución. Al arrancar la pila se eliminan los archivos de catálogo y de cliente Kafka que versiones anteriores dejaron en disco.

### Orígenes en un despliegue compartido {: #sources-on-a-shared-deployment }

En un despliegue que aloja muchas organizaciones, los orígenes de una organización solo pueden alcanzar direcciones públicas, nunca la red privada de la plataforma, donde están su almacén del modelo, su caché y su almacén de objetos. La comprobación se aplica cuando se guarda un origen, desde la interfaz, la API de administración o una aplicación de configuración, y de nuevo en cada conexión y cada redirección HTTP. Los orígenes de un sandbox de demostración quedan además atados a la dirección en la que se comprobaron. La organización propia del despliegue, cuyos orígenes configura el operador, no está sujeta a esto.

## Cifrado en reposo y las claves propias de la organización {: #encryption-at-rest-and-the-organizations-own-keys }

El cifrado con una clave propia de la organización está disponible y permanece desactivado hasta que la organización lo activa. Nada se cifra con una clave de la organización a menos que un administrador de la organización cree una.

**La clave de cifrado de la organización** envuelve los secretos de la organización, sus columnas cifradas y el texto de consulta de su auditoría. Un administrador de la organización la crea en **Admin → Org Secrets → Org Key**, o con `PUT /admin/org-encryption`. Sin cuerpo, Provisa genera la clave, que nunca se muestra, y un cuerpo `key_b64` aporta 32 bytes propios. `GET /admin/org-encryption` informa solo de su huella. Sin clave de organización, los datos de la organización se envuelven con la clave del despliegue (`encryption.provider` en `provisa.yaml`). Un despliegue que no configura ningún proveedor de cifrado guarda sin cifrar las columnas cifradas y el texto de consulta de la auditoría; los secretos nunca se guardan en claro (véase [Secrets](secrets.md#provisas-built-in-store)).

**La carpeta de la organización** contiene sus archivos subidos y aterrizados, los archivos de volcado de su motor y sus archivos temporales. Un administrador de la organización activa su cifrado en **Admin → Org Secrets → File folder encryption**, o con `PUT /admin/org-files` (`{"encrypted": true, "key_reference": "${secret:NAME}"}`). `POST /admin/org-files/generate-key` responde una sola vez con una clave nueva de 256 bits, que debe guardarse en la bóveda. La clave permanece en la bóveda propia de la organización (AWS Secrets Manager, GCP Secret Manager, Azure Key Vault o HashiCorp Vault). Provisa guarda solo la referencia, y gocryptfs mantiene cifrados en disco los archivos de la carpeta con esa clave. Esto requiere FUSE, es decir, un host o contenedor Linux con `/dev/fuse`; en macOS el ajuste se rechaza.

En un despliegue autoalojado, que normalmente ejecuta una organización en sus propios motores, activar ambos cifra con sus claves los secretos, archivos, archivos de volcado y archivos temporales de esa organización:

- El motor DuckDB que ejecuta una organización vuelca a la carpeta de la organización.
- Las filas que obtiene un filtro de filas y el código subido se preparan en la carpeta de la organización.
- La ejecución tolerante a fallos de Trino cifra los datos de intercambio volcados con una clave generada para cada consulta y descartada cuando esta termina (`fault-tolerant-execution.exchange-encryption-enabled=true`). Provisa no activa el volcado a disco heredado de Trino.
- Trino mantiene los catálogos de la organización, con sus credenciales, en memoria y no escribe ninguno en disco (`catalog.store=memory`); la configuración de cliente SASL de una fuente Kafka está en un archivo que solo lee Trino, por su usuario o su grupo, en memoria en la pila de contenedores (consulte [El motor de federación](#the-federation-engine-trino)).
- Un motor de federación PostgreSQL escribe sus archivos temporales donde ese servidor PostgreSQL los guarda, bajo el cifrado de almacenamiento propio del servidor, no en la carpeta de la organización.

### Plataformas alojadas compartidas y dedicadas {: #shared-and-dedicated-hosted-platforms }

La plataforma alojada compartida aísla las organizaciones de forma lógica. Un solo despliegue las atiende a todas, y los datos de cada organización siguen siendo suyos mediante la gobernanza, sus propios esquemas, catálogos y grupos de recursos en el motor, sus propias claves, claves por consulta para los datos volcados del motor y el rechazo de sus orígenes en las direcciones privadas de la plataforma. Se recomienda para experimentación y pequeñas empresas. Una plataforma alojada dedicada está separada físicamente, con sus propias máquinas, red y almacenes al servicio de un solo cliente. Para cargas de trabajo muy sensibles o reguladas, autoaloje Provisa dentro de su propio perímetro, donde sus propios operadores tienen cada clave y cada host. Las plataformas alojadas no cuentan con un informe SOC 2. Si necesita SOC 2, recomendamos el autoalojamiento.

### Python en el navegador {: #python-in-the-browser }

Las pestañas Python y Notebook de Explore ejecutan Python en el navegador del visitante. Cada lectura que hace va al servidor como el usuario con sesión iniciada, con su rol activo, su organización y su entorno, y se gobierna exactamente igual que la misma sentencia desde cualquier otro cliente.

## Modo de alta seguridad {: #high-security-mode }

`security.mode: high` en `provisa.yaml` afirma una garantía: el backend de Provisa nunca maneja datos en texto plano. Cada columna que importa está cifrada en el origen, y solo un cliente con la clave de descifrado puede leerla. Esa garantía tiene consecuencias que un despliegue debe planificar.

**Qué hace el modo:**

- **Los endpoints de datos exigen prueba de descifrado en el cliente.** Todo bajo `/data/` devuelve 403 salvo que quien llama presente la cabecera `X-Provisa-KMS-Key`, la marca de un cliente JDBC o Python configurado para descifrar localmente. Un navegador o un consumidor REST en texto plano no lleva esa clave y se rechaza. La puerta deniega por defecto todo el árbol: una ruta añadida mañana queda protegida el día que se publica, y una excepción hay que argumentarla.
- **Los endpoints de metadatos de esquema siguen abiertos.** `/data/sdl`, `/data/introspection`, `/data/schema-version`, `/data/domains`, `/data/proto` y `/data/compile` no devuelven datos de filas, y un cliente tiene que leer el esquema (incluidos los campos `@encrypted`) antes de poder conectarse.
- **gRPC y Arrow Flight siguen sirviendo, con la misma prueba.** Son los transportes que usan de verdad los clientes que cifran; cerrarlos dejaría un despliegue de alta seguridad sin protocolo de cable. Una llamada de datos en cualquiera de los dos debe llevar la misma clave KMS como metadatos de llamada.
- **pgwire, Bolt y MCP no arrancan.** Ninguno de los tres tiene un handshake por conexión que pueda llevar un contexto de descifrado. Un conjunto de filas de pgwire y un resultado de Cypher van en texto plano por la red, y una llamada a una herramienta MCP entrega sus resultados a un modelo como texto. Un puerto configurado para cualquiera de ellos se rechaza al arrancar en lugar de servirse.
- **La protección de relaciones no se puede omitir.** `ignore_relationships` y `relationship_guard: false` se ignoran ambos; consulte [Gobierno de relaciones](#relationship-governance-v002).

**Comprobar que un despliegue está en el modo:** el registro de arranque lo nombra, una solicitud `/data/sql` sin clave KMS responde 403 con un mensaje que nombra el modo de alta seguridad, y los puertos de pgwire, Bolt y MCP no escuchan.

## Hook de aprobación ABAC {: #abac-approval-hook }

Este hook de política externo opcional se dispara antes de ejecutar la consulta. Cuando está configurado, Provisa llama a su motor de políticas con la identidad del usuario, los roles, las tablas, las columnas y la operación. La respuesta determina si la consulta continúa. Un comando registrado con **Requiere aprobación** se somete al mismo hook antes de cada llamada; consulte [Llamadas a comandos](#command-calls).

### Ámbito {: #scoping }

El hook solo se dispara cuando una consulta toca una tabla o un origen incluidos, así que cualquier otra consulta se ejecuta sin coste añadido.

| Configuración | Efecto |
| -------- | -------- |
| `auth.approval_hook.scope: all` | Cada tabla registrada activa el hook |
| `sources[].approval_hook: true` | Todas las tablas de ese origen disparan el hook |
| `tables[].approval_hook: true` | Esa tabla dispara el hook |

El indicador de una tabla o de una fuente también se define en la UI de administración, como **Requiere aprobación**:

- Para una tabla, en la sección **API** de su formulario. Requiere `table_registration`.
- Para una fuente, en la sección **Gobernanza** de su formulario. Requiere `source_registration`.

El formulario de la tabla indica cuándo el indicador de su fuente o `scope: all` ya cubre la tabla. Ambos formularios indican cuándo no hay ningún hook configurado. Un indicador definido antes se conserva y se aplica en cuanto se configura un hook. El hook en sí solo se define en la configuración.

Un indicador guardado surte efecto de inmediato, como una configuración aplicada, y queda registrado en el historial de cambios. En la API de administración es `approvalHook` en `tables`, `sources`, `updateTable`, `createSource`, `updateSource` y `updateSourceAllowedDomains`; consulte [Admin GraphQL](admin-graphql.md). Un guardado que lo omite conserva el indicador almacenado, y null se rechaza.

Una tabla cubierta activa el hook en todos los protocolos, para lecturas y escrituras, y cuando se lee a través de una vista. Para las filas enviadas a `POST /data/ingest/{source}/{table}` se pregunta antes de escribir ninguna. Para una sentencia que no lee ninguna tabla registrada, como `SELECT 1`, no se pregunta.

Para `CREATE TABLE … AS SELECT` se pregunta una vez, como `mutation`, antes de ejecutar su consulta. `tables` enumera las tablas que lee la consulta por su id, y la tabla nueva como `source.schema.table`, porque aún no tiene id. La tabla nueva está cubierta por el indicador de su fuente o por `scope: all`, así que se pregunta por la sentencia aunque su consulta no lea ninguna tabla. Un filtro que deba cumplirse en la tabla nueva hace que se rechace la sentencia; un filtro que nombra una tabla que lee la consulta se aplica a esa tabla.

Mientras haya un hook definido, nada de lo que Provisa guarda se responde sin preguntar, salvo que active las [aprobaciones recordadas](#remembered-approvals). Para la repetición de una sentencia preparada se pregunta de nuevo, y también para una solicitud cuya respuesta está en la caché de respuestas. En un entorno cuyas mutaciones son Reversible, para una mutación se pregunta una vez, como `mutation`. La lectura de las filas que cambiaría forma parte de ella, lleva el mismo filtro añadido y no se vuelve a preguntar.

Para construir una vista materializada sobre una tabla cubierta se pregunta como `build`. Su política debe permitir `build`. Si deniega las operaciones que no conoce, esas vistas dejan de actualizarse y se leen a través de sus definiciones.

### Protocolos {: #protocols }

Se admiten tres transportes:

| Tipo | Caso de uso | Campo de configuración |
| ------ | ---------- | ------------- |
| `webhook` | Cualquier servicio de políticas con HTTP (OPA, propio) | `url` |
| `unix_socket` | OPA o sidecar de políticas en la misma máquina | `socket_path` + `url` |
| `grpc` | Servicio de políticas de alto rendimiento en el mismo lugar | `url` (host:port) |

El transporte gRPC usa el contrato `provisa.auth.ApprovalService` definido en `provisa/auth/approval.proto`. Implemente este servicio en su motor de políticas:

```proto
service ApprovalService {
  rpc Evaluate (ApprovalRequest) returns (ApprovalResponse);
}

message ApprovalRequest {
  string user = 1;
  repeated string roles = 2;
  repeated string tables = 3;
  repeated string columns = 4;
  string operation = 5;
  map<string, string> session_vars = 6;
  string command = 7;         // a command call's name; empty for a query
  string arguments_json = 8;  // a command call's arguments as a JSON object
}

message ApprovalResponse {
  bool approved = 1;
  string reason = 2;
  string additional_filter = 3;  // a condition on the rows; empty for none
}
```

El canal gRPC es persistente, con un canal por instancia de Provisa reutilizado en todas las llamadas a ese endpoint del hook.

#### Mantener abierta la conexión {: #keeping-the-connection-open }

Cada pregunta enviada por `webhook` o `unix_socket` lleva un nuevo id aleatorio en el encabezado `X-Provisa-Question-Id`. Devuélvalo en el mismo encabezado de la respuesta y Provisa conserva la conexión para preguntas posteriores en lugar de abrir una cada vez. Para un servicio Flask, donde `is_allowed` es su política:

```python
@app.post("/evaluate")
def evaluate():
    return {"approved": is_allowed(request.json)}, {"X-Provisa-Question-Id": request.headers["X-Provisa-Question-Id"]}
```

Devolver el encabezado es opcional:

| El `X-Provisa-Question-Id` de la respuesta | Efecto |
| -------- | -------- |
| El id de la pregunta | Se usa la respuesta y se conserva la conexión |
| Ausente | Se usa la respuesta y se cierra la conexión |
| Cualquier otro id, en una conexión conservada | No se usa la respuesta, se cierra la conexión y Provisa vuelve a hacer la pregunta en una conexión nueva |
| Cualquier otro id, en una conexión nueva | No se usa la respuesta y se aplica la política `fallback` |

Devuelva el id en todas las respuestas o en ninguna, una vez y sin cambios: una respuesta que lo repite o cambia sus mayúsculas no nombra la pregunta. Una respuesta sin él en una conexión conservada no se usa, y Provisa vuelve a hacer la pregunta en una conexión nueva. También vuelve a preguntar cuando el servicio cerró una conexión conservada antes de responder, así que su servicio puede ver la misma pregunta dos veces.

Una conexión conservada deja de usarse tras 30 segundos sin preguntas, o cuando cumple 60 segundos. Un cambio en la dirección o el certificado del servicio se detecta dentro de ese tiempo. Las autoridades de certificación en las que Provisa confía se leen una vez, así que reinicie Provisa después de cambiarlas.

### Solicitud / respuesta {: #request-response }

Los tres transportes llevan el mismo payload:

| Campo | Tipo | Descripción |
| ------- | ------ | ------------- |
| `user` | string | El usuario autenticado; `anonymous` donde no hay inicio de sesión configurado (pgwire y Bolt dan el nombre que envió el cliente), o un lector de sistema con nombre para el trabajo propio del servidor. Nunca vacío. Consulte [Con qué nombre se pregunta](#who-is-asked-as) |
| `roles` | string[] | El rol de Provisa con el que actúa la solicitud |
| `tables` | string[] | IDs de las tablas que la consulta lee o escribe, incluidas las tablas detrás de una vista y las tablas de las que la tabla hub, de valores, de vínculos o de aristas de una entidad toma sus valores |
| `columns` | string[] | Nombres registrados de las columnas que la consulta lee o escribe, incluidas las que solo se usan en un filtro o una ordenación |
| `operation` | string | `"query"`, `"mutation"`, `"build"` para la construcción de una vista materializada, o `"command"` para una llamada a un comando |
| `command` | string | El nombre del comando en una llamada a un comando; vacío en una consulta |
| `arguments` | object | Los argumentos con los que se llama a un comando; vacío en una consulta |

Los transportes webhook y Unix socket intercambian JSON, con `command` y `arguments` como claves. En gRPC los argumentos viajan como el texto JSON `arguments_json`. La respuesta debe incluir `approved` y puede incluir `reason` (string) y `additional_filter` (string). Solo el booleano JSON `true` aprueba. Cualquier otro valor, como `"true"` o `1`, es una denegación que lo indica, sea cual sea el valor de `fallback`. Un cuerpo que no es un objeto JSON también es una denegación.

Una consulta denegada se rechaza con 403 y el código `data.approval_denied`. El motivo está en el mensaje.

### Con qué nombre se pregunta {: #who-is-asked-as }

A menudo las filas se leen después de que haya terminado la solicitud que las quería. `user` es entonces la persona para la que se lee:

- Cada sondeo de una consulta en vivo pregunta como su suscriptor. Una persona a la que su política deniega después de suscribirse no recibe más filas. Cada sondeo figura además en el registro de auditoría de consultas a nombre de esa persona.
- Una mutación guardada en un entorno Reversible pregunta como la persona que la envió.
- El trabajo que una solicitud deja en ejecución en segundo plano, como una ejecución de descubrimiento, pregunta como la persona que lo inició.
- Un disparador programado pregunta como `scheduler:<trigger id>`, y la relación programada comprueba como `scheduler:relationships:kind_checks`.

Para una lectura que no se hace para ninguna persona se pregunta con un nombre fijo, que su política puede permitir o denegar:

| `user` | Qué se lee |
| -------- | -------- |
| `system:view-refresh` | Las filas que guarda una vista materializada, para todos los lectores. Esto vale incluso cuando la solicitud de una persona inició la actualización |
| `system:build-check` | Lo que una comprobación de las filas de una construcción pregunta al servicio de calidad de datos de Provisa |
| `system:live-output` | Las filas que una consulta en vivo envía a un tema de Kafka configurado |
| `system:profiler` | La ejecución programada de una fuente Data Profiler |
| `system:fake-checks` | Las comprobaciones programadas de lo que revelan los valores ficticios |
| `system:model-build` | Lo que una construcción del modelo mide para las columnas enmascaradas con valores ficticios |
| `system:metadata-export` | Los resultados de calidad de datos que una publicación programada envía a un catálogo de datos |
| `system:demo-data` | Los perfiles y las filas generadas de una demo |
| `system:startup` | La lectura que hace un worker antes de declararse listo |

Una política que solo permite los usuarios que conoce debe permitir estos nombres, o el trabajo se detiene donde el hook cubre una tabla. Un inicio de sesión cuyo nombre de usuario coincide con uno de estos nombres se juzga como ese nombre, así que no emita un nombre de usuario así.

Provisa nunca pregunta con un `user` vacío. Una lectura que no nombra ni a una persona ni a un lector de sistema se rechaza y se registra como error, aunque `fallback` sea `allow`.

### Filtros añadidos {: #added-filters }

`additional_filter` es una condición SQL sobre una fila, como `region = 'east'`. Omítala, o envíe `null`, para no añadir ninguna.

La condición rige en cada tabla cubierta que la sentencia lee o escribe, en cada rama, subconsulta y vista, y limita qué filas puede tocar una escritura. Cada parte unida por `AND` se aplica por separado. Para aplicar una parte a una sola tabla, califique sus columnas con el nombre registrado de la tabla, con o sin su dominio: `orders.region = 'east'` o `sales.orders.region = 'east'`. Un alias que la sentencia da a una tabla no es un nombre que el filtro pueda usar.

Una tabla en una subconsulta del filtro es siempre la tabla registrada con ese nombre. Un CTE o una tabla temporal a la que quien llama da el mismo nombre nunca se lee en su lugar. Escriba el dominio, como en `sales.payments`, cuando dos dominios tengan una tabla con el mismo nombre.

La solicitud se rechaza cuando el filtro no puede regir:

- A una tabla cubierta de la sentencia le falta una columna que el filtro lee, y el filtro no nombra su tabla. Con `scope: all` una vista también es una tabla cubierta.
- El filtro nombra una tabla que la sentencia no lee.
- Una tabla cubierta se lee a través de una vista que se responde con sus propias filas guardadas: una vista bitemporal, una vista de una transformación de columna o de un comando de código, o una copia que mantiene otra región. Esto vale aunque la sentencia también lea la tabla directamente.
- Los valores de una tabla cubierta se leen de la tabla hub, de valores, de vínculos o de aristas de una entidad, o en las páginas de entidades de un steward (pares vetados, bloques demasiado grandes, conflictos de alias, sugerencias de alias, explicaciones de nombres).
- El filtro no es una sola condición: una sentencia, varias sentencias, un valor, un agregado o una condición con un parámetro como `$1`.
- Una subconsulta del filtro lee un nombre que no tiene ninguna tabla registrada, o que tiene más de una.
- Una subconsulta del filtro lee la fila de fuera. `id IN (SELECT order_id FROM sales.payments)` funciona; `EXISTS (SELECT 1 FROM sales.payments p WHERE p.order_id = orders.id)` no.
- La solicitud es un `build`, cuyas filas se guardan para todos los lectores, o un `command`.

### Llamadas a comandos {: #command-calls }

Un comando con `requires_approval` activado (el interruptor **Requiere aprobación** del formulario del comando) pasa por el hook antes de cada llamada, en todas las superficies. Solo se ejecuta si el hook lo aprueba. La solicitud lleva `operation: "command"`, el nombre del comando y sus argumentos; `tables` y `columns` están vacíos.

```json
{
  "user": "dana@example.com",
  "roles": ["analyst"],
  "tables": [],
  "columns": [],
  "operation": "command",
  "command": "create_issue",
  "arguments": {"input": {"title": "Crash on save"}}
}
```

Dos rechazos, ambos 403:

- `functions.approval_unavailable`: no hay hook configurado. A diferencia de una consulta, un comando que necesita aprobación nunca pasa sin uno.
- `functions.approval_denied`: el hook no aprobó, o añadió un filtro, que un comando no puede llevar. El motivo está en el mensaje.

### Aprobaciones recordadas {: #remembered-approvals }

Puede hacer que Provisa recuerde las respuestas del servicio durante poco tiempo, para que no se vuelva a preguntar por la misma consulta de la misma persona dentro de ese tiempo. Está desactivado de forma predeterminada. Actívelo en **Admin > Security > Approval Hook**, donde empieza en 5 segundos.

El tiempo es el ajuste `auth.approval_hook.remember_s`, en segundos enteros. Con 0 está desactivado; puede fijarse de 1 a 60. También está en la tarjeta Seguridad de la página de configuración. Para un despliegue sin valor guardado, defina la variable de entorno `PROVISA_APPROVAL_HOOK_REMEMBER_S` o ponga `remember_s` en el bloque del hook. Un valor guardado prevalece sobre la variable de entorno, que prevalece sobre el archivo de configuración.

```yaml
auth:
  approval_hook:
    type: webhook
    url: "http://opa.internal:8181/v1/data/provisa/allow"
    remember_s: 5       # 0 (the default) asks the service for every query
```

Un cambio guardado no necesita reinicio. El proceso del servidor que lo guarda lo usa desde la siguiente consulta, y los demás lo recogen en unos segundos.

Con esto activado, su servicio de aprobación ya no ve cada consulta, y un cambio que haga en el servicio tarda hasta `remember_s` segundos en surtir efecto. La página lo indica junto al ajuste.

Qué se recuerda, y para qué:

- Una respuesta solo se reutiliza para una pregunta que coincide en todo lo que se envía al servicio: `user`, `roles`, `tables`, `columns`, `operation` y los valores de sesión. Para otra columna u otra persona se pregunta.
- Solo se recuerdan las consultas. Para una mutación, un `build` y una llamada a un comando se pregunta cada vez.
- Una denegación se recuerda durante el mismo tiempo que una aprobación.
- El `additional_filter` de una aprobación se recuerda con ella y se aplica cada vez que se usa la aprobación.
- Una respuesta que el servicio no dio nunca se recuerda: la respuesta de `fallback` para un servicio caído, demasiado lento o tras un circuit breaker abierto se usa solo para esa solicitud.
- Las respuestas se guardan en la memoria de cada proceso de Provisa. Un cambio en la configuración del hook empieza sin ninguna recordada, y también un cambio de `remember_s`.

El registro de auditoría de consultas indica cuándo una sentencia se dejó pasar, o se rechazó, con una respuesta recordada: su columna `enforced` contiene `"approval": "remembered"`.

### Tiempo límite y alternativa {: #timeout-and-fallback }

```yaml
auth:
  approval_hook:
    type: grpc          # webhook | grpc | unix_socket
    url: "localhost:50051"
    timeout_ms: 500     # default 500
    fallback: deny      # allow | deny — applied on timeout or error
    scope: ""           # "" = use per-table/per-source flags; "all" = every registered table
```

Ante un tiempo de espera agotado o un error de transporte se aplica la política `fallback`. El tiempo de espera predeterminado es de 500 ms, así que un hook que tarda más en responder no ha respondido. Con `fallback: allow`, esa solicitud se ejecuta entonces como si el hook la hubiera aprobado, sin filtro añadido, aunque el hook la hubiera denegado. Defina `timeout_ms` por encima de la respuesta más lenta que espere, o mantenga `fallback: deny`.

Una solicitud también tiene su propio límite de tiempo, definido para el protocolo por el que llegó. Si se agota antes de que el hook responda, la solicitud termina con su tiempo de espera: no se usa la respuesta tardía, ni tampoco la política `fallback`.

Un circuit breaker evita que un endpoint de hook lento retenga cada solicitud. Se abre tras 5 fallos consecutivos, y mientras está abierto responde la política `fallback`. Después de 30 segundos se deja pasar una llamada como prueba: si tiene éxito, el breaker se cierra, y si falla, el breaker se abre otros 30 segundos.

### Ejemplo de configuración {: #configuration-example }

```yaml
auth:
  approval_hook:
    type: webhook
    url: "http://opa.internal:8181/v1/data/provisa/allow"
    timeout_ms: 300
    fallback: deny

sources:
  - id: analytics_pg
    approval_hook: true   # all tables on this source require hook approval

tables:
  - id: salary_data
    approval_hook: true   # this table always requires hook approval
```

## Secretos {: #secrets }

Las credenciales usan la sintaxis `${env:VAR_NAME}`, resuelta en tiempo de ejecución. Las contraseñas nunca se guardan en la base de datos de configuración.

Para el servicio completo de secretos (bóvedas, sintaxis de referencias y proveedores), consulte [Secretos](secrets.md).
