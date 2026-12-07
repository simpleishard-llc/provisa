# Principios del Modelo de Dominio {: #domain-model-principles }

---

## 1. Gobierno {: #1-governance }

### Principios fundamentales {: #core-principles }

1. **Todo recurso debe pertenecer a un dominio.** Las tablas, vistas y relaciones son todos activos de dominio. No existen recursos flotantes sin gobernar. El dominio es la unidad de responsabilidad.
2. **Todo dominio debe tener un steward.** Un dominio puede existir en estado pendiente hasta que se asigne un steward, pero no puede servir datos gobernados sin uno.
3. **El administrador es propietario de los orígenes.** Los orígenes son infraestructura, no recursos de dominio. El administrador registra y gestiona las conexiones a los sistemas de datos externos.
4. **Los stewards pueden reclamar tablas para un dominio.** Una reclamación es exclusiva, así que una tabla pertenece exactamente a un dominio. Reclamar es el acto gobernado que une la infraestructura con el modelo.
5. **Los stewards pueden crear vistas intradominio a partir de activos del dominio.** Las vistas expresan lógica de negocio, como joins, agregaciones y métricas derivadas, sobre activos que el steward posee en el mismo dominio. Una vista crea significado semántico nuevo y necesita la aprobación del steward.
6. **Los analistas pueden crear consultas entre dominios a partir de relaciones aprobadas.** Las consultas son vistas interdominio escritas en cualquier lenguaje de consulta admitido. No crean semántica nueva; recorren caminos de relación aprobados. No hace falta otra aprobación, porque la gobernanza ocurre antes, en las capas de relación y de visibilidad de columnas. El compilador rechaza cualquier recorrido que no esté en el catálogo de relaciones aprobadas, así que el catálogo es quien impone.
7. **Cualquiera puede solicitar acceso a un recurso del dominio.** El acceso se concede por recurso, nunca por consulta. Si tiene acceso a un recurso, puede consultarlo. La gobernanza se impone en tiempo de ejecución a través del pipeline.

### Recursos: tablas y vistas como pares {: #resources-tables-and-views-as-peers }

Una tabla y una vista solo se diferencian en su origen. Una tabla se reclama de un origen y una vista la define un steward. En cuanto cualquiera de las dos es un activo del dominio, el modelo de gobernanza las trata igual:

- Ambas son activos de dominio por derecho propio, visibles en el catálogo
- Ambas pueden ser el destino de una relación
- Ambas pueden concederse bajo el Principio 6
- Ambas están sujetas al mismo pipeline de gobierno

Un steward puede reclamar tablas de forma privada y exponer únicamente vistas curadas como productos de datos de cara al público.

### Composición de vistas {: #view-composition }

Una vista siempre pertenece a un solo dominio. Solo hay un tipo de vista, y siempre es intradominio. Una vista existe para uno de dos fines:

- **Importación entre dominios.** El origen está fuera del dominio. Los datos entre dominios solo pueden ingresar a un dominio mediante una vista, que actúa como un adaptador de solo lectura que nombra los datos externos como un concepto de negocio del dominio.
- **Derivación local.** El origen es del mismo dominio. La vista deriva datos nuevos o calculados a partir de activos de dominio existentes. Los datos nuevos o derivados solo pueden existir como una vista.

Una vista puede hacer referencia a:

- Tablas reclamadas dentro del mismo dominio
- Campos importados de otro dominio bajo una concesión de acceso a campos
- Otra vista dentro del mismo dominio, cuando la variación tiene un propósito: restricción de campos, agregación o enriquecimiento mediante una unión adicional

Nada técnico limita cuántos niveles de vistas se componen. El control de calidad es el criterio del steward durante la revisión HITL.

Toda vista lleva un propósito de negocio declarado, indicado en el momento de la creación:

- Forma parte del artefacto gobernado: los stewards aprueban sabiendo para qué sirve la vista
- Se hace referencia a él en las solicitudes de acceso bajo el Principio 7, para que el steward pueda evaluar la idoneidad
- Se transmite desde la creación de la vista a lo largo de todo el flujo de trabajo de gobierno

### Consultas {: #queries }

Una consulta recorre caminos de relación aprobados sobre activos del dominio. A diferencia de una vista, no crea significado semántico nuevo; sigue la estructura aprobada del modelo. Una consulta puede escribirse en cualquier lenguaje de consulta admitido (SQL, GraphQL, Cypher).

**Imposición estructural.** El catálogo de relaciones es quien impone. El compilador comprueba cada recorrido con las entradas aprobadas del catálogo y rechaza una consulta que nombra un camino no aprobado. La gobernanza está en la estructura, así que no hay una comprobación aparte en tiempo de ejecución.

**Sin aprobación.** La gobernanza ocurre antes, en las capas de relación y de visibilidad de columnas. Si un usuario puede ver las columnas y el camino de recorrido está aprobado, la consulta es un uso válido, sin más barreras.

**Diferencia con las vistas:**

- Vistas: intradominio, introducen nuevo significado semántico, curadas por el steward
- Consultas: recorren relaciones aprobadas, sin nueva semántica, sin control de aprobación

**Expresión del dominio según el lenguaje de consulta:**

Cada lenguaje admitido expresa el dominio como un espacio de nombres estructural nativo de ese lenguaje:

| Lenguaje | Expresión del dominio | Ejemplo |
| --- | --- | --- |
| GraphQL | Prefijo del nombre de tipo y campo | `type sales__Order { ... }`, `query { sales__orders { ... } }` |
| SQL | Nombre de esquema | `SELECT * FROM sales.orders` |
| Cypher | Etiqueta de nodo adicional (el dominio solo es necesario cuando el nombre de tipo es ambiguo) | `MATCH (o:Sales:Order)` |

El compilador deduce la pertenencia al dominio a partir de estas posiciones estructurales, así que no hace falta ninguna anotación ni pista.

### Relaciones {: #relationships }

Una relación es un camino de recorrido aprobado entre dos activos. Las fronteras de dominio no cambian lo que es una relación; solo deciden quién la aprueba.

**Aprobación:**

- Una solicitud de relación la deciden los dominios que toca: el dominio de su tabla de origen y el dominio de su tabla de destino
- Una aprobación solo cuenta si viene de un usuario cuyo derecho a crear relaciones alcanza uno de esos dominios; cualquier usuario así puede rechazarla
- La solicitud se ejecuta cuando dos usuarios distintos, ninguno de ellos el solicitante, la han aprobado y cada dominio implicado tiene un aprobador. Una relación entre dos dominios necesita un sí de cada lado, y una relación dentro de un dominio necesita dos aprobadores de ese dominio.
- Aprobar una relación construye el grafo de dependencias de cada steward, de modo que los stewards se enteran de los cambios de esquema antes de que se apliquen

Las relaciones se crean cuando alguien las necesita, nunca por si acaso. El primer equipo con la necesidad de negocio hace el trabajo y los equipos posteriores lo heredan.

**Consecuencia para la optimización.** Una declaración de relación es un artefacto de gobernanza y también una descripción estructural de la forma de un join. Las dos tablas, las dos columnas y el tipo de join que definen una relación son justo lo que el optimizador de consultas necesita para prematerializar ese join. Las relaciones entre orígenes obtienen tablas de join prematerializadas automáticamente, y las de un mismo origen pueden activarlo con `materialize: true`. Los stewards que piensan y aprueban relaciones válidas obtienen consultas más rápidas como resultado directo, porque el trabajo de gobernanza y el de optimización son el mismo acto.

### Concesiones de acceso a campos {: #field-access-grants }

Una concesión de acceso a campos es un permiso de un dominio a otro. El dominio A puede usar campos concretos del dominio B en sus vistas.

**Ciclo de vida de la concesión:**

- Se origina cuando la creación de una vista identifica campos externos necesarios
- Se aprueba una vez, por el steward del dominio destino
- Pertenece al dominio solicitante, no a la vista que la originó
- Cualquier vista posterior del dominio solicitante puede usar los campos concedidos sin más intervención entre dominios
- Los campos adicionales no concedidos requieren una nueva solicitud

**Aviso tras el uso.** Cuando se crea una vista con campos concedidos, al steward de origen se le avisa, sin pedirle que apruebe. El aviso indica el nombre de la vista, su propósito de negocio declarado, los campos usados y el steward que la aprobó. Eso da al steward de origen:

- **Visibilidad.** Pueden ver cómo se están usando sus datos.
- **Supervisión.** Tienen base para plantear una inquietud si el uso parece inapropiado.
- **Recurso.** Pueden revocar la concesión, lo que invalida las vistas dependientes.

La contrapartida es que el dominio de origen aprueba el acceso a campos sin conocer cada uso futuro. La aprobación por vista es correcta en teoría e inviable en la práctica.

### Flujo de trabajo de creación de consultas {: #query-creation-workflow }

Tres etapas, en orden.

**Etapa 1: Modelado exploratorio** (descubrimiento SQL, desde la página de Relaciones)

- El analista abre la herramienta de modelado exploratorio desde la página de Relaciones para probar rutas de unión en SQL sin procesar
- El SQL se ejecuta contra los datos accesibles, sujeto a la RLS y al enmascaramiento de columnas existentes
- Las cláusulas JOIN del SQL se analizan y se presentan como propuestas de Relación candidatas
- Los candidatos sugeridos por máquina (inferencia de claves foráneas, inferencia semántica) se muestran junto al SQL del analista en la misma vista
- El analista selecciona candidatos para promoverlos a una solicitud formal de Relación

**Etapa 2: Aprobación de la relación** (consecuente, porque es estructural y permanente)

- La deciden los dominios que la relación toca, como se describe en [Relaciones](#relationships)
- Quien revisa juzga si es un camino de recorrido legítimo y si el join es semánticamente válido
- Deben aprobarla dos usuarios distintos, ninguno de ellos el solicitante, y cada dominio implicado debe tener un aprobador; después la relación pasa a ser una entrada permanente del catálogo

**Etapa 3: Creación de la consulta**

- El analista construye la consulta (Query) en cualquier lenguaje admitido (SQL, GraphQL, Cypher), recorriendo rutas de relación aprobadas
- Solo son recorribles las relaciones aprobadas del catálogo; el compilador lo aplica de forma estructural
- No se requiere aprobación: la visibilidad de columnas y la aprobación de relaciones son los únicos controles

### HITL como control principal {: #hitl-as-the-primary-control }

Las reglas técnicas se ocupan de lo objetivo: el seguimiento de la procedencia de los campos, la imposición de las fronteras de dominio y la validación del compilador. El juicio que depende del contexto queda en manos del steward. Límites como la profundidad de composición de vistas, un propósito declarado para cada consulta y las decisiones de aprobación de relaciones son asuntos HITL, que el compilador no impone.

**Neutralidad del dominio de origen.** El steward del dominio de origen aprueba la relación una vez y la concesión de campos una vez. Después de eso, los dominios descendentes operan dentro de esos límites concedidos:

- **Alta consideración** en la decisión de cruce de límites
- **Conocimiento ligero** a partir de entonces, mediante notificaciones e historial de consultas

---

## 2. Descubribilidad {: #2-discoverability }

### Niveles de descubrimiento {: #discovery-tiers }

El descubrimiento está estructurado en cinco niveles de gobierno creciente. Cada nivel es un prerrequisito para el siguiente.

| Nivel | Descripción | Estado de gobierno |
| --- | --- | --- |
| 1: Esquema de origen registrado | Toda tabla, columna y tipo de un origen registrado. Visibilidad a nivel de administrador. | Ninguno; inventario sin procesar |
| 2: Tablas no reclamadas | Tablas introspeccionadas de orígenes registrados sin propietario de dominio. Visibles para stewards con acceso al origen. | Disponible pero sin gobernar |
| 3: Activos de dominio | Tablas reclamadas y vistas definidas por el steward. Totalmente gobernadas, con propietario, visibles en el catálogo. | Totalmente gobernado |
| 4: Relaciones | Rutas de recorrido aprobadas entre activos de Nivel 3. Prerrequisito para la creación de vistas entre dominios. | Aprobado por ambos stewards |
| 5: Concesiones de campos | Permisos de acceso a campos de dominio a dominio. El acceso gobernado más específico y deliberado. | Aprobado por el steward de origen |

Una tabla sin reclamar señala un hueco. Si los datos que necesita solo existen en el nivel 2, un steward debe reclamarlos antes de que la gobernanza pueda avanzar. Cuando ningún nivel tiene candidatos, escale a un administrador.

### Restricciones de clave foránea {: #fk-constraints }

Las restricciones FK pertenecen a un solo origen, así que no pueden abarcar varios. Los caminos de join entre orígenes salen por completo de relaciones aprobadas del catálogo (nivel 4), que son una prueba más sólida porque las han validado ambos stewards.

Dentro de un origen:

- Las restricciones de clave foránea se presentan automáticamente como relaciones candidatas al registrar el origen
- Representan una intención de modelado explícita, no aplicada en la mayoría de los sistemas SQL analíticos, pero declarada deliberadamente
- Aun así, se requiere validación del steward antes de que un candidato se convierta en una relación aprobada

### Jerarquía de confianza de relaciones {: #relationship-confidence-hierarchy }

| Evidencia | Confianza |
| --- | --- |
| Relación de catálogo aprobada (entre orígenes, validada por ambos stewards) | Máxima |
| Restricción de clave foránea intra-origen (intención de modelado explícita, no aplicada pero deliberada) | Alta |
| Inferencia semántica intra-origen (similitud de nombre/tipo de columna dentro de un esquema consistente) | Media |
| Inferencia semántica entre orígenes (las convenciones de nomenclatura divergen entre sistemas; alto riesgo de falsos positivos) | Baja |

Las sugerencias corroboradas por múltiples tipos de evidencia acumulan confianza.

### Sondeo y correlación de datos {: #data-probing-and-correlation }

Para los candidatos inferidos semánticamente, el sondeo de datos ofrece un paso de validación:

- **Superposición de valores.** Proporción de valores de la columna de origen que aparecen en la columna de destino.
- **Cardinalidad.** Si la distribución coincide con el tipo de relación esperado.
- **Tasa de nulos.** Proporción de la columna de origen que es nula, lo que indica opcionalidad.

Una correlación alta aumenta la confianza, y una baja suprime o rebaja al candidato. El sondeo corrobora; no demuestra. Los rangos de enteros pueden solaparse por casualidad y la integridad referencial parcial es habitual en sistemas analíticos, así que queda mucho margen de error. El juicio semántico del steward es la única comprobación final fiable.

### Descubrimiento asistido por LLM {: #llm-assisted-discovery }

El LLM opera en los cinco niveles simultáneamente, sugiriendo relaciones, reclamos candidatos y rutas de recorrido clasificadas por confianza.

**Lo que presenta el LLM:**

- Relaciones candidatas clasificadas por confianza
- Tablas no reclamadas que podrían satisfacer una necesidad de datos, con una indicación para iniciar el reclamo
- Ausencia de cualquier candidato: señal para escalar al administrador

**Diseño de vistas a partir de una descripción de negocio:**

El analista proporciona una descripción en lenguaje natural y restricciones opcionales. El LLM produce una estructura de vista sugerida.

*Entrada:*

- Descripción de negocio: entidades, métricas, relaciones, intención
- Restricciones opcionales: filtros, ventanas de tiempo, agregaciones, campos excluidos, restricciones de sensibilidad

*Ejemplo:*
> "Volúmenes de operaciones diarios por contraparte de los últimos 30 días, solo contrapartes activas, mostrando la razón social de la contraparte y la calificación crediticia. Sin PII."

*Proceso del LLM:*

1. Analizar la descripción para identificar entidades, métricas, dimensiones, filtros y exclusiones.
2. Buscar en todos los niveles del catálogo los activos coincidentes.
3. Sugerir activos de dominio, relaciones, campos y una estructura de agregación.
4. Puntuar la confianza por componente, según la evidencia de nivel.
5. Enumerar en orden los reclamos, las relaciones y las concesiones de campos requeridos.
6. Señalar los vacíos, es decir, las entidades o campos sin candidato en ningún nivel, para escalamiento al administrador.

*Salida:*

- Borrador de consulta para revisión y ajuste del analista
- Puntuaciones de confianza por componente
- Lista ordenada de prerrequisitos
- Lista de vacíos

La descripción de negocio se convierte en el propósito de negocio declarado de la vista una vez que esta se crea formalmente.

**Descubrimiento de relaciones basado en SQL (herramienta de Modelado):**

Se abre como ventana modal desde la página de relaciones. Su propósito es construir el modelo semántico, al encontrar caminos de join estructurales antes de formalizarlos como relaciones gobernadas.

1. El analista escribe SQL libre contra las tablas accesibles (con RLS y enmascaramiento aún aplicados)
2. Se analiza el AST del SQL: cada condición JOIN se convierte en una propuesta de Relación candidata
3. La lista de candidatos se muestra junto con los candidatos sugeridos por máquina (inferencia de claves foráneas, inferencia semántica) para una revisión unificada
4. El analista promueve los candidatos seleccionados a solicitudes formales de Relación
5. Las relaciones aprobadas se agregan al catálogo y se vuelven recorribles en las consultas

Mientras define la estructura, la herramienta de modelado puede mostrar todas las tablas registradas, incluso aquellas cuyos datos el analista no puede ver. La visibilidad del esquema es otra cuestión; lo que rige el acceso a los datos en sí es la aprobación del steward.

---

## 3. Uso {: #3-usage }

### Registro de auditoría de consultas {: #query-audit-trail }

Toda consulta que toca un activo de dominio se registra en un `query_audit_log` de solo adición. Cada entrada captura:

- `tenant_id`, `user_id` y `role_id`: el contexto de identidad
- Un hash SHA-256 de la consulta: el texto textual de la consulta nunca se almacena
- `table_ids`: los activos de dominio que la consulta tocó
- `source`, `status_code`, `duration_ms`
- `logged_at`: la marca de tiempo

El registro es de solo adición (DELETE y UPDATE están bloqueados a nivel de base de datos) e indexado por `(tenant_id, logged_at)` y `(user_id, logged_at)`.

El informe de historial de consultas del steward es una vista agregada sobre este registro, que puede filtrar por activo, rol y ventana de tiempo. Eso convierte el catálogo en un instrumento de gobernanza vivo. Los stewards ven cómo se usan sus activos mientras ocurre, en lugar de enterarse después.

**Dos mecanismos de visibilidad:**

- **Push.** Notificaciones posteriores al uso para actos estructurales (se creó una nueva vista usando sus campos)
- **Pull.** Historial de consultas para patrones de uso en tiempo de ejecución
