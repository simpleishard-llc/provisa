# Risoluzione delle entità e dati anagrafici {: #entity-resolution-and-master-data }

Salesforce chiama un'azienda Acme Corp. Il vostro ERP la chiama ACME Holdings. La risoluzione delle entità decide che sono un'unica azienda e dà a entrambi i record un'unica chiave, così una query può passare da un sistema all'altro.

Provisa include una risoluzione delle entità basata su regole, con controlli limitati per gli steward. È completa di per sé: non vi serve alcun sistema esterno di gestione dei dati anagrafici (MDM) per risolvere le entità, interrogarle o pubblicare golden record. Se ne usate già uno, traducete le sue decisioni in [una tabella](#the-canonical-mdm-crosswalk-table) e Provisa le usa per prime.

Un'entità si crea a partire da un termine del glossario. La pagina [Ontologia](ontology.md#entity-settings) è il riferimento per le sue impostazioni, e [GLEIF e Wikidata](entities-gleif-wikidata.md) ne costruisce una da registri pubblici.

## Le tabelle che Provisa costruisce {: #the-tables-provisa-builds }

Prendete un'entità chiamata `company`, alimentata da una tabella `accounts` nel dominio `crm` e da una tabella `vendors` nel dominio `erp`. Il dominio `sales` ha adottato i suoi golden record.

![Modello dell'entità: le tabelle accounts e vendors alimentano ciascuna la tabella dei collegamenti del proprio dominio, entrambe le tabelle dei collegamenti si uniscono all'hub company su hub_key, la tabella dei valori si unisce all'hub su hub_key, e le tabelle dei collegamenti si uniscono al golden record e alla vista adottata da esso tramite lo stesso hub_key. Una tabella di crosswalk MDM canonica facoltativa, tratteggiata, alimenta le tabelle dei collegamenti](images/entity-model.svg)

| Tabella | Nome | Che cosa contiene |
| --- | --- | --- |
| Tabelle di origine | Il loro | I vostri record. Provisa li legge e non vi cambia nulla. |
| Tabella dei collegamenti, una per dominio | `<domain>_entity_links`, in quel dominio | Una riga per ogni nome, identificatore o chiave su cui viene abbinato un record di origine, con lo `hub_key` del suo record |
| Hub, uno per entità | Il nome dell'entità, nel dominio Entità | Una riga e uno `hub_key` per ogni cosa reale |
| Tabella dei valori, una per entità | `<entity>__values`, nel dominio Entità | I nomi, gli identificatori e i valori degli attributi conservati per ogni riga dell'hub, e le tabelle di origine con una riga abbinata a essa |
| Golden record, uno per entità | `<entity>__golden`, nel dominio Entità | Una riga per record in servizio, con le sue origini e una colonna per ogni tipo di identificatore e ogni attributo. È una vista dell'hub e della tabella dei valori e non memorizza nulla |
| Golden record adottati | Il nome che date loro, nel dominio che li adotta | Le stesse righe, memorizzate in una vista materializzata di proprietà del dominio |
| Tabella di crosswalk MDM canonica, solo con un MDM esterno | La vostra vista o tabella, nel vostro dominio | Le decisioni dell'MDM: quali record di origine sono la stessa cosa |

L'hub e il golden record sono cose diverse. L'hub ha una riga per ogni cosa reale e dice che esiste. Il golden record sono i valori scelti per quella cosa.

Un dominio le cui [relazioni](ontology.md#relationship-kinds) collegano i record di un'entità a quelli di un'altra riceve anche `<domain>_entity_edges`. Ognuna delle sue righe unisce due chiavi dell'hub.

La tabella dei collegamenti è il join tra i vostri record e tutto il resto. Il suo `hub_key` raggiunge l'hub, e la stessa chiave raggiunge il golden record:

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

`source_ref` nomina la colonna da cui è stato letto un collegamento. La condizione su `match` mantiene i collegamenti che hanno reso un record parte dell'entità, perché la tabella elenca anche corrispondenze vicine che non l'hanno fatto.

Il join avviene per valore. Se due account condividono un nome ma appartengono a record diversi, un join sul nome restituisce entrambi i record per ciascun account. Quando una tabella ha una colonna di identificatore che alimenta l'entità, fate invece il join su quella colonna, come fa la relazione di Provisa stessa dalla tabella all'hub.

Sono tutte normali tabelle governate. Seguono i vostri diritti di dominio e di tabella, e un valore letto da una fonte che non potete vedere per intero vi viene nascosto.

### Relazioni con il golden record {: #relationships-to-the-golden-record }

Provisa collega ogni tabella di origine all'hub e al golden record tramite la tabella dei collegamenti, e collega l'hub al golden record. Ogni relazione ha la sua inversa. GraphQL, Cypher e SPARQL le seguono come qualsiasi altra:

```cypher
MATCH (a:Crm:Accounts)-[:IS_COMPANY_GOLDEN]->(g) RETURN a.name, g.displayName
```

La query SQL aperta dalla relazione di una tabella di origine con l'hub o con il golden record ne nomina le colonne:

- le colonne della riga di origine;
- `rung`, `match`, `score` e `seen_at` dalla tabella dei collegamenti, che dicono come è stata abbinata la riga;
- le colonne del golden record, ciascuna con il prefisso `golden_`, come `golden_email`;
- `first_seen`, `last_seen` e `retired` dall'hub.

Le colonne del golden record sono vuote per una riga il cui record è ritirato o escluso. Le colonne dell'hub mostrano comunque le sue date e se è ritirato.

La colonna `sources` del golden record elenca le tabelle che hanno una riga abbinata al record, come `accounts, vendors`. Una tabella è elencata anche quando nessuno dei suoi valori è stato scelto. Un documento che si limita a menzionare l'entità non è elencato. In `<entity>__golden` ogni lettore vede solo le tabelle di cui può leggere una colonna collegata. Una vista adottata memorizza l'elenco completo, quindi è il suo proprietario a decidere chi può leggere quella colonna.

Un ruolo vede una relazione solo quando può leggere entrambi gli estremi e la tabella dei collegamenti, e attraverso il golden record legge solo i nomi e i valori che può leggere nell'hub e nella tabella dei valori.

## Come vengono abbinati i record {: #how-records-match }

Provisa prova prima le prove più forti. Un passo successivo può aggiungere un record non abbinato a un gruppo, ma non unisce mai due gruppi formati da un passo precedente.

1. **Relazioni di identità.** Due righe unite da una [relazione di identità](ontology.md#relationship-kinds) confermata sono un unico record. Anche le righe di una [tabella di crosswalk MDM canonica](#the-canonical-mdm-crosswalk-table) si applicano qui.
2. **Identificatori.** Valori uguali di uno stesso tipo, come un LEI o un indirizzo email, corrispondono esattamente.
3. **Nomi e alias.** I nomi vengono confrontati dopo aver rimosso maiuscole, punteggiatura, accenti e suffissi societari. «Acme Corp» e «ACME, Inc.» diventano entrambi `acme`. Un alias viene abbinato come il nome che rappresenta.

Alcune prove sono troppo deboli per una fusione. Impostate una soglia di abbinamento approssimato e i nomi simili vengono valutati ed elencati; impostate una soglia di nome comune e anche un nome condiviso da troppe righe viene elencato. Anche una relazione di identità che nessuno ha confermato produce solo candidati con punteggio. Nessuno di questi viene mai fuso. Gli steward vedono i nomi simili nella scheda **Revisione degli alias**, e accettarne uno lo rende un alias.

Identificatori diversi tengono separati i record. Quando due record di un dominio hanno valori diversi dello stesso tipo di identificatore, restano separati qualunque altra cosa condividano, compreso un id master. **Stato del contesto** elenca ogni coppia sotto **Conflitti di identificatori**.

Ogni collegamento conserva nella sua colonna `rung` la prova che l'ha collocato:

| `rung` | Il collegamento è stato collocato da |
| --- | --- |
| `locator` | Una relazione di identità o la tabella di crosswalk MDM canonica |
| `identifier` | Un identificatore uguale |
| `key` | La chiave autorevole di un'[entità con chiave](ontology.md#resolved-and-keyed-entities) |
| `name` | Un nome o un alias |
| `probabilistic` | Solo un punteggio. Il collegamento è un candidato e non è stato fuso nulla |
| `unresolved` | Niente. Il record è isolato, o non abbinato in un'entità chiusa |

## Che cosa controlla uno steward {: #what-a-steward-controls }

La governance delle entità in Provisa è limitata. Copre le regole che decidono un abbinamento e resta al di sotto di ciò che ci si aspetta da un MDM.

| Uno steward può | Effetto |
| --- | --- |
| Confermare quali colonne sono nomi e [identificatori](ontology.md#identifier-kinds-and-foreign-keys) | Vengono abbinate solo le colonne confermate |
| Confermare [relazioni di identità](ontology.md#relationship-kinds) | Le righe che uniscono diventano un unico record |
| Classificare le [fonti canoniche](ontology.md#closed-entities-and-canonical-sources) | La fonte meglio classificata collegata a un record gli dà il nome |
| Chiudere un'entità | Solo le fonti canoniche creano record. Le altre righe si collegano a uno di essi o restano non abbinate |
| Aggiungere [alias](ontology.md#alias-columns), e nomi che non corrispondono mai | Il successivo aggiornamento li applica |
| Escludere un collegamento o un intero record | Resta fuori a ogni aggiornamento finché l'esclusione non viene annullata |

La scheda **Corrispondenza** dell'entità elenca le sue esclusioni e le annulla. Un'esclusione si crea tramite l'API di amministrazione, o approvando una richiesta che un client IA ha fatto tramite MCP.

**Upgrade da 0.1.0-alpha.521 o precedente.** Quelle release ricavavano `hub_key` dal valore del record stesso. Ora le chiavi sono casuali, quindi una decisione salvata rispetto a una vecchia chiave non corrisponde ad alcun record, e Provisa la elimina al primo avvio dopo l'upgrade. Perdete i collegamenti e i record esclusi, le relazioni escluse tra record e le decisioni su dove un testo menziona un record. Ciò che avevate escluso ritorna al successivo aggiornamento. Prima dell'upgrade, annotate le esclusioni nella scheda **Corrispondenza** di ogni entità, poi ricreatele dopo.

Mancano alcune cose che potreste aspettarvi da un MDM:

- Gli abbinamenti non vengono approvati uno per uno. Le regole si applicano a ogni record a ogni aggiornamento.
- Nessuno scrive a mano un record master. Ogni valore del golden record viene letto da una fonte e scelto da una regola.
- `hub_key` non è un id master con una cronologia delle fusioni. È un valore casuale che Provisa genera per il record e conserva tra un aggiornamento e l'altro. Un record può comunque ricevere una chiave diversa quando si fonde con un altro o acquisisce un valore. Usatelo per i join, ma non memorizzatelo in un altro sistema come id permanente. Quando due record diventano uno, la riga dell'hub non più usata viene marcata `retired`.
- Nulla viene riscritto nei vostri sistemi di origine.

Se vi servono queste cose, usate un MDM e lasciate che Provisa lo legga.

## Con un MDM esterno {: #with-an-external-mdm }

Integrare un MDM esterno significa tradurre le sue tabelle di crosswalk nella tabella di crosswalk canonica di Provisa. Provisa la usa per costruire le tabelle dei collegamenti, che collegano ogni record di origine al suo record dell'hub. Ne risulta un unico modello collegato tra le vostre fonti. Provisa può aiutare a scrivere la traduzione, ma non sempre.

Registrate il database dell'MDM come fonte, come qualsiasi altro. Provisa lo legge e non vi scrive mai.

### La tabella di crosswalk MDM canonica {: #the-canonical-mdm-crosswalk-table }

La tabella di crosswalk MDM canonica ha una riga per ogni record di origine che l'MDM conosce. Le righe con gli stessi `entity` e `master_id` sono un unico record.

| Colonna | Che cosa contiene |
| --- | --- |
| `entity` | Il nome dell'entità, come `company` |
| `master_id` | L'id dell'MDM per la cosa reale |
| `source` | L'id della fonte in cui si trova il record, o `__derived__` per un record di una vista |
| `table` | Il nome della tabella, come lo scrivete in SQL |
| `columns` | Le colonne che identificano la riga, come array JSON di nomi |
| `keys` | I loro valori nello stesso ordine, come array JSON |

Di solito la scrivete come vista sul crosswalk dell'MDM stesso. Nella pagina **Tabelle**, aprite la vista, modificatela e attivate **Mappatura MDM** nella sua sezione **API**. In `config.yaml`, impostate `mdm_mapping: true` sulla vista. Provisa controlla le colonne al salvataggio e nomina quelle mancanti.

Potete marcare più di una tabella, per esempio una per MDM. Sull'entità non si dichiara nulla: ogni tabella marcata viene letta per ogni entità che le sue righe nominano.

`columns` può nominare qualsiasi colonna che identifichi una riga, non solo la chiave della tabella. Ogni chiave viene confrontata secondo il tipo della sua colonna, così `1007` e `"1007"` trovano la stessa riga di una colonna intera. Una chiave che vale `null` non corrisponde a nulla.

Scrivete le chiavi di testo con i caratteri stessi. All'interno di una stringa, solo `\"`, `\\` e `\/` vengono letti come sequenze di escape, e una riga che usa `\n` o `\u00e9` non viene applicata.

### Lasciare che la scoperta scriva la vista {: #let-discovery-write-the-view }

Prima create l'entità, con due o più tabelle che la alimentano, e registrate la tabella di crosswalk dell'MDM. Poi aprite **Relazioni**, premete **Scopri** ed eseguitela sui domini che le contengono.

Sopra i suggerimenti dell'esecuzione, Provisa nomina ogni tabella che sembra la tabella di crosswalk di un MDM esterno. Si basa sulle chiavi nella tabella, non sul suo nome. Devono valere tre condizioni:

- le sue chiavi appartengono ad almeno due tabelle che alimentano l'entità
- ogni chiave compare circa una volta
- i record che abbina concordano su un nome o un identificatore

Un elenco di ordini, o di aziende e delle loro controllanti, non passa. Nemmeno una tabella le cui chiavi sono hash o casuali, perché non corrispondono ad alcun record.

Premete **Esamina la vista** per vedere:

- come si leggono le chiavi di ogni sistema, con un esempio. Provisa gestisce gli zeri iniziali, un testo fisso davanti, più colonne di chiave in un solo testo e il nome del sistema scritto nella chiave
- l'SQL, che potete modificare
- quante righe trovano il loro record, e campioni di quelle che non lo trovano
- i sistemi dell'MDM che non sono mappati su alcuna tabella dell'entità

Se le chiavi di un sistema si adattano ugualmente bene a due tabelle, Provisa mostra entrambe e scegliete voi. Se modificate l'SQL, premete **Conta di nuovo** prima di creare la vista. **Crea vista** la salva nel dominio della tabella dell'MDM con **Mappatura MDM** attivata. La successiva costruzione dell'entità la legge.

### Righe non applicate {: #rows-that-are-not-applied }

Provisa non tira mai a indovinare. **Stato del contesto** elenca ogni riga che non ha potuto applicare sotto **Righe del crosswalk MDM non applicate**, con uno di questi motivi:

| Motivo | Che cosa correggere |
| --- | --- |
| Non nomina alcuna entità in servizio | `entity` è vuoto, o non nomina alcuna entità in servizio, per esempio perché è scritto male |
| Nessun id master | `master_id` è vuoto |
| Nessuna tabella simile alimenta l'entità | Nessuna tabella con quel nome in quella fonte alimenta l'entità |
| Nessuna colonna simile nella tabella | `columns` non è un array di nomi di colonna della tabella |
| Le sue chiavi non possono essere lette | `keys` non è un array con un valore per ogni colonna |
| Nessuna riga ha queste chiavi | La tabella non contiene un record simile |
| Più righe hanno queste chiavi | Le colonne non identificano una sola riga |
| Gli MDM non concordano su questo record | Due tabelle marcate conoscono entrambe due record, e solo una dice che sono lo stesso. Nessuna delle due viene applicata a quei record |

Una riga appartiene all'entità che nomina. Se `entity` è vuoto o scritto male, la riga non appartiene a nessuna e non viene applicata. Viene elencata una volta, sotto l'entità che nomina, o sotto **Nessuna entità** quando `entity` è vuoto. Una riga viene elencata solo dopo l'aggiornamento di un'entità, quindi senza entità in servizio non viene elencato nulla.

### Un esempio svolto {: #a-worked-example }

Salesforce contiene l'account 1007, Acme Corp. NetSuite contiene il fornitore statunitense 88, ACME Holdings. Sono le fonti `crm` ed `erp`. I loro nomi vengono normalizzati in `acme` e `acme holdings`, quindi nessuna regola li unisce. Entrambi i sistemi contengono anche Globex, che corrisponde per nome.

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

L'MDM ne sa di più. Il suo crosswalk, `mdm.customer_xref`, dà ai due record Acme un unico id master. Scrive le due colonne di chiave di un fornitore come un unico testo con `|` in mezzo:

| master_id | system | record_key |
| --- | --- | --- |
| M-1 | salesforce | 1007 |
| M-1 | netsuite | US\|88 |

#### Una chiave codificata {: #an-encoded-key }

Questa vista divide il testo e nomina le colonne:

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

Dà la tabella di crosswalk MDM canonica:

| entity | master_id | source | table | columns | keys |
| --- | --- | --- | --- | --- | --- |
| company | M-1 | crm | accounts | ["id"] | [1007] |
| company | M-1 | erp | vendors | ["country","vendor_no"] | ["US",88] |

#### Una chiave con hash {: #a-hashed-key }

Alcuni MDM memorizzano un hash della chiave, qui in `mdm.customer_xref_hashed`:

| master_id | system | record_hash |
| --- | --- | --- |
| M-1 | netsuite | c507080a1d6b28c7ce037b30381ca208 |

Un hash non può essere riconvertito nella chiave. Se sapete come lo produce l'MDM, producete lo stesso hash dalle vostre righe e abbinate su di esso. Prima aggiungete una vista, `vendor_hashes`, nel dominio `erp`:

```sql
SELECT v.country, v.vendor_no,
       md5(v.country || '|' || v.vendor_no) AS record_hash
FROM "erp"."vendors" AS v
```

Poi registrate una relazione da `customer_xref_hashed.record_hash` a `vendor_hashes.record_hash`, perché Provisa unisce le tabelle solo lungo [relazioni registrate](admin.md#relationship-editor). La vista che marcate legge ogni chiave da `vendor_hashes`:

```sql
SELECT 'company' AS entity, x.master_id,
       'erp' AS source, 'vendors' AS "table",
       '["country","vendor_no"]' AS "columns",
       '["' || v.country || '",' || v.vendor_no || ']' AS "keys"
FROM "mdm"."customer_xref_hashed" AS x
JOIN "erp"."vendor_hashes" AS v ON v.record_hash = x.record_hash
WHERE x.system = 'netsuite'
```

Se non sapete come viene prodotto l'hash, le chiavi deve fornirle l'MDM. È un caso in cui Provisa non può aiutare a scrivere la traduzione.

#### Che cosa cambia {: #what-changes }

Questa query elenca ogni record di origine con la sua chiave, qui accorciata a otto caratteri. Le chiavi dell'hub sono casuali, quindi quelle mostrate sotto sono esempi e le vostre saranno diverse:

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

Prima che la vista sia marcata, i due record Acme hanno ciascuno una riga dell'hub:

| source_ref | name | rung | hub_key | display_name |
| --- | --- | --- | --- | --- |
| accounts.name | Acme Corp | unresolved | 0a5fee2c | Acme Corp |
| accounts.name | Globex | name | ec010da3 | Globex |
| vendors.name | ACME Holdings | unresolved | 4de7ab9c | ACME Holdings |
| vendors.name | Globex Inc. | name | ec010da3 | Globex |

Dopo, ne condividono una:

| source_ref | name | rung | hub_key | display_name |
| --- | --- | --- | --- | --- |
| accounts.name | Acme Corp | locator | 0a5fee2c | Acme Corp |
| accounts.name | Globex | name | ec010da3 | Globex |
| vendors.name | ACME Holdings | locator | 0a5fee2c | Acme Corp |
| vendors.name | Globex Inc. | name | ec010da3 | Globex |

Due righe dell'hub sono diventate una. La riga di `acme holdings` è ancora nell'hub, marcata `retired`, e la vista del golden record la esclude. Salesforce è la fonte canonica, quindi il record si chiama Acme Corp.

Ciò che non è cambiato conta altrettanto:

- `accounts` e `vendors` contengono ciò che contenevano prima.
- Il modello ha gli stessi tipi di tabella. Il dominio `mdm` riceve una tabella dei collegamenti come ogni dominio che alimenta un'entità, e resta vuota perché una riga di crosswalk è una prova su altri record.
- `M-1` non è lo `hub_key`. Dice solo quali record vanno insieme.
- Globex non è nel crosswalk e continua a corrispondere per nome.

### Usare i nomi dell'MDM {: #use-the-mdms-names }

La tabella master dell'MDM contiene i nomi scelti dai suoi steward. Per metterli sui vostri golden record, rendete anche la tabella master una fonte dell'entità:

1. Ancorate la sua colonna del nome all'entità, e classificatela per prima tra le [fonti canoniche](ontology.md#closed-entities-and-canonical-sources).
2. Aggiungete alla tabella di crosswalk MDM canonica una riga per ogni record master, con l'MDM come `source`, la tabella master come `table` e l'id master sia come `master_id` sia come chiave.

Il record master viene allora legato allo stesso record dell'hub dei record che rappresenta, e dà loro il suo nome. Le sue [colonne di alias](ontology.md#alias-columns) funzionano come su qualsiasi altra fonte.

## Trovare e controllare un record {: #find-and-check-a-record }

Aprite **Contesto**, poi **Entità**, e scegliete un'entità. Il suo pannello si apre su **Record**, che conta i record dell'entità e le righe di origine dietro di essi. Uno steward vede anche quanti alias attendono revisione. **Cerca un record** cerca per nome, alias o identificatore.

La vista del record si legge dall'alto:

- **Golden record** mostra ogni valore conservato, la colonna da cui proviene e la regola che l'ha conservato.
- **Record di origine** mostra ogni riga abbinata al record, con il suo sistema, la tabella e la chiave e la prova che l'ha abbinata. Un abbinamento tramite la tabella di crosswalk MDM canonica mostra l'id master e le chiavi.
- **Derivazione** traccia il percorso da quelle righe, attraverso l'hub, fino a ogni vista di golden record.
- **Record correlati** traccia i record di altre entità a cui è collegato.

Vedete solo le righe e le colonne che il vostro ruolo può leggere. Ogni record ha il proprio indirizzo, così potete inviare a qualcuno un link a esso.

### Adottare golden record {: #adopt-golden-records }

L'hub appartiene al dominio Entità. Per fare report sui suoi record, un dominio li adotta con **Adotta come golden record**, e Provisa costruisce una vista materializzata di proprietà del dominio. Collega anche la vista alle tabelle di origine e all'hub dell'entità, in entrambe le direzioni, e la pagina dell'entità nomina quelle relazioni. Spariscono quando la vista viene rimossa o non è più materializzata. Le colonne della vista e i diritti che vi servono sono sotto [Golden record](ontology.md#golden-records).

### La mappa delle entità {: #the-entity-map }

**Visualizza ERD**, nella pagina Entità, disegna le vostre entità e le relazioni che le collegano. Ogni entità è un riquadro per le tabelle che la alimentano, e il pulsante sul riquadro lo espande verso di esse. Una tabella che si limita a fare riferimento a un'entità, come un ordine che contiene la chiave di un cliente, resta fuori dal riquadro, disegnata solo nel contorno e unita da una linea tratteggiata. Scegliete un'entità per aprirne i record e le fonti accanto al diagramma. Vedete [Mappa delle entità](ontology.md#entity-map).

### Strumenti delle entità per i client IA {: #entity-tools-for-ai-clients }

I client IA raggiungono le entità tramite il [server MCP](integrations.md#mcp-ai-agents), con il ruolo proprio di chi chiama.

| Strumento | Che cosa fa |
| --- | --- |
| `list_entities` | Elenca le entità, con le loro fonti e regole |
| `describe_entity` | Fornisce la definizione, le fonti, gli alias e le esclusioni di un'entità |
| `resolve_entity` | Trova le chiavi dell'hub a cui si risolve un nome o un identificatore, con punteggi e motivi |
| `entity_references` | Elenca ogni valore di origine e menzione nel testo dietro una chiave dell'hub |
| `entity_neighbors` | Percorre i record collegati, con una confidenza per ciascuno |
| `request_entity_exclusion` | Chiede agli steward dell'entità di escludere un collegamento o un record |
| `request_entity_grounding` | Chiede agli steward di una colonna di renderla una fonte dell'entità |

Un client IA non può modificare un'entità. Gli ultimi due strumenti sollevano richieste, e uno steward le decide.
