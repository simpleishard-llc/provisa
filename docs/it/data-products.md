# Prodotti Dati {: #data-products }

Un prodotto dati è un pacchetto di tabelle con nome e proprietà, pubblicato insieme per il consumo. È l'unità che il catalogo espone ai consumatori, un insieme curato di tabelle che un dominio ha dichiarato pronto. I campi seguono il vocabolario ODPS (Open Data Product Standard) laddove Provisa possiede già la fonte di verità.

## Regola di proprietà del dominio {: #domain-ownership-rule }

Ogni prodotto dati è di proprietà di esattamente un dominio (`domain_id` è un campo obbligatorio). Una tabella può unirsi a un prodotto dati solo quando entrambi condividono lo stesso `domain_id`. La UI limita il selettore di tabelle al dominio del prodotto; il backend rifiuta un membro il cui dominio non corrisponde a quello del prodotto quando i membri del prodotto vengono salvati.

Un prodotto che necessita di dati da un altro dominio deve prima far entrare quei dati come vista di dominio, poi includere la vista come membro.

## Output port {: #output-ports }

Le tabelle e i comandi che sono membri di un prodotto dati sono i suoi **output port**, la superficie interrogabile che i consumatori vedono. L'appartenenza è molti-a-molti: una tabella, vista o comando può appartenere a un numero qualsiasi di prodotti del suo dominio, e un prodotto a un numero qualsiasi di membri. I membri si aggiungono e si rimuovono solo sul prodotto: con la mutazione `setDataProductMembers` (o con gli elenchi `tables` e `commands` del prodotto nella configurazione). La pagina di una tabella elenca i prodotti a cui appartiene, in sola lettura.

## Offerte {: #offers }

L'accesso a un prodotto dati avviene tramite offerte. Un prodotto parte con un'offerta, `default`: il ruolo `viewer`, i dati completi, con i risultati della qualità dei dati e senza profili. Non è contrassegnata come aperta. Ogni altra offerta spetta al proprietario aggiungerla.

Ogni offerta ha:

| Campo | Note |
| --- | --- |
| `name` | Univoco all'interno del prodotto |
| `role_id` | Il ruolo che accettare l'offerta concede. Deve essere un ruolo che il proprietario può concedere: un ruolo raggiunto dal suo elenco di entitlement `roles`, tramite un ruolo con cui agisce che detiene `assign_entitlements` o `user_management`. Salvare qualsiasi altro ruolo viene rifiutato |
| `data_level` | `full` (i dataset del prodotto), `sample` (una o più viste esistenti sui dataset, nominate in `sample_views`, che insieme leggono ogni dataset e nient'altro) o `synthetic` (ogni dataset deve avere un profiler) |
| `dq_results` | Se i risultati della qualità dei dati del prodotto sono inclusi |
| `profiles` | Se i profili dei dataset sono inclusi. Un'offerta sintetica non ne ha |
| `open` | Consentito solo quando i dati sono già pubblici: il ruolo è uno che ogni ruolo dell'organizzazione eredita, legge ogni dataset, e nessuna sua concessione lascia fuori un dataset. Contrassegnare un'offerta come aperta altrimenti viene rifiutato, indicando ciò che non è pubblico. Un'offerta aperta non è una richiesta: l'API riporta `query_now` per essa |
| `duration_days` | Quanto dura ciò che l'accettazione concede; nessuna durata significa nessuna scadenza |

I dataset di un prodotto sono le sue tabelle e viste membro. Una tabella di verifica posseduta dal prodotto contiene i suoi risultati della qualità dei dati e non è un dataset.

### Offerte di accesso (bid) {: #bids }

Un richiedente autenticato fa un bid per un'offerta e indica uno scopo. Provisa non decide il bid: il bid fa scattare l'hook di richiesta in uscita, e chiunque lo riceva decide. Se l'offerta cambia dopo il bid, l'accettazione viene rifiutata e il richiedente fa di nuovo il bid. Rifiutare indica un motivo. Un richiedente può ritirare un bid in sospeso o annullarne uno accettato; entrambi sono un annullamento, inviato attraverso lo stesso hook.

### Hook di richiesta {: #request-hooks }

L'hook di richiesta dell'organizzazione è un URL e un segreto, impostati con `PUT /admin/data-products/request-hook`. Il segreto viene memorizzato come lo inserite, un valore o un riferimento come `${secret:NAME}`, e viene risolto quando viene usato, come qualsiasi altra credenziale. Una risposta dice solo se il segreto è impostato; non lo restituisce mai. Ogni richiesta viene inviata in POST come JSON, firmata in `X-Provisa-Signature` (`sha256=` e l'HMAC-SHA256 esadecimale del corpo sotto il segreto), con il suo id come `Idempotency-Key`:

```json
{"id": "…", "kind": "bid", "requester": "u1", "product": "c360",
 "offer": {"name": "default", "role": "viewer", "data_level": "full", "sample_views": [],
           "dq_results": true, "profiles": false, "duration_days": null},
 "contracts": {"sales.orders": "1.0.0"}, "purpose": "churn study"}
```

Un annullamento porta i termini e il `purpose` del bid, `"kind": "cancel"`, un proprio `reason` e l'id della richiesta che annulla in `cancels`.

Senza un hook configurato e senza un identity provider che detenga l'accesso, una richiesta finisce nella coda propria del prodotto: il ruolo proprietario la accetta o la rifiuta lì, e un annullamento viene applicato subito. Dove l'identity provider detiene l'accesso (`auth.assignments_source: claims`), una richiesta senza un hook configurato viene rifiutata.

La decisione torna attraverso `POST /admin/data-products/decisions`: `request_id`, `outcome` (`accepted` o `declined`), `decider`, `decided_at` e, per un rifiuto, `reason`. Il chiamante è autenticato e decide come se stesso, come ruolo proprietario del prodotto. Una decisione viene rifiutata quando non corrisponde ad alcuna richiesta in sospeso o quando chi decide non può concedere il ruolo dell'offerta. La stessa decisione inviata di nuovo riceve come risposta la richiesta com'è.

Dove Provisa detiene l'accesso, un bid accettato è una normale concessione di amministrazione di esattamente ciò che è stato richiesto, attribuita a chi ha deciso. Assegna il ruolo, o concede di nuovo un ruolo che il richiedente già detiene, e aggiunge voci all'elenco di entitlement `tables` del richiedente per quel ruolo: i dataset (o, per un campione, solo le viste, mai le tabelle sottostanti), più i risultati della qualità dei dati e i profili dove l'offerta li include. A un richiedente che non deteneva il ruolo viene concesso ristretto a quelle voci.

Con una durata, le voci terminano dopo di essa, e così una concessione di ruolo fatta dall'accettazione. Un ruolo concesso di nuovo termina alla più tarda delle scadenze che lo hanno concesso, e nessuna fine è più tarda di una data qualsiasi. Il riepilogo di un'offerta indica ogni estensione che accettarla comporterebbe, per esempio "extends your viewer role from 21 Nov 2026 to no end date".

Un annullamento accettato rimuove ciò che la sola concessione del bid ha aggiunto: le sue voci, con la loro scadenza, e il ruolo se la concessione lo ha creato. Non riporta indietro una data estesa. Dove l'identity provider detiene l'accesso, una decisione aggiorna soltanto lo stato della richiesta.

Un'offerta aperta i cui dati smettono di essere pubblici viene elencata per revisione (`review`). Accettare un'offerta sintetica viene per ora rifiutato, perché nessuna lettura serve ancora a un ruolo i dati sintetici del prodotto.

### Richieste di ruoli e colonne {: #role-and-column-requests }

In **Admin > Requests**, **Request access** chiede un nuovo ruolo, la lettura di colonne, o entrambe le cose in un solo modulo. Le colonne che un richiedente può nominare sono quelle che il catalogo gli elenca.

- Una richiesta di un nuovo ruolo va ai titolari di `user_management`. Accettarla crea il ruolo e lo assegna al richiedente. Il ruolo non legge nulla finché non gli vengono concesse colonne.
- Una richiesta di colonne va ai data steward del dominio delle colonne, una richiesta per dominio. Accettarla aggiunge il ruolo ai lettori di quelle colonne. Un dominio senza data steward viene rifiutato.
- Le richieste di colonne inviate con un nuovo ruolo vengono trattenute finché quel ruolo non è accettato. Rifiutare o ritirare la richiesta di ruolo le conclude.

Con un hook delle richieste configurato, entrambe gli vengono inviate come `"kind": "role"` e `"kind": "columns"`, e le loro decisioni tornano tramite lo stesso endpoint di decisione. Una richiesta trattenuta viene inviata quando è rilasciata.

Chi decide su una richiesta di colonne o su un'offerta di acquisto vede fin dove arriva il ruolo interessato: le persone che lo detengono e le regole che lo assegnano. Può rifiutare perché il ruolo è troppo ampio. Al richiedente viene allora proposta una richiesta di ruolo compilata con le stesse colonne.

## Contratti {: #contracts }

I contratti derivano dalle offerte. Per ogni offerta, ogni dataset ha un contratto ODCS, i termini dell'offerta applicati a quel dataset:

- il suo schema sono le colonne del dataset come le legge il ruolo dell'offerta: una colonna che il ruolo non legge viene lasciata fuori, e una colonna mascherata è indicata come mascherata;
- le sue regole di riga sono indicate a parole (la descrizione di ciascuna regola);
- il suo livello di dati: il dataset completo, le viste campione dell'offerta su di esso, o sintetico;
- le promesse sulla qualità dei dati del prodotto sono sempre indicate, e l'offerta dice se i loro risultati si possono leggere;
- le tabelle di profilo del dataset sono elencate dove l'offerta include i profili.

Ciò che tutti i contratti di un prodotto condividono è scritto una volta sul prodotto: il suo proprietario, la descrizione (`purpose`, `usage`, `limitations`), `freshness` (i secondi di cui una lettura può restare indietro rispetto alla sua sorgente; senza di essa vale la freschezza della cache di ciascun dataset) e il supporto.

I contratti di un'offerta vengono derivati di nuovo ogni volta che l'offerta viene salvata. Un contratto i cui termini sono cambiati prende la versione successiva: una modifica incompatibile (una colonna rimossa o mascherata, una regola di riga aggiunta, meno dati, risultati della qualità dei dati o profili ritirati, una durata più breve, una limitazione modificata) prende la versione major successiva, e qualsiasi altra modifica la minor successiva. Ogni versione viene conservata con le sue differenze rispetto alla precedente.

I contratti delle offerte sostituiscono i contratti per tabella scritti a mano.

L'export ODPS scrive un output port per offerta e dataset, versionato dal contratto di quell'offerta e che lo nomina, ed elenca le offerte sotto `customProperties` (`offers`). Ogni contratto viene servito a `/data-products/{id}/offers/{offer}/contracts/{source.schema.table}.yaml`, e le sue versioni a `.../versions.json`. Ogni campo di un contratto nomina il suo termine ancorato, e i termini che il prodotto raggiunge vengono serviti come ontologia Apache Ossie a `/data-products/{id}/ontology.ossie.yaml` (vedere [Termini ancorati](metadata-export.md#grounded-terms)).

## API delle offerte {: #offers-api }

| Metodo e percorso | Chi | Che cosa |
| --- | --- | --- |
| `GET /admin/data-products/{id}/offers` | `data_product_read` | Le offerte, ciascuna con i suoi contratti e il riepilogo di estensione del chiamante |
| `GET /admin/data-products/{id}/grantable-roles` | `data_product_rw` nel dominio | I ruoli che il chiamante può mettere in un'offerta |
| `POST /admin/data-products/{id}/offers`, `PUT .../offers/{offer_id}`, `DELETE .../offers/{offer_id}` | `data_product_rw` nel dominio, e le regole di riga del prodotto | Aggiungere, cambiare o rimuovere un'offerta. Rimuoverne una rifiuta i suoi bid in sospeso |
| `POST /admin/data-products/{id}/offers/{offer_id}/bids` | un richiedente autenticato | Fare un bid, indicando `purpose`; fa scattare l'hook di richiesta. Rifiutato per un'offerta aperta (`query_now`) |
| `GET /admin/data-products/{id}/bids` | il ruolo proprietario vede ogni bid, chiunque altro i propri | I bid, dal più recente |
| `POST /admin/data-products/{id}/bids/{bid_id}/accept`, `.../decline` (con `reason`) | `data_product_read` e il ruolo proprietario del prodotto | Decidere un bid nella coda locale, attraverso l'hook di decisione |
| `POST /admin/data-products/{id}/bids/{bid_id}/withdraw`, `.../cancel` (con `reason`) | `data_product_read`, come richiedente | Annullare un bid in sospeso o accettato |
| `POST /admin/data-products/decisions` | `data_product_read` e il ruolo proprietario del prodotto | L'hook di decisione |
| `GET`, `PUT /admin/data-products/request-hook` | impostazioni dell'organizzazione | L'hook di richiesta dell'organizzazione |
| `GET /admin/data-products/{id}/profiles` | `data_product_read` | L'ultimo profilo di ogni dataset, sanificato per il ruolo del chiamante: una colonna mascherata o con tag PII mostra il suo tipo, il tasso di null e il conteggio dei distinti, e nessun valore |

## Sezioni del pannello dei dettagli {: #detail-panel-sections }

Aprendo un prodotto dati nella UI di amministrazione vengono mostrati questi pannelli:

| Pannello | Cosa mostra |
| --- | --- |
| Output Ports | Tabelle membro e le loro colonne; comandi membro; query di esempio (GraphQL, SQL, Cypher, gRPC, JSON:API, REST) |
| Contracts | Le offerte del prodotto, ciascuna aperta al contratto che offre su ogni dataset |
| Related Terms | Termini del glossario collegati alle tabelle membro del prodotto |
| Related Tables | Tabelle raggiungibili dalle tabelle membro tramite relazioni approvate ma non ancora parte del prodotto |
| Relationships | Relazioni approvate tra le tabelle membro di questo prodotto |
| Lineage | Grafo di derivazione delle colonne che mostra le tabelle membro come endpoint pubblicato più ogni tabella a monte. Richiede la capability `view_governance` |
| Input Ports | Input a un hop → trasformazione → output derivati dal lineage. Richiede `view_governance` |
| Data Quality | Tabelle di verifica i cui contratti scansionano gli output port di questo prodotto; una riga per ogni controllo per esecuzione. Include un modale delle regole e la visualizzazione dei tag PII |

## Esportazione dei metadati {: #metadata-export }

Solo le tabelle assegnate a un prodotto vengono pubblicate nei cataloghi esterni per impostazione predefinita. `build_snapshot` applica un filtro `data_products_only`, che trattiene le tabelle non assegnate insieme ai loro archi di relazione, archi di lineage e tag di governance. Le origini dati e i domini vengono sempre pubblicati a prescindere.

Un prodotto senza membri esportati non genera una voce nello snapshot. Un elenco senza membri rappresenterebbe in modo scorretto il prodotto verso il catalogo.

Solo i cataloghi con un concetto nativo di prodotto dati lo pubblicano come entità a sé; gli altri pubblicano le tabelle membro (già filtrate) senza un raggruppamento di prodotto:

| Catalogo | Pubblicato come |
| --- | --- |
| Snowflake Horizon | SHARE + organization listing (Data Product nativo); `publish=false` mantiene lo stato DRAFT, `publish=true` lo rende attivo. Il dizionario dati del listing copre ogni membro e colonna; i primi cinque membri sono in evidenza e le colonne mascherate sono nascoste nell'anteprima |
| BigQuery Analytics Hub | Listing di Analytics Hub (nativo) |
| OpenMetadata | Entità `DataProduct` (nativa) |
| DataHub | Entità URN `dataProduct` nativa con propri aspetti di proprietà/proprietà |
| Collibra | Asset di un community type `Data Product`, correlato alle tabelle membro |
| Apache Atlas | Typedef personalizzato `provisa_data_product` best-effort, perché Atlas non ha un tipo nativo di prodotto dati |
| Atlan | Ipotesi di typedef personalizzato `DataProduct` best-effort, perché Atlan non ha un tipo stabile documentato per questo |
| OpenLineage | Non è un listing. Le tabelle membro portano un facet personalizzato `provisa_data_product` che nomina il prodotto |

## Campi {: #fields }

| Campo | Obbligatorio | Note |
| --- | --- | --- |
| `id` | Sì | Identificatore stabile leggibile dalla macchina, es. `customer_360` |
| `domain_id` | Sì | Dominio proprietario; la regola di appartenenza è applicata rispetto a questo |
| `name` | Sì | Nome visualizzato |
| `owner_role` | No | Ruolo responsabile di questo prodotto; distinto dallo steward di dominio. Nominare qui un ruolo gli permette di modificare i prodotti che lo nominano (vedere le [regole di riga](security.md#a-rules-rights)) |
| `team_role` | No | Ruolo i cui titolari formano il team operativo quotidiano; si risolve in individui |
| `purpose` | No | Cosa pubblica questo prodotto e perché |
| `limitations` | No | Vincoli, avvertenze o esclusioni noti |
| `usage` | No | Come consumare questo prodotto |
| `version` | No | es. `1.2.0` |
| `status` | No | `draft`, `live`, `deprecated` o `retired`; il valore predefinito è `draft` |
| `support` | No | Indicazioni di supporto in testo libero |
| `support_contact` | No | Email o URL; richiesto dai manifest di organization listing di Snowflake Horizon Catalog |
| `publish` | No | `true` per pubblicare immediatamente i listing di Horizon Catalog; i nuovi listing sono DRAFT per impostazione predefinita |
| `custom_properties` | No | Metadati chiave-valore arbitrari non coperti dai campi standard |
| `freshness` | No | I secondi di cui una lettura può restare indietro rispetto alla sua sorgente, promessi da ogni contratto del prodotto |
