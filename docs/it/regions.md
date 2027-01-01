# Regioni {: #regions }

Una regione è una definizione logica e un cluster ad essa legato. Il cluster ha il proprio motore e i propri store; la definizione dice a che cosa serve la regione.

Sorgenti, tabelle, relazioni, ruoli, regole di riga e di colonna, viste e impostazioni di freschezza si dichiarano una volta e sono uguali in ogni regione. Motore e store sono per regione.

L'assegnazione a una regione lega una tabella a un cluster specifico. La sua replica viene costruita e aggiornata lì, e le letture dalle altre regioni passano da quella replica. Le regole di riga e di colonna che scrivete decidono che cosa possono vedere i lettori delle altre regioni.

## Una regione è un motore con i suoi store in un luogo {: #a-region-is-an-engine-and-its-stores-in-a-place }

Ogni regione conserva i suoi dati in sei ruoli di store.

| Store | Cosa contiene |
| --- | --- |
| `engine` | Il motore di federazione che esegue le istruzioni in questa regione |
| `replicas` | Le repliche delle tabelle assegnate qui e delle tabelle senza regione che questa regione copia |
| `views` | Le copie delle viste materializzate di questa regione |
| `cache` | Le risposte in cache |
| `state` | Lo stato di build e di aggiornamento |
| `record` | Il registro di ogni richiesta servita qui |

Una modifica al modello raggiunge ogni regione con lo stesso stamp. Ogni regione poi vi converge per conto suo, secondo il proprio calendario.

## Dichiarare e assegnare le regioni {: #declaring-and-assigning-regions }

**Le regioni di piattaforma** sono dichiarate nella pagina Platform dall'amministratore di piattaforma. Ogni regione ha un `id`, una `description`, uno o più `purposes` e un elenco facoltativo di `data_addresses` per il selettore dei nodi dati della UI (trattato più sotto). L'id è in minuscolo e lungo al massimo 40 caratteri. La descrizione e gli scopi compaiono ovunque la regione sia elencata, nella UI e nei messaggi di errore.

Cinque scopi descrivono perché esiste una regione:

| Scopo | Significato |
| --- | --- |
| `residency` | I dati devono restare in una particolare giurisdizione |
| `workload` | Separa una categoria di carico di lavoro dalle altre |
| `latency` | Collocata vicino agli utenti o alle sorgenti per un tempo di risposta più basso |
| `resilience` | Una sede di failover o di ripristino |
| `dedicated` | Infrastruttura riservata a una sola organizzazione, per la sua sovranità |

Usate questi valori per descrivere a che cosa serve ogni regione. La distinzione vive nelle regole di riga e di colonna che scrivete; le regioni `residency` e `workload` instradano e conservano in modo identico.

**Le regioni di organizzazione** sono concesse dall'amministratore di piattaforma, sempre nella pagina Platform. L'amministratore di piattaforma concede a un'organizzazione una o più regioni di piattaforma e imposta lo store per ogni ruolo in ogni regione concessa. Ogni nuova organizzazione riceve una concessione predefinita, quindi un'organizzazione self-serve parte con una regione funzionante senza alcuna configurazione manuale.

L'amministratore dell'organizzazione vede le sue regioni e i loro store in sola lettura in **Admin > Regions**. All'interno di quelle regioni concesse può stabilire dove sono assegnate le tabelle e le sorgenti, e può configurare le concessioni `data_residency` sui ruoli e la regione predefinita per gli oggetti appena registrati.

Un nodo si avvia in una regione con `provisa run --region <id>` e serve quella regione per ogni organizzazione che la usa. Con le regioni dichiarate, un nodo avviato senza `--region` si rifiuta di avviarsi e stampa gli id di regione disponibili.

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

Quando la configurazione viene caricata, viene rifiutata, nominando il problema, se le regioni non sono coerenti. Una regione deve nominare uno store dichiarato per ogni ruolo. I suoi `replicas` e `views` devono essere lo stesso store, e il suo store del motore deve nominare un `kind` di motore. Con più di una regione di piattaforma, un motore ClickHouse embedded viene rifiutato perché le altre regioni non possono raggiungerlo.

Più regioni possono condividere lo stesso database o object store. Ogni schema e ogni chiave che una regione conserva porta la regione, quindi gli store non collidono.

Un deployment che non dichiara regioni ha una regione implicita e non mostra le regioni da nessuna parte. Nella UI non compare alcun campo regione e non serve alcun flag `--region`. Una configurazione che nomina una regione viene rifiutata.

**In una sandbox demo** la pagina Platform è visibile e in sola lettura, con una nota che spiega che lì le regioni non possono essere cambiate. Apritela per vedere come sono definite le regioni prima delle query di residenza.

## Admin > Federation {: #admin-federation }

Quando un'organizzazione usa le regioni, **Admin > Federation** mostra una scheda per regione. Ogni scheda è il modulo di configurazione del motore per lo store del motore di quella regione. Senza regioni la pagina non ha schede e modifica l'unico motore come prima.

## Dove l'UI di amministrazione di un coordinator invia le richieste dati {: #where-a-coordinators-admin-ui-sends-data-requests }

Un nodo avviato con `provisa run --mode coordinator` serve l'UI di amministrazione ma non le richieste dati. Una UI che serve invia quindi ogni richiesta dati (tutto ciò che sta sotto `/data`) a un nodo dati che scegliete, con il vostro accesso portato insieme. Sceglietelo sotto **Data node** nella barra di navigazione. Il menu elenca gli indirizzi che il coordinator offre per la regione dell'organizzazione, e potete digitare invece un altro indirizzo `http` o `https`. La vostra scelta viene conservata in questo browser per l'organizzazione. Una UI servita da un nodo `every`, la modalità predefinita, invia le richieste dati al proprio indirizzo e non mostra alcun menu **Data node**.

Elencate gli indirizzi da offrire su ogni regione di piattaforma come `data_addresses`. Ognuno è un URL `http` o `https` assoluto senza query string, come un load balancer o l'indirizzo di un singolo nodo.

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

Una regione senza indirizzi dichiarati offre invece i suoi nodi `query` e `every` live registrati. Ogni nodo è elencato al suo `PROVISA_NODE_URL`; i nodi che non ne hanno uno non vengono offerti. In un deployment senza regioni dichiarate, il coordinator offre allo stesso modo i propri nodi.

Le richieste dati attraversano quindi da un indirizzo a un altro. Un nodo dati risponde al preflight cross-origin del browser prima di controllare l'accesso, e i suoi rifiuti restano leggibili tra origini diverse.

## Assegnazione a una regione: una tabella nomina la sua regione di casa {: #region-homing-a-table-names-its-home }

Una tabella può nominare una delle regioni della sua organizzazione come regione di casa. Solo la regione di casa costruisce e aggiorna la replica della tabella, e solo essa può tenerla hot. Da ogni altra regione, le letture vanno alla replica della regione di casa all'indirizzo dello store che il modello nomina. Le regole di riga e di colonna di chi legge entrano in quell'istruzione; il filtraggio avviene nella regione di casa, e attraversa il confine solo ciò che chi legge può vedere.

```yaml
tables:
  - source_id: eu-shop
    schema_name: public
    table_name: customers
    region: eu
```

Ne seguono alcune conseguenze:

- Nessun'altra regione legge la sorgente della tabella; leggono solo la replica della regione di casa. Le sorgenti replicate per proteggerle dal carico restano protette.
- Quando la replica non è stata costruita o la regione di casa non è raggiungibile, la richiesta viene rifiutata, nominando la regione di casa. Solo la replica della regione di casa può rispondere alla lettura.
- Una tabella assegnata con `replicate` Never viene letta live dalla sua sorgente da ogni regione, come qualsiasi tabella non replicata.
- Il conteggio hot di una tabella è solo il traffico della sua regione di casa.
- Anche una vista materializzata può nominare una regione. Viene allora costruita solo lì, e ogni altra regione legge quella copia allo stesso modo.

Per leggere la replica di un'altra regione, il motore della regione deve essere `duckdb`, `motherduck`, `pg`, `trino` o `trino-byo`. Lo store `replicas` della regione di casa deve essere un server PostgreSQL. La configurazione nomina entrambi quando non sono adatti.

Una sorgente può portare il nome di una regione. Quella regione precompila il modulo quando registrate una nuova tabella, e nient'altro. Cambiarla in seguito non sposta alcuna tabella esistente.

## Le tabelle senza regione vengono copiate dove vengono lette {: #unhomed-tables-are-copied-where-they-are-read }

Una tabella che non nomina alcuna regione può essere copiata in ogni regione. Quando la sua impostazione `replicate` richiede una copia, la regione a cui si è collegato chi legge ne costruisce una nel proprio store. Per le viste materializzate che non nominano alcuna regione, ogni regione costruisce la propria copia nel proprio storage delle viste.

Ogni regione costruisce le viste materializzate come l'amministratore dell'organizzazione che agisce in quella regione. Così la copia di ogni regione contiene solo ciò che un amministratore lì può vedere.

## Perché usare le regioni {: #why-use-regions }

### Prestazioni {: #performance }

Per le prestazioni, non dichiarate regole tra regioni. Il modello è lo stesso di una sola regione; l'assegnazione a una regione decide dove avviene il lavoro.

- **Latenza.** Chi legge si collega alla regione vicina; il suo motore e le copie locali rispondono in fretta.
- **Freschezza.** Una tabella assegnata dove cambia viene aggiornata lì, vicino alla sua sorgente.
- **Adeguatezza del motore.** Ogni regione esegue il proprio motore. Adattatelo al suo data center e al suo profilo hardware.
- **Scala.** Due regioni identiche in data center diversi, senza tabelle assegnate, servono ciascuna gli utenti più vicini e si dividono il carico.

**Esempio: due regioni identiche.** Dichiarate `east` in US-East-1 e `west` in US-West-2, entrambe con Trino su object storage. Ogni regione serve chi legge più vicino a lei. Costruisce le proprie copie e mette in cache le loro risposte. C'è un solo calendario di aggiornamento; entrambe le regioni iniziano ad aggiornare secondo quello, ma i loro motori potrebbero non finire nello stesso momento. In un dato momento non è garantito che le due siano nello stesso stato; chi legge e passa da una regione all'altra può vedere dati di freschezza diversa. Il failover tra regioni spetta al load balancer.

### Costi {: #cost }

Anche le regioni di costo non portano regole tra regioni. Tenete una regione on-premise per le tabelle e per chi legge lì ed eseguite un'altra regione nel cloud per il resto. Oppure eseguite un motore grande in una regione per il lavoro pesante occasionale e uno piccolo in un'altra per le letture di tutti i giorni; chi legge sceglie in base all'indirizzo dati a cui si collega. Assegnare una tabella grande a una regione evita di copiarla ovunque. Chi legge nelle altre regioni riceve solo le sue righe filtrate della replica di casa.

### Sovranità {: #sovereignty }

Le regioni di sovranità portano invece regole tra regioni. Una controllata assegna le sue tabelle alla propria regione, facendole elaborare e conservare sulla propria infrastruttura. Ciò che il resto del gruppo legge è controllato da normali regole di riga e di colonna scritte su attributi che dicono dove si trova chi legge, o il nodo che fa il lavoro.

`current_setting('provisa.region')` è la regione del nodo che risponde alla richiesta, quando la piattaforma dichiara regioni. Un filtro di riga scritto su di esso tiene le righe di una regione in quella regione.

L'attributo `region` di un membro gli fa detenere i ruoli derivati `region` e `region__<value>`. Una voce di maschera o di concessione può richiedere `analyst+region__eu`. Il lavoro in background di un nodo porta la sua regione allo stesso modo. Vedere [Ruoli: concessi, derivati e meta](security.md#roles-granted-derived-and-meta).

Per una tabella assegnata, i dati personali vengono conservati ed elaborati nella regione di casa, e chi legge altrove riceve solo ciò che le sue regole consentono, filtrato a casa. Per una vista senza regione, la copia di ogni regione contiene ciò che un amministratore di quella regione può vedere. Le copie possono differire. I dati consentiti in una giurisdizione possono non poter essere tenuti in un'altra; la copia della regione UE di una vista aggregata può legittimamente restituire cifre diverse da quella della regione US.

## Chi può assegnare una tabella {: #who-may-home-a-table }

Cambiare la regione di casa di qualsiasi oggetto registrato richiede il diritto `data_residency` oltre alla proprietà dell'oggetto tramite il suo dominio. La concessione elenca le regioni dell'organizzazione a cui si applica, e se copre anche "nessuna regione". Uno spostamento tra due regioni specifiche richiede una concessione che le copra entrambe, e un salvataggio fuori dalla concessione viene rifiutato nominando il valore non coperto.

Il diritto esiste solo quando la piattaforma dichiara regioni. La proprietà del dominio continua a decidere chi può modificare tutto il resto dell'oggetto. Una regione non conferisce alcun diritto proprio; un'organizzazione che vuole che le tabelle di una regione siano gestite dalle persone di quella regione dà loro domini propri.

Potete anche mettere una tabella o una vista in **bozza**. Una bozza è fuori servizio e non viene offerta a nessun lettore. Una tabella registrata dall'amministrazione parte come bozza. L'anteprima gira sulla regione di casa della tabella. Le tabelle senza regione vengono viste in anteprima ovunque si trovi il responsabile. La copia che quell'anteprima deposita resta in quella regione, pronta per il rilascio della tabella. Quando la regione di una tabella cambia, ogni copia che un'altra regione aveva costruito prima del cambiamento viene ritirata ed eliminata. La bozza dà a uno spostamento tra regioni uno stacco pulito. Il lato della prima regione la mette in bozza. Il titolare della seconda regione la rivendica impostando la propria regione, e nel frattempo la tabella non è servita da nessuna parte.

Vedere anche la [demo a due regioni](regions-demo.md).
