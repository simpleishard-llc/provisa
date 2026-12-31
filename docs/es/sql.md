# SQL

Provisa lee el SQL de PostgreSQL, sobre los nombres de su modelo. Esta página trata las herramientas para escribirlo en el navegador y las dos cláusulas que Provisa añade a PostgreSQL. La misma sentencia da la misma respuesta sea cual sea el motor que la ejecute, y se aplican los mismos derechos se escriba como se escriba.

## Escribir SQL en el navegador {: #writing-sql-in-the-browser }

La página SQL tiene un editor y un **Canvas**. El Canvas dibuja la misma sentencia como tablas y joins, así que un cambio en uno se ve en el otro. Arrastre tablas hasta él desde la barra lateral para empezar una consulta.

### Averiguar cómo se conectan las tablas {: #find-how-tables-connect }

No necesita conocer los joins de antemano. Haga clic con Mayús en dos o más tablas del Canvas y elija **How do these connect?** Provisa lista las formas más cortas de llegar de una a otra mediante relaciones aprobadas, y describe cada una en una frase:

> Cada fila de orders coincide con una fila de customers.

Señale una ruta para previsualizarla. **Add these tables** la pone en la consulta, junto con las tablas por las que pasa. Una tabla que no se une a nada más se marca como **Not connected**, y puede hacer la misma pregunta solo sobre ella.

Los joins que añade el Canvas conservan las filas sin coincidencia. Active **Keep only matches** para descartarlas, o establezca el tipo de un solo join haciendo clic en él.

### Preguntar a Polly donde está trabajando {: #ask-polly-where-you-are-working }

Seleccione parte de una sentencia y pulse Ctrl+' (⌘' en un Mac). Se abre un cuadro pequeño bajo la selección, donde Polly puede explicar el SQL, corregirlo, optimizarlo o hacer lo que escriba. El mismo cuadro se abre desde un mensaje de error y desde el encabezado de una columna de resultados.

Su sentencia se queda como está hasta que elija **Replace selection** o **Insert below**. Si editó el texto entretanto, no se escribe nada y el cuadro dice por qué. **Continue in Polly** traslada el intercambio al panel de Polly.

Mientras escribe, los editores SQL sugieren sus dominios, las tablas y columnas de estos, y las palabras clave, funciones y tipos que puede usar aquí. No se sugieren las sentencias que Provisa no ejecuta, como `COPY`, `GRANT` y `VACUUM`. La excepción es un comando que envía SQL nativo a un origen: su editor sugiere las palabras propias de PostgreSQL.

## PIVOT y UNPIVOT {: #pivot-and-unpivot }

PostgreSQL no tiene ninguna de las dos cláusulas. Provisa añade ambas, en la forma que usa el T-SQL de SQL Server, con comillas dobles alrededor de los nombres donde T-SQL lleva corchetes. Funcionan en el explorador de SQL, sobre pgwire y Flight SQL, y en la definición de una vista.

Cada una se apoya en un elemento de `FROM`: una tabla, una vista o una subconsulta.

### PIVOT: filas en columnas {: #pivot-rows-into-columns }

```sql
FROM source PIVOT (aggregate(value) FOR column IN ("email", "phone")) AS name
```

Tome una tabla con una fila por cada valor que tiene un cliente:

| hub_key | key_space | value |
| --- | --- | --- |
| 1 | email | `a@example.com` |
| 1 | phone | 555-0100 |
| 2 | email | `b@example.com` |

Esto da una fila por cada `hub_key`, con una columna por cada nombre enumerado:

```sql
SELECT *
FROM (SELECT hub_key, key_space, value FROM entities.customer__values) AS v
PIVOT (MAX(value) FOR key_space IN ("email", "phone")) AS g
```

| hub_key | email | phone |
| --- | --- | --- |
| 1 | `a@example.com` | 555-0100 |
| 2 | `b@example.com` | null |

- **Por qué agrupa.** Por todas las columnas del origen que la cláusula no nombra. Seleccione solo las que quiera en una subconsulta, como arriba.
- **Los nombres enumerados.** Cada uno es el valor que se busca y el nombre de la columna que se crea. Se convierte al tipo de la columna con la que se compara, así que `FOR year IN ("2024", "2025")` funciona con un entero. Para dar otro nombre a una columna, hágalo en la lista del `SELECT`.
- **Los valores tienen que enumerarse.** `FOR key_space IN (ANY)` y una subconsulta se rechazan, porque las columnas de una respuesta se conocen antes de que se ejecute.
- **Un solo agregado**, y el nombre después de `AS` es obligatorio.

### UNPIVOT: columnas en filas {: #unpivot-columns-into-rows }

```sql
FROM source UNPIVOT (value FOR column IN ("email", "phone")) AS name
```

Esto da una fila por cada columna enumerada de cada fila. `value` y `column` son los nombres de las dos columnas que se crean:

```sql
SELECT id, kind, value
FROM crm.people
UNPIVOT (value FOR kind IN ("email", "phone")) AS u
```

Una columna que es null no da fila. Las columnas enumeradas deben tener un tipo común. Cuando no lo tienen, conviértalas a uno en una subconsulta.

### Lo que representa cada una {: #what-each-stands-for }

Ambas son formas más cortas de escribir SQL que podría escribir a mano. Provisa las sustituye por él antes de que ninguna otra cosa lea la sentencia, y a ningún motor se le envía ninguna de las dos cláusulas. El primer ejemplo significa:

```sql
SELECT hub_key,
       MAX(CASE WHEN key_space = 'email' THEN value END) AS email,
       MAX(CASE WHEN key_space = 'phone' THEN value END) AS phone
FROM entities.customer__values
GROUP BY hub_key
```

Así que los derechos se aplican igual que a esa sentencia. Las reglas de filas y las máscaras se aplican primero al origen, y donde `value` está enmascarado para su rol, `email` y `phone` contienen valores enmascarados. Un PIVOT agrupa solo por columnas que su rol puede ver, y nombrar una que no puede ver se rechaza.

Una vista guardada con cualquiera de las cláusulas se almacena como el SQL que representa, y su definición se lee así cuando la vuelve a abrir. Un PIVOT directamente sobre una tabla agrupa por las columnas que la tabla tiene cuando se guarda la vista. Para agrupar por una añadida después, guarde la vista otra vez.

Una cláusula que Provisa no puede sustituir se rechaza con el motivo, y nunca se deja fuera de la sentencia. Tres motivos habituales:

| El mensaje dice | Haga esto |
| --- | --- |
| The columns of the source are not known here | Nómbrelas en una subconsulta: `FROM (SELECT a, b FROM ...) AS source PIVOT (...)` |
| Its result would have two columns of one name | Deje la otra columna fuera de la subconsulta, o dele allí otro nombre |
| It stands on a join | Ponga el join en una subconsulta que nombre sus columnas |

## Asteriscos que PostgreSQL no tiene {: #stars-postgresql-doesnt-have }

Algunos motores aceptan un asterisco que representa columnas elegidas por un patrón, o un asterisco en sitios donde PostgreSQL no lo tiene. Provisa los rechaza en todos los motores, en una consulta y al guardar una vista:

- `COLUMNS(...)`
- un asterisco con un patrón, como en `* LIKE 'a%'`, o con `ILIKE`, `SIMILAR TO` o `GLOB`
- `ORDER BY *`, `(*)`, `ROW(*)` y `* AS name`

El mensaje nombra la forma y le pide que nombre las columnas. Los asteriscos propios de PostgreSQL funcionan como siempre, entre ellos `t.*`, `count(*)` y `ROW(t.*)`.
