# Entitätsauflösung und Stammdaten {: #entity-resolution-and-master-data }

Salesforce nennt ein Unternehmen Acme Corp. Ihr ERP nennt es ACME Holdings. Die Entitätsauflösung entscheidet, dass es ein Unternehmen ist, und gibt beiden Datensätzen einen Schlüssel, sodass eine Abfrage von einem System zum anderen gelangen kann.

Provisa enthält eine regelbasierte Entitätsauflösung mit begrenzten Steward-Steuerungen. Sie ist für sich vollständig: Sie brauchen kein externes System für Stammdatenmanagement (MDM), um Entitäten aufzulösen, sie abzufragen oder Golden Records zu veröffentlichen. Betreiben Sie bereits eines, übersetzen Sie seine Entscheidungen in [eine Tabelle](#the-canonical-mdm-crosswalk-table), und Provisa verwendet sie zuerst.

Sie erstellen eine Entität aus einem Glossarbegriff. Die Seite [Ontologie](ontology.md#entity-settings) ist die Referenz für ihre Einstellungen, und [GLEIF und Wikidata](entities-gleif-wikidata.md) baut eine aus öffentlichen Registern auf.

## Die Tabellen, die Provisa aufbaut {: #the-tables-provisa-builds }

Nehmen Sie eine Entität namens `company`, gespeist aus einer Tabelle `accounts` in der Domäne `crm` und einer Tabelle `vendors` in der Domäne `erp`. Die Domäne `sales` hat ihre Golden Records übernommen.

![Entitätsmodell: Die Tabellen accounts und vendors speisen jeweils die Link-Tabelle ihrer Domäne, beide Link-Tabellen sind über hub_key mit dem Hub company verbunden, die Wertetabelle ist über hub_key mit dem Hub verbunden, und die Link-Tabellen sind über denselben hub_key mit dem Golden Record und der daraus übernommenen View verbunden. Eine optionale kanonische MDM-Crosswalk-Tabelle, gestrichelt gezeichnet, füllt die Link-Tabellen](images/entity-model.svg)

| Tabelle | Name | Was sie enthält |
| --- | --- | --- |
| Quelltabellen | Ihr eigener | Ihre Datensätze. Provisa liest sie und ändert nichts daran. |
| Link-Tabelle, eine pro Domäne | `<domain>_entity_links`, in dieser Domäne | Eine Zeile für jeden Namen, jede Kennung und jeden Schlüssel, über die ein Quelldatensatz abgeglichen wird, mit dem `hub_key` seines Datensatzes |
| Hub, einer pro Entität | Der Name der Entität, in der Domäne Entitäten | Eine Zeile und ein `hub_key` pro realem Ding |
| Wertetabelle, eine pro Entität | `<entity>__values`, in der Domäne Entitäten | Die Namen, Kennungen und Attributwerte, die für jede Hub-Zeile behalten werden, und die Quelltabellen mit einer ihr zugeordneten Zeile |
| Golden Record, einer pro Entität | `<entity>__golden`, in der Domäne Entitäten | Eine Zeile pro Datensatz in Betrieb, mit seinen Quellen und einer Spalte für jede Kennungsart und jedes Attribut. Er ist eine View über den Hub und die Wertetabelle und speichert nichts |
| Übernommene Golden Records | Der Name, den Sie ihnen geben, in der Domäne, die sie übernimmt | Dieselben Zeilen, gespeichert in einer materialisierten View, die der Domäne gehört |
| Kanonische MDM-Crosswalk-Tabelle, nur mit einem externen MDM | Ihre View oder Tabelle, in Ihrer Domäne | Die Entscheidungen des MDM: welche Quelldatensätze dasselbe Ding sind |

Hub und Golden Record sind verschiedene Dinge. Der Hub hat eine Zeile pro realem Ding und sagt, dass es existiert. Der Golden Record sind die Werte, die für dieses Ding gewählt wurden.

Eine Domäne, deren [Beziehungen](ontology.md#relationship-kinds) die Datensätze einer Entität mit denen einer anderen verbinden, erhält außerdem `<domain>_entity_edges`. Jede ihrer Zeilen verbindet zwei Hub-Schlüssel.

Die Link-Tabelle ist der Join zwischen Ihren Datensätzen und allem anderen. Ihr `hub_key` erreicht den Hub, und derselbe Schlüssel erreicht den Golden Record:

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

`source_ref` nennt die Spalte, aus der ein Link gelesen wurde. Die Bedingung auf `match` behält die Links, die einen Datensatz zum Teil der Entität gemacht haben, denn die Tabelle listet auch nahe Treffer, die das nicht getan haben.

Der Join erfolgt über den Wert. Teilen sich zwei Accounts einen Namen, gehören aber zu verschiedenen Datensätzen, liefert ein Join über den Namen für jeden Account beide Datensätze. Hat eine Tabelle eine Kennungsspalte, die die Entität speist, verbinden Sie stattdessen über diese Spalte, wie es Provisas eigene Beziehung von der Tabelle zum Hub tut.

All das sind gewöhnliche gesteuerte Tabellen. Sie folgen Ihren Domänen- und Tabellenrechten, und ein Wert, der aus einer Quelle gelesen wird, die Sie nicht vollständig sehen dürfen, wird Ihnen vorenthalten.

### Beziehungen zum Golden Record {: #relationships-to-the-golden-record }

Provisa verbindet jede Quelltabelle über die Link-Tabelle mit dem Hub und mit dem Golden Record, und verbindet den Hub mit dem Golden Record. Jede Beziehung hat ihre Gegenrichtung. GraphQL, Cypher und SPARQL folgen ihnen wie jeder anderen:

```cypher
MATCH (a:Crm:Accounts)-[:IS_COMPANY_GOLDEN]->(g) RETURN a.name, g.displayName
```

Die SQL-Abfrage, die von der Beziehung einer Quelltabelle zum Hub oder zum Golden Record aus geöffnet wird, nennt ihre Spalten:

- die Spalten der Quellzeile;
- `rung`, `match`, `score` und `seen_at` aus der Link-Tabelle, die sagen, wie die Zeile abgeglichen wurde;
- die Spalten des Golden Record, jeweils mit dem Präfix `golden_`, etwa `golden_email`;
- `first_seen`, `last_seen` und `retired` aus dem Hub.

Die Golden-Spalten sind leer für eine Zeile, deren Datensatz außer Dienst gestellt oder ausgeschlossen ist. Die Spalten des Hub zeigen weiterhin seine Daten und ob er außer Dienst gestellt ist.

Die Spalte `sources` des Golden Record führt die Tabellen auf, die eine dem Datensatz zugeordnete Zeile haben, etwa `accounts, vendors`. Eine Tabelle steht auch dann dort, wenn keiner ihrer Werte gewählt wurde. Ein Dokument, das die Entität nur erwähnt, wird nicht aufgeführt. In `<entity>__golden` sieht jeder Leser nur die Tabellen, von denen er eine verknüpfte Spalte lesen kann. Eine übernommene Sicht speichert die vollständige Liste, daher entscheidet ihr Eigentümer, wer diese Spalte lesen darf.

Eine Rolle sieht eine Beziehung nur, wenn sie beide Enden und die Link-Tabelle lesen kann, und sie liest durch den Golden Record nur die Namen und Werte, die sie im Hub und in der Wertetabelle lesen kann.

## Wie Datensätze abgeglichen werden {: #how-records-match }

Provisa versucht zuerst die stärksten Belege. Ein späterer Schritt kann einen nicht zugeordneten Datensatz zu einer Gruppe hinzufügen, verbindet aber nie zwei Gruppen, die ein früherer Schritt gebildet hat.

1. **Identitätsbeziehungen.** Zwei Zeilen, die durch eine bestätigte [Identitätsbeziehung](ontology.md#relationship-kinds) verbunden sind, sind ein Datensatz. Die Zeilen einer [kanonischen MDM-Crosswalk-Tabelle](#the-canonical-mdm-crosswalk-table) gelten hier ebenfalls.
2. **Kennungen.** Gleiche Werte einer Art, etwa eine LEI oder eine E-Mail-Adresse, stimmen exakt überein.
3. **Namen und Aliasse.** Namen werden verglichen, nachdem Groß- und Kleinschreibung, Satzzeichen, Akzente und Rechtsformzusätze entfernt wurden. „Acme Corp“ und „ACME, Inc.“ werden beide zu `acme`. Ein Alias wird wie der Name abgeglichen, für den er steht.

Manche Belege sind zu schwach, um darauf zusammenzuführen. Setzen Sie einen Schwellenwert für unscharfen Abgleich, werden ähnliche Namen bewertet und aufgelistet; setzen Sie einen Schwellenwert für häufige Namen, wird ein Name, den zu viele Zeilen teilen, ebenfalls aufgelistet. Eine Identitätsbeziehung, die niemand bestätigt hat, erzeugt ebenfalls nur bewertete Kandidaten. Keiner davon wird je zusammengeführt. Stewards sehen ähnliche Namen auf dem Reiter **Alias-Prüfung**, und wer einen übernimmt, macht ihn zu einem Alias.

Verschiedene Kennungen halten Datensätze getrennt. Halten zwei Datensätze einer Domäne verschiedene Werte derselben Kennungsart, bleiben sie getrennt, was immer sie sonst teilen, eine Master-ID eingeschlossen. **Kontextzustand** listet jedes Paar unter **Bezeichnerkonflikte**.

Jeder Link behält in seiner Spalte `rung` den Beleg, der ihn gesetzt hat:

| `rung` | Der Link wurde gesetzt durch |
| --- | --- |
| `locator` | Eine Identitätsbeziehung oder die kanonische MDM-Crosswalk-Tabelle |
| `identifier` | Eine gleiche Kennung |
| `key` | Den maßgeblichen Schlüssel einer [verschlüsselten Entität](ontology.md#resolved-and-keyed-entities) |
| `name` | Einen Namen oder Alias |
| `probabilistic` | Nur eine Bewertung. Der Link ist ein Kandidat, und nichts wurde zusammengeführt |
| `unresolved` | Nichts. Der Datensatz steht allein oder ist in einer geschlossenen Entität nicht zugeordnet |

## Was ein Steward steuert {: #what-a-steward-controls }

Provisas Steuerung von Entitäten ist begrenzt. Sie umfasst die Regeln, die über einen Abgleich entscheiden, und bleibt hinter dem zurück, was man von einem MDM erwartet.

| Ein Steward kann | Wirkung |
| --- | --- |
| Bestätigen, welche Spalten Namen und [Kennungen](ontology.md#identifier-kinds-and-foreign-keys) sind | Nur bestätigte Spalten werden abgeglichen |
| [Identitätsbeziehungen](ontology.md#relationship-kinds) bestätigen | Die Zeilen, die sie verbinden, werden ein Datensatz |
| [Kanonische Quellen](ontology.md#closed-entities-and-canonical-sources) einstufen | Die am höchsten eingestufte Quelle, die mit einem Datensatz verknüpft ist, gibt seinen Namen |
| Eine Entität schließen | Nur kanonische Quellen erzeugen Datensätze. Andere Zeilen verknüpfen sich mit einem oder bleiben nicht zugeordnet |
| [Aliasse](ontology.md#alias-columns) hinzufügen und Namen, die nie übereinstimmen | Die nächste Aktualisierung wendet sie an |
| Einen Link oder einen ganzen Datensatz ausschließen | Er bleibt bei jeder Aktualisierung draußen, bis der Ausschluss aufgehoben wird |

Der Reiter **Abgleich** der Entität listet ihre Ausschlüsse und hebt sie auf. Sie legen einen über die Admin-API an oder indem Sie eine Anfrage freigeben, die ein KI-Client über MCP gestellt hat.

**Upgrade von 0.1.0-alpha.521 oder früher.** Diese Releases haben `hub_key` aus dem eigenen Wert des Datensatzes gebildet. Schlüssel sind jetzt zufällig, sodass eine Entscheidung, die gegen einen alten Schlüssel gespeichert wurde, keinem Datensatz entspricht, und Provisa löscht sie beim ersten Start nach dem Upgrade. Sie verlieren ausgeschlossene Links und Datensätze, ausgeschlossene Beziehungen zwischen Datensätzen und Entscheidungen darüber, wo ein Text einen Datensatz erwähnt. Was Sie ausgeschlossen hatten, kommt bei der nächsten Aktualisierung zurück. Notieren Sie vor dem Upgrade die Ausschlüsse auf dem Reiter **Abgleich** jeder Entität, und legen Sie sie danach erneut an.

Manches, was Sie von einem MDM erwarten könnten, fehlt:

- Abgleiche werden nicht einzeln freigegeben. Die Regeln gelten bei jeder Aktualisierung für jeden Datensatz.
- Niemand schreibt einen Master-Datensatz von Hand. Jeder Golden-Wert wird aus einer Quelle gelesen und durch eine Regel gewählt.
- `hub_key` ist keine Master-ID mit Merge-Historie. Er ist ein Zufallswert, den Provisa für den Datensatz erzeugt und über Aktualisierungen hinweg behält. Ein Datensatz kann dennoch einen anderen Schlüssel erhalten, wenn er mit einem anderen zusammengeführt wird oder einen Wert hinzugewinnt. Verbinden Sie über ihn, aber speichern Sie ihn nicht als dauerhafte ID in einem anderen System. Werden zwei Datensätze zu einem, wird die nicht mehr verwendete Hub-Zeile als `retired` markiert.
- Nichts wird in Ihre Quellsysteme zurückgeschrieben.

Brauchen Sie das, betreiben Sie ein MDM und lassen Sie Provisa es lesen.

## Mit einem externen MDM {: #with-an-external-mdm }

Ein externes MDM einzubinden heißt, seine Crosswalk-Tabellen in Provisas kanonische Crosswalk-Tabelle zu übersetzen. Provisa baut daraus die Link-Tabellen auf, die jeden Quelldatensatz mit seinem Hub-Datensatz verbinden. Das ergibt ein verknüpftes Modell über Ihre Quellen hinweg. Provisa kann beim Schreiben der Übersetzung helfen, aber nicht immer.

Registrieren Sie die Datenbank des MDM wie jede andere als Quelle. Provisa liest sie und schreibt nie in sie.

### Die kanonische MDM-Crosswalk-Tabelle {: #the-canonical-mdm-crosswalk-table }

Die kanonische MDM-Crosswalk-Tabelle hat eine Zeile für jeden Quelldatensatz, den das MDM kennt. Zeilen mit denselben `entity` und `master_id` sind ein Datensatz.

| Spalte | Was sie enthält |
| --- | --- |
| `entity` | Der Name der Entität, etwa `company` |
| `master_id` | Die ID des MDM für das reale Ding |
| `source` | Die ID der Quelle, in der der Datensatz liegt, oder `__derived__` für einen Datensatz einer View |
| `table` | Der Name der Tabelle, wie Sie ihn in SQL schreiben |
| `columns` | Die Spalten, die die Zeile identifizieren, als JSON-Array von Namen |
| `keys` | Ihre Werte in derselben Reihenfolge, als JSON-Array |

Meist schreiben Sie sie als View über den eigenen Crosswalk des MDM. Öffnen Sie auf der Seite **Tabellen** die View, bearbeiten Sie sie, und schalten Sie **MDM-Zuordnung** in ihrem Abschnitt **API** ein. Setzen Sie in `config.yaml` auf der View `mdm_mapping: true`. Provisa prüft die Spalten beim Speichern und nennt jede, die fehlt.

Sie können mehr als eine Tabelle markieren, zum Beispiel eine pro MDM. An der Entität wird nichts deklariert: Jede markierte Tabelle wird für jede Entität gelesen, die ihre Zeilen nennen.

`columns` kann beliebige Spalten nennen, die eine Zeile identifizieren, nicht nur den Schlüssel der Tabelle. Jeder Schlüssel wird als Typ seiner Spalte verglichen, sodass `1007` und `"1007"` dieselbe Zeile einer Integer-Spalte finden. Ein Schlüssel, der `null` ist, stimmt mit nichts überein.

Schreiben Sie Textschlüssel mit den Zeichen selbst. Innerhalb einer Zeichenkette werden nur `\"`, `\\` und `\/` als Escapes gelesen, und eine Zeile, die `\n` oder `\u00e9` verwendet, wird nicht angewendet.

### Die Erkennung die View schreiben lassen {: #let-discovery-write-the-view }

Erstellen Sie zuerst die Entität mit zwei oder mehr Tabellen, die sie speisen, und registrieren Sie die Crosswalk-Tabelle des MDM. Öffnen Sie dann **Beziehungen**, drücken Sie **Erkennen**, und führen Sie die Erkennung über die Domänen aus, die sie enthalten.

Über den Vorschlägen des Laufs nennt Provisa jede Tabelle, die wie die Crosswalk-Tabelle eines externen MDM aussieht. Es richtet sich nach den Schlüsseln in der Tabelle, nicht nach ihrem Namen. Drei Dinge müssen gelten:

- ihre Schlüssel gehören zu mindestens zwei Tabellen, die die Entität speisen
- jeder Schlüssel kommt etwa einmal vor
- die Datensätze, die sie paart, stimmen in einem Namen oder einer Kennung überein

Eine Liste von Bestellungen oder von Unternehmen und ihren Muttergesellschaften besteht das nicht. Ebenso wenig eine Tabelle, deren Schlüssel gehasht oder zufällig sind, denn sie entsprechen keinem Datensatz.

Drücken Sie **View prüfen**, um Folgendes zu sehen:

- wie sich die Schlüssel jedes Systems lesen, mit einem Beispiel. Provisa behandelt führende Nullen, einen festen Text davor, mehrere Schlüsselspalten in einem Text und den Namen des Systems im Schlüssel
- das SQL, das Sie bearbeiten können
- wie viele Zeilen ihren Datensatz finden, und Beispiele derer, die es nicht tun
- die Systeme im MDM, die keiner Tabelle der Entität zugeordnet sind

Passen die Schlüssel eines Systems gleich gut zu zwei Tabellen, zeigt Provisa beide, und Sie wählen. Bearbeiten Sie das SQL, drücken Sie **Neu zählen**, bevor Sie die View erstellen. **View erstellen** speichert sie in der Domäne der MDM-Tabelle mit eingeschalteter **MDM-Zuordnung**. Der nächste Aufbau der Entität liest sie.

### Zeilen, die nicht angewendet werden {: #rows-that-are-not-applied }

Provisa rät nie. **Kontextzustand** listet jede Zeile, die es nicht anwenden konnte, unter **Nicht angewendete MDM-Crosswalk-Zeilen**, mit einem dieser Gründe:

| Grund | Was zu korrigieren ist |
| --- | --- |
| Nennt keine Entität in Betrieb | `entity` ist leer oder nennt keine Entität in Betrieb, zum Beispiel weil sie falsch geschrieben ist |
| Keine Master-ID | `master_id` ist leer |
| Keine solche Tabelle speist die Entität | Keine Tabelle dieses Namens in dieser Quelle speist die Entität |
| Keine solchen Spalten in der Tabelle | `columns` ist kein Array der Spaltennamen der Tabelle |
| Ihre Schlüssel können nicht gelesen werden | `keys` ist kein Array mit einem Wert für jede Spalte |
| Keine Zeile hat diese Schlüssel | Die Tabelle enthält keinen solchen Datensatz |
| Mehrere Zeilen haben diese Schlüssel | Die Spalten identifizieren keine einzelne Zeile |
| MDMs sind sich über diesen Datensatz uneinig | Zwei markierte Tabellen kennen beide zwei Datensätze, und nur eine sagt, dass sie dieselben sind. Keine wird auf diese Datensätze angewendet |

Eine Zeile gehört zu der Entität, die sie nennt. Ist `entity` leer oder falsch geschrieben, gehört die Zeile zu keiner und wird nicht angewendet. Sie wird einmal aufgeführt, unter der Entität, die sie nennt, oder unter **Keine Entität**, wenn `entity` leer ist. Eine Zeile wird erst nach der Aktualisierung einer Entität aufgeführt, ohne Entität in Betrieb wird also nichts aufgeführt.

### Ein durchgearbeitetes Beispiel {: #a-worked-example }

Salesforce enthält Account 1007, Acme Corp. NetSuite enthält den US-Lieferanten 88, ACME Holdings. Sie sind die Quellen `crm` und `erp`. Ihre Namen werden zu `acme` und `acme holdings` normalisiert, sodass keine Regel sie verbindet. Beide Systeme enthalten außerdem Globex, das über den Namen übereinstimmt.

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

Das MDM weiß es besser. Sein eigener Crosswalk, `mdm.customer_xref`, gibt den beiden Acme-Datensätzen eine Master-ID. Er schreibt die beiden Schlüsselspalten eines Lieferanten als einen Text mit `|` dazwischen:

| master_id | system | record_key |
| --- | --- | --- |
| M-1 | salesforce | 1007 |
| M-1 | netsuite | US\|88 |

#### Ein kodierter Schlüssel {: #an-encoded-key }

Diese View teilt den Text und benennt die Spalten:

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

Sie ergibt die kanonische MDM-Crosswalk-Tabelle:

| entity | master_id | source | table | columns | keys |
| --- | --- | --- | --- | --- | --- |
| company | M-1 | crm | accounts | ["id"] | [1007] |
| company | M-1 | erp | vendors | ["country","vendor_no"] | ["US",88] |

#### Ein gehashter Schlüssel {: #a-hashed-key }

Manche MDMs speichern einen Hash des Schlüssels, hier in `mdm.customer_xref_hashed`:

| master_id | system | record_hash |
| --- | --- | --- |
| M-1 | netsuite | c507080a1d6b28c7ce037b30381ca208 |

Ein Hash lässt sich nicht in den Schlüssel zurückverwandeln. Wissen Sie, wie das MDM ihn bildet, bilden Sie denselben Hash aus Ihren eigenen Zeilen und gleichen Sie darüber ab. Fügen Sie zuerst eine View `vendor_hashes` in der Domäne `erp` hinzu:

```sql
SELECT v.country, v.vendor_no,
       md5(v.country || '|' || v.vendor_no) AS record_hash
FROM "erp"."vendors" AS v
```

Registrieren Sie dann eine Beziehung von `customer_xref_hashed.record_hash` zu `vendor_hashes.record_hash`, denn Provisa verbindet Tabellen nur entlang [registrierter Beziehungen](admin.md#relationship-editor). Die View, die Sie markieren, liest jeden Schlüssel aus `vendor_hashes`:

```sql
SELECT 'company' AS entity, x.master_id,
       'erp' AS source, 'vendors' AS "table",
       '["country","vendor_no"]' AS "columns",
       '["' || v.country || '",' || v.vendor_no || ']' AS "keys"
FROM "mdm"."customer_xref_hashed" AS x
JOIN "erp"."vendor_hashes" AS v ON v.record_hash = x.record_hash
WHERE x.system = 'netsuite'
```

Wissen Sie nicht, wie der Hash gebildet wird, muss das MDM die Schlüssel liefern. Das ist ein Fall, in dem Provisa beim Schreiben der Übersetzung nicht helfen kann.

#### Was sich ändert {: #what-changes }

Diese Abfrage listet jeden Quelldatensatz mit seinem Schlüssel, hier auf acht Zeichen gekürzt. Hub-Schlüssel sind zufällig, daher sind die unten gezeigten Beispiele, und Ihre werden abweichen:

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

Bevor die View markiert ist, haben die beiden Acme-Datensätze je eine Hub-Zeile:

| source_ref | name | rung | hub_key | display_name |
| --- | --- | --- | --- | --- |
| accounts.name | Acme Corp | unresolved | 0a5fee2c | Acme Corp |
| accounts.name | Globex | name | ec010da3 | Globex |
| vendors.name | ACME Holdings | unresolved | 4de7ab9c | ACME Holdings |
| vendors.name | Globex Inc. | name | ec010da3 | Globex |

Danach teilen sie sich eine:

| source_ref | name | rung | hub_key | display_name |
| --- | --- | --- | --- | --- |
| accounts.name | Acme Corp | locator | 0a5fee2c | Acme Corp |
| accounts.name | Globex | name | ec010da3 | Globex |
| vendors.name | ACME Holdings | locator | 0a5fee2c | Acme Corp |
| vendors.name | Globex Inc. | name | ec010da3 | Globex |

Aus zwei Hub-Zeilen wurde eine. Die Zeile für `acme holdings` ist weiterhin im Hub, als `retired` markiert, und die Golden-Record-View lässt sie weg. Salesforce ist die kanonische Quelle, daher heißt der Datensatz Acme Corp.

Was sich nicht geändert hat, ist ebenso wichtig:

- `accounts` und `vendors` enthalten, was sie vorher enthielten.
- Das Modell hat dieselben Arten von Tabellen. Die Domäne `mdm` erhält eine Link-Tabelle wie jede Domäne, die eine Entität speist, und sie bleibt leer, weil eine Crosswalk-Zeile ein Beleg über andere Datensätze ist.
- `M-1` ist nicht der `hub_key`. Er sagt nur, welche Datensätze zusammengehören.
- Globex steht nicht im Crosswalk und stimmt weiterhin über den Namen überein.

### Die Namen des MDM verwenden {: #use-the-mdms-names }

Die Master-Tabelle des MDM enthält die Namen, die seine Stewards gewählt haben. Um sie auf Ihre Golden Records zu bringen, machen Sie die Master-Tabelle ebenfalls zu einer Quelle der Entität:

1. Verankern Sie ihre Namensspalte in der Entität, und stufen Sie sie als erste unter den [kanonischen Quellen](ontology.md#closed-entities-and-canonical-sources) ein.
2. Fügen Sie der kanonischen MDM-Crosswalk-Tabelle eine Zeile für jeden Master-Datensatz hinzu, mit dem MDM als `source`, der Master-Tabelle als `table` und der Master-ID sowohl als `master_id` als auch als Schlüssel.

Der Master-Datensatz ist dann an denselben Hub-Datensatz gebunden wie die Datensätze, für die er steht, und gibt ihnen seinen Namen. Seine [Alias-Spalten](ontology.md#alias-columns) funktionieren wie bei jeder anderen Quelle.

## Einen Datensatz finden und prüfen {: #find-and-check-a-record }

Öffnen Sie **Kontext**, dann **Entitäten**, und wählen Sie eine Entität. Ihr Panel öffnet sich auf **Datensätze**, das die Datensätze der Entität und die Quellzeilen dahinter zählt. Ein Steward sieht außerdem, wie viele Aliasse auf Prüfung warten. **Datensatz suchen** sucht nach Name, Alias oder Kennung.

Die Datensatzansicht liest sich von oben:

- **Golden Record** zeigt jeden behaltenen Wert, die Spalte, aus der er stammt, und die Regel, die ihn behalten hat.
- **Quelldatensätze** zeigt jede ihm zugeordnete Zeile, mit ihrem System, ihrer Tabelle und ihrem Schlüssel und dem Beleg, der sie zugeordnet hat. Eine Zuordnung durch die kanonische MDM-Crosswalk-Tabelle zeigt die Master-ID und die Schlüssel.
- **Lineage** zeichnet den Pfad von diesen Zeilen durch den Hub zu jeder Golden-Record-View.
- **Verbundene Datensätze** zeichnet die Datensätze anderer Entitäten, mit denen er verbunden ist.

Sie sehen nur die Zeilen und Spalten, die Ihre Rolle lesen darf. Jeder Datensatz hat seine eigene Adresse, sodass Sie jemandem einen Link darauf schicken können.

### Golden Records übernehmen {: #adopt-golden-records }

Der Hub gehört zur Domäne Entitäten. Um über seine Datensätze zu berichten, übernimmt eine Domäne sie mit **Als Golden Records übernehmen**, und Provisa baut eine materialisierte View auf, die der Domäne gehört. Es verbindet die View außerdem in beiden Richtungen mit den Quelltabellen und dem Hub der Entität, und die Seite der Entität nennt diese Beziehungen. Sie verschwinden, wenn die View entfernt wird oder nicht mehr materialisiert ist. Die Spalten der View und die Rechte, die Sie brauchen, stehen unter [Golden Records](ontology.md#golden-records).

### Die Entitätskarte {: #the-entity-map }

**ERD anzeigen** auf der Seite Entitäten zeichnet Ihre Entitäten und die Beziehungen, die sie verbinden. Jede Entität ist ein Kasten für die Tabellen, die sie speisen, und die Schaltfläche am Kasten klappt ihn zu ihnen aus. Eine Tabelle, die nur auf eine Entität verweist, etwa eine Bestellung mit dem Schlüssel eines Kunden, bleibt außerhalb des Kastens, nur mit Umriss gezeichnet und durch eine gestrichelte Linie verbunden. Wählen Sie eine Entität, um ihre Datensätze und Quellen neben dem Diagramm zu öffnen. Siehe [Entitätskarte](ontology.md#entity-map).

### Entitätswerkzeuge für KI-Clients {: #entity-tools-for-ai-clients }

KI-Clients erreichen Entitäten über den [MCP-Server](integrations.md#mcp-ai-agents), unter der eigenen Rolle des Aufrufers.

| Werkzeug | Was es tut |
| --- | --- |
| `list_entities` | Listet die Entitäten mit ihren Quellen und Regeln |
| `describe_entity` | Gibt die Definition, Quellen, Aliasse und Ausschlüsse einer Entität |
| `resolve_entity` | Findet die Hub-Schlüssel, zu denen ein Name oder eine Kennung aufgelöst wird, mit Bewertungen und Begründungen |
| `entity_references` | Listet jeden Quellwert und jede Texterwähnung hinter einem Hub-Schlüssel |
| `entity_neighbors` | Geht zu verbundenen Datensätzen, mit einer Konfidenz für jeden |
| `request_entity_exclusion` | Bittet die Stewards der Entität, einen Link oder einen Datensatz auszuschließen |
| `request_entity_grounding` | Bittet die Stewards einer Spalte, sie zu einer Quelle der Entität zu machen |

Ein KI-Client kann eine Entität nicht ändern. Die letzten beiden Werkzeuge stellen Anfragen, und ein Steward entscheidet darüber.
