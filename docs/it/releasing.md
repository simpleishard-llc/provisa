# Rilascio delle versioni {: #releasing }

I rilasci vengono attivati eseguendo il push di un tag git. Il nome del tag determina il canale. Per come una modifica arriva a un rilascio e quali fasi sono in uso oggi, vedere [Processo di rilascio](release-process.md).

## Convenzioni sui tag {: #tag-conventions }

| Formato tag | Canale | Tipo di GitHub Release |
| ----------- | --------- | ------------------- |
| `v1.2.3-alpha.1` | alpha | Pre-release |
| `v1.2.3-beta.1` | beta | Pre-release |
| `v1.2.3-rc.1` | rc | Pre-release |
| `v1.2.3` | stable | Latest release |

## Creare un rilascio {: #creating-a-release }

```bash
# Alpha
git tag v1.2.3-alpha.1 && git push origin v1.2.3-alpha.1

# Beta
git tag v1.2.3-beta.1 && git push origin v1.2.3-beta.1

# Release candidate
git tag v1.2.3-rc.1 && git push origin v1.2.3-rc.1

# Stable
git tag v1.2.3 && git push origin v1.2.3
```

Il workflow di CI (`build-dmg.yml`, denominato "Build Provisa Packages") si attiva su qualsiasi tag `v*` ed esegue i seguenti job, la maggior parte in parallelo:

1. **Resolve release metadata.** Rileva il canale dal suffisso del tag, deriva la versione PEP 440 e i nomi degli asset.
2. **Download / package Trino plugins.** Scarica i connettori Calcite Trino e crea un pacchetto tarball.
3. **Pull core / obs / demo Docker images.** Salva i tarball delle immagini dei servizi (arm64, più amd64 core per il livello container Windows)
4. **Build macOS Core / Obs / Demo DMGs.** Eseguito su `macos-15` (Apple Silicon), airgapped.
5. **Build Linux AppImage.** Core, airgapped.
6. **Build Windows Core installer.** Nativo, Python incorporato, senza Docker.
7. **Build Windows Container-tier installer.** WSL2 + Trino, recupera le immagini on demand (senza VirtualBox/OVA)
8. **Build JDBC driver.** JAR shaded Maven.
9. **Build and test Python client**, poi **Publish to PyPI**
10. **Publish GitHub Release.** Verifica che la release in bozza porti ogni asset, poi la pubblica e imposta il flag pre-release per beta/rc.

## Come gli asset raggiungono la release {: #how-assets-reach-the-release }

Ogni job che costruisce un asset di release lo allega alla release in bozza da sé, subito dopo averlo costruito, con l'action `attach-release-assets` (`.github/actions/attach-release-assets`). L'action crea la bozza per il tag quando non esiste ancora (tramite `ensure-release`, che non pubblica mai) ed esegue `gh release upload <tag> <files> --clobber`. Ogni file viene caricato una sola volta. GitHub non ha una copia lato server da un artifact di workflow a un asset di release, e il progetto precedente, che scaricava ogni artifact nel job di pubblicazione e lo ricaricava, ha richiesto più di 30 minuti per v0.1.0-alpha.510.

Il passo di allegato gira solo su una release vera: il suo `if: inputs.publish` è vero solo quando l'esecuzione è partita sul tag che nomina con `publish` spuntato. Una prova non allega nulla. Carica invece ogni asset nell'esecuzione come artifact di workflow, e quel caricamento fallisce quando il file manca, quindi una prova verde mostra che ogni asset è stato costruito. In una release, un job conserva un artifact di workflow solo quando un altro job della stessa esecuzione lo legge: i job PyPI leggono i wheel del client e del notebook, e gli installer leggono la build della UI, i tarball delle immagini e i plugin Trino.

Il job di pubblicazione ("Release: attach and publish", `release-publish.yml`) non scarica e non allega nulla. Legge l'elenco degli asset della bozza e si rifiuta di pubblicarla se manca un installer, un tarball di immagini, un JAR o un wheel atteso (un wheel `provisa` per piattaforma, il client e il notebook). Poi pubblica la release. L'attestazione Sigstore del JAR JDBC viene fatta nel job che costruisce il JAR.

Per pubblicare una release il cui job di pubblicazione non è girato, lanciate a mano "Release: attach and publish" con la `version` della release e `publish` spuntato. Gli asset sono già sulla bozza, quindi il lancio li verifica, pubblica la release e invia le immagini dell'engine e del proxy Flight.

## Asset del rilascio {: #release-assets }

Ogni rilascio pubblica i seguenti asset, tutti allegati al GitHub Release (il wheel viene pubblicato anche su PyPI):

| Asset | Piattaforma / Uso |
| ------- | ---------------- |
| `Provisa-<tag>-macOS.dmg` | macOS Core (Apple Silicon, airgapped) |
| `Provisa-Runtime-<tag>-macOS.dmg` | Runtime Python nativo macOS (da montare insieme a Core) |
| `Provisa-Obs-<tag>-macOS.dmg` | Estensione Observability per macOS |
| `Provisa-Demo-<tag>-macOS.dmg` | Estensione Demo per macOS (richiede Obs) |
| `Provisa-<tag>-linux-x86_64.AppImage` | Core Linux x86_64 (airgapped) |
| `Provisa-<tag>-windows-x64.exe` | Installer nativo Windows x64 (Python incorporato, senza Docker) |
| `Provisa-Container-<tag>-windows-x64.exe` | Upgrade Windows x64 al livello container (WSL2 + Trino) |
| `provisa-jdbc-<tag>.jar` | Driver JDBC per Tableau, PowerBI e DBeaver |
| `provisa_client-<pep440>-py3-none-any.whl` | Client Python (anche su PyPI) |
| `provisa-core-images-<arch>-<tag>.sha256` | Manifest delle immagini Core Services (arm64, amd64): ogni asset immagine con il suo sha256 |
| `provisa-core-image-<name>-<arch>-<tag>.tar.gz` | Un'immagine Core Services (arm64, amd64; airgap); un'immagine da 1 GiB in su è pubblicata come `.part1`, `.part2`, ... |
| `provisa-obs-images-<tag>.tar.gz` | Immagini dell'Observability Stack (opzionale) |
| `provisa-demo-images-<tag>.tar.gz` | Immagini del Demo Data Pack (opzionale) |
| `provisa-trino-plugins-<tag>.tar.gz` | Connettori del Coordination Engine (SharePoint, Splunk, File) |

La versione del client Python viene convertita automaticamente nel formato PEP 440:
`v0.1.0-alpha.1` → `0.1.0a1`, `v0.1.0-beta.1` → `0.1.0b1`, `v0.1.0-rc.1` → `0.1.0rc1`.

## Configurazione della pubblicazione su PyPI (una tantum) {: #pypi-publishing-setup-one-time }

Ogni pacchetto Python di una release va su PyPI con il trusted publishing: il token OIDC di GitHub del job (`id-token: write`) lo autentica e nessun token API viene letto. Ogni progetto indica su pypi.org il workflow che lo carica come trusted publisher (**Your projects → Manage → Publishing**):

| Progetto | Workflow | Job | Ambiente |
| ------- | -------- | --- | ----------- |
| `provisa-client`, `provisa-notebook`, `provisa-sdk`, `provisa-duckdb-ext` | `build-dmg.yml` | `publish-pypi` | qualsiasi |
| `provisa-pyspark` | `build-dmg.yml` | `publish-pypi` | `pypi` |
| `provisa-python-runtime` | `build-dmg.yml` | `publish-python-runtime-pypi` | `pypi-python-runtime` |
| `provisa-spacy-en-core-web-sm` | `build-dmg.yml` | `publish-spacy-model-pypi` | `pypi-spacy-model` |
| `provisa` | `build-dmg.yml` | `publish-provisa-pypi`, dopo `publish-pypi` (fissa `provisa-notebook`) | qualsiasi |
| `provisa-pg-ext` | `build-pg-extensions.yml` | `publish-pypi` | qualsiasi |

I job `publish-pypi` e `publish-provisa-pypi` girano nell'ambiente GitHub `pypi`, `publish-python-runtime-pypi` in `pypi-python-runtime` e `publish-spacy-model-pypi` in `pypi-spacy-model`: PyPI consente un publisher in sospeso per repository, workflow e ambiente, e un token di quell'ambiente soddisfa i publisher in sospeso registrati con l'ambiente `pypi` o con qualsiasi ambiente. Un progetto non ancora su PyPI riceve un publisher in sospeso con lo stesso workflow. I caricamenti avvengono solo per una release (un'esecuzione avviata sul suo tag con `publish` selezionato), dopo che ogni ramo è stato costruito, e la release esce dallo stato di bozza solo dopo il loro successo. PyPI rifiuta un token di trusted publisher emesso per un workflow riutilizzabile, quindi ogni caricamento è un job del workflow di primo livello, mai di un ramo `release-*.yml`.

## Firma e supply chain {: #signing-and-supply-chain }

Ciò che ogni artefatto di rilascio porta con sé, così come lo costruiscono i workflow di rilascio:

| Artefatto | Firma |
| -------- | --------- |
| `provisa`, `provisa-client`, `provisa-notebook`, `provisa-sdk`, `provisa-pyspark` su PyPI | Attestazione PEP 740 firmata con Sigstore per ogni file (`attestations: true`), verificabile su pypi.org |
| `provisa-pg-ext`, `provisa-duckdb-ext` su PyPI | Attestazione PEP 740 firmata con Sigstore per ogni file |
| `.jar` del driver JDBC | Attestazione di build provenance Sigstore (`actions/attest-build-provenance`) |
| Installer macOS `.dmg` | Firma del codice Developer ID e notarizzazione Apple |
| Installer Windows `.exe` | Non firmati |
| Linux `.AppImage` | Non firmato |

Installare il server con `pip install provisa`; su Linux aggiungere `--extra-index-url https://download.pytorch.org/whl/cpu` per il torch solo CPU. Ogni wheel è anche allegato alla release GitHub per gli installer. La build Windows firma con Authenticode quando è configurato un certificato di firma del codice (`WINDOWS_CERT_PFX_BASE64`, `WINDOWS_CERT_PFX_PASSWORD`, `WINDOWS_CERT_TIMESTAMP_URL`, letti da `packaging/windows/build-sfx.ps1`); nessuno è configurato, quindi viene distribuita non firmata.

Dipendenze e controlli CVE:

- Le dipendenze Python sono bloccate con hash in `uv.lock`; la CI le installa con `uv sync --frozen`.
- Il workflow `CVE Audit` (`.github/workflows/cve-audit.yml`) esegue `pip-audit` sull'insieme bloccato a ogni push su `main`, a ogni pull request e ogni settimana.
- Al rilascio, le build di `provisa` e `provisa-client` producono ciascuna un SBOM CycloneDX ed eseguono `pip-audit` su ciò che viene distribuito. Il driver JDBC viene analizzato con `grype --fail-on medium`. Un riscontro fa fallire il job e il rilascio non pubblica nulla, perché sia i caricamenti su PyPI sia la release GitHub attendono questi job. Gli SBOM e i report CVE sono allegati a ogni rilascio.
- Gli installer desktop costruiscono il wheel `provisa` dai sorgenti sul runner di rilascio e risolvono le sue dipendenze con `pip` al momento della build, non da `uv.lock`; il controllo CVE del rilascio analizza l'insieme bloccato, non le dipendenze incluse negli installer.
- `packaging/pypi/requirements-embedded.lock` è una risoluzione di `provisa[embedded]` con hash fissati per i mirror airgap (vedere `packaging/pypi/MIRROR-CHECKLIST.md`). Viene rigenerato a mano, non a ogni rilascio.

## Secret del repository richiesti {: #required-repository-secrets }

Configurare quanto segue in **Settings → Secrets → Actions**:

| Secret | Richiesto per | Descrizione |
| -------- | ------------- | ------------- |
| `APPLE_CERT_P12_BASE64` | Build firmate | File certificato `.p12` codificato in Base64 (vedi sotto) |
| `APPLE_CERT_P12_PASSWORD` | Build firmate | Password impostata durante l'esportazione del `.p12` da Keychain Access |
| `APPLE_DEVELOPER_ID` | Build firmate | Nome completo del certificato: `Developer ID Application: Your Name (TEAMID)` |
| `APPLE_NOTARYTOOL_APPLE_ID` | Build notarizzate | Email dell'Apple ID |
| `APPLE_NOTARYTOOL_PASSWORD` | Build notarizzate | Password specifica dell'app da appleid.apple.com (non la password di accesso) |
| `APPLE_NOTARYTOOL_TEAM_ID` | Build notarizzate | ID team Apple di 10 caratteri |

Le build senza questi secret vengono completate correttamente ma producono un DMG non firmato/non notarizzato (gli utenti vedranno un avviso di Gatekeeper).

## Esportazione del certificato .p12 {: #exporting-the-p12-certificate }

1. Aprire **Keychain Access** → portachiavi di accesso → **My Certificates**
2. Cercare **Developer ID Application: Your Name (TEAMID)** ed espanderlo per confermare che la chiave privata sia annidata sotto di esso
3. Selezionare sia il certificato che la relativa chiave privata → clic destro → **Export 2 Items** → salvare come `.p12` → impostare una password sicura
4. Codificare in Base64 e copiare negli appunti:

   ```bash
   base64 -i YourCert.p12 | pbcopy
   ```

5. Incollarlo come valore di `APPLE_CERT_P12_BASE64`; impostare `APPLE_CERT_P12_PASSWORD` con la password del passaggio 3

## Trovare il nome del proprio certificato {: #finding-your-certificate-name }

```bash
security find-identity -v -p codesigning | grep "Developer ID Application"
```

Copiate la stringa completa tra virgolette. Quella stringa è il valore di `APPLE_DEVELOPER_ID`.

## Eliminazione di un tag errato {: #deleting-a-bad-tag }

```bash
git tag -d v1.2.3-alpha.1
git push origin :refs/tags/v1.2.3-alpha.1
```

Eliminare quindi il GitHub Release corrispondente nell'interfaccia prima di ricreare il tag.
