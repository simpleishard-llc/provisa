# Sicherheitsmodell {: #security-model }

Jede Abfrage durchläuft dieselbe Governance, gleich in welcher Sprache sie geschrieben ist (GraphQL, SQL, Cypher) und auf welchem Weg sie ankommt (REST, gRPC, Arrow Flight, JDBC, WebSocket). Es gibt keinen Weg daran vorbei.

Die Prüfungen laufen der Reihe nach. Eine Anfrage muss jede bestehen, bevor die nächste angesehen wird.

Das [Zugriffsmodell](access-model.md) beschreibt, wie Geltungsbereich, Capabilities, Leseeinschränkungen und Schreibeinschränkungen zu den Rechten einer Rolle zusammenwirken.

## Sieben Dimensionen {: #seven-dimensions }

Sieben Dimensionen steuern den Zugriff auf Daten und Verarbeitungsfunktionen.

| Dimension | Frage, die sie beantwortet | Wo sie gesetzt wird |
|-----------|---------------------|-----------------|
| Capabilities | Welche Funktionen darf eine Rolle nutzen? | [Rechtemodell](#rights-model) |
| Domänen | Welche Tabellen und Katalogeinträge erreicht eine Rolle? | [Schicht 2: Domänenzugriff](#layer-2-domain-access) |
| Spaltenbeschränkungen und Schreibeinschränkungen | Welche Spalten darf eine Rolle lesen oder schreiben? | [Spaltenberechtigungsmodell](#column-permission-model) |
| Spalten-Geltungsbereiche | Wie weit reicht eine Spalte über benannte Rollen hinaus? | [Spaltenberechtigungsmodell](#column-permission-model) |
| Masken | Welchen Wert zeigt eine Spalte, die eine Rolle liest, dieser Rolle? | [Maskierung auf Spaltenebene](#column-level-masking) |
| Zeilenregeln | Welche Zeilen einer erreichbaren Tabelle sieht eine Rolle? | [Sicherheit auf Zeilenebene (RLS)](#row-level-security-rls) |
| Regionen | Wo dürfen Daten gespeichert und verarbeitet werden? | [Datenresidenz](#data-residency) |

Wer diese Rechte hält, ergibt sich daraus, wie Rollen gehalten werden: direkt zugewiesen, aus Benutzerattributen abgeleitet oder zur Anfragezeit als Meta-Rolle zusammengesetzt. Siehe [Rollen: gewährt, abgeleitet und Meta](#roles-granted-derived-and-meta).

Fakes sind der Schutz einer Umgebung (eine Testumgebung liefert sensible Spalten für jede Rolle als Fakes) und keine Dimension des Zugriffs.

### Identität ist die Grenze {: #identity-is-the-boundary }

Provisa autorisiert nie eine Person. Ihr Identity Provider belegt, wer jemand ist. Danach trägt eine Anfrage nur ihre Rollen und Attributwerte sowie die Region, über die sie kam. Jede Spaltenbeschränkung, Schreibeinschränkung, Maske, Zeilenregel und Residenzentscheidung wird allein gegen diese geschrieben, sodass eine Regel weiter funktioniert, wenn Personen die Stelle wechseln.

Deshalb nennt auch keine Leseeinschränkung eine einzelne Person. Eine Regel pro Person muss jedes Mal überprüft werden, wenn sich die Stelle dieser Person ändert, und die Zahl der Regeln wächst mit der Mitarbeiterzahl statt mit der Zahl der Stellen. Rechte, die gegen Rollen und Attribute geschrieben sind, wachsen mit der Struktur der Organisation. Einer Person gewähren Sie eine Rolle oder eine Berechtigung, die innerhalb der Obergrenze der Rolle auswählt. Siehe [Leseeinschränkungen und Freigaben](access-model.md#read-constraints-and-grants).

Rollen stammen aus den Claims des Identity Providers. Trägt der Provider sie nicht, stammen sie aus dem eigenen Zuweisungs-Store von Provisa (`assignments_source`, siehe [Authentifizierung](#authentication)). Attributwerte stammen vom Provider, und die eigene Aufzeichnung einer Organisation über ein Mitglied kann einen überschreiben.

Für kleine Teams und die Entwicklung enthält Provisa einen minimalen Identity Provider. Der Provider `basic` führt lokale Konten, die Sie unter Admin › Sicherheit › Lokale Benutzer verwalten. Er ersetzt einen Identity Provider und ändert nichts an der Autorisierung, sodass ein Team mit lokalen Konten beginnen und später zum Provider seiner Organisation wechseln kann, ohne eine Regel zu ändern.

### Hierarchien und Vererbung {: #hierarchies-and-inheritance }

Capabilities und Domänen bilden beide Hierarchien mit eigenen Regeln.

Eine Rolle hält die Vereinigung ihrer eigenen Capabilities, Spaltenbeschränkungen, Schreibeinschränkungen und Residenz sowie die jedes Vorfahren. Zeilenregeln verbinden sich anders. Die eigene Regel einer Rolle gilt, und hat sie keine, werden die Regeln ihrer Vorfahren mit OR verknüpft. Ein übergeordneter Elternteil hebt nie eine Zeilenregel auf. Rate-Limits und ähnliche Eigenschaften stammen von der Rolle selbst oder vom ersten Vorfahren, der eine setzt, gesucht per Tiefensuche. Der Domänenzugriff wird nicht über Rollen weitergegeben; jede Rolle benennt ihren eigenen Zugriff. Nichts im Modell subtrahiert. Siehe [Rollenvererbung](#role-inheritance).

Wird einer Rolle eine übergeordnete Domäne gewährt, erweitert das ihren Zugriff auf jede Domäne darunter, in beliebiger Tiefe, auch auf später hinzugefügte Domänen. Der Zugriff fließt nach unten und nie nach oben. Der Zeilenfilter einer übergeordneten Domäne wird per AND in die Tabellen jeder untergeordneten Domäne aufgenommen. Spalten mit `own-domain` sind eine Ausnahme: Nur Rollen, denen die untergeordnete Domäne direkt gewährt wurde, bekommen sie geliefert, auch wenn die Spaltenbeschränkung eine Rolle nennt, die diese Domäne über eine übergeordnete erreicht. Siehe [Domänenhierarchie](access-model.md#domain-hierarchy).


## Schichtenmodell {: #layered-model }

### Schicht 0: Introspektionsfilterung {: #layer-0-introspection-filtering }

Einer Rolle werden nur die Tabellen gezeigt, die ihr `domain_access` erreicht, und die Spalten, die ihre `visible_to`-Regeln zulassen. Alles andere existiert für diese Rolle nicht. Es lässt sich weder abfragen noch autovervollständigen noch erraten. Das GraphQL-Schema, der SQL-Katalog und der Schema-Browser des Abfrage-Editors zeigen alle dieselbe eingeschränkte Sicht.

Siehe [Schema-Sichtbarkeit](#schema-visibility).

### Schicht 1: Öffentlicher Zugriff {: #layer-1-public-access }

Eine Spalte, die mit dem Scope `public` veröffentlicht ist, wird jeder Rolle der Organisation ausgeliefert, auch einer, deren `domain_access` die Domäne der Tabelle nicht erreicht. Diese Rolle sieht die Tabelle mit ihren öffentlichen Spalten und sonst nichts. Eine Spalte mit dem Scope `listed` zeigt in jedem Rollenkatalog den Namen ihrer Tabelle und ihren eigenen Namen und liefert nichts aus. Nichts ist gelistet oder öffentlich, bis die Person, die die Tabelle registriert hat, es so festlegt. Siehe [Öffentliche Spalten](#public-columns).

### Schicht 2: Domänenzugriff {: #layer-2-domain-access }

Jede Rolle hat eine `domain_access`-Liste von Domänen-IDs, und eine Abfrage, die eine Tabelle in einer anderen Domäne berührt, wird abgelehnt, bevor sie läuft. Das ist die grobe Eigentumsgrenze. Eine HR-Rolle erreicht keine Finanztabellen, wie auch immer das SQL geschrieben ist.

Siehe [Rechtemodell](#rights-model).

### Schicht 3: Zeilenbasierte Sicherheit {: #layer-3-row-level-security }

Sobald der Domänenzugriff geklärt ist, wird der Zeilenfilter der Rolle für jede Tabelle als `WHERE`-Prädikat zu jedem `SELECT` hinzugefügt und gegen die Rohdaten ausgewertet. Ein regionaler Manager, der `SELECT *` auf die gemeinsame Bestelltabelle ausführt, bekommt trotzdem nur die Zeilen seiner Region zurück.

Siehe [Zeilenbasierte Sicherheit (RLS)](#row-level-security-rls).

### Schicht 4: Spaltensichtbarkeit und Maskierung {: #layer-4-column-visibility-and-masking }

Eine Spalte, deren `visible_to`-Liste Ihre Rolle nicht enthält, fällt aus der Ausgabe. Bei einer maskierten Spalte werden die Werte ersetzt, bevor sie den Server verlassen, durch einen regulären Ausdruck, eine Konstante oder eine Kürzung. Das gilt in jeder Abfragesprache und jedem Ausgabeformat.

Siehe [Spaltenberechtigungsmodell](#column-permission-model) und [Spaltenmaskierung](#column-level-masking).

### Schicht 5: Prädikatschutz {: #layer-5-predicate-guard }

Auf eine maskierte Spalte können Sie nicht filtern. `WHERE` und `HAVING` lehnen sie schon beim Parsen der Abfrage ab. Sonst könnte ein Aufrufer den echten Wert per Binärsuche zurückgewinnen, Filter für Filter, obwohl jedes Ergebnis, das er sah, maskiert war.

### Beziehungs-Governance (V002) {: #relationship-governance-v002 }

Ein SQL-Join muss einer registrierten und genehmigten Beziehung folgen, jeder andere Join wird abgelehnt. Jede Beziehung trägt einen Grund und eine Beschreibung, die Menschen und KI sagen, warum es den Pfad gibt. Verstehen Sie das als Governance-Richtlinie, nicht als Sicherheitsgrenze. Die Schichten 2 bis 5 gelten, wie auch immer die Joins aussehen, sodass ein Umgehen der Prüfung nichts preisgibt, was die Rolle nicht auch mit zwei getrennten Abfragen lesen könnte. Umgehungsversuche werden protokolliert.

Es gibt zwei Wege an V002 vorbei. Der erste ist eine Fähigkeit: Eine Rolle mit `ignore_relationships` kann Relationen verknüpfen, die der Katalog nicht abdeckt. Von den mitgelieferten Rollen hat nur `modeler` sie, weil ihre Aufgabe ist, das Modell erst herauszuarbeiten; `analyst` hat sie nicht.

Der zweite braucht zwei Dinge gleichzeitig:

1. **Rollen-Flag**: `relationship_guard: false` in der Rollendefinition (Standard ist `true`).
2. **Opt-out pro Abfrage**: der Kommentar `--relationship-guard=false` im SQL oder `// relationship-guard=false` im Cypher.

Jedes für sich bewirkt nichts.

**Der Hochsicherheitsmodus fixiert die Prüfung.** Unter `security.mode: high` funktioniert keiner der beiden Wege. `ignore_relationships` und `relationship_guard: false` werden beide ignoriert, und jeder Join muss im genehmigten Katalog stehen. Die Redundanz ist gewollt, sodass eine Produktionsrolle, der die Fähigkeit versehentlich erteilt wurde, trotzdem nicht aus dem Modell ausbrechen kann.

**GraphQL** überspringt V002. Seine Beziehungen kommen aus dem Modell und sind damit bereits genehmigt.

**SQL und Cypher** wenden V002 standardmäßig an, mit dem oben beschriebenen Opt-out aus zwei Bedingungen.

**pgwire** wendet dieselbe Prüfung an wie SQL. Der Kommentar `--relationship-guard=false` wird entfernt, bevor die Abfrage die Datenbank erreicht.

---

Die Schichten stapeln sich. Eine Rolle mit Domänenzugriff, Zeilenfiltern und maskierten Spalten hat alle gleichzeitig in Kraft. Eine neue Quelle, Spalte oder Beziehung bedeutet nicht, jede Regel anzufassen, denn jede Schicht wird für sich konfiguriert und gilt für jede Abfrage, die erreicht, was sie regelt.

---

## Rechtemodell {: #rights-model }

Eine Rolle hält Capabilities, und eine Capability öffnet eine Funktion: Abfragen, Quellen registrieren, das Glossar bearbeiten, Data-Quality-Prüfungen verwalten. Was die Funktion dann liest oder ändert, begrenzen die Leseeinschränkungen und Schreibeinschränkungen der Rolle. Keine Capability reicht darüber hinaus, und keine Rolle ist ein Superuser. Die Governance der Beziehungen zu umgehen ist ebenfalls eine Capability, gehalten von der Standardrolle Modeler, und der Hochsicherheitsmodus ignoriert sie.

Provisa liefert Standardrollen mit, vom Viewer bis zum Org-Admin, und Sie bauen eigene Rollen als deren Kinder. Jede Standardrolle erfüllt eine Aufgabe. Der Developer erstellt das Modell und schreibt keine Daten; der Data Writer schreibt Daten; der Member Admin verwaltet Mitglieder und ihre Rollen. Das [Zugriffsmodell](access-model.md#capabilities) listet jede Standardrolle auf und was sie hinzufügt.

Sie können mehrere Rollen halten und handeln standardmäßig mit ihrer Vereinigung. Was Sie in einer Umgebung dürfen, ergibt sich nur aus den Rollen, die Ihnen dort zugewiesen sind, sodass die Produktion eingeschränkt wird, indem Sie darin engere Rollen zuweisen. [Umgebungen](environments.md#authorization) zeigt, wie.

### Rollenvererbung {: #role-inheritance }

Rechte und Rollenlisten werden unterschiedlich vererbt.

| | Die Kindrolle erhält |
|---|---|
| **Rechte** (Capabilities, Domänen, Regionen) | Was dem Kind gegeben wird, eingeschränkt auf das, was seine übergeordneten Rollen halten |
| **Rollenlisten** (Spaltenbeschränkungen und die Rollen, die eine Metrik, Funktion oder ein Webhook nennt) | Jede Liste, die eine übergeordnete Rolle nennt, lässt auch das Kind zu, neben den Listen, die das Kind nennen |

Eine Rolle benennt ihre Eltern auf der Seite Sicherheit unter „Erbt von“. Eine übergeordnete Rolle, die `query` und `export` hält, kann einer Kindrolle nur `query` geben. Dieses Kind hält `query`. Das Speichern von `export` an der Kindrolle wird abgelehnt und nennt dieses Recht, weil keine übergeordnete Rolle `export` hält. Eine Rolle ohne Eltern hält genau das, was Sie ihr geben.

Einer Kindrolle können Sie den Zugriff auf eine Domäne nur geben, wenn Sie diese Domäne selbst halten.

Zeilenfilter folgen derselben Logik. Das Zeilenprädikat einer Kindrolle ist die eigene Regel des Kindes UND das OR der Regeln jedes Elternteils. Eine übergeordnete Rolle ohne Zeilenregel lässt jede Zeile zu, sodass ein freizügiger Elternteil diese Einschränkung für die Kindrolle aufhebt.

Eigenschaften (Rate-Limit, Zeilenlimit, Sitzungsvariablen) stammen zuerst von der Rolle selbst. Setzt eine Rolle keine, liefert sie der erste Vorfahre, der eine deklariert. Die Eltern werden per Tiefensuche in der Reihenfolge durchsucht, in der sie deklariert sind.

Nichts im Modell subtrahiert. Eine Rolle, der eine geerbte Capability fehlen soll, braucht engere Eltern. Das [Zugriffsmodell](access-model.md#no-deny) behandelt jede andere Verwendung eines Deny.

## Rollen: gewährt, abgeleitet und meta {: #roles-granted-derived-and-meta }

Drei Arten von Rollen wirken im Zugriffsmodell von Provisa zusammen. Die Seite Rollen listet die ersten beiden gemeinsam auf; eine Meta-Rolle wird nie gelistet.

### Gewährte Rollen {: #granted-roles }

Eine gewährte Rolle wird einem Benutzer direkt zugewiesen. Sie hält Capabilities, Domänenzugriff und Zeilenfilter. Hat eine Kindrolle übergeordnete Rollen, hält das Kind, was ihm gegeben wird, eingeschränkt auf das, was die übergeordneten Rollen halten. Eine übergeordnete Rolle, die ein Recht hält, gibt dieses Recht nicht automatisch an eine Kindrolle weiter. Dem Kind muss das Recht ausdrücklich gegeben werden, und dem Kind dürfen nur Rechte gegeben werden, die mindestens ein Elternteil hält. Rollenlisten funktionieren anders. Eine Spaltenbeschränkung, Metrik, Funktion oder ein Webhook, die eine übergeordnete Rolle nennen, lassen auch jede Kindrolle zu. Dafür ist keine ausdrückliche Handlung nötig. Eine Rolle ohne Capabilities kann mit Daten nichts tun. Sie kann einen Namen oder Sitzungswerte tragen, von einem Befehl benannt werden oder als Elternteil dienen, den nur Rollenlisten nennen.

Wie Maskeneinträge über die Rollenkette aufgelöst werden, steht unter [Maskierung auf Spaltenebene](#column-level-masking).

### Ablaufende und ungenutzte Zuweisungen {: #expiring-and-unused-grants }

Eine Zuweisung, die Provisa hält, kann enden. Eine Zuweisung mit Ablaufzeitpunkt wird ab diesem Zeitpunkt bei keiner Anfrage mehr gehalten. Eine Rolle kann `inactivity_days` angeben: Eine Zuweisung dieser Rolle, von der länger als so viele Tage keine Anfrage abhing, gezählt ab dem späteren Zeitpunkt aus letzter Nutzung und Erstellung, wird entfernt. Rollen aus den Claims oder Rollenzuordnungen eines Identitätsanbieters befristet der Anbieter; legen Sie ihren Ablauf dort fest. Abgeleitete Rollen und Meta-Rollen laufen nie ab.

Eine Anfrage hing von einer Rolle ab, wenn diese Rolle sie allein bedient hat oder, wenn die Anfrage als mehrere Rollen handelt, wenn eine Spaltenbeschränkung einer Tabelle, die die Anweisung gelesen hat, die Rolle nennt. Das Handeln als „Alle“ zählt nicht jede gehaltene Rolle als genutzt. Die letzte Nutzung einer Zuweisung wird höchstens einmal pro Tag erfasst.

Alle 15 Minuten löscht der Durchlauf jeder Organisation die abgelaufenen und ungenutzten Zuweisungen und verzeichnet jede im Verwaltungsprotokoll als `role.expired` oder `role.removed_inactive`. Wo ausgehende E-Mail eingerichtet ist, auch in einer Bereitstellung mit nur einer Organisation, erhalten der Inhaber und die Administratoren der Organisation `auth.role_grant_notice_days` Tage (Standard 7) vor dem Ende einer Zuweisung eine E-Mail, und die Administratoren erhalten eine, wenn eine entfernt wird; ist keine E-Mail eingerichtet, ist der Protokolleintrag der Nachweis. Diese Hinweise werden unabhängig von der E-Mail-Einstellung eines Benutzers versendet.

### Freigaben per E-Mail-Adresse {: #grants-by-email-address }

Eine Rollenzuweisung kann eine Person über ihre E-Mail-Adresse statt über ihre Benutzer-ID benennen. Jede Anmeldung hält fest, ob der Identity Provider die E-Mail-Adresse der Person verifiziert hat. Eine Freigabe per E-Mail haftet nur an einem Konto, dessen Adresse der Identity Provider bei der Anmeldung verifiziert hat. Eine Adresse, die ein Kontoinhaber bei einem lokalen Konto selbst eingetippt hat, oder eine, die der Provider nie verifiziert hat, trifft auf niemanden zu. Die Freigabe wartet als ausstehende Freigabe, bis sich eine Person mit dieser verifizierten Adresse anmeldet, und haftet dann an ihr.

Die Freigabe geht an die Person, für die der Identity Provider bürgt. Wer einen Benutzernamen kontrolliert, kontrolliert nicht automatisch die Freigaben, die an die E-Mail dieses Namens adressiert sind.


### Abgeleitete Rollen {: #derived-roles }

Eine abgeleitete Rolle stammt aus den Attributen eines Benutzers. Die Org deklariert, welche Attribute zu Rollen werden (`derived_roles`), jedes mit einer Beschreibung. Für jedes deklarierte Attribut `a`, dessen Wert `v` die Attribute des Benutzers liefern, hält der Benutzer die Elternrolle `a` und ihre Wertrolle `a__v`: `region = eu` ergibt `region` und `region__eu`. Kein Wert bedeutet keine der beiden Rollen.

Die eigene Aufzeichnung der Org über ein Mitglied hat Vorrang vor dem, was der Identity Provider liefert. Nennen beide dasselbe Attribut, wird der Wert der Org verwendet, und der des Providers wird als überschrieben markiert.

Abgeleitete Rollen tragen keine Rechte und werden nie von Hand zugewiesen. Eine Spaltenbeschränkung, eine Maske oder eine Zeilenregel nennt sie genau so, wie sie eine gewährte Rolle nennt; eine Anfrage nennt sie in `X-Provisa-Role` und handelt als sie.

Auf der Seite Rollen ist jedes deklarierte Attribut eine Elternrolle mit der Markierung *abgeleitet*, mit ihren darunter aufgelisteten Wertrollen, sobald ihre Werte auftreten. **Rolle hinzufügen → Aus Attribut abgeleitet** deklariert eine. Ihr Panel zeigt das Attribut, seine Beschreibung, die bisher gesehenen Werte und jede Maske, Zeilenregel und Spaltenbeschränkung, die es oder eine seiner Wertrollen nennt. Es hat keine Steuerelemente zum Gewähren. Die Beschreibung einer Wertrolle wird erzeugt: „Gehalten, wenn region des Benutzers eu ist“.

Deklarieren Sie sie in der Konfiguration als Liste:

```yaml
derived_roles:
- attribute: region
  description: The subsidiary a member works for; region__eu marks EU staff.
```

Denken Sie an ein JWT: Seine Claims sind Fakten über die Person. Abgeleitete Rollen machen ausgewählte Fakten zu Rollen, sodass eine Spaltenbeschränkung sie ansprechen kann, ohne für jede Kombination eine Rolle anzulegen.

### Meta-Rollen {: #meta-roles }

Wenn eine Anfrage mehr als eine Rolle nennt, baut Provisa eine flüchtige Meta-Rolle mit der Kennung `meta:<ids sorted, joined by +>`. Sie ist ein einziges Kind jeder Rolle der genannten Menge. Die ganze Pipeline läuft dann mit ihr als gewöhnlicher einzelner Rolle.

Die Rechte sind die Vereinigung der Rechte aller Mitglieder. Zeilenfilter sind das OR des aufgelösten Filters jedes Mitglieds; hat irgendein Mitglied, das eine Tabelle liest, keinen Filter, hat auch die Meta-Rolle keinen. Kein Filter bedeutet alle Zeilen. Eine Meta-Rolle wird nie gespeichert, gelistet oder exportiert. Sie wird aus ihren Mitgliedern neu gebaut, wenn sich das Modell ändert.

Die Spalten jeder Zeile werden nach den Rollen maskiert und gezeigt, deren Zeilenfilter diese Zeile zugelassen hat. Von diesen Rollen gilt die am wenigsten einschränkende Lesart der Spalte, und eine Rolle, die die Zeile nicht zugelassen hat, trägt nichts dazu bei, wie sie gelesen wird. Masken greifen dort, wo die Tabelle gelesen wird, vor jedem Join und jeder Aggregation, sodass eine Aggregation die maskierten Werte liest. Schreibvorgänge werden ebenso geprüft: Eine Spalte wird in einer Zeile nur geschrieben, wo eine Rolle, die eine Schreibeinschränkung auf dieser Spalte hält, die Zeile zulässt.

Der Audit-Eintrag nennt jede handelnde Rolle, nicht die ID der Meta-Rolle. Da eine Meta-Rolle nie gespeichert wird, hat sie keine eigene Beschreibung. Wo immer eine angezeigt wird, ist ihre Beschreibung die ihrer Mitglieder, jede ID mit ihrer eigenen.

### Beschreibungen {: #descriptions }

Jede Rolle und jede Zeilenregel sagt, wofür sie da ist. Eine Zugriffsprüfung liest, wer was sehen darf und warum. Eine Rolle oder Regel, die niemand erklären kann, kann auch niemand prüfen, deshalb ist die Beschreibung Pflicht. Eine Rolle, eine abgeleitete Elternrolle oder eine Zeilenregel mit leerer Beschreibung wird vom Laden der Konfiguration, von der Admin-API und von der UI abgelehnt, mit Begründung. Die Listen Rollen und Zeilenregeln zeigen jede Beschreibung, und ihre Detail-Panels zeigen und bearbeiten sie.

Eine Rolle hat eine Beschreibung, nicht eine pro Domäne. Beschreibt eine allgemeine Rolle ihre Aufgaben in einer bestimmten Domäne nicht, braucht diese Domäne eine eigene Rolle, meist ein Kind der allgemeinen Rolle, das deren Rechte erbt und beschreibt, was es dort tut.

### Wie eine Anfrage Rollen nennt {: #how-a-request-names-roles }

Ein Client sendet eine Rolle oder eine kommagetrennte Menge in `X-Provisa-Role`. Jede genannte Rolle muss gehalten werden. Eine Rolle, die der Identität nicht zugewiesen ist, wird namentlich abgelehnt.

Rechte und Daten folgen nur den Rollen, als die die Anfrage handelt. Eine Rolle zu halten heißt nicht, als sie zu handeln. Eine Rolle ist diese Rolle; zwei oder mehr handeln als ihre Meta-Rolle. Eine handelnde Rolle, die die Rechte jeder gehaltenen Rolle mitbrächte, bedeutete nichts, sodass eine Anfrage das geringste Privileg erhält und der Audit-Eintrag genau nennt, was gehandelt hat.

Genannte abgeleitete Rollen gehen als Qualifikatoren ein. Ein Qualifikator hat keine eigenen Rechte, keinen Domänenzugriff, keine Masken und keine Zeilenfilter, also ist er kein Mitglied der Rechte der Meta-Rolle. Als Mitglied ohne Masken würde er jede Spalte demaskieren, und als eines, das keine Tabelle liest, würde er jedes OR von Zeilenfiltern beenden. Er geht nur in die Rollenlisten ein. Eine Spaltenbeschränkung oder ein Maskeneintrag, der `region__eu` nennt, erreicht eine Anfrage, die diesen Qualifikator neben einer gewährten Rolle nennt.

Ein MCP-Client handelt nie über die Rollen hinaus, die ihm gegeben wurden. Ein entfernter Client nennt nur Rollen, die der Prinzipal seines Tokens hält. Ein lokaler stdio-Client nennt nur Rollen innerhalb der in `mcp.role` (`PROVISA_MCP_ROLE`) festgelegten Menge und handelt als diese Menge, wenn er keine nennt; jede andere Rolle wird namentlich abgelehnt. Ein lokaler Client handelt für den in `mcp.principal` (`PROVISA_MCP_PRINCIPAL`) genannten Prinzipal, die Benutzer-ID, die ein Anmeldetoken für diese Person trägt; deren Berechtigungen schränken die festgelegte Rolle genauso ein wie die Abfragen derselben Person auf jedem anderen Client. Ein lokaler MCP-Server, dessen Konfiguration keinen Prinzipal nennt, lehnt jeden Aufruf ab und nennt die Einstellung; einer, der einen Prinzipal nennt, der nicht in der Organisation ist, lehnt ebenfalls jeden Aufruf ab.

Ein MCP-Client fragt mit dem MCP-Werkzeug `describe_role`, als welche Rolle er handelt. Die Antwort ist diese Rolle und wofür sie da ist (eine Meta-Rolle mit jedem ihrer Mitglieder) sowie die Rollen, zu denen der Client wechseln darf, jede mit ihrer Beschreibung. Sie enthält nie eine Zeilenregel, Maske, Spaltenbeschränkung oder Bedingung. Provisa sagt einem Client nie, warum ein Ergebnis eingeschränkt wurde, und ein Ergebnis trägt kein „gefiltert“-Kennzeichen, denn die Daten einer Rolle sind ihre ganze Sicht, und ein Grund für das Fehlende würde dazu einladen, danach zu sondieren.

### Was `+` bedeutet {: #what-means }

`+` erscheint an zwei Stellen, mit jeweils anderer Bedeutung.

**In einem Beschränkungseintrag.** `analyst+region__eu` in einer `visible_to`- oder `to`-Liste bedeutet, dass der Leser alle davon hält: `analyst` UND `region__eu` gleichzeitig. Ein Eintrag, der kein Kompositum ist, ist eine einzelne Rolle. Über die Einträge einer Liste hinweg gilt die Regel „irgendeiner“: Ein Leser besteht die Beschränkung, wenn er irgendeinen Eintrag hält.

**In einer Meta-Rollen-ID.** `meta:analyst+engineer` ist die Kennung des Servers für die Meta-Rolle der Menge {analyst, engineer}. Ihre Rechte sind die Vereinigung beider. Ein Client nennt die Meta-Rollen-ID nie direkt; er nennt die Rollen, die er hält, und der Server baut die Meta-Rolle.

### ABAC-Spaltenregeln als einfaches RBAC {: #abac-column-rules-as-plain-rbac }

Eine attributbasierte Richtlinie fragt: „Darf dieser Benutzer mit diesen Attributen diese Spalte sehen?“ RBAC fragt: „Welche Rollen dürfen diese Spalte sehen?“ Zusammengesetzte Einträge und abgeleitete Rollen machen daraus dieselbe Frage.

„Diese E-Mail nur für einen Analysten in der EU demaskieren“ ist ein Maskeneintrag `{to: [analyst+region__eu], mask: null}`. Jeder Leser, der sowohl die Rolle `analyst` als auch die abgeleitete Rolle `region__eu` hält, liest die Spalte unmaskiert, ohne Richtliniensprache und ohne Rolle pro Kombination.

Der Kompromiss ist Berechnung statt Aufzählung. Ein kleiner Rollenkatalog hält den Pflegeaufwand gering, aber „Wer darf diese EU-E-Mail sehen?“ wird zu einer berechneten Antwort. Zusammengesetzte Einträge werden gegen die Zuweisungen und Claims jedes Benutzers ausgewertet. Provisa kann das in beide Richtungen beantworten, weil das Modell eine einzige Definition ist. Die Zugriffsprüfung des Spalteneditors (`POST /admin/masks/check`) führt diese Auswertung für eine gewählte Menge von Rollen aus.

### Vorteile {: #benefits }

- Eine ABAC-Spaltenregel wird zu einem RBAC-Spaltenbeschränkungseintrag.
- Ein kleiner Rollenkatalog statt einer Rolle pro Kombination.
- Eine Definition, die die Regeln jeder Region koordiniert.
- Geringstes Privileg und ein genauer Audit-Eintrag pro Anfrage.

### Bewährte Praktiken {: #best-practices }

- Halten Sie den Rollenkatalog so klein, wie die Organisation es zulässt.
- Erben Sie innerhalb einer Achse (Seniorität, Freigabestufe). Kombinieren Sie über unabhängige Achsen (Rolle + Region, Rolle + Abteilung).
- Setzen Sie die spezifischsten Maskeneinträge an den Anfang. Ein früherer Eintrag gewinnt, auch wenn der Leser einen späteren hält.
- Prüfen Sie den wirksamen Zugriff mit `POST /admin/masks/check`, bevor Sie eine Kombination in Produktion bringen.

## Spaltenberechtigungsmodell {: #column-permission-model }

Jede Spalte hat ein Berechtigungsmodell, das Lese-, Schreib- und Maskierungszugriff pro Rolle steuert.

### Drei Sichtbarkeitsstufen {: #three-tier-visibility }

| Stufe | Bedingung | Ergebnis |
| ------ | ----------- | -------- |
| **Verborgen** | Rolle nicht in `visible_to` | Spalte fehlt in Schema und Katalog |
| **Maskiert** | Rolle in `visible_to`; der erste Maskeneintrag, den sie hält, hat eine `mask`, oder die Spalte hat Masken und sie hält keinen | Spalte sichtbar, Wert in der Ausgabe ersetzt |
| **Unmaskiert** | Rolle in `visible_to`; der erste Maskeneintrag, den sie hält, hat keine `mask`, oder die Spalte hat keine Masken | Voller Lesezugriff |

### Öffentliche Spalten {: #public-columns }

Jede Spalte hat einen `scope`, gesetzt in der Modelldatei, über die Admin-API oder auf der Seite Tabellen. Der Geltungsbereich sagt, wie weit eine Spalte über die Domäne ihrer Tabelle hinausreicht, und allein `visible_to` sagt, wer sie liest. In jedem Geltungsbereich bedeutet ein leeres `visible_to` keine Rolle. Ein Tabellenbearbeiter darf den Geltungsbereich einer Spalte verengen. Ihn zu erweitern stellt die Spalte mehr Rollen bereit und verlangt daher das Recht, das eine Änderung der Spaltenbeschränkung verlangt. Eine Spalte, die registriert wird, wird mit `domain` verglichen, daher ist eine Registrierung als `public` eine Erweiterung. Bei einer Spalte mit einem sensiblen Tag verlangt jede Änderung des Geltungsbereichs das Recht, sensible Daten zu steuern. Eine abgelehnte Änderung nennt die Spalte und das Recht.

| Geltungsbereich | Bereitgestellt für |
| ------- | ----------- |
| `domain` (Standard) | Rollen, die die Domäne der Tabelle erreichen, wie `visible_to` es sagt. Außerhalb der Domäne existiert die Spalte nicht. |
| `listed` | Dieselben Rollen. Jede Rolle der Organisation sieht außerdem den Namen der Tabelle und den Namen der Spalte im Katalog, und sonst nichts darüber. |
| `public` | Dieselben Rollen und außerdem Rollen, die die Domäne der Tabelle nicht erreichen, wie `visible_to` es sagt. Jede Rolle der Organisation sieht die Namen und Beschreibungen. |

Eine Spalte zu veröffentlichen entfernt die Domänenbedingung für diese Spalte und nichts sonst:

- Einer Rolle außerhalb der Domäne wird die Tabelle nur mit ihren öffentlichen Spalten bereitgestellt. Die anderen Spalten der Tabelle und Tabellen, die nichts veröffentlichen, bleiben aus ihrem Schema, ihrem Katalog und ihrem SQL heraus.
- Das eigene `visible_to` der Spalte entscheidet weiterhin, wer: Eine öffentliche Spalte, die auf eine Rolle beschränkt ist, ist nur für diese Rolle öffentlich.
- Masken, Zeilenfilter, Zeilenlimits und der Beziehungsschutz gelten wie innerhalb der Domäne. Ohne Zeilenfilter für die Rolle werden die veröffentlichten Spalten ungefiltert gelesen; ein Zeilenfilter auf der Tabelle oder ihrer Domäne gilt weiterhin.
- Eine Beziehung wird bereitgestellt, wenn die Spalten ihrer beiden Enden es werden.
- Eine Parameterspalte einer API-Tabelle (ein Pfad- oder Abfrageargument) ist keine Daten und veröffentlicht nichts.

Die Regel ist auf jeder Oberfläche dieselbe, weil jede das kompilierte Schema der Rolle liest: GraphQL, SQL (HTTP, pgwire, Flight, JDBC), Cypher und Bolt, gRPC, REST und JSON:API, die Flight- und MCP-Kataloge und die Admin-Listen. Ein Geltungsbereich, der keiner der drei Werte ist, wird beim Speichern einer Spalte abgelehnt.

### Schreibeinschränkungen {: #write-restrictions }

Das Lesen einer Spalte steuert ihre Spaltenbeschränkung (`visible_to`). Die Beschränkung ist eine Allowlist, und eine, die keine Rolle nennt, bedeutet, dass keine Rolle die Spalte lesen kann. Beim Registrieren einer Tabelle werden die registrierende Rolle und die Standard-Leserollen Ihrer Organisation in das `visible_to` jeder Spalte eingetragen. Die Standard-Leserollen sind eine Einstellung der Organisation, Viewer, sofern Sie keine anderen wählen, und ihre Änderung schreibt nie eine bereits registrierte Spalte um. Das Schreiben wird je Tabelle über `write_grants` gesteuert. Eine Tabelle trägt standardmäßig keine Berechtigungen, daher kann keine Rolle in sie schreiben.

Eine Schreibeinschränkung legt fest, was eine Rolle mit einer Operation (`insert`, `update` oder `delete`) in eine Tabelle schreiben darf:

| Feld | Zweck |
| ------- | --------- |
| `columns` | Die Spalten, die ein `INSERT` auflisten oder ein `UPDATE` setzen darf |
| `rows` | Die Zeilen, die ein `UPDATE` oder `DELETE` berühren darf (ein SQL-Prädikat) |
| `check` | Was jede von einem `INSERT` geschriebene oder von einem `UPDATE` hinterlassene Zeile erfüllen muss (ein SQL-Prädikat) |
| `presets` | Spalten, die die Berechtigung selbst setzt, aus einer Sitzungsvariable, einem Literal oder dem Zeitpunkt des Schreibvorgangs. Die Anweisung darf sie nicht liefern. |

Lassen Sie `rows` oder `check` weg, übernimmt die Berechtigung den Lese-Zeilenfilter der Rolle auf der Tabelle, sodass eine Rolle die Zeilen schreibt, die sie liest. `"TRUE"` steht für jede Zeile.

Eine einzige Zulassung entscheidet über jeden Schreibvorgang auf jeder Oberfläche, in dieser Reihenfolge: Die Rolle besitzt das Recht `write`; sie besitzt eine Berechtigung für die Operation auf der Tabelle; jede Spalte, die die Anweisung schreibt, steht in der Berechtigung; die Presets werden hinzugefügt; `rows` wird per AND in das `WHERE` aufgenommen; und `check` wird auf die neuen Zeilen ausgewertet, bevor etwas an die Quelle gesendet wird. Eine Ablehnung nennt Tabelle, Rolle und Operation.

Ein Schreibvorgang, den die Einschränkung zulässt, braucht trotzdem die Berechtigung der Person für die Tabelle und für jede Spalte, die er nennt, und wird andernfalls abgelehnt.

Weitergehende Anweisungen brauchen weitergehende Berechtigungen. `TRUNCATE` braucht eine `delete`-Berechtigung über jede Zeile. `MERGE` braucht eine `insert`- und eine `update`-Berechtigung über jede Zeile. `INSERT ... ON CONFLICT DO UPDATE` braucht eine `update`-Berechtigung über jede Zeile ohne Presets. `COPY` braucht eine `insert`-Berechtigung ohne Presets.

GraphQL bietet jeder Rolle genau für die Operationen ein Mutationsfeld an, für die sie Berechtigungen besitzt, mit den Spalten der Berechtigung. Eine untergeordnete Rolle erbt die Berechtigungen ihrer übergeordneten Rolle, ihre eigenen zuerst. Eine Meta-Rolle hält die Faltung der Berechtigungen ihrer Mitglieder: die Vereinigung der Spalten, das ODER von `rows` und `check` und nur die Presets, die alle Mitglieder teilen. In der Admin-Oberfläche listet der Abschnitt **Schreibrechte** einer Tabelle ihre Berechtigungen auf und bearbeitet sie.

### Beispiel {: #example }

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

In diesem Beispiel:

- `email`: admin sieht `alice@example.com` und kann es in jeder Zeile aktualisieren; analyst und viewer sehen `a***@example.com` und können nicht schreiben
- `salary`: admin und hr sehen den echten Wert; hr kann ihn in den Zeilen aktualisieren, die hr lesen kann, weil die Berechtigung kein `rows` angibt; jede andere sichtbare Rolle sieht `0`
- `created_at`: jede auf viewer aufbauende Rolle kann es lesen, keine Rolle liefert es, und ein Insert von hr setzt es auf den Zeitpunkt des Schreibvorgangs

## Mutationsautorisierung {: #mutation-authorization }

Eine registrierte Mutation (Remote-GraphQL, OpenAPI, gRPC, Hasura) besteht zwei Prüfungen. Die Rolle muss die globale Capability `write` haben, und der Befehl muss ihr über `visible_to` zugewiesen sein; eine leere Liste weist ihn keiner Rolle zu. Ein Befehl hat keine `writable_by`-Liste, und die Konfiguration lehnt eine solche mit Namen ab.

Ob etwas ein Schreibvorgang ist, entscheidet sein Vertrag, nicht die Angabe des Aufrufers. Ein `SELECT`, das eine Funktion vom Typ Mutation aufruft, gilt als Schreibvorgang und durchläuft dieselben zwei Prüfungen, sodass Sie keine Mutation als Lesezugriff getarnt ausführen können. Eine Mutation als lesesicher einzustufen, erfordert die Capability `access_config` und wird als Governance-Entscheidung festgehalten. Keine Anfrage kann sich davon ausnehmen.

## Schema-Sichtbarkeit {: #schema-visibility }

Jede Rolle bekommt ihr eigenes GraphQL-Schema. Tabellen erscheinen nur aus den Domänen in ihrem `domain_access` (`"*"` steht für alle), und eine Spalte, die für die Rolle nicht in `visible_to` steht, fehlt auch im SDL. Was die Rolle nicht lesen darf, sieht sie nicht.

## Sicherheit auf Zeilenebene (RLS) {: #row-level-security-rls }

Ein Zeilenfilter ist ein `WHERE`-Prädikat für eine Tabelle und eine Rolle, eingefügt nach der Kompilierung und vor der Ausführung.

```yaml
rls_rules:
  - table_id: orders
    role_id: analyst
    filter: "region = current_setting('provisa.user_region')"
    description: Analysts read only their own region's orders.
```

Der Filter wird per AND in die `WHERE`-Klausel der Abfrage eingefügt, bei Lesezugriffen ebenso wie bei `UPDATE` und `DELETE`.

### Die Rechte einer Regel {: #a-rules-rights }

Jede Regel hält ein Prädikat und eine Menge von `rights`, beliebig aus `R`, `U` und `D`, den drei Dingen, die sich mit einer bestehenden Zeile tun lassen. Eine Regel, die keines nennt, ist eine `R`-Regel. Ein Recht steht in höchstens einer Regel einer Rolle auf einer Tabelle, einer Domäne, einem Tag oder einer Aktion, und ein Speichern, das es in eine zweite setzt, wird namentlich abgelehnt, auf welchem Weg es auch kam. Zwei Regeln dürfen ein Prädikat teilen.

```yaml
rls_rules:
  - table_id: orders
    role_id: analyst
    rights: [U, D]
    filter: "owner_role IN (current_setting('provisa.acting_roles'))"
    description: Analysts update only the orders their own role owns.
```

Eine Regel schränkt nur ein. Das R oder RW der Rolle auf dem Modell ist die Obergrenze, und RW schließt create ein, das keine Zeile zum Einschränken hat. Jedes Recht löst sich zu einem schlichten Prädikat auf, sodass ein Lesezugriff weiterhin ein hinuntergereichter Filter ist. Lesezugriffe kompilieren nur `R`-Regeln. Die `U`-Regel einer Rolle wird per AND in ihr `UPDATE` aufgenommen und ihre `D`-Regel in ihr `DELETE`, neben ihrer Schreibeinschränkung. Eine `U`- oder `D`-Regel auf einer Rolle, die nur R hat, bewirkt nichts. Eine Rolle ohne Regel für ein Recht tut das auf jeder Zeile, die ihre Berechtigung zulässt, sodass eine `U`-Regel ein Delete nicht einschränkt. Eine Domänenregel und eine Tag-Regel erreichen ihre Tabellen wie eine `R`-Regel, und eine Kindrolle übernimmt die Regeln ihrer Eltern desselben Rechts. Die Zeilen einer Aktion werden nur gelesen, daher hält die Regel einer Aktion nur `R`. Ein `TRUNCATE`, ein `MERGE` und ein `INSERT ... ON CONFLICT DO UPDATE` können keine `U`- oder `D`-Regel tragen, sodass einer Rolle, die eine hat, sie namentlich verweigert werden.

Semantische Objekte sind ebenfalls Modelle. Die Modelltabellen der Meta-Domäne und die `_terms` der Ontologie-Domäne nehmen `U`- und `D`-Regeln an, und der Modell-Store wendet sie auf jeden Schreibvorgang darauf an, auf welchem Weg er auch kam: GraphQL, REST oder MCP. Der Schreibvorgang wird namentlich abgelehnt, wenn eine Zeile, die er berührt, außerhalb der Regel liegt, und er schreibt nichts. Ein Vertrag gehört zu seinem Produkt, daher unterliegt das Speichern eines Vertrags der Regel auf `data_products`. Die Spalten einer Regel sind die des Modells, und eine Spalte, die nur ihre `*_meta`- oder `*_ontology`-Sicht hält, wird aus der Sicht gelesen. Eingeschränkt wird nur eine Person: Ein Laden der Konfiguration, ein Neuaufbau, ein Deployment und der Scheduler haben keine handelnde Person, und keine Regel bindet sie.

Ein Datenprodukt bearbeitet ein Org-Admin, der `data_product_rw` ohne `U`- oder `D`-Regel hält, oder sein Eigentümer. Niemand schreibt eine Regel, um ein Produkt zu besitzen. Wer eine Rolle im Feld Eigentümer eines Produkts nennt, gibt dieser Rolle `data_product_rw` mit `U`- und `D`-Regeln, die `owner_role IN (current_setting('provisa.acting_roles'))` lesen, und ein Kind der Rolle übernimmt dasselbe. Diese werden aus den Eigentümerfeldern ermittelt und nicht gespeichert, daher zeigt oder bearbeitet Sicherheit sie nicht, und das Feld Eigentümer ist der Weg, sie zu ändern. Eine Rolle, die kein Produkt mehr besitzt, hält keine Berechtigung. Das ist nur der Standard. Ein Org-Admin kann einer eigenen Rolle `data_product_rw` ohne Regeln oder mit einer Regel auf `domain_id` geben. Eine Rolle, die `data_product_rw` so hält, behält ihre Berechtigung und ihre eigenen Regeln, wenn sie als Eigentümer genannt wird.

Ein Filter liest die Anfrage über `current_setting('provisa.<name>')`. Die Anfrage bindet `user_id` aus der angemeldeten Identität, `role` aus der handelnden Rolle, `acting_roles` mit den Rollen, als die sie handelt, und jeden skalaren Claim des Tokens, kleingeschrieben und mit Unterstrichen statt Bindestrichen. `provisa.user_id` ist immer die angemeldete Identität, und kein Claim kann sie ersetzen.

Eine Anfrage kann als mehrere Rollen handeln, daher hält `acting_roles` mehrere Werte. Lesen Sie es als ein Element einer `IN`-Liste, `owner_role IN (current_setting('provisa.acting_roles'))`, und es wird zu einem Wert pro Rolle aufgeweitet. Überall sonst sind es die per Komma verbundenen Rollen-IDs. Es hält die Rollen, als die gehandelt wird, und ihre Vorfahren, sodass eine Regel, die eine Eigentümerrolle nennt, ein Kind davon zulässt.

Hasuras Sitzungsvariablen behalten ihre Namen. `X-Hasura-User-Id` ist `hasura_user_id`, gelesen aus dem Claim `x-hasura-user-id` des Tokens (auf oberster Ebene oder im Hasura-Claims-Objekt, etwa `https://hasura.io/jwt/claims`) oder aus dem für das Mitglied hinterlegten Attribut `hasura_user_id`. Ein importierter Hasura-Filter auf `X-Hasura-User-Id` liest also `provisa.hasura_user_id`.

Unter den Werten der Anfrage liegen die konfigurierten `session_vars` der Rolle, die die Anfrage überschreibt. Eine erbende Rolle übernimmt die Konstanten ihrer Vorfahren unter ihren eigenen, wobei für jeden Namen die nächstgelegene Rolle gewinnt. `user_id`, `role`, `acting_roles`, `region` und `org` kommen aus der Anfrage oder vom Knoten und lassen sich nicht als Konstanten konfigurieren. Im ungesicherten Modus bindet ein Header `x-provisa-session-<name>` den Wert `<name>`. Eine nirgends gebundene Variable ist NULL, und ein Filter darauf trifft keine Zeile.

Eine Rollenkonstante funktioniert umgekehrt wie eine abgeleitete Rolle. Eine abgeleitete Rolle macht aus einem Wert, den ein Mitglied hat, eine Rolle. Eine Rollenkonstante gibt jeder Anfrage, die als die Rolle gestellt wird, einen Wert, den eine Zeilenregel genauso liest wie einen Claim. Die Konstante kann eine Referenz `${env:NAME}` oder `${secret:NAME}` sein, die derselbe Resolver wie jede andere Referenz auflöst, sobald eine Abfrage sie verwendet. Das Modell behält die Referenz, nie den Wert, und eine Referenz, die sich zu nichts auflöst, lässt die Abfrage scheitern und nennt die Konstante. Aufgelöst ist der Wert Teil der Abfrage: Die eigenen Aufzeichnungen von Provisa darüber deckt die zentrale Schwärzung ab, die Logs einer föderierten Quelle liegen jedoch außerhalb der Reichweite von Provisa.

## Maskierung auf Spaltenebene {: #column-level-masking }

Die Maskierung wird als geordnete Liste an jeder Spalte definiert. Der erste Eintrag, den der Leser hält, entscheidet, was er sieht.

| Maskentyp | Unterstützte Spaltentypen | SQL-Ausdruck |
| ----------- | ----------------------- | --------------- |
| `regex` | Zeichenkette (varchar, char, text) | `REGEXP_REPLACE(col, pattern, replace)` |
| `constant` | Beliebig | Literalwert (`NULL`, `0`, eine eigene Zeichenkette) |
| `truncate` | Datum/Zeitstempel | `DATE_TRUNC(precision, col)` |

Jeder Eintrag hat eine `to`-Liste, die die Leser nennt, auf die er zielt, und eine optionale `mask`. Ein Eintrag ohne `mask` bedeutet unmaskiert für diese Leser. Der letzte Eintrag der Liste darf `to` weglassen; er gilt für jeden anderen Leser, und eine Liste hält höchstens einen solchen Eintrag.

Der Maskenausdruck wird in die SQL-SELECT-Projektion verschoben. Die Datenbank liefert den maskierten Wert; unmaskierte Daten gehen für maskierte Rollen nie über die Leitung. Maskierte Spalten werden außerdem in `WHERE`- und `HAVING`-Klauseln gesperrt (Prädikatsschutz der Schicht 5), um das Erschließen von Werten über Filter zu verhindern.

**Eine Maske gilt für jeden Namen der Spalte, nicht für eine verknüpfte Spalte.** Eine Spalte wird unter ihrem Alias und unter ihrem physischen Namen gleich maskiert. Eine Maske verbirgt keinen Schlüssel, den eine genehmigte Beziehung mit einer Spalte verknüpft, die die Rolle sehen kann, weil der Join die echten Werte vergleicht, sodass die verknüpfte Spalte zeigt, was der maskierte Schlüssel enthält. Maskieren Sie die verknüpfte Spalte ebenfalls, oder genehmigen Sie die Beziehung für diese Rolle nicht.

**Kein gehaltener Eintrag bedeutet vollständig maskiert.** Sobald eine Spalte eine Maske hat, liest ein Leser, der keinen Eintrag hält, sie vollständig maskiert: `****` bei einer Textspalte, `NULL` bei jedem anderen Typ. Unmaskiert gibt nur ein Eintrag. Damit Leser, die eine Liste nicht nennt, unmaskiert lesen, beenden Sie sie mit einem ausdrücklichen Eintrag ohne `to` und ohne `mask`. Eine Spalte ohne Masken bleibt unverändert.

**Ein Eintrag, den kein Leser erreicht, wird abgelehnt.** Das Speichern einer Maskenliste mit einem solchen Eintrag wird mit `You have defined a mask that is not reachable: ` abgelehnt, gefolgt von den unerreichbaren Einträgen, jeder mit seinen Rollen benannt. Das gilt für die Admin-Oberfläche, die Admin-API und das Laden einer Konfiguration.

**Verweigern durch Reihenfolge.** Ein früherer Eintrag gewinnt, auch wenn der Leser zusätzlich einen späteren, freizügigeren hält. Damit Auftragnehmer ein Gehalt immer maskiert sehen, gleich welche anderen Rollen sie haben, setzen Sie den Eintrag für Auftragnehmer vor den unmaskierten Eintrag. Eine Rolle verliert nie, was sie von ihrem Elternteil erbt, aber ein früher in der Liste stehender Maskeneintrag gilt zuerst.

**Meta-Rollen.** Die Kette einer Meta-Rolle umfasst die Rollen jedes Mitglieds, ihre Vorfahren und alle genannten abgeleiteten Rollen. Ein Eintrag, der ein beliebiges Mitglied nennt, erreicht die Meta-Rolle. Ein Eintrag davor, den ein anderes Mitglied hält, gilt trotzdem zuerst.

**Zugriff prüfen.** `POST /admin/masks/check` nimmt eine Maskenliste und eine optionale Menge von Rollen entgegen und liefert, welcher Eintrag für diese Rollen gilt, sowie alle Einträge, die kein Leser erreichen kann. Geschützt durch `masking_config`.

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

## Regulierung von Aktionsantworten {: #governing-action-responses }

Was eine verfolgte Funktion oder ein Webhook zurückgibt, wird wie die Zeilen einer Tabelle reguliert. Provisa bindet die zurückgegebenen Zeilen als Relation, deren Spalten die deklarierte Ausgabe der Aktion sind: `output_columns` bei einer Funktion, `inline_return_type` bei einem Webhook oder die Objekteigenschaften des Array-`return_schema` einer Funktion. Diese Relation durchläuft dann dieselbe Governance-Stufe wie jeder Tabellenzugriff, über eine VALUES-CTE mit den Zeilen, sodass Zeilensicherheit, Maskierung und Sichtbarkeit für Aktionen nicht neu implementiert werden.

Drei Regeln gelten, in derselben Reihenfolge wie bei einer Tabelle:

- **Zeilenfilter.** Die RLS-Regel der Rolle, die unter dem Namen der Aktion gespeichert ist (`upsertRlsRule` mit `actionName`), oder die Domänenregel der Aktion, wenn sie keine eigene hat. Das Prädikat wird beim Speichern gegen den Vertrag geprüft, wie bei einer Tabellenregel.
- **Spaltenbeschränkungen.** Eine Vertragsspalte, die `visible_to` deklariert, entfällt für jede Rolle, die die Liste nicht nennt. Eine Spalte ohne diese Angabe gehört zur öffentlichen Form der Aktion und bleibt.
- **Masken.** Eine Vertragsspalte trägt `masks`, dieselbe geordnete Liste wie eine Tabellenspalte.

Die Rollenvererbung löst die Kette für alle drei auf. Gibt eine Antwort eine Spalte außerhalb ihres deklarierten Vertrags zurück, scheitert der Aufruf mit 502, sodass nichts unreguliert durchgereicht wird. Eine Aktion, die keine Spalten deklariert, gibt einen Skalar zurück, der nichts zu binden hat, und kommt unverändert zurück. Der Testaufruf im Admin-Bereich meldet, welche Filter, Ausschlüsse und Masken griffen, und die regulierte Anweisung landet im Abfrage-Audit-Log.

## Stichproben {: #sampling }

Jede Rolle bekommt eine Stichprobe der Ergebnisse, standardmäßig 100 Zeilen, sofern sie nicht die Fähigkeit `full_results` hat. Die Größe stellen Sie mit `server.limits.default_row_limit` oder der Umgebungsvariable `PROVISA_DEFAULT_ROW_LIMIT` ein.

## Audit-Protokollierung {: #audit-logging }

Jede Abfrage, die ein Domänen-Asset berührt, wird in `query_audit_log` geschrieben. Das Log gehört der Organisation. Das eigene Register der Plattform mit Organisationen, Benutzern und Einladungen enthält keine Audit-Einträge. Das Log jeder Organisation ist eine Tabelle in deren Schema, in dem Speicher, den die Organisation für ihre Aufzeichnungen in jeder gewählten Region nennt. Eine Organisation ohne Regionen hält es in der Control-Plane-Datenbank des Deployments, neben ihrem Modell.

Eine Zeile hält `tenant_id` (die Organisation), `user_id`, `role_id`, einen SHA-256-Hash des Abfragetexts, den Abfragetext selbst (verschlüsselt), `table_ids` und `table_names`, `source`, `status_code`, `duration_ms`, die Route und die Zeilenzahl, was auf die Anweisung angewendet wurde, und `logged_at` fest. Der Text wird mit dem Schlüssel der Organisation verschlüsselt, wenn sie einen gesetzt hat, sonst mit dem des Deployments. Ein Deployment ohne Verschlüsselungsanbieter speichert ihn unverschlüsselt. In keinem Fall erscheint er in den abfragbaren Ops-Tabellen, und er wird nur für berechtigte Admin-Lesezugriffe entschlüsselt.

Das Log ist in der Datenbank selbst nur anhängbar: PostgreSQL-Regeln machen `DELETE` und `UPDATE` auf `query_audit_log` wirkungslos. Zwei Indizes, `(tenant_id, logged_at)` und `(user_id, logged_at)`, halten organisationsweite und benutzerbezogene Compliance-Abfragen über einen Zeitraum schnell.

### Wenn ein Datensatz nicht gespeichert werden kann {: #when-a-record-cannot-be-saved }

Die Einstellung `audit.failure_level` legt fest, was eine Anweisung tut, wenn ihr Audit-Datensatz nicht gespeichert werden kann. Sie steht auf der Einstellungsseite in der Karte „Sicherheit“, in der Einstellungs-API und in der Konfigurationsdatei als `audit.failure_level` (`PROVISA_AUDIT_FAILURE_LEVEL` in der Umgebung). Nur ein Plattform-Administrator kann sie ändern. Jede dort vorgenommene Änderung wird im administrativen Protokoll festgehalten, ebenso eine Änderung der Stufe, die aus dem Sicherheitsmodus oder aus einer hochgeladenen Konfiguration stammt.

| | Bestmöglich (Standard) | Garantiert |
|---|---|---|
| Wann der Datensatz entsteht | Wenn die Anweisung endet, im Arbeitsspeicher. Ein Hintergrund-Schreiber speichert ihn, meist innerhalb einer Zwanzigstelsekunde. | Bevor die Anweisung läuft. Wer, was und wann werden gespeichert, und die Anfrage wartet darauf. Das Ergebnis (Status, Zeilen, Dauer) folgt im Hintergrund. |
| Der Audit-Speicher ist ausgefallen | Anweisungen laufen weiter. Bis zu 10.000 Datensätze des Logs jeder Organisation warten im Arbeitsspeicher jedes Workers, spätere werden verworfen und gezählt. | Anweisungen werden sofort mit dem Fehler `query.audit_unavailable` abgewiesen. Sie laufen wieder, sobald der Speicher zurück ist. |
| Wie Sie davon erfahren | Ein Fehler im Log des Servers, die Metrik `provisa.audit.records_dropped` und eine Warnung in `/health` und in der Admin-Übersicht. Ist der Speicher zurück, erhält das Log einen Lückeneintrag: wann die Lücke begann und endete und wie viele Datensätze fehlen. | Ein Fehler im Log des Servers, die Metrik `provisa.audit.statements_refused` und eine Warnung in `/health` und in der Admin-Übersicht. |
| Ein Server wird geordnet gestoppt oder neu gestartet | Provisa schreibt zuerst, was im Arbeitsspeicher liegt. Ist der Speicher noch ausgefallen, werden die Zahl der fehlenden Datensätze und alle nicht gespeicherten Ablehnungen im Datenordner des Servers aufbewahrt. Sie werden nach dem Neustart geschrieben, sobald die Organisation in Gebrauch ist. | Dasselbe, für Ergebnisse, die nicht gespeichert werden konnten. Der Start einer Anweisung, die gelaufen ist, wartet nie im Arbeitsspeicher. |
| Ein Serverprozess wird abgebrochen | Die Datensätze, die noch im Arbeitsspeicher liegen, gehen verloren, ebenso seine Zählung der verworfenen Datensätze. Kein Lückeneintrag weist darauf hin. | Jede Anweisung, die gelaufen ist, steht im Log. Eine, deren Ergebnis nicht gespeichert wurde, zeigt „Ergebnis unbekannt“. |

Beide Stufen erfassen Lesezugriffe, Schreibzugriffe, jede Anweisung einer Anfrage, die mehrere enthält, und Antworten aus dem Cache, auf jedem Protokoll.

„Garantiert“ fügt jeder Anweisung die Zeit eines Commits hinzu. Anweisungen, die gleichzeitig eintreffen, teilen sich einen Commit. Wenn der Speicher hängt, statt einen Fehler zu melden, warten die ersten Anweisungen bis zu 6 Sekunden, bevor sie abgewiesen werden, und spätere werden sofort abgewiesen. Provisa fragt einen ausgefallenen Speicher einmal pro Sekunde, ob er wieder Datensätze annimmt, und die Warnung verschwindet, sobald er es tut. Der Speicher jeder Organisation wird für sich beurteilt, sodass ein hängender nur die Anweisungen seiner eigenen Organisation abweist. Ergebnisse, Ablehnungen und Lückeneinträge sind auf dieselbe Weise getrennt: Das Log jeder Organisation hat seine eigene Warteschlange und seinen eigenen Hintergrund-Schreiber. Ein Aufruf an einen Speicher, der nie antwortet, wird nach 30 Sekunden samt seiner Verbindung beendet und erneut versucht. Wurde er während des Commits beendet, fragt Provisa den Speicher zuerst, ob der Commit erfolgt ist, sodass kein Datensatz doppelt gespeichert wird. Bis der Speicher diesen Commit beendet hat, wird nichts Weiteres in dieses Log geschrieben.

Ein Datensatz nennt auch die Stufe seiner Umgebung, und diese steht in der Control Plane. Ein Log, das eine Region in einem eigenen Speicher hält, braucht deshalb auch die Control Plane. Solange die Control Plane nicht erreichbar ist, warten seine Datensätze und werden verworfen und gezählt, wie bei einem Ausfall des Speichers selbst.

Gespeichert heißt: per Commit in der Datenbank festgeschrieben, die das Audit-Log der Organisation hält. Ein festgeschriebener Datensatz ist so dauerhaft, wie diese Datenbank eingerichtet ist: Ein PostgreSQL-Server mit ausgeschaltetem `synchronous_commit` oder ein Replikat, das hochgestuft wurde, bevor es den Commit hatte, kann ihn verlieren.

Bei „Garantiert“ hält das Log eine Anweisung in zwei Zeilen mit gemeinsamer ID: ihren Start in `query_audit_start` und ihr Ergebnis in `query_audit_log`. Keine der beiden Zeilen wird je geändert, das Log bleibt also nur anhängbar. Die Ops-Tabellen `query_audit_log` und `queries` verknüpfen sie für Sie. Ihre Spalte `outcome` zeigt `recorded` oder, für eine Anweisung, deren Ergebnis nicht im Log steht, `unknown`: Sie läuft noch, oder ihr Prozess endete vorher. Lückeneinträge stehen in der Ops-Tabelle `query_audit_gap`.

Einige wenige Anweisungen können im Log stehen, ohne gelaufen zu sein. Gibt eine Anfrage auf, während ihr Start gespeichert wird, ist das Ergebnis die Abweisung mit Status 503. Gibt eine Anfrage vorher auf, enthält das Log keinen Start. Eine Anfrage kann auch zwischen ihrem Start und der Quelle scheitern. Ein solcher Start hat ein Ergebnis, wenn Provisa sagen konnte, wie er endete, und zeigt sonst `unknown`. Das gilt auch für einen Start, dessen Commit der Speicher nie bestätigt hat.

Der Hochsicherheitsmodus bedeutet „Garantiert“. Die Stufe ist dort „Garantiert“, wenn keine gesetzt wurde, und ein ausdrückliches „Bestmöglich“ wird mit namentlicher Nennung abgewiesen. „Garantiert“ braucht ein eingeschaltetes Abfrage-Audit-Log, daher wird das Ausschalten von `audit.query_log` abgewiesen, solange die Stufe „Garantiert“ ist. Dieselbe Prüfung gilt auf jeder Seite und in einer hochgeladenen Konfiguration. Der Modus ändert sich bei einem Neustart und die Stufe sofort, sodass der Hochsicherheitsmodus dazwischen nie mit „Bestmöglich“ läuft. Das gilt auch in einer Flotte: Ein Server, der noch im Hochsicherheitsmodus läuft, bleibt bis zu seinem Neustart bei „Garantiert“, was auch immer seither gespeichert wurde. Um den Modus zu verlassen, wenn die Stufe auf „Garantiert“ gesetzt ist, ändern Sie den Modus, starten neu und senken dann die Stufe.

Ablehnungen und das Engine-SQL, das ein Administrator ausführt, werden auf keiner der beiden Stufen verworfen. Solange die Warteschlange voll ist, wartet ihre Anfrage. Scheitert sie dann, wird der Datensatz im Lückeneintrag gezählt, sodass das Log sagt, dass etwas fehlt. Die noch im Arbeitsspeicher liegenden werden, wenn ein Server bei ausgefallenem Speicher stoppt, vollständig im Datenordner des Servers aufbewahrt und später ins Log geschrieben, sodass kein Lückeneintrag sie zählt. Bei „Garantiert“ wird das Engine-SQL eines Administrators wie jede andere Anweisung vor der Ausführung aufgezeichnet, und sein Ergebnis wartet auf nichts. Provisas Nutzungszählungen werden getrennt vom Log geführt. Können sie nicht gespeichert werden, hält das keine Anweisung auf.

### Was ein stoppender Server aufbewahrt {: #what-a-stopping-server-keeps }

Ein Server, der geordnet stoppt, während ein Audit-Speicher ausgefallen ist, bewahrt zwei Dinge im Ordner `audit-gaps` seines Datenordners auf: die Zahl der fehlenden Datensätze und die Ablehnungen, die er nicht speichern konnte. Eine Ablehnung wird als die Zeile aufbewahrt, die das Log enthalten würde. Ihr Text ist geschwärzt und mit demselben Schlüssel verschlüsselt wie der des Logs. Ein Deployment ohne Verschlüsselungsanbieter hält den Text dort unverschlüsselt, wie es auch sein Log tut. Die Dateien kann nur das Konto lesen, unter dem der Server läuft.

Die Dateien werden geschrieben, sobald der Server zum Stoppen aufgefordert wird, vor jedem Schritt, der eine Datenbank braucht, und danach jede halbe Sekunde, solange sich die Datensätze ändern. Das gilt auch dann, wenn eine Datenbank ausgefallen ist oder hängt oder wenn eine offene Anfrage oder ein Abonnement das Stoppen aufhält. Wird der Server abgebrochen, während er wartet, gehen die Datensätze verloren, die seit dem letzten Schreiben entstanden sind.

Während er auf offene Anfragen wartet, kann ein stoppender Server noch Anweisungen annehmen. Er hält nicht mehr ihrer Datensätze im Arbeitsspeicher als sonst: Anweisungen darüber hinaus werden als fehlend gezählt, und Ablehnungen warten auf Platz, wie sie es bei voller Warteschlange tun. Offene Anfragen und Abonnements haben 10 Sekunden, um zum Ende zu kommen, in einer gehosteten Sandbox 5 Sekunden. Was dann noch offen ist, wird abgebrochen, damit der Server seine Datensätze speichern und enden kann, bevor Kubernetes ihn abbricht.

Eine Ablehnung wird als fehlend gezählt, bis ihr Text verschlüsselt ist. Antwortet der Schlüsseldienst der Organisation nicht, bleibt die Ablehnung in der Zählung. Die Datensätze anderer Organisationen werden trotzdem aufbewahrt, und das Stoppen kommt dennoch zum Ende.

Jeder Server, der denselben Ordner nutzt, holt die Dateien ab, beim Start und danach alle paar Sekunden. Eine Datei wird erst übernommen, wenn der Server, der sie geschrieben hat, beendet ist, und nur von einem Server. Kommt ein Speicher zurück, während Server laufen, ist kein Neustart nötig. Auch eine von einer älteren Version aufbewahrte Datei wird eingetragen, und eine von einer neueren Version aufbewahrte wartet auf einen Server dieser Version.

`/health` und die Admin-Übersicht zeigen eine Warnung, wenn aufbewahrte Datensätze Aufmerksamkeit brauchen. Das Log des Servers nennt den Grund:

- Der Ordner kann nicht gelesen werden, oder es kann nichts hineingeschrieben werden, weil er schreibgeschützt oder voll ist. Provisa versucht dies beim Start und danach alle paar Sekunden.
- Eine Sperrdatei (`.lock`) kann nicht geöffnet werden, zum Beispiel weil ein anderes Konto sie angelegt hat. Die anderen Dateien werden trotzdem eingetragen.
- Eine Datei ist beschädigt, oder ihr Schreiben wurde abgebrochen. Sie wird umbenannt und endet dann auf `.damaged`. Die Warnung bleibt, bis Sie die Datei wegräumen.
- Eine Datei gehört zu einer Organisation, die dieser Server nicht bedient. Sie wird eingetragen, wenn die Organisation das nächste Mal genutzt wird.

Wurde das Konto einer Person entfernt, nachdem eine Ablehnung entstanden ist, wird die Ablehnung unter demselben `deleted-user-`-Token eingetragen wie die übrigen Datensätze der Person. Beide Zeiten stammen von der Uhr der Control-Plane-Datenbank, eine falsch gehende Uhr eines Servers ändert also nichts. Ist die Zeit einer Ablehnung nach dieser Uhr nicht bekannt, erhält sie das Token. Wird die Datei eingetragen, erhält auch jeder andere Datensatz der Person das Token, den der gestoppte Server nach der Entfernung gespeichert hat.

Eine Entfernung erreicht auch Dateien, die noch warten: Server, die den Ordner nutzen, ersetzen die ID der Person darin, meist innerhalb von ein bis zwei Minuten. Nicht erreicht werden eine Datei in einem Ordner, den kein laufender Server nutzt, eine Datei, die von einer neueren Version als der der Server aufbewahrt wurde, und eine Datei, die umbenannt wurde und auf `.damaged` endet. Eine solche Datei enthält die ID, bis ein Server sie einträgt oder Sie sie löschen.

Ein Datensatz, der beim Entfernen des Kontos noch im Arbeitsspeicher eines Servers liegt, wird unter dem Token gespeichert. Einer, der in diesem Moment gerade gespeichert wurde, erhält das Token einige Sekunden später.

Ein Server, der während seines Stoppens abgebrochen wird, kann einen Lückeneintrag hinterlassen, der einige Datensätze zu viel zählt: jene, die nach der letzten Aufbewahrung der Zählung gespeichert wurden. Dasselbe gilt für einen Server, dessen letzten Commit der Speicher nie bestätigt hat. Eine Ablehnung wird selbst dann nur einmal eingetragen: Bevor ein Commit angefordert wird, nennt die Datei dessen Transaktion, und nichts aus der Datei wird eingetragen, bis der Speicher sie beendet hat. Ein Server, der abgebrochen wird, während er die Datei zum ersten Mal schreibt, hinterlässt eine abgeschnittene Datei, und was sie gezählt hätte, ist nicht bekannt.

Unter Kubernetes verschwindet die eigene Festplatte eines Pods mit dem Pod. Das Helm-Chart legt den Ordner daher auf ein persistentes Volume (`provisa.auditGaps.volume`), das standardmäßig eingeschaltet ist, weil es das Abfrage-Audit-Log auch ist. Bei einem API-Replikat ist das Volume `ReadWriteOnce`, was jede Storage-Klasse bietet. Bei mehreren, dem Standard, ist es `ReadWriteMany` und braucht Speicher, der Dateisperren zwischen Knoten unterstützt, etwa NFSv4. Hat Ihr Cluster keine solche Storage-Klasse, geben Sie einen Claim an oder schalten Sie das Volume aus. Ist es ausgeschaltet, verliert ein Pod, der bei ausgefallenem Speicher ersetzt wird, die Zählung und die nicht gespeicherten Ablehnungen.

Wird eine Organisation oder Umgebung gelöscht, werden Datensätze verworfen, die noch auf ihr Log warten. Das Log des Servers meldet das einmal je Server, mit der Anzahl.

### Das Log aufbewahren {: #keeping-the-log }

Zeilen bleiben dauerhaft erhalten. Provisa hat keine Aufbewahrungseinstellung und bereinigt das Log nie, und da `DELETE` nichts bewirkt, heißt alte Zeilen entfernen, dass ein Betreiber die Daten der Tabellen außerhalb von Provisa löscht oder archiviert.

Das Log besteht aus zwei Tabellen, `query_audit_log` und `query_audit_start`. Bei „Garantiert“ hat jede Anweisung in beiden eine Zeile, das Log wächst also etwa doppelt so schnell. Archivieren Sie beide zusammen und ordnen Sie ihre Zeilen über `id` einander zu. Archivieren Sie nur `query_audit_log`, zeigt jede Anweisung, deren Start zurückbleibt, in den Berichten „Ergebnis unbekannt“.

## Schwärzung {: #redaction }

Was Provisa über seine eigene Arbeit aufzeichnet, und jeder Fehlertext, den es einem Client sendet, durchläuft eine Liste von Schwärzungsregeln, bevor es irgendwohin geschrieben wird. In den Logs, Spans und im Audit-Trail von Provisa wird Text, auf den eine Regel passt, durch `[REDACTED:<rule>]` ersetzt, das die passende Regel nennt. Ein Client erhält die bloße Markierung `[REDACTED]`. Sie nennt keine Regel und keine Variable, sodass Sie nicht erfahren können, welchem Secret ein von Ihnen gesendetes Wort entspricht.

Die Liste hat vier Teile:

- **Integrierte Muster.** Kartennummern, die die Luhn-Prüfung bestehen, US-Sozialversicherungsnummern, Bearer-Tokens, Provisa-Zugriffstokens, AWS-, GCP-, Azure-, GitHub- und Slack-Schlüssel, signierte Web-Tokens, signierte Speicheradressen, private Schlüssel und alles, was an der Stelle eines Credentials steht (siehe unten). Sie sind ein Grundstock, keine Garantie.
- **Die Regeln des Deployments**, die in jeder Organisation gelten. Sie zu ändern erfordert das Recht `platform_settings`.
- **Die eigenen Regeln der Organisation.** Sie zu ändern erfordert das Recht `org_settings`.
- **Die automatische Regel** über die Secrets der Organisation: jeder Wert, den Provisas eigener Speicher für die Organisation hält, jedes `${secret:NAME}`, das Modell und Einstellungen der Organisation nennen (auf jedem Secrets-Backend), und jeder `${secret:…}`- oder `${user:…}`-Wert ab seiner ersten Auflösung. Keine Regel muss sie nennen.

Eine Regel ist entweder ein benannter regulärer Ausdruck oder eine benannte `${secret:NAME}`- / `${env:NAME}`-Referenz, die auf den Wert passt, zu dem die Referenz aufgelöst wird. Eine Referenz, die sich nicht auflösen lässt, wird mit Namen auf `ERROR` protokolliert und als nicht aufgelöst angezeigt; die übrigen Regeln gelten weiter. Werte mit weniger als vier Zeichen werden nicht erkannt.

Wie ein Credential ersetzt wird, hängt davon ab, was es ist. Provisa entscheidet das einmal, sobald es den Wert zum ersten Mal hält:

- **Ein langer Zufallswert** wird überall ersetzt, wo sein Text als ganzes Wort vorkommt, auch in Anführungszeichen und in kodierter Form.
- **Ein erratbarer Wert** wird nur dort ersetzt, wo ein Credential steht. Ein Wert ist erratbar, wenn er weniger als acht Zeichen hat, nur aus gängigen Wörtern besteht (`harvest`, `postgres`, `correct-horse-battery`), nur aus Ziffern besteht oder seinem eigenen Benutzernamen gleicht. An anderen Stellen bleibt das Wort so, wie es getippt wurde, sodass ein Passwort `postgres` nicht jede Erwähnung des Benutzers oder der Datenbank `postgres` schwärzt.

Ein Wert, bei dem Provisa nicht sicher sein kann, dass er erratbar ist, etwa ein Wort mit einer nachgestellten Zahl, wird als zufällig behandelt.

Ein Credential steht nach dem Namen eines Passwort- oder Secret-Felds (`password=`, `"client_secret": "…"`, `PASSWORD '…'`), im Benutzerteil einer Adresse (`postgresql://user:…@host`) und in einem Basic-Authorization-Wert. Was dort steht, wird unter dem Regelnamen `credential_field` ersetzt, ob Provisa diesen Wert hält oder nicht. Eine Fehlermeldung taugt deshalb nicht, um eine Vermutung zu prüfen: `password=harvest` lautet in jedem Fall `password=[REDACTED]`. Eine Referenz wie `${env:NAME}` bleibt dort lesbar.

Verwenden Sie lange Zufallspasswörter. Ein erratbares Passwort, das der Fehler einer Quelle außerhalb dieser Positionen wiederholt, wird angezeigt.

Eine eigene Regel, die ein Secret nennt (`${secret:NAME}`), ersetzt den Wert dieses Secrets überall, wo er vorkommt, auch einen erratbaren.

Das Audit-Log hält jede Anweisung lesbar. In einer SQL-Anweisung wird nur ein Wert ersetzt, der an der Stelle eines Credentials steht: ein String-Literal oder ein in doppelte Anführungszeichen gesetzter Wert nach dem Feld eines Credentials und einem Verknüpfungszeichen (`password = "x"`), den MySQL als String liest. Gehaltene Zufallswerte und die integrierten Muster werden auch innerhalb von Literalen ersetzt. Kein Kommentar und kein Anführungszeichen in einer Anweisung kann die Tabellen und Spalten verbergen, die sie gelesen hat. Log-Zeilen, Fehlermeldungen und Span-Attribute, die SQL tragen, werden vom selben Leser gelesen, sodass jede verbirgt, was die Audit-Zeile verbirgt; eine Anweisung mit einem Anführungszeichen oder Kommentar, das nie geschlossen wird, wird zusätzlich so gelesen, dass jedes Anführungszeichen genommen wird, wie es kommt, und der in Anführungszeichen gesetzte Wert eines Credentials wird in jeder Lesart verborgen.

Das Credential einer SQL-Anweisung wird dort verborgen, wo die Anweisung seine Position benennt: nach einem Schlüsselwort oder einem Optionsschlüssel (`PASSWORD`, `IDENTIFIED BY`, `SECRET`, eine gepunktete Einstellung wie `fs.azure.account.key.<account>.dfs.core.windows.net` mit einem Credential-Wort in irgendeinem Teil), nach einem Schlüssel eines Connection-Strings oder einer Adresse, in einer Trino-Katalogeigenschaft, deren Name ein Credential-Wort enthält (`bigquery.credentials-key`), und in einem Argument einer Tabellenfunktion, das die dokumentierte Signatur der Funktion zum Credential macht (ClickHouse `s3` und `remote`, `postgresql`, `mysql` und `mongodb`). Eine Anweisung in einem `DO`-Rumpf oder einem `EXECUTE`-String wird genauso gelesen, gleich wie der Rumpf in Anführungszeichen gesetzt ist.

Ein Wert, der nur wegen seiner Stelle in einer Argumentliste oder einer `VALUES`-Zeile ein Credential ist, wird nicht verborgen. Das ist eine ausdrückliche Grenze. Beispiele sind der an `crypt` oder `pgp_sym_encrypt` übergebene Schlüssel, ein mit `INSERT ... VALUES` eingefügtes Passwort und die Argumente von `sp_addlinkedsrvlogin` und `sp_password`. Halten Sie solche Werte aus dem Anweisungstext heraus: Binden Sie sie als Parameter, oder referenzieren Sie ein Secret.

Eine Anweisung, die gültiges PostgreSQL ist und deren Anführungszeichen und Kommentare alle geschlossen sind, wird so behalten, wie PostgreSQL sie liest. Text, den PostgreSQL als Inhalt eines Strings oder Kommentars liest, ist in der Audit-Zeile keine Credential-Position, selbst wo der Klartextleser einer Log-Zeile ihn verbergen würde. Das ist eine ausdrückliche Grenze. Sie hat eine Ausnahme: Ein in doppelte Anführungszeichen gesetzter Wert, der mit dem Feld eines Credentials verglichen wird, wird in jeder Vergleichsform verborgen, so wie ein in einfache Anführungszeichen gesetzter, obwohl PostgreSQL ihn als Namen liest. Das umfasst `password = "x"`, jeden Wert von `password IN ("a", "x")`, beide Grenzen von `password BETWEEN "a" AND "x"` und einen neben den Wert geschriebenen String, wie in `password = 'a' "x"`.

Ein Credential, mit dem sich der eigene Speicher oder eine Quelle Ihrer Organisation anmeldet, wird nur im Text Ihrer Organisation erkannt. Nur die Logins, mit denen Provisa seine eigenen Control Planes öffnet, werden im Text jeder Organisation erkannt. Bei einem Aufrufer, der bei keiner Organisation angemeldet ist, werden die Fehler nur mit den Werten des Deployments geschwärzt, und eine Anfrage, die die Validierung nicht besteht (HTTP 422), wird ohne die Eingabe beantwortet, die sie gesendet hat.

In einer Sandbox und auf einem Server mit vielen Organisationen können die Regeln Ihrer Organisation `${env:NAME}` nicht verwenden. Das Speichern einer solchen Regel wird mit `redaction.server_reference` abgelehnt. Verwenden Sie stattdessen `${secret:NAME}` aus dem Vault Ihrer Organisation. Die eigene Organisation des Deployments behält `${env:NAME}`.

Die Muster Ihrer Organisation werden beim Speichern geprüft. Provisa lehnt ein Muster ab, das eine Rückreferenz, ein Lookaround, eine atomare Gruppe, eine possessive Wiederholung oder eine Bedingung verwendet (`redaction.pattern_unsupported`). Es lehnt auch eines ab, das eine Wiederholung in einer unbegrenzten Wiederholung verschachtelt oder Alternativen, die mit demselben Zeichen beginnen können, in eine unbegrenzte Wiederholung setzt (`redaction.pattern_backtracks`). Ein Muster, das zu groß kompiliert, wird mit `redaction.pattern_too_large` abgelehnt. Die Regeln des Deployments behalten die volle Syntax regulärer Ausdrücke.

Zur Laufzeit laufen Ihre Muster durch einen Matcher, der nie zurückverfolgt. Jede Suche hat ein Schrittlimit, das mit der Textlänge wächst. Überschreitet ein Muster es, wird der gesamte Text zurückgehalten und durch die Markierung dieser Regel ersetzt. Provisa protokolliert die Regel einmal namentlich auf `ERROR`, und `GET /admin/redaction` listet sie unter `exceeded`. Das Muster einer Organisation kann daher das Schreiben der Aufzeichnungen einer anderen Organisation nicht ausbremsen.

Provisa ist nicht dafür zuständig, jedes sensible Format zu kennen. Die integrierten Muster decken verbreitete Formen ab; eine Organisation ergänzt Muster für ihre eigenen Formate, etwa Personalnummern, Kontokennungen oder interne Hostnamen. Die Schwärzung erfolgt nach bestem Bemühen: Ein Wert in einer Form, die keine Regel beschreibt, geht durch.

Die Regeln stehen auf der Seite **Org-Secrets** unter **Schwärzungsregeln**. Die Seite listet die integrierten Muster, die Regeln des Deployments (mit `platform_settings` bearbeitbar), die Regeln der Organisation, die Secrets der automatischen Regel nur mit Namen und jede Referenz, die sich nicht auflösen lässt. Die Regeln werden beim Start des Servers und beim Aufbau der Laufzeitumgebung einer Organisation geladen und neu geladen, wenn sich Modell oder Einstellungen ändern und wenn ein Secret der Organisation gespeichert oder entfernt wird.

Die Liste gilt an jedem Ausgang, an den Provisa schreibt:

- jeder Span, als eine geschwärzte Kopie, die jedem Exporter übergeben wird, und die Ansicht der letzten Spans;
- jeder Log-Eintrag in der OpenTelemetry-Log-Pipeline von Provisa und jede Zeile, die ein Logging-Handler schreibt, Standardausgabe und Container-Logs eingeschlossen;
- der Abfragetext des Audit-Logs, bevor er gehasht und verschlüsselt wird, sodass weder der Text noch sein Hash einen erkannten Wert preisgibt; und das Detail des administrativen Protokolls;
- die Fehlermeldungen, die ein Client über HTTP, pgwire, gRPC, Arrow Flight, MCP und Bolt erhält. Ein Fehler innerhalb einer erfolgreichen Antwort, etwa eine GraphQL-`errors`-Liste in einer 200-Antwort oder der letzte Frame einer Subscription, wird genauso geschwärzt wie einer in einer 400-Antwort;
- der Text, den Provisa an ein Modell sendet, etwa ein Prompt oder eine Embedding-Eingabe; er trägt die bloße Markierung.

Die Regeln Ihrer Organisation gelten nur für Text, den Ihre Organisation erzeugt hat: ihre Spans, Log-Einträge, Audit-Einträge und ihren administrativen Trail sowie das, was ihre Anfragen an Clients und Modelle senden. Manche Aufzeichnungen stammen von keiner Organisation, etwa eine beim Start geschriebene Zeile. Sie erhalten die eingebauten Muster, die Regeln des Deployments und jeden Secret-Wert, den Provisa hält, sodass kein Secret mangels Organisation ausgeschrieben wird. Die Secrets einer anderen Organisation werden im Text Ihrer Organisation nie erkannt, auch nicht, während Ihre eigenen Regeln noch geladen werden. Zwei Fehler gehen ungeschwärzt durch: ein HTTP-Fehlerrumpf größer als 1 MiB und der Fehler eines Arrow-Flight-Streams, der fehlschlägt, nachdem er zu senden begonnen hat.

Eine föderierte Quelle führt ihre eigenen Logs, die Provisa weder schreibt noch erreicht. Aufzeichnungen einer Quelle über die Anweisungen, die Provisa an sie sendet, sind von dieser Quelle zu schützen.

## Statistik über MCP {: #statistics-over-mcp }

Die MCP-Statistik-Tools (`describe`, `correlate`, `regress`, `compare`, `forecast`) führen das SQL, das ein MCP-Client definiert, in der Rolle des Clients durch die gesteuerte Pipeline, sodass Zeilenregeln, Maskierung und Schwärzung für das gelten, was sie analysieren. Statistik-Tools geben nur Ergebnisse zurück, sodass die Zeilen hinter einer Analyse nie in den Kontext des Modells gelangen. Das ist Datenminimierung standardmäßig.

Die Zugriffskontrolle begrenzt, was KI erfahren kann. Um Identitäten außer ihrer Reichweite zu halten, nennen Sie die Rolle, in der sie handelt, nur in den Beschränkungen von Spalten, die niemanden identifizieren; eine Rolle, die eine Spalte lesen kann, kann sie aggregieren, und Aggregate über kleine Gruppen können dennoch Einzelpersonen identifizieren.

## Abdeckung sensibler Spalten {: #sensitive-column-coverage }

Die View `sensitive_coverage` in der Meta-Domäne listet jede sensible Spalte der Organisation mit dem Fake-Wert und der Syntheseregel, die sie deklariert, und einem Status: `covered`, `no_fake` oder `inadequate`, wenn eine der Angemessenheitsprüfungen von Provisa fehlgeschlagen ist. Die Prüfungen suchen nach einem Fake-Wert, der echte Werte unverändert lässt, einem Fake-Wert, dessen Art nicht zu dem passt, was die Spalte enthält, und einem Fake-Wert oder einer Regel, die den echten Wert einer anderen sensiblen Spalte liest. Ein Data Steward sieht die Spalten ohne Fake-Wert in den Details jeder Umgebung, und eine Test-(fake)-Umgebung verweigert die Auslieferung von Daten, bis jede sensible Spalte einen hat. Die Prüfungen und die View sind unter [Testumgebungen aufbauen](test-data.md#coverage-and-adequacy-checks) beschrieben.

## Prüfung von Ermessensentscheidungen {: #judgments-under-review }

Governance-Entscheidungen beruhen auf Ermessen, und Ermessen kann falsch sein oder veralten, wenn sich die Tatsachen ändern, auf denen es beruhte. Jede Governance-Entscheidung kann ein **Warum** tragen: ein Tag an einem Objekt, der Fake-Wert und die Syntheseregel einer Spalte, ein Maskeneintrag, eine Zeilenregel und eine Schreibeinschränkung. Ein Warum enthält die zugrunde gelegte Begründung, den Zweck, die zitierten benannten Grundlagen und ein Prüfdatum, alles optional. Bei einer Tag-Zuweisung ist die Begründung der eigene `reason` der Zuweisung; bei einer Zeilenregel ist der Zweck ihre erforderliche Beschreibung. Provisa hält fest, wer die Entscheidung getroffen hat, wann und auf welche Profilevidenz hin: den letzten Profillauf der Tabelle und eine Zusammenfassung davon. Es hält dies bei jedem Speichern fest, das die Entscheidung oder ihr Warum ändert. Ein Speichern ohne Warum behält das gespeicherte, und eine Modelldatei trägt jedes Warum in einem `why:`-Block.

**Benannte Grundlagen** sind der Kontext, den die Daten nicht zeigen können: eine Vorschrift, eine Richtlinie, eine Strategie. Eine Entscheidung zitiert sie per ID aus einer kurzen Liste (`/admin/judgments/bases`). Ein Inhaber von `access_config` erklärt eine Grundlage mit einer Notiz für geändert, und jede Entscheidung, die sie zitiert und früher getroffen wurde, gilt sofort als veraltet.

Die Prüfung läuft stündlich für jede Organisation, am Ende jedes Profillaufs für die profilierte Tabelle und sofort, wenn eine Grundlage für geändert erklärt wird. Sie legt ihre Befunde in eine Warteschlange:

| Kategorie | Befund, wenn |
|---|---|
| Falsch | eine Angemessenheitsprüfung des Fake-Werts einer sensiblen Spalte fehlschlägt oder die Syntheseregel einer sensiblen Spalte echte Werte kopiert |
| Durch Daten veraltet | das Profil auf der entschiedenen Spalte gedriftet ist (nach den eigenen Schwellen des Profilers), ihr plausibler Typ, ihre Familie oder ihr Datentyp sich geändert hat, der Tabelle eine Spalte hinzugefügt wurde, die entschiedene Spalte entfernt oder umtypisiert wurde oder der Entscheider kein Mitglied mehr ist |
| Durch Kontext veraltet | eine zitierte Grundlage nach der Entscheidung für geändert erklärt wurde, das Prüfdatum erreicht ist oder das `expires_on` einer Tag-Zuweisung verstrichen ist |
| Unentschieden | eine sensible Spalte keinen Fake-Wert hat oder einer Tabelle mit einem sensiblen Tag oder einem Fake-Wert eine Spalte hinzugefügt wurde |
| Einen Blick wert | ein Quell-Zugangsdatum als Wert statt als Referenz gespeichert ist; die Quelle einer Testumgebung die Verbindung von prod liest; keine Authentifizierung konfiguriert ist; der Bootstrap-Administrator nicht beansprucht ist; ein Listener ohne TLS dient; eine Rolle oder Quelle jede Domäne erreicht; eine abgelaufene Tag-Zuweisung noch gilt |

Die letzte Kategorie wird nur beobachtet. Nichts in der Prüfung verweigert etwas. `GET /admin/judgments/findings` listet die offenen Befunde, die ein Aufrufer sehen darf; ein Befund auf einer sensiblen Spalte erfordert `sensitive_data`, jeder andere `view_governance`. *Bekräftigen* (`POST /admin/judgments/findings/{id}/reaffirm`) hält die Entscheidung erneut mit der heutigen Evidenz fest und erfordert das Recht, das die Entscheidung bearbeitet. Ein Haltungsbefund wird mit einer Notiz verworfen (`.../dismiss`, `access_config`). Ein Befund, den die Prüfung nicht mehr sieht, wird aufgehoben. Als Prüfnachweis verbindet die View `judgment_review` in der ops-Domäne jeden Befund mit dem Warum seiner Entscheidung und wird unter Rollen- und Domänenzugriff abgefragt.

## Ratenbegrenzung {: #rate-limiting }

Limits pro Rolle legen Sie in `provisa.yaml` fest: Anfragen pro Sekunde, gleichzeitige SSE-Abonnements und gleichzeitige Arrow-Flight-Streams. Sie werden an der API geprüft, bevor irgendetwas kompiliert oder ausgeführt wird, und eine Anfrage über dem Limit bekommt HTTP 429 mit einem `Retry-After`-Header.

Abfragen in natürlicher Sprache (`POST /query/nl`) haben ein eigenes Limit, `nl.rate_limit`, in Anfragen pro Minute und Rolle. Eine Anfrage darüber wird abgewiesen, bevor ein LLM-Aufruf erfolgt.

Die Zähler liegen als gleitende Fenster in Redis (`cache.redis_url`), ohne Zustand pro Instanz, sodass ein Limit gilt, gleich wie viele Provisa-Instanzen Sie betreiben.

## Limit für Abfragekomplexität {: #query-complexity-limit }

Ein Ratenlimit begrenzt, wie viele Anfragen eine Rolle sendet. Das Komplexitätslimit begrenzt, was eine Anweisung verlangen darf.

Jede Anweisung hat einen Komplexitätswert: die Relationen, die sie liest, ihre Joins, die Spalten, die sie auswählt (ein `*` zählt als die Spalten, für die es steht), und die in ihr verschachtelten Abfragen. Eine aus einer Remote-API-Quelle (OpenAPI, Remote-GraphQL, Remote-gRPC) gelesene Relation zählt 10, weil jeder Lesevorgang ein Budget verbraucht, das das entfernte System für alle Nutzer dieser Quelle festlegt.

Das Limit ist `max_query_complexity` im `rate_limit` einer Rolle. Die orgweite Einstellung `limits.max_query_complexity` ist eine Obergrenze für jede Rolle. Eine Rolle darf ein niedrigeres Limit setzen, ein höheres hat keine Wirkung. Keines von beiden ist standardmäßig gesetzt.

```yaml
roles:
  - id: analyst
    rate_limit:
      max_query_complexity: 200
```

Der Wert wird gemessen, nachdem eine Anfrage geparst und bevor sie reguliert oder ausgeführt wird, sodass ein Limit auf jeder Schnittstelle gilt, über die eine Anweisung kommen kann: GraphQL, SQL über HTTP, pgwire, Arrow Flight, gRPC, Cypher, JSON:API und MCP. Eine Anweisung über dem Limit wird mit ihrem Wert, dem Limit und dem, was sie verlangt hat, abgelehnt. HTTP-Schnittstellen antworten mit 413. Die Ablehnung wird als Richtlinienverweigerung erfasst.

## Authentifizierung {: #authentication }

Austauschbare Auth-Provider:

| Provider | Credential | Einsatzfall |
| ---------- | ----------- | ---------- |
| `none` | Header X-Provisa-Role | Nur Entwicklung |
| `basic` | Lokale Konten (bcrypt) + Sitzungs-JWT | Eigenständige Deployments |
| `firebase` | Firebase-ID-Token | Produktion |
| `keycloak` | Keycloak-JWT | Unternehmen |
| `oauth` / `oidc` | OIDC-JWT | PingFed, Okta, Azure AD, Auth0 |
| `ldap` | Verzeichnis-Benutzername und -Passwort (LDAP oder Active Directory) | Unternehmensverzeichnisse |
| `saml` | Signierte SAML-2.0-Assertion, dann ein Sitzungs-JWT | Unternehmensweites Single Sign-on |
| `simple` | bcrypt + JWT | Tests |

`ldap` meldet einen Benutzer per Search-then-Bind an: Provisa bindet als Service-Konto, findet den einen Eintrag, den der Benutzername benennt, und bindet dann als dieser Eintrag mit dem vorgelegten Passwort, sodass das Verzeichnis es prüft. Die Gruppen des Benutzers werden zu seinen Rollen. Das Konto und seine Gruppen werden bei jeder Rückkehr eines Sitzungs-Tokens neu gelesen, sodass ein aus dem Verzeichnis oder aus einer Gruppe entfernter Benutzer diesen Zugriff verliert, bevor das Token abläuft. `ldaps://` und StartTLS werden beide unterstützt.

`saml` ist SP-initiiertes Web Browser SSO. Die XML-Signatur der Response wird gegen die Metadaten des Identity Providers geprüft, und Claims werden nur aus dem signierten Element gelesen. Issuer, Audience, die ACS-URL, Ablauf und `InResponseTo` werden alle geprüft. Unaufgeforderte (IdP-initiierte) Responses, verschlüsselte Assertions, Dokumente mit DOCTYPE, mehrere Assertions und SHA-1-Signaturen werden abgelehnt. Eine SAML-Sitzung wird nicht erneut beim Identity Provider geprüft: Ein dort entfernter Benutzer behält den Zugriff, bis das Sitzungs-Token abläuft.

Rollenzuordnung: Identitäts-Claims → Provisa-Rolle über konfigurierbare Regeln. Das Feld `assignments_source` steuert, woher Rollenzuweisungen kommen: `claims` liest sie aus den Claims des JWT (Standard), `provisa` liest sie aus dem internen Zuweisungsspeicher von Provisa. Ein mandantenfähiges Deployment (`multitenancy: true`) vergibt Rollen selbst, pro Org, und muss daher `assignments_source: provisa` nutzen. Mit `claims` startet es nicht, und eine Einstellungsänderung, die diese Kombination ergäbe, wird abgelehnt. Ein Deployment mit einem Mandanten darf beides nutzen.

Ein in `provisa.yaml` konfigurierter Superuser (Benutzername plus ein Passwort aus einem Umgebungs-Secret) erhält immer die Admin-Rolle und alle Capabilities, unabhängig vom konfigurierten Provider, ein Bootstrap-Pfad für die Ersteinrichtung.

### Wann eine Änderung greift {: #when-a-change-takes-hold }

Das Entziehen einer Rollenzuweisung, einer Mitgliedschaft, eines Kontos oder eines persönlichen Zugriffstokens gilt für jede neue Anfrage innerhalb von 5 Sekunden nach dem Speichern. Dasselbe gilt für eine Änderung, die Zugriff gewährt. Das ist auf jeder Oberfläche, jedem Worker und jeder Instanz gleich, und keine Einstellung ändert es.

- **Bereits laufende Anfragen** enden mit den Rechten, mit denen sie begonnen haben.
- **Offene pgwire- und Bolt-Verbindungen** werden vor jeder Anweisung geprüft. Eine Verbindung, deren Rollen sich geändert haben, läuft mit den Rollen weiter, die ihr Benutzer jetzt hält, und behält ihre vorbereiteten Anweisungen. Ein Ergebnis oder ein Cursor, den sie noch las, endet mit einem Fehler, der das sagt; führen Sie die Anweisung erneut aus. Eine Verbindung, deren Konto, Token, Mitgliedschaft oder benannte Rolle nicht mehr besteht, wird mit „not permitted“ geschlossen.
- **Ein in Teilen abgerufenes Ergebnis** wird erneut geprüft, wenn eine spätere Anfrage weitere Zeilen anfordert (ein pgwire-`Execute` nach einem `Sync`, ein `FETCH` aus einem Cursor).
- **Laufende Subscriptions und Kafka-Sinks** prüfen den Zugriff ihres Eigentümers alle 30 Sekunden.
- **Ein Worker, der die Control Plane** 5 Sekunden lang nicht erreicht, lehnt Anfragen ab, bis er sie erreicht. Einer offenen Verbindung wird gesagt, dass sie es erneut versuchen soll, und sie bleibt offen. Dasselbe wird ihr gesagt, solange ihr Worker eine eben erst angelegte Rolle lädt.
- **Eine Zuweisung oder ein Token mit Ablaufzeit** endet genau zu diesem Zeitpunkt. Eine offene pgwire- oder Bolt-Verbindung, die sich mit einem Token angemeldet hat (einem persönlichen Zugriffstoken, einem Provisa-Sitzungstoken oder dem eines Identitätsanbieters), wird bei ihrer nächsten Anweisung nach Ablauf des Tokens geschlossen, und der Fehler sagt, dass es abgelaufen ist. Ein Passwort läuft nicht ab.

Die Definition einer Rolle selbst und ihre Zeilenfilter gehören zum Modell. Eine Änderung daran gilt, wenn jeder Worker das Modell lädt, innerhalb des [Neuladeintervalls für Einstellungen](environments.md#changing-the-model-of-a-running-server).

Konten bei einem externen Identitätsanbieter gehören diesem Anbieter. Wird eines dort deaktiviert, scheitert die nächste Anmeldung. Was mit einer bereits offenen pgwire- oder Bolt-Verbindung geschieht, hängt davon ab, ob Provisa den Anbieter erneut fragen kann:

- **LDAP- und Firebase-Konten sowie Gruppen aus `auth.directory`** werden von der ersten Anweisung erneut gelesen, sobald seit dem letzten Lesen 5 Sekunden vergangen sind. Die Verbindung hält dann, was eine neue Anmeldung erhalten würde: ihre Rollen, Berechtigungslisten und Attribute. Wurde das Konto entfernt oder deaktiviert, wird die Verbindung geschlossen. Bei LDAP liest Provisa aus dem Eintrag des Kontos, ob es deaktiviert ist: `userAccountControl` in Active Directory (`msDS-UserAccountDisabled` in dessen Lightweight Directory Services), `nsAccountLock` in 389 Directory Server und FreeIPA, `pwdAccountLockedTime` mit dem Wert `000001010000Z` in OpenLDAP und `loginDisabled` in eDirectory. Das Service-Konto muss dieses Attribut lesen können; solange es in Active Directory `userAccountControl` nicht lesen kann, werden die Anweisungen einer Verbindung abgelehnt, ebenso jede Anfrage einer Browsersitzung (HTTP 503). Ein Konto, das abgelaufen ist oder nach falschen Passwörtern für eine Zeit gesperrt ist, wird bei seiner nächsten Anmeldung abgelehnt und behält die Verbindungen, die es hat.
- **Ein Firebase-Token mit einem Claim, den das Konto nicht oder mit einem anderen Wert hat,** schließt die Verbindung, und der Fehler sagt, dass man sich erneut anmelden soll. Das gilt für benutzerdefinierte Claims und für das Profil: Name, E-Mail-Adresse und ob sie verifiziert ist, Bild und Telefonnummer. Wer einen Claim am Konto oder den eigenen Namen oder die eigene Adresse ändert, muss sich daher erneut anmelden. Legen Sie Rollen, Listen und Attribute in den [benutzerdefinierten Claims des Kontos](sources.md#authentication) ab.
- **Andere OIDC-, OAuth- und SAML-Anmeldungen** können nicht erneut abgefragt werden. Eine Verbindung oder ein Sitzungstoken funktioniert, bis das zugehörige Token abläuft. Um beides früher zu beenden, entfernen Sie in Provisa die Mitgliedschaft oder die Zuweisungen des Benutzers.

### Oberflächen und Anmeldedaten {: #surfaces-and-credentials }

Jede Oberfläche meldet Aufrufer über denselben Provider an, sodass ein Credential, das auf einer funktioniert, auf allen funktioniert, wo immer das Protokoll Platz dafür hat.

| Oberfläche | Passwort | Provider-Token | Personal Access Token | Client-Zertifikat (mTLS) |
| --------- | ---------- | ---------------- | ----------------------- | --------------------------- |
| HTTP (REST, JSON:API, GraphQL) | `Authorization: Basic` | `Authorization: Bearer` | `Authorization: Bearer` | über einen terminierenden Proxy |
| pgwire | Passwortfeld (Klartext oder SCRAM) | Passwortfeld, OIDC-Deployments | Passwortfeld | ja |
| Bolt | Schema `basic` | Schema `bearer` | Schema `bearer` | ja |
| Arrow Flight | — | `token` in der Ticket-Payload; Aufruf-Header `authorization: Bearer` bei `list_flights`, `get_flight_info`, `get_schema` und jedem Flight-SQL-Aufruf; der Handshake nimmt keine Anmeldedaten entgegen | dasselbe | ja |
| gRPC | — | Metadaten `authorization` | Metadaten `authorization` | ja |
| Airport (DuckDB-Erweiterung `airport`, Opt-in) | — | `authorization: Bearer` (das `auth_token` des Secrets) | dasselbe | — |
| MCP | — | `Authorization: Bearer` | `Authorization: Bearer` | über einen terminierenden Proxy |

Die DuckDB-Erweiterung `airport` kann nur das Bearer-`auth_token` ihres Secrets senden. Ein DuckDB-Client trägt dort ein Provider-Token oder ein Personal Access Token ein und handelt als die Rolle, zu der seine Identität aufgelöst wird. Jeder Client, der Aufruf-Header setzen kann, darf in `x-provisa-role` eine seiner Rollen oder eine kommagetrennte Menge davon anfordern.

Jede Oberfläche sagt Ihnen, welche Art von Ablehnung Sie bekommen haben. Ein fehlendes, abgelehntes oder unbrauchbares Credential ist eine Authentifizierungsablehnung: HTTP 401, gRPC `UNAUTHENTICATED`, Arrow Flight und Airport `Unauthenticated`. Ein gültiges Credential, das als eine Rolle handeln will, die seine Identität nicht hat, ist eine Autorisierungsablehnung und nennt die Rolle: HTTP 403, gRPC `PERMISSION_DENIED`, Arrow Flight und Airport `Unauthorized`. Eine Ausnahme kommt aus der Arrow-Client-Bibliothek, nicht vom Server. Wird `get_schema` von Flight abgelehnt, sieht ein Python-Client einen allgemeinen Arrow-Fehler, der den Grund des Servers trägt, aber nicht die Art; `list_flights`, `get_flight_info` und `do_get` liefern die Art mit.

Ein `—` in der Tabelle bedeutet, dass das Protokoll kein Benutzernamenfeld hat, mit dem sich ein Passwort koppeln ließe; die Token-Formen decken es ab. pgwire ist der umgekehrte Fall. Sein Startpaket hat ein einziges Secret-Feld und kein Schema, also entscheidet das Secret selbst über die Methode: Ein Personal Access Token wird an seinem Präfix erkannt, das Secret wird als Bearer-Token gelesen, wenn der konfigurierte Provider Tokens ausgibt, und alles andere ist ein Passwort. Diese Wahl fällt einmal, und ein Credential, das der gewählte Validator ablehnt, wird nicht gegen einen anderen geprüft.

### Personal Access Tokens {: #personal-access-tokens }

Ein Personal Access Token ist ein langlebiges Bearer-Secret, das Sie für einen Client erzeugen, der kein interaktives Login schafft: ein Skript, ein BI-Tool, einen Treiber. Es trägt seine eigene Organisation und seine Scopes, die Rollen, als die es handeln darf, und jede Oberfläche prüft es mit demselben Validator, sodass keine Oberfläche wissen muss, was es ist. Es handelt nur als ein Scope, den sein Eigentümer noch hält: Ist keine Rolle genannt, handelt es als die erste davon, und die Nennung jeder anderen Rolle wird abgelehnt wie bei jeder nicht gehaltenen Rolle.

Auf der Leitung ist es `provisa_pat_`, gefolgt von 43 URL-sicheren Base64-Zeichen. Das Präfix leitet ein vorgelegtes Secret an den Token-Speicher statt an den Identitätsanbieter, und es macht ein geleaktes Token in Logs und Repositories leicht auffindbar.

Gespeichert wird nur der SHA-256 des Secrets. Sie sehen das Secret einmal, beim Erstellen, und danach lässt es sich nicht wiederherstellen; die Liste Ihrer Tokens zeigt ein Anzeigepräfix und Zeitpunkte, nie ein funktionierendes Credential. Ihre eigenen Tokens erstellen, auflisten und widerrufen Sie mit `POST /auth/tokens`, `GET /auth/tokens` und `DELETE /auth/tokens/{token_hash}` oder im Token-Bereich Ihres Profils in der Admin-Oberfläche.

Ein gültiges Token wird zum Konto seines Besitzers aufgelöst, mit Benutzer-ID, E-Mail und Anzeigename, sodass ein Audit-Eintrag oder Nutzungsbericht unter einem Token die Person nennt und nicht das Credential. Welches ihrer Tokens gehandelt hat, wird getrennt festgehalten, in `raw_claims["token_name"]`. Ein Token kann ein Ablaufdatum tragen, nach dem es abgelehnt wird, und das Entfernen der Mitgliedschaft eines Benutzers widerruft seine Tokens mit.

Mit einem externen Identitätsanbieter richtet sich ein Token auch nach der Anmeldung seines Besitzers. Bei LDAP und Firebase liest Provisa das Konto erneut, wenn das Token verwendet wird. Ist bei Firebase seit der letzten Anmeldung ein Eintrag zu den Berechtigungslisten des Kontos hinzugekommen, wird das Token abgelehnt, bis sich sein Besitzer erneut anmeldet. OIDC, OAuth, Keycloak und SAML können nicht abgefragt werden, daher verwendet das Token die Rollen und Berechtigungslisten der letzten Anmeldung seines Besitzers. Sobald diese Anmeldung abläuft, wird das Token abgelehnt, bis sich der Besitzer erneut anmeldet, was ein unbeaufsichtigtes Skript anhalten kann. Um das zu vermeiden, lassen Sie Provisa die Rollen halten (`assignments_source: provisa`), lassen Sie Berechtigungslisten aus der Anmeldung weg und prüfen Sie, dass das Token des Anbieters seinen Ausstellungszeitpunkt trägt (`iat`). Das Token funktioniert dann, bis es abläuft oder widerrufen wird oder sein Besitzer die Rolle verliert.

**Upgrade von 0.1.0-alpha.521 oder früher.** Diese Versionen haben Anmeldungen nicht aufgezeichnet. Nach dem Upgrade wird ein Token, dessen Besitzer sein Konto bei einem externen Identitätsanbieter hat, abgelehnt, bis dieser Besitzer sich einmal anmeldet. Bitten Sie die Besitzer von Tokens, sich anzumelden, bevor ihre Skripte das nächste Mal laufen.

### SCRAM-SHA-256 auf pgwire {: #scram-sha-256-on-pgwire }

Unter dem Provider `basic` lässt `auth.scram: true` pgwire SASL (Authentifizierungscode 10) mit dem Mechanismus `SCRAM-SHA-256` anbieten, sodass ein Passwort nachgewiesen statt gesendet wird. Channel Binding (`SCRAM-SHA-256-PLUS`) wird nicht angeboten.

SCRAM braucht einen Verifier nach RFC 5802, der sich nicht aus einem bcrypt-Hash ableiten lässt. Ein Verifier wird immer dann geschrieben, wenn ein Passwort im Klartext durchläuft (Registrierung, Anmeldung, Passwortänderung, Admin-Zurücksetzung), sodass ein Deployment, das SCRAM einschaltet, Verifier sammelt, wenn sich seine Benutzer das nächste Mal authentifizieren, und die erste SCRAM-Verbindung jedes Benutzers auf seine nächste Passworteingabe folgt. Einem Benutzer ohne Verifier wird mit einem Schein-Austausch geantwortet, der von einem echten nicht zu unterscheiden ist, sodass die Leitung nicht verrät, wer schon umgestellt ist.

### Mutual TLS {: #mutual-tls }

Die Prüfung des Client-Zertifikats verlegt die erste Prüfung in den TLS-Handshake, sodass ein Aufrufer ohne ein von der CA des Deployments signiertes Zertifikat die Credential-Schicht nie erreicht. Sie ist auf pgwire, Bolt, gRPC und Arrow Flight verfügbar, den vier Transporten, die ihr eigenes TLS terminieren.

| Variable | Bedeutung |
| ---------- | --------- |
| `PROVISA_MTLS_CLIENT_CA` | PEM-Bundle der CA(s), die Client-Zertifikate signieren dürfen |
| `PROVISA_MTLS_MODE` | `required` (Standard, sobald eine CA gesetzt ist) oder `optional` |
| `PROVISA_MTLS_BIND_PRINCIPAL` | Wenn true, muss der Common Name des Zertifikats dem Benutzernamen entsprechen, als der sich die Verbindung dann authentifiziert |

Protokollspezifische Überschreibungen folgen derselben Benennung wie die TLS-Einstellungen. Nichts wird abgeleitet. Ein ohne CA gesetzter Modus verweigert den Start, und ein unbekannter Modus verweigert den Start, statt als sicherster Nachbar gelesen zu werden. Ein Deployment, das glaubt, Client-Zertifikate zu verlangen, es aber nicht tut, ist schlechter dran als eines, das nicht startet.

### TLS-Versionen {: #tls-versions }

Jeder Listener, den Provisa terminiert (die HTTP-API und die UI, pgwire, Bolt, MCP, gRPC und Arrow Flight), akzeptiert TLS 1.2 und TLS 1.3 und lehnt TLS 1.0 und 1.1 ab. Provisa legt weder eine Protokollversion noch eine Cipher-Liste selbst fest. Die pgwire- und Bolt-Listener verwenden die `ssl`-Server-Standards von Python (Minimum TLS 1.2). gRPC und Arrow Flight verwenden die Standards von gRPC (Minimum TLS 1.2). Die Versionen sind nicht konfigurierbar.

**TLS-1.2-Clients des HTTP-Listeners.** Die HTTP-API und die UI werden von einem kompilierten Listener bedient. Er akzeptiert einen TLS-1.2-Client, der eine ECDHE-Suite mit AES-GCM oder ChaCha20-Poly1305 anbietet, und lehnt einen ab, der nur DHE- oder CBC-Cipher-Suites anbietet. TLS-1.3-Clients sind nicht betroffen, ebenso wenig die anderen Listener. Unter Windows verwendet auch der HTTP-Listener die `ssl`-Standards von Python.

### Anmelde-Drosselung {: #login-throttling }

Passwortraten ist protokollunabhängig, weil dasselbe Konto über HTTP, pgwire und Bolt bearbeitet werden kann. Der Zähler liegt daher auf der Credential-Validierungsschicht, nicht auf einer einzelnen Oberfläche, sodass eine irgendwo verdiente Sperre überall durchgesetzt wird.

Sie ist standardmäßig an (fünf Fehlschläge in fünf Minuten sperren das Subjekt für fünfzehn Minuten) und wird unter `auth.login_throttle` eingestellt. Ein gesperrtes Subjekt wird abgelehnt, bevor das Credential überhaupt geprüft wird, und eine erfolgreiche Authentifizierung löscht die Historie dieses Subjekts.

Der Schlüssel ist der Principal, den das Protokoll trägt. Eine reine Bearer-Oberfläche trägt keinen Principal, daher ist der Schlüssel ein Digest des Credentials selbst; das verhindert, dass ein schlechtes Token unbegrenzt wiederholt wird. Der Speicher ist pro Prozess, daher erlaubt ein Deployment mit mehreren API-Workern bis zu `max_attempts` pro Worker. Die Drosselung bremst das Raten, sie ist kein verteiltes Kontingent.

### Rollen-Sondierung {: #role-probing }

Das Nennen einer Rolle, die der Aufrufer nicht hält, wird auf jeder Oberfläche als erkanntes Sicherheitsereignis hoher Schwere behandelt: der HTTP-API, MCP, pgwire, Bolt, Arrow Flight, dem Airport-Flight-Dienst und gRPC. Ein legitimer Client nennt die Rollen, die ihm gegeben wurden; einer, der eine andere nennt, ist entweder fehlerhaft oder sondiert.

Die Anfrage wird abgelehnt. Der Aufrufer erfährt nur „not permitted“, nichts darüber, ob die Rolle existiert, und die Verbindung oder Sitzung endet, wo es eine gibt: die pgwire-Verbindung, die Bolt-Sitzung, der gRPC-Aufruf, die MCP-Sitzung. Die Ausnahme ist die HTTP-API mit allen Anmeldedaten außer einem persönlichen Zugriffstoken, weil der Browser dort seine Sitzung oder das Token seines Identitätsanbieters vorlegt, daher nennt die Ablehnung weiterhin die Rolle.

Was sonst geschieht, hängt von Anmeldedaten und Transport ab:

| Anmeldedaten | Transport | Gesperrt |
|---|---|---|
| Das Token eines Demo-Sandbox-Besuchers | die HTTP-API | nichts |
| Persönliches Zugriffstoken | jeder | das Token |
| Von einem externen Identitätsanbieter signiertes Token | MCP, pgwire, Bolt, Flight, gRPC | der Token-Zugriff des Prinzipals auf die Organisation |
| Von einem externen Identitätsanbieter signiertes Token | die HTTP-API | nichts |
| Eine Sitzung oder ein Passwort, das dieses Deployment selbst prüft | jeder | nichts |
| Eine lokale MCP-Sitzung (kein Bearer) | MCP | nichts; das Ereignis geht in das Protokoll des Betreibers |

Die HTTP-API ist die Ausnahme, weil der Browser dasselbe Bearer-Token vorlegt wie ein API-Client, sodass der Server sie nicht unterscheiden kann, und ein Tab, der noch eine Rolle nennt, die der Benutzer inzwischen verloren hat (nachdem ein Administrator seine Rollen geändert hat oder nach einem Organisationswechsel), alltäglich ist. MCP und die anderen Transporte sind nie eine Browser-Sitzung. Dort wird das Ereignis wie jedes andere abgelehnt, aufgezeichnet und gemeldet; nur die Sperre entfällt. Das Token eines Demo-Sandbox-Besuchers ist ein persönliches Zugriffstoken, aber die einzige Anmeldung des Browser-Tabs des Besuchers; auf der HTTP-API wird es daher wie eine Sitzung behandelt: abgelehnt und protokolliert, nie gesperrt.

Ein gesperrtes Token wird wie ein widerrufenes abgelehnt. Ein Prinzipal, dessen Token-Zugriff gesperrt ist, wird in dieser Organisation auf MCP, pgwire, Bolt, Flight und gRPC abgelehnt und kann sich weiterhin in der UI anmelden. Nur ein Administrator hebt eine Sperre auf; nichts hebt sie nach Zeitablauf auf. Team → Gesperrter Zugriff listet jede Sperre mit dem Ereignis dahinter und hebt sie auf (`GET /admin/orgs/{org}/suspensions`, `POST /admin/orgs/{org}/suspensions/lift`).

Jedes Ereignis wird in das Administrationsprotokoll der Organisation geschrieben (Aktion `security.role_probe`), mit dem Prinzipal, der Kennung der Anmeldedaten, der Client-Adresse, dem Transport, dem Endpunkt oder Werkzeug, der genannten Rolle, den gehaltenen Rollen, der Zeit und den Kennungen der jüngsten geprüften Anweisungen des Prinzipals. Ihr Text bleibt im Abfrage-Auditprotokoll und wird mit dem Recht `view_governance` gelesen.

Die Administratoren der Organisation erhalten eine E-Mail, wo das Deployment E-Mails versendet. Das Ereignis wird außerdem als JSON an den Sicherheits-Webhook des Betreibers gesendet, wenn `security.webhook_url` gesetzt ist. Was die Organisation verlässt, nennt den Prinzipal, die Kennung der Anmeldedaten, den Transport, den Endpunkt, die genannte Rolle, die Zeit und die Schwere, mit einem Link zur Administrationsansicht; es enthält keine Anweisung und keine gehaltene Rolle. Eine Meldung, die nicht zugestellt werden kann, wird protokolliert und macht die Ablehnung oder die Sperre nie rückgängig.

### Die Org benennen {: #naming-the-org }

Unter Mandantenfähigkeit nennt jede Anfrage die Org, für die sie ist. Genau einer Org anzugehören benennt sie nicht: Eine Anfrage, die keine nennt, wird abgelehnt, und die Ablehnung sagt, was zu senden ist. Jede Oberfläche nennt eine Org so:

| Oberfläche | Wie ein Client die Org nennt |
| ------- | -------------------------- |
| HTTP (UI, REST, GraphQL) | Der eigene Hostname der Org, `acme.provisa.dev`, oder der Header `X-Org-Provisa` auf dem Control-Plane-Host |
| pgwire | Der Datenbankname (`psql -d acme`, das Datenbankfeld eines BI-Tools) oder der eigene Hostname der Org, über TLS gewählt |
| Bolt | Der Datenbankname, `<org>.provisa_<role>` (oder `<org>.provisa_ops_<role>`), oder der eigene Hostname der Org, über TLS gewählt |
| Arrow Flight | `"org"` im Ticket |
| gRPC | Der Metadaten-Header `x-provisa-org` |
| MCP (HTTP-Transport) | Der eigene Hostname der Org oder der Header `X-Org-Provisa` |
| Python-Client | `org=` bei `ProvisaClient`, `connect()` und `adbc_connect()`; `?org=` in einer SQLAlchemy-URL |

Ein pgwire-Client, der einen Hostnamen über TLS wählt, sendet ihn im TLS-ClientHello, und Provisa liest die Org daraus. Nennen Hostname und Datenbankname beide eine Org und unterscheiden sich, wird die Verbindung abgelehnt; keiner wird bevorzugt. Der Datenbankname `provisa`, der Standard, nennt keine Org, und ein mit einer Org verbundenes BI-Tool zeigt
diese Org als seine Datenbank. Auf Bolt listet `SHOW DATABASES` ein `<org>.provisa_<role>` pro Org, der der
Benutzer angehört; ein bloßes `provisa_<role>` wird unter Mandantenfähigkeit abgelehnt, und eine Sitzung bleibt in der
Org, die sie zuerst genannt hat.

Ein Name ist eine Anfrage, keine Freigabe. Er erreicht überall denselben Resolver, der eine Org ablehnt, in der der authentifizierte Principal weder Mitglied ist noch das orgübergreifende Recht hält.

Ein Personal Access Token wird für eine Org ausgestellt und nennt sie selbst. Es öffnet nur diese Org: Eine Anfrage, die eine andere Org nennt, wird abgelehnt, auch wenn der Eigentümer des Tokens beiden angehört.

Ein Deployment mit einem Mandanten hat keine Org zu benennen. Keine Oberfläche liest dort einen Hostnamen, einen Datenbanknamen oder einen Header dafür.

## Secrets über Organisationen hinweg {: #secrets-across-organizations }

Die Secrets einer Organisation werden nur von dieser Organisation gelesen. Im eigenen Speicher von Provisa wird jedes Secret unter seiner Organisation gehalten. In einem zentralen Dienst (Vault, AWS Secrets Manager, GCP Secret Manager, Azure Key Vault) auf einem Deployment mit vielen Organisationen erfolgt jeder Lesevorgang innerhalb des Präfixes der lesenden Organisation, und eine Referenz, die es verlassen würde, wird abgelehnt. Die Präfixe und die Schritte, bestehende Secrets darunter zu verschieben, stehen unter [Secrets](secrets.md#one-organizations-secrets-in-a-central-service).

## Telemetrie über Organisationen hinweg {: #telemetry-across-organizations }

Auf einem Deployment, das sich viele Organisationen teilen, sind die Betriebssignale (`"ops"."traces"` und auf der Trino-Engine die Metriken und Logs daneben) ein Store, in den die Arbeit jeder Organisation einfließt. Jeder Span hält die Organisation fest, für die er gestartet wurde, gespeichert als `tenant_id`, und jeder Lesezugriff auf die Signale liefert nur die Zeilen der lesenden Organisation, unabhängig von der Rolle. Ein Span, der außerhalb der Arbeit einer Organisation gestartet wurde (etwa der Start des Servers), gehört keiner und wird von keiner gelesen. Der Plattformadministrator hat in keiner Organisation Datenzugriff und liest keine davon über Provisa.

Die Betriebssignale werden auf beiden Engines unbegrenzt aufbewahrt, wie das Audit-Log: Die Kompaktierung schreibt die Dateien, in denen sie liegen, neu und entfernt keine ihrer Zeilen. Auf Trino sind sie die Iceberg-Tabellen des Katalogs `otel`. Auf einer nativen Engine (DuckDB) legt der Server seine eigenen Trace-Datensätze als Parquet-Dateien in seinem Telemetrie-Ordner ab, und die Engine liest sie unter demselben Namen, `"ops"."traces"`, mit der Refresh-Lineage-Sicht `"ops"."mv_refresh_lineage"` darüber; beide werden nach derselben Regel pro Organisation gelesen.

Die Signale liegen in ihrem Store im Klartext. Eine Workload, die mehr als eine Grenze pro Organisation innerhalb eines Deployments braucht, läuft auf einem dedizierten Deployment; eine hochsensible oder regulierte wird selbst gehostet.

## Hintergrundarbeit über Organisationen hinweg {: #background-work-across-organizations }

Ein Prozess, der viele Organisationen bedient, führt die Hintergrundarbeit jeder Organisation als diese Organisation aus. Die Änderungsverarbeitung jeder Organisation (die Ereignisschleife, die Quelländerungen landet und die Views darüber aktualisiert), ihre Replica-Builds und die Tabellen-Trigger, die sie auslösen, gehören zu ihrer eigenen Runtime: Eine Änderung wird vom Job ihrer eigenen Organisation verarbeitet, liest ihre Quelle mit Adresse und Zugangsdaten dieser Organisation und schreibt in deren Speicher. Jede Umgebung einer Organisation hält ihren eigenen PostgreSQL-Slot für logische Replikation samt Publication, benannt nach Organisation, Umgebung und Quelle, sodass zwei Organisationen, die eine Quelle auf derselben Datenbank gleich benennen, jeweils ihre eigenen Änderungen lesen.

## Datenresidenz {: #data-residency }

In einem Deployment mit Regionen kann eine Tabelle eine Region als ihre Heimat nennen; ihre personenbezogenen Daten werden dort gespeichert und verarbeitet.

- Nur die Heimatregion baut und aktualisiert die Replica der Tabelle. Jede andere Region liest diese Replica an Ort und Stelle, wobei die Zeilen- und Spaltenregeln des Lesers in der Heimatregion angewendet werden, sodass sie nur verlässt, was der Leser sehen darf.
- Eine Heimatregion, deren Replica nicht gebaut ist oder deren Speicher nicht erreichbar sind, verweigert das Lesen (`query.home_region_unavailable`). Die Quelle wird nie stattdessen live aus einer anderen Region gelesen.
- Ein Entwurf wird nur dort in der Vorschau gezeigt, wo er lebt. Eine Entwurfstabelle, die eine Region nennt, wird für die Vorschau ihres Stewards nur auf den Knoten dieser Region gelesen und anderswo verweigert; die Kopie, die die Vorschau landet, wird dort für die Freigabe aufbewahrt. Eine Kopie, die irgendeine Region von einer Tabelle hält (Entwurf oder veröffentlicht), deren Heimat nun eine andere Region ist, wird stillgelegt und dann gelöscht.
- Die Region einer Tabelle zu setzen, zu ändern oder zu entfernen erfordert das Recht `data_residency` für die beteiligten Regionen, zusätzlich zum Besitz der Tabelle über ihre Domäne. Ein Umzug kann über den Entwurf laufen, sodass die Tabelle dazwischen nirgends bereitgestellt wird.

Zeilen- und Spaltenregeln auf der Region des antwortenden Knotens (`current_setting('provisa.region')`) und auf dem Attribut `region` der Mitglieder entscheiden, was zwischen Regionen übertragen wird. [Regionen](regions.md) beschreibt Regionen, Homing und diese Regeln vollständig.

## Deployment-Härtung {: #deployment-hardening }

### Store-Anmeldedaten und wo die Stores lauschen {: #store-credentials-and-where-the-stores-listen }

Die gebündelten Stores haben keine Standard-Anmeldedaten. Der PostgreSQL-Modell-Store, Redis, MinIO, das Admin-Konto von Grafana und das gemeinsame Secret des Trino-Clusters erhalten jeweils einen für das Deployment generierten Wert:

- Die Launcher (`provisa start`, die Desktop- und Server-Installer) generieren sie einmal und legen sie in `~/.provisa/store-credentials.env` ab (Modus 600). Ein bereits in der Umgebung vorhandener Wert wird unverändert verwendet, und ein sekundärer Node, der die Stores des primären nutzt, verweigert den Start ohne die des primären.
- Die Terraform-Module generieren sie mit `random_password` und geben jedem Node dieselben Werte. Sie liegen im Terraform-State, schützen Sie den State daher wie die Passwörter.
- Das Helm-Chart setzt keine. Es verlangt ein von Ihnen erstelltes Secret, benannt durch `credentials.existingSecret`, mit `pg-password`, `source-pg-password` (das Passwort von `provisa_source`, dem Login, mit dem sich die PostgreSQL-Quellen des Charts anmelden), `redis-password`, `minio-access-key`, `minio-secret-key`, `grafana-admin-password` und `trino-shared-secret`.

Redis verlangt sein Passwort, und das Passwort der PostgreSQL-Rolle wird bei jedem Start erneut gesetzt, sodass ein früher angelegtes Volume dem aktuellen Passwort des Deployments folgt. Die Stores, die Föderations-Engine und die Telemetrie-Dienste veröffentlichen ihre Ports auf einer Adresse, `PROVISA_STORE_BIND_IP`: `127.0.0.1` auf einem eigenständigen Node oder die private Adresse des primären, wenn sich Sekundäre mit ihm verbinden. Das Admin-Konto von Grafana erhält das generierte Passwort; der Compose-Stack lässt anonyme Besucher Dashboards ansehen, das Helm-Chart lässt keinen anonymen Besucher zu.

### Transportverschlüsselung {: #transport-encryption }

Jeder Listener, den Provisa beendet, bedient TLS (siehe [TLS-Versionen](#tls-versions)). Ein Server-Node verwendet das Zertifikat in `PROVISA_TLS_CERT`/`PROVISA_TLS_KEY` oder generiert ein selbstsigniertes. Das Helm-Chart bedient standardmäßig TLS (`tls.enabled: true`) aus dem `kubernetes.io/tls`-Secret, das `tls.secretName` benennt.

### Das eingebettete PostgreSQL {: #the-embedded-postgresql }

Die Desktop- und nativen Tiers betreiben PostgreSQL eingebettet. Unter macOS und Linux lauscht es auf einem Unix-Socket in seinem Datenverzeichnis (Modus 700), den nur das Konto erreicht, dem das Verzeichnis gehört. Über TCP (Windows, wo es auf 127.0.0.1 lauscht) muss jede Verbindung ein Passwort angeben, das für das Datenverzeichnis generiert wurde und darin liegt (`provisa.password`, Modus 600). Es wird nie als root gestartet.

### Die Föderations-Engine (Trino) {: #the-federation-engine-trino }

- **Zwischen Nodes.** Ein Koordinator und seine Worker authentifizieren sich gegenseitig mit dem generierten gemeinsamen Secret des Deployments (`internal-communication.shared-secret`). Ihren Datenverkehr zu verschlüsseln ist eine Option des Betreibers, standardmäßig aus. Solange sie aus ist, bleibt dieser Datenverkehr im privaten Netz oder Cluster des Deployments. Schalten Sie sie ein, wo eine Compliance- oder Zero-Trust-Vorgabe Verschlüsselung innerhalb des Deployments verlangt. Trino dokumentiert, dass sie Shuffle-lastige Abfragen (verteilte Joins, Aggregationen, Fensterfunktionen) um 10 % bis über 100 % verlangsamt. Auf einem Compose-Deployment ist es die Einstellung `engine.trino_internal_tls` (Deployment-Einstellungen → Engine), daneben das Engine-Netz und die festgelegte Adresse des Koordinators, und sie greift beim nächsten Start. Unter dem Helm-Chart ist es der Wert `trino.internalTls`; das Chart erzeugt die CA und das Zertifikat, die die Nodes verwenden, behält sie über Upgrades hinweg und adressiert jeden Node über seinen Pod-DNS-Namen. Die Engines der gehosteten Plattform sind Einzel-Node-Koordinatoren ohne Datenverkehr zwischen Nodes und lehnen sie ab.
- **Ausgelagerte Daten.** Die fehlertolerante Ausführung verschlüsselt die Exchange-Daten, die sie auslagert, mit einem pro Abfrage generierten Schlüssel, der verworfen wird, wenn die Abfrage endet (`fault-tolerant-execution.exchange-encryption-enabled=true`, ausdrücklich gesetzt). Das Legacy-Spilling auf Festplatte wird nicht verwendet.
- **Organisationen auf einer Engine.** Die Kataloge jeder Organisation gehören ihr, sind nach der Organisation benannt, und die Anweisungen jeder Organisation laufen in ihrer eigenen Ressourcengruppe.
- **Kataloge und die Zugangsdaten darin liegen nur im Speicher der Engine.** Provisa erzeugt jeden Trino-Katalog zur Laufzeit, und jeder enthält die Verbindungseigenschaften seiner Quelle, Passwörter eingeschlossen. Jede Engine, die Provisa betreibt, hält sie im Speicher (`catalog.store=memory`): Kein Katalog wird auf die Festplatte der Engine geschrieben, und keiner wird aus einer Datei eingebunden. Ein Coordinator, der neu startet, kommt ohne Kataloge zurück; jeder Provisa-Prozess bemerkt das bei seiner nächsten Abfrage, der Engine-Watcher innerhalb einer Minute, und erzeugt die Kataloge, die er bedient, neu. Eine Kafka-Quelle mit SASL-Zugangsdaten braucht eine Datei: Der Kafka-Connector von Trino liest seine Client-Einstellungen nur aus einer Datei, daher schreibt Provisa sie, Passwort eingeschlossen, nach `kafka-client/<catalog>.properties`. Die Datei ist nur für Trino lesbar. Wo Provisa als root läuft, wie im Container-Stack, gehört sie dem Benutzer von Trino (Modus 0600 in einem Verzeichnis mit 0700). Wo Provisa als anderer Benutzer neben dem Container von Trino läuft, wie bei einer nativen Installation, erhält stattdessen die Gruppe von Trino sie (Modus 0640 in einem Verzeichnis mit 0750): Die Gruppe ist `PROVISA_ENGINE_FILES_GID`, standardmäßig 1000, der Benutzer von Provisa muss ihr angehören, und ein Schreiben durch einen Benutzer außerhalb wird mit Namen abgelehnt. Der Client-Schlüssel eines Code-Hosts wird genauso geschrieben, und seine Zertifikate, die öffentlich sind, sind für alle lesbar (Modus 0644). Im Container-Stack ist das Verzeichnis ein speicherbasiertes Volume, das sich API und Engine teilen. Auf den Engines der gehosteten Plattform ist es das eigene Kubernetes-Secret der Engine, im Speicher des Nodes gehalten und nur für die Gruppe von Trino lesbar (Modus 0440). In beiden Fällen erreicht die Datei nie eine Festplatte. Auf den gehosteten Engines muss eine Kafka-Quelle eine Schema-Registry nennen: Eine, deren Topic-Spalten nur das Modell deklariert, wird beim Speichern oder Anwenden mit Namen abgelehnt, da ihre Tabellenbeschreibungen ein Verzeichnis bräuchten, das der laufenden Engine nicht gegeben werden kann. Beim Start des Stacks werden die Katalog- und Kafka-Client-Dateien entfernt, die frühere Releases auf der Festplatte hinterlassen haben.

### Quellen auf einem gemeinsamen Deployment {: #sources-on-a-shared-deployment }

Auf einem Deployment, das viele Organisationen hält, dürfen die Quellen einer Organisation nur öffentliche Adressen erreichen, nie das private Netz der Plattform, in dem ihr Modell-Store, ihr Cache und ihr Objektspeicher liegen. Die Prüfung greift, wenn eine Quelle gespeichert wird, durch die Oberfläche, die Admin-API oder ein Anwenden der Konfiguration, und erneut bei jeder Verbindung und jeder HTTP-Weiterleitung. Die Quellen einer Demo-Sandbox sind zusätzlich an die Adresse gebunden, bei der sie geprüft wurden. Die eigene Organisation des Deployments, deren Quellen der Betreiber konfiguriert, unterliegt dem nicht.

## Verschlüsselung ruhender Daten und die eigenen Schlüssel der Organisation {: #encryption-at-rest-and-the-organizations-own-keys }

Die Verschlüsselung unter dem eigenen Schlüssel einer Organisation ist verfügbar und bleibt aus, bis die Organisation sie einschaltet. Nichts wird unter einem Schlüssel der Organisation verschlüsselt, solange kein Org-Admin einen anlegt.

**Der Verschlüsselungsschlüssel der Organisation** umhüllt die Secrets der Organisation, ihre verschlüsselten Spalten und ihren Audit-Abfragetext. Ein Org-Admin legt ihn unter **Admin → Org Secrets → Org Key** an oder mit `PUT /admin/org-encryption`. Ohne Body generiert Provisa den Schlüssel, der nie angezeigt wird, und ein `key_b64`-Body liefert 32 Bytes Ihres eigenen. `GET /admin/org-encryption` meldet nur seinen Fingerabdruck. Ohne Organisationsschlüssel werden die Daten der Organisation mit dem Schlüssel des Deployments umhüllt (`encryption.provider` in `provisa.yaml`). Ein Deployment, das keinen Verschlüsselungs-Provider konfiguriert, speichert verschlüsselte Spalten und Audit-Abfragetext unverschlüsselt; Secrets werden nie im Klartext gespeichert (siehe [Secrets](secrets.md#provisas-built-in-store)).

**Der Ordner der Organisation** enthält ihre hochgeladenen und gelandeten Dateien, die Spill-Dateien ihrer Engine und ihre temporären Dateien. Ein Org-Admin schaltet seine Verschlüsselung unter **Admin → Org Secrets → File folder encryption** ein oder mit `PUT /admin/org-files` (`{"encrypted": true, "key_reference": "${secret:NAME}"}`). `POST /admin/org-files/generate-key` antwortet einmalig mit einem neuen 256-Bit-Schlüssel, der im Vault abzulegen ist. Der Schlüssel bleibt im eigenen Vault der Organisation (AWS Secrets Manager, GCP Secret Manager, Azure Key Vault oder HashiCorp Vault). Provisa speichert nur die Referenz, und gocryptfs hält die Dateien des Ordners auf der Festplatte unter dem Schlüssel verschlüsselt. Das erfordert FUSE, also einen Linux-Host oder -Container mit `/dev/fuse`; unter macOS wird die Einstellung abgelehnt.

Auf einem selbst gehosteten Deployment, das typischerweise eine Organisation auf eigenen Engines betreibt, verschlüsselt das Einschalten beider die Secrets, Dateien, Spill-Dateien und temporären Dateien dieser Organisation unter ihren Schlüsseln:

- Die DuckDB-Engine, die eine Organisation betreibt, lagert in den Ordner der Organisation aus.
- Zeilen, die ein Zeilenfilter abruft, und hochgeladener Code werden im Ordner der Organisation bereitgestellt.
- Die fehlertolerante Ausführung von Trino verschlüsselt ausgelagerte Exchange-Daten mit einem pro Abfrage generierten Schlüssel, der verworfen wird, wenn die Abfrage endet (`fault-tolerant-execution.exchange-encryption-enabled=true`). Provisa schaltet das Legacy-Spilling von Trino auf Festplatte nicht ein.
- Trino hält die Kataloge der Organisation mit ihren Zugangsdaten im Speicher und schreibt keinen auf die Festplatte (`catalog.store=memory`); die SASL-Client-Einstellungen einer Kafka-Quelle liegen in einer Datei, die nur Trino liest, über seinen Benutzer oder seine Gruppe, im Container-Stack im Speicher (siehe [Die Föderations-Engine](#the-federation-engine-trino)).
- Eine PostgreSQL-Föderations-Engine schreibt ihre temporären Dateien dorthin, wo dieser PostgreSQL-Server sie ablegt, unter der eigenen Speicherverschlüsselung des Servers, nicht im Ordner der Organisation.

### Gemeinsam und dediziert gehostete Plattformen {: #shared-and-dedicated-hosted-platforms }

Die gemeinsam gehostete Plattform isoliert Organisationen logisch. Ein Deployment bedient alle, und die Daten jeder Organisation bleiben ihre eigenen durch Governance, ihre eigenen Schemas, Kataloge und Ressourcengruppen auf der Engine, ihre eigenen Schlüssel, Schlüssel pro Abfrage für ausgelagerte Engine-Daten und die Ablehnung ihrer Quellen an den privaten Adressen der Plattform. Sie wird für Experimente und kleine Unternehmen empfohlen. Eine dediziert gehostete Plattform ist physisch getrennt, mit eigenen Maschinen, eigenem Netz und eigenen Stores, die einen Kunden bedienen. Für hochsensible oder regulierte Workloads hosten Sie Provisa selbst innerhalb Ihrer eigenen Grenze, wo Ihre eigenen Betreiber jeden Schlüssel und jeden Host halten. Die gehosteten Plattformen haben keinen SOC-2-Bericht. Wenn Sie SOC 2 benötigen, empfehlen wir das Selbsthosting.

### Python im Browser {: #python-in-the-browser }

Die Tabs Python und Notebook von Explore führen Python im Browser des Besuchers aus. Jeder Lesezugriff geht als angemeldeter Benutzer an den Server, mit seiner handelnden Rolle, Organisation und Umgebung, und wird genau wie dieselbe Anweisung von jedem anderen Client gesteuert.

## Hochsicherheitsmodus {: #high-security-mode }

`security.mode: high` in `provisa.yaml` sichert eine Garantie zu: Das Provisa-Backend verarbeitet nie Klartextdaten. Jede relevante Spalte ist an der Quelle verschlüsselt, und nur ein Client mit dem Entschlüsselungsschlüssel kann sie lesen. Diese Garantie hat Folgen, die ein Deployment einplanen muss.

**Was der Modus tut:**

- **Datenendpunkte verlangen den Nachweis clientseitiger Entschlüsselung.** Alles unter `/data/` liefert 403, sofern der Aufrufer nicht den Header `X-Provisa-KMS-Key` vorlegt, das Kennzeichen eines JDBC- oder Python-Clients, der lokal entschlüsselt. Ein Browser oder ein REST-Konsument im Klartext trägt keinen solchen Schlüssel und wird abgelehnt. Das Gate ist ein Default-Deny über den ganzen Baum: Eine morgen hinzugefügte Route ist am Tag ihrer Auslieferung geschützt, und eine Ausnahme muss begründet werden.
- **Schema-Metadaten-Endpunkte bleiben offen.** `/data/sdl`, `/data/introspection`, `/data/schema-version`, `/data/domains`, `/data/proto` und `/data/compile` liefern keine Zeilendaten, und ein Client muss das Schema lesen (einschließlich der Felder, die `@encrypted` sind), bevor er sich überhaupt verbinden kann.
- **gRPC und Arrow Flight bedienen weiter, unter demselben Nachweis.** Sie sind die Transporte, die verschlüsselnde Clients tatsächlich nutzen; sie zu schließen ließe ein Hochsicherheits-Deployment ohne Wire-Protokoll. Ein Datenaufruf auf einem von beiden muss denselben KMS-Schlüssel als Aufruf-Metadaten tragen.
- **pgwire, Bolt und MCP starten nicht.** Keiner der drei hat einen Handshake pro Verbindung, der einen Entschlüsselungskontext tragen könnte. Eine pgwire-Zeilenmenge und ein Cypher-Ergebnis sind auf der Leitung Klartext, und ein MCP-Werkzeugaufruf übergibt seine Ergebnisse einem Modell als Text. Ein konfigurierter Port für einen von ihnen wird beim Start abgelehnt statt bedient.
- **Der Beziehungsschutz lässt sich nicht umgehen.** `ignore_relationships` und `relationship_guard: false` werden beide ignoriert; siehe [Governance der Beziehungen](#relationship-governance-v002).

**Prüfen, ob ein Deployment im Modus läuft:** Das Startlog nennt ihn, eine `/data/sql`-Anfrage ohne KMS-Schlüssel antwortet mit 403 und einer Meldung, die den Hochsicherheitsmodus nennt, und die Ports für pgwire, Bolt und MCP lauschen nicht.

## ABAC-Genehmigungs-Hook {: #abac-approval-hook }

Dieser optionale externe Richtlinien-Hook löst vor der Abfrageausführung aus. Ist er konfiguriert, ruft Provisa Ihre Policy-Engine mit Benutzeridentität, Rollen, Tabellen, Spalten und Operation auf. Die Antwort bestimmt, ob die Abfrage fortfährt. Ein mit **Erfordert Genehmigung** registrierter Command wird vor jedem Aufruf demselben Hook vorgelegt; siehe [Command-Aufrufe](#command-calls).

### Geltungsbereich {: #scoping }

Der Hook löst nur aus, wenn eine Abfrage eine einbezogene Tabelle oder Quelle berührt, also läuft jede andere Abfrage ohne zusätzlichen Aufwand.

| Konfiguration | Wirkung |
| -------- | -------- |
| `auth.approval_hook.scope: all` | Jede registrierte Tabelle löst den Hook aus |
| `sources[].approval_hook: true` | Alle Tabellen dieser Quelle lösen den Hook aus |
| `tables[].approval_hook: true` | Diese Tabelle löst den Hook aus |

Das Flag einer Tabelle oder einer Quelle wird auch in der Admin-UI gesetzt, als **Erfordert Genehmigung**:

- Für eine Tabelle im Abschnitt **API** ihres Formulars. Dafür ist `table_registration` nötig.
- Für eine Quelle im Abschnitt **Governance** ihres Formulars. Dafür ist `source_registration` nötig.

Das Tabellenformular sagt, wenn das Flag ihrer Quelle oder `scope: all` die Tabelle bereits abdeckt. Beide Formulare sagen, wenn kein Hook konfiguriert ist. Ein vorher gesetztes Flag bleibt erhalten und gilt, sobald ein Hook konfiguriert ist. Der Hook selbst wird nur in der Konfiguration gesetzt.

Ein gespeichertes Flag wirkt sofort, wie eine angewendete Konfiguration, und wird im Änderungsverlauf erfasst. In der Admin-API ist es `approvalHook` auf `tables`, `sources`, `updateTable`, `createSource`, `updateSource` und `updateSourceAllowedDomains`; siehe [Admin GraphQL](admin-graphql.md). Ein Speichern, das es weglässt, behält das gespeicherte Flag, und null wird abgelehnt.

Eine abgedeckte Tabelle löst den Hook auf jedem Protokoll aus, für Lese- und Schreibzugriffe, und wenn sie über eine Sicht gelesen wird. Für Zeilen, die an `POST /data/ingest/{source}/{table}` gesendet werden, wird gefragt, bevor eine davon geschrieben wird. Für eine Anweisung, die keine registrierte Tabelle liest, wie `SELECT 1`, wird nicht gefragt.

Für `CREATE TABLE … AS SELECT` wird einmal gefragt, als `mutation`, bevor die Abfrage läuft. `tables` nennt die Tabellen, die die Abfrage liest, mit ihrer ID und die neue Tabelle als `source.schema.table`, denn sie hat noch keine ID. Die neue Tabelle ist durch das Flag ihrer Quelle oder durch `scope: all` abgedeckt, also wird für die Anweisung auch dann gefragt, wenn ihre Abfrage keine Tabelle liest. Ein Filter, der für die neue Tabelle gelten muss, führt zur Ablehnung der Anweisung; ein Filter, der eine Tabelle nennt, die die Abfrage liest, gilt für diese Tabelle.

Solange ein Hook gesetzt ist, wird nichts, was Provisa vorhält, ohne Nachfrage beantwortet, es sei denn, Sie schalten [gemerkte Genehmigungen](#remembered-approvals) ein. Für die Wiederholung einer vorbereiteten Anweisung wird erneut gefragt, ebenso für eine Anfrage, deren Antwort im Antwort-Cache liegt. In einer Umgebung, deren Mutationen Reversible sind, wird für eine Mutation einmal gefragt, als `mutation`. Das Lesen der Zeilen, die sie ändern würde, gehört dazu, trägt denselben zusätzlichen Filter und wird nicht erneut erfragt.

Für den Aufbau einer materialisierten Sicht über einer abgedeckten Tabelle wird als `build` gefragt. Ihre Richtlinie muss `build` erlauben. Lehnt sie Operationen ab, die sie nicht kennt, werden diese Sichten nicht mehr aktualisiert und über ihre Definitionen gelesen.

### Protokolle {: #protocols }

Drei Transporte werden unterstützt:

| Typ | Einsatzfall | Konfigurationsfeld |
| ------ | ---------- | ------------- |
| `webhook` | Jeder HTTP-fähige Richtliniendienst (OPA, eigene) | `url` |
| `unix_socket` | OPA oder Richtlinien-Sidecar auf derselben Maschine | `socket_path` + `url` |
| `grpc` | Richtliniendienst mit hohem Durchsatz am selben Ort | `url` (host:port) |

Der gRPC-Transport nutzt den Vertrag `provisa.auth.ApprovalService`, definiert in `provisa/auth/approval.proto`. Implementieren Sie diesen Service in Ihrer Policy-Engine:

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

Der gRPC-Kanal ist persistent: ein Kanal pro Provisa-Instanz, wiederverwendet für alle Aufrufe an diesen Hook-Endpunkt.

#### Die Verbindung offen halten {: #keeping-the-connection-open }

Jede über `webhook` oder `unix_socket` gesendete Frage trägt eine neue zufällige ID im Header `X-Provisa-Question-Id`. Geben Sie sie im selben Header der Antwort zurück, und Provisa behält die Verbindung für spätere Fragen, statt jedes Mal eine neue zu öffnen. Für einen Flask-Dienst, in dem `is_allowed` Ihre Richtlinie ist:

```python
@app.post("/evaluate")
def evaluate():
    return {"approved": is_allowed(request.json)}, {"X-Provisa-Question-Id": request.headers["X-Provisa-Question-Id"]}
```

Den Header zurückzugeben ist optional:

| `X-Provisa-Question-Id` der Antwort | Wirkung |
| -------- | -------- |
| Die ID der Frage | Die Antwort wird verwendet, und die Verbindung bleibt erhalten |
| Fehlt | Die Antwort wird verwendet, und die Verbindung wird geschlossen |
| Eine andere ID, auf einer gehaltenen Verbindung | Die Antwort wird nicht verwendet, die Verbindung wird geschlossen, und Provisa stellt die Frage auf einer neuen Verbindung erneut |
| Eine andere ID, auf einer neuen Verbindung | Die Antwort wird nicht verwendet, und die Richtlinie `fallback` gilt |

Geben Sie die ID bei jeder Antwort zurück oder bei keiner, einmal und unverändert: Eine Antwort, die sie wiederholt oder ihre Groß- und Kleinschreibung ändert, benennt die Frage nicht. Eine Antwort ohne sie auf einer gehaltenen Verbindung wird nicht verwendet, und Provisa stellt die Frage auf einer neuen Verbindung erneut. Erneut gefragt wird auch, wenn der Dienst eine gehaltene Verbindung vor der Antwort geschlossen hat; Ihr Dienst kann dieselbe Frage also zweimal sehen.

Eine gehaltene Verbindung wird nach 30 Sekunden ohne Frage nicht mehr verwendet, ebenso sobald sie 60 Sekunden alt ist. Eine Änderung der Adresse oder des Zertifikats des Dienstes wird innerhalb dieser Zeit bemerkt. Die Zertifizierungsstellen, denen Provisa vertraut, werden einmal gelesen; starten Sie Provisa also neu, nachdem Sie sie geändert haben.

### Anfrage / Antwort {: #request-response }

Alle drei Transporte tragen dieselbe Payload:

| Feld | Typ | Beschreibung |
| ------- | ------ | ------------- |
| `user` | string | Der angemeldete Benutzer; `anonymous`, wo keine Anmeldung konfiguriert ist (pgwire und Bolt geben den Namen an, den der Client gesendet hat), oder ein benannter Systemleser für die eigene Arbeit des Servers. Nie leer. Siehe [Als wer gefragt wird](#who-is-asked-as) |
| `roles` | string[] | Die Provisa-Rolle, als die die Anfrage handelt |
| `tables` | string[] | IDs der Tabellen, die die Abfrage liest oder schreibt, einschließlich Tabellen hinter einer Sicht und der Tabellen, aus denen die Hub-, Werte-, Link- oder Kantentabelle einer Entität ihre Werte übernimmt |
| `columns` | string[] | Registrierte Namen der Spalten, die die Abfrage liest oder schreibt, einschließlich solcher, die nur in einem Filter oder einer Sortierung vorkommen |
| `operation` | string | `"query"`, `"mutation"`, `"build"` für den Aufbau einer materialisierten Sicht oder `"command"` für einen Command-Aufruf |
| `command` | string | Der Name des Commands bei einem Command-Aufruf; leer bei einer Abfrage |
| `arguments` | object | Die Argumente, mit denen ein Command aufgerufen wird; leer bei einer Abfrage |

Die Webhook- und Unix-Socket-Transporte tauschen JSON aus, mit `command` und `arguments` als Schlüsseln. Bei gRPC reisen die Argumente als JSON-Text `arguments_json`. Die Antwort muss `approved` enthalten und kann `reason` (string) und `additional_filter` (string) enthalten. Nur der JSON-Boolean `true` genehmigt. Jeder andere Wert, etwa `"true"` oder `1`, ist eine Ablehnung, die das sagt, unabhängig davon, worauf `fallback` gesetzt ist. Ein Body, der kein JSON-Objekt ist, ist ebenfalls eine Ablehnung.

Eine abgelehnte Abfrage wird mit 403 und dem Code `data.approval_denied` abgewiesen. Der Grund steht in der Meldung.

### Als wer gefragt wird {: #who-is-asked-as }

Zeilen werden oft gelesen, nachdem die Anfrage, die sie wollte, beendet ist. `user` ist dann die Person, für die gelesen wird:

- Jede Abfrage einer Live-Abfrage fragt als ihr Abonnent. Eine Person, die Ihre Richtlinie nach dem Abonnieren ablehnt, erhält keine Zeilen mehr. Jede Abfrage steht außerdem unter dieser Person im Abfrage-Audit-Log.
- Eine in einer Reversible-Umgebung vorgehaltene Mutation fragt als die Person, die sie gesendet hat.
- Arbeit, die eine Anfrage im Hintergrund weiterlaufen lässt, etwa ein Discovery-Lauf, fragt als die Person, die sie gestartet hat.
- Ein geplanter Trigger fragt als `scheduler:<trigger id>`, und die geplante Beziehungsprüfung als `scheduler:relationships:kind_checks`.

Für ein Lesen, das für keine Person erfolgt, wird unter einem festen Namen gefragt, den Ihre Richtlinie erlauben oder ablehnen kann:

| `user` | Was gelesen wird |
| -------- | -------- |
| `system:view-refresh` | Die Zeilen, die eine materialisierte Sicht speichert, für jeden Leser. Das gilt auch, wenn die Anfrage einer Person die Aktualisierung ausgelöst hat |
| `system:build-check` | Was eine Prüfung der Zeilen eines Aufbaus den Datenqualitätsdienst von Provisa fragt |
| `system:live-output` | Zeilen, die eine Live-Abfrage an ein konfiguriertes Kafka-Topic sendet |
| `system:profiler` | Der geplante Lauf einer Data-Profiler-Quelle |
| `system:fake-checks` | Die geplanten Prüfungen dessen, was Fake-Werte preisgeben |
| `system:model-build` | Was ein Modellaufbau für mit Fake-Werten maskierte Spalten misst |
| `system:metadata-export` | Datenqualitätsergebnisse, die eine geplante Veröffentlichung an einen Datenkatalog sendet |
| `system:demo-data` | Die Profile und erzeugten Zeilen einer Demo |
| `system:startup` | Das Lesen, das ein Worker macht, bevor er sich als bereit meldet |

Eine Richtlinie, die nur Benutzer erlaubt, die sie kennt, muss diese Namen erlauben, sonst stoppt die Arbeit, wo der Hook eine Tabelle abdeckt. Eine Anmeldung, deren Benutzername einem dieser Namen gleicht, wird als dieser Name beurteilt; vergeben Sie also keinen solchen Benutzernamen.

Provisa fragt nie mit leerem `user`. Ein Lesen, das weder eine Person noch einen Systemleser nennt, wird abgelehnt und als Fehler protokolliert, selbst wenn `fallback` auf `allow` steht.

### Zusätzliche Filter {: #added-filters }

`additional_filter` ist eine SQL-Bedingung auf eine Zeile, etwa `region = 'east'`. Lassen Sie sie weg oder senden Sie `null`, um keine hinzuzufügen.

Die Bedingung gilt für jede abgedeckte Tabelle, die die Anweisung liest oder schreibt, in jedem Zweig, jeder Unterabfrage und jeder Sicht, und sie begrenzt, welche Zeilen ein Schreibzugriff berühren darf. Jeder mit `AND` verbundene Teil wird einzeln angewendet. Um einen Teil nur auf eine Tabelle zu legen, qualifizieren Sie seine Spalten mit dem registrierten Namen der Tabelle, mit oder ohne ihre Domäne: `orders.region = 'east'` oder `sales.orders.region = 'east'`. Ein Alias, den die Anweisung einer Tabelle gibt, ist kein Name, den der Filter verwenden kann.

Eine Tabelle in einer Unterabfrage des Filters ist immer die registrierte Tabelle dieses Namens. Eine CTE oder temporäre Tabelle, die der Aufrufer genauso benennt, wird nie an ihrer Stelle gelesen. Schreiben Sie die Domäne, wie in `sales.payments`, wenn zwei Domänen eine Tabelle gleichen Namens haben.

Die Anfrage wird abgelehnt, wenn der Filter nicht gelten kann:

- Einer abgedeckten Tabelle in der Anweisung fehlt eine Spalte, die der Filter liest, und der Filter nennt ihre Tabelle nicht. Mit `scope: all` ist auch eine Sicht eine abgedeckte Tabelle.
- Der Filter nennt eine Tabelle, die die Anweisung nicht liest.
- Eine abgedeckte Tabelle wird über eine Sicht gelesen, die aus ihren eigenen gespeicherten Zeilen beantwortet wird: eine bitemporale Sicht, eine Sicht einer Spaltentransformation oder eines Code-Commands oder eine Kopie, die eine andere Region vorhält. Das gilt auch, wenn die Anweisung die Tabelle zusätzlich direkt liest.
- Die Werte einer abgedeckten Tabelle werden aus der Hub-, Werte-, Link- oder Kantentabelle einer Entität gelesen oder auf den Entitätsseiten eines Stewards (abgelehnte Paare, übergroße Blöcke, Alias-Konflikte, Alias-Vorschläge, Namenserklärungen).
- Der Filter ist nicht eine Bedingung: eine Anweisung, mehrere Anweisungen, ein Wert, ein Aggregat oder eine Bedingung mit einem Parameter wie `$1`.
- Eine Unterabfrage im Filter liest einen Namen, den keine registrierte Tabelle hat oder den mehr als eine hat.
- Eine Unterabfrage im Filter liest die Zeile außerhalb von ihr. `id IN (SELECT order_id FROM sales.payments)` funktioniert; `EXISTS (SELECT 1 FROM sales.payments p WHERE p.order_id = orders.id)` nicht.
- Die Anfrage ist ein `build`, dessen Zeilen für jeden Leser gespeichert werden, oder ein `command`.

### Command-Aufrufe {: #command-calls }

Ein Command mit gesetztem `requires_approval` (der Schalter **Erfordert Genehmigung** im Command-Formular) geht vor jedem Aufruf an den Hook, auf jeder Oberfläche. Er läuft nur, wenn der Hook genehmigt. Die Anfrage enthält `operation: "command"`, den Namen des Commands und seine Argumente; `tables` und `columns` sind leer.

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

Zwei Ablehnungen, beide 403:

- `functions.approval_unavailable`: Kein Hook ist konfiguriert. Anders als eine Abfrage wird ein Command, der eine Genehmigung braucht, ohne einen Hook nie durchgelassen.
- `functions.approval_denied`: Der Hook hat nicht genehmigt, oder er hat einen Filter hinzugefügt, den ein Command nicht tragen kann. Der Grund steht in der Meldung.

### Gemerkte Genehmigungen {: #remembered-approvals }

Sie können Provisa die Antworten des Dienstes für kurze Zeit merken lassen, damit für dieselbe Abfrage derselben Person innerhalb dieser Zeit nicht erneut gefragt wird. Standardmäßig ist dies aus. Schalten Sie es unter **Admin > Security > Approval Hook** ein; dort beginnt es bei 5 Sekunden.

Die Dauer ist die Einstellung `auth.approval_hook.remember_s`, in ganzen Sekunden. Bei 0 ist es aus; einstellbar ist sie von 1 bis 60. Sie steht auch auf der Einstellungsseite in der Karte „Sicherheit“. Für eine Bereitstellung ohne gespeicherten Wert setzen Sie die Umgebungsvariable `PROVISA_APPROVAL_HOOK_REMEMBER_S`, oder Sie tragen `remember_s` im Block des Hooks ein. Ein gespeicherter Wert hat Vorrang vor der Umgebungsvariable, und diese hat Vorrang vor der Konfigurationsdatei.

```yaml
auth:
  approval_hook:
    type: webhook
    url: "http://opa.internal:8181/v1/data/provisa/allow"
    remember_s: 5       # 0 (the default) asks the service for every query
```

Eine gespeicherte Änderung braucht keinen Neustart. Der Serverprozess, der sie speichert, verwendet sie ab der nächsten Abfrage, und die übrigen übernehmen sie innerhalb weniger Sekunden.

Ist es eingeschaltet, sieht Ihr Genehmigungsdienst nicht mehr jede Abfrage, und eine Änderung, die Sie am Dienst vornehmen, wird erst nach bis zu `remember_s` Sekunden wirksam. Die Seite sagt das neben der Einstellung.

Was gemerkt wird, und wofür:

- Eine Antwort wird nur für eine Frage erneut verwendet, die in allem übereinstimmt, was an den Dienst gesendet wird: `user`, `roles`, `tables`, `columns`, `operation` und die Sitzungswerte. Bei einer anderen Spalte oder einer anderen Person wird gefragt.
- Nur Abfragen werden gemerkt. Für eine Mutation, einen `build` und einen Command-Aufruf wird jedes Mal gefragt.
- Eine Ablehnung wird genauso lange gemerkt wie eine Genehmigung.
- Der `additional_filter` einer Genehmigung wird mit ihr gemerkt und jedes Mal angewendet, wenn die Genehmigung verwendet wird.
- Eine Antwort, die der Dienst nicht gegeben hat, wird nie gemerkt: Die `fallback`-Antwort für einen Dienst, der nicht erreichbar, zu langsam oder hinter einem offenen Circuit Breaker ist, gilt nur für diese Anfrage.
- Antworten werden im Speicher jedes Provisa-Prozesses gehalten. Eine Änderung an der Konfiguration des Hooks beginnt ohne gemerkte Antworten, ebenso eine Änderung an `remember_s`.

Das Abfrage-Audit-Log zeigt, wann eine Anweisung aufgrund einer gemerkten Antwort durchgelassen oder abgelehnt wurde: Seine Spalte `enforced` enthält `"approval": "remembered"`.

### Timeout und Fallback {: #timeout-and-fallback }

```yaml
auth:
  approval_hook:
    type: grpc          # webhook | grpc | unix_socket
    url: "localhost:50051"
    timeout_ms: 500     # default 500
    fallback: deny      # allow | deny — applied on timeout or error
    scope: ""           # "" = use per-table/per-source flags; "all" = every registered table
```

Bei einem Timeout oder Transportfehler gilt die Richtlinie `fallback`. Der Standard-Timeout beträgt 500 ms; ein Hook, der länger für die Antwort braucht, hat also nicht geantwortet. Mit `fallback: allow` läuft eine solche Anfrage dann, als hätte der Hook sie genehmigt, ohne zusätzlichen Filter, selbst wenn der Hook sie abgelehnt hätte. Setzen Sie `timeout_ms` über die langsamste Antwort, die Sie erwarten, oder behalten Sie `fallback: deny`.

Eine Anfrage hat außerdem ihr eigenes Zeitlimit, das für das Protokoll gesetzt ist, über das sie kam. Läuft es ab, bevor der Hook geantwortet hat, endet die Anfrage mit ihrem Timeout: Die späte Antwort wird nicht verwendet, und die Richtlinie `fallback` ebenso wenig.

Ein Circuit Breaker verhindert, dass ein langsamer Hook-Endpunkt jede Anfrage aufhält. Er öffnet nach 5 aufeinanderfolgenden Fehlern, und solange er offen ist, antwortet die Richtlinie `fallback`. Nach 30 Sekunden wird ein Aufruf als Versuch durchgelassen: Gelingt er, schließt der Breaker, und scheitert er, öffnet der Breaker für weitere 30 Sekunden.

### Konfigurationsbeispiel {: #configuration-example }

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

## Secrets

Anmeldedaten verwenden die Syntax `${env:VAR_NAME}`, zur Laufzeit aufgelöst. Passwörter werden nie in der Konfigurations-DB gespeichert.

Den vollständigen Secrets-Dienst (Vaults, Referenzsyntax und Provider) beschreibt [Secrets](secrets.md).
