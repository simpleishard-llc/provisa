# Ambienti {: #environments }

Un ambiente è una copia con nome del modello governato di un'organizzazione. Fisicamente la copia è uno schema PostgreSQL separato, uno schema vero senza colonna discriminante né prefisso. Così ogni query di repository esistente è corretta dentro un ambiente senza essere riscritta, e un predicato dimenticato non può rendere le righe di un ambiente leggibili da un altro.

Ogni organizzazione nasce con un ambiente chiamato `prod`. Non può essere eliminato né rinominato.
Una richiesta che non nomina alcun ambiente viene servita da `prod`; una richiesta che nomina un
ambiente inesistente viene rifiutata.

Gli ambienti sono disponibili per le organizzazioni con un piano a pagamento.

Per riempire un ambiente non di produzione con dati sicuri da usare, vedere [Creare ambienti di test](test-data.md).

## Nomi degli ambienti {: #environment-names }

Un nome deve corrispondere a `[a-z][a-z0-9_]{1,31}`: da due a trentadue lettere minuscole, cifre e trattini bassi, iniziando con una lettera. `prod` e i nomi che iniziano con `pg_` vengono rifiutati. La lunghezza massima per un'organizzazione dipende dal suo id. PostgreSQL tronca in silenzio un identificatore oltre i 63 byte, e il limite protegge dal nome di schema più lungo che un ambiente ricava.

## Stadi {: #stages }

Ogni ambiente dichiara uno di quattro stadi: produzione, preprod, test e sviluppo. `prod` parte come produzione, e un nuovo ambiente parte come sviluppo. Un numero qualsiasi di ambienti può condividere uno stadio, quindi potete avere più ambienti di produzione, per esempio uno per regione.

Usate preprod per un ambiente che rispecchia la produzione. Contiene lo stesso modello, e le sue sorgenti sono di solito legate a mirror della produzione. Lì si fa il debug degli incidenti di produzione.

Lo stadio è un'etichetta per la reportistica e la visualizzazione. Non cambia mai ciò che qualcuno può fare. Questo dipende solo dai ruoli assegnati nell'ambiente. Vedete lo stadio accanto al nome di ogni ambiente nel selettore degli ambienti. I report di utilizzo, salute delle query, rifiuti di policy e costi possono essere filtrati e raggruppati per stadio. Anche il log di audit e gli export di catalogo e lineage lo portano, così un catalogo a valle può distinguere gli asset di produzione dagli altri.

Cambiate uno stadio nella colonna Stage della pagina Environments, oppure tramite l'API:

```bash
curl -X PATCH https://provisa.example.com/admin/orgs/acme/environments/eu_prod \
  -H 'Content-Type: application/json' \
  -d '{"stage": "production"}'
```

Il creatore di un ambiente può cambiarne lo stadio, e così può fare un amministratore dell'organizzazione. Ogni modifica viene registrata nel log di audit con lo stadio che ha sostituito.

## Stato {: #status }

Lo stato di un ambiente dice se il suo modello può rispondere alle query:

| Stato | Significato |
| --- | --- |
| `absent` | Non contiene alcuna sorgente, quindi non c'è nulla da collegare. |
| `inert` | Il suo modello è presente e nessuna delle sue sorgenti è collegata. Le sue tabelle non restituiscono dati finché non ne collegate una. |
| `ready` | Almeno una sorgente è collegata. Accanto è mostrato il numero di sorgenti non collegate. |

La pagina Ambienti mostra lo stato di ogni ambiente, e il selettore degli ambienti segnala quelli inerti. `provisa env list` e `provisa env show` lo stampano. L'API restituisce `status`, `source_count` e `unbound_source_count` per ogni ambiente:

```bash
curl https://provisa.example.com/admin/orgs/acme/environments
```

Per rendere pronto un ambiente inerte, collegate le sue sorgenti (vedere [Binding](#bindings)).

## Che cosa porta con sé una copia {: #what-a-copy-carries }

Ogni tabella dello schema dell'organizzazione rientra in esattamente una classe. La classificazione è una lista di inclusione: una tabella aggiunta in seguito non viaggia finché qualcuno non ne nomina qui la classe, così una tabella dimenticata si vede come un test rosso.

| Classe | Tabelle | Che cosa succede nella copia |
| --- | --- | --- |
| CARRIED | domains, naming_rules, registered_tables, table_columns, relationships, metrics, roles, rls_rules, tags, tag_param_values, tag_assignments, termini del glossario, materialized_views, calendars, api_endpoints, tracked_functions, tracked_webhooks, table_meta_links | Copiate per intero |
| IDENTITY_ONLY | sources, api_sources, kafka_sources | Viaggiano i campi di identità e di governance; i valori di connessione restano indietro (vedere Binding) |
| SEEDED_AT_CREATION | roles, user_role_assignments | Copiate solo alla prima creazione di un ambiente; i merge successivi le lasciano stare |
| PARTIAL | org_settings | Copiate per chiave: le impostazioni di governance viaggiano, le chiavi che nominano una destinazione esterna o il runtime specifico dell'ambiente restano indietro |
| NEVER_SENSITIVE | org_secrets, user_directory | Mai copiate |
| NEVER_RUNTIME | mv_refresh_log, relationship_candidates, admin_audit_log e altre | Mai copiate |

`SEEDED_AT_CREATION` esiste perché un nuovo ambiente ha bisogno di ruoli e assegnazioni, altrimenti si apre senza che nessuno possa agire. Perciò ruoli e assegnazioni viaggiano una sola volta, alla creazione, e da lì in poi ciascun ambiente tiene le proprie. Un merge successivo non porta mai le assegnazioni di `prod` in un branch, né quelle di un branch in `prod`. Chi detiene quale ruolo in un ambiente resta una decisione di quell'ambiente.

## Binding {: #bindings }

I binding sono le colonne che dicono dove punta davvero un'origine: `host`, `port`, `database`, `username` e le altre. Non viaggiano mai in una copia. Un ambiente non ancora collegato viene marcato `unbound` invece di essere lasciato vuoto, perché un host vuoto non equivale a nessun host, e il costruttore della connessione lo leggerebbe come `localhost:5432`.

Un ambiente creato in qualsiasi modo tranne Unbound copia la connessione di ogni sorgente dal suo padre,
esattamente come il padre l'ha scritta. Un riferimento `${secret:...}` o `${env:...}` viene copiato come quel
riferimento, mai risolto. Dopo la creazione la copia è la riga propria dell'ambiente, modificabile nella pagina
Sorgenti, e nulla viene risolto attraverso il padre quando si costruisce il runtime dell'ambiente.
Il campo `binding` di ogni sorgente dice da dove viene la sua connessione: `copied`, `own` (data in questo
ambiente) o `unbound`. Modificare una connessione copiata la rende `own`. **Ricopia dal padre**
(`POST /admin/orgs/{org}/environments/{name}/sources/recopy`) copia di nuovo le connessioni del padre.
Un merge o un deploy non porta connessioni, quindi una sorgente che introduce arriva `unbound`.

## La proiezione git {: #the-git-projection }

Ogni scrittura nel modello fa il commit del risultato sul branch git dell'ambiente. Fare il deploy di un albero richiede una chiamata esplicita. Una pull request unita sull'host git non si distribuisce da sola.

Ogni entità ha un file. Il percorso è l'indirizzo `provisa://` dell'entità senza schema e organizzazione: `provisa://acme/sales/tables/Order` diventa `sales/tables/Order.yaml`. Le origini finiscono in `sources/`, i command in `commands/` e le metriche in `metrics/`. Le righe figlie che dipendono da un padre (colonne, relazioni, regole RLS) vengono scritte dentro il file del padre, senza file propri.

I comandi e le loro assegnazioni di tag sopravvivono al viaggio di andata e ritorno. Un tag su un
comando viene instradato verso il file del comando stesso (`commands/<name>.yaml`); un tag che non
appartiene ad alcun file scompare dalla proiezione e verrebbe eliminato al deployment successivo di
quell'albero.

Nessuna chiave surrogata arriva in un file. `registered_tables.id` è un intero autoincrementale, quindi lo stesso modello riceve interi diversi in due ambienti, e un dump ingenuo risulterebbe diverso da sé stesso. Ogni chiave surrogata viene omessa, e ogni riferimento a una di esse viene scritto come percorso della destinazione.

La serializzazione è deterministica. Le chiavi vengono emesse in ordine alfabetico, le collezioni
figlie ordinate per indirizzo, e lo stile YAML è fisso. Due ambienti che contengono lo stesso modello
producono alberi identici byte per byte.

## Merge

Unire il modello di un ambiente in un altro aggiorna per identità: ogni oggetto che l'origine possiede viene creato o aggiornato nella destinazione. Gli oggetti che l'origine non ha più vengono rimossi solo se chi chiama chiede esplicitamente le rimozioni. Un merge è una sola transazione, quindi se fallisce a metà la destinazione resta com'era.

Prima di applicare, chiamare l'endpoint di anteprima (`GET /admin/orgs/{org_id}/environments/{name}/merge-preview`) oppure passare
`dry_run: true`. L'anteprima percorre lo stesso codice usato dal merge; è un endpoint `GET` proprio
perché uno script CI che sbagli il flag non possa applicare per errore il merge che intendeva solo
ispezionare.

Un merge lascia i binding, i ruoli e i segreti della destinazione esattamente com'erano. Un ambiente
di sviluppo non perde le proprie connessioni al database perché ha preso un modello più recente da
prod. Prod non acquisisce le concessioni di dev.

### Che cosa nomina il report {: #what-the-report-names }

Il report del merge elenca, per percorso, cosa è stato aggiunto, cambiato, rimosso e lasciato com'era. Nomina anche i **conflitti**: oggetti che entrambi i lati hanno cambiato dall'ultimo commit in comune. Un conflitto viene segnalato, e vince l'origine, perché è questo che significa un merge in una destinazione. Provisa non offre risoluzione dei conflitti, né marcatori di merge, né scelta per oggetto. La lista dei conflitti vale come segnale: due persone stavano modificando lo stesso oggetto senza saperlo.

Quando entrambi i lati hanno portato un oggetto allo stesso valore, sono d'accordo e non c'è conflitto. Quando i due ambienti non hanno alcun antenato comune, nel report la base è `None`, e una lista di conflitti vuota significa che non è stato confrontato nulla, non che nulla si sia scontrato.

Il merge arriva come un unico commit squash sul branch della destinazione. Il messaggio di commit è obbligatorio e non può essere vuoto, perché è l'unico racconto del lavoro che lo squash rappresenta. I commit dell'origine restano dove sono e si possono ancora distribuire per SHA in seguito.

## Pull

Il pull prende ciò che il remote contiene per un ambiente e ne fa il modello. Non fa avanzare
direttamente il branch locale in fast-forward; applica l'albero recuperato attraverso il normale
percorso di deployment, così le stesse validazioni e lo stesso audit che governano un deployment
manuale governano anche un pull.

Come un merge, un pull riporta cosa ha sovrascritto: gli oggetti che l'albero in arrivo ha cambiato e che anche l'ambiente locale aveva cambiato dall'ultimo commit in comune delle due linee. Una modifica locale mai committata rende l'ambiente disallineato (vedi Cronologia sotto), e un pull la nomina nel report come una modifica normale.

Un pull viene rifiutato quando le due linee sono **divergenti**, cioè ciascuna ha commit che l'altra non ha. Il rifiuto elenca gli oggetti toccati da entrambi i lati, così chi deve decidere quale lavoro sopravvive sa quali oggetti guardare.

## Cronologia {: #history }

Ogni deploy sposta in avanti il cursore dell'ambiente lungo la sua linea di commit. Un annulla torna indietro di un commit, e un ripristina avanza di nuovo verso il punto da cui era partito l'annulla. Nessuno dei due rimuove un commit. Tornare indietro aggiunge una posizione e lascia la cronologia com'è.

Un branch nasce sulla punta dell'ambiente da cui è stato creato, quindi un annullamento si ferma a
quel punto di innesco e non prosegue sui commit dell'ambiente genitore.

I flag `can_undo` e `can_redo` arrivano con la risposta dell'elenco degli ambienti. Entrambi valgono `false` quando la proiezione non contiene il commit che il model store nomina, uno stato che il design ammette e chiama **disallineato**. Un nodo il cui archivio del repository non ha mai ricevuto un certo commit elenca comunque i suoi ambienti; cambiano solo le risposte sulla cronologia.

## Cambiare un modello di produzione {: #changing-a-production-model }

Cambiate un modello di produzione tramite deploy:

1. Fate la modifica in un ambiente di sviluppo e provatela lì.
2. Promuovetela. Fate il merge dell'ambiente in quello successivo, oppure fate il push del suo branch e il merge di una pull request sul vostro host git.
3. Fate il deploy in produzione. Fate il merge in `prod`, oppure eseguite `provisa env deploy`. Se `prod` è [protetto](#protected-environments), prima qualcun altro approva la richiesta.
4. Riavviate ogni istanza di Provisa che serve il modello.

Questa è la prassi supportata per la produzione. Il riavvio garantisce che la modifica valga ovunque: ogni processo riparte con il modello distribuito e non conserva nulla di ciò che ha costruito con quello vecchio.

```bash
provisa env merge --org acme --from dev --into prod --message "Mask customer email" --dry-run
provisa env merge --org acme --from dev --into prod --message "Mask customer email"
```

Riavviate con il comando della vostra installazione:

| Installazione | Riavvio |
| --- | --- |
| [Host Linux](install-host.md#operate) | `sudo systemctl restart provisa` |
| [Kubernetes](deployment.md#kubernetes-helm) | `kubectl rollout restart deployment/provisa-provisa --namespace provisa` |
| Installer macOS, installer Windows, AppImage Linux o `install.sh` | [`provisa restart`](deployment.md#cli-commands) |
| pip | Nessun comando di riavvio. Premete Ctrl+C ed eseguite di nuovo [`provisa run`](cli.md) |

### Cambiare il modello di un server in esecuzione {: #changing-the-model-of-a-running-server }

Potete anche cambiare il modello mentre il server è in esecuzione, nell'interfaccia di amministrazione o tramite l'API di amministrazione. È supportato. Usatelo per lo sviluppo, per la valutazione e in un sito che modifica il suo modello sul posto. Un merge o un deploy raggiunge un server in esecuzione allo stesso modo.

Ogni worker di ogni istanza ha la modifica entro l'intervallo di propagazione, 2 secondi per impostazione predefinita. Una richiesta già in esecuzione quando arriva la modifica può terminare con il modello con cui è iniziata.

Una modifica della connessione di un'origine attende ogni worker. Il nuovo indirizzo viene letto non appena ogni worker ha smesso di rispondere dal vecchio, il che richiede circa un secondo. Un worker andato in crash non può segnalarlo: una modifica fatta entro 90 secondi dal crash attende ciò che ne resta, per quante volte venga ritentata, e una successiva non attende nulla. Un worker che non riesce a raggiungere il control plane rifiuta le letture federate dopo 80-90 secondi, finché non ci riesce, quindi un failover del control plane di circa un minuto non rifiuta nulla.

Per garantire che una modifica valga ovunque, riavviate. Fatelo sempre dopo aver ristretto un ruolo o i suoi filtri di riga. Togliere un'assegnazione, un'appartenenza, un account o un token non richiede un riavvio: vale [entro 5 secondi](security.md#when-a-change-takes-hold).

Impostate l'intervallo nella pagina Impostazioni della distribuzione, sotto Concorrenza, come **Intervallo di ricaricamento delle impostazioni**. Il file di configurazione lo accetta come `server.config_reload_interval`:

```yaml
server:
  config_reload_interval: 2
```

## Autorizzazione {: #authorization }

Ciò che potete fare in un ambiente deriva solo dai ruoli che vi sono assegnati lì. I ruoli e le loro assegnazioni vivono nello schema proprio di ciascun ambiente, quindi assegnare a qualcuno Developer in `dev` non gli dà nulla in `prod`. Nessun ambiente aggiunge, rimuove o sostituisce un diritto. I ruoli standard significano la stessa cosa ovunque.

Plasmate `prod` per assegnazione. Un membro che non deve scrivere dati né cambiare il modello in produzione vi detiene Analyst e detiene Developer nei propri ambienti. Una pipeline che scrive in produzione detiene Data writer solo in `prod`. In `prod`, membri, assegnazioni di ruoli e di entitlement, connessioni, credenziali e metadati di business vengono cambiati direttamente da chi detiene il diritto. La struttura del modello e la policy di accesso di solito arrivano per merge o deploy, ma chi detiene il diritto può cambiarle anche in `prod`.

Quattro diritti governano gli ambienti stessi.

| Diritto | Chi lo detiene (ruoli standard) | Che cosa governa |
| --- | --- | --- |
| `environment_switch` | Viewer, e quindi ogni ruolo standard costruito su di esso | Essere serviti da un ambiente diverso da `prod` |
| `environment_owned_management` | Developer | Creare un ambiente, ed eliminare o cambiare lo stadio di uno che avete creato |
| `environment_management` | Org admin | Creare, eliminare e proteggere qualsiasi ambiente |
| `environment_data` | Org admin | Le scelte sui dati di un ambiente, come la sua modalità dati e i binding delle sorgenti |

Una modifica a un ambiente interroga i ruoli assegnati a voi nell'ambiente che modifica, qualunque sia l'ambiente che serve la vostra richiesta. Distribuire in `prod`, annullarvi una modifica o approvare un merge verso di esso richiede `environment_management` in `prod`, anche quando lavorate da `dev`. Un merge che si applica subito richiede quel diritto nella sua destinazione, o la proprietà della destinazione. Un merge che attende l'approvazione non richiede alcun diritto nella sua destinazione. La creazione di un ambiente, e l'integrazione del repository, interrogano i vostri ruoli in `prod`.

Un token di accesso personale agisce solo nell'ambiente in cui è stato emesso, qualunque cosa deteniate altrove. Distribuire in `prod` richiede un token emesso in `prod`, e così creare un ambiente, recuperare dal remoto e il resto dell'integrazione del repository. Un token propone un merge dal proprio ambiente o verso di esso, e applica un merge solo verso il proprio. Solo un token dell'origine può chiedere di ritirare quell'origine. Il token di una sandbox demo agisce in ogni ambiente della sua sandbox.

Un deploy il cui `ref` nomina il branch di un altro ambiente richiede anche il diritto di esplorare quel branch: `environment_management` lì, o la proprietà di quell'ambiente.

`prod` non richiede alcun diritto. Serve ogni richiesta che non nomina un ambiente, e rifiutarlo significherebbe rifiutare ogni richiesta.

Il controllo avviene dove si sceglie l'ambiente, prima di raggiungere qualsiasi route. Poiché l'ambiente viene legato nel middleware, un solo controllo copre HTTP, GraphQL, SQL e i protocolli wire insieme. Un accesso che non detiene alcun ruolo nell'ambiente che nomina viene rifiutato lì, quindi gli ambienti in cui potete passare sono quelli in cui avete un'assegnazione.

### Quale ambiente serve una sessione {: #which-environment-a-session-is-served-by }

Una richiesta HTTP nomina il suo ambiente nell'header `x-provisa-env`. pgwire, Bolt, Flight SQL, gRPC e MCP non portano un header del genere. Per una sessione su uno qualsiasi di essi, Provisa sceglie l'ambiente esattamente come fa per una richiesta HTTP senza l'header.

1. Provisa serve un token di accesso personale dall'ambiente in cui il token è stato emesso.
2. Senza un tale token, Provisa serve un membro vincolato a un ambiente (un visitatore di una sandbox) da quell'ambiente.
3. Tutti gli altri ottengono `prod`.

Provisa costruisce il runtime di quell'ambiente per la sessione, e ogni istruzione che la sessione esegue legge il modello di quell'ambiente. Quando l'ambiente non esiste più o è scaduto, Provisa rifiuta l'accesso. Non ripiega mai su `prod`.

### L'autorità del proprietario di un ambiente {: #environment-owner-authority }

Dentro un ambiente che avete creato, avete le capacità del ruolo Developer qualunque ruolo vi sia assegnato lì, meno `usage`. Questo vi permette di costruire il modello nel vostro branch. Interrogare, scrivere e ottenere risultati completi derivano solo dai ruoli che vi sono assegnati in quell'ambiente.

La concessione è derivata da `environments.created_by` al momento dell'autorizzazione, mai scritta
in una tabella di concessioni. Eliminare l'ambiente la rimuove nello stesso atto.

I file del modello contengono come testo gli alias dello steward di ogni entità. Come proprietario potete
leggerli lì, anche quando non potete leggere la colonna di origine da cui proviene un alias. Altrove non cambia
nulla: la pagina di un'entità e le vostre query mostrano i suoi alias solo se leggete tutte le origini
dell'entità.

L'appartenenza ai domini continua a limitare ciò che il proprietario può modificare. Creare un
branch cambia ciò che un membro può fare; non cambia mai su quali domini può farlo.

## Ambienti protetti {: #protected-environments }

Un ambiente può essere protetto. Un merge o un deployment verso un ambiente protetto non viene
applicato al momento della richiesta; viene proposto, e qualcuno diverso da chi lo ha richiesto deve
approvarlo.

`prod` diventa protetto automaticamente appena l'organizzazione ha più di un membro. Un'organizzazione con un solo membro non può soddisfare "qualcuno diverso dal richiedente", quindi lì la regola non si applica; renderebbe impossibile fare merge in `prod`. Un org_admin può marcare protetto qualsiasi ambiente.

Una richiesta di merge è una riga salvata, e nessuna finestra di conferma la sostituisce. Chi approva è per definizione una persona diversa dal richiedente e non è presente al momento della richiesta. Una conferma effimera costringerebbe ad approvare dentro la sessione del richiedente, che è proprio ciò che la regola vieta.

La riga della richiesta porta con sé il report del merge accanto al messaggio di chi ha richiesto.
L'obsolescenza è derivata al momento della lettura, mai memorizzata, perché ripianificare al momento della
lettura e confrontare con il report memorizzato è l'unica versione che non può sbagliare. Una
richiesta obsoleta deve essere ripresentata. Chi richiede non può approvare la propria richiesta.

Stati del ciclo di vita di una richiesta: `requested` → `approved`/`rejected` → `applied`. `stale` è
derivato.

I deploy da un ref del repository passano dalla stessa porta, e la richiesta fissa lo SHA al momento della proposta. Se il ref si sposta tra la proposta e la decisione, chi approva legge il report del commit fissato, non quello nuovo.

!!! note
    La UI delle richieste di merge si trova nella scheda **Merge requests** del pannello Ambienti.
    La colonna **Report** mostra per conteggio che cosa cambierebbe; la riga si espande per mostrare
    il dettaglio oggetto per oggetto.

## I comandi CLI `env` {: #the-env-cli-commands }

`provisa env deploy` invia il modello di un ref in un ambiente. Esce con 0 quando il deploy è stato applicato o era una prova, e con 2 quando l'ambiente è protetto e il deploy è stato solo proposto. Una pipeline che trattasse un'approvazione in attesa come un deploy rilasciato sbaglierebbe, e il codice di uscita distingue i due casi.

```
provisa env deploy --org acme --env prod --ref main --token <token> --api <url>
```

`provisa env fetch` porta i branch remoti dell'org nel repository locale. Un deployment può poi
nominare `origin/<branch>`.

```
provisa env fetch --org acme --api <url> --token <token>
```

Entrambi i comandi accettano `--api` (l'URL dell'API di Provisa) e `--token` (un bearer token).
Impostare `PROVISA_API_URL` e `PROVISA_API_TOKEN` nell'ambiente per non doverli passare a ogni
chiamata.

La tipica pipeline CI per un flusso di lavoro basato su repository:

```bash
provisa env fetch --org acme --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
provisa env deploy --org acme --env prod --ref "origin/main" \
  --message "release: $GIT_COMMIT_MSG" \
  --api "$PROVISA_API_URL" --token "$PROVISA_API_TOKEN"
```

---

## Vedi anche {: #see-also }

- [Deployment](deployment.md): come predisporre il control plane a cui gli ambienti si collegano
- [Comandi](commands.md): funzioni tracciate e webhook che compaiono nell'albero di ogni ambiente
- [Creare ambienti di test](test-data.md): profilare la produzione, dichiarare dati fittizi, generare dati sintetici per un ambiente non di produzione
- [Metodi dei dati fittizi](fake-methods.md): ogni tipo di dato fittizio e ogni metodo che una colonna può dichiarare
