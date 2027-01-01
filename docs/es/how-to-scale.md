# Cómo escalar Provisa {: #how-to-scale-provisa }

La configuración de Provisa es una única declaración del patrimonio de datos de la empresa, y todas las instancias de Provisa se coordinan a partir de ella. Cada proceso lee el mismo modelo del mismo plano de control.

Para cambiar el modelo en producción, [despliegue el cambio y reinicie](environments.md#changing-a-production-model) todos los nodos, incluidos los coordinadores. Un cambio hecho mientras los nodos se ejecutan [llega a cada uno de ellos dentro del intervalo de propagación](environments.md#changing-the-model-of-a-running-server).

---

## Modos de proceso {: #process-modes }

Cada proceso de Provisa arranca en uno de tres modos, que se fija al lanzarlo y no cambia durante la vida del proceso.

### `every` (el predeterminado) {: #every-the-default }

Un proceso en modo `every` atiende solicitudes de datos, ejecuta el trabajo en segundo plano y sirve la interfaz de administración. Un despliegue de un solo nodo ejecuta un proceso `every`.

```bash
provisa run
# same as:
provisa run --mode every
```

### `query` {: #query }

Un proceso `query` atiende solicitudes de datos y sirve la interfaz de administración. No ejecuta trabajo en segundo plano.

```bash
provisa run --mode query
```

### `coordinator` {: #coordinator }

Un proceso `coordinator` ejecuta el trabajo en segundo plano y sirve la interfaz de administración. Las solicitudes de datos que llegan a `/data` o por Arrow Flight se rechazan con HTTP 503 antes de alcanzar una ruta; el rechazo nombra el transporte e indica a quien llama que use un nodo `query` o `every`.

```bash
provisa run --mode coordinator
```

---

## Topología escalada {: #scaled-topology }

Empiece con un proceso `every`. Cuando crezca la carga de consultas, separe los roles.

```
  clients ───► load balancer ─────► query node
                               ├──► query node
                               └──► query node (or direct)

  background work ────────────────► coordinator node
```

**Nodo coordinador.** El coordinador ejecuta la interfaz de administración, el planificador y todo el trabajo en segundo plano. Escálelo primero verticalmente. Con más CPU y memoria puede llevar más trabajos en segundo plano simultáneos antes de que tenga sentido añadir un segundo nodo.

El trabajo en segundo plano se reclama trabajo a trabajo. Las construcciones de réplicas usan bloqueos consultivos de sesión en el plano de control, limitados a una construcción por réplica y región, con límites de ranuras por motor y por host. Las actualizaciones de vistas toman una concesión temporal por vista mediante un UPDATE condicional atómico. Como ninguno de los dos mecanismos necesita un líder global, los nodos coordinadores adicionales reclaman trabajos distintos en paralelo sin configuración extra. Cuando la carga en segundo plano supere a un coordinador, añada más.

**Nodos de consulta.** Los nodos de consulta están limitados por la CPU. Cada nodo aplica la gobernanza a una solicitud y la enruta, la compila y codifica las filas del resultado por lotes a medida que el motor las transmite. En conjuntos de resultados grandes, la codificación traslada el coste a la red. La memoria por solicitud se mantiene acotada porque los resultados siempre se transmiten en flujo. Escale los nodos de consulta por número.

**Redis.** Todos los nodos de una región comparten un Redis. Cada lista GraphQL enviada por HTTP pasa por él de camino al cliente, y las respuestas en caché permanecen en él hasta que termina su TTL. Dimensione su memoria para las respuestas más grandes que quiera almacenar en caché y las que se envían al mismo tiempo. Escálelo verticalmente, pasando a un nodo más grande. El cálculo está en [Dimensionar Redis para respuestas GraphQL grandes](configuration.md#size-redis-for-large-graphql-answers).

---

## Un proceso worker ocupado {: #a-busy-worker-process }

Un nodo puede ejecutar varios procesos worker en los mismos puertos. Un supervisor pregunta a cada uno, unas dos veces por segundo, si responde. Termina y reemplaza al worker que no responde a tiempo, y se pierden todas las conexiones que ese worker mantenía.

Los arranques propios de Provisa esperan 120 segundos: el contenedor de `docker-compose.app.yml` y `start-ui-install.sh` con `PROVISA_WORKERS` definido. El valor predeterminado de uvicorn, 5 segundos, es demasiado corto, porque un worker no puede responder mientras un solo paso largo retiene el intérprete de Python. Con una proyección de grafo de 3.000.000 de relaciones en memoria, una recolección de basura tardó 5,2 segundos.

Si inicia uvicorn con `--workers` por su cuenta, indíquele el mismo límite:

```bash
uvicorn main:app --workers 8 --timeout-worker-healthcheck 120
```

Un worker bloqueado se sigue reemplazando, al cabo de 120 segundos. Hasta entonces sus clientes esperan y el supervisor no comprueba ningún otro worker.

---

## Conexiones a un origen {: #connections-to-a-source }

Cada proceso worker mantiene su propio pool de conexiones para cada origen. Un pool abre como máximo `pool_max` conexiones, 10 de forma predeterminada. Cuando todas están ocupadas, la siguiente solicitud espera a que quede una libre.

Así, un origen puede recibir hasta procesos worker × `pool_max` conexiones, contando todos los nodos que atienden solicitudes de datos. PostgreSQL acepta 100 de forma predeterminada y reserva 3 de ellas para superusuarios. Con el tamaño de pool predeterminado, nueve procesos worker (90 conexiones) caben en ese límite y diez no.

Esa cuenta es la de un solo origen. Dos orígenes en el mismo servidor de base de datos tienen cada uno sus propios pools, y las conexiones del propio motor de federación y las de cualquier otro cliente del servidor cuentan para el mismo límite.

Con más workers que esos, haga una de estas cosas:

- **Reduzca `pool_max` en el origen.** Divida las conexiones que puede dar a Provisa entre el número de procesos worker. Con 16 workers y 80 conexiones disponibles, ponga `pool_max: 5`. Más workers con pools más pequeños pueden mantener la base de datos tan ocupada como menos workers con pools más grandes.
- **Aumente `max_connections` en el servidor PostgreSQL.** Requiere reiniciar el servidor, y cada conexión usa memoria allí.
- **Ponga PgBouncer delante del origen.** Ponga `use_pgbouncer: true` y `pgbouncer_port`. Los pools de Provisa se conectan entonces a PgBouncer, que reparte entre ellos un número menor de conexiones al servidor.

```yaml
sources:
  - id: sales-pg
    type: postgresql
    host: postgres
    port: 5432
    pool_max: 5   # 16 workers x 5 = 80 connections
```

El tamaño que fije en un origen se mantiene tal como lo fijó.

---

## Direcciones para los clientes {: #client-addressing }

La configuración más sencilla pone los nodos de consulta detrás de un balanceador de carga en una sola dirección. Todos los clientes la usan.

Un nodo o un pool con dirección propia funciona junto al pool compartido. Dele un nombre DNS y dirija a él clientes concretos. También puede haber varios pools, cada uno con su dirección. Añadir pools da más capacidad y más flexibilidad de direccionamiento. La separación de cargas de trabajo corresponde a las regiones, descritas a continuación.

El coordinador responde por HTTP en su propia dirección. Dirija allí el tráfico de la interfaz de administración para mantenerlo fuera del pool de consultas.

---

## Separación de cargas de trabajo: regiones {: #workload-separation-regions }

Una región es una instancia de Provisa con un motor dedicado y su propia dirección, que comparte el mismo modelo y plano de control que las demás regiones.

Declare una región `provisioning` para aislar las construcciones de réplicas y las actualizaciones de vistas. Dele un motor grande y su propia dirección. El trabajo de aprovisionamiento se ejecuta como trabajo en segundo plano de los coordinadores en esa región; los demás nodos de esa región reclaman construcciones y actualizaciones de forma independiente.

```yaml
platform:
  regions:
    - id: main
      address: provisa.example.com
    - id: provisioning
      address: provisioning.provisa.example.com
```

```bash
# main region: query nodes for user-facing requests
provisa run --mode query --region main

# provisioning region: coordinator nodes for replica builds and view refreshes
provisa run --mode coordinator --region provisioning
```

La configuración de la organización selecciona sus regiones y asigna a cada una una configuración de almacenes: motor, almacenamiento de réplicas, caché, almacén de estado y registro de solicitudes. Una tabla puede fijarse a una región; una tabla sin región fijada puede replicarse en todas.

Para el usuario, `provisioning.provisa.example.com` es solo una dirección. El despliegue le da el nombre que encaje con el lenguaje del equipo; podría ser `refresh.internal` o `etl.provisa.example.com`.

Para el aislamiento dentro del motor cuando el motor es Trino, se aplican los grupos de recursos de Trino por organización. Consulte la configuración en [Despliegue](deployment.md#kubernetes-helm).

---

## Resumen de dimensionamiento {: #sizing-summary }

| Tipo de nodo | Escalar por | Dimensionar por |
|---|---|---|
| Nodo de consulta | Número | CPU (red para resultados grandes) |
| Motor de federación | — | Memoria |
| Base de datos de origen | `pool_max` por origen | Procesos worker × `pool_max`, por debajo del límite de conexiones del servidor |
| Redis | Un nodo más grande | Memoria (respuestas GraphQL en caché más las que se están enviando) |
| Nodo coordinador | Número (los trabajos se reclaman uno a uno) | Volumen de trabajos en segundo plano |
