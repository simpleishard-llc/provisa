# Modello di sicurezza {: #security-model }

Ogni query passa per la stessa governance, in qualunque linguaggio sia scritta (GraphQL, SQL, Cypher) e per qualunque via arrivi (REST, gRPC, Arrow Flight, JDBC, WebSocket). Non c'è modo di aggirarla.

I controlli si applicano in ordine. Una richiesta deve superare ciascuno prima che si passi al successivo.

[Modello di accesso](access-model.md) spiega come ambito, capacità, vincoli di lettura e restrizioni di scrittura si combinano nei diritti di un ruolo.

## Sette dimensioni {: #seven-dimensions }

Sette dimensioni governano l'accesso ai dati e alle funzionalità di elaborazione.

| Dimensione | Domanda a cui risponde | Dove si imposta |
|-----------|---------------------|-----------------|
| Capacità | Quali funzionalità può usare un ruolo? | [Modello dei diritti](#rights-model) |
| Domini | Quali tabelle e voci di catalogo raggiunge un ruolo? | [Livello 2: Accesso per dominio](#layer-2-domain-access) |
| Restrizioni di colonna e restrizioni di scrittura | Quali colonne può leggere o scrivere un ruolo? | [Modello dei permessi sulle colonne](#column-permission-model) |
| Ambiti delle colonne | Fin dove arriva una colonna oltre i ruoli nominati? | [Modello dei permessi sulle colonne](#column-permission-model) |
| Maschere | Quale valore mostra a un ruolo una colonna che legge? | [Mascheramento delle colonne](#column-level-masking) |
| Regole di riga | Quali righe di una tabella raggiungibile vede un ruolo? | [Sicurezza a livello di riga (RLS)](#row-level-security-rls) |
| Regioni | Dove possono essere conservati ed elaborati i dati? | [Residenza dei dati](#data-residency) |

Chi detiene questi diritti dipende da come i ruoli vengono detenuti: assegnati direttamente, derivati dagli attributi dell'utente, o assemblati al momento della richiesta come meta-ruolo. Vedere [Ruoli: concessi, derivati e meta](#roles-granted-derived-and-meta).

I dati fittizi sono una protezione di un ambiente (un ambiente di test serve colonne sensibili rese fittizie a ogni ruolo), non una dimensione di accesso.

### L'identità è il confine {: #identity-is-the-boundary }

Provisa non autorizza mai una persona. Il vostro identity provider dimostra chi è qualcuno. Dopo di che, una richiesta porta solo i suoi ruoli e i valori degli attributi, più la regione da cui è arrivata. Ogni restrizione di colonna, restrizione di scrittura, maschera, regola di riga e decisione di residenza è scritta solo rispetto a questi, così una regola continua a funzionare quando le persone cambiano lavoro.

È anche per questo che nessun vincolo di lettura nomina un individuo. Una regola per persona va rivista ogni volta che cambia il lavoro di quella persona, e il numero di regole cresce con il numero di dipendenti anziché con il numero di mansioni. I diritti scritti rispetto a ruoli e attributi crescono con la struttura dell'organizzazione. Ciò che concedete a una persona è un ruolo, o un entitlement che sceglie all'interno del tetto del ruolo. Vedere [Vincoli di lettura e concessioni](access-model.md#read-constraints-and-grants).

I ruoli vengono dai claim dell'identity provider. Quando il provider non li porta, vengono dall'archivio di assegnazioni proprio di Provisa (`assignments_source`, vedere [Autenticazione](#authentication)). I valori degli attributi vengono dal provider, e il registro proprio dell'organizzazione su un membro può sostituirne uno.

Per piccoli team e sviluppo, Provisa include un identity provider minimale. Il provider `basic` tiene account locali, che gestite in Admin › Security › Local users. Fa le veci di un identity provider e non cambia nulla dell'autorizzazione, così un team può iniziare con account locali e passare più tardi al provider della propria organizzazione senza cambiare alcuna regola.

### Gerarchie ed ereditarietà {: #hierarchies-and-inheritance }

Capacità e domini formano entrambi gerarchie, con regole proprie.

Un ruolo detiene l'unione delle proprie capacità, restrizioni di colonna, restrizioni di scrittura e residenza e di quelle di ogni antenato. Le regole di riga si compongono in modo diverso. La regola propria di un ruolo prevale, e quando non ne ha le regole dei suoi antenati vengono messe in OR. Aggiungere un padre non solleva mai una regola di riga. I limiti di frequenza e proprietà simili vengono dal ruolo stesso o dal primo antenato che ne imposta una, cercato in profondità. La portata sui domini non passa lungo i ruoli; ogni ruolo nomina la propria. Nulla nel modello sottrae. Vedere [Ereditarietà dei ruoli](#role-inheritance).

Concedere a un ruolo un dominio padre estende la sua portata a ogni dominio sotto di esso, a qualsiasi profondità, compresi i domini aggiunti in seguito. La portata scende e non sale mai. Il filtro di riga di un dominio padre viene messo in AND in ogni tabella dei domini figli. Le colonne `own-domain` sono un'eccezione: vengono servite solo ai ruoli a cui il dominio figlio è concesso direttamente, anche quando la restrizione di colonna nomina un ruolo che raggiunge quel dominio tramite un padre. Vedere [Gerarchia dei domini](access-model.md#domain-hierarchy).


## Modello a livelli {: #layered-model }

### Livello 0: Filtro dell'introspezione {: #layer-0-introspection-filtering }

A un ruolo vengono mostrate solo le tabelle raggiunte dal suo `domain_access` e le colonne consentite dalle sue regole `visible_to`. Tutto il resto, per quel ruolo, non esiste: non si può interrogare, completare automaticamente né indovinare. Lo schema GraphQL, il catalogo SQL e il browser dello schema dell'editor di query mostrano tutti la stessa vista ristretta.

Vedere [Visibilità dello schema](#schema-visibility).

### Livello 1: Accesso pubblico {: #layer-1-public-access }

Una colonna pubblicata con ambito `public` viene servita a ogni ruolo dell'organizzazione, anche a uno il cui `domain_access` non raggiunge il dominio della tabella. Quel ruolo vede la tabella con le sue colonne pubbliche e nient'altro. Una colonna con ambito `listed` mostra il nome della sua tabella e il proprio nome nel catalogo di ogni ruolo, e non serve nulla. Nulla è elencato o pubblico finché chi ha registrato la tabella non lo decide. Vedere [Colonne pubbliche](#public-columns).

### Livello 2: Accesso per dominio {: #layer-2-domain-access }

Ogni ruolo ha un elenco `domain_access` di ID di dominio, e una query che tocca una tabella di un altro dominio viene rifiutata prima di essere eseguita. È il confine grossolano della proprietà. Un ruolo HR non raggiunge le tabelle della finanza, comunque sia scritto l'SQL.

Vedere [Modello dei diritti](#rights-model).

### Livello 3: Sicurezza a livello di riga {: #layer-3-row-level-security }

Una volta stabilito l'accesso per dominio, il filtro di riga del ruolo per ogni tabella viene aggiunto a ogni `SELECT` come predicato `WHERE` e valutato sui dati grezzi. Un responsabile regionale che esegue `SELECT *` sulla tabella condivisa degli ordini riceve comunque solo le righe della sua regione.

Vedere [Sicurezza a livello di riga (RLS)](#row-level-security-rls).

### Livello 4: Visibilità e mascheramento delle colonne {: #layer-4-column-visibility-and-masking }

Una colonna il cui elenco `visible_to` esclude il vostro ruolo sparisce dal risultato. Una colonna mascherata ha i valori sostituiti prima che lascino il server, con un'espressione regolare, una costante o un troncamento. Vale in ogni linguaggio di query e in ogni formato di output.

Vedere [Modello dei permessi sulle colonne](#column-permission-model) e [Mascheramento delle colonne](#column-level-masking).

### Livello 5: Protezione dei predicati {: #layer-5-predicate-guard }

Non si può filtrare su una colonna mascherata. `WHERE` e `HAVING` la rifiutano già durante l'analisi della query. Altrimenti chi chiama potrebbe ricostruire il valore reale per ricerca binaria, un filtro alla volta, anche se ogni risultato visto era mascherato.

### Governance delle relazioni (V002) {: #relationship-governance-v002 }

Un join SQL deve seguire una relazione registrata e approvata, e ogni altro join viene rifiutato. Ogni relazione porta un motivo e una descrizione che spiegano alle persone e all'IA perché quel percorso esiste. Consideratela una politica di governance più che un confine di sicurezza. I livelli da 2 a 5 valgono comunque siano fatti i join, quindi aggirare il controllo non espone nulla che il ruolo non potrebbe leggere con due query separate. I tentativi di aggirarlo vengono registrati.

Ci sono due modi per superare V002. Il primo è una capacità: un ruolo con `ignore_relationships` può unire relazioni che il catalogo non copre. Tra i ruoli predefiniti ce l'ha solo `modeler`, perché il suo compito è ricavare il modello; `analyst` non ce l'ha.

Il secondo richiede due cose insieme:

1. **Flag del ruolo**: `relationship_guard: false` nella definizione del ruolo (il valore predefinito è `true`).
2. **Esclusione per singola query**: il commento `--relationship-guard=false` nell'SQL, oppure `// relationship-guard=false` nel Cypher.

Una sola delle due non fa nulla.

**La modalità ad alta sicurezza blocca il controllo.** Con `security.mode: high` nessuna delle due vie funziona. `ignore_relationships` e `relationship_guard: false` vengono ignorati entrambi, e ogni join deve trovarsi nel catalogo approvato. La ridondanza è voluta, così un ruolo di produzione che ha ricevuto la capacità per errore non può comunque uscire dal modello.

**GraphQL** salta V002. Le sue relazioni vengono dal modello, quindi sono già approvate.

**SQL e Cypher** applicano V002 per impostazione predefinita, con l'esclusione a due condizioni descritta sopra.

**pgwire** applica lo stesso controllo dell'SQL. Il commento `--relationship-guard=false` viene rimosso prima che la query raggiunga il database.

---

I livelli si sommano. Un ruolo con accesso per dominio, filtri di riga e colonne mascherate li ha tutti in vigore insieme. Aggiungere una sorgente, una colonna o una relazione non obbliga a toccare ogni regola, perché ogni livello si configura per conto suo e si applica a qualunque query raggiunga ciò che governa.

---

## Modello dei diritti {: #rights-model }

Un ruolo detiene capacità, e una capacità apre una funzionalità: interrogare, registrare sorgenti, modificare il glossario, gestire i controlli di qualità dei dati. Ciò che la funzionalità poi legge o cambia è limitato dai vincoli di lettura e dalle restrizioni di scrittura del ruolo. Nessuna capacità li supera, e nessun ruolo è un superutente. Aggirare la governance delle relazioni è anch'essa una capacità, detenuta dal ruolo standard Modeler, e la modalità ad alta sicurezza la ignora.

Provisa distribuisce ruoli standard, da Viewer fino a Org admin, e voi costruite i vostri ruoli come figli di essi. Ogni ruolo standard svolge un solo compito. Developer scrive il modello e non scrive dati; Data writer scrive dati; Member admin gestisce i membri e i loro ruoli. [Modello di accesso](access-model.md#capabilities) elenca ogni ruolo standard e ciò che aggiunge.

Potete detenere più ruoli, e per impostazione predefinita agite con la loro unione. Ciò che potete fare in un ambiente deriva solo dai ruoli che vi sono assegnati lì, quindi la produzione si restringe assegnandovi ruoli più stretti. [Ambienti](environments.md#authorization) mostra come.

### Ereditarietà dei ruoli {: #role-inheritance }

Diritti ed elenchi di ruoli si ereditano in modo diverso.

| | Il ruolo figlio ottiene |
|---|---|
| **Diritti** (capacità, domini, regioni) | Ciò che al figlio viene dato, ristretto a ciò che detengono i suoi ruoli padre |
| **Elenchi di ruoli** (restrizioni di colonna, e i ruoli che una metrica, funzione o webhook nomina) | Ogni elenco che nomina un ruolo padre ammette anche il figlio, accanto agli elenchi che nominano il figlio |

Un ruolo nomina i suoi padri nella pagina Sicurezza sotto «Eredita da». Un ruolo padre che detiene `query` ed `export` può dare a un ruolo figlio solo `query`. Quel figlio detiene `query`. Salvare `export` sul ruolo figlio viene rifiutato, nominando quel diritto, perché nessun padre detiene `export`. Un ruolo senza padri detiene esattamente ciò che gli date.

Potete dare a un ruolo figlio la portata su un dominio solo se detenete voi quel dominio.

I filtri di riga seguono la stessa logica. Il predicato di riga di un ruolo figlio è la regola propria del figlio AND l'OR delle regole di ciascun padre. Un ruolo padre senza regola di riga ammette ogni riga, quindi un solo padre permissivo toglie quella restrizione al ruolo figlio.

Le proprietà (limite di frequenza, limite di righe, variabili di sessione) vengono prima dal ruolo stesso. Quando un ruolo non ne imposta nessuna, la fornisce il primo antenato che ne dichiara una. I padri vengono cercati in profondità, nell'ordine in cui sono dichiarati.

Nulla nel modello sottrae. Un ruolo che deve mancare di una capacità ereditata ha bisogno di padri più stretti. [Modello di accesso](access-model.md#no-deny) tratta ogni altro uso di un divieto.

## Ruoli: concessi, derivati e meta {: #roles-granted-derived-and-meta }

Tre tipi di ruolo lavorano insieme nel modello di accesso di Provisa. La pagina Ruoli elenca insieme i primi due; un meta-ruolo non viene mai elencato.

### Ruoli concessi {: #granted-roles }

Un ruolo concesso viene assegnato direttamente a un utente. Detiene capacità, accesso ai domini e filtri di riga. Quando un ruolo figlio ha ruoli padre, il figlio detiene ciò che gli viene dato, ristretto a ciò che detengono i ruoli padre. Un ruolo padre che detiene un diritto non lo passa automaticamente a un ruolo figlio. Al figlio il diritto deve essere dato esplicitamente, e al figlio si possono dare solo diritti che almeno un padre detiene. Gli elenchi di ruoli funzionano in modo diverso. Una restrizione di colonna, una metrica, una funzione o un webhook che nomina un ruolo padre ammette anche ogni ruolo figlio. Non serve alcuna azione esplicita. Un ruolo senza capacità non può fare nulla con i dati. Può portare un nome o valori di sessione, essere nominato da un comando, o fare da padre che solo gli elenchi di ruoli nominano.

Per come le voci di maschera si risolvono lungo la catena dei ruoli, vedere [Mascheramento delle colonne](#column-level-masking).

### Assegnazioni in scadenza e inutilizzate {: #expiring-and-unused-grants }

Un'assegnazione che Provisa detiene può terminare. Un'assegnazione concessa con una scadenza non è più detenuta da quell'istante, a ogni richiesta. Un ruolo può indicare `inactivity_days`: un'assegnazione di quel ruolo da cui nessuna richiesta è dipesa per più tempo, contato dal più recente tra l'ultimo uso e la creazione, viene rimossa. I ruoli che provengono dai claim o dalle mappature dei ruoli di un provider di identità sono limitati nel tempo dal provider; impostatene lì la scadenza. I ruoli derivati e i meta-ruoli non scadono mai.

Una richiesta è dipesa da un ruolo quando quel ruolo l'ha servita da solo o, quando la richiesta agisce come più ruoli, quando una restrizione di colonna di una tabella che l'istruzione ha letto nomina il ruolo. Agire come «Tutti» non conta come usato ogni ruolo detenuto. L'ultimo uso di un'assegnazione è registrato al massimo una volta al giorno.

Ogni 15 minuti la scansione di ogni organizzazione elimina le assegnazioni scadute e inutilizzate e registra ciascuna nel registro amministrativo come `role.expired` o `role.removed_inactive`. Dove la posta in uscita è configurata, anche in un deployment con una sola organizzazione, il titolare e gli amministratori dell'organizzazione ricevono un'email `auth.role_grant_notice_days` giorni (7 di default) prima che un'assegnazione termini, e gli amministratori ne ricevono una quando viene rimossa; dove la posta non è configurata, la voce del registro fa da traccia. Questi avvisi sono inviati qualunque sia la preferenza email dell'utente.

### Assegnazioni per indirizzo email {: #grants-by-email-address }

Un'assegnazione di ruolo può nominare una persona con il suo indirizzo email invece che con il suo id utente. Ogni accesso registra se l'identity provider ha verificato l'indirizzo email della persona. Un'assegnazione per email si collega solo a un account il cui indirizzo è stato verificato dall'identity provider all'accesso. Un indirizzo digitato dal titolare di un account su un account locale, o uno che il provider non ha mai verificato, non corrisponde a nessuno. L'assegnazione resta in attesa come assegnazione pendente finché una persona non accede con quell'indirizzo verificato, momento in cui si collega.

L'assegnazione va alla persona di cui l'identity provider si fa garante. Una persona che controlla un nome utente non controlla automaticamente le assegnazioni indirizzate all'email di quel nome.


### Ruoli derivati {: #derived-roles }

Un ruolo derivato proviene dagli attributi di un utente. L'organizzazione dichiara quali attributi diventano ruoli (`derived_roles`), ciascuno con una descrizione. Per ogni attributo dichiarato `a` il cui valore `v` è fornito dagli attributi dell'utente, l'utente detiene il ruolo padre `a` e il suo ruolo di valore `a__v`: `region = eu` dà `region` e `region__eu`. Senza valore, nessuno dei due ruoli.

Il registro proprio dell'organizzazione su un membro prevale su ciò che fornisce il provider di identità. Quando entrambi nominano lo stesso attributo, si usa il valore dell'organizzazione e quello del provider viene segnato come sostituito.

I ruoli derivati non portano diritti e non vengono mai assegnati a mano. Una restrizione di colonna, una maschera o una regola di riga li nomina esattamente come nomina un ruolo concesso; una richiesta li nomina in `X-Provisa-Role` e agisce come essi.

Nella pagina Ruoli ogni attributo dichiarato è un ruolo padre contrassegnato come *derivato*, con i suoi ruoli di valore elencati sotto man mano che i loro valori compaiono. **+ Ruolo → Derivato da un attributo** ne dichiara uno. Il suo pannello mostra l'attributo, la sua descrizione, i valori visti finora e ogni maschera, regola di riga e restrizione di colonna che nomina esso o uno dei suoi ruoli di valore. Non ha controlli per concederlo. La descrizione di un ruolo di valore è generata: «Posseduto quando l'attributo region dell'utente è eu».

Dichiarateli nella configurazione come elenco:

```yaml
derived_roles:
- attribute: region
  description: The subsidiary a member works for; region__eu marks EU staff.
```

Pensate a un JWT: i suoi claim sono fatti sulla persona. I ruoli derivati trasformano fatti scelti in ruoli, così che una restrizione di colonna possa rivolgersi a essi senza creare un ruolo per combinazione.

### Meta-ruoli {: #meta-roles }

Quando una richiesta nomina più di un ruolo, Provisa costruisce un meta-ruolo effimero identificato come `meta:<ids sorted, joined by +>`. È un unico figlio di ogni ruolo dell'insieme nominato. L'intera pipeline viene poi eseguita con esso come un normale ruolo singolo.

I diritti sono l'unione di quelli di ogni membro. I filtri di riga sono l'OR del filtro risolto di ogni membro; se un membro che legge una tabella non ha filtro, non ne ha nemmeno il meta-ruolo. Nessun filtro significa tutte le righe. Un meta-ruolo non viene mai memorizzato, elencato né esportato. Viene ricostruito dai suoi membri quando il modello cambia.

Le colonne di ogni riga sono mascherate e mostrate secondo i ruoli il cui filtro di righe ha ammesso quella riga. Tra questi ruoli si applica la lettura meno restrittiva della colonna, e un ruolo che non ha ammesso la riga non contribuisce in nulla a come viene letta. Le maschere si applicano dove la tabella viene letta, prima di ogni join o aggregazione, così un'aggregazione legge i valori mascherati. Le scritture sono verificate allo stesso modo: una colonna viene scritta su una riga solo dove un ruolo che detiene una restrizione di scrittura su quella colonna ammette la riga.

Il record di audit nomina ogni ruolo agente, non l'id del meta-ruolo. Poiché un meta-ruolo non viene mai memorizzato, non ha una descrizione propria. Ovunque ne venga mostrata una, la sua descrizione è quella dei suoi membri, ogni id con la propria.

### Descrizioni {: #descriptions }

Ogni ruolo e ogni regola di riga dice a cosa serve. Una revisione degli accessi legge chi può vedere cosa e perché. Un ruolo o una regola che nessuno sa spiegare è uno che nessuno può rivedere, quindi la descrizione è obbligatoria. Un ruolo, un ruolo padre derivato o una regola di riga con descrizione vuota viene rifiutato dal caricamento della configurazione, dall'API di amministrazione e dalla UI, con il motivo. Gli elenchi Ruoli e Regole di riga mostrano ogni descrizione, e i loro pannelli di dettaglio la mostrano e la modificano.

Un ruolo ha una sola descrizione, non una per dominio. Un ruolo generale che non descrive le sue responsabilità in un particolare dominio significa che quel dominio ha bisogno di un ruolo proprio, di solito un figlio del ruolo generale, che ne eredita i diritti e descrive cosa fa lì.

### Come una richiesta nomina i ruoli {: #how-a-request-names-roles }

Un client invia un ruolo, o un insieme separato da virgole, in `X-Provisa-Role`. Ogni ruolo nominato deve essere detenuto. Un ruolo non assegnato all'identità viene rifiutato per nome.

Diritti e dati seguono solo i ruoli con cui agisce la richiesta. Detenere un ruolo non significa agire come esso. Un ruolo è quel ruolo; due o più agiscono come il loro meta-ruolo. Un ruolo agente che portasse con sé i diritti di ogni ruolo detenuto non significherebbe nulla, quindi una richiesta ottiene il privilegio minimo e il record di audit nomina esattamente ciò che ha agito.

I ruoli derivati nominati entrano come qualificatori. Un qualificatore non ha diritti, accesso ai domini, maschere o filtri di riga propri, quindi non è membro dei diritti del meta-ruolo. Come membro senza maschere smaschererebbe ogni colonna, e come membro che non legge alcuna tabella porrebbe fine a ogni OR di filtri di riga. Entra solo negli elenchi di ruoli. Una restrizione di colonna o una voce di maschera che nomina `region__eu` raggiunge una richiesta che nomina quel qualificatore insieme a un ruolo concesso.

Un client MCP non agisce mai oltre i ruoli che gli sono stati dati. Un client remoto nomina solo ruoli che il principal del suo token detiene. Un client stdio locale nomina solo ruoli all'interno dell'insieme fissato in `mcp.role` (`PROVISA_MCP_ROLE`), e agisce come quell'insieme quando non ne nomina nessuno; qualsiasi altro ruolo viene rifiutato per nome. Un client locale agisce per il principal indicato in `mcp.principal` (`PROVISA_MCP_PRINCIPAL`), l'id utente che il token di accesso di quella persona porta, così i diritti di quella persona restringono il ruolo fissato esattamente come restringono le query della stessa persona su qualsiasi altro client. Un server MCP locale la cui configurazione non indica alcun principal rifiuta ogni chiamata, nominando l'impostazione; uno che indica un principal che non è nell'organizzazione rifiuta anch'esso ogni chiamata.

Un client MCP chiede con quale ruolo agisce tramite lo strumento MCP `describe_role`. La risposta è quel ruolo e a cosa serve (un meta-ruolo con ciascuno dei suoi membri), e i ruoli a cui il client può passare, ciascuno con la sua descrizione. Non contiene mai una regola di riga, una maschera, una restrizione di colonna o una condizione. Provisa non dice mai a un client perché un risultato è stato ristretto, e un risultato non porta alcun indicatore «filtrato», perché i dati di un ruolo sono tutta la sua vista, e un motivo per ciò che manca inviterebbe a sondarlo.

### Cosa significa `+` {: #what-means }

`+` compare in due punti, con un significato diverso in ciascuno.

**In una voce di restrizione.** `analyst+region__eu` in una lista `visible_to` o `to` significa che il lettore li detiene tutti: `analyst` E `region__eu` contemporaneamente. Una voce che non è un composto è un ruolo singolo. Tra le voci di una lista la regola è una qualsiasi: un lettore supera la restrizione se detiene una voce qualsiasi.

**In un id di meta-ruolo.** `meta:analyst+engineer` è l'identificatore del server per il meta-ruolo dell'insieme {analyst, engineer}. I suoi diritti sono l'unione di entrambi. Un client non nomina mai direttamente l'id del meta-ruolo; nomina i ruoli che detiene, e il server costruisce il meta-ruolo.

### Regole di colonna ABAC come semplice RBAC {: #abac-column-rules-as-plain-rbac }

Una politica basata sugli attributi chiede: «questo utente, con questi attributi, può vedere questa colonna?» RBAC chiede: «quali ruoli possono vedere questa colonna?» Le voci composte e i ruoli derivati le rendono la stessa domanda.

«Smascherare questa email solo per un analista nell'UE» è una voce di maschera `{to: [analyst+region__eu], mask: null}`. Qualsiasi lettore che detenga sia il ruolo `analyst` sia il ruolo derivato `region__eu` legge la colonna non mascherata, senza linguaggio di policy e senza un ruolo per combinazione.

Il compromesso è il calcolo al posto dell'enumerazione. Un piccolo catalogo di ruoli mantiene bassa la manutenzione, ma «chi può vedere questa email UE?» diventa una risposta calcolata. Le voci composte vengono valutate rispetto alle assegnazioni e ai claim di ogni utente. Provisa può rispondere in entrambe le direzioni perché il modello è un'unica definizione. Il controllo di accesso dell'editor di colonne (`POST /admin/masks/check`) esegue questa valutazione per un insieme di ruoli scelto.

### Vantaggi {: #benefits }

- Una regola di colonna ABAC diventa una voce di restrizione di colonna RBAC.
- Un piccolo catalogo di ruoli invece di un ruolo per combinazione.
- Un'unica definizione che coordina le regole di ogni regione.
- Privilegio minimo e un record di audit esatto per richiesta.

### Buone pratiche {: #best-practices }

- Mantenete il catalogo dei ruoli piccolo quanto l'organizzazione lo consente.
- Ereditate all'interno di un asse (anzianità, livello di autorizzazione). Componete tra assi indipendenti (ruolo + regione, ruolo + reparto).
- Mettete per prime le voci di maschera più specifiche. Una voce precedente vince anche quando il lettore ne detiene una successiva.
- Verificate l'accesso effettivo con `POST /admin/masks/check` prima di distribuire una combinazione in produzione.

## Modello dei permessi di colonna {: #column-permission-model }

Ogni colonna ha un modello di permessi che controlla l'accesso in lettura, scrittura e mascheramento per ruolo.

### Visibilità a tre livelli {: #three-tier-visibility }

| Livello | Condizione | Risultato |
| ------ | ----------- | -------- |
| **Nascosta** | Ruolo non in `visible_to` | Colonna assente da schema e catalogo |
| **Mascherata** | Ruolo in `visible_to`; la prima voce di maschera che detiene ha una `mask`, o la colonna ha maschere e non ne detiene nessuna | Colonna visibile, valore sostituito nell'output |
| **Non mascherata** | Ruolo in `visible_to`; la prima voce di maschera che detiene non ha `mask`, o la colonna non ha maschere | Accesso completo in lettura |

### Colonne pubbliche {: #public-columns }

Ogni colonna ha uno `scope`, impostato nel file del modello, tramite l'API di amministrazione o nella pagina Tabelle. L'ambito dice fin dove una colonna arriva oltre il dominio della sua tabella, e solo `visible_to` dice chi la legge. In ogni ambito, un `visible_to` vuoto significa nessun ruolo. Un editor di tabelle può restringere l'ambito di una colonna. Allargarlo serve la colonna a più ruoli, quindi richiede il diritto che richiede una modifica di una restrizione di colonna. Una colonna in fase di registrazione viene confrontata con `domain`, quindi registrarla come `public` è un allargamento. Su una colonna con un tag sensibile, qualsiasi cambio di ambito richiede il diritto di governare i dati sensibili. Un cambio rifiutato nomina la colonna e il diritto.

| Ambito | Servita a |
| ------- | ----------- |
| `domain` (predefinito) | I ruoli che raggiungono il dominio della tabella, come dice `visible_to`. Fuori dal dominio la colonna non esiste. |
| `listed` | Gli stessi ruoli. Ogni ruolo dell'organizzazione vede inoltre il nome della tabella e il nome della colonna nel catalogo, e nient'altro. |
| `public` | Gli stessi ruoli, e anche i ruoli che non raggiungono il dominio della tabella, come dice `visible_to`. Ogni ruolo dell'organizzazione vede i nomi e le descrizioni. |

Pubblicare una colonna rimuove la condizione di dominio per quella colonna e nient'altro:

- A un ruolo fuori dal dominio viene servita la tabella con le sole colonne pubbliche. Le altre colonne della tabella, e le tabelle che non pubblicano nulla, restano fuori dal suo schema, dal suo catalogo e dal suo SQL.
- Il `visible_to` proprio della colonna decide ancora chi: una colonna pubblica ristretta a un ruolo è pubblica solo per quel ruolo.
- Maschere, filtri di riga, limiti di riga e protezione delle relazioni si applicano come all'interno del dominio. Senza filtro di riga per il ruolo, le colonne pubblicate vengono lette senza filtro; un filtro di riga sulla tabella o sul suo dominio si applica comunque.
- Una relazione viene servita quando lo sono le colonne di entrambe le estremità.
- Una colonna di parametro di una tabella API (un argomento di percorso o di query) non è un dato e non pubblica nulla.

La regola è la stessa su ogni superficie, perché ognuna legge lo schema compilato del ruolo: GraphQL, SQL (HTTP, pgwire, Flight, JDBC), Cypher e Bolt, gRPC, REST e JSON:API, i cataloghi Flight e MCP e gli elenchi di amministrazione. Un ambito che non è uno dei tre valori viene rifiutato al salvataggio di una colonna.

### Restrizioni di scrittura {: #write-restrictions }

La lettura di una colonna è controllata dalla sua restrizione di colonna (`visible_to`). La restrizione è un elenco di ammissione, e una che non elenca alcun ruolo significa che nessun ruolo può leggere la colonna. Registrare una tabella mette il ruolo che registra e i ruoli di lettura predefiniti della vostra organizzazione nel `visible_to` di ogni colonna. I ruoli di lettura predefiniti sono un'impostazione dell'organizzazione, Viewer a meno che ne scegliate altri, e cambiarla non riscrive mai una colonna già registrata. La scrittura è controllata per tabella con `write_grants`. Per impostazione predefinita una tabella non ha alcuna autorizzazione, quindi nessun ruolo può scriverci.

Una restrizione di scrittura indica che cosa un ruolo può scrivere in una tabella con un'operazione (`insert`, `update` o `delete`):

| Campo | Scopo |
| ------- | --------- |
| `columns` | Le colonne che un `INSERT` può elencare o un `UPDATE` può impostare |
| `rows` | Le righe che un `UPDATE` o un `DELETE` può toccare (un predicato SQL) |
| `check` | Ciò che ogni riga scritta da un `INSERT`, o lasciata da un `UPDATE`, deve soddisfare (un predicato SQL) |
| `presets` | Colonne che l'autorizzazione imposta da sé, da una variabile di sessione, da un letterale o dal momento della scrittura. L'istruzione non può fornirle. |

Se si omette `rows` o `check`, l'autorizzazione prende il filtro di righe in lettura del ruolo sulla tabella, così un ruolo scrive le righe che legge. `"TRUE"` significa ogni riga.

Un'unica ammissione decide ogni scrittura su ogni superficie, in quest'ordine: il ruolo detiene il diritto `write`; detiene un'autorizzazione per l'operazione sulla tabella; ogni colonna scritta dall'istruzione è nell'autorizzazione; i preset vengono aggiunti; `rows` viene combinato con AND nel `WHERE`; e `check` viene valutato sulle nuove righe prima che venga inviato qualcosa alla sorgente. Un rifiuto nomina la tabella, il ruolo e l'operazione.

Una scrittura che la restrizione ammette richiede comunque l'entitlement della persona alla tabella e a ogni colonna che nomina, e altrimenti viene rifiutata.

Le istruzioni più ampie richiedono autorizzazioni più ampie. `TRUNCATE` richiede un'autorizzazione `delete` su ogni riga. `MERGE` richiede un'autorizzazione `insert` e una `update` su ogni riga. `INSERT ... ON CONFLICT DO UPDATE` richiede un'autorizzazione `update` su ogni riga senza preset. `COPY` richiede un'autorizzazione `insert` senza preset.

GraphQL offre a ogni ruolo un campo di mutazione per esattamente le operazioni per cui detiene autorizzazioni, con le colonne dell'autorizzazione. Un ruolo figlio eredita le autorizzazioni del padre, le proprie per prime. Un meta-ruolo detiene il ripiegamento delle autorizzazioni dei suoi membri: l'unione delle colonne, l'OR di `rows` e `check`, e solo i preset condivisi da tutti i membri. Nell'interfaccia di amministrazione, la sezione **Scritture** di una tabella elenca e modifica le sue autorizzazioni.

### Esempio {: #example }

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

In questo esempio:

- `email`: admin vede `alice@example.com` e può aggiornarla su qualsiasi riga; analyst e viewer vedono `a***@example.com` e non possono scrivere
- `salary`: admin e hr vedono il valore reale; hr può aggiornarlo sulle righe che hr può leggere, perché l'autorizzazione non indica `rows`; ogni altro ruolo visibile vede `0`
- `created_at`: ogni ruolo costruito su viewer può leggerlo, nessun ruolo lo fornisce, e un insert di hr lo imposta al momento della scrittura

## Autorizzazione delle mutazioni {: #mutation-authorization }

Una mutazione registrata (GraphQL remoto, OpenAPI, gRPC, Hasura) supera due controlli. Il ruolo deve avere la capacità globale `write` e il comando deve essergli assegnato tramite `visible_to`; un elenco vuoto non lo assegna a nessun ruolo. Un comando non ha un elenco `writable_by`, e la configurazione ne rifiuta uno indicandolo per nome.

Se qualcosa sia una scrittura lo decide il suo contratto, non ciò che dichiara chi chiama. Un `SELECT` che chiama una funzione di tipo mutazione viene trattato come scrittura e passa gli stessi due controlli, quindi non si può eseguire una mutazione travestendola da lettura. Segnare una mutazione come sicura in lettura richiede la capacità `access_config` e viene registrato come decisione di governance. Nessuna richiesta può sottrarsi.

## Visibilità dello schema {: #schema-visibility }

Ogni ruolo ha il proprio schema GraphQL. Compaiono solo le tabelle dei domini nel suo `domain_access` (`"*"` indica tutti), e una colonna assente da `visible_to` per quel ruolo manca anche dall'SDL. Ciò che il ruolo non può leggere, non lo vede.

## Sicurezza a livello di riga (RLS) {: #row-level-security-rls }

Un filtro di riga è un predicato `WHERE` per una tabella e un ruolo, aggiunto dopo la compilazione e prima dell'esecuzione.

```yaml
rls_rules:
  - table_id: orders
    role_id: analyst
    filter: "region = current_setting('provisa.user_region')"
    description: Analysts read only their own region's orders.
```

Il filtro viene unito in AND alla clausola `WHERE` della query, sia per le letture sia per `UPDATE` e `DELETE`.

### I diritti di una regola {: #a-rules-rights }

Ogni regola contiene un predicato e un insieme di `rights`, tra `R`, `U` e `D`, le tre cose che si possono fare a una riga esistente. Una regola che non ne indica nessuno è una regola `R`. Un diritto sta in al massimo una regola di un ruolo su una tabella, un dominio, un tag o un'azione, e un salvataggio che lo mette in una seconda viene rifiutato per nome, qualunque via abbia seguito. Due regole possono condividere un predicato.

```yaml
rls_rules:
  - table_id: orders
    role_id: analyst
    rights: [U, D]
    filter: "owner_role IN (current_setting('provisa.acting_roles'))"
    description: Analysts update only the orders their own role owns.
```

Una regola si limita a restringere. L'R o RW del ruolo sul modello è il tetto, e RW include create, che non ha una riga da restringere. Ogni diritto si risolve in un unico predicato semplice, quindi una lettura è ancora un filtro spinto in basso. Le letture compilano solo le regole `R`. La regola `U` di un ruolo viene messa in AND nel suo `UPDATE`, e la sua regola `D` nel suo `DELETE`, accanto alla sua restrizione di scrittura. Una regola `U` o `D` su un ruolo con la sola R non fa nulla. Un ruolo senza regola per un diritto lo esercita su ogni riga che la sua autorizzazione consente, quindi una regola `U` non restringe una cancellazione. Una regola di dominio e una regola di tag raggiungono le loro tabelle come fa una regola `R`, e un ruolo figlio prende le regole dei suoi padri dello stesso diritto. Le righe di un'azione vengono solo lette, quindi la regola di un'azione contiene solo `R`. `TRUNCATE`, `MERGE` e `INSERT ... ON CONFLICT DO UPDATE` non possono portare una regola `U` o `D`, quindi a un ruolo che ne ha una vengono rifiutati per nome.

Gli oggetti semantici sono anch'essi modelli. Le tabelle del modello del dominio meta e i `_terms` del dominio ontology accettano regole `U` e `D`, e il model store le applica a ogni scrittura di uno di essi, qualunque via abbia seguito: GraphQL, REST o MCP. La scrittura viene rifiutata per nome quando una riga che tocca è fuori dalla regola, e non scrive nulla. Un contratto appartiene al suo prodotto, quindi salvarne uno è soggetto alla regola su `data_products`. Le colonne di una regola sono quelle del modello, e una colonna che solo la sua vista `*_meta` o `*_ontology` contiene viene letta dalla vista. Viene ristretta solo una persona: un caricamento di configurazione, una ricostruzione, un deployment e lo scheduler non hanno alcuna persona che agisce, e nessuna regola li vincola.

Un data product viene modificato da un org admin, che detiene `data_product_rw` senza regole `U` o `D`, o dal suo proprietario. Nessuno scrive una regola per possedere un prodotto. Nominare un ruolo nel campo Owner di un prodotto dà a quel ruolo `data_product_rw` con regole `U` e `D` che leggono `owner_role IN (current_setting('provisa.acting_roles'))`, e un figlio del ruolo prende lo stesso. Queste vengono ricavate dai campi Owner, non memorizzate, quindi Security non le mostra né le modifica e il campo Owner è il modo in cui cambiano. Un ruolo che non possiede più alcun prodotto non detiene alcuna concessione. È solo il comportamento predefinito. Un org admin può dare a un ruolo proprio `data_product_rw` senza regole, o con una regola su `domain_id`. Un ruolo che detiene `data_product_rw` in quel modo conserva la sua concessione e le sue regole quando viene nominato proprietario.

Un filtro legge la richiesta tramite `current_setting('provisa.<name>')`. La richiesta collega `user_id` dall'identità che ha effettuato l'accesso, `role` dal ruolo che agisce, `acting_roles` con i ruoli con cui agisce e ogni claim scalare del token, in minuscolo e con trattini bassi al posto dei trattini. `provisa.user_id` è sempre l'identità che ha effettuato l'accesso, e nessun claim può sostituirla.

Una richiesta può agire come più ruoli, quindi `acting_roles` contiene più valori. Leggetelo come un solo membro di un elenco `IN`, `owner_role IN (current_setting('provisa.acting_roles'))`, e si espande in un valore per ruolo. Altrove sono gli id dei ruoli uniti da virgole. Contiene i ruoli con cui si agisce e i loro antenati, quindi una regola che nomina un ruolo proprietario ammette un figlio di esso.

Le variabili di sessione di Hasura mantengono il loro nome. `X-Hasura-User-Id` è `hasura_user_id`, letto dal claim `x-hasura-user-id` del token (al primo livello o dentro l'oggetto dei claim di Hasura, come `https://hasura.io/jwt/claims`) oppure dall'attributo `hasura_user_id` registrato per il membro. Un filtro Hasura importato su `X-Hasura-User-Id` legge quindi `provisa.hasura_user_id`.

Sotto i valori della richiesta stanno i `session_vars` configurati del ruolo, che la richiesta sovrascrive. Un ruolo che eredita prende le costanti dei suoi antenati sotto le proprie, e per ogni nome vince il ruolo più vicino. `user_id`, `role`, `acting_roles`, `region` e `org` vengono dalla richiesta o dal nodo e non si possono configurare come costanti. In modalità non protetta un header `x-provisa-session-<name>` collega `<name>`. Una variabile non collegata da nessuna parte vale NULL, e un filtro su di essa non trova righe.

Una costante di ruolo funziona all'opposto di un ruolo derivato. Un ruolo derivato trasforma in ruolo un valore che un membro possiede. Una costante di ruolo dà un valore a ogni richiesta fatta con quel ruolo, e una regola di riga la legge come legge un claim. La costante può essere un riferimento `${env:NAME}` o `${secret:NAME}`, risolto dallo stesso risolutore di ogni altro riferimento quando una query lo usa. Il modello conserva il riferimento, mai il valore, e un riferimento che non si risolve in nulla fa fallire la query indicando la costante. Una volta risolto, il valore fa parte della query: le registrazioni di Provisa sono coperte dall'oscuramento centralizzato, ma i log propri di una sorgente federata sono fuori dalla portata di Provisa.

## Mascheramento a livello di colonna {: #column-level-masking }

Il mascheramento è definito come una lista ordinata su ogni colonna. La prima voce che il lettore detiene decide cosa vede.

| Tipo di maschera | Tipi di colonna supportati | Espressione SQL |
| ----------- | ----------------------- | --------------- |
| `regex` | Stringa (varchar, char, text) | `REGEXP_REPLACE(col, pattern, replace)` |
| `constant` | Qualsiasi | Valore letterale (`NULL`, `0`, una stringa personalizzata) |
| `truncate` | Data/Timestamp | `DATE_TRUNC(precision, col)` |

Ogni voce ha una lista `to` che nomina i lettori a cui si rivolge, e una `mask` facoltativa. Una voce senza `mask` significa non mascherato per quei lettori. L'ultima voce dell'elenco può omettere `to`; vale per ogni altro lettore, e un elenco ne contiene al massimo una.

L'espressione di maschera viene spinta nella proiezione SQL SELECT. Il database restituisce il valore mascherato; i dati non mascherati non attraversano mai la rete per i ruoli mascherati. Le colonne mascherate sono inoltre bloccate nelle clausole `WHERE` e `HAVING` (protezione dei predicati del livello 5) per impedire di dedurre valori tramite filtri.

**Una maschera copre ogni nome della colonna, non una colonna correlata.** Una colonna letta con il suo alias o con il suo nome fisico è mascherata allo stesso modo. Una maschera non nasconde una chiave che una relazione approvata unisce a una colonna che il ruolo può vedere, perché il join confronta i valori reali, quindi la colonna correlata mostra ciò che contiene la chiave mascherata. Mascherate anche la colonna correlata, oppure non approvate la relazione per quel ruolo.

**Nessuna voce detenuta significa completamente mascherato.** Quando una colonna ha una maschera, un lettore che non detiene alcuna voce la legge completamente mascherata: `****` per una colonna di testo, `NULL` per ogni altro tipo. Solo una voce dà accesso non mascherato. Perché i lettori che la lista non nomina leggano senza maschera, terminatela con una voce esplicita senza `to` né `mask`. Una colonna senza maschere non cambia.

**Una voce che nessun lettore raggiunge viene rifiutata.** Il salvataggio di una lista di maschere che la contiene viene rifiutato con `You have defined a mask that is not reachable: ` seguito dalle voci irraggiungibili, ciascuna nominata dai suoi ruoli. Vale per l'interfaccia di amministrazione, l'API di amministrazione e il caricamento di una configurazione.

**Negare con l'ordine.** Una voce precedente vince anche quando il lettore ne detiene anche una successiva più permissiva. Perché i collaboratori esterni vedano sempre uno stipendio mascherato, qualunque altro ruolo abbiano, mettete la voce dei collaboratori prima della voce non mascherata. Un ruolo non perde mai ciò che eredita dal padre, ma una voce di maschera posta prima nella lista si applica per prima.

**Meta-ruoli.** La catena di un meta-ruolo include i ruoli di ogni membro, i loro antenati e i ruoli derivati nominati. Una voce che nomina qualsiasi membro raggiunge il meta-ruolo. Una voce precedente, detenuta da un altro membro, si applica comunque per prima.

**Verificare l'accesso.** `POST /admin/masks/check` accetta una lista di maschere e un insieme facoltativo di ruoli, e restituisce quale voce si applica per quei ruoli più le voci che nessun lettore può raggiungere. Protetto da `masking_config`.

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

## Governance delle risposte delle azioni {: #governing-action-responses }

Ciò che restituisce una funzione tracciata o un webhook è governato come le righe di una tabella. Provisa collega le righe restituite come una relazione le cui colonne sono l'output dichiarato dell'azione: `output_columns` per una funzione, `inline_return_type` per un webhook, oppure le proprietà dell'oggetto del `return_schema` di tipo array di una funzione. Quella relazione passa poi per la stessa fase di governance di qualunque lettura di tabella, su una CTE VALUES che contiene le righe, quindi sicurezza di riga, mascheramento e visibilità non vengono reimplementati per le azioni.

Valgono tre regole, nello stesso ordine di una tabella:

- **Filtro di riga.** La regola RLS del ruolo salvata per l'azione con il suo nome (`upsertRlsRule` con `actionName`), oppure la regola del dominio dell'azione se questa non ne ha una propria. Il predicato viene verificato rispetto al contratto al salvataggio, come per una regola di tabella.
- **Restrizioni di colonna.** Una colonna del contratto che dichiara `visible_to` viene esclusa per ogni ruolo che l'elenco non include. Una colonna che non lo dichiara fa parte della forma pubblica dell'azione e resta.
- **Maschere.** Una colonna del contratto porta `masks`, lo stesso elenco ordinato di una colonna di tabella.

L'ereditarietà dei ruoli risolve la catena per tutte e tre. Se una risposta restituisce una colonna fuori dal contratto dichiarato, la chiamata fallisce con un 502, così nulla passa senza governance. Un'azione che non dichiara colonne restituisce uno scalare, che non ha nulla da collegare, e lo restituisce così com'è. L'invocazione di prova dell'amministrazione riporta quali filtri, esclusioni e maschere sono stati applicati, e l'istruzione governata finisce nel log di audit delle query.

## Campionamento {: #sampling }

Ogni ruolo riceve un campione dei risultati, 100 righe per impostazione predefinita, a meno che non abbia la capacità `full_results`. La dimensione si imposta con `server.limits.default_row_limit` o la variabile d'ambiente `PROVISA_DEFAULT_ROW_LIMIT`.

## Registrazione di audit {: #audit-logging }

Ogni query che tocca un asset di un dominio viene scritta in `query_audit_log`. Il log appartiene all'organizzazione. Il registro della piattaforma con organizzazioni, utenti e inviti non contiene voci di audit. Il log di ogni organizzazione è una tabella nel suo schema, nell'archivio che l'organizzazione indica per le proprie registrazioni in ogni regione che sceglie. Un'organizzazione senza regioni lo tiene nel database del piano di controllo del deployment, accanto al suo modello.

Una riga registra `tenant_id` (l'organizzazione), `user_id`, `role_id`, un hash SHA-256 del testo della query, il testo stesso (cifrato), `table_ids` e `table_names`, `source`, `status_code`, `duration_ms`, il percorso e il numero di righe, ciò che è stato applicato all'istruzione e `logged_at`. Il testo è cifrato con la chiave dell'organizzazione se ne ha impostata una, altrimenti con quella del deployment. Un deployment senza provider di cifratura lo conserva in chiaro. In ogni caso non compare mai nelle tabelle operative interrogabili e viene decifrato solo per letture amministrative autorizzate.

Il log accetta solo aggiunte, a livello del database stesso: le regole di PostgreSQL rendono `DELETE` e `UPDATE` su `query_audit_log` operazioni nulle. Due indici, `(tenant_id, logged_at)` e `(user_id, logged_at)`, rendono veloci le query di conformità per organizzazione e per utente su un intervallo di tempo.

### Quando un record non può essere salvato {: #when-a-record-cannot-be-saved }

L'impostazione `audit.failure_level` stabilisce che cosa fa un'istruzione quando il suo record di audit non può essere salvato. Si trova nella scheda Sicurezza della pagina delle impostazioni, nell'API delle impostazioni e nel file di configurazione come `audit.failure_level` (`PROVISA_AUDIT_FAILURE_LEVEL` nell'ambiente). Solo un amministratore della piattaforma può modificarla. Ogni modifica fatta lì viene registrata nella cronologia amministrativa, e così un cambio del livello che viene dalla modalità di sicurezza o da una configurazione caricata.

| | Massimo impegno (predefinito) | Garantito |
|---|---|---|
| Quando nasce il record | Alla fine dell'istruzione, in memoria. Un processo di scrittura in background lo salva, di solito entro un ventesimo di secondo. | Prima che l'istruzione venga eseguita. Chi, che cosa e quando vengono salvati, e la richiesta attende che sia fatto. L'esito (stato, righe, durata) segue in background. |
| L'archivio di audit è fuori servizio | Le istruzioni continuano a essere eseguite. Fino a 10.000 record del log di ogni organizzazione attendono nella memoria di ogni worker; quelli successivi vengono scartati e contati. | Le istruzioni vengono rifiutate subito con l'errore `query.audit_unavailable`. Riprendono appena l'archivio torna disponibile. |
| Come lo si scopre | Un errore nel log del server, la metrica `provisa.audit.records_dropped` e un avviso in `/health` e nella panoramica di amministrazione. Quando l'archivio torna, il log riceve una voce di lacuna: quando la lacuna è iniziata e finita e quanti record mancano. | Un errore nel log del server, la metrica `provisa.audit.statements_refused` e un avviso in `/health` e nella panoramica di amministrazione. |
| Un server viene arrestato o riavviato in modo ordinato | Provisa scrive prima ciò che è in memoria. Se l'archivio è ancora fuori servizio, il numero dei record mancanti e i dinieghi non salvati vengono conservati nella cartella dati del server. Vengono scritti dopo il riavvio, appena l'organizzazione è in uso. | Lo stesso, per gli esiti che non è stato possibile salvare. L'avvio di un'istruzione che è stata eseguita non resta mai in attesa in memoria. |
| Un processo del server viene terminato forzatamente | I record ancora in memoria vanno persi, e così il suo conteggio dei record scartati. Nessuna voce di lacuna lo segnala. | Ogni istruzione che è stata eseguita è nel log. Quella il cui esito non è stato salvato riporta «esito sconosciuto». |

Entrambi i livelli coprono letture, scritture, ogni istruzione di una richiesta che ne contiene più d'una e le risposte date dalla cache, su ogni protocollo.

Garantito aggiunge a ogni istruzione il tempo di un commit. Le istruzioni che arrivano insieme condividono un commit. Quando l'archivio si blocca invece di dare errore, le prime istruzioni attendono fino a 6 secondi prima di essere rifiutate, e le successive vengono rifiutate subito. Provisa chiede una volta al secondo a un archivio fuori servizio se accetta di nuovo record, e l'avviso scompare quando lo fa. L'archivio di ogni organizzazione è valutato a sé, quindi uno bloccato rifiuta solo le istruzioni della propria organizzazione. Esiti, dinieghi e voci di lacuna sono separati allo stesso modo: il log di ogni organizzazione ha la propria coda e il proprio processo di scrittura in background. Una chiamata a un archivio che non risponde mai viene chiusa dopo 30 secondi, insieme alla sua connessione, e ritentata. Se è stata chiusa durante il commit, Provisa chiede prima all'archivio se il commit è avvenuto, così nessun record viene salvato due volte. Finché l'archivio non ha concluso quel commit, in quel log non viene scritto altro.

Un record riporta anche lo stadio del suo ambiente, che si trova nel control plane. Un log che una regione tiene in un archivio proprio ha quindi bisogno anche del control plane. Finché il control plane non è disponibile, i suoi record attendono, e vengono scartati e contati, come quando è fuori servizio l'archivio stesso.

Salvato significa confermato con un commit nel database che contiene il log di audit dell'organizzazione. Un record confermato è durevole quanto lo consente la configurazione di quel database: un server PostgreSQL con `synchronous_commit` disattivato, o una replica promossa prima di avere il commit, può perderlo.

Con Garantito il log tiene un'istruzione in due righe che condividono un id: il suo avvio in `query_audit_start` e il suo esito in `query_audit_log`. Nessuna delle due righe viene mai modificata, quindi il log continua ad accettare solo aggiunte. Le tabelle operative `query_audit_log` e `queries` le uniscono per voi. La loro colonna `outcome` riporta `recorded`, oppure `unknown` per un'istruzione il cui esito non è nel log: è ancora in esecuzione, o il suo processo è terminato prima. Le voci di lacuna sono nella tabella operativa `query_audit_gap`.

Alcune istruzioni possono essere nel log senza essere state eseguite. Quando una richiesta rinuncia mentre il suo avvio viene salvato, l'esito è il rifiuto, con stato 503. Quando una richiesta rinuncia prima, il log non ha alcun avvio. Una richiesta può anche fallire tra il suo avvio e l'origine. Un avvio simile ha un esito quando Provisa ha potuto dire come è finito, e altrimenti riporta `unknown`. Lo stesso vale per un avvio il cui commit non è mai stato confermato dall'archivio.

La modalità ad alta sicurezza comporta Garantito. Lì il livello è Garantito quando non ne è stato impostato nessuno, e un Massimo impegno esplicito viene rifiutato citandolo per nome. Garantito richiede che il log di audit delle query sia attivo, quindi disattivare `audit.query_log` viene rifiutato finché il livello è Garantito. Lo stesso controllo vale in ogni pagina e in una configurazione caricata. La modalità cambia al riavvio e il livello subito, quindi l'alta sicurezza non funziona mai, nel frattempo, con Massimo impegno. Vale anche in una flotta: un server che funziona ancora in alta sicurezza resta a Garantito fino al suo riavvio, qualunque cosa sia stata salvata nel frattempo. Per uscire dalla modalità quando il livello è impostato su Garantito, cambiare la modalità, riavviare e poi abbassare il livello.

I dinieghi, e l'SQL di motore eseguito da un amministratore, non vengono scartati a nessuno dei due livelli. Finché la coda è piena la loro richiesta attende. Se poi fallisce, il record viene contato nella voce di lacuna, così il log dice che manca qualcosa. Quelli ancora in memoria quando un server si arresta con l'archivio fuori servizio vengono conservati per intero nella cartella dati del server e scritti nel log più tardi, quindi nessuna voce di lacuna li conta. Con Garantito l'SQL di motore di un amministratore viene registrato prima dell'esecuzione, come ogni altra istruzione, e il suo esito non attende nulla. I conteggi d'uso di Provisa sono tenuti separati dal log. Se non è possibile salvarli, nessuna istruzione si ferma.

### Che cosa conserva un server che si arresta {: #what-a-stopping-server-keeps }

Un server che si arresta in modo ordinato mentre un archivio di audit è fuori servizio conserva due cose nella cartella `audit-gaps` della sua cartella dati: il numero dei record mancanti e i dinieghi che non ha potuto salvare. Un diniego è conservato come la riga che il log conterrebbe. Il suo testo è oscurato, e cifrato con la stessa chiave di quello del log. Un deployment senza provider di cifratura vi conserva il testo in chiaro, come fa il suo log. I file possono essere letti solo dall'account con cui gira il server.

I file vengono scritti non appena al server viene chiesto di arrestarsi, prima di qualsiasi passo che abbia bisogno di un database, e poi ogni mezzo secondo finché i record cambiano. Questo vale anche se un database è fuori servizio o bloccato, o se una richiesta o una sottoscrizione aperta trattiene l'arresto. Se il server viene terminato forzatamente mentre attende, i record creati dopo l'ultima scrittura vanno persi.

Mentre attende le richieste aperte, un server che si arresta può ancora accettare istruzioni. Non tiene in memoria più record del solito: le istruzioni oltre quel limite vengono contate come mancanti, e i dinieghi attendono che si liberi posto, come fanno quando la coda è piena. Le richieste e le sottoscrizioni aperte hanno 10 secondi per finire, o 5 secondi in una sandbox ospitata. Quelle ancora aperte a quel punto vengono interrotte, così il server può salvare i suoi record e terminare prima che Kubernetes lo termini forzatamente.

Un diniego viene contato come mancante finché il suo testo non è cifrato. Se il servizio delle chiavi dell'organizzazione non risponde, il diniego resta nel conteggio. I record delle altre organizzazioni vengono conservati comunque, e l'arresto si conclude lo stesso.

Qualsiasi server che usi la stessa cartella raccoglie i file, al suo avvio e poi ogni pochi secondi. Un file viene preso solo quando il server che lo ha scritto è terminato, e da un solo server. Se un archivio torna mentre i server sono in funzione, non serve alcun riavvio. Viene inserito anche un file conservato da una versione precedente, mentre uno conservato da una versione più recente attende un server di quella versione.

`/health` e la panoramica di amministrazione mostrano un avviso quando i record conservati richiedono attenzione. Il log del server ne dà il motivo:

- La cartella non può essere letta, o non vi si può scrivere nulla perché è in sola lettura o piena. Provisa ci prova all'avvio e poi ogni pochi secondi.
- Un file di blocco (`.lock`) non può essere aperto, per esempio perché lo ha creato un altro account. Gli altri file vengono inseriti comunque.
- Un file è danneggiato, o la sua scrittura è stata interrotta. Viene rinominato in modo da terminare con `.damaged`. L'avviso resta finché non si sposta il file.
- Un file appartiene a un'organizzazione che questo server non serve. Viene inserito al successivo utilizzo dell'organizzazione.

Se l'account di una persona è stato rimosso dopo un diniego, il diniego viene inserito sotto lo stesso token `deleted-user-` del resto dei suoi record. Entrambi gli orari vengono dall'orologio del database del control plane, quindi un server con l'orologio sbagliato non cambia nulla. Se l'ora di un diniego secondo quell'orologio non è nota, il diniego riceve il token. Quando il file viene inserito, riceve il token anche ogni altro record di quella persona che il server arrestato ha salvato dopo la rimozione.

Una rimozione raggiunge anche i file ancora in attesa: i server che usano la cartella vi sostituiscono l'id della persona, di solito entro un minuto o due. Non raggiunge un file in una cartella che nessun server in funzione usa, uno conservato da una versione più recente di quella dei server, né uno rinominato in modo da terminare con `.damaged`; un file del genere contiene l'id finché un server non lo inserisce o voi non lo eliminate.

Un record ancora nella memoria di un server quando l'account viene rimosso viene salvato sotto il token. Uno che in quel momento era in fase di salvataggio riceve il token qualche secondo dopo.

Un server terminato forzatamente durante l'arresto può lasciare una voce di lacuna che conta qualche record di troppo: quelli salvati dopo l'ultima conservazione del conteggio. Lo stesso può accadere con un server il cui ultimo commit non è mai stato confermato dall'archivio. Anche allora un diniego viene inserito una sola volta: prima che venga chiesto un commit il file ne nomina la transazione, e nulla di ciò che è nel file viene inserito finché l'archivio non l'ha conclusa. Un server terminato forzatamente mentre scrive il file per la prima volta lascia un file troncato, e ciò che avrebbe contato non è noto.

Su Kubernetes il disco proprio di un pod scompare con il pod. Il chart Helm mette perciò la cartella su un volume persistente (`provisa.auditGaps.volume`), attivo per impostazione predefinita perché lo è il log di audit delle query. Con una sola replica dell'API il volume è `ReadWriteOnce`, che ogni classe di archiviazione offre. Con più repliche, il caso predefinito, è `ReadWriteMany` e richiede un'archiviazione che supporti i blocchi dei file tra nodi, come NFSv4. Se il cluster non ha una classe di archiviazione simile, indicare un claim o disattivare il volume. Se è disattivato, un pod sostituito mentre l'archivio è fuori servizio perde il conteggio e i dinieghi non salvati.

Quando un'organizzazione o un ambiente viene eliminato, i record ancora in attesa del suo log vengono scartati. Il log del server lo dice una volta per ogni server, con il loro numero.

### Conservare il log {: #keeping-the-log }

Le righe si conservano per sempre. Provisa non ha alcuna impostazione di conservazione e non svuota mai il log, e poiché `DELETE` non fa nulla, eliminare righe vecchie significa che un operatore cancella o archivia i dati delle tabelle al di fuori di Provisa.

Il log è composto da due tabelle, `query_audit_log` e `query_audit_start`. Con Garantito ogni istruzione ha una riga in ciascuna, quindi il log cresce circa due volte più in fretta. Archiviare le due tabelle insieme e abbinarne le righe tramite `id`. Se si archivia solo `query_audit_log`, ogni istruzione il cui avvio resta indietro riporta «esito sconosciuto» nei report.

## Oscuramento {: #redaction }

Ciò che Provisa registra del proprio lavoro, e ogni testo di errore che invia a un client, passa per una lista di regole di oscuramento prima di essere scritto ovunque. Nei log, negli span e nella traccia di audit di Provisa, il testo riconosciuto da una regola viene sostituito con `[REDACTED:<rule>]`, che nomina la regola corrispondente. Un client riceve il marcatore semplice `[REDACTED]`. Non nomina alcuna regola né alcuna variabile, quindi non puoi sapere a quale secret corrisponde una parola che hai inviato.

La lista ha quattro parti:

- **Pattern integrati.** Numeri di carta che superano il controllo di Luhn, numeri di previdenza sociale statunitensi, token bearer, token di accesso di Provisa, chiavi AWS, GCP, Azure, GitHub e Slack, token web firmati, indirizzi di storage firmati, chiavi private, e qualunque cosa stia dove sta una credenziale (vedi sotto). Sono un insieme di partenza, non una garanzia.
- **Le regole del deployment**, che valgono in ogni organizzazione. Modificarle richiede il diritto `platform_settings`.
- **Le regole proprie dell'organizzazione.** Modificarle richiede il diritto `org_settings`.
- **La regola automatica** sui segreti dell'organizzazione: ogni valore che l'archivio di Provisa conserva per l'organizzazione, ogni `${secret:NAME}` citato dal modello e dalle impostazioni dell'organizzazione (su qualsiasi backend di segreti), e ogni valore `${secret:…}` o `${user:…}` dal momento in cui viene risolto la prima volta. Nessuna regola deve nominarli.

Una regola è un'espressione regolare con nome oppure un riferimento `${secret:NAME}` / `${env:NAME}` con nome, che riconosce il valore a cui il riferimento si risolve. Un riferimento che non si risolve viene registrato a livello `ERROR` per nome e mostrato come non risolto; le altre regole continuano a valere. I valori più corti di quattro caratteri non vengono riconosciuti.

Il modo in cui una credenziale viene sostituita dipende da che cosa è. Provisa lo decide una volta, quando detiene il valore per la prima volta:

- **Un valore casuale lungo** viene sostituito ovunque il suo testo compaia come parola intera, anche tra virgolette e in forma codificata.
- **Un valore indovinabile** viene sostituito solo dove sta una credenziale. Un valore è indovinabile quando ha meno di otto caratteri, è fatto solo di parole comuni (`harvest`, `postgres`, `correct-horse-battery`), è fatto solo di cifre, o è uguale al proprio nome utente. Altrove quella parola resta come è stata digitata, così una password `postgres` non cancella ogni menzione dell'utente o del database `postgres`.

Un valore di cui Provisa non può essere sicuro che sia indovinabile, come una parola seguita da un numero, è trattato come casuale.

Una credenziale sta dopo il nome di un campo password o segreto (`password=`, `"client_secret": "…"`, `PASSWORD '…'`), nella parte utente di un indirizzo (`postgresql://user:…@host`) e in un valore di autorizzazione Basic. Qualunque cosa ci sia viene sostituita sotto il nome di regola `credential_field`, che Provisa detenga o no quel valore. Un messaggio di errore quindi non può servire a verificare un tentativo: `password=harvest` si legge `password=[REDACTED]` in ogni caso. Un riferimento come `${env:NAME}` lì resta leggibile.

Usate password casuali lunghe. Una password indovinabile che l'errore di una sorgente ripete fuori da quelle posizioni viene mostrata.

Una vostra regola che nomina un segreto (`${secret:NAME}`) sostituisce il valore di quel segreto ovunque compaia, anche se indovinabile.

Il log di audit mantiene leggibile ogni istruzione. In un'istruzione SQL viene sostituito solo un valore che sta dove sta una credenziale: un letterale stringa, o un valore tra virgolette doppie dopo il campo di una credenziale e un operatore di collegamento (`password = "x"`), che MySQL legge come stringa. I valori casuali detenuti e i pattern integrati vengono sostituiti anche dentro i letterali. Nessun commento o virgoletta in un'istruzione può nascondere le tabelle e le colonne che ha letto. Righe di log, messaggi di errore e attributi di span che portano SQL sono letti dallo stesso lettore, quindi ciascuno nasconde ciò che nasconde la riga di audit; un'istruzione con una virgoletta o un commento che non si chiude mai viene letta anche prendendo ogni virgoletta come viene, e il valore tra virgolette di una credenziale è nascosto in ogni lettura.

La credenziale di un'istruzione SQL è nascosta dove l'istruzione ne nomina la posizione: dopo una parola chiave o una chiave di opzione (`PASSWORD`, `IDENTIFIED BY`, `SECRET`, un'impostazione puntata come `fs.azure.account.key.<account>.dfs.core.windows.net` con una parola di credenziale in qualsiasi parte), dopo una chiave di stringa di connessione o di indirizzo, in una proprietà di catalogo Trino il cui nome contiene una parola di credenziale (`bigquery.credentials-key`), e in un argomento di funzione di tabella che la firma documentata della funzione rende la credenziale (ClickHouse `s3` e `remote`, `postgresql`, `mysql` e `mongodb`). Un'istruzione dentro un corpo `DO` o una stringa `EXECUTE` viene letta allo stesso modo, qualunque sia la quotatura del corpo.

Un valore che è una credenziale solo per la sua posizione in un elenco di argomenti o in una riga `VALUES` non è nascosto. È un limite dichiarato. Esempi sono la chiave passata a `crypt` o `pgp_sym_encrypt`, una password inserita con `INSERT ... VALUES`, e gli argomenti di `sp_addlinkedsrvlogin` e `sp_password`. Tenete questi valori fuori dal testo delle istruzioni: associateli come parametri, o fate riferimento a un segreto.

Un'istruzione che è PostgreSQL valido, con ogni virgoletta e ogni commento chiusi, viene conservata come la legge PostgreSQL. Il testo che PostgreSQL legge come interno a una stringa o a un commento non è una posizione di credenziale nella riga di audit, anche dove il lettore di testo semplice di una riga di log lo nasconderebbe. È un limite dichiarato. Ha un'eccezione: un valore tra virgolette doppie confrontato con il campo di una credenziale è nascosto in ogni forma di confronto, come uno tra virgolette singole, anche se PostgreSQL lo legge come un nome. Questo copre `password = "x"`, ogni valore di `password IN ("a", "x")`, entrambi i limiti di `password BETWEEN "a" AND "x"`, e una stringa scritta accanto al valore, come in `password = 'a' "x"`.

Una credenziale con cui l'archivio o una sorgente della vostra organizzazione accede viene riconosciuta solo nel testo della vostra organizzazione. Solo i login con cui Provisa apre i propri control plane vengono riconosciuti nel testo di ogni organizzazione. Un chiamante che non ha effettuato l'accesso a nessuna organizzazione ha i propri errori oscurati solo con i valori del deployment, e una richiesta che non supera la validazione (HTTP 422) riceve risposta senza l'input che ha inviato.

Nel sandbox, e su un server con molte organizzazioni, le regole della vostra organizzazione non possono usare `${env:NAME}`. Salvarne una viene rifiutato con `redaction.server_reference`. Usate invece `${secret:NAME}` dalla vault della vostra organizzazione. L'organizzazione del deployment mantiene `${env:NAME}`.

I pattern della vostra organizzazione vengono controllati quando li salvate. Provisa rifiuta un pattern che usa un riferimento all'indietro, un lookaround, un gruppo atomico, una ripetizione possessiva o un condizionale (`redaction.pattern_unsupported`). Rifiuta anche uno che annida una ripetizione dentro una ripetizione illimitata, o mette dentro una ripetizione illimitata alternative che possono iniziare con lo stesso carattere (`redaction.pattern_backtracks`). Un pattern che si compila troppo grande viene rifiutato con `redaction.pattern_too_large`. Le regole del deployment conservano la sintassi completa delle espressioni regolari.

Al momento dell'esecuzione, i vostri pattern passano per un matcher che non fa mai backtracking. Ogni ricerca ha un limite di passi che cresce con la lunghezza del testo. Se un pattern lo supera, l'intero testo viene trattenuto e sostituito dal marcatore di quella regola. Provisa registra la regola per nome a livello `ERROR`, una sola volta, e `GET /admin/redaction` la elenca sotto `exceeded`. Il pattern di un'organizzazione non può quindi bloccare la scrittura dei record di un'altra.

Provisa non ha il compito di conoscere ogni formato sensibile. I pattern integrati coprono forme comuni; un'organizzazione aggiunge pattern per i propri formati, come matricole, identificativi di conto o nomi host interni. L'oscuramento è svolto al meglio delle possibilità: un valore scritto in una forma che nessuna regola descrive passa invariato.

Le regole si trovano nella pagina **Segreti dell'organizzazione**, sotto **Regole di oscuramento**. La pagina elenca i pattern integrati, le regole del deployment (modificabili con `platform_settings`), le regole dell'organizzazione, i segreti della regola automatica solo per nome e ogni riferimento che non si risolve. Le regole vengono caricate all'avvio del server e alla costruzione del runtime di un'organizzazione, e ricaricate quando cambiano il modello o le impostazioni e quando un segreto dell'organizzazione viene salvato o rimosso.

La lista si applica a ogni uscita che Provisa scrive:

- ogni span, come un'unica copia oscurata consegnata a ogni exporter, e la vista degli span recenti;
- ogni record di log nella pipeline di log OpenTelemetry di Provisa, e ogni riga scritta da un handler di logging, compresi l'output standard e i log dei container;
- il testo della query del log di audit, prima che ne sia calcolato l'hash e che sia cifrato, così che né il testo né il suo hash rivelino un valore riconosciuto; e il dettaglio del registro amministrativo;
- i messaggi di errore che un client riceve tramite HTTP, pgwire, gRPC, Arrow Flight, MCP e Bolt. Un errore dentro una risposta riuscita, come una lista `errors` di GraphQL in una risposta 200 o l'ultimo frame di una sottoscrizione, viene oscurato come uno in una risposta 400;
- il testo che Provisa invia a un modello, come un prompt o un input di embedding, che porta il marcatore semplice.

Le regole della vostra organizzazione si applicano solo al testo che la vostra organizzazione ha prodotto: i suoi span, record di log, voci di audit e traccia amministrativa, e ciò che le sue richieste inviano a client e modelli. Alcuni record non vengono da alcuna organizzazione, come una riga scritta all'avvio. Quelli ricevono i pattern integrati, le regole del deployment e ogni valore segreto che Provisa detiene, così nessun segreto viene scritto per mancanza di un'organizzazione. I segreti di un'altra organizzazione non vengono mai riconosciuti nel testo della vostra organizzazione, nemmeno mentre le vostre regole sono ancora in caricamento. Due errori passano senza oscuramento: un corpo di errore HTTP più grande di 1 MiB e l'errore di uno stream Arrow Flight che fallisce dopo aver iniziato a inviare.

Una sorgente federata tiene i propri log, che Provisa non scrive e non può raggiungere. I record che una sorgente conserva delle istruzioni che Provisa le invia spetta a quella sorgente proteggerli.

## Statistiche via MCP {: #statistics-over-mcp }

Gli strumenti statistici MCP (`describe`, `correlate`, `regress`, `compare`, `forecast`) eseguono l'SQL definito da un client MCP nella pipeline governata con il ruolo del client, quindi le regole di riga, il mascheramento e l'oscuramento si applicano a ciò che analizzano. Gli strumenti statistici restituiscono solo risultati, quindi le righe dietro un'analisi non entrano mai nel contesto del modello. È la minimizzazione dei dati per impostazione predefinita.

È il controllo degli accessi a limitare ciò che l'IA può apprendere. Per tenere le identità fuori dalla sua portata, nominate il ruolo con cui agisce solo nelle restrizioni delle colonne che non identificano nessuno; un ruolo che può leggere una colonna può aggregarla, e aggregati su gruppi piccoli possono comunque identificare persone.

## Copertura delle colonne sensibili {: #sensitive-column-coverage }

La vista `sensitive_coverage` nel dominio meta elenca ogni colonna sensibile dell'organizzazione con il valore fittizio e la regola sintetica che dichiara e uno stato: `covered`, `no_fake`, oppure `inadequate` quando uno dei controlli di adeguatezza di Provisa è fallito. I controlli cercano un valore fittizio che lascia invariati i valori reali, un valore fittizio il cui tipo non corrisponde a ciò che la colonna contiene, e un valore fittizio o una regola che legge il valore reale di un'altra colonna sensibile. Un data steward vede le colonne senza valore fittizio nel dettaglio di ogni ambiente, e un ambiente Test (fake) rifiuta di servire dati finché ogni colonna sensibile non ne ha uno. I controlli e la vista sono descritti in [Costruire ambienti di test](test-data.md#coverage-and-adequacy-checks).

## Giudizi in revisione {: #judgments-under-review }

Le scelte di governance si basano sul giudizio, e un giudizio può essere sbagliato o diventare obsoleto quando cambiano i fatti su cui si basava. Ogni giudizio di governance può portare un **perché**: un tag su un oggetto, il valore fittizio e la regola sintetica di una colonna, una voce di maschera, una regola di riga e una restrizione di scrittura. Un perché contiene la ragione su cui si è fatto affidamento, lo scopo, le basi nominate citate e una data di revisione, tutto facoltativo. Su un'assegnazione di tag la ragione è il suo `reason`; su una regola di riga lo scopo è la sua descrizione obbligatoria. Provisa registra chi ha preso la decisione, quando e su quale evidenza di profilo: l'ultima esecuzione del profilo della tabella e un suo riepilogo. Li registra a ogni salvataggio che cambia la decisione o il suo perché. Un salvataggio che omette il perché mantiene quello memorizzato, e un file di modello porta ogni perché in un blocco `why:`.

Le **basi nominate** sono il contesto che i dati non possono mostrare: una normativa, una policy, una strategia. Un giudizio le cita per id da un breve elenco (`/admin/judgments/bases`). Chi detiene `access_config` dichiara una base cambiata con una nota, e ogni giudizio che la cita e che è stato deciso prima diventa subito obsoleto.

La revisione viene eseguita ogni ora per ogni organizzazione, alla fine di ogni esecuzione del profilo per la tabella profilata e subito quando una base viene dichiarata cambiata. Mette ciò che trova in un'unica coda:

| Categoria | Rilevato quando |
|---|---|
| Sbagliato | un controllo di adeguatezza del valore fittizio di una colonna sensibile fallisce, o la regola sintetica di una colonna sensibile copia valori reali |
| Obsoleto per i dati | il profilo ha subito una deriva sulla colonna decisa (secondo le soglie del profiler), il suo tipo plausibile, la famiglia o il tipo di dato sono cambiati, è stata aggiunta una colonna alla tabella, la colonna decisa è stata rimossa o ritipizzata, oppure chi ha deciso non è più membro |
| Obsoleto per il contesto | una base citata è stata dichiarata cambiata dopo la decisione, è arrivata la data di revisione, o è passato l'`expires_on` di un'assegnazione di tag |
| Non deciso | una colonna sensibile non ha valore fittizio, o è stata aggiunta una colonna a una tabella che ha un tag sensibile o un valore fittizio |
| Da guardare | una credenziale di origine è memorizzata come valore e non come riferimento; l'origine di un ambiente di test legge la connessione di prod; nessuna autenticazione è configurata; l'amministratore di bootstrap non è reclamato; un listener serve senza TLS; un ruolo o un'origine raggiunge ogni dominio; un'assegnazione di tag scaduta è ancora in vigore |

L'ultima categoria è solo osservata. Nulla nella revisione rifiuta alcunché. `GET /admin/judgments/findings` elenca i rilievi aperti che il chiamante può vedere; un rilievo su una colonna sensibile richiede `sensitive_data`, ogni altro `view_governance`. *Riconfermare* (`POST /admin/judgments/findings/{id}/reaffirm`) registra di nuovo il giudizio con l'evidenza di oggi e richiede il diritto che modifica la decisione. Un rilievo di postura si archivia con una nota (`.../dismiss`, `access_config`). Un rilievo che la revisione non vede più viene chiuso. Come evidenza di audit, la vista `judgment_review` nel dominio ops collega ogni rilievo al perché del suo giudizio e si interroga con l'accesso per ruolo e dominio.

## Limitazione della frequenza {: #rate-limiting }

I limiti per ruolo si impostano in `provisa.yaml`: richieste al secondo, sottoscrizioni SSE contemporanee e flussi Arrow Flight contemporanei. Vengono controllati nell'API, prima che qualcosa sia compilato o eseguito, e una richiesta oltre il limite riceve HTTP 429 con un header `Retry-After`.

Le query in linguaggio naturale (`POST /query/nl`) hanno un limite proprio, `nl.rate_limit`, in richieste al minuto per ruolo. Una richiesta oltre il limite viene respinta prima di qualsiasi chiamata all'LLM.

I conteggi stanno in Redis (`cache.redis_url`) come finestre scorrevoli, senza nulla di proprio di un'istanza, quindi un limite vale per quante istanze di Provisa si eseguono.

## Limite di complessità delle query {: #query-complexity-limit }

Un limite di frequenza limita quante richieste invia un ruolo. Il limite di complessità limita ciò che un'istruzione può chiedere.

Ogni istruzione ha un punteggio di complessità: le relazioni che legge, i suoi join, le colonne che seleziona (un `*` conta come le colonne che rappresenta) e le query annidate in essa. Una relazione letta da una sorgente API remota (OpenAPI, GraphQL remoto, gRPC remoto) conta 10, perché ogni lettura consuma un budget che il sistema remoto fissa per tutti gli utenti di quella sorgente.

Il limite è `max_query_complexity` nel `rate_limit` di un ruolo. L'impostazione a livello di organizzazione `limits.max_query_complexity` è un tetto per ogni ruolo. Un ruolo può fissare un limite più basso, e uno più alto non ha effetto. Nessuno dei due è impostato per impostazione predefinita.

```yaml
roles:
  - id: analyst
    rate_limit:
      max_query_complexity: 200
```

Il punteggio viene misurato dopo l'analisi di una richiesta e prima della sua governance o esecuzione, così un unico limite vale su ogni interfaccia da cui può arrivare un'istruzione: GraphQL, SQL su HTTP, pgwire, Arrow Flight, gRPC, Cypher, JSON:API e MCP. Un'istruzione oltre il limite viene rifiutata con il suo punteggio, il limite e ciò che chiedeva. Le interfacce HTTP rispondono 413. Il rifiuto viene registrato come diniego di policy.

## Autenticazione {: #authentication }

Provider di autenticazione collegabili:

| Provider | Credenziale | Caso d'uso |
| ---------- | ----------- | ---------- |
| `none` | Intestazione X-Provisa-Role | Solo sviluppo |
| `basic` | Account locali (bcrypt) + JWT di sessione | Deployment autonomi |
| `firebase` | Token ID Firebase | Produzione |
| `keycloak` | JWT Keycloak | Impresa |
| `oauth` / `oidc` | JWT OIDC | PingFed, Okta, Azure AD, Auth0 |
| `ldap` | Nome utente e password della directory (LDAP o Active Directory) | Directory aziendali |
| `saml` | Asserzione firmata SAML 2.0, poi un JWT di sessione | Single sign-on aziendale |
| `simple` | bcrypt + JWT | Test |

`ldap` autentica un utente con search-then-bind: Provisa si collega come account di servizio, trova l'unica voce indicata dal nome utente, poi si collega come quella voce con la password presentata, così che sia la directory a verificarla. I gruppi dell'utente diventano i suoi ruoli. L'account e i suoi gruppi vengono riletti ogni volta che un token di sessione ritorna, quindi un utente rimosso dalla directory, o da un gruppo, perde quell'accesso prima della scadenza del token. Sono supportati sia `ldaps://` sia StartTLS.

`saml` è il Web Browser SSO avviato dal SP. La firma XML della risposta viene verificata rispetto ai metadati del provider di identità e i claim sono letti solo dall'elemento firmato. Issuer, Audience, l'URL ACS, la scadenza e `InResponseTo` sono tutti controllati. Risposte non sollecitate (avviate dall'IdP), asserzioni cifrate, documenti con DOCTYPE, asserzioni multiple e firme SHA-1 sono rifiutati. Una sessione SAML non viene ricontrollata con il provider di identità: un utente rimosso lì mantiene l'accesso fino alla scadenza del token di sessione.

Mappatura dei ruoli: claim di identità → ruolo Provisa tramite regole configurabili. Il campo `assignments_source` controlla da dove provengono le assegnazioni dei ruoli: `claims` le legge dai claim del token JWT (predefinito), `provisa` le legge dall'archivio interno delle assegnazioni di Provisa. Un deployment multi-tenant (`multitenancy: true`) concede i ruoli da sé, per organizzazione, quindi deve usare `assignments_source: provisa`. Con `claims` non si avvia, e una modifica delle impostazioni che produrrebbe quella combinazione viene rifiutata. Un deployment single-tenant può usare l'uno o l'altro.

Un superutente configurato in `provisa.yaml` (nome utente più una password da un segreto d'ambiente) riceve sempre il ruolo admin e tutte le capacità, qualunque sia il provider configurato, un percorso di bootstrap per la configurazione iniziale.

### Quando una modifica ha effetto {: #when-a-change-takes-hold }

Togliere un'assegnazione di ruolo, un'appartenenza, un account o un token di accesso personale vale per ogni nuova richiesta entro 5 secondi dal salvataggio. Lo stesso vale per una modifica che concede accesso. È uguale su ogni superficie, worker e istanza, e nessuna impostazione lo cambia.

- **Le richieste già in esecuzione** terminano con i diritti con cui sono iniziate.
- **Le connessioni pgwire e Bolt aperte** vengono controllate prima di ogni istruzione. Una connessione i cui ruoli sono cambiati prosegue con quelli che il suo utente detiene ora e mantiene le sue istruzioni preparate. Un risultato o un cursore che stava ancora leggendo termina con un errore che lo dice; eseguite di nuovo l'istruzione. Una connessione il cui account, token, appartenenza o ruolo nominato non esiste più viene chiusa con "not permitted".
- **Un risultato recuperato a parti** viene ricontrollato quando una richiesta successiva chiede altre righe (un `Execute` di pgwire dopo un `Sync`, un `FETCH` da un cursore).
- **Le sottoscrizioni e i sink Kafka in esecuzione** controllano l'accesso del loro proprietario ogni 30 secondi.
- **Un worker che non riesce a raggiungere il control plane** per 5 secondi rifiuta le richieste finché non ci riesce. A una connessione aperta viene detto di riprovare, e resta aperta. Le viene detto lo stesso mentre il suo worker carica un ruolo creato pochi istanti prima.
- **Un'assegnazione o un token con una scadenza** termina in quell'istante. Una connessione pgwire o Bolt aperta che ha effettuato l'accesso con un token (un token di accesso personale, un token di sessione di Provisa o quello di un provider di identità) viene chiusa alla sua istruzione successiva dopo la scadenza del token, e l'errore dice che è scaduto. Una password non scade.

La definizione stessa di un ruolo e i suoi filtri di riga fanno parte del modello. Una loro modifica si applica quando ogni worker carica il modello, entro l'[intervallo di ricaricamento delle impostazioni](environments.md#changing-the-model-of-a-running-server).

Gli account presso un provider di identità esterno appartengono a quel provider. Disattivarne uno lì blocca l'accesso successivo. Che cosa accade a una connessione pgwire o Bolt già aperta dipende dal fatto che Provisa possa interrogare di nuovo il provider:

- **Gli account LDAP e Firebase, e i gruppi da `auth.directory`,** vengono riletti dalla prima istruzione una volta trascorsi 5 secondi dall'ultima lettura. La connessione detiene allora ciò che riceverebbe un nuovo accesso: i suoi ruoli, le liste di entitlement e gli attributi. Se l'account è stato rimosso o disattivato, la connessione viene chiusa. Per LDAP, Provisa legge dalla voce dell'account se è disattivato: `userAccountControl` in Active Directory (`msDS-UserAccountDisabled` nei suoi Lightweight Directory Services), `nsAccountLock` in 389 Directory Server e FreeIPA, `pwdAccountLockedTime` impostato a `000001010000Z` in OpenLDAP, e `loginDisabled` in eDirectory. L'account di servizio deve poter leggere quell'attributo; in Active Directory, finché non può leggere `userAccountControl`, le istruzioni di una connessione vengono rifiutate, e così ogni richiesta di una sessione del browser (HTTP 503). Un account scaduto, o bloccato per un certo tempo dopo password errate, viene rifiutato al suo accesso successivo e mantiene le connessioni che ha.
- **Un token Firebase con un claim che l'account non ha, o ha con un altro valore,** chiude la connessione, e l'errore dice di effettuare di nuovo l'accesso. Questo vale per i claim personalizzati e per il profilo: nome, indirizzo email e se è verificato, immagine e numero di telefono. Modificare un claim dell'account, o cambiare il proprio nome o indirizzo, richiede quindi di effettuare di nuovo l'accesso. Mettete ruoli, liste e attributi nei [claim personalizzati dell'account](sources.md#authentication).
- **Gli altri accessi OIDC, OAuth e SAML** non possono essere verificati di nuovo presso il provider. Una connessione o un token di sessione funziona finché non scade il suo token. Per fermare l'uno o l'altro prima, rimuovete in Provisa l'appartenenza o le assegnazioni dell'utente.

### Superfici e credenziali {: #surfaces-and-credentials }

Ogni superficie autentica chi chiama tramite lo stesso provider, quindi una credenziale che funziona su una funziona su tutte, ovunque il protocollo abbia posto per portarla.

| Superficie | Password | Token del provider | Token di accesso personale | Certificato client (mTLS) |
| --------- | ---------- | ---------------- | ----------------------- | --------------------------- |
| HTTP (REST, JSON:API, GraphQL) | `Authorization: Basic` | `Authorization: Bearer` | `Authorization: Bearer` | tramite un proxy di terminazione |
| pgwire | campo password (in chiaro o SCRAM) | campo password, deployment OIDC | campo password | sì |
| Bolt | schema `basic` | schema `bearer` | schema `bearer` | sì |
| Arrow Flight | — | `token` nel payload del ticket; intestazione di chiamata `authorization: Bearer` su `list_flights`, `get_flight_info`, `get_schema` e ogni chiamata Flight SQL; l'handshake non accetta alcuna credenziale | uguale | sì |
| gRPC | — | metadati `authorization` | metadati `authorization` | sì |
| Airport (estensione DuckDB `airport`, opzionale) | — | `authorization: Bearer` (l'`auth_token` del segreto) | uguale | — |
| MCP | — | `Authorization: Bearer` | `Authorization: Bearer` | tramite un proxy di terminazione |

L'estensione DuckDB `airport` può inviare solo l'`auth_token` bearer del suo segreto. Un client DuckDB vi mette un token del provider o un token di accesso personale e agisce con il ruolo a cui si risolve la sua identità. Qualsiasi client in grado di impostare header di chiamata può chiedere uno dei suoi ruoli, o un insieme separato da virgole, in `x-provisa-role`.

Ogni superficie dice che tipo di rifiuto si è ricevuto. Una credenziale mancante, respinta o inutilizzabile è un rifiuto di autenticazione: HTTP 401, gRPC `UNAUTHENTICATED`, Arrow Flight e Airport `Unauthenticated`. Una credenziale valida che chiede di agire con un ruolo che la sua identità non ha è un rifiuto di autorizzazione, e indica il ruolo: HTTP 403, gRPC `PERMISSION_DENIED`, Arrow Flight e Airport `Unauthorized`. Un'eccezione viene dalla libreria client di Arrow, non dal server. Quando `get_schema` di Flight viene rifiutato, un client Python vede un errore Arrow generico che riporta il motivo del server ma non il tipo; `list_flights`, `get_flight_info` e `do_get` il tipo lo consegnano.

Un `—` nella tabella significa che il protocollo non ha un campo nome utente a cui abbinare una password, e le forme a token lo coprono. pgwire è il caso opposto. Il suo pacchetto di avvio ha un solo campo segreto e nessuno schema, quindi è il segreto stesso a decidere il metodo: un token di accesso personale si riconosce dal prefisso, il segreto viene letto come token bearer quando il provider configurato emette token, e tutto il resto è una password. Questa scelta si fa una volta sola, e una credenziale respinta dal validatore scelto non viene provata con un altro.

### Token di accesso personali {: #personal-access-tokens }

Un token di accesso personale è un segreto bearer a lunga durata che si genera per un client che non può fare un accesso interattivo: uno script, uno strumento di BI, un driver. Porta con sé organizzazione e i suoi scope, i ruoli con cui può agire, e ogni superficie lo verifica con lo stesso validatore, quindi nessuna ha bisogno di sapere cosa sia. Agisce solo come uno scope che il suo proprietario detiene ancora: senza alcun ruolo nominato agisce come il primo di essi, e nominarne un altro viene rifiutato come qualsiasi ruolo non detenuto.

In rete è `provisa_pat_` seguito da 43 caratteri base64 sicuri per URL. Il prefisso è ciò che indirizza un segreto presentato all'archivio dei token invece che al provider di identità, e rende un token trapelato facile da trovare in log e repository.

Si conserva solo lo SHA-256 del segreto. Il segreto si vede una volta, quando viene creato, e poi non si può recuperare; l'elenco dei propri token mostra un prefisso visualizzato e le date, mai una credenziale funzionante. I propri token si creano, elencano e revocano con `POST /auth/tokens`, `GET /auth/tokens` e `DELETE /auth/tokens/{token_hash}`, oppure nella sezione token del proprio profilo nell'interfaccia di amministrazione.

Un token valido si risolve nell'account del suo proprietario, con id utente, email e nome visualizzato, quindi una riga di audit o un report di utilizzo scritti con un token indicano la persona e non la credenziale. Quale dei suoi token abbia agito si registra a parte, in `raw_claims["token_name"]`. Un token può avere una scadenza, dopo la quale viene rifiutato, e rimuovere l'appartenenza di un utente ne revoca anche i token.

Con un provider di identità esterno, un token segue anche l'accesso del suo proprietario. Con LDAP e Firebase, Provisa rilegge l'account quando il token viene usato. Con Firebase, se le liste di entitlement dell'account hanno acquisito una voce dopo l'ultimo accesso, il token viene rifiutato finché il suo proprietario non effettua di nuovo l'accesso. OIDC, OAuth, Keycloak e SAML non possono essere interrogati, quindi il token usa i ruoli e le liste di entitlement dell'ultimo accesso del suo proprietario. Quando quell'accesso scade, il token viene rifiutato finché il proprietario non effettua di nuovo l'accesso, il che può fermare uno script non presidiato. Per evitarlo, fate conservare i ruoli a Provisa (`assignments_source: provisa`), non includete liste di entitlement nell'accesso e verificate che il token del provider porti la sua ora di emissione (`iat`). Il token funziona allora finché non scade o non viene revocato, o finché il suo proprietario non perde il ruolo.

**Aggiornamento da 0.1.0-alpha.521 o versioni precedenti.** Quelle versioni non registravano gli accessi. Dopo l'aggiornamento, un token il cui proprietario ha l'account presso un provider di identità esterno viene rifiutato finché quel proprietario non effettua l'accesso una volta. Chiedete ai proprietari dei token di effettuare l'accesso prima della prossima esecuzione dei loro script.

### SCRAM-SHA-256 su pgwire {: #scram-sha-256-on-pgwire }

Con il provider `basic`, impostare `auth.scram: true` fa annunciare a pgwire SASL (codice di autenticazione 10) con il meccanismo `SCRAM-SHA-256`, così una password viene dimostrata anziché inviata. Il channel binding (`SCRAM-SHA-256-PLUS`) non è offerto.

SCRAM richiede un verificatore RFC 5802, che non può essere derivato da un hash bcrypt. Un verificatore viene scritto ogni volta che una password passa in chiaro (registrazione, accesso, cambio password, reimpostazione da parte di un amministratore) così un deployment che attiva SCRAM raccoglie verificatori man mano che i suoi utenti si autenticano, e la prima connessione SCRAM di ogni utente segue il suo successivo inserimento della password. A un utente ancora senza verificatore si risponde con uno scambio fittizio indistinguibile da uno reale, così la rete non rivela chi ha migrato.

### TLS reciproco {: #mutual-tls }

La verifica del certificato client sposta il primo controllo nell'handshake TLS, così un chiamante senza un certificato firmato dalla CA del deployment non raggiunge mai il livello delle credenziali. È disponibile su pgwire, Bolt, gRPC e Arrow Flight, i quattro trasporti che terminano il proprio TLS.

| Variabile | Significato |
| ---------- | --------- |
| `PROVISA_MTLS_CLIENT_CA` | Bundle PEM delle CA autorizzate a firmare certificati client |
| `PROVISA_MTLS_MODE` | `required` (il predefinito una volta impostata una CA) o `optional` |
| `PROVISA_MTLS_BIND_PRINCIPAL` | Se vero, il common name del certificato deve essere uguale al nome utente con cui la connessione poi si autentica |

Le sostituzioni per protocollo seguono la stessa denominazione delle impostazioni TLS. Nulla viene dedotto. Una modalità impostata senza CA rifiuta di avviarsi, e una modalità non riconosciuta rifiuta di avviarsi anziché essere letta come il vicino più sicuro. Un deployment che crede di richiedere certificati client e non lo fa è messo peggio di uno che non si avvia.

### Versioni TLS {: #tls-versions }

Ogni listener che Provisa termina (l'API HTTP e la UI, pgwire, Bolt, MCP, gRPC e Arrow Flight) accetta TLS 1.2 e TLS 1.3 e rifiuta TLS 1.0 e 1.1. Provisa non imposta alcuna versione di protocollo né elenco di cifrari propri. I listener pgwire e Bolt usano i valori predefiniti server del modulo `ssl` di Python (minimo TLS 1.2). gRPC e Arrow Flight usano i valori predefiniti di gRPC (minimo TLS 1.2). Le versioni non sono configurabili.

**Client TLS 1.2 del listener HTTP.** L'API HTTP e la UI sono servite da un listener compilato. Accetta un client TLS 1.2 che offre una suite ECDHE con AES-GCM o ChaCha20-Poly1305 e rifiuta un client che offre solo suite di cifratura DHE o CBC. I client TLS 1.3 non sono interessati, e nemmeno gli altri listener. Su Windows anche il listener HTTP usa i valori predefiniti di `ssl` di Python.

### Limitazione degli accessi {: #login-throttling }

Indovinare le password non dipende dal protocollo, perché lo stesso account può essere attaccato via HTTP, pgwire e Bolt. Il contatore risiede quindi nel livello di convalida delle credenziali, così un blocco ottenuto ovunque viene applicato ovunque.

È attiva per impostazione predefinita (cinque errori in cinque minuti bloccano il soggetto per quindici minuti) e si regola in `auth.login_throttle`. Un soggetto bloccato viene rifiutato prima ancora che la credenziale venga esaminata, e un'autenticazione riuscita cancella la cronologia di quel soggetto.

La chiave è il principal che il protocollo porta. Una superficie solo bearer non porta un principal, quindi la chiave è un digest della credenziale stessa; ciò che impedisce è che un token errato venga riprodotto senza limiti. L'archivio è per processo, quindi un deployment con più worker API consente fino a `max_attempts` per worker. La limitazione frena i tentativi, non è una quota distribuita.

### Sondaggio dei ruoli {: #role-probing }

Nominare un ruolo che il chiamante non detiene è trattato come un evento di sicurezza rilevato di gravità alta, su ogni superficie: l'API HTTP, MCP, pgwire, Bolt, Arrow Flight, il servizio Flight airport e gRPC. Un client legittimo nomina i ruoli che gli sono stati dati; uno che ne nomina un altro è guasto oppure sta sondando.

La richiesta viene rifiutata. Al chiamante viene detto solo «not permitted», niente sull'esistenza del ruolo, e la connessione o la sessione termina dove ce n'è una: la connessione pgwire, la sessione Bolt, la chiamata gRPC, la sessione MCP. L'eccezione è l'API HTTP con qualsiasi credenziale diversa da un token di accesso personale, perché lì il browser presenta la propria sessione o il token del suo provider di identità, quindi il rifiuto continua a nominare il ruolo.

Il resto dipende dalla credenziale e dal trasporto:

| Credenziale | Trasporto | Sospeso |
|---|---|---|
| Il token del visitatore di una sandbox demo | l'API HTTP | niente |
| Token di accesso personale | qualsiasi | il token |
| Token firmato da un provider di identità esterno | MCP, pgwire, Bolt, Flight, gRPC | l'accesso tramite token del principal all'organizzazione |
| Token firmato da un provider di identità esterno | l'API HTTP | niente |
| Una sessione o una password che questo deployment verifica | qualsiasi | niente |
| Una sessione MCP locale (senza bearer) | MCP | niente; l'evento va nel log dell'operatore |

L'API HTTP fa eccezione perché il browser presenta lo stesso token bearer di un client API, quindi il server non può distinguerli, e una scheda che nomina ancora un ruolo che l'utente ha perso (dopo che un amministratore ne ha cambiato i ruoli, o dopo un cambio di organizzazione) è normale. MCP e gli altri trasporti non sono mai una sessione del browser. Lì l'evento viene rifiutato, registrato e notificato come qualsiasi altro; si omette solo la sospensione. Il token del visitatore di una sandbox demo è un token di accesso personale, ma è l'unica credenziale della scheda del browser del visitatore, quindi sull'API HTTP è trattato come una sessione: rifiutato e registrato, mai sospeso.

Un token sospeso viene rifiutato come uno revocato. Un principal il cui accesso tramite token è sospeso viene rifiutato su MCP, pgwire, Bolt, Flight e gRPC in quell'organizzazione, e può ancora accedere all'interfaccia. Solo un amministratore revoca una sospensione; niente la revoca allo scadere di un tempo. Team → Accesso sospeso elenca ogni sospensione con l'evento che l'ha causata e la revoca (`GET /admin/orgs/{org}/suspensions`, `POST /admin/orgs/{org}/suspensions/lift`).

Ogni evento viene scritto nel registro amministrativo dell'organizzazione (azione `security.role_probe`) con il principal, l'identificativo della credenziale, l'indirizzo del client, il trasporto, l'endpoint o lo strumento, il ruolo nominato, i ruoli detenuti, l'ora e gli identificativi delle istruzioni sottoposte ad audit più recenti del principal. Il loro testo resta nel log di audit delle query e si legge con il diritto `view_governance`.

Gli amministratori dell'organizzazione ricevono un'e-mail dove il deployment invia posta. L'evento viene anche inviato come JSON al webhook di sicurezza dell'operatore quando `security.webhook_url` è impostato. Ciò che lascia l'organizzazione nomina il principal, l'identificativo della credenziale, il trasporto, l'endpoint, il ruolo nominato, l'ora e la gravità, con un link alla vista di amministrazione; non contiene alcuna istruzione né alcun ruolo detenuto. Un avviso che non può essere consegnato viene registrato e non annulla mai il rifiuto né la sospensione.

### Nominare l'organizzazione {: #naming-the-org }

In modalità multi-tenant ogni richiesta nomina l'organizzazione a cui è destinata. Appartenere esattamente a un'organizzazione non la nomina: una richiesta che non ne nomina nessuna viene rifiutata, e il rifiuto dice cosa inviare. Ogni superficie nomina un'organizzazione così:

| Superficie | Come un client nomina l'organizzazione |
| ------- | -------------------------- |
| HTTP (interfaccia, REST, GraphQL) | Il nome host proprio dell'organizzazione, `acme.provisa.dev`, o l'intestazione `X-Org-Provisa` sull'host del control plane |
| pgwire | Il nome del database (`psql -d acme`, il campo database di uno strumento BI), o il nome host proprio dell'organizzazione raggiunto via TLS |
| Bolt | Il nome del database, `<org>.provisa_<role>` (o `<org>.provisa_ops_<role>`), o il nome host proprio dell'organizzazione raggiunto via TLS |
| Arrow Flight | `"org"` nel ticket |
| gRPC | L'intestazione di metadati `x-provisa-org` |
| MCP (trasporto HTTP) | Il nome host proprio dell'organizzazione, o l'intestazione `X-Org-Provisa` |
| Client Python | `org=` su `ProvisaClient`, `connect()` e `adbc_connect()`; `?org=` in un URL SQLAlchemy |

Un client pgwire che raggiunge un nome host via TLS lo invia nel ClientHello TLS, e Provisa ne legge l'organizzazione. Quando il nome host e il nome del database nominano entrambi un'organizzazione e differiscono, la connessione viene rifiutata; nessuno dei due è preferito. Il nome del database `provisa`, il predefinito, non nomina alcuna organizzazione, e uno strumento BI connesso a un'organizzazione mostra
quell'organizzazione come suo database. Su Bolt, `SHOW DATABASES` elenca un `<org>.provisa_<role>` per ogni organizzazione a cui
l'utente appartiene; un semplice `provisa_<role>` viene rifiutato in modalità multi-tenant, e una sessione resta nell'
organizzazione che ha nominato per prima.

Un nome è una richiesta, non una concessione. Raggiunge ovunque lo stesso resolver, che rifiuta un'organizzazione di cui il principal autenticato non è membro né detiene il diritto tra organizzazioni.

Un token di accesso personale viene emesso per un'organizzazione e la nomina da sé. Apre solo quell'organizzazione: una richiesta che ne nomina un'altra viene rifiutata, anche quando il proprietario del token appartiene a entrambe.

Un deployment single-tenant non ha un'organizzazione da nominare. Nessuna superficie vi legge un nome host, un nome di database o un'intestazione a tale scopo.

## Segreti tra organizzazioni {: #secrets-across-organizations }

I segreti di un'organizzazione vengono letti solo da quell'organizzazione. Nell'archivio proprio di Provisa ogni segreto è conservato sotto la sua organizzazione. In un servizio centrale (Vault, AWS Secrets Manager, GCP Secret Manager, Azure Key Vault) di un deployment con molte organizzazioni, ogni lettura avviene all'interno del prefisso dell'organizzazione che legge, e un riferimento che ne uscirebbe viene rifiutato. I prefissi e i passaggi per spostarvi i segreti esistenti sono in [Segreti](secrets.md#one-organizations-secrets-in-a-central-service).

## Telemetria tra organizzazioni {: #telemetry-across-organizations }

Su un deployment condiviso da molte organizzazioni, i segnali operativi (`"ops"."traces"` e, sul motore Trino, le metriche e i log accanto) sono un unico archivio in cui arriva il lavoro di ogni organizzazione. Ogni span registra l'organizzazione per cui è stato avviato, conservata come `tenant_id`, e ogni lettura dei segnali restituisce solo le righe dell'organizzazione che legge, qualunque sia il ruolo. Uno span avviato fuori dal lavoro di qualsiasi organizzazione (l'avvio del server, ad esempio) non appartiene a nessuna e nessuna lo legge. L'amministratore della piattaforma non ha accesso ai dati di alcuna organizzazione e non ne legge nessuna tramite Provisa.

I segnali operativi sono conservati a tempo indeterminato su entrambi i motori, come il log di audit: la compattazione riscrive i file in cui sono archiviati e non rimuove nessuna delle loro righe. Su Trino sono le tabelle Iceberg del catalogo `otel`. Su un motore nativo (DuckDB) il server deposita i propri record di trace come file Parquet nella sua cartella di telemetria e il motore li legge con lo stesso nome, `"ops"."traces"`, con la vista di lineage dei refresh `"ops"."mv_refresh_lineage"` sopra; entrambi sono letti con la stessa regola per organizzazione.

I segnali sono conservati in chiaro nel loro archivio. Un carico di lavoro che richiede più di un confine per organizzazione all'interno di un deployment gira su un deployment dedicato; uno molto sensibile o regolamentato è self-hosted.

## Lavoro in background tra organizzazioni {: #background-work-across-organizations }

Un processo che serve molte organizzazioni esegue il lavoro in background di ciascuna come quell'organizzazione. L'elaborazione delle modifiche di ogni organizzazione (il ciclo di eventi che deposita le modifiche delle sorgenti e aggiorna le viste che le leggono), le sue costruzioni di repliche e i trigger di tabella che attivano appartengono al suo runtime: una modifica è elaborata dal job della sua organizzazione, legge la sua sorgente con indirizzo e credenziale di quell'organizzazione e scrive nell'archivio di quell'organizzazione. Ogni ambiente di un'organizzazione ha il proprio slot di replica logica PostgreSQL e la propria publication, chiamati per organizzazione, ambiente e sorgente, così due organizzazioni che danno lo stesso nome a una sorgente sullo stesso database leggono ciascuna le proprie modifiche.

## Residenza dei dati {: #data-residency }

In un deployment con regioni, una tabella può nominare una regione come sua sede, e i suoi dati personali vi sono archiviati ed elaborati.

- Solo la regione sede costruisce e aggiorna la replica della tabella. Ogni altra regione legge quella replica sul posto, con le regole di riga e di colonna del lettore applicate nella regione sede, così ne esce solo ciò che il lettore può vedere.
- Una regione sede la cui replica non è costruita, o i cui archivi non sono raggiungibili, rifiuta la lettura (`query.home_region_unavailable`). La sorgente non viene mai letta in diretta da un'altra regione al suo posto.
- Una bozza si vede in anteprima solo dove vive. Una tabella in bozza che nomina una regione viene letta per l'anteprima del suo responsabile solo sui nodi di quella regione e rifiutata altrove; la copia che l'anteprima deposita vi è conservata per il suo rilascio. Una copia che qualunque regione detiene di una tabella, in bozza o pubblicata, la cui sede è ora un'altra regione viene ritirata e poi eliminata.
- Impostare, cambiare o togliere la regione di una tabella richiede il diritto `data_residency` per le regioni coinvolte, oltre a possedere la tabella tramite il suo dominio. Uno spostamento può passare per la bozza, così la tabella non è servita da nessuna parte nel frattempo.

Le regole di riga e di colonna scritte sulla regione del nodo che risponde (`current_setting('provisa.region')`) e sull'attributo `region` dei membri decidono che cosa passa tra le regioni. [Regioni](regions.md) descrive per intero regioni, assegnazione della sede e queste regole.

## Hardening del deployment {: #deployment-hardening }

### Credenziali degli store e indirizzo su cui ascoltano {: #store-credentials-and-where-the-stores-listen }

Gli store inclusi non hanno credenziali predefinite. Il model store PostgreSQL, Redis, MinIO, l'account admin di Grafana e il segreto condiviso del cluster Trino ricevono ciascuno un valore generato per il deployment:

- I launcher (`provisa start`, gli installer desktop e server) li generano una volta e li conservano in `~/.provisa/store-credentials.env` (modalità 600). Un valore già presente nell'ambiente viene usato così com'è, e un nodo secondario, che usa gli store del primary, rifiuta di avviarsi senza quelli del primary.
- I moduli Terraform li generano con `random_password` e danno gli stessi valori a ogni nodo. Sono contenuti nello stato di Terraform, quindi proteggi lo stato come proteggeresti le password.
- Il chart Helm non ne imposta alcuno. Richiede un Secret che crei tu, nominato da `credentials.existingSecret`, contenente `pg-password`, `source-pg-password` (la password di `provisa_source`, il login con cui accedono le sorgenti PostgreSQL del chart), `redis-password`, `minio-access-key`, `minio-secret-key`, `grafana-admin-password` e `trino-shared-secret`.

Redis richiede la propria password, e la password del ruolo PostgreSQL viene reimpostata a ogni avvio, così un volume creato in precedenza segue quella attuale del deployment. Gli store, il motore di federazione e i servizi di telemetria pubblicano le loro porte su un solo indirizzo, `PROVISA_STORE_BIND_IP`: `127.0.0.1` su un nodo a sé stante, o l'indirizzo privato del primary quando i secondary vi si connettono. L'account admin di Grafana usa la password generata; lo stack compose consente ai visitatori anonimi di vedere le dashboard, mentre il chart Helm non ammette alcun visitatore anonimo.

### Cifratura del trasporto {: #transport-encryption }

Ogni listener che Provisa termina serve TLS (vedi [Versioni TLS](#tls-versions)). Un nodo server usa il certificato in `PROVISA_TLS_CERT`/`PROVISA_TLS_KEY`, oppure ne genera uno autofirmato. Il chart Helm serve TLS per impostazione predefinita (`tls.enabled: true`) dal Secret `kubernetes.io/tls` nominato da `tls.secretName`.

### Il PostgreSQL embedded {: #the-embedded-postgresql }

I livelli desktop e nativo eseguono PostgreSQL embedded. Su macOS e Linux ascolta su un unix socket dentro la sua directory dei dati (modalità 700), raggiungibile solo dall'account proprietario della directory. Su TCP (Windows, dove ascolta su 127.0.0.1), ogni connessione deve fornire una password generata per la directory dei dati e conservata al suo interno (`provisa.password`, modalità 600). Non viene mai avviato come root.

### Il motore di federazione (Trino) {: #the-federation-engine-trino }

- **Tra i nodi.** Un coordinator e i suoi worker si autenticano a vicenda con il segreto condiviso generato del deployment (`internal-communication.shared-secret`). Cifrare il loro traffico è un'opzione dell'operatore, disattivata per impostazione predefinita. Finché è disattivata, quel traffico resta dentro la rete privata o il cluster del deployment. Attivala dove un requisito di conformità o zero-trust chiede la cifratura all'interno del deployment. Trino documenta che rallenta le query ad alto shuffle (join distribuiti, aggregazioni, funzioni finestra) dal 10% a oltre il 100%. Su un deployment compose è l'impostazione `engine.trino_internal_tls` (Impostazioni del deployment → Engine), con accanto la rete del motore e l'indirizzo fissato del coordinator, e si applica al successivo avvio. Con il chart Helm è il valore `trino.internalTls`; il chart genera la CA e il certificato usati dai nodi, li conserva tra un aggiornamento e l'altro e indirizza ogni nodo con il nome DNS del suo pod. I motori della piattaforma ospitata sono coordinator a nodo singolo, senza traffico tra nodi, e la rifiutano.
- **Dati spooled.** L'esecuzione fault-tolerant cifra i dati di exchange che scrive in spool con una chiave generata per ogni query e scartata al suo termine (`fault-tolerant-execution.exchange-encryption-enabled=true`, impostato esplicitamente). Lo spill legacy su disco non è usato.
- **Organizzazioni su un solo motore.** I catalog di ogni organizzazione sono suoi, denominati con l'organizzazione, e le istruzioni di ogni organizzazione vengono eseguite nel suo resource group.
- **I cataloghi, e le credenziali che contengono, vivono solo nella memoria del motore.** Provisa crea ogni catalogo Trino a runtime, e ognuno contiene le proprietà di connessione della sua sorgente, password incluse. Ogni motore eseguito da Provisa li tiene in memoria (`catalog.store=memory`): nessun catalogo viene scritto sul disco del motore e nessuno viene montato da un file. Un coordinatore che si riavvia torna senza cataloghi; ogni processo Provisa se ne accorge alla query successiva, e il watcher del motore entro un minuto, e ricrea i cataloghi che serve. Una sorgente Kafka con credenziali SASL ha bisogno di un file: il connettore Kafka di Trino legge le impostazioni del client solo da un file, quindi Provisa le scrive, password inclusa, in `kafka-client/<catalog>.properties`. Il file è leggibile solo da Trino. Dove Provisa gira come root, come nello stack di container, appartiene all'utente di Trino (modalità 0600 in una directory 0700). Dove Provisa gira come un altro utente accanto al container di Trino, come in un'installazione nativa, viene invece assegnato al gruppo di Trino (modalità 0640 in una directory 0750): il gruppo è `PROVISA_ENGINE_FILES_GID`, 1000 per impostazione predefinita, l'utente di Provisa deve farne parte, e una scrittura da parte di un utente esterno viene rifiutata per nome. La chiave client di un host di codice viene scritta allo stesso modo, e i suoi certificati, che sono pubblici, sono leggibili da chiunque (modalità 0644). Nello stack di container la directory è un volume in memoria condiviso da API e motore. Sui motori della piattaforma ospitata è il Secret Kubernetes del motore stesso, tenuto nella memoria del nodo e leggibile solo dal gruppo di Trino (modalità 0440). In entrambi i casi il file non raggiunge mai un disco. Sui motori ospitati una sorgente Kafka deve nominare uno schema registry: una sorgente le cui colonne dei topic sono dichiarate solo dal modello viene rifiutata per nome al salvataggio o all'applicazione, perché le sue descrizioni di tabella richiederebbero una directory che non si può dare al motore in esecuzione. L'avvio dello stack rimuove i file di catalogo e di client Kafka che le versioni precedenti hanno lasciato su disco.

### Sorgenti su un deployment condiviso {: #sources-on-a-shared-deployment }

Su un deployment che ospita molte organizzazioni, le sorgenti di un'organizzazione possono raggiungere solo indirizzi pubblici, mai la rete privata della piattaforma, dove si trovano il suo model store, la cache e l'archivio a oggetti. Il controllo si applica quando una sorgente viene salvata, dalla UI, dall'API di amministrazione o da un'applicazione di configurazione, e di nuovo a ogni connessione e a ogni redirect HTTP. Le sorgenti di una sandbox demo sono inoltre vincolate all'indirizzo a cui sono state verificate. L'organizzazione del deployment stesso, le cui sorgenti sono configurate dall'operatore, non è vincolata.

## Cifratura a riposo e chiavi proprie dell'organizzazione {: #encryption-at-rest-and-the-organizations-own-keys }

La cifratura con una chiave propria dell'organizzazione è disponibile ed è disattivata finché l'organizzazione non la attiva. Nulla è cifrato con una chiave dell'organizzazione a meno che un amministratore dell'organizzazione ne crei una.

**La chiave di cifratura dell'organizzazione** avvolge i segreti dell'organizzazione, le sue colonne cifrate e il testo delle query di audit. Un amministratore dell'organizzazione la crea in **Admin → Org Secrets → Org Key**, oppure con `PUT /admin/org-encryption`. Senza corpo Provisa genera la chiave, che non viene mai mostrata, e un corpo `key_b64` fornisce 32 byte propri. `GET /admin/org-encryption` riporta solo la sua impronta. Senza una chiave dell'organizzazione, i dati dell'organizzazione sono avvolti con la chiave del deployment (`encryption.provider` in `provisa.yaml`). Un deployment che non configura alcun provider di cifratura conserva in chiaro le colonne cifrate e il testo delle query di audit; i segreti non sono mai conservati in chiaro (vedi [Segreti](secrets.md#provisas-built-in-store)).

**La cartella dell'organizzazione** contiene i suoi file caricati e atterrati, i file di spill del suo motore e i suoi file temporanei. Un amministratore dell'organizzazione ne attiva la cifratura in **Admin → Org Secrets → File folder encryption**, oppure con `PUT /admin/org-files` (`{"encrypted": true, "key_reference": "${secret:NAME}"}`). `POST /admin/org-files/generate-key` risponde una sola volta con una nuova chiave a 256 bit, da conservare nella vault. La chiave resta nella vault propria dell'organizzazione (AWS Secrets Manager, GCP Secret Manager, Azure Key Vault o HashiCorp Vault). Provisa conserva solo il riferimento, e gocryptfs mantiene cifrati su disco i file della cartella con quella chiave. Serve FUSE, quindi un host Linux o un container con `/dev/fuse`; su macOS l'impostazione viene rifiutata.

Su un deployment self-hosted, che tipicamente esegue una sola organizzazione sui propri motori, attivare entrambe cifra i segreti, i file, i file di spill e i file temporanei di quell'organizzazione con le sue chiavi:

- Il motore DuckDB che un'organizzazione esegue scrive lo spill nella cartella dell'organizzazione.
- Le righe che un row filter recupera e il codice caricato vengono messi in staging nella cartella dell'organizzazione.
- L'esecuzione fault-tolerant di Trino cifra i dati di exchange in spool con una chiave generata per ogni query e scartata al suo termine (`fault-tolerant-execution.exchange-encryption-enabled=true`). Provisa non attiva lo spill legacy di Trino su disco.
- Trino tiene i cataloghi dell'organizzazione, con le loro credenziali, in memoria e non ne scrive nessuno su disco (`catalog.store=memory`); le impostazioni client SASL di una sorgente Kafka sono in un file che legge solo Trino, tramite il suo utente o il suo gruppo, in memoria nello stack di container (vedere [Il motore di federazione](#the-federation-engine-trino)).
- Un motore di federazione PostgreSQL scrive i propri file temporanei dove quel server PostgreSQL li conserva, sotto la cifratura dello storage del server stesso, non nella cartella dell'organizzazione.

### Piattaforme ospitate condivise e dedicate {: #shared-and-dedicated-hosted-platforms }

La piattaforma ospitata condivisa isola le organizzazioni in modo logico. Un solo deployment le serve tutte, e i dati di ogni organizzazione restano suoi grazie alla governance, ai suoi schemi, catalog e resource group sul motore, alle sue chiavi, alle chiavi per query per i dati di motore in spool e al rifiuto delle sue sorgenti sugli indirizzi privati della piattaforma. È consigliata per la sperimentazione e per le piccole imprese. Una piattaforma ospitata dedicata è separata fisicamente, con macchine, rete e store propri al servizio di un solo cliente. Per carichi di lavoro molto sensibili o regolamentati, ospitate Provisa in proprio all'interno del vostro perimetro, dove i vostri operatori detengono ogni chiave e ogni host. Le piattaforme ospitate non dispongono di un report SOC 2. Se vi serve SOC 2, consigliamo il self-hosting.

### Python nel browser {: #python-in-the-browser }

Le schede Python e Notebook di Explore eseguono Python nel browser del visitatore. Ogni lettura che fanno va al server come l'utente autenticato, con il suo ruolo attivo, la sua organizzazione e il suo ambiente, ed è governata esattamente come la stessa istruzione da qualsiasi altro client.

## Modalità ad alta sicurezza {: #high-security-mode }

`security.mode: high` in `provisa.yaml` afferma una garanzia: il backend di Provisa non gestisce mai dati in chiaro. Ogni colonna che conta è cifrata alla sorgente, e solo un client che detiene la chiave di decifratura può leggerla. Questa garanzia ha conseguenze che un deployment deve pianificare.

**Cosa fa la modalità:**

- **Gli endpoint dei dati richiedono la prova della decifratura lato client.** Tutto sotto `/data/` restituisce 403 a meno che il chiamante non presenti l'intestazione `X-Provisa-KMS-Key`, il segno di un client JDBC o Python configurato per decifrare localmente. Un browser o un consumatore REST in chiaro non porta una tale chiave e viene rifiutato. Il controllo è un diniego predefinito sull'intero albero: una route aggiunta domani è protetta il giorno del rilascio, e un'esenzione va motivata.
- **Gli endpoint dei metadati dello schema restano aperti.** `/data/sdl`, `/data/introspection`, `/data/schema-version`, `/data/domains`, `/data/proto` e `/data/compile` non restituiscono dati di riga, e un client deve leggere lo schema (compresi i campi `@encrypted`) prima di potersi connettere.
- **gRPC e Arrow Flight continuano a servire, con la stessa prova.** Sono i trasporti che i client con cifratura usano davvero; chiuderli lascerebbe un deployment ad alta sicurezza senza protocollo wire. Una chiamata di dati su uno dei due deve portare la stessa chiave KMS come metadati di chiamata.
- **pgwire, Bolt e MCP non si avviano.** Nessuno dei tre ha un handshake per connessione in grado di portare un contesto di decifratura. Un insieme di righe pgwire e un risultato Cypher viaggiano in chiaro, e una chiamata a uno strumento MCP consegna i suoi risultati a un modello come testo. Una porta configurata per uno di essi viene rifiutata all'avvio anziché servita.
- **La protezione delle relazioni non può essere aggirata.** `ignore_relationships` e `relationship_guard: false` vengono entrambi ignorati; vedere [Governance delle relazioni](#relationship-governance-v002).

**Verificare che un deployment sia nella modalità:** il log di avvio la nomina, una richiesta `/data/sql` senza chiave KMS risponde 403 con un messaggio che nomina la modalità ad alta sicurezza, e le porte di pgwire, Bolt e MCP non sono in ascolto.

## Hook di approvazione ABAC {: #abac-approval-hook }

Questo hook di policy esterno facoltativo scatta prima dell'esecuzione della query. Quando è configurato, Provisa chiama il vostro motore di policy con l'identità dell'utente, i ruoli, le tabelle, le colonne e l'operazione. La risposta determina se la query prosegue. Un comando registrato con **Richiede approvazione** viene sottoposto allo stesso hook prima di ogni chiamata; vedere [Chiamate di comandi](#command-calls).

### Ambito {: #scoping }

L'hook scatta solo quando una query tocca una tabella o una sorgente incluse, quindi ogni altra query gira senza costi aggiuntivi.

| Configurazione | Effetto |
| -------- | -------- |
| `auth.approval_hook.scope: all` | Ogni tabella registrata attiva l'hook |
| `sources[].approval_hook: true` | Tutte le tabelle di quella sorgente fanno scattare l'hook |
| `tables[].approval_hook: true` | Quella tabella fa scattare l'hook |

Il flag di una tabella o di una sorgente si imposta anche nella UI di amministrazione, come **Richiede approvazione**:

- Per una tabella, nella sezione **API** del suo modulo. Richiede `table_registration`.
- Per una sorgente, nella sezione **Governance** del suo modulo. Richiede `source_registration`.

Il modulo della tabella indica quando il flag della sua sorgente o `scope: all` copre già la tabella. Entrambi i moduli indicano quando non è configurato alcun hook. Un flag impostato prima viene mantenuto e si applica non appena un hook è configurato. L'hook stesso si imposta solo nella configurazione.

Un flag salvato ha effetto subito, come una configurazione applicata, e viene registrato nella cronologia delle modifiche. Nell'API di amministrazione è `approvalHook` su `tables`, `sources`, `updateTable`, `createSource`, `updateSource` e `updateSourceAllowedDomains`; vedere [Admin GraphQL](admin-graphql.md). Un salvataggio che lo omette mantiene il flag memorizzato, e null viene rifiutato.

Una tabella coperta attiva l'hook su ogni protocollo, per letture e scritture, e quando viene letta tramite una vista. Per le righe inviate a `POST /data/ingest/{source}/{table}` si chiede prima che ne venga scritta alcuna. Per un'istruzione che non legge alcuna tabella registrata, come `SELECT 1`, non si chiede.

Per `CREATE TABLE … AS SELECT` si chiede una volta, come `mutation`, prima che la sua query venga eseguita. `tables` elenca le tabelle lette dalla query per id, e la nuova tabella come `source.schema.table`, perché non ha ancora un id. La nuova tabella è coperta dal flag della sua sorgente o da `scope: all`, quindi si chiede per l'istruzione anche se la sua query non legge alcuna tabella. Un filtro che deve valere sulla nuova tabella fa rifiutare l'istruzione; un filtro che nomina una tabella letta dalla query vale su quella tabella.

Finché un hook è impostato, nulla di ciò che Provisa conserva riceve risposta senza chiedere, a meno che non attiviate le [approvazioni ricordate](#remembered-approvals). La ripetizione di un'istruzione preparata viene richiesta di nuovo, e così una richiesta la cui risposta è nella cache delle risposte. In un ambiente le cui mutazioni sono Reversible, per una mutazione si chiede una volta, come `mutation`. La lettura delle righe che modificherebbe ne fa parte, porta lo stesso filtro aggiunto e non viene richiesta di nuovo.

La costruzione di una vista materializzata su una tabella coperta viene richiesta come `build`. La vostra policy deve consentire `build`. Se nega le operazioni che non conosce, quelle viste smettono di essere aggiornate e vengono lette tramite le loro definizioni.

### Protocolli {: #protocols }

Sono supportati tre trasporti:

| Tipo | Caso d'uso | Campo di configurazione |
| ------ | ---------- | ------------- |
| `webhook` | Qualsiasi servizio di policy con HTTP (OPA, personalizzato) | `url` |
| `unix_socket` | OPA o sidecar di policy sulla stessa macchina | `socket_path` + `url` |
| `grpc` | Servizio di policy co-locato ad alto throughput | `url` (host:port) |

Il trasporto gRPC usa il contratto `provisa.auth.ApprovalService` definito in `provisa/auth/approval.proto`. Implementate questo servizio nel vostro motore di policy:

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

Il canale gRPC è persistente, con un canale per istanza di Provisa riutilizzato per tutte le chiamate a quell'endpoint dell'hook.

#### Tenere aperta la connessione {: #keeping-the-connection-open }

Ogni domanda inviata tramite `webhook` o `unix_socket` porta un nuovo id casuale nell'header `X-Provisa-Question-Id`. Restituitelo nello stesso header della risposta, e Provisa mantiene la connessione per le domande successive invece di aprirne una ogni volta. Per un servizio Flask, dove `is_allowed` è la vostra policy:

```python
@app.post("/evaluate")
def evaluate():
    return {"approved": is_allowed(request.json)}, {"X-Provisa-Question-Id": request.headers["X-Provisa-Question-Id"]}
```

Restituire l'header è facoltativo:

| L'`X-Provisa-Question-Id` della risposta | Effetto |
| -------- | -------- |
| L'id della domanda | La risposta viene usata, e la connessione viene mantenuta |
| Assente | La risposta viene usata, e la connessione viene chiusa |
| Qualsiasi altro id, su una connessione mantenuta | La risposta non viene usata, la connessione viene chiusa, e Provisa ripone la domanda su una nuova connessione |
| Qualsiasi altro id, su una nuova connessione | La risposta non viene usata, e si applica la policy `fallback` |

Restituite l'id in ogni risposta o in nessuna, una volta e invariato: una risposta che lo ripete, o ne cambia maiuscole e minuscole, non nomina la domanda. Una risposta senza di esso su una connessione mantenuta non viene usata, e Provisa ripone la domanda su una nuova connessione. La ripone anche quando il servizio ha chiuso una connessione mantenuta prima di rispondere, quindi il vostro servizio può vedere la stessa domanda due volte.

Una connessione mantenuta non viene più usata dopo 30 secondi senza domande, o quando ha 60 secondi. Un cambio dell'indirizzo o del certificato del servizio viene notato entro quel tempo. Le autorità di certificazione di cui Provisa si fida vengono lette una volta, quindi riavviate Provisa dopo averle cambiate.

### Richiesta / risposta {: #request-response }

Tutti e tre i trasporti portano lo stesso payload:

| Campo | Tipo | Descrizione |
| ------- | ------ | ------------- |
| `user` | string | L'utente autenticato; `anonymous` dove non è configurato alcun accesso (pgwire e Bolt danno il nome inviato dal client), o un lettore di sistema con nome per il lavoro del server stesso. Mai vuoto. Vedere [A nome di chi si chiede](#who-is-asked-as) |
| `roles` | string[] | Il ruolo Provisa con cui agisce la richiesta |
| `tables` | string[] | ID delle tabelle che la query legge o scrive, incluse le tabelle dietro una vista e le tabelle da cui la tabella hub, dei valori, dei collegamenti o degli archi di un'entità prende i suoi valori |
| `columns` | string[] | Nomi registrati delle colonne che la query legge o scrive, incluse quelle usate solo in un filtro o in un ordinamento |
| `operation` | string | `"query"`, `"mutation"`, `"build"` per la costruzione di una vista materializzata, o `"command"` per una chiamata di comando |
| `command` | string | Il nome del comando per una chiamata di comando; vuoto per una query |
| `arguments` | object | Gli argomenti con cui viene chiamato un comando; vuoto per una query |

I trasporti webhook e Unix socket scambiano JSON, con `command` e `arguments` come chiavi. Su gRPC gli argomenti viaggiano come testo JSON `arguments_json`. La risposta deve includere `approved` e può includere `reason` (string) e `additional_filter` (string). Solo il booleano JSON `true` approva. Qualsiasi altro valore, come `"true"` o `1`, è un rifiuto che lo dice, qualunque sia il valore di `fallback`. Anche un corpo che non è un oggetto JSON è un rifiuto.

Una query negata viene rifiutata con 403 e il codice `data.approval_denied`. Il motivo è nel messaggio.

### A nome di chi si chiede {: #who-is-asked-as }

Spesso le righe vengono lette dopo che la richiesta che le voleva è terminata. `user` è allora la persona per cui avviene la lettura:

- Ogni interrogazione di una query in tempo reale chiede a nome del suo sottoscrittore. Una persona che la vostra policy nega dopo la sottoscrizione non riceve altre righe. Ogni interrogazione compare anche nel log di audit delle query a nome di quella persona.
- Una mutazione conservata in un ambiente Reversible chiede a nome della persona che l'ha inviata.
- Il lavoro che una richiesta lascia in esecuzione in background, come un'esecuzione di discovery, chiede a nome della persona che lo ha avviato.
- Un trigger pianificato chiede come `scheduler:<trigger id>`, e la relazione pianificata controlla come `scheduler:relationships:kind_checks`.

Una lettura fatta per nessuna persona viene richiesta con un nome fisso, che la vostra policy può consentire o negare:

| `user` | Che cosa viene letto |
| -------- | -------- |
| `system:view-refresh` | Le righe che una vista materializzata memorizza, per ogni lettore. Vale anche quando l'aggiornamento è stato avviato dalla richiesta di una persona |
| `system:build-check` | Ciò che un controllo delle righe di una costruzione chiede al servizio di qualità dei dati di Provisa |
| `system:live-output` | Le righe che una query in tempo reale invia a un topic Kafka configurato |
| `system:profiler` | L'esecuzione pianificata di una sorgente Data Profiler |
| `system:fake-checks` | I controlli pianificati di ciò che rivelano i valori fittizi |
| `system:model-build` | Ciò che una costruzione del modello misura per le colonne mascherate con valori fittizi |
| `system:metadata-export` | Gli esiti di qualità dei dati che una pubblicazione pianificata invia a un catalogo dati |
| `system:demo-data` | I profili e le righe generate di una demo |
| `system:startup` | La lettura che un worker fa prima di dichiararsi pronto |

Una policy che consente solo gli utenti che conosce deve consentire questi nomi, altrimenti il lavoro si ferma dove l'hook copre una tabella. Un accesso il cui nome utente è uguale a uno di questi nomi viene giudicato come quel nome, quindi non assegnate un nome utente simile.

Provisa non chiede mai con un `user` vuoto. Una lettura che non nomina né una persona né un lettore di sistema viene rifiutata e registrata come errore, anche se `fallback` è `allow`.

### Filtri aggiunti {: #added-filters }

`additional_filter` è una condizione SQL su una riga, come `region = 'east'`. Omettetela, o inviate `null`, per non aggiungerne nessuna.

La condizione vale su ogni tabella coperta che l'istruzione legge o scrive, in ogni ramo, sottoquery e vista, e limita quali righe una scrittura può toccare. Ogni parte unita da `AND` viene applicata separatamente. Per applicare una parte a una sola tabella, qualificate le sue colonne con il nome registrato della tabella, con o senza il suo dominio: `orders.region = 'east'` o `sales.orders.region = 'east'`. Un alias che l'istruzione dà a una tabella non è un nome che il filtro può usare.

Una tabella in una sottoquery del filtro è sempre la tabella registrata con quel nome. Una CTE o una tabella temporanea a cui il chiamante dà lo stesso nome non viene mai letta al suo posto. Scrivete il dominio, come in `sales.payments`, quando due domini hanno una tabella con lo stesso nome.

La richiesta viene rifiutata quando il filtro non può valere:

- A una tabella coperta nell'istruzione manca una colonna che il filtro legge, e il filtro non nomina la sua tabella. Con `scope: all` anche una vista è una tabella coperta.
- Il filtro nomina una tabella che l'istruzione non legge.
- Una tabella coperta viene letta tramite una vista servita dalle sue righe memorizzate: una vista bitemporale, una vista di una trasformazione di colonna o di un comando di codice, o una copia che un'altra regione conserva. Vale anche se l'istruzione legge la tabella anche direttamente.
- I valori di una tabella coperta vengono letti dalla tabella hub, dei valori, dei collegamenti o degli archi di un'entità, o nelle pagine delle entità di uno steward (coppie respinte, blocchi troppo grandi, conflitti di alias, suggerimenti di alias, spiegazioni dei nomi).
- Il filtro non è una condizione: un'istruzione, più istruzioni, un valore, un aggregato, o una condizione con un parametro come `$1`.
- Una sottoquery nel filtro legge un nome che nessuna tabella registrata ha, o che ne ha più di una.
- Una sottoquery nel filtro legge la riga esterna. `id IN (SELECT order_id FROM sales.payments)` funziona; `EXISTS (SELECT 1 FROM sales.payments p WHERE p.order_id = orders.id)` no.
- La richiesta è un `build`, le cui righe vengono memorizzate per ogni lettore, o un `command`.

### Chiamate di comandi {: #command-calls }

Un comando con `requires_approval` impostato (l'interruttore **Richiede approvazione** nel modulo del comando) passa dall'hook prima di ogni chiamata, su ogni superficie. Viene eseguito solo se l'hook approva. La richiesta contiene `operation: "command"`, il nome del comando e i suoi argomenti; `tables` e `columns` sono vuoti.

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

Due rifiuti, entrambi 403:

- `functions.approval_unavailable`: nessun hook è configurato. A differenza di una query, un comando che richiede approvazione non passa mai senza di esso.
- `functions.approval_denied`: l'hook non ha approvato, oppure ha aggiunto un filtro, che un comando non può portare. Il motivo è nel messaggio.

### Approvazioni ricordate {: #remembered-approvals }

Potete fare in modo che Provisa ricordi le risposte del servizio per un breve tempo, così che per la stessa query della stessa persona non si chieda di nuovo entro quel tempo. È disattivato per impostazione predefinita. Attivatelo in **Admin > Security > Approval Hook**, dove parte da 5 secondi.

Il tempo è l'impostazione `auth.approval_hook.remember_s`, in secondi interi. A 0 è disattivato; si può impostare da 1 a 60. Si trova anche nella scheda Sicurezza della pagina delle impostazioni. Per una distribuzione senza un valore salvato, impostate la variabile d'ambiente `PROVISA_APPROVAL_HOOK_REMEMBER_S` o inserite `remember_s` nel blocco dell'hook. Un valore salvato prevale sulla variabile d'ambiente, che prevale sul file di configurazione.

```yaml
auth:
  approval_hook:
    type: webhook
    url: "http://opa.internal:8181/v1/data/provisa/allow"
    remember_s: 5       # 0 (the default) asks the service for every query
```

Una modifica salvata non richiede un riavvio. Il processo server che la salva la usa dalla query successiva, e gli altri la recepiscono entro pochi secondi.

Con questa opzione attiva, il vostro servizio di approvazione non vede più ogni query, e una modifica apportata al servizio impiega fino a `remember_s` secondi per avere effetto. La pagina lo indica accanto all'impostazione.

Che cosa viene ricordato, e per cosa:

- Una risposta viene riutilizzata solo per una domanda che coincide in tutto ciò che viene inviato al servizio: `user`, `roles`, `tables`, `columns`, `operation` e i valori di sessione. Per un'altra colonna o un'altra persona si chiede.
- Vengono ricordate solo le query. Per una mutazione, un `build` e una chiamata a un comando si chiede ogni volta.
- Un diniego viene ricordato per lo stesso tempo di un'approvazione.
- Il `additional_filter` di un'approvazione viene ricordato con essa e applicato ogni volta che l'approvazione viene usata.
- Una risposta che il servizio non ha dato non viene mai ricordata: la risposta di `fallback` per un servizio non raggiungibile, troppo lento o dietro un circuit breaker aperto vale solo per quella richiesta.
- Le risposte sono tenute nella memoria di ogni processo Provisa. Una modifica alla configurazione dell'hook riparte senza risposte ricordate, e così una modifica a `remember_s`.

Il log di audit delle query indica quando un'istruzione è stata lasciata passare, o rifiutata, in base a una risposta ricordata: la sua colonna `enforced` contiene `"approval": "remembered"`.

### Timeout e fallback {: #timeout-and-fallback }

```yaml
auth:
  approval_hook:
    type: grpc          # webhook | grpc | unix_socket
    url: "localhost:50051"
    timeout_ms: 500     # default 500
    fallback: deny      # allow | deny — applied on timeout or error
    scope: ""           # "" = use per-table/per-source flags; "all" = every registered table
```

In caso di timeout o di errore di trasporto si applica la policy `fallback`. Il timeout predefinito è 500 ms, quindi un hook che impiega di più a rispondere non ha risposto. Con `fallback: allow`, una tale richiesta viene allora eseguita come se l'hook l'avesse approvata, senza filtro aggiunto, anche se l'hook l'avrebbe negata. Impostate `timeout_ms` sopra la risposta più lenta che vi aspettate, oppure mantenete `fallback: deny`.

Una richiesta ha anche un proprio limite di tempo, impostato per il protocollo da cui è arrivata. Se scade prima che l'hook abbia risposto, la richiesta termina con il suo timeout: la risposta tardiva non viene usata, e nemmeno la policy `fallback`.

Un circuit breaker impedisce che un endpoint hook lento trattenga ogni richiesta. Si apre dopo 5 errori consecutivi, e mentre è aperto risponde la policy `fallback`. Dopo 30 secondi una chiamata viene lasciata passare come prova: se riesce il breaker si chiude, e se fallisce il breaker si apre per altri 30 secondi.

### Esempio di configurazione {: #configuration-example }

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

## Segreti {: #secrets }

Le credenziali usano la sintassi `${env:VAR_NAME}`, risolta in fase di esecuzione. Le password non vengono mai memorizzate nel database di configurazione.

Per il servizio di segreti completo (vault, sintassi dei riferimenti e provider) vedere [Segreti](secrets.md).
