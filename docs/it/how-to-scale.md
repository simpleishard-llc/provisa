# Come scalare Provisa {: #how-to-scale-provisa }

La configurazione di Provisa è un'unica dichiarazione del patrimonio di dati dell'azienda, e tutte le istanze di Provisa si coordinano a partire da essa. Ogni processo legge lo stesso modello dallo stesso control plane.

Per cambiare il modello in produzione, [fate il deploy della modifica e riavviate](environments.md#changing-a-production-model) ogni nodo, coordinatori compresi. Una modifica fatta mentre i nodi sono in esecuzione [raggiunge ciascuno di essi entro l'intervallo di propagazione](environments.md#changing-the-model-of-a-running-server).

---

## Modalità di processo {: #process-modes }

Ogni processo Provisa parte in una di tre modalità, scelta all'avvio e fissa per tutta la vita del processo.

### `every` (predefinita) {: #every-the-default }

Un processo in modalità `every` serve le richieste di dati, esegue il lavoro in background e serve l'interfaccia di amministrazione. Un deployment a nodo singolo esegue un processo `every`.

```bash
provisa run
# same as:
provisa run --mode every
```

### `query` {: #query }

Un processo `query` serve le richieste di dati e l'interfaccia di amministrazione. Non esegue lavoro in background.

```bash
provisa run --mode query
```

### `coordinator` {: #coordinator }

Un processo `coordinator` esegue il lavoro in background e serve l'interfaccia di amministrazione. Le richieste di dati che arrivano su `/data` o tramite Arrow Flight vengono rifiutate con HTTP 503 prima di raggiungere una route; il rifiuto nomina il trasporto e dice al chiamante di usare un nodo `query` o `every`.

```bash
provisa run --mode coordinator
```

---

## Topologia scalata {: #scaled-topology }

Iniziate con un processo `every`. Quando il carico di query cresce, separate i ruoli.

```
  clients ───► load balancer ─────► query node
                               ├──► query node
                               └──► query node (or direct)

  background work ────────────────► coordinator node
```

**Nodo coordinatore.** Il coordinatore esegue l'interfaccia di amministrazione, lo scheduler e tutto il lavoro in background. Scalatelo prima verticalmente. Con più CPU e memoria può reggere più job in background contemporanei prima che abbia senso aggiungere un secondo nodo.

Il lavoro in background viene preso in carico job per job. Le costruzioni di repliche usano advisory lock di sessione sul control plane, limitati a una costruzione per replica per regione, con limiti di slot per motore e per host. Gli aggiornamenti delle viste prendono un lease per vista tramite un UPDATE condizionale atomico. Poiché nessuno dei due meccanismi richiede un leader globale, altri nodi coordinatori prendono in carico job diversi in parallelo senza configurazione aggiuntiva. Quando il carico in background supera un coordinatore, aggiungetene altri.

**Nodi query.** I nodi query sono limitati dalla CPU. Ogni nodo applica la governance a una richiesta e la instrada, la compila e codifica le righe del risultato in batch mentre il motore le trasmette. Per i set di risultati grandi, la codifica sposta il costo sulla rete. La memoria per richiesta resta limitata perché i risultati vengono sempre trasmessi in streaming. Scalate i nodi query per numero.

**Redis.** Tutti i nodi di una regione condividono un solo Redis. Ogni elenco GraphQL inviato via HTTP vi passa nel tragitto verso il client, e le risposte in cache vi restano fino alla fine del loro TTL. Dimensionate la sua memoria per le risposte più grandi che volete mettere in cache e per quelle inviate nello stesso momento. Scalatelo verticalmente, passando a un nodo più grande. Il calcolo è in [Dimensionare Redis per risposte GraphQL grandi](configuration.md#size-redis-for-large-graphql-answers).

---

## Un processo worker occupato {: #a-busy-worker-process }

Un nodo può eseguire più processi worker sulle stesse porte. Un supervisore chiede a ciascuno, circa due volte al secondo, se risponde. Termina e sostituisce un worker che non risponde in tempo, e tutte le connessioni di quel worker vanno perse.

Gli avvii di Provisa attendono 120 secondi: il container di `docker-compose.app.yml` e `start-ui-install.sh` con `PROVISA_WORKERS` impostato. Il valore predefinito di uvicorn, 5 secondi, è troppo breve, perché un worker non può rispondere mentre un singolo passo lungo trattiene l'interprete Python. Con una proiezione di grafo di 3.000.000 di relazioni in memoria, una garbage collection ha richiesto 5,2 secondi.

Se avvii uvicorn con `--workers` per conto tuo, assegnagli lo stesso limite:

```bash
uvicorn main:app --workers 8 --timeout-worker-healthcheck 120
```

Un worker bloccato viene comunque sostituito, dopo 120 secondi. Fino ad allora i suoi client attendono e il supervisore non controlla nessun altro worker.

---

## Connessioni a un'origine {: #connections-to-a-source }

Ogni processo worker mantiene un proprio connection pool per ogni origine. Un pool apre al massimo `pool_max` connessioni, 10 per impostazione predefinita. Quando sono tutte occupate, la richiesta successiva attende che se ne liberi una.

Un'origine può quindi ricevere fino a processi worker × `pool_max` connessioni, contate su tutti i nodi che servono richieste di dati. PostgreSQL ne accetta 100 per impostazione predefinita e ne riserva 3 ai superuser. Con la dimensione di pool predefinita, nove processi worker (90 connessioni) rientrano in quel limite e dieci no.

Quel conteggio riguarda una sola origine. Due origini sullo stesso server di database hanno ciascuna i propri pool, e le connessioni del motore di federazione stesso e quelle di ogni altro client del server contano per lo stesso limite.

Con più worker di così, fate una di queste cose:

- **Abbassate `pool_max` sull'origine.** Dividete le connessioni che potete dare a Provisa per il numero di processi worker. Con 16 worker e 80 connessioni disponibili, impostate `pool_max: 5`. Più worker con pool più piccoli possono tenere occupato il database quanto meno worker con pool più grandi.
- **Aumentate `max_connections` sul server PostgreSQL.** Richiede un riavvio del server, e ogni connessione vi occupa memoria.
- **Mettete PgBouncer davanti all'origine.** Impostate `use_pgbouncer: true` e `pgbouncer_port`. I pool di Provisa si connettono allora a PgBouncer, che divide tra loro un numero minore di connessioni al server.

```yaml
sources:
  - id: sales-pg
    type: postgresql
    host: postgres
    port: 5432
    pool_max: 5   # 16 workers x 5 = 80 connections
```

La dimensione che impostate su un'origine resta come l'avete impostata.

---

## Indirizzamento dei client {: #client-addressing }

La configurazione più semplice mette i nodi query dietro un load balancer a un solo indirizzo. Tutti i client lo usano.

Un nodo o un pool con un proprio indirizzo funziona accanto al pool condiviso. Dategli un nome DNS e puntate direttamente lì client specifici. Sono possibili anche più pool, ciascuno con il proprio indirizzo. Aggiungere pool dà più capacità e più flessibilità di indirizzamento. La separazione dei carichi di lavoro spetta alle regioni, descritte di seguito.

Il coordinatore risponde in HTTP al proprio indirizzo. Puntate lì il traffico dell'interfaccia di amministrazione per tenerlo fuori dal pool di query.

---

## Separazione dei carichi di lavoro: regioni {: #workload-separation-regions }

Una regione è un'istanza di Provisa con un motore dedicato e un proprio indirizzo, che condivide lo stesso modello e lo stesso control plane di ogni altra regione.

Dichiarate una regione `provisioning` per isolare le costruzioni di repliche e gli aggiornamenti delle viste. Datele un motore grande e un proprio indirizzo. Il lavoro di provisioning gira come lavoro in background dei coordinatori in quella regione; gli altri nodi di quella regione prendono in carico costruzioni e aggiornamenti in modo indipendente.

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

La configurazione dell'organizzazione seleziona le sue regioni e assegna a ciascuna una configurazione degli store: motore, archiviazione delle repliche, cache, store di stato e registro delle richieste. Una tabella può essere fissata a una regione; una tabella non fissata ad alcuna può essere replicata in ogni regione.

Dal lato dell'utente, `provisioning.provisa.example.com` è solo un indirizzo. Il deployment gli dà il nome che si adatta al linguaggio del team; potrebbe essere `refresh.internal` o `etl.provisa.example.com`.

Per l'isolamento all'interno del motore quando il motore è Trino, si applicano i resource group di Trino per organizzazione. Vedere [Deployment](deployment.md#kubernetes-helm) per la configurazione.

---

## Riepilogo del dimensionamento {: #sizing-summary }

| Tipo di nodo | Scalare per | Dimensionare per |
|---|---|---|
| Nodo query | Numero | CPU (rete per i risultati grandi) |
| Motore di federazione | — | Memoria |
| Database di origine | `pool_max` per origine | Processi worker × `pool_max`, sotto il limite di connessioni del server |
| Redis | Un nodo più grande | Memoria (risposte GraphQL in cache più quelle in corso di invio) |
| Nodo coordinatore | Numero (job presi in carico uno per uno) | Volume dei job in background |
