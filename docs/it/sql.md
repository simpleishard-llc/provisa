# SQL

Provisa legge l'SQL di PostgreSQL, sui nomi del vostro modello. Questa pagina descrive gli strumenti per scriverlo nel browser e le due clausole che Provisa aggiunge a PostgreSQL. La stessa istruzione dà la stessa risposta qualunque motore la esegua, e si applicano gli stessi diritti comunque sia scritta.

## Scrivere SQL nel browser {: #writing-sql-in-the-browser }

La pagina SQL ha un editor e un **Canvas**. Il Canvas disegna la stessa istruzione come tabelle e join, quindi un cambiamento nell'uno si vede nell'altro. Trascinatevi tabelle dalla barra laterale per iniziare una query.

### Scoprire come si collegano le tabelle {: #find-how-tables-connect }

Non serve conoscere i join in anticipo. Fate clic tenendo premuto Maiusc su due o più tabelle nel Canvas e scegliete **How do these connect?** Provisa elenca i modi più brevi per andare dall'una all'altra attraverso relazioni approvate, e descrive ciascuno in una frase:

> Ogni riga di orders corrisponde a una riga di customers.

Puntate su un percorso per vederne l'anteprima. **Add these tables** lo inserisce nella query, insieme alle tabelle che attraversa. Una tabella che non si unisce a nient'altro è contrassegnata **Not connected**, e potete porre la stessa domanda solo su di essa.

I join che il Canvas aggiunge conservano le righe senza corrispondenza. Attivate **Keep only matches** per scartarle, o impostate il tipo di un singolo join facendovi clic.

### Chiedere a Polly dove state lavorando {: #ask-polly-where-you-are-working }

Selezionate una parte di un'istruzione e premete Ctrl+' (⌘' su un Mac). Sotto la selezione si apre un piccolo riquadro, dove Polly può spiegare l'SQL, correggerlo, ottimizzarlo o fare ciò che digitate. Lo stesso riquadro si apre da un messaggio di errore e dall'intestazione di una colonna dei risultati.

La vostra istruzione resta com'è finché non scegliete **Replace selection** o **Insert below**. Se nel frattempo avete modificato il testo, non viene scritto nulla e il riquadro dice perché. **Continue in Polly** sposta lo scambio nel pannello di Polly.

Mentre scrivete, gli editor SQL suggeriscono i vostri domini, le loro tabelle e colonne, e le parole chiave, le funzioni e i tipi che potete usare qui. Le istruzioni che Provisa non esegue, come `COPY`, `GRANT` e `VACUUM`, non vengono suggerite. Fa eccezione un comando che invia SQL nativo a un'origine: il suo editor suggerisce le parole proprie di PostgreSQL.

## PIVOT e UNPIVOT {: #pivot-and-unpivot }

PostgreSQL non ha nessuna delle due clausole. Provisa le aggiunge entrambe, nella forma usata dal T-SQL di SQL Server, con le virgolette doppie attorno ai nomi dove T-SQL ha le parentesi quadre. Funzionano nell'SQL explorer, su pgwire e Flight SQL, e nella definizione di una vista.

Ciascuna si appoggia a un elemento di `FROM`: una tabella, una vista o una subquery.

### PIVOT: da righe a colonne {: #pivot-rows-into-columns }

```sql
FROM source PIVOT (aggregate(value) FOR column IN ("email", "phone")) AS name
```

Prendete una tabella con una riga per ogni valore che un cliente ha:

| hub_key | key_space | value |
| --- | --- | --- |
| 1 | email | `a@example.com` |
| 1 | phone | 555-0100 |
| 2 | email | `b@example.com` |

Questo dà una riga per ogni `hub_key`, con una colonna per ogni nome elencato:

```sql
SELECT *
FROM (SELECT hub_key, key_space, value FROM entities.customer__values) AS v
PIVOT (MAX(value) FOR key_space IN ("email", "phone")) AS g
```

| hub_key | email | phone |
| --- | --- | --- |
| 1 | `a@example.com` | 555-0100 |
| 2 | `b@example.com` | null |

- **In base a che cosa raggruppa.** Ogni colonna dell'origine che la clausola non nomina. Selezionate solo quelle che volete in una subquery, come sopra.
- **I nomi elencati.** Ciascuno è il valore cercato e il nome della colonna creata. Viene convertito nel tipo della colonna con cui è confrontato, quindi `FOR year IN ("2024", "2025")` funziona su un intero. Per dare un altro nome a una colonna, fatelo nell'elenco del `SELECT`.
- **I valori devono essere elencati.** `FOR key_space IN (ANY)` e una subquery vengono rifiutati, perché le colonne di una risposta sono note prima della sua esecuzione.
- **Un solo aggregato**, e il nome dopo `AS` è obbligatorio.

### UNPIVOT: da colonne a righe {: #unpivot-columns-into-rows }

```sql
FROM source UNPIVOT (value FOR column IN ("email", "phone")) AS name
```

Questo dà una riga per ogni colonna elencata di ogni riga. `value` e `column` sono i nomi delle due colonne create:

```sql
SELECT id, kind, value
FROM crm.people
UNPIVOT (value FOR kind IN ("email", "phone")) AS u
```

Una colonna che è null non dà alcuna riga. Le colonne elencate devono avere un tipo comune. Dove non lo hanno, convertitele a uno stesso tipo in una subquery.

### Che cosa rappresenta ciascuna {: #what-each-stands-for }

Entrambe sono modi più brevi di scrivere SQL che potreste scrivere a mano. Provisa le sostituisce con esso prima che qualunque altra cosa legga l'istruzione, e a nessun motore viene inviata una delle due clausole. Il primo esempio significa:

```sql
SELECT hub_key,
       MAX(CASE WHEN key_space = 'email' THEN value END) AS email,
       MAX(CASE WHEN key_space = 'phone' THEN value END) AS phone
FROM entities.customer__values
GROUP BY hub_key
```

I diritti si applicano quindi come a quell'istruzione. Regole di riga e maschere si applicano prima all'origine, e dove `value` è mascherato per il vostro ruolo, `email` e `phone` contengono valori mascherati. Un PIVOT raggruppa solo in base alle colonne che il vostro ruolo può vedere, e nominarne una che non può vedere viene rifiutato.

Una vista salvata con una delle due clausole viene memorizzata come l'SQL che rappresenta, e la sua definizione si legge così quando la riaprite. Un PIVOT direttamente su una tabella raggruppa in base alle colonne che la tabella ha quando la vista viene salvata. Per raggruppare in base a una aggiunta dopo, salvate di nuovo la vista.

Una clausola che Provisa non può sostituire viene rifiutata con il motivo, e non viene mai lasciata fuori dall'istruzione. Tre motivi comuni:

| Il messaggio dice | Fate così |
| --- | --- |
| The columns of the source are not known here | Nominatele in una subquery: `FROM (SELECT a, b FROM ...) AS source PIVOT (...)` |
| Its result would have two columns of one name | Lasciate l'altra colonna fuori dalla subquery, o datele lì un altro nome |
| It stands on a join | Mettete il join in una subquery che nomini le sue colonne |

## Asterischi che PostgreSQL non ha {: #stars-postgresql-doesnt-have }

Alcuni motori accettano un asterisco che sta per colonne scelte da un pattern, o un asterisco in punti in cui PostgreSQL non ne ha. Provisa li rifiuta su ogni motore, in una query e quando salvate una vista:

- `COLUMNS(...)`
- un asterisco con un pattern, come in `* LIKE 'a%'`, o con `ILIKE`, `SIMILAR TO` o `GLOB`
- `ORDER BY *`, `(*)`, `ROW(*)` e `* AS name`

Il messaggio nomina la forma e vi chiede di nominare le colonne. Gli asterischi propri di PostgreSQL funzionano come sempre, tra cui `t.*`, `count(*)` e `ROW(t.*)`.
