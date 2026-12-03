# Releases veröffentlichen {: #releasing }

Releases werden durch das Pushen eines Git-Tags ausgelöst. Der Tag-Name bestimmt den Kanal. Wie eine Änderung in ein Release gelangt und welche Stufen heute genutzt werden, steht unter [Release-Prozess](release-process.md).

## Tag-Konventionen {: #tag-conventions }

| Tag-Format | Kanal | GitHub-Release-Typ |
| ----------- | --------- | ------------------- |
| `v1.2.3-alpha.1` | alpha | Pre-release |
| `v1.2.3-beta.1` | beta | Pre-release |
| `v1.2.3-rc.1` | rc | Pre-release |
| `v1.2.3` | stable | Latest release |

## Ein Release erstellen {: #creating-a-release }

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

Der CI-Workflow (`build-dmg.yml`, benannt „Build Provisa Packages") wird bei jedem `v*`-Tag ausgelöst und führt folgende Jobs aus, die meisten davon parallel:

1. **Resolve release metadata.** Erkennt den Kanal anhand des Tag-Suffixes, leitet die PEP-440-Version und die Asset-Namen ab.
2. **Download / package Trino plugins.** Lädt die Calcite-Trino-Connectors herunter und packt ein Tarball.
3. **Pull core / obs / demo Docker images.** Speichert die Tarballs der Service-Images (arm64, plus amd64 core für die Windows-Container-Stufe)
4. **Build macOS Core / Obs / Demo DMGs.** Läuft auf `macos-15` (Apple Silicon), airgapped.
5. **Build Linux AppImage.** Core, airgapped.
6. **Build Windows Core installer.** Nativ, eingebettetes Python, ohne Docker.
7. **Build Windows Container-tier installer.** WSL2 + Trino, ruft Images bei Bedarf ab (ohne VirtualBox/OVA)
8. **Build JDBC driver.** Maven Shaded JAR.
9. **Build and test Python client**, dann **Publish to PyPI**
10. **Publish GitHub Release.** Prüft, dass das Release im Entwurf jedes Asset trägt, hebt dann den Entwurfsstatus auf und setzt das Pre-Release-Flag für beta/rc.

## Wie Assets in das Release gelangen {: #how-assets-reach-the-release }

Jeder Job, der ein Release-Asset baut, hängt es selbst an das Release im Entwurf an, direkt nach dem Bau, mit der Action `attach-release-assets` (`.github/actions/attach-release-assets`). Die Action legt den Entwurf für das Tag an, wenn er noch nicht existiert (über `ensure-release`, das den Entwurfsstatus nie aufhebt), und führt `gh release upload <tag> <files> --clobber` aus. Jede Datei wird einmal hochgeladen. GitHub kennt keine serverseitige Kopie von einem Workflow-Artefakt zu einem Release-Asset, und das frühere Design, das im Publish-Job jedes Artefakt herunterlud und erneut hochlud, brauchte für v0.1.0-alpha.510 mehr als 30 Minuten.

Der Anhängeschritt läuft nur bei einem echten Release. Sein `if: inputs.publish` ist nur wahr, wenn der Lauf auf dem Tag gestartet wurde, das er nennt, und `publish` gesetzt ist. Ein Probelauf hängt nichts an. Er lädt jedes Asset stattdessen als Workflow-Artefakt in den Lauf hoch, und dieser Upload schlägt fehl, wenn die Datei fehlt, sodass ein grüner Probelauf zeigt, dass jedes Asset gebaut wurde. Bei einem Release behält ein Job ein Workflow-Artefakt nur, wenn ein anderer Job desselben Laufs es liest: Die PyPI-Jobs lesen die Client- und Notebook-Wheels, und die Installer lesen den UI-Build, die Image-Tarballs und die Trino-Plugins.

Der Publish-Job („Release: attach and publish“, `release-publish.yml`) lädt nichts herunter und hängt nichts an. Er liest die Asset-Liste des Entwurfs und hebt den Entwurfsstatus nicht auf, wenn ein erwarteter Installer, ein Image-Tarball, ein JAR oder ein Wheel (ein `provisa`-Wheel pro Plattform, der Client und das Notebook) fehlt. Dann hebt er den Entwurfsstatus des Releases auf. Die Sigstore-Attestation des JDBC-JAR entsteht in dem Job, der das JAR baut.

Um ein Release zu veröffentlichen, dessen Publish-Job nicht lief, starten Sie „Release: attach and publish“ von Hand mit der `version` des Releases und gesetztem `publish`. Die Assets liegen bereits am Entwurf, daher prüft der Start sie, hebt den Entwurfsstatus des Releases auf und pusht die Engine- und Flight-Proxy-Images.

## Release-Assets

Jedes Release veröffentlicht die folgenden Assets, alle am GitHub Release angehängt (das Wheel wird zusätzlich auf PyPI veröffentlicht):

| Asset | Plattform / Verwendung |
| ------- | ---------------- |
| `Provisa-<tag>-macOS.dmg` | macOS Core (Apple Silicon, airgapped) |
| `Provisa-Runtime-<tag>-macOS.dmg` | Natives macOS-Python-Runtime (neben Core zu mounten) |
| `Provisa-Obs-<tag>-macOS.dmg` | macOS-Observability-Erweiterung |
| `Provisa-Demo-<tag>-macOS.dmg` | macOS-Demo-Erweiterung (erfordert Obs) |
| `Provisa-<tag>-linux-x86_64.AppImage` | Linux-x86_64-Core (airgapped) |
| `Provisa-<tag>-windows-x64.exe` | Nativer Windows-x64-Installer (eingebettetes Python, ohne Docker) |
| `Provisa-Container-<tag>-windows-x64.exe` | Windows-x64-Upgrade auf die Container-Stufe (WSL2 + Trino) |
| `provisa-jdbc-<tag>.jar` | JDBC-Treiber für Tableau, PowerBI und DBeaver |
| `provisa_client-<pep440>-py3-none-any.whl` | Python-Client (auch auf PyPI) |
| `provisa-core-images-<arch>-<tag>.sha256` | Manifest der Core-Services-Images (arm64, amd64): jedes Image-Asset mit seiner sha256 |
| `provisa-core-image-<name>-<arch>-<tag>.tar.gz` | Ein Core-Services-Image (arm64, amd64; airgapped); ein Image ab 1 GiB wird als `.part1`, `.part2`, ... ausgeliefert |
| `provisa-obs-images-<tag>.tar.gz` | Images des Observability Stack (optional) |
| `provisa-demo-images-<tag>.tar.gz` | Images des Demo Data Pack (optional) |
| `provisa-trino-plugins-<tag>.tar.gz` | Connectors der Coordination Engine (SharePoint, Splunk, File) |

Die Version des Python-Clients wird automatisch in das PEP-440-Format umgewandelt:
`v0.1.0-alpha.1` → `0.1.0a1`, `v0.1.0-beta.1` → `0.1.0b1`, `v0.1.0-rc.1` → `0.1.0rc1`.

## PyPI-Veröffentlichung einrichten (einmalig) {: #pypi-publishing-setup-one-time }

Jedes Python-Paket eines Releases geht per Trusted Publishing nach PyPI: Das GitHub-OIDC-Token des Jobs (`id-token: write`) authentifiziert ihn, und es wird kein API-Token gelesen. Jedes Projekt nennt den Workflow, der es hochlädt, auf pypi.org als Trusted Publisher (**Your projects → Manage → Publishing**):

| Projekt | Workflow | Job | Umgebung |
| ------- | -------- | --- | ----------- |
| `provisa-client`, `provisa-notebook`, `provisa-sdk`, `provisa-duckdb-ext` | `build-dmg.yml` | `publish-pypi` | beliebig |
| `provisa-pyspark` | `build-dmg.yml` | `publish-pypi` | `pypi` |
| `provisa-python-runtime` | `build-dmg.yml` | `publish-python-runtime-pypi` | `pypi-python-runtime` |
| `provisa-spacy-en-core-web-sm` | `build-dmg.yml` | `publish-spacy-model-pypi` | `pypi-spacy-model` |
| `provisa` | `build-dmg.yml` | `publish-provisa-pypi`, nach `publish-pypi` (es pinnt `provisa-notebook`) | beliebig |
| `provisa-pg-ext` | `build-pg-extensions.yml` | `publish-pypi` | beliebig |

Die Jobs `publish-pypi` und `publish-provisa-pypi` laufen in der GitHub-Umgebung `pypi`, `publish-python-runtime-pypi` in `pypi-python-runtime` und `publish-spacy-model-pypi` in `pypi-spacy-model`: PyPI erlaubt pro Repository, Workflow und Umgebung einen ausstehenden Publisher, und ein Token aus dieser Umgebung erfüllt die ausstehenden Publisher, die mit der Umgebung `pypi` oder mit beliebiger Umgebung registriert sind. Ein Projekt, das noch nicht auf PyPI ist, bekommt einen ausstehenden Publisher mit demselben Workflow. Die Uploads laufen nur bei einem Release (ein auf seinem Tag gestarteter Lauf mit gesetztem `publish`), nachdem jeder Zweig gebaut wurde, und das Release verliert den Entwurfsstatus erst, wenn sie erfolgreich waren. PyPI weist ein Trusted-Publisher-Token ab, das an einen wiederverwendbaren Workflow ausgestellt wurde; deshalb ist jeder Upload ein Job des Top-Level-Workflows, nie eines `release-*.yml`-Zweigs.

## Signierung und Lieferkette {: #signing-and-supply-chain }

Was jedes Release-Artefakt trägt, so wie die Release-Workflows es bauen:

| Artefakt | Signatur |
| -------- | --------- |
| `provisa`, `provisa-client`, `provisa-notebook`, `provisa-sdk`, `provisa-pyspark` auf PyPI | Sigstore-signierte PEP-740-Attestation pro Datei (`attestations: true`), auf pypi.org prüfbar |
| `provisa-pg-ext`, `provisa-duckdb-ext` auf PyPI | Sigstore-signierte PEP-740-Attestation pro Datei |
| JDBC-Treiber-`.jar` | Sigstore-Build-Provenance-Attestation (`actions/attest-build-provenance`) |
| macOS-`.dmg`-Installer | Developer-ID-Codesignatur und Apple-Notarisierung |
| Windows-`.exe`-Installer | Nicht signiert |
| Linux-`.AppImage` | Nicht signiert |

Installieren Sie den Server mit `pip install provisa`; unter Linux fügen Sie für das reine CPU-torch `--extra-index-url https://download.pytorch.org/whl/cpu` hinzu. Jedes Wheel hängt außerdem für die Installer am GitHub-Release. Der Windows-Build signiert mit Authenticode, wenn ein Code-Signing-Zertifikat konfiguriert ist (`WINDOWS_CERT_PFX_BASE64`, `WINDOWS_CERT_PFX_PASSWORD`, `WINDOWS_CERT_TIMESTAMP_URL`, gelesen von `packaging/windows/build-sfx.ps1`); keines ist konfiguriert, daher wird er unsigniert ausgeliefert.

Abhängigkeiten und CVE-Gates:

- Python-Abhängigkeiten sind mit Hashes in `uv.lock` gesperrt; CI installiert sie mit `uv sync --frozen`.
- Der Workflow `CVE Audit` (`.github/workflows/cve-audit.yml`) führt `pip-audit` über die gesperrte Menge bei jedem Push auf `main`, bei jedem Pull Request und wöchentlich aus.
- Beim Release erzeugen die Builds von `provisa` und `provisa-client` jeweils ein CycloneDX-SBOM und führen `pip-audit` über das Ausgelieferte aus. Der JDBC-Treiber wird mit `grype --fail-on medium` gescannt. Ein Fund lässt den Job fehlschlagen, und das Release veröffentlicht nichts, denn die PyPI-Uploads und das GitHub-Release warten beide auf diese Jobs. Die SBOMs und CVE-Berichte werden an jedes Release angehängt.
- Die Desktop-Installer bauen das `provisa`-Wheel auf dem Release-Runner aus dem Quellcode und lösen seine Abhängigkeiten zur Build-Zeit mit `pip` auf, nicht aus `uv.lock`; das CVE-Gate des Releases scannt die gesperrte Menge, nicht die gebündelten Abhängigkeiten der Installer.
- `packaging/pypi/requirements-embedded.lock` ist eine Hash-gepinnte Auflösung von `provisa[embedded]` für Airgap-Mirrors (siehe `packaging/pypi/MIRROR-CHECKLIST.md`). Sie wird von Hand neu erzeugt, nicht pro Release.

## Erforderliche Repository-Secrets {: #required-repository-secrets }

Konfigurieren Sie Folgendes unter **Settings → Secrets → Actions**:

| Secret | Erforderlich für | Beschreibung |
| -------- | ------------- | ------------- |
| `APPLE_CERT_P12_BASE64` | Signierte Builds | Base64-codierte `.p12`-Zertifikatsdatei (siehe unten) |
| `APPLE_CERT_P12_PASSWORD` | Signierte Builds | Beim Export des `.p12` aus Keychain Access festgelegtes Passwort |
| `APPLE_DEVELOPER_ID` | Signierte Builds | Vollständiger Zertifikatsname: `Developer ID Application: Your Name (TEAMID)` |
| `APPLE_NOTARYTOOL_APPLE_ID` | Notarisierte Builds | E-Mail-Adresse der Apple ID |
| `APPLE_NOTARYTOOL_PASSWORD` | Notarisierte Builds | App-spezifisches Passwort von appleid.apple.com (nicht Ihr Anmeldepasswort) |
| `APPLE_NOTARYTOOL_TEAM_ID` | Notarisierte Builds | 10-stellige Apple-Team-ID |

Builds ohne diese Secrets werden erfolgreich abgeschlossen, erzeugen jedoch ein unsigniertes/nicht notarisiertes DMG (Benutzer sehen eine Gatekeeper-Warnung).

## Das .p12-Zertifikat exportieren {: #exporting-the-p12-certificate }

1. Öffnen Sie **Keychain Access** → Anmeldeschlüsselbund → **My Certificates**
2. Suchen Sie **Developer ID Application: Your Name (TEAMID)** und erweitern Sie den Eintrag, um zu bestätigen, dass der private Schlüssel darunter eingebettet ist
3. Wählen Sie sowohl das Zertifikat als auch den zugehörigen privaten Schlüssel aus → Rechtsklick → **Export 2 Items** → als `.p12` speichern → ein sicheres Passwort festlegen
4. Base64-codieren und in die Zwischenablage kopieren:

   ```bash
   base64 -i YourCert.p12 | pbcopy
   ```

5. Fügen Sie den Wert als `APPLE_CERT_P12_BASE64` ein; setzen Sie `APPLE_CERT_P12_PASSWORD` auf das Passwort aus Schritt 3

## Den Namen Ihres Zertifikats finden {: #finding-your-certificate-name }

```bash
security find-identity -v -p codesigning | grep "Developer ID Application"
```

Kopieren Sie die vollständige Zeichenfolge in Anführungszeichen. Diese Zeichenfolge ist der Wert für `APPLE_DEVELOPER_ID`.

## Ein fehlerhaftes Tag löschen {: #deleting-a-bad-tag }

```bash
git tag -d v1.2.3-alpha.1
git push origin :refs/tags/v1.2.3-alpha.1
```

Löschen Sie anschließend das entsprechende GitHub Release in der Oberfläche, bevor Sie erneut taggen.
