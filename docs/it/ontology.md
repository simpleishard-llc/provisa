# Ontologia {: #ontology }

L'ontologia è un vocabolario vivo sopra il vostro modello di dati. Ogni colonna fisica si risolve in un termine, e le colonne con lo stesso significato condividono un termine, comunque siano scritte. Ogni termine può contenere una definizione, relazioni tipizzate verso altri termini, un elenco di esperti della materia e tag come `pii` che ogni colonna con quel significato porta con sé.

È un grafo di concetti, delle loro definizioni e delle relazioni tra loro. Provisa lo associa alle tabelle e alle colonne che contengono i valori, ed è questo che gli permette di rispondere a domande sui vostri dati. Un termine è una bozza finché uno steward non lo approva, e se raggiunge dati si ricava dal grafo. L'ontologia è separata dalle metriche. Un termine dice che cos'è un concetto, e una metrica dice come si calcola un numero.

Quel vocabolario condiviso collega il linguaggio del business ai dati fisici. Un client IA che sa che «customer» indica ogni colonna con un identificativo cliente non deve indovinare quale tra `cust_id`, `customerId` e `CUSTOMER_KEY` sia quella giusta. Si risolvono tutte nello stesso termine, e il termine porta la definizione.

## Classi, proprietà e concetti {: #classes-properties-and-concepts }

Ogni termine ha esattamente un ruolo, ricavato da ciò che ancora. Non lo impostate mai voi.

| Ruolo | Ancorato in | Esempio |
| --- | --- | --- |
| **Classe** | Una o più tabelle o viste. Le sue istanze sono le loro righe. | `customer`, che ancora `customers` e `crm_contacts` |
| **Proprietà** | Colonne che non sono chiavi. | `customer email`, che contiene `customers.email` |
| **Concetto** | Niente direttamente. Raggiunge i dati tramite le sue relazioni. | `revenue`, con archi `PART_OF` da `order amount` e `refund amount` |

Un termine è l'uno o l'altro. Provisa rifiuta di ancorare una tabella su un termine che contiene colonne non chiave, e rifiuta di spostare una colonna non chiave su un termine ancorato in tabelle. Ogni rifiuto nomina il termine e ciò che contiene già.

### Ogni tabella con chiave propone una classe {: #every-keyed-table-proposes-a-class }

Quando si salva una tabella con chiave primaria, Provisa la ancora in un termine di classe in bozza, chiamato come il concetto della tabella: `orders` propone `order`, `order_lines` propone `order line`. Le tabelle dello stesso concetto condividono una classe. Una tabella senza chiave primaria non può essere una classe, e il suo ancoraggio viene rifiutato nominando la tabella.

Un ancoraggio che fate voi stessi, nella UI, nella configurazione o tramite Polly, è curato. La sincronizzazione non lo sposta mai, e ancorare una tabella su un termine curato ne sostituisce la proposta in bozza. Quando un concetto è già una proprietà con colonne non chiave, le sue tabelle non ricevono proposte; l'ontologia le elenca invece in **Da rivedere**.

### Le chiavi appartengono alla classe {: #keys-belong-to-the-class }

Una chiave primaria non ha un termine proprio. Ognuna delle sue colonne, comprese le parti di una chiave composta, mette il proprio riferimento sulla classe della sua tabella.

Una chiave esterna funziona allo stesso modo. Ogni colonna del lato «molti» di una relazione dichiarata mette il proprio riferimento sulla classe della tabella di destinazione, comunque si chiami la colonna. `manager_id` su `employees`, che punta di nuovo a `employees`, finisce su `employee`; il ruolo «manager» sta nel nome della relazione. Una colonna senza relazione dichiarata è una proprietà, anche quando il suo nome coincide con una classe.

Provisa colloca i riferimenti di chiave solo per derivazione, ogni volta che una tabella si sincronizza, una relazione cambia o cambia la classe di una tabella. Non potete spostare una colonna di chiave a mano, e il rifiuto nomina la colonna, la sua tabella e la sua classe. Ancorate una tabella su un altro termine e le sue chiavi seguono subito.

### Colonne identificatore che una classe rivendica {: #identifier-columns-a-class-claims }

Una colonna con il tag identificatore designa un'istanza senza essere una chiave dichiarata. `pets.name` ne è un esempio: il nome di un animale identifica un animale, anche se due animali possono condividerlo. Quando una colonna con tag non è né una chiave né una chiave esterna, qualsiasi classe può rivendicarla, da qualsiasi tabella.

Dove finisce, determina che cosa è. In una delle tabelle della classe stessa, la colonna rivendicata è un identificatore della classe. In qualsiasi altra tabella è un riferimento alla classe: `visits.pet_name`, rivendicata da `pet`, dice a quale animale si riferisce una visita. Il modulo di modifica etichetta ciascuna come **Identificatore** o **Riferimento identificatore**.

Per rivendicarne una, aprite la classe nel modulo di modifica e sceglietela sotto **Rivendica colonne identificatore**, che offre solo colonne con il tag identificatore. **Sposta su termine** accanto a una colonna identificatore offre solo classi. Spostare su una classe una colonna di valore senza tag viene rifiutato, indicando la classe e le sue tabelle.

Rimuovete il tag identificatore e la colonna lascia la classe. Una proprietà può allora contenerla.

### La stessa entità in più tabelle {: #the-same-entity-in-several-tables }

Le istanze di tabelle diverse sono distinte per impostazione predefinita. Provisa deriva automaticamente la stessa entità per qualsiasi relazione che sia uno a uno, diretta, di tipo identità, ancorata alla stessa classe a entrambe le estremità e unita su una chiave di ciascuna tabella. Voi confermate il tipo; il fatto di stessa entità ne consegue.

Il dettaglio delle Relazioni mostra la stessa entità come proprietà derivata di sola lettura. Quando una relazione uno a uno non soddisfa i requisiti, nomina la condizione non rispettata: una classe diversa a un'estremità, o un tipo diverso da identità.

Una classe ancorata in più tabelle che le relazioni di stessa entità non collegano tutte viene segnalata in **Da rivedere** come *tabelle non collegate*.

### Entità chiuse e fonti canoniche {: #closed-entities-and-canonical-sources }

[Risoluzione delle entità e dati anagrafici](entity-resolution.md) spiega che cos'è un'entità, le tabelle che Provisa costruisce per essa, come vengono abbinati i record e come si inserisce un MDM esterno. Le sezioni da qui a [Golden record](#golden-records) sono il riferimento per le sue impostazioni.

La riga dell'hub di un'entità raccoglie le righe che descrivono una stessa cosa nelle sue tabelle. Una fonte canonica è un ancoraggio di nome o di identificatore che si ordina per rango. Il primo ancoraggio classificato collegato a una riga dell'hub le dà il nome visualizzato e gli identificatori di riferimento. Se nessuno è classificato, il nome visualizzato segue la regola di sopravvivenza dell'entità.

Un ruolo vede il nome di una riga dell'hub solo quando legge la fonte da cui proviene il nome. Ogni costruzione registra quella fonte. Un hub costruito da una versione precedente di Provisa conserva le fonti registrate da quella versione fino al successivo aggiornamento dell'entità, e un upgrade non ne avvia nessuno. Aggiornate l'entità dopo un upgrade per applicare ai suoi nomi le regole attuali.

Un'entità è **aperta** per impostazione predefinita: le righe di qualsiasi fonte possono creare una riga dell'hub. Attivando **Chiusa**, solo le fonti canoniche creano righe dell'hub. Le righe di ogni altra fonte si collegano a una riga dell'hub di una fonte canonica o sono elencate come non abbinate.

[GLEIF e Wikidata](entities-gleif-wikidata.md) mostra entrambi i registri configurati come fonti canoniche di un'entità azienda. La tabella master di un MDM si configura [allo stesso modo](entity-resolution.md#use-the-mdms-names), e il suo crosswalk viene tradotto nella [tabella di crosswalk MDM canonica](entity-resolution.md#the-canonical-mdm-crosswalk-table).

### Tipi di identificatore e chiavi esterne {: #identifier-kinds-and-foreign-keys }

Un ancoraggio assume un ruolo: nome, identificatore, alias o chiave autorevole. Ogni altra colonna di una tabella in cui è ancorata la classe dell'entità è un **Attributo**: il suo valore viene conservato nel golden record e niente viene abbinato in base a esso. **Escludi** non fa né l'una né l'altra cosa. Scegliere di nuovo Attributo riporta una colonna esclusa. Un ancoraggio di identificatore assume anche un tipo, come `lei` o `email_address`. I valori di uno stesso tipo corrispondono esattamente tra le fonti. Scegliete un tipo noto, oppure digitatene uno nuovo per crearlo. Una colonna intera accetta solo un tipo di codice numerico.

Una colonna che è una chiave esterna verso la riga dell'hub della stessa entità non assume alcun ruolo. La pagina dell'entità la elenca come riferimento, tramite la relazione che porta la chiave.

### Colonne alias {: #alias-columns }

Un ancoraggio alias contiene altri nomi del nome nella stessa riga. Ogni alias viene normalizzato dalle regole di nome dell'entità e confrontato come un nome.

- Una colonna di array di testo viene letta come elenco: ogni elemento è un alias.
- Una colonna di testo accetta un separatore facoltativo. Ogni valore viene diviso su quel testo esatto, ogni parte viene ripulita dagli spazi e le parti vuote vengono scartate. Senza separatore, ogni valore è un alias.

Quando una tabella separata abbina ogni alias al nome che rappresenta, usate invece **Aggiungi elenco di alias** nel modulo di modifica dell'entità. Scegliete la colonna canonica e la colonna degli alias e, facoltativamente, una colonna di punteggio con una soglia. Le sue righe forniscono solo alias e non sono mai record dell'entità.

### Suggerimenti di alias {: #alias-suggestions }

La scheda **Revisione degli alias** della pagina Entità elenca i nomi che potrebbero essere altri nomi di un'entità, dal punteggio migliore. Provisa li suggerisce e non ne applica nessuno. Provengono da tre fonti:

- il nome di una riga di origine che l'abbinamento approssimato ha valutato rispetto al nome di un altro record;
- un nome trovato dalla scansione del testo che è vicino al nome di un record, quando il suo tipo [si risolve rispetto a](#resolve-against) l'entità;
- un alias che le colonne di alias dell'entità associano a due nomi diversi.

Il punteggio è la media geometrica dei segnali alla base del suggerimento, quindi un solo segnale debole lo abbassa. Puntate il punteggio per vederli.

**Accetta** rende il nome un alias del nome canonico che scegliete, come se l'aveste digitato. Da quel momento lo scanner del testo cerca anche quello. **Rifiuta** chiede un motivo e lo rende un nome che non corrisponde mai all'entità, da nessuna parte, così non viene più suggerito. Per annullare l'una o l'altra cosa, rimuovete il nome dagli alias dell'entità.

Gli steward del dominio Entità decidono i suggerimenti. Un nome visto solo in domini che non potete leggere viene contato e non mostrato.

### Impostazioni dell'entità {: #entity-settings }

Un'entità non è un oggetto separato. È un termine marcato come entità. Qualsiasi termine può esserlo, che sia una classe, una proprietà o un concetto.

Le impostazioni dell'entità del termine contengono il tipo dell'entità, i ruoli di ancoraggio, la fonte autorevole, gli alias e gli alias negativi, le regole di normalizzazione, le soglie e l'opzione chiusa. Sono memorizzate e versionate con il termine, esportate con esso e lo accompagnano nei rami di ambiente e nei pacchetti demo. In `config.yaml` si trovano sotto la chiave `entity:` del termine. Ritirare o eliminare un termine porta via con sé le sue impostazioni dell'entità.

#### Entità risolte e con chiave {: #resolved-and-keyed-entities }

Un termine diventa un'entità non appena ha almeno un ancoraggio di nome o di identificatore. Quella è un'entità **risolta**: Provisa abbina i record tra le fonti su quei valori, una riga dell'hub per ogni cosa distinta del mondo reale.

Un'entità **con chiave** non ha identificatore. Lo steward designa una fonte come autorevole; la sua chiave primaria diventa l'identità dell'entità, una riga dell'hub per ogni riga della fonte autorevole, senza alcun passo di abbinamento tra fonti. Un'altra fonte si unisce a un'entità con chiave solo tramite una relazione di identità con la tabella autorevole, o tramite un nome o un identificatore uguale a quello di una delle sue righe. Le entità con chiave ottengono archi di entità dalle relazioni di tabella come qualsiasi entità risolta.

Stato del contesto conta le entità con chiave separatamente e non le segnala mai come non risolte o sospette.

### Golden record {: #golden-records }

Ogni entità ha un golden record, `<entity>__golden`, nel dominio Entità. È una vista dell'hub e della tabella dei valori, quindi non memorizza nulla e mostra sempre le loro righe attuali. Un attributo aggiunto all'entità diventa una colonna al successivo aggiornamento. Se due dei valori di un'entità prendessero lo stesso nome di colonna, l'entità non ha golden record finché uno dei due non viene rinominato, e il log del server nomina l'entità e la colonna.

Ogni tabella di origine dell'entità ha una relazione con il golden record tramite la tabella dei collegamenti del suo dominio, e l'hub ne ha una su `hub_key`. Ognuna prende il nome dalla vista, come `IS_COMPANY_GOLDEN`, e ha la sua inversa. [Relazioni con il golden record](entity-resolution.md#relationships-to-the-golden-record) le mostra in una query.

Un dominio adotta i record di un'entità come golden record materializzandoli in una vista di sua proprietà. Aprite l'entità, scegliete **Adotta come golden record** sotto **Golden record**, e indicate il dominio che adotta, il nome della vista e il suo intervallo di aggiornamento in secondi. Gli schemi a stella, i prodotti e i report di quel dominio usano la vista. Nulla viene riscritto nelle fonti.

Entrambe le viste hanno una riga per ogni record dell'entità in servizio. I record esclusi e ritirati restano fuori. Le loro colonne sono:

- `hub_key`, la chiave del record e la chiave primaria della vista;
- `display_name`;
- `aliases`, i nomi normalizzati che le sue fonti portano, uniti da `; `;
- `sources`, le tabelle con una riga abbinata a esso, unite da `, `;
- una colonna per tipo di identificatore, come `lei`;
- una colonna per attributo, con il suo valore superstite;
- `authoritative_key`, per un'entità con chiave.

Ogni colonna è testo. Le colonne di una vista adottata vengono fissate alla sua creazione, quindi un attributo aggiunto in seguito all'entità si aggiunge alla vista modificandola.

L'adozione collega anche la vista alle tabelle di origine e all'hub dell'entità, in entrambe le direzioni. Le relazioni prendono il nome dalla vista, preceduto dal nome del dominio quando un'entità o il suo golden record usa già quel nome. La pagina dell'entità elenca quelle che potete leggere.

La vista registra la scelta: l'entità da cui è stata creata, chi l'ha creata e quando, accanto al suo intervallo di aggiornamento. La pagina dell'entità elenca ogni vista creata da essa e conta quelle nei domini che non potete leggere. Modificare la vista conserva questa registrazione finché resta materializzata. In `config.yaml` è la chiave `golden_record:` della tabella.

Vi servono l'accesso al dominio Entità e il diritto di creare una vista nel dominio che adotta. L'entità deve essere stata aggiornata almeno una volta. Un nome già in uso viene rifiutato.

### Scansione del testo {: #text-scanning }

Provisa legge la prosa alla ricerca di entità. Un modello linguistico statistico (spaCy) trova nel testo i nomi di persone, organizzazioni, luoghi e altre cose, e ogni nome diventa una riga di un'entità integrata come **Persona (dal testo)**. Non c'è niente da creare prima. Scegliete che cosa accade a ogni tipo e dove viene eseguito il modello.

Vengono lette solo le colonne con tag. Mettete il tag `natural_language` su una colonna di testo, oppure lasciate che il sistema lo faccia per la colonna `body` di una tabella di documenti della biblioteca. Un tag semplice cerca nella colonna ogni entità, termine del glossario e nome registrato di tabella e colonna. `natural_language:customer,vendor` lo restringe alle entità e ai termini che nominate.

#### Identificatori nel testo {: #identifiers-in-text }

Se un record contiene un identificatore, come un LEI, un CIK, un codice fiscale o un simbolo di borsa, la scansione collega al record ogni testo che contiene quell'identificatore. Il testo non deve nominare il record. Per questo non serve alcun modello linguistico. Vengono lette le colonne che avete confermato come identificatori di un'entità.

Maiuscole e minuscole, spazi e punteggiatura vengono ignorati, quindi `94-2404110` e `942404110` sono lo stesso identificatore. Un CIK corrisponde anche senza gli zeri iniziali.

| Identificatore | Corrisponde |
| --- | --- |
| Un indirizzo e-mail, oppure otto o più caratteri che mescolano lettere e cifre, come un LEI o una partita IVA | Ovunque nel testo |
| Solo cifre, oppure un codice breve | Subito dopo il suo tipo: `CIK 320193`, `EIN: 94-2404110`, `DUNS 060704780` |
| Un simbolo di borsa, in maiuscolo | Subito dopo la parola "ticker", una borsa o un segno di dollaro: `NASDAQ: AAPL`, `$AAPL` |

Provisa conosce i nomi consueti dei tipi comuni. Un tipo a cui date voi il nome viene riconosciuto con quel nome: un valore di `supplier_code` corrisponde dopo "supplier code".

Un identificatore che nessun record contiene non viene collegato a niente e non crea alcun record.

#### Mantenere il testo ricercabile {: #keeping-the-text-searchable }

Lo stesso tag rende una colonna ricercabile per significato. Provisa ne incorpora il testo in background, a partire da quando mettete il tag, e nel frattempo potete continuare a lavorare. La tabella ha bisogno di una chiave primaria.

Ogni 15 minuti Provisa legge le righe nuove o modificate. Il modo in cui trova una riga modificata dipende da ciò che la tabella gli dice:

| Che cosa ha la tabella | Quali modifiche vengono trovate |
| --- | --- |
| Eventi di modifica che portano la riga (Kafka, Debezium) | Ogni riga nominata dagli eventi |
| Una colonna con tag `nl_timestamp` | Ogni riga con un'ora in quella colonna successiva all'ultima letta |
| Una colonna watermark e nessun tag `nl_timestamp` | Ogni riga con un'ora successiva nella colonna watermark |
| Nessuna di queste | Nessuna fino a un controllo completo. Le righe nuove vengono comunque trovate, tramite le loro chiavi |

Mettete `nl_timestamp` sulla colonna che indica quando è cambiato l'ultima volta il testo di una riga. Accetta una colonna di data e ora (`timestamp` o `timestamptz`), e una tabella ne ha al massimo una. La vostra applicazione deve impostare la colonna a ogni modifica: un testo modificato senza una nuova ora viene trovato solo da un controllo completo. Il tag riguarda solo l'incorporamento. La copia della tabella continua ad aggiornarsi in base alla sua colonna watermark.

A una colonna con tag si può dare in seguito un altro tipo, da parte vostra o della sua fonte. Il tag resta, ma la colonna non dice più quando un testo è cambiato, quindi le modifiche attendono un controllo completo e lo stato di incorporamento della colonna nomina la colonna. Ridatele un tipo di data e ora, oppure spostate il tag.

Un controllo completo legge ogni testo della tabella e incorpora ciò che differisce. Eseguitelo con il comando `provisa.check_embeddings` e l'id della tabella. Per controllare regolarmente una tabella, create un trigger che richiami lo stesso comando con la pianificazione che volete.

Le righe eliminate vengono ripulite a parte, una volta al giorno, confrontando le chiavi. Una riga eliminata può quindi restare negli incorporamenti fino a un giorno. Lo stesso confronto trova ogni riga nuova sfuggita a un aggiornamento precedente. Se la tabella non può essere letta, o non restituisce alcun testo, non viene rimosso nulla e lo stato della colonna ne indica il motivo. Una riga che la vostra colonna di eliminazione logica marca come eliminata perde il suo incorporamento prima, al primo aggiornamento che legge la modifica.

Le impostazioni si trovano nella pagina Entità sotto **Scansione del testo**. Chiunque raggiunga il dominio Entità può leggerle, e gli amministratori dell'organizzazione le salvano.

#### Gestione {: #handling }

Ogni tipo ha una gestione.

| Gestione | Che cosa accade a un nome trovato dal modello |
| --- | --- |
| **Aggiungi** | Viene aggiunto subito, marcato come trovato dal modello, e la sua menzione si collega con la confidenza del modello. Un nome che potrebbe essere uno di più vostre entità attende invece nella scheda **Nomi trovati**. |
| **Revisione** | Attende nella scheda **Nomi trovati** della pagina Entità, con la scelta prevista suggerita. |
| **Ignora** | Nessuna menzione viene conservata. |

La gestione si applica a un nome che non corrisponde a nulla. Un nome che corrisponde a una riga o a un alias vi si collega senza revisione.

Organizzazione, persona, luogo e prodotto partono da Aggiungi. Nazionalità o gruppo, evento, opera d'arte, legge e lingua partono da Ignora. Date, importi e altri numeri non vengono mai offerti. Un tag ristretto ad alcune entità usa solo i tipi di cui nomina l'entità di testo, o l'entità rispetto a cui si risolvono.

#### Risolvere rispetto a {: #resolve-against }

Un tipo può anche risolversi rispetto alle vostre entità basate su tabelle, elencate in ordine. Organizzazione rispetto a `company` è il caso consueto. Un nome che corrisponde a un valore o a un alias di un'entità elencata si collega alla sua riga. Un nome può essere una riga di più entità, come una veterinaria che è anche cliente, e si collega a ciascuna.

Che cosa accade a un nome che non corrisponde a nessuna dipende dall'elenco:

| L'elenco | Aggiungi | Revisione |
| --- | --- | --- |
| Un'entità, aperta | Il nome diventa una riga di quell'entità | Attende, con quell'entità suggerita |
| Più entità, almeno una aperta | Attende, senza suggerimento | Attende, senza suggerimento |
| Vuoto, o tutte le entità chiuse | Il nome diventa una riga dell'entità di testo | Attende, con l'entità di testo suggerita |

L'ordine decide quale entità viene offerta per prima nella revisione. Un tipo impostato su Ignora non ha nulla da risolvere.

Quando cambiate un tipo in **Aggiungi**, o ne cambiate l'elenco, la scansione successiva applica questa tabella ai nomi che nessuno steward ha deciso, sia quelli in attesa sia quelli aggiunti prima. Un cambio in **Revisione** rimanda indietro solo i nomi che erano stati aggiunti all'entità di testo e che ora sono attesi in un'altra, o potrebbero essere in più di una. Un nome deciso da uno steward resta come è stato deciso.

#### Nomi trovati {: #found-names }

La scheda **Nomi trovati** elenca ogni nome trovato, prima quelli in attesa. Uno steward del dominio Entità seleziona i nomi e sceglie una di queste opzioni:

| Scelta | Che cosa diventa il nome |
| --- | --- |
| **Accetta suggerimenti** | Ciò che suggerisce la colonna **Si risolve in** |
| **Aggiungi a…** | Una riga di ogni entità aperta che scegliete |
| **Alias di…** | Un altro nome di una riga esistente, in un'entità elencata, aperta o chiusa, o nell'entità di testo stessa |
| **Mantieni come suo tipo** | Una riga dell'entità di testo |
| **Rifiuta** | Niente. Non viene più aggiunto |

La decisione vale per i documenti successivi: la scansione seguente collega le menzioni del nome, e così ogni scansione dopo di essa. Un nome già deciso può essere deciso di nuovo. Rendere i nomi dell'entità di testo alias l'uno dell'altro riunisce le grafie di una persona in un'unica riga.

Un nome aggiunto a un'entità viene mostrato solo ai lettori che possono leggere le colonne di testo da cui proviene.

#### Menzioni {: #mentions }

Una riga il cui testo è stato scansionato è collegata a ogni record di entità che il testo nomina. La riga non deve essere essa stessa un record di entità: una richiesta il cui messaggio nomina un animale raggiunge quell'animale. La relazione passa per la tabella dei collegamenti di entità del dominio e compare nella pagina Relazioni, marcata come generata. In Cypher è `MENTIONS` dalla riga al record, e `MENTIONED_IN` dal record a ogni riga che lo nomina. Quando un dominio ha adottato i golden record dell'entità, la riga raggiunge il record adottato allo stesso modo, così il dominio vede le sue menzioni senza il dominio Entità. Lo `score` dell'abbinamento ne è una proprietà.

Quando le righe sono esse stesse record di un'entità, come i documenti, ogni menzione collega anche i due record. Quel collegamento è un arco di entità di tipo `MENTIONS`, dal documento al record che nomina. Viene servito come gli altri archi di entità: in SQL e GraphQL, in Cypher e nel grafo dei record. Porta il punto del testo in cui si trova il nome (`span`), come vi è scritto (`spelling`) e lo `score` dell'abbinamento.

`MENTIONS` è riservato. Non proviene da alcuna relazione di tabella né da alcun arco di termine, e una menzione non propone mai un arco di termine.

#### Posizionamento e budget {: #placement-and-budget }

**Posizionamento** indica dove viene eseguito il modello. **Server Provisa** lo esegue nel processo Provisa. **Worker remoto associato** lo colloca su un worker.

**Budget** è il numero di testi che lo scanner rilegge in un ciclo, un numero intero di almeno 1. Ogni ciclo ruota tra le colonne con tag, così un corpus grande viene coperto in più cicli. Il budget parte da 200 per il server e da 5000 per il worker remoto.

**Minuti tra le scansioni** indica ogni quanto parte un ciclo, un numero intero da 1 a 525600 (un anno). Il valore iniziale è 5. Un nuovo valore ha effetto quando lo salvate, e cambiarlo non fa mai scansionare di nuovo un testo. La pagina **Trigger** elenca la scansione con il suo intervallo, quando è stata eseguita l'ultima volta e com'è finita, e quando sarà eseguita la prossima. Lì è in sola lettura: l'intervallo si cambia qui.

**Scansiona ora**, nella pagina Entità, scansiona tutti insieme gli elementi con tag, fuori dal budget. La riga di stato accanto riporta l'avanzamento dello scanner.

Un'impostazione che nomina un tipo di valore, un tipo, una gestione o un posizionamento sconosciuti, un'entità non basata su tabelle, un budget inferiore a 1 o un intervallo fuori dai suoi limiti viene rifiutata con il motivo.

### Tipi di relazione {: #relationship-kinds }

Ogni relazione registrata ha un tipo. Provisa ne suggerisce uno in base alla cardinalità della relazione. Uno steward lo conferma o lo modifica con lo stesso diritto della relazione stessa.

| Tipo | Che cosa indica | Inferenza |
| --- | --- | --- |
| **Identità** | La colonna che fa riferimento nomina la stessa cosa della colonna referenziata. Una tabella di corrispondenza, una mappatura di uguaglianza o una chiave esterna in cui la riga che fa riferimento _è_ quell'entità. | Equivalenza: simmetrica e transitiva. Una catena di relazioni di identità nomina una sola cosa. La pianificazione delle query e il linguaggio naturale trattano la join come un unico soggetto. |
| **Riferimento** | Molti a uno sulla chiave della tabella referenziata; la riga referenziata descrive un valore della riga che fa riferimento. Una tabella dei codici di stato, una tabella di riferimento dei paesi. | Le colonne della riga referenziata diventano attributi dell'entità che fa riferimento; la join non moltiplica mai le righe. |
| **Gerarchica** | Il lato uno è il genitore e il lato molti è il figlio, in qualunque verso sia dichiarata la chiave esterna. Le gerarchie molti a molti si appoggiano a una tabella di giunzione. Ogni gerarchia è transitiva e aciclica; le gerarchie molti a uno hanno inoltre un solo genitore. | Antenati e discendenti a qualsiasi profondità. Una relazione uno a uno non può essere gerarchica e viene rifiutata per nome. |
| **Correlata** | Due cose diverse, senza implicazioni strutturali oltre all'arco. | Niente oltre alla join stessa. |

La cardinalità indica a Provisa quale tipo suggerire. Una colonna che fa riferimento uno a uno propone identità: le righe descrivono la stessa cosa in due posti. Una colonna molti a uno, una self-join e ogni proposta di giunzione o di dimensione condivisa suggeriscono correlata o gerarchica. La scoperta propone sempre un tipo; a ogni relazione esistente senza tipo viene assegnato all'avvio il suo tipo suggerito, non confermato.

I controlli sul tipo vengono eseguiti quando aprite Stato del contesto e secondo una pianificazione. Cercano relazioni il cui tipo è in conflitto con i dati: una chiave di riferimento che si ripete o manca, una gerarchia con cicli o un figlio con due genitori in una gerarchia molti a uno, e relazioni di tabella con lo stesso nome che non concordano sul tipo. Ogni rilievo nomina la relazione.

#### Archi di termine proposti dai tipi di relazione {: #term-edges-proposed-from-relationship-kinds }

Una relazione di tabella gerarchica o di riferimento tra due tabelle ancorate propone un arco di glossario tra i loro termini. Il tipo decide il tipo di arco:

| Tipo | Arco proposto |
| --- | --- |
| Gerarchica | `PART_OF`: il termine del lato uno è il tutto |
| Riferimento | `VALID_VALUE_OF` |
| Correlata | Nessuno. La pagina del termine elenca la relazione stessa |
| Identità | Nessuno: si risolve in un unico soggetto |

Per quante relazioni di tabella esprimano la stessa coppia, i due termini condividono un solo arco per tipo. Uno steward conferma o rifiuta la proposta nell'elenco degli archi del termine; la conferma registra chi ha deciso e quando. Uno steward non sceglie mai un tipo di arco di termine per una singola relazione di tabella: lo fa il tipo di relazione.

`RELATED_TO` è fatto perché lo dichiari una persona, o perché lo porti un'importazione. Nessuna relazione di tabella lo propone.

#### Relazioni di tabella nella pagina di un termine {: #table-relationships-on-a-terms-page }

La sezione **Relazioni** di un termine elenca anche le relazioni a cui partecipano le sue tabelle, marcate **Dai dati**. Ognuna mostra il proprio nome e la tabella o la junction da cui proviene: `pet TREATED_BY vet, from pet_visits`. Non c'è niente da approvare. Vedete una relazione quando potete leggere ogni tabella che la sottende, junction compresa.

#### Mappa delle entità {: #entity-map }

La mappa delle entità è l'ERD nella vista **Entità**. **Visualizza ERD**, nella pagina Entità, la apre, limitata all'entità aperta se ce n'è una. L'ERD delle pagine Tabelle, Relazioni e Schema ha lo stesso selettore **Tabelle** ed **Entità**, e ogni pagina ricorda la propria scelta.

Ogni entità è un riquadro che rappresenta tutte le tabelle le cui righe sono quell'entità, da qualunque origine o dominio provengano. Il pulsante sul riquadro lo espande nelle sue tabelle e lo comprime di nuovo. Una tabella che fa solo riferimento a un'entità, come un ordine con la chiave di un cliente, resta una tabella, disegnata con il solo contorno e unita al riquadro da una linea tratteggiata. Una tabella che non appartiene a nessuna entità è disegnata come sempre.

Le linee sono le relazioni tra tabelle, disegnate dal riquadro e con il nome della relazione. Più relazioni con lo stesso nome tra gli stessi due riquadri sono una sola linea con il loro numero. Una tabella di giunzione è ripiegata nella sua linea, e scegliendo la linea si vedono la tabella di giunzione e le sue colonne. Un arco tra termini, da solo, non disegna alcuna linea. Si vedono solo le tabelle che si possono leggere.

La mappa è lo schema delle entità. Per vedere un singolo record, scegliere un'entità e usare **Cerca un record** nel suo pannello, come descrive [Trovare e controllare un record](entity-resolution.md#find-and-check-a-record).

## Come si ricavano i termini {: #how-terms-are-derived }

Provisa crea automaticamente un termine in bozza da ogni nome di colonna, con una regola di normalizzazione deterministica: uniformazione di maiuscole e minuscole, scomposizione su separatori e camelCase, espansione delle abbreviazioni e rimozione dei token sostitutivi finali.

**L'espansione delle abbreviazioni** associa le abbreviazioni aziendali comuni alla forma completa: `cust` → `customer`, `txn` → `transaction`, `qty` → `quantity` e così via. Sia `id` sia `key` si espandono in `identifier`. La tabella è fissa e prudente. Le abbreviazioni ambigue come `st`, `min` e `no` restano come sono, così che nulla venga indovinato male.

**La rimozione dei token sostitutivi** toglie un token finale `identifier`, `code`, `index` o `reference`. Una colonna chiamata `cust_id` non nomina l'identificativo in sé; nomina un cliente tramite un valore sostitutivo. Togliendo il sostitutivo, `cust_id` e `customerId` finiscono entrambe sul termine `customer`. Si tolgono solo token finali, e mai l'ultimo rimasto, così una colonna `id` da sola si espande in `identifier` e resta lì.

**La deduplicazione** è lo scopo. La regola è deterministica, quindi `cust_id`, `customerId` e `CUSTOMER_KEY` producono tutte `customer`. Ogni colonna riceve un riferimento su quell'unico termine, e la cura ha un solo punto in cui aggiungere la definizione invece di tre.

Le colonne di chiave saltano questa regola. I loro riferimenti vanno a una classe, come descritto sopra.

### Frasi generiche {: #generic-phrases }

Alcune frasi normalizzate sono troppo generiche per essere un concetto a sé. Una colonna `name`, `date` o `identifier` da sola nomina un attributo del concetto della sua tabella, che non esiste fuori da quella tabella. I dipendenti hanno nomi e i prodotti hanno nomi, ma non sono la stessa cosa.

Quando una frase rientra nell'insieme generico e c'è un contesto di tabella disponibile, il termine si qualifica come `<table concept> <phrase>`: `employees.first_name` si normalizza in `employee first name`.

L'insieme generico comprende sostantivi di attributo (`name`, `date`, `status`, `type`, `amount`, `quantity`), frasi da traccia di audit (`created_at`, `modified_by`, `submitted_timestamp`) e poche altre che compaiono in quasi ogni tabella.

### I termini seguono il nome di business {: #terms-follow-the-business-name }

Un termine ricavato segue il **nome di business** della colonna: il suo alias, se il modellatore ne ha impostato uno, altrimenti il suo nome fisico. Quando `usr_nm` ha l'alias `user name`, il termine ricavato è `user name`, dove espandere `usr_nm` avrebbe potuto dare `user number`.

Dare un alias alla colonna è la correzione più forte. Un alias arriva a ogni superficie che legge la colonna (SQL, GraphQL, client IA, il catalogo), così il modello si descrive correttamente ovunque. Rinominare il termine corregge una voce di catalogo e lascia la colonna come `usr_nm` per il lettore successivo. Date prima un alias alla colonna, e rinominate il termine solo quando il nome della colonna è giusto e il vocabolario no.

Cambiare l'alias di una colonna ricava di nuovo il suo termine in bozza, così l'ontologia segue il modello e non chiede mai due volte la stessa correzione. Dopo che un curatore ha aggiunto a un termine una definizione, una relazione, un esperto o un tag, una modifica dell'alias lascia la colonna dov'è, perché quel lavoro è del curatore e resta.

### Nomi di tabella di percorso d'accesso {: #access-path-table-names }

Alcuni nomi di tabella descrivono un percorso d'accesso invece di un concetto: `user_by_name` è un utente raggiunto tramite una ricerca per nome, non un tipo di entità a parte. Quando Provisa ricava il concetto di una tabella, taglia il nome al connettivo, così `user_by_name` diventa `user` e `orders_by_customer` diventa `order`.

Senza il taglio, `user_by_name` proporrebbe una classe `user name` in conflitto con l'attributo reale `users.name`. Il taglio vale solo per i concetti di tabella. In un nome di colonna, `by` fa parte del sostantivo composto, così `pet_by_name` e `pet_name` si normalizzano nello stesso termine, `pet name`.

## Perché approvazione e ancoraggio contano {: #why-approval-and-grounding-matter }

L'IA e altra automazione trovano i dati su cui operano attraverso l'ontologia, e la citano. L'IA parte da un termine che una persona ha approvato. Segue un percorso fino a dati di cui può vedere l'affidabilità, ancorati o ancora in attesa di un'approvazione. Arriva a tabelle e colonne che legge con i permessi, le regole di riga e le maschere del suo ruolo. Ogni passo di quel percorso ha un nome che l'IA può mettere in una citazione.

Quindi due fatti su un termine decidono che cosa l'IA può farne. Le persone impostano il suo **stato**. Provisa calcola il suo **ancoraggio**. La pagina li mostra come due chip separati, e voi filtrate su ciascuno.

## Stato {: #status }

Una persona imposta lo stato di un termine. Ne ha uno alla volta.

| Stato | Significato | Come ci arriva |
| --- | --- | --- |
| **Bozza** | Non ancora approvato. | Ogni termine ricavato parte da qui, come ogni termine che create. |
| **Approvato** | La scelta di uno steward: questo è vocabolario con cui lavorare. | Uno steward lo approva. L'approvazione richiede una definizione. |
| **Deprecato** | In uscita. | Un curatore depreca un termine approvato, oppure un termine curato perde la sua ultima colonna. |
| **Ritirato** | Fuori servizio, conservato come traccia. | Un curatore lo ritira e nomina un successore. |

Una definizione da sola non approva nulla. Approvate un termine quando la sua definizione dice che cosa il business intende con esso.

## Ancoraggio {: #grounding }

L'ancoraggio dice se un termine raggiunge dati. Nessuno lo imposta. Provisa lo ricava dalle relazioni del termine ogni volta che il grafo cambia.

L'ancoraggio di un termine guarda in basso lungo i suoi percorsi verso i dati. Un percorso va dal termine, attraverso le sue relazioni, fino al primo termine che contiene una colonna o una tabella, il termine all'estremo dei dati, che detiene il legame. Contano solo i termini strettamente tra i due estremi. Il termine stesso non conta mai contro il proprio ancoraggio, e nemmeno ciò che sta sopra di lui.

| Ancoraggio | Marcatura | Significato |
| --- | --- | --- |
| **Ancorato** | icona ⏚ verde | Qualche percorso verso il basso non ha termini in bozza tra il termine e l'estremo dei dati. |
| **Ancorato · tramite una bozza** | icona ⏚ attenuata | Ogni percorso verso il basso ha un termine in bozza nel mezzo. Passate il mouse sull'icona: dice «Raggiunge dati, ma solo tramite termini non ancora approvati». |
| **Non ancorato** | nessuno | Nessun percorso raggiunge dati. |

L'icona è il simbolo elettrico della terra. Compare accanto a **Ancoraggio** nel pannello di un termine, prima del nome del termine nei grafi e nella legenda del grafo. Mentre un termine è aperto, l'elenco ristretto dei termini la mostra dopo il nome di ogni concetto. Una classe o una proprietà contiene dati propri, quindi l'elenco omette l'icona per esse. Senza termini aperti, la colonna **Ancorato a** dell'elenco lo dice a parole. Il testo al passaggio del mouse di un termine ancorato dice fin dove arriva, per esempio «Ancorato: raggiunge dati in 3 colonne»; un lettore di schermo legge le stesse parole.

Alcuni casi seguono direttamente dalla regola:

- Un concetto in bozza che state scrivendo sopra una catena approvata è ancorato. Il suo chip di stato dice ancora Bozza, e i termini sotto non cambiano.
- Un termine ricavato da una colonna è una bozza all'estremo dei dati. Non mette mai in attesa la catena sopra di lui.
- Un termine in bozza a metà dell'unico percorso rende ⏚ attenuato ogni termine sopra. Approvare quell'unica bozza li ancora.
- Basta un secondo percorso pulito. Una bozza accanto non cambia nulla.
- I termini deprecati e ritirati spezzano la catena. Un termine il cui unico percorso passava per uno di essi smette di essere ancorato, e i suoi chip e filtri lo dicono.

## Che cosa vede l'IA {: #what-an-agent-sees }

La ricerca di termini MCP, il vocabolario di SPARQL e ogni altra superficie per l'IA le mostrano la stessa porzione dell'ontologia:

- un termine approvato su un percorso verso i dati;
- un termine in bozza definito su un percorso verso i dati che contiene almeno un termine approvato, marcato come bozza;
- un termine non definito su un percorso del genere solo come passo anonimo, senza nome né definizione. Ogni passo resta distinto, così la forma del percorso non cambia.

Nient'altro raggiunge l'IA. Una catena senza termini approvati resta nascosta, come i termini che non raggiungono dati e i termini deprecati o ritirati. Le persone vedono ogni termine nella pagina Ontologia, con stato e ancoraggio.

Ogni risultato di ricerca porta lo stato e l'ancoraggio del termine, le sue colonne e tabelle, i suoi esperti e i suoi percorsi verso i dati. Ogni passo di un percorso è un termine con nome o un passo anonimo, e l'estremo dei dati elenca ciò a cui è legato. È quel percorso che l'IA segue e cita.

### Deprecare un termine {: #deprecating-a-term }

Deprecate un termine approvato quando è in uscita. Fornite un motivo, obbligatorio, e facoltativamente una data di ritiro prevista, oggi o più avanti. In quella data lo scheduler lo ritira. Un termine deprecato spezza la catena che passa per lui dal momento in cui lo deprecate, quindi conviene leggere prima l'anteprima dell'impatto.

Un termine il cui ritiro è scaduto e che contiene ancora colonne o tabelle non può essere ritirato per data, perché solo un successore può prenderle. Aspetta, e **Da rivedere** lo elenca come *ritiro bloccato* finché non lo ritirate con un successore.

Un termine curato che perde la sua ultima colonna viene deprecato automaticamente e conservato. Esce dal servizio, mantiene il contenuto fornito dai suoi editor e ritorna se la stessa colonna ricompare. Un termine non curato senza più colonne viene rimosso.

### Ritirare un termine {: #retiring-a-term }

Ritirare un termine sposta tutto ciò che gli è collegato su un **successore**, poi lo mette fuori servizio.

- Le colonne di una proprietà passano al successore. Deve essere una proprietà o un concetto.
- Le tabelle di una classe passano al successore, e le loro chiavi le seguono. Deve essere una classe o un concetto.
- Un concetto non contiene nulla, quindi il suo successore è facoltativo.

Il ritiro richiede un motivo, e scrive un arco `REPLACES` dal successore al termine ritirato. Il termine ritirato resta come traccia inerte: la sua definizione, i tag, le relazioni, gli esperti e il motivo. Non conduce nulla. Il successore mantiene il proprio stato; un ritiro non lo approva mai.

Poiché le sue colonne ora appartengono al successore, il pannello di un termine ritirato mostra a che cosa **si applicava per ultimo**: le sue colonne e tabelle come il modello le aveva nel commit precedente al ritiro. Il pannello rimanda anche al termine che lo sostituisce.

### Ripristinare un termine {: #restoring-a-term }

**Ripristina** annulla ciò che un curatore ha affermato. Un termine deprecato torna approvato. Un termine ritirato torna come concetto vuoto e in bozza, perché le sue colonne sono andate al successore, e il suo arco `REPLACES` viene rimosso.

### Che cosa rende curato un termine {: #what-makes-a-term-curated }

Un termine nato dalla normalizzazione delle colonne parte vuoto. Diventa curato quando ha uno qualsiasi di questi:

- una definizione salvata
- un arco di relazione
- un esperto della materia assegnato
- un tag, come `pii`
- un ritiro

I termini curati si conservano quando le loro colonne se ne vanno. La sincronizzazione non ricava mai altrove le colonne di un termine curato.

## Risincronizzare dalle tabelle {: #re-syncing-from-tables }

Ogni volta che una tabella viene salvata o ricaricata, Provisa riconcilia le colonne di quella tabella con l'ontologia. Le nuove colonne creano o collegano termini, le colonne sparite lasciano i loro riferimenti, e ogni termine rimasto senza riferimenti viene rimosso o deprecato secondo la regola sopra. Le colonne di chiave vanno alla loro classe, e una tabella con chiave senza classe ne propone una.

Si ricavano di nuovo solo i termini non curati. Se date un alias a una colonna e il suo termine in bozza cambia, la colonna passa al nuovo termine. Se il termine è curato, la colonna resta, perché una modifica dell'alias non prevale sulla scelta di un curatore.

Quando rimuovere un termine lascerebbe un concetto senza percorso verso i dati, Provisa depreca invece quel termine, così la struttura che avete costruito sopravvive finché non la ricollegate.

## Relazioni {: #relationships }

I termini si collegano ad altri termini tramite archi tipizzati.

| Tipo | Significato |
| --- | --- |
| `KIND_OF` | Il termine di origine è un tipo del termine di destinazione. |
| `PART_OF` | Il termine di origine è un componente del termine di destinazione. |
| `SYNONYM_OF` | I due termini sono intercambiabili in questo dominio. |
| `RELATED_TO` | Due argomenti distinti che vanno insieme, quando nessun altro tipo è adatto. Tiene un posto e non ancora. |
| `VALID_VALUE_OF` | L'origine è un valore ammesso dell'enumerazione o del dominio di destinazione. |
| `DERIVED_FROM` | L'origine è calcolata o tratta dalla destinazione. |
| `REPLACES` | L'origine sostituisce la destinazione. Ritirare un termine ne scrive uno dal suo successore. |
| `PREFERRED_TERM_FOR` | L'origine è il termine preferito rispetto alla destinazione sconsigliata. |
| `TRANSLATION_OF` | L'origine è una traduzione della destinazione in una lingua o impostazione locale. |
| `ANTONYM_OF` | L'origine è l'opposto semantico della destinazione. |

Le relazioni sono orientate. La UI mostra sia gli archi in uscita (questo termine → un altro) sia quelli in entrata (un altro termine → questo termine), ed etichetta ogni direzione con la propria frase in linguaggio semplice.

Gli archi stanno in una tabella associativa dichiarata come relazione di giunzione. La sua colonna del tipo di relazione è il discriminatore, così ogni tipo sopra è un tipo di relazione Cypher distinto tra due nodi termine. Nulla di tutto questo è specifico dell'ontologia: è dichiarata come dichiarereste una giunzione sulle vostre tabelle, e lo stesso codice la legge.

## Costruire un glossario che ancora {: #building-a-glossary-that-grounds }

Un termine aiuta l'IA solo quando è ancorato, cioè quando un percorso di relazioni porta da lui a una colonna o a una tabella. L'IA vede solo i termini su percorsi del genere, come descrive [Che cosa vede l'IA](#what-an-agent-sees). Un termine ancorato vi dice dove stanno i suoi dati. Uno non ancorato nomina un'idea e vi lascia cercare i dati da soli.

I tipi di relazione che scegliete decidono se quel percorso esiste. L'ancoraggio scende da un termine più ampio a uno più ristretto. `revenue` raggiunge dati perché `order amount` ne fa parte e `order amount` contiene una colonna. Non risale mai, quindi `order amount` non guadagna nulla dall'essere parte di `revenue`.

### Verificate ogni tipo prima di sceglierlo {: #test-each-type-before-you-pick-it }

Leggete un arco con X come il termine da cui parte e Y come il termine a cui punta. Poi applicate le verifiche in quest'ordine e tenete la prima che riesce.

| Tipo | Verifica | Esempio | Che cosa ancora |
| --- | --- | --- | --- |
| **Tipo di** | Ogni X è un Y. | Ogni cliente aziendale è un cliente. | Y raggiunge i dati di X. |
| **Parte di** | Un Y ha un X. | Un ordine ha un importo dell'ordine. | Y raggiunge i dati di X. |
| **Valore valido di** | X è uno dei valori ammessi di Y. | Platino è un livello cliente. | Y raggiunge i dati di X. |
| **Sinonimo di** | X e Y significano la stessa cosa. | Cliente e acquirente. | Ciascuno raggiunge i dati dell'altro. |
| **Correlato a** | X e Y sono argomenti distinti che vanno insieme, e nessuno è un tipo, una parte o un valore dell'altro. | La torta e le candeline. | Niente. |

Derivato da, Sostituisce, Termine preferito per, Traduzione di e Contrario di registrano ciascuno un fatto su due termini. Nessuno di essi ancora.

Una proprietà che descrive un concetto ne è parte. L'inizio turno descrive un turno, quindi è **Parte di** copertura turni. Non è mai semplicemente correlato a essa.

Quando aggiungete una relazione o ne cambiate il tipo, il selettore dei tipi elenca prima Tipo di, Parte di e Valore valido di, ciascuno con la sua verifica sotto. Correlato a viene per ultimo, con la sua verifica e il promemoria che non ancora. Il link **Scegliere una relazione che ancori** sotto il selettore apre questa sezione.

### «Correlato a» tiene un posto {: #related-to-holds-a-place }

Correlato a è l'ultima risorsa. Poiché non ancora, un termine i cui unici collegamenti sono Correlato a non raggiunge dati, per quanti ne abbia. Trattate ciascuno come un segnaposto per una coppia che non avete ancora risolto.

Per lavorare sui segnaposto, spuntate **Correlato a** sopra l'elenco dei termini, accanto a **Ancoraggio** e **Visibili all'IA**. L'elenco si riduce ai termini con almeno un collegamento Correlato a, a uno dei due estremi. L'icona del libro accanto alla casella apre questa sezione.

Un termine che non raggiunge dati e ha solo collegamenti Correlato a mostra una nota nella sua pagina. La nota dice che alla coppia potrebbe mancare un termine intermedio e nomina le forme che la risolverebbero. È solo un'indicazione. Nulla del termine viene bloccato.

### Risolvete una coppia con un nuovo termine {: #resolve-a-pair-with-one-new-term }

Alla maggior parte delle coppie Correlato a manca un termine intermedio. Un nuovo termine trasforma il segnaposto in due archi che ancorano, e cinque forme ci riescono. Eccole per la torta e le candeline, dalla più stretta alla più ampia:

| Forma | Nuovo termine | Archi |
| --- | --- | --- |
| **Tipo di componente** | decorazione per torta | candeline Tipo di decorazione per torta; decorazione per torta Parte di torta |
| **Specializzazione** | torta di compleanno | candeline Parte di torta di compleanno; torta di compleanno Tipo di torta |
| **Tutto comune** | festa | torta Parte di festa; candeline Parte di festa |
| **Genere comune** | articoli per feste | torta Tipo di articoli per feste; candeline Tipo di articoli per feste |
| **Enumerazione comune** | tipo di articolo per feste | torta Valore valido di tipo di articolo per feste; candeline Valore valido di tipo di articolo per feste |

Seguite l'ancoraggio verso il basso in ogni riga. Nelle prime due forme, torta raggiunge i dati di candeline tramite il nuovo termine. Nelle ultime tre, il nuovo termine è l'estremo più ampio di entrambi gli archi, quindi raggiunge i dati di tutti e due. Né torta né candeline raggiunge quelli dell'altro.

A volte il termine intermedio esiste già, e basta cambiare il tipo dei collegamenti. La demo del rifugio inclusa ha un concetto, `shift coverage`, definito come la fascia oraria e il luogo in cui un membro del personale è in turno. Le sue parti `shift start`, `shift end` e `schedule location` contengono una colonna ciascuna. Collegato a esse con Correlato a, shift coverage non raggiungeva dati. Con ciascuna delle tre collegata come Parte di shift coverage, è ancorato tramite tutte e tre le colonne. È un tutto comune, che c'era fin dall'inizio.

### Preferite la forma più stretta {: #prefer-the-tightest-shape }

Più il nuovo termine è ampio, meno il suo ancoraggio dice a chi legge. Festa collega la torta e le candeline con la stessa certezza di decorazione per torta. Ma un nodo così ampio sta anche sopra la lista degli invitati, il locale e la musica, quindi il suo ancoraggio non dice più quali dati rispondono a una domanda sulle candeline. Decorazione per torta dà all'IA un percorso breve verso le colonne giuste. Festa gli dà un percorso lungo verso molte.

Partite dal tipo di componente e scendete nell'elenco solo quando una forma più stretta non è adatta. Usate un genere comune o un'enumerazione comune quando la coppia non condivide nulla di più ristretto.

### Quando scegliete «Correlato a» {: #when-you-choose-related-to }

Scegliere **Correlato a** per un collegamento che state aggiungendo apre una finestra di dialogo, per esempio «Collegare candeline e torta con «Correlato a»?». Cambiare in Correlato a il tipo di un collegamento esistente la apre a sua volta. L'interruzione è voluta, perché è il momento in cui correggere il collegamento costa meno.

La finestra di dialogo spiega prima perché Correlato a è l'arco meno utile. Non ancora, quindi il termine continua a non poter raggiungere dati tramite esso. Sotto disegna le cinque forme per i vostri due termini, dalla più stretta alla più ampia. Ogni forma mostra un nome per il nuovo termine, suggerito dal modello di IA della vostra organizzazione, per esempio candeline → decorazione per torta → torta. Se il modello non suggerisce nomi, la finestra di dialogo dice perché, e il nome lo scrivete voi.

Poi scegliete una di tre azioni.

- **Avvia** accanto a una forma apre il modulo del nuovo termine. Il nome suggerito è già compilato, e **Collegamenti aggiunti con esso** elenca i due archi. Rinominate il termine, aggiungete una definizione e i suoi domini, poi fate clic su **Crea**. Crea aggiunge il termine. L'arco che tocca il termine che state modificando entra nel vostro modulo e viene salvato con esso. L'altro arco viene scritto subito.
- **Aggiungi comunque «Correlato a»** aggiunge il collegamento con un clic. Si unisce ai segnaposto che il filtro **Correlato a** elenca.
- **Annulla** non cambia nulla.

### Come sceglie l'assistente delle relazioni {: #how-the-relationship-assistant-chooses }

**Relazioni** nel menu ✨ chiede al modello di IA della vostra organizzazione relazioni tra tutti i termini dei vostri domini. Le istruzioni del modello portano le stesse verifiche. Preferisce Tipo di, Parte di e Valore valido di ovunque uno sia adatto, e collega una proprietà al concetto che descrive con Parte di. Propone Correlato a solo quando due termini vanno chiaramente insieme e nessun altro tipo è adatto.

L'assistente collega termini che esistono già, e non aggiunge mai un termine. Per ogni Correlato a che aggiunge, nomina termini candidati per ogni forma adatta. Quando ha finito, **Collegamenti «Correlato a» da esaminare** elenca ciascuna di quelle coppie con le sue forme, dalla più stretta alla più ampia, e i candidati per ciascuna. Fate clic su uno dei due termini per aprirlo. Se una coppia ha bisogno di un nuovo termine, e come chiamarlo, lo decidete voi.

### Misurate il glossario {: #measure-the-glossary }

Il report **Ontology quality** misura il glossario a partire dal modello, per dominio e per steward. Apritelo nel [visualizzatore di report](admin.md#reports-viewer). Riporta:

- la quota di termini in servizio che sono ancorati, contando a parte quelli ancorati pienamente e quelli in attesa di approvazione;
- la quota di termini approvati e ancorati, cioè quelli che l'IA può usare;
- i segnaposto non risolti, cioè i collegamenti Correlato a e i termini i cui unici collegamenti sono Correlato a;
- la precisione dell'ancoraggio, come passi da ogni termine ai dati e come numero di percorsi che passano per un termine nodo ampio;
- i termini ancorati solo tramite bozze, ciascuno con il termine la cui approvazione lo ancorerebbe pienamente;
- i termini non definiti su percorsi verso i dati;
- la deriva, i termini che hanno perso o guadagnato ancoraggio dal periodo precedente.

Ogni riga rimanda al suo termine, e ogni riga di segnaposto ai collegamenti Correlato a di quel termine, da esaminare. Come ogni report, si legge attraverso la pipeline governata con il vostro ruolo, e potete esportarlo.

La deriva viene mostrata sotto il report e si calcola dalla cronologia delle versioni del modello anziché leggerla da una vista, quindi non viene esportata con le righe del report. Il periodo precedente è l'ultimo mese di calendario completo: la linea di base è l'ultimo commit sul branch dell'ambiente alla data del primo del mese scorso (UTC) o prima, e viene confrontata con il modello attuale. Un termine presente alla linea di base che è passato tra ancorato, ancorato con percorso in attesa di approvazione e non ancorato compare come perso o guadagnato, e un termine che allora non esisteva compare come nuovo. I termini vengono abbinati per nome, quindi una ridenominazione compare come uno perso e uno nuovo. Se il branch non ha alcun commit così vecchio, la deriva compare come nessuna cronologia, non come zero. Vengono elencati solo i termini che potete leggere, e un termine che è stato eliminato nel frattempo viene elencato solo se il vostro accesso non ha limiti di dominio.

## Concetti {: #concepts }

Un concetto non ha colonne né tabelle proprie. Usatene uno per un'idea di business che abbraccia più termini concreti, poi collegatelo ai termini che contengono dati. `revenue`, per esempio, potrebbe essere un concetto, con archi `PART_OF` da `order amount`, `adjustment amount` e `refund amount`.

Un concetto che non riesce a raggiungere alcuna colonna o tabella attraverso il grafo delle relazioni non nomina dati. Non compare nella ricerca di termini dell'IA né nell'esportazione dei metadati, e **Da rivedere** lo elenca come *nessun dato*. I domini si applicano solo a un concetto. Ogni altro termine prende i domini dalle tabelle che ancora o dalle colonne che contiene.

## PII sul significato {: #pii-on-meanings }

La PII è una proprietà di ciò che una colonna significa, quindi Provisa vi lascia marcarla una volta, sul termine, e copre ogni colonna con quel significato, comprese quelle registrate in seguito.

Il tag `pii` va su una colonna o su un termine di proprietà, mai su una sorgente, una tabella, una classe o un concetto. Un termine deve essere definito e non ritirato per riceverlo. Marcare un termine in bozza viene rifiutato con «Definite *termine* per marcarlo», e non potete cancellare la definizione di un termine marcato finché non togliete la marcatura.

Ogni colonna di un termine marcato porta `pii`, e `sensitive` con esso, ovunque si leggano i tag: governance, mascheramento, sensibilità, esportazione e viste dei tag. Nulla viene copiato sulle colonne. Una colonna spostata sul termine porta subito il tag, e una spostata altrove non lo porta più. Ogni colonna dice da dove viene il suo tag: impostato sulla colonna, con il suo motivo, oppure tramite un termine, che nomina.

Quando marcate una colonna il cui termine è una proprietà, la UI chiede se marcare le altre colonne che significano la stessa cosa.

- **Sì** mette il tag sul termine.
- **Solo questa** marca solo la colonna, e chiede perché.

Una colonna che è PII tramite il suo termine non può essere smarcata da sola. Smarcate il termine, oppure spostate la colonna sul termine che corrisponde a ciò che contiene.

### Spostamenti che perdono tag {: #moves-that-lose-tags }

Spostare una colonna su un altro termine può toglierle un tag. Spostare `customers.email` da `customer email` (con tag `pii`) a un termine senza tag lascerebbe senza protezione la colonna dell'e-mail. Ogni spostamento fatto da una persona viene controllato prima. Ciò comprende rivendicare o spostare una colonna, ritirare un termine, e salvare o eliminare una relazione che riassegna colonne di chiave.

Quando una colonna smetterebbe del tutto di portare `pii`, lo spostamento viene rifiutato finché non decidete. La UI mostra un riepilogo di ciò che ogni colonna spostata perde e guadagna, prima le perdite.

- **Sposta** procede, con ogni tag perso confermato.
- **Sposta e marca** porta i tag persi sul termine su cui vanno le colonne, nella stessa modifica.
- **Annulla** non sposta nulla.

Una colonna che mantiene il tag tramite la propria marcatura non richiede conferma. Gli spostamenti che il modello fa da sé, come ricavare di nuovo le colonne di una bozza, non cambiano mai un tag ereditato.

## Da rivedere {: #to-review }

L'ontologia riporta ciò che richiede la vostra attenzione sotto forma di rilievi. Un termine con un rilievo è **Da rivedere**, e l'elenco dei termini filtra su di esso. Una semplice bozza non è un rilievo; le bozze sono lo stato ordinario dell'ontologia. Un termine che raggiunge dati solo tramite bozze lo è, perché una sola approvazione lo metterebbe davanti all'IA.

| Rilievo | Che cosa significa | La correzione |
| --- | --- | --- |
| Tabelle non collegate | Una classe ancora più tabelle che le relazioni di stessa entità non uniscono tutte. | Marcate relazioni di stessa entità tra di esse. |
| Classe e attributo | Una classe contiene colonne che non sono sue chiavi, oppure una tabella con chiave non ha classe perché il suo concetto è una proprietà. | Spostate le colonne su una proprietà, oppure riancorate la tabella. |
| Tag sul tipo sbagliato | Un termine che non è una proprietà porta un tag che solo una proprietà trasmette alle colonne. | Togliete il tag. |
| Ritiro bloccato | Un termine deprecato ha superato la data di ritiro prevista ma contiene ancora colonne o tabelle. | Ritiratelo con un successore. |
| Nessun dato | Un concetto in bozza non raggiunge dati. | Collegatelo a un termine che contiene dati. |
| Approvato, non ancorato | Un termine approvato non raggiunge dati, quindi l'IA non lo vede. | Collegatelo a un termine che contiene dati. |
| Ancorato · percorso in attesa di approvazione | Ogni percorso verso i dati passa per una bozza. Il rilievo nomina la bozza la cui approvazione ancora il termine. | Aprite quel termine e approvatelo. |

I rilievi riportano; non cambiano nulla finché non agite.

## Esportazione dei metadati {: #metadata-export }

L'ontologia viene pubblicata in cataloghi di dati esterni come parte dell'esportazione dei metadati. Si pubblicano i termini approvati, ciascuno con il suo ancoraggio: `grounded`, `grounded_pending` o `not_grounded`. Una bozza non lascia mai Provisa. L'ancoraggio per l'esportazione si valuta sulle colonne e sulle tabelle effettivamente pubblicate. Un termine le cui colonne sono tutte trattenute dall'esportazione, perché le loro tabelle non sono prodotti di dati o perché filtri tecnici le escludono, viene trattenuto con esse.

Un termine approvato che un curatore ha poi deprecato si pubblica con il suo stato, il motivo e la data di ritiro prevista, così ogni catalogo può associarlo al proprio marcatore di deprecazione.

Gli archi di relazione si pubblicano solo quando si pubblicano entrambi i termini agli estremi. Gli asset di colonna si esportano in modo indipendente, quindi escludere un termine non nasconde i dati sottostanti.

### Escludere un termine dall'esportazione {: #excluding-a-term-from-export }

Alcune colonne portano dati di servizio della pipeline, come identificativi di batch ETL, versioni di riga e timestamp di ingestione. Un termine ricavato da una colonna del genere può avere una definizione esatta e tuttavia non essere vocabolario di business. Il controllo **Escludi dall'esportazione dei metadati** trattiene il termine, e ogni arco di relazione che termina su di esso, dai cataloghi in cui Provisa pubblica. Le colonne stesse si esportano comunque come asset.

Ciò che conta è se il business usa la parola. Un identificativo di batch ETL ha un significato chiaro che appartiene all'ontologia per gli ingegneri, ma non a un catalogo di business accanto a `customer` e `revenue`.

## Lavorare con l'ontologia {: #working-with-the-ontology }

Aprite **Contesto** nella barra di navigazione, poi **Ontologia**. Senza termini aperti, l'elenco dei termini occupa tutta la larghezza della pagina:

| Colonna | Che cosa mostra |
| --- | --- |
| **Termine** | L'icona del ruolo del termine e il suo nome, con un'icona a forma di occhio quando il termine è Da rivedere. |
| **Definizione** | La prima riga della definizione. |
| **Stato** | Bozza, Approvato, Deprecato o Ritirato. |
| **Ancorato a** | La tabella o la colonna a cui è ancorato il termine, come link, e quante altre ce ne sono, per esempio `+2`. Un termine senza tabella né colonna propria mostra invece il suo ancoraggio: Ancorato, Ancorato · tramite una bozza o Non ancorato. |
| **Relazioni** | Quante relazioni ha il termine. |

Quando la pagina è troppo stretta per tutte le colonne, viene nascosta prima **Definizione**, poi **Relazioni**.

Questi controlli restringono l'elenco, e si combinano:

- **Cerca** trova qualsiasi testo mostrato da una riga, e l'intera definizione.
- Le pillole di stato accanto alla casella di ricerca contano i termini in ogni stato. Fate clic su una per elencare solo quello stato.
- La pillola **Da rivedere**, dopo le pillole di stato, restringe l'elenco ai termini con rilievi. Compare solo quando ce ne sono, o finché è attiva.
- **Ancoraggio** restringe l'elenco a un ancoraggio.
- **Visibili all'IA** lo restringe ai termini che l'IA può vedere.
- **Correlato a** lo restringe ai termini con un collegamento Correlato a.

Fate clic su un termine per aprirne il pannello a destra. L'elenco si riduce ai nomi, e un termine deprecato o ritirato mantiene il suo stato accanto al nome. Fate clic su un altro nome per cambiare termine. Chiudete il pannello, o fate di nuovo clic sul termine aperto, e l'elenco completo ritorna con la stessa pagina, lo stesso ordinamento e gli stessi filtri.

Fate clic su un termine correlato nel pannello per aprirlo lì. **Torna a** e il nome del termine precedente, in cima al pannello, vi riportano al termine da cui venivate. L'indirizzo della pagina nomina sempre il termine aperto, così potete copiarlo come link. Se avete modifiche non salvate, Provisa chiede conferma prima di lasciare il termine.

Il pannello mostra il ruolo, lo stato e l'ancoraggio del termine. Per una proprietà, il pulsante PII in cima al pannello mostra se il termine è marcato, e il suo tooltip indica il numero di colonne coperte dalla marcatura. Un termine ⏚ attenuato nomina le bozze la cui approvazione lo ancorerebbe. Un termine deprecato o ritirato mostra chi ne ha cambiato lo stato e perché. Un termine con rilievi si apre con una sezione **Da rivedere**: fate clic su un rilievo per vedere che cosa è stato trovato e l'azione che lo corregge.

### Riepilogo di stewardship {: #stewardship-summary }

Il riepilogo di stewardship si trova in cima a **Contesto**, poi **Stato del contesto**. Ha tre elenchi: i termini che l'IA può vedere, i termini ⏚ attenuati che attendono ciascuno un'approvazione, con il termine da approvare, e i termini approvati che non raggiungono dati. Ogni elenco ha il suo filtro, e ogni termine rimanda al suo pannello nella pagina Ontologia.

**Approva bozze definite e ancorate** elenca ogni bozza che ha una definizione ed è ancorata; togliete la spunta a quelle con una definizione non giusta, e approvate le altre insieme. Vi serve la capability `glossary_rw` per vedere il pulsante.

### Vedere prima l'impatto {: #seeing-the-impact-first }

Approvare, ritirare e legare un termine cambiano ciascuno ciò che raggiunge i dati. Prima di ognuna di queste azioni, la pagina mostra che cosa cambierebbe: quanti termini diventano ancorati, ⏚ attenuati o non ancorati, e verso quante tabelle l'IA guadagna o perde un percorso. Per esempio, «Approvare region ancora 3 termini e dà all'IA un percorso verso altre 2 tabelle». **Approva** apre l'anteprima con il suo pulsante di conferma, **Ritira** la mostra sotto il successore che scegliete, e ancorare una tabella nel modulo di modifica la mostra sotto la tabella prima di salvare.

**Modifica** apre l'intero termine in un solo modulo. Salvare applica tutte le modifiche insieme.

- **Rinominate** il termine per cambiarne la formulazione senza spostarne le colonne. Il nome di un termine deve essere univoco all'interno di ciascuno dei suoi domini; creare o rinominare un termine viene rifiutato solo quando un altro termine con lo stesso nome appartiene già a uno dei suoi domini. Due termini possono portare lo stesso nome quando appartengono a domini diversi.
- **Aggiungete una definizione** scrivendola, oppure fate clic sul pulsante della bozza IA per generare un punto di partenza. All'assistente vengono date la descrizione e il tipo di ogni colonna legata, il nome e la descrizione della sua tabella, e alcuni valori di esempio letti come voi attraverso il percorso governato, con maschere e oscuramento applicati e nessuno per una colonna sensibile. Gli vengono date anche le definizioni dei termini correlati che ne hanno una. La bozza definisce il concetto di business, non la colonna, e non viene salvata finché non salvate il modulo. Dove la tabella di una colonna legata non può essere letta per i campioni, perché la sua origine non è raggiungibile o il vostro ruolo non può leggerla, l'assistente scrive la bozza senza i campioni di quella tabella e nomina le tabelle che non ne hanno dati.
- **Rivendicate colonne** per spostare colonne da altri termini su questo, oppure scegliete **Sposta su termine** accanto a una delle sue colonne. Ogni colonna appartiene a un termine. Le colonne di chiave seguono la loro classe e non possono essere spostate. Una classe rivendica invece le colonne con tag identificatore, sotto **Rivendica colonne identificatore**, come descrive [Colonne identificatore che una classe rivendica](#identifier-columns-a-class-claims).
- **Ancorate tabelle** su una classe, oppure rimuovetele.
- **Marcate la PII** su una proprietà.
- **Aggiungete una relazione**, scegliendone il tipo. Cambiate sul posto il tipo di un arco esistente invece di eliminarlo e aggiungerlo di nuovo.
- **Assegnate esperti** per ID utente, come `expert` o `author`.

Accanto a Modifica, il pannello offre le azioni di stato che il termine consente: **Approva** una bozza definita, **Depreca** un termine approvato, **Ritira** qualsiasi termine in servizio, e **Ripristina** uno deprecato o ritirato.

Dal menu ✨, **Definizioni** compila ogni definizione vuota in un passaggio e non sovrascrive mai il testo di una persona. **Relazioni** aggiunge archi tipizzati su tutto l'elenco dei termini; le proposte che nominano termini sconosciuti, lo stesso termine due volte o un tipo non riconosciuto vengono scartate. Ogni Correlato a che aggiunge viene elencato per l'esame, come descrive [Come sceglie l'assistente delle relazioni](#how-the-relationship-assistant-chooses). Entrambi gli assistenti lavorano entro i domini attualmente selezionati nel filtro dei domini: ciò che leggono, propongono e scrivono è limitato a quei domini.

Passate il mouse sullo stato **Bozza** nel pannello di un termine per vedere se al termine serve ancora una definizione (date un alias alla colonna o aggiungetene una) o solo la vostra approvazione. Quando un termine in bozza o approvato non raggiunge dati, una nota sotto **Ancoraggio** lo dice. Collegate il termine a uno che ha dati.

### Trovare termini in documenti e tabelle {: #finding-terms-in-documents-and-tables }

**Find terms**, nel menu ✨, propone nuovi termini da una fonte in cui la vostra organizzazione scrive già le proprie definizioni. Ogni proposta finisce in una coda di revisione come bozza, con i passaggi da cui proviene. Nulla entra nell'ontologia finché non lo accettate. Serve il diritto di curare il glossario.

Scegliete da dove vengono i termini, poi i domini in cui lavorate. I nuovi termini vengono collocati in quei domini.

| Fonte | Che cosa viene letto | Modello IA |
| --- | --- | --- |
| **Un documento**, dalla libreria di riferimento | Un documento già nella libreria | Sì |
| **Un documento**, come nuovo file | PDF, Word (`.docx`), Markdown, HTML, testo semplice o XML eCFR. Entra nella libreria di riferimento come proposto | Sì |
| **Un documento**, come URL | Una pagina o un file servito su `http` o `https`, recuperato una volta. Entra nella libreria di riferimento come proposto | Sì |
| **Una tabella**, Termini e definizioni | Una riga per termine: una colonna del termine e una della definizione | No |
| **Una tabella**, Testo da leggere | Un passaggio per riga: una colonna ID e una colonna di testo | Sì |

**Documenti.** Il modello IA legge i passaggi del documento per i concetti che definisce e usa, come concetti di business, ruoli, policy e normative. Non propone mai una persona o un'azienda con nome. Le varianti di un concetto diventano sinonimi di un unico candidato. La definizione di un candidato è contrassegnata **Defined in the document** quando un passaggio la definisce in modo esplicito, o **Synthesized** quando è tratta da più passaggi. Una normativa pubblicata su eCFR può essere letta direttamente dalla sua API XML, citata per sezione e per ogni termine definito:

```text
https://www.ecfr.gov/api/versioner/v1/full/2026-10-15/title-31.xml?part=1010&section=1010.311
```

**Una tabella di termini e definizioni.** Usatela per un dizionario dei dati, un glossario di business tenuto come righe, o qualsiasi tabella registrata che già accoppia un termine con la sua definizione. Scegliete il suo dominio, la tabella, la colonna del termine e la colonna della definizione. Non viene interrogato alcun modello, quindi nessuno va impostato e nulla conta contro il budget IA del vostro ruolo. Ogni riga viene offerta come termine la cui definizione è contrassegnata **Defined in the table**. Le righe che nominano lo stesso termine diventano un unico candidato: la definizione della prima riga è la sua definizione, e le altre vengono conservate come passaggi di supporto. La scansione termina non appena la avviate.

**Una tabella di testo.** Usatela per documentazione tenuta come righe, come testo di policy o articoli di una knowledge base. Scegliete il dominio, la tabella, una colonna ID e una colonna di testo. Il modello legge ogni riga come un passaggio, e ogni proposta cita le righe da cui proviene con il loro ID. Lasciate fuori il testo transazionale come i ticket di supporto. Raramente definisce un termine.

In entrambi i casi una tabella viene letta come la legge il vostro ruolo, quindi si applicano le sue regole di riga e le sue maschere, e nessun testo che non potete leggere raggiunge il modello. Una scansione di tabella non aggiunge nulla alla libreria di riferimento. Se un limite di righe interrompe la lettura, la scansione viene rifiutata e nomina il limite, perché la scansione di una parte di una tabella lascerebbe fuori delle righe senza dirlo.

**Il modello e il suo budget.** Una scansione che legge testo usa il modello IA che la vostra organizzazione ha scelto per **Find terms** in **Admin → AI Models**. Finché non ne viene scelto uno, la scansione viene rifiutata e il messaggio dice dove impostarlo. Una scansione di testo conta contro il budget IA del vostro ruolo, e una tabella le cui righe non entrerebbero nel budget viene rifiutata prima che la scansione inizi. Una scansione in corso mostra il suo modello e i suoi progressi, e **Cancel scan** la ferma.

**Revisione.** La coda di revisione di ogni scansione elenca ogni candidato come nuovo termine, duplicato di un termine esistente, o altro nome di uno. **Accept** aggiunge un nuovo termine, **Merge** fonde un candidato nel termine con cui corrisponde, e **Reject** lo scarta. **Accept selected** ne decide molti insieme, come ciascuno propone. **Propose relationships** esegue poi l'assistente delle relazioni sull'ontologia, compresi i termini appena accettati. **Scan again** rilegge il documento o la tabella. Le decisioni precedenti restano, e la nuova scansione mostra solo ciò che l'ontologia non contiene ancora e ciò che corrisponde ai suoi termini.

## Interrogare l'ontologia {: #querying-the-ontology }

L'ontologia è uno schema che potete interrogare, chiamato `ontology`, accanto allo schema `meta` che descrive la struttura del modello. Le sue tabelle iniziano con un trattino basso, così la tabella propria di una classe non condivide mai il nome con una di esse.

| Tabella | Una riga per |
|---|---|
| `_terms` | Termine, con il suo stato, il suo ancoraggio, la sua definizione e se è una classe, una proprietà o entrambe |
| `_term_refs` | Legame di una proprietà a una colonna, con la tabella e il dominio della colonna |
| `_term_edges` | Relazione tra due termini, con il suo tipo |
| `_domains` | Dominio a cui appartiene un termine |
| `_experts` | Esperto o autore assegnato a un termine |
| `_axioms` | Enunciato dell'ontologia in RDFS, OWL e SKOS |
| `_closure` | Termine associato a ogni termine di cui è un tipo, a qualsiasi profondità, e a se stesso |

Un legame collega un termine a una colonna nello schema `meta`, così potete unire `ontology._term_refs` a `meta.table_columns` e `meta.registered_tables`. Le tabelle dell'ontologia sono di sola lettura. Cambiano man mano che curate i termini.

Leggete un termine solo quando raggiungete uno dei suoi domini. Un termine senza dominio è visibile a tutti, come un termine aziendale (`*`). Una relazione o un assioma è visibile quando lo sono entrambi i suoi termini.

### L'ontologia in SPARQL {: #the-ontology-in-sparql }

SPARQL restituisce l'ontologia nei vocabolari standard, così uno strumento RDF la legge come legge qualsiasi ontologia OWL:

- una classe è una `owl:Class`, e una relazione di tipo tra classi è `rdfs:subClassOf`;
- una proprietà è una `owl:DatatypeProperty`, oppure una `owl:ObjectProperty` quando ogni colonna che lega è una chiave verso una tabella con classe;
- il `rdfs:domain` di una proprietà è la classe di ogni tabella di cui lega una colonna, e il suo `rdfs:range` è la classe a cui portano le sue chiavi o il tipo XML Schema delle sue colonne;
- una relazione di tipo tra proprietà è `rdfs:subPropertyOf`;
- ogni termine ha il suo nome come `skos:prefLabel` e la sua definizione come `skos:definition`.

Un termine è nominato dal suo IRI di vocabolario, `<your Provisa address>/vocab/term/<name>`, l'IRI che tipizza le righe delle tabelle che ancora. Un termine ritirato non vi figura più come classe o proprietà. Mantiene la sua etichetta e la sua definizione, enuncia `owl:deprecated` con valore `true` e rimanda al successore con `dcterms:isReplacedBy` quando un curatore ne ha nominato uno.

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl:  <http://www.w3.org/2002/07/owl#>
PREFIX skos: <http://www.w3.org/2004/02/skos/core#>

SELECT ?class ?parent ?label WHERE {
  ?class a owl:Class ; rdfs:subClassOf ?parent .
  ?parent skos:prefLabel ?label .
}
```

Una query può unire l'ontologia alle righe che leggete. Le istanze di una classe comprendono quelle di ogni classe che ne è un tipo, a qualsiasi profondità:

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX term: <https://your-provisa/vocab/term/>

SELECT ?party ?class WHERE {
  ?party a ?class .
  ?class rdfs:subClassOf* term:Party .
}
```

Una proprietà funziona allo stesso modo: `?x ?p ?v . ?p rdfs:subPropertyOf* term:amount` legge i valori di ogni proprietà che è un tipo di `amount`. Ottenete le istanze delle tabelle che leggete, quindi una classe di cui non potete leggere le tabelle non ne aggiunge nessuna.

Gli stessi enunciati sono righe di `ontology._axioms` in SQL, e le coppie di tipo, chiuse a ogni profondità, sono righe di `ontology._closure`. GraphQL, Cypher e gli altri linguaggi di query non offrono queste due tabelle.

### Filtro di dominio e caratteri jolly {: #domain-filter-and-wildcards }

Il filtro di dominio, nella barra superiore di ogni superficie di query, seleziona i domini in cui lavora una sessione. Ha due effetti distinti a seconda di come si fa riferimento agli oggetti.

Un carattere jolly (un pattern di nodo o di relazione Cypher senza etichetta né tipo, un percorso a lunghezza variabile (`[*]` o `[*1..n]`), una tripla SPARQL con un predicato o una classe non vincolati, una ricerca, o un elenco di schema o di catalogo) raggiunge solo gli oggetti dei domini selezionati (domini di sistema inclusi). Ciò che il vostro ruolo può leggere in altri domini resta fuori portata.

Un riferimento esplicito (un'etichetta, un tipo di relazione, una tabella, una colonna, una classe o un predicato con nome) raggiunge tutto ciò che il vostro ruolo può leggere, indipendentemente dai domini selezionati. Il filtro non amplia mai l'accesso; restringe soltanto ciò che i caratteri jolly raggiungono.

Una query generata dal prodotto non contiene caratteri jolly. Quando aprite una vista come query, o quando Polly o la superficie in linguaggio naturale ne scrive una, ogni etichetta, tipo di relazione, tabella e predicato viene espanso dalla vista o dal filtro al momento della generazione. La query restituisce lo stesso risultato per chiunque abbia un ruolo in grado di leggere quei nomi, qualunque sia il suo filtro di dominio.

## Vedi anche {: #see-also }

- [Risoluzione delle entità e dati anagrafici](entity-resolution.md) tratta le entità, i golden record e i sistemi MDM esterni.
- [Esportazione dei metadati](metadata-export.md) spiega come termini e relazioni vengono pubblicati in cataloghi di dati esterni.
- [Lineage a livello di colonna](lineage.md) spiega l'esploratore del lineage e come una colonna fisica riporta i termini a essa legati.

## Lo schema dell'ontologia {: #the-ontology-schema }

Lo schema di sistema `ontology` rende il vocabolario interrogabile da SQL, GraphQL, Cypher, REST e MCP, le stesse superfici che usate per i vostri dati. Sta accanto a `meta`, che contiene la struttura del modello; `ontology` ne contiene il significato.

Lo schema ha due parti: viste di definizione e tabelle di classe.

### Viste di definizione {: #definition-views }

Cinque viste espongono il contenuto del glossario:

| Vista | Contenuto |
| --- | --- |
| `_terms` | Ogni termine: nome, ruolo (classe, proprietà, concetto), definizione, stato e ancoraggio. |
| `_term_refs` | Ogni legame termine-colonna: il nome del termine, la sorgente, la tabella e la colonna. |
| `_term_edges` | Ogni arco di relazione: termine di origine, tipo di arco e termine di destinazione. |
| `_domains` | Appartenenza ai domini: il nome del termine e ogni dominio a cui appartiene. |
| `_experts` | Assegnazioni di esperti: il nome del termine, l'ID utente e il ruolo (`expert` o `author`). |

Una sesta vista, `_axioms`, contiene ogni tripla RDFS/OWL/SKOS che lo schema può esprimere, una riga per tripla, con le colonne `subject`, `predicate`, `object`, `object_iri` e `object_literal`. `object` nomina l'oggetto quando è un termine; `object_iri` lo contiene quando è un IRI, e `object_literal` quando è un letterale. Una delle tre contiene il valore su ogni riga. Gli strumenti che preferiscono le triple alle righe tabellari leggono da qui.

Un **legame di termine**, cioè un termine legato a una colonna e registrato in `_term_refs`, è diverso da un legame di comando. Un legame di termine dice che cosa significa una colonna; un legame di comando inserisce una funzione nella pipeline delle query.

### Tabelle di classe {: #class-tables }

Ogni termine di classe non ritirato diventa una vista nello schema `ontology` con il nome di quel termine, con gli spazi sostituiti da trattini bassi. Una classe ancorata in una tabella produce una vista; una classe ancorata in più tabelle produce l'unione di quelle tabelle.

Una tabella che richiede un parametro resta fuori dalla vista, perché non può essere letta senza un valore. Potete comunque interrogarla con il suo nome. Una tabella i cui parametri sono tutti facoltativi viene inclusa. Una classe ancorata solo in tabelle che richiedono un parametro non ha vista; `GET /admin/glossary/terms` restituisce il motivo nel campo `class_refused` del termine.

In una vista di unione compaiono le righe di ogni tabella inclusa. La colonna `_source_table` indica da quale tabella viene ogni riga contenendo il nome qualificato della tabella, `domain.table`. Una colonna di proprietà che una tabella di origine non lega vale `NULL` per le sue righe. Una proprietà legata a più colonne di una stessa tabella diventa una colonna array.

Ogni colonna di una vista di classe corrisponde a una proprietà legata. La vista è governata dalla stessa pipeline di qualsiasi altra lettura.

**Esempio.** Una classe `customer` ancorata in `sales.customers` e `crm.contacts`, con una proprietà `name` legata a `customers.name` e `contacts.full_name`, e una proprietà `segment` legata solo a `customers.segment`:

```sql
-- rows from both tables; segment is NULL for crm.contacts rows
SELECT _source_table, name, segment
FROM ontology.customer
WHERE segment = 'enterprise';
```

### Diritti di lettura {: #read-rights }

Valgono qui le stesse regole di governance delle vostre tabelle.

Un termine compare nelle viste di definizione solo se raggiungete almeno uno dei suoi domini. Un termine senza dominio è visibile a tutti. Una riga di legame compare solo quando la sua colonna vi viene servita. Un arco compare solo quando entrambi i suoi termini vi sono visibili. Una colonna di proprietà in una vista di classe compare solo quando le sue colonne sottostanti vengono servite.

Non serve alcun accesso speciale. Se potete interrogare una tabella, potete interrogare i termini di classe che la includono, in ogni linguaggio di interrogazione. La capability `glossary_read` apre le viste di definizione, non le tabelle di classe.

### SPARQL {: #sparql }

L'endpoint SPARQL serve lo schema `ontology` come un'ontologia RDFS/OWL/SKOS standard. Ogni termine di classe diventa una `owl:Class`, ogni arco di tipo diventa `rdfs:subClassOf`, ogni termine di proprietà diventa `owl:DatatypeProperty` o `owl:ObjectProperty` con `rdfs:domain` e `rdfs:range`, gli archi di sottoproprietà diventano `rdfs:subPropertyOf`, i nomi diventano `skos:prefLabel` e le definizioni `skos:definition`. Valgono gli stessi diritti di lettura.

L'IRI di base di tutti i termini deriva dall'impostazione `server.public_url`, sotto il percorso `/vocab/term/`. Un termine di classe chiamato `customer` ha l'IRI `{public_url}/vocab/term/customer`.

Tre query che scriverebbe un ontologo:

**Trovare tutti i sottotipi di Party, a qualsiasi profondità:**

```sparql
PREFIX : <{public_url}/vocab/term/>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>

SELECT ?c WHERE {
  ?c rdfs:subClassOf* :Party .
}
```

**Trovare i clienti con un valore di segmento, usando l'IRI del termine:**

```sparql
PREFIX : <{public_url}/vocab/term/>

SELECT ?x ?s WHERE {
  ?x a :Customer ;
     :segment ?s .
}
```

**Elencare tutte le proprietà dichiarate su Customer con i loro intervalli:**

```sparql
PREFIX : <{public_url}/vocab/term/>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>

SELECT ?p ?range WHERE {
  ?p rdfs:domain :Customer ;
     rdfs:range ?range .
}
```

Sostituite `{public_url}` con l'indirizzo pubblico del vostro deployment, come configurato in `server.public_url`.
