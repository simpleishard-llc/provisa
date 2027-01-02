# Datenprodukte {: #data-products }

Ein Datenprodukt ist ein benanntes, im Besitz befindliches Bündel von Tabellen, das gemeinsam zur Nutzung veröffentlicht wird. Es ist die Einheit, die der Katalog den Konsumenten bereitstellt, eine kuratierte Menge von Tabellen, die eine Domäne als bereit erklärt hat. Die Felder folgen dem ODPS-Vokabular (Open Data Product Standard), wo Provisa bereits die Source of Truth besitzt.

## Regel der Domäneneigentümerschaft {: #domain-ownership-rule }

Jedes Datenprodukt gehört genau einer Domäne (`domain_id` ist ein Pflichtfeld). Eine Tabelle darf einem Datenprodukt nur beitreten, wenn beide dieselbe `domain_id` teilen. Die UI schränkt den Tabellen-Picker auf die Domäne des Produkts ein; das Backend weist ein Mitglied zurück, dessen Domäne nicht mit der des Produkts übereinstimmt, wenn die Mitglieder des Produkts gespeichert werden.

Ein Produkt, das Daten aus einer anderen Domäne benötigt, muss diese Daten zunächst als Domänen-Sicht einbringen und dann die Sicht als Mitglied einbeziehen.

## Output Ports

Die Tabellen und Commands, die Mitglieder eines Datenprodukts sind, sind seine **Output Ports**, die abfragbare Oberfläche, die Konsumenten sehen. Die Mitgliedschaft ist many-to-many: Eine Tabelle, Sicht oder ein Command kann zu beliebig vielen Produkten ihrer Domäne gehören, und ein Produkt zu beliebig vielen Mitgliedern. Mitglieder werden nur am Produkt hinzugefügt und entfernt: über die Mutation `setDataProductMembers` (oder die Listen `tables` und `commands` des Produkts in der Konfiguration). Die eigene Seite einer Tabelle listet die Produkte, zu denen sie gehört, schreibgeschützt.

## Angebote {: #offers }

Der Zugang zu einem Datenprodukt erfolgt über Angebote. Ein Produkt beginnt mit einem Angebot, `default`: die Rolle `viewer`, die vollständigen Daten, mit Datenqualitätsergebnissen und ohne Profile. Es ist nicht als offen markiert. Jedes weitere Angebot fügt der Eigentümer hinzu.

Jedes Angebot hat:

| Feld | Anmerkungen |
| --- | --- |
| `name` | Eindeutig innerhalb des Produkts |
| `role_id` | Die Rolle, die das Annehmen des Angebots gewährt. Es muss eine Rolle sein, die der Eigentümer gewähren darf: eine Rolle, die seine `roles`-Berechtigungsliste erreicht, über eine Rolle, als die er handelt und die `assign_entitlements` oder `user_management` hält. Das Speichern jeder anderen Rolle wird abgelehnt |
| `data_level` | `full` (die Datensätze des Produkts), `sample` (eine oder mehrere bestehende Sichten über den Datensätzen, in `sample_views` genannt, die zusammen jeden Datensatz und nichts anderes lesen) oder `synthetic` (jeder Datensatz muss einen Profiler haben) |
| `dq_results` | Ob die Datenqualitätsergebnisse des Produkts enthalten sind |
| `profiles` | Ob die Profile der Datensätze enthalten sind. Ein synthetisches Angebot hat keine |
| `open` | Nur erlaubt, wenn die Daten bereits öffentlich sind: Die Rolle ist eine, die jede Rolle der Org erbt, sie liest jeden Datensatz, und keine ihrer Berechtigungen lässt einen Datensatz aus. Ein Angebot sonst als offen zu markieren, wird abgelehnt, mit Nennung dessen, was nicht öffentlich ist. Ein offenes Angebot ist keine Anfrage: Die API meldet dafür `query_now` |
| `duration_days` | Wie lange gilt, was das Annehmen gewährt; keine Angabe bedeutet kein Ende |

Die Datensätze eines Produkts sind seine Mitgliedstabellen und -sichten. Eine Checker-Tabelle, die dem Produkt gehört, enthält seine Datenqualitätsergebnisse und ist kein Datensatz.

### Gebote {: #bids }

Eine angemeldete anfragende Person gibt ein Gebot für ein Angebot ab und nennt einen Zweck. Provisa entscheidet das Gebot nicht: Das Gebot löst den ausgehenden Anfrage-Hook aus, und was immer ihn empfängt, entscheidet. Ändert sich das Angebot nach dem Gebot, wird das Annehmen abgelehnt, und die anfragende Person bietet erneut. Eine Ablehnung nennt einen Grund. Eine anfragende Person kann ein ausstehendes Gebot zurückziehen oder ein angenommenes stornieren; beides ist eine Stornierung, gesendet über denselben Hook.

### Anfrage-Hooks {: #request-hooks }

Der Anfrage-Hook der Org ist eine URL und ein Secret, gesetzt unter `PUT /admin/data-products/request-hook`. Das Secret wird so gespeichert, wie Sie es eingeben, entweder ein Wert oder eine Referenz wie `${secret:NAME}`, und bei der Verwendung aufgelöst, wie jede andere Anmeldeinformation. Eine Antwort sagt nur, ob das Secret gesetzt ist; sie gibt das Secret nie zurück. Jede Anfrage wird als JSON daran gesendet, signiert in `X-Provisa-Signature` (`sha256=` und das hexadezimale HMAC-SHA256 des Bodys unter dem Secret), mit ihrer ID als `Idempotency-Key`:

```json
{"id": "…", "kind": "bid", "requester": "u1", "product": "c360",
 "offer": {"name": "default", "role": "viewer", "data_level": "full", "sample_views": [],
           "dq_results": true, "profiles": false, "duration_days": null},
 "contracts": {"sales.orders": "1.0.0"}, "purpose": "churn study"}
```

Eine Stornierung trägt die Bedingungen und den `purpose` des Gebots, `"kind": "cancel"`, einen eigenen `reason` und die ID der stornierten Anfrage in `cancels`.

Ist kein Hook konfiguriert und hält kein Identity Provider den Zugang, landet eine Anfrage in der eigenen Warteschlange des Produkts: Die Eigentümerrolle nimmt sie dort an oder lehnt sie ab, und eine Stornierung wird sofort angewendet. Hält der Identity Provider den Zugang (`auth.assignments_source: claims`), wird eine Anfrage ohne konfigurierten Hook abgelehnt.

Die Entscheidung kommt über `POST /admin/data-products/decisions` zurück: `request_id`, `outcome` (`accepted` oder `declined`), `decider`, `decided_at` und, bei einer Ablehnung, `reason`. Der Aufrufer ist angemeldet und entscheidet als er selbst, als Eigentümerrolle des Produkts. Eine Entscheidung wird abgelehnt, wenn sie zu keiner ausstehenden Anfrage passt oder wenn die entscheidende Person die Rolle des Angebots nicht gewähren darf. Dieselbe Entscheidung, erneut gesendet, wird mit der Anfrage in ihrem aktuellen Stand beantwortet.

Hält Provisa den Zugang, ist ein angenommenes Gebot eine gewöhnliche Admin-Berechtigung für genau das, was geboten wurde, der entscheidenden Person zugeschrieben. Sie weist die Rolle zu oder gewährt eine Rolle, die die anfragende Person bereits hält, erneut, und fügt der `tables`-Berechtigungsliste der anfragenden Person für diese Rolle Einträge hinzu: die Datensätze (oder bei einer Stichprobe nur die Sichten, nie die Tabellen darunter) sowie die Datenqualitätsergebnisse und die Profile, wo das Angebot sie enthält. Eine anfragende Person, die die Rolle nicht hielt, erhält sie auf diese Einträge eingeschränkt.

Mit einer Dauer enden die Einträge danach, ebenso eine Rollenzuweisung, die das Annehmen vorgenommen hat. Eine erneut gewährte Rolle endet beim spätesten der Abläufe, die sie gewährt haben, und kein Ende ist später als irgendein Datum. Die Zusammenfassung eines Angebots nennt jede Verlängerung, die das Annehmen bewirken würde, zum Beispiel „verlängert Ihre Rolle viewer vom 21. Nov. 2026 auf kein Enddatum“.

Eine angenommene Stornierung entfernt, was allein die Berechtigung des Gebots hinzugefügt hat: ihre Einträge mit ihrem Ablauf und die Rolle, wenn die Berechtigung sie vergeben hat. Ein verlängertes Datum bringt sie nicht zurück. Hält der Identity Provider den Zugang, aktualisiert eine Entscheidung nur den Status der Anfrage.

Ein offenes Angebot, dessen Daten nicht mehr öffentlich sind, wird zur Prüfung aufgeführt (`review`). Das Annehmen eines synthetischen Angebots wird vorerst abgelehnt, weil noch kein Lesevorgang einer Rolle die synthetischen Daten des Produkts liefert.

### Rollen- und Spaltenanfragen {: #role-and-column-requests }

Unter **Admin > Requests** verlangt **Request access** eine neue Rolle, Leserechte auf Spalten oder beides in einem Formular. Nennen kann ein Antragsteller die Spalten, die der Katalog ihm auflistet.

- Eine Anfrage nach einer neuen Rolle geht an die Inhaber von `user_management`. Sie anzunehmen legt die Rolle an und weist sie dem Antragsteller zu. Die Rolle liest nichts, bis ihr Spalten gewährt werden.
- Eine Spaltenanfrage geht an die Data Stewards der Domäne der Spalten, eine Anfrage je Domäne. Sie anzunehmen fügt die Rolle den Lesern dieser Spalten hinzu. Eine Domäne ohne Data Steward wird abgelehnt.
- Spaltenanfragen, die mit einer neuen Rolle gesendet werden, ruhen, bis diese Rolle angenommen ist. Die Rollenanfrage abzulehnen oder zurückzuziehen beendet sie.

Ist ein Anfrage-Hook konfiguriert, werden beide als `"kind": "role"` und `"kind": "columns"` an ihn gesendet, und ihre Entscheidungen kommen über denselben Entscheidungsendpunkt zurück. Eine ruhende Anfrage wird gesendet, wenn sie freigegeben wird.

Wer über eine Spaltenanfrage oder ein Gebot entscheidet, sieht, wie weit dessen Rolle reicht: die Personen, die sie halten, und die Regeln, die sie zuweisen. Die Person kann ablehnen, weil die Rolle zu weit gefasst ist. Dem Antragsteller wird dann eine Rollenanfrage angeboten, die mit denselben Spalten ausgefüllt ist.

## Verträge {: #contracts }

Die Verträge werden aus den Angeboten abgeleitet. Für jedes Angebot hat jeder Datensatz einen ODCS-Vertrag, die Bedingungen des Angebots auf diesen Datensatz angewendet:

- sein Schema sind die Spalten des Datensatzes, wie die Rolle des Angebots sie liest: Eine Spalte, die die Rolle nicht liest, wird weggelassen, und eine maskierte Spalte wird als maskiert angegeben;
- seine Zeilenregeln werden in Worten angegeben (die Beschreibung jeder Regel);
- seine Datenstufe: der vollständige Datensatz, die Stichprobensichten des Angebots darüber oder synthetisch;
- die Datenqualitätszusagen des Produkts werden immer angegeben, und das Angebot sagt, ob ihre Ergebnisse gelesen werden können;
- die Profiltabellen des Datensatzes werden aufgeführt, wo das Angebot Profile enthält.

Was alle Verträge eines Produkts gemeinsam haben, wird einmal am Produkt geschrieben: sein Eigentümer, seine Beschreibung (`purpose`, `usage`, `limitations`), `freshness` (Sekunden, die ein Lesevorgang hinter seiner Quelle zurückliegen darf; ohne Angabe gilt die eigene Cache-Aktualität jedes Datensatzes) und der Support.

Die Verträge eines Angebots werden bei jedem Speichern des Angebots neu abgeleitet. Ein Vertrag, dessen Bedingungen sich geändert haben, erhält seine nächste Version: Eine inkompatible Änderung (eine Spalte entfernt oder maskiert, eine Zeilenregel hinzugefügt, weniger Daten, Datenqualitätsergebnisse oder Profile zurückgezogen, eine kürzere Dauer, eine geänderte Einschränkung) erhält die nächste Hauptversion, jede andere Änderung die nächste Nebenversion. Jede Version wird mit ihren Unterschieden zur vorherigen aufbewahrt.

Die Angebotsverträge ersetzen die von Hand geschriebenen Verträge pro Tabelle.

Der ODPS-Export schreibt einen Output Port pro Angebot und Datensatz, versioniert durch den Vertrag dieses Angebots und ihn benennend, und listet die Angebote unter `customProperties` (`offers`). Jeder Vertrag wird unter `/data-products/{id}/offers/{offer}/contracts/{source.schema.table}.yaml` bereitgestellt, seine Versionen unter `.../versions.json`. Jedes Feld eines Vertrags nennt seinen fundierten Begriff, und die Begriffe, die das Produkt erreicht, werden als Apache-Ossie-Ontologie unter `/data-products/{id}/ontology.ossie.yaml` bereitgestellt (siehe [Fundierte Begriffe](metadata-export.md#grounded-terms)).

## Angebots-API {: #offers-api }

| Methode und Pfad | Wer | Was |
| --- | --- | --- |
| `GET /admin/data-products/{id}/offers` | `data_product_read` | Die Angebote, jedes mit seinen Verträgen und der Verlängerungszusammenfassung des Aufrufers |
| `GET /admin/data-products/{id}/grantable-roles` | `data_product_rw` in der Domäne | Die Rollen, die der Aufrufer in ein Angebot setzen darf |
| `POST /admin/data-products/{id}/offers`, `PUT .../offers/{offer_id}`, `DELETE .../offers/{offer_id}` | `data_product_rw` in der Domäne und die Zeilenregeln des Produkts | Ein Angebot hinzufügen, ändern oder entfernen. Das Entfernen lehnt seine ausstehenden Gebote ab |
| `POST /admin/data-products/{id}/offers/{offer_id}/bids` | eine angemeldete anfragende Person | Bieten, mit Angabe von `purpose`; löst den Anfrage-Hook aus. Abgelehnt für ein offenes Angebot (`query_now`) |
| `GET /admin/data-products/{id}/bids` | die Eigentümerrolle sieht jedes Gebot, alle anderen ihre eigenen | Die Gebote, neueste zuerst |
| `POST /admin/data-products/{id}/bids/{bid_id}/accept`, `.../decline` (mit `reason`) | `data_product_read` und die Eigentümerrolle des Produkts | Ein Gebot in der lokalen Warteschlange entscheiden, über den Entscheidungs-Hook |
| `POST /admin/data-products/{id}/bids/{bid_id}/withdraw`, `.../cancel` (mit `reason`) | `data_product_read`, als anfragende Person | Ein ausstehendes oder angenommenes Gebot stornieren |
| `POST /admin/data-products/decisions` | `data_product_read` und die Eigentümerrolle des Produkts | Der Entscheidungs-Hook |
| `GET`, `PUT /admin/data-products/request-hook` | Org-Einstellungen | Der Anfrage-Hook der Org |
| `GET /admin/data-products/{id}/profiles` | `data_product_read` | Das neueste Profil jedes Datensatzes, für die Rolle des Aufrufers bereinigt: Eine maskierte oder PII-markierte Spalte zeigt ihren Typ, ihre Null-Rate und ihre Anzahl unterschiedlicher Werte und keinen Wert |

## Abschnitte des Detailbereichs {: #detail-panel-sections }

Das Öffnen eines Datenprodukts in der Admin-UI zeigt diese Panels:

| Panel | Was es zeigt |
| --- | --- |
| Output Ports | Mitgliedstabellen und ihre Spalten; Mitglieds-Commands; Beispielabfragen (GraphQL, SQL, Cypher, gRPC, JSON:API, REST) |
| Verträge | Die Angebote des Produkts, jedes öffnet sich zu dem Vertrag, den es für jeden Datensatz gibt |
| Verwandte Begriffe | Glossarbegriffe, die mit den Mitgliedstabellen des Produkts verknüpft sind |
| Verwandte Tabellen | Tabellen, die von Mitgliedstabellen über genehmigte Beziehungen erreichbar sind, aber noch nicht Teil des Produkts sind |
| Beziehungen | Genehmigte Beziehungen zwischen den Mitgliedstabellen dieses Produkts |
| Lineage | Spalten-Lineage-Graph, der Mitgliedstabellen als veröffentlichten Endpunkt sowie jede vorgelagerte Tabelle zeigt. Erfordert die Capability `view_governance` |
| Input Ports | Eingaben mit einem Hop → Transformation → Ausgaben, abgeleitet aus der Lineage. Erfordert `view_governance` |
| Datenqualität | Checker-Tabellen, deren Verträge die Output Ports dieses Produkts scannen; eine Zeile pro Prüfung pro Lauf. Enthält ein Regeln-Modal und die PII-Tag-Anzeige |

## Metadaten-Export {: #metadata-export }

Standardmäßig werden nur einem Produkt zugewiesene Tabellen an externe Kataloge veröffentlicht. `build_snapshot` wendet einen `data_products_only`-Filter an, der nicht zugewiesene Tabellen zusammen mit ihren Beziehungskanten, Lineage-Kanten und Governance-Tags zurückhält. Quellen und Domänen werden immer veröffentlicht.

Ein Produkt ohne exportierte Mitglieder wird nicht veröffentlicht. Ein leerer Eintrag würde vortäuschen, dass ein Produkt existiert, ohne dass etwas dahintersteht.

Nur Kataloge mit einem nativen Datenprodukt-Konzept veröffentlichen es als eigene Entität; die übrigen veröffentlichen die (bereits gefilterten) Mitgliedstabellen ohne Produktgruppierung:

| Katalog | Veröffentlicht als |
| --- | --- |
| Snowflake Horizon | SHARE + Organisations-Listing (natives Datenprodukt); `publish=false` belässt es als DRAFT, `publish=true` schaltet es live. Das Datenwörterbuch des Listings deckt jedes Mitglied und jede Spalte ab; die ersten fünf Mitglieder werden hervorgehoben, und maskierte Spalten sind in der Vorschau verborgen |
| BigQuery Analytics Hub | Analytics-Hub-Listing (nativ) |
| OpenMetadata | `DataProduct`-Entität (nativ) |
| DataHub | Native `dataProduct`-URN-Entität mit eigenen Properties-/Ownership-Aspekten |
| Collibra | Asset eines `Data Product`-Community-Typs, verknüpft mit Mitgliedstabellen |
| Apache Atlas | Best-effort benutzerdefiniertes `provisa_data_product`-Typedef, denn Atlas hat keinen nativen Datenprodukt-Typ |
| Atlan | Best-effort benutzerdefinierte `DataProduct`-Typedef-Vermutung, denn Atlan hat keinen dokumentierten stabilen Typ dafür |
| OpenLineage | Kein Listing. Mitgliedstabellen tragen eine benutzerdefinierte `provisa_data_product`-Facette, die das Produkt benennt |

## Felder {: #fields }

| Feld | Erforderlich | Anmerkungen |
| --- | --- | --- |
| `id` | Ja | Maschinenlesbarer stabiler Bezeichner, z. B. `customer_360` |
| `domain_id` | Ja | Besitzende Domäne; die Mitgliedschaftsregel wird dagegen durchgesetzt |
| `name` | Ja | Anzeigename |
| `owner_role` | Nein | Rolle, die für dieses Produkt rechenschaftspflichtig ist; unterscheidet sich vom Domänen-Steward. Wird hier eine Rolle genannt, darf sie die Produkte bearbeiten, die sie nennen (siehe [Zeilenregeln](security.md#a-rules-rights)) |
| `team_role` | Nein | Rolle, deren Inhaber das tägliche Arbeitsteam bilden; löst sich zu einzelnen Personen auf |
| `purpose` | Nein | Was dieses Produkt veröffentlicht und warum |
| `limitations` | Nein | Bekannte Einschränkungen, Vorbehalte oder Ausschlüsse |
| `usage` | Nein | Wie dieses Produkt zu konsumieren ist |
| `version` | Nein | z. B. `1.2.0` |
| `status` | Nein | `draft`, `live`, `deprecated` oder `retired`; Standard ist `draft` |
| `support` | Nein | Freitext-Support-Hinweise |
| `support_contact` | Nein | E-Mail oder URL; erforderlich für Organisations-Listing-Manifeste des Snowflake Horizon Catalog |
| `publish` | Nein | `true`, um Horizon-Catalog-Listings sofort zu veröffentlichen; neue Listings sind standardmäßig DRAFT |
| `custom_properties` | Nein | Beliebige Schlüssel-Wert-Metadaten, die nicht von den Standardfeldern abgedeckt werden |
| `freshness` | Nein | Sekunden, die ein Lesevorgang hinter seiner Quelle zurückliegen darf, zugesagt durch jeden Vertrag des Produkts |
