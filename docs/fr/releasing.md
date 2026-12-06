# Publication des versions {: #releasing }

Les publications sont déclenchées par l'envoi (push) d'une étiquette git. Le nom de l'étiquette détermine le canal. Pour savoir comment une modification parvient à une version, et quelles étapes sont en usage aujourd'hui, voir [Processus de publication](release-process.md).

## Conventions d'étiquetage {: #tag-conventions }

| Format d'étiquette | Canal | Type de GitHub Release |
| ----------- | --------- | ------------------- |
| `v1.2.3-alpha.1` | alpha | Pre-release |
| `v1.2.3-beta.1` | beta | Pre-release |
| `v1.2.3-rc.1` | rc | Pre-release |
| `v1.2.3` | stable | Latest release |

## Créer une version {: #creating-a-release }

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

Le workflow de CI (`build-dmg.yml`, nommé « Build Provisa Packages ») se déclenche sur toute étiquette `v*` et exécute les jobs suivants, la plupart en parallèle :

1. **Resolve release metadata** — détecte le canal à partir du suffixe de l'étiquette, dérive la version PEP 440 et les noms des assets
2. **Download / package Trino plugins** — récupère les connecteurs Calcite Trino et empaquette une archive tarball
3. **Pull core / obs / demo Docker images** — enregistre les archives tarball des images de service (arm64, plus amd64 core pour le palier conteneur Windows)
4. **Build macOS Core / Obs / Demo DMGs** — exécuté sur `macos-15` (Apple Silicon), sans connexion (airgapped)
5. **Build Linux AppImage** — core, sans connexion (airgapped)
6. **Build Windows Core installer** — natif, Python embarqué, sans Docker
7. **Build Windows Container-tier installer** — WSL2 + Trino, récupère les images à la demande (sans VirtualBox/OVA)
8. **Build JDBC driver** — JAR shaded Maven
9. **Build and test Python client**, puis **Publish to PyPI**
10. **Publish GitHub Release** — vérifie que le brouillon de la version porte chaque asset, puis le publie et définit l'indicateur pre-release pour beta/rc

## Comment les assets parviennent à la version {: #how-assets-reach-the-release }

Chaque job qui construit un asset de version l'attache lui-même au brouillon de la version, juste après l'avoir construit, avec l'action `attach-release-assets` (`.github/actions/attach-release-assets`). L'action crée le brouillon de l'étiquette s'il n'existe pas encore (par `ensure-release`, qui ne publie jamais le brouillon) et exécute `gh release upload <tag> <files> --clobber`. Chaque fichier n'est téléversé qu'une fois. GitHub n'offre aucune copie côté serveur d'un artefact de workflow vers un asset de version, et la conception précédente, qui téléchargeait chaque artefact dans le job de publication puis le téléversait de nouveau, a pris plus de 30 minutes pour v0.1.0-alpha.510.

L'étape d'attache ne s'exécute que pour une vraie version : son `if: inputs.publish` n'est vrai que lorsque l'exécution a été lancée sur l'étiquette qu'elle nomme avec `publish` coché. Une exécution à blanc n'attache rien. Elle téléverse à la place chaque asset vers l'exécution comme artefact de workflow, et ce téléversement échoue si le fichier est absent, de sorte qu'une exécution à blanc verte montre que chaque asset a été construit. Pour une version, un job ne conserve un artefact de workflow que si un autre job de la même exécution le lit : les jobs PyPI lisent les wheels du client et du notebook, et les installeurs lisent la construction de l'UI, les archives d'images et les plugins Trino.

Le job de publication (« Release: attach and publish », `release-publish.yml`) ne télécharge rien et n'attache rien. Il lit la liste des assets du brouillon et refuse de le publier s'il manque un installeur, une archive d'image, un JAR ou un wheel attendu (un wheel `provisa` par plateforme, le client et le notebook). Il publie ensuite la version. L'attestation Sigstore du JAR JDBC est établie dans le job qui construit le JAR.

Pour publier une version dont le job de publication ne s'est pas exécuté, lancez « Release: attach and publish » à la main avec la `version` de la version et `publish` coché. Les assets sont déjà sur le brouillon : le lancement les vérifie, publie la version et pousse les images du moteur et du proxy Flight.

## Assets de la version {: #release-assets }

Chaque version publie les assets suivants, tous attachés au GitHub Release (le wheel est également publié sur PyPI) :

| Asset | Plateforme / Usage |
| ------- | ---------------- |
| `Provisa-<tag>-macOS.dmg` | macOS Core (Apple Silicon, sans connexion) |
| `Provisa-Runtime-<tag>-macOS.dmg` | Runtime Python natif macOS (à monter aux côtés de Core) |
| `Provisa-Obs-<tag>-macOS.dmg` | Extension d'observabilité macOS |
| `Provisa-Demo-<tag>-macOS.dmg` | Extension de démonstration macOS (nécessite Obs) |
| `Provisa-<tag>-linux-x86_64.AppImage` | Core Linux x86_64 (sans connexion) |
| `Provisa-<tag>-windows-x64.exe` | Installateur natif Windows x64 (Python embarqué, sans Docker) |
| `Provisa-Container-<tag>-windows-x64.exe` | Mise à niveau vers le palier conteneur Windows x64 (WSL2 + Trino) |
| `provisa-jdbc-<tag>.jar` | Pilote JDBC pour Tableau, PowerBI et DBeaver |
| `provisa_client-<pep440>-py3-none-any.whl` | Client Python (également sur PyPI) |
| `provisa-core-images-<arch>-<tag>.sha256` | Manifeste des images Core Services (arm64, amd64) : chaque asset d'image et son sha256 |
| `provisa-core-image-<name>-<arch>-<tag>.tar.gz` | Une image Core Services (arm64, amd64 ; sans connexion) ; une image de 1 Gio ou plus est publiée en `.part1`, `.part2`, ... |
| `provisa-obs-images-<tag>.tar.gz` | Images de l'Observability Stack (optionnel) |
| `provisa-demo-images-<tag>.tar.gz` | Images du Demo Data Pack (optionnel) |
| `provisa-trino-plugins-<tag>.tar.gz` | Connecteurs du Coordination Engine (SharePoint, Splunk, File) |

La version du client Python est automatiquement convertie au format PEP 440 :
`v0.1.0-alpha.1` → `0.1.0a1`, `v0.1.0-beta.1` → `0.1.0b1`, `v0.1.0-rc.1` → `0.1.0rc1`.

## Configuration de la publication PyPI (à faire une seule fois) {: #pypi-publishing-setup-one-time }

Chaque paquet Python d'une version part sur PyPI avec la publication de confiance : le jeton OIDC GitHub du job (`id-token: write`) l'authentifie, et aucun jeton d'API n'est lu. Chaque projet désigne sur pypi.org le workflow qui le téléverse comme éditeur de confiance (**Your projects → Manage → Publishing**) :

| Projet | Workflow | Job | Environnement |
| ------- | -------- | --- | ----------- |
| `provisa-client`, `provisa-notebook`, `provisa-sdk`, `provisa-duckdb-ext` | `build-dmg.yml` | `publish-pypi` | tout |
| `provisa-pyspark` | `build-dmg.yml` | `publish-pypi` | `pypi` |
| `provisa-python-runtime` | `build-dmg.yml` | `publish-python-runtime-pypi` | `pypi-python-runtime` |
| `provisa-spacy-en-core-web-sm` | `build-dmg.yml` | `publish-spacy-model-pypi` | `pypi-spacy-model` |
| `provisa` | `build-dmg.yml` | `publish-provisa-pypi`, après `publish-pypi` (il épingle `provisa-notebook`) | tout |
| `provisa-pg-ext` | `build-pg-extensions.yml` | `publish-pypi` | tout |

Les jobs `publish-pypi` et `publish-provisa-pypi` s'exécutent dans l'environnement GitHub `pypi`, `publish-python-runtime-pypi` dans `pypi-python-runtime` et `publish-spacy-model-pypi` dans `pypi-spacy-model` : PyPI autorise un éditeur en attente par dépôt, workflow et environnement, et un jeton de cet environnement satisfait les éditeurs en attente enregistrés avec l'environnement `pypi` ou avec n'importe quel environnement. Un projet pas encore sur PyPI reçoit un éditeur en attente avec le même workflow. Les téléversements ne s'exécutent que pour une version (une exécution lancée sur son étiquette avec `publish` coché), une fois chaque branche construite, et la version n'est publiée du brouillon qu'après leur succès. PyPI refuse un jeton d'éditeur de confiance émis pour un workflow réutilisable ; chaque téléversement est donc un job du workflow de niveau supérieur, jamais d'une branche `release-*.yml`.

## Signature et chaîne d'approvisionnement {: #signing-and-supply-chain }

Ce que porte chaque artefact de release, tel que les workflows de release le construisent :

| Artefact | Signature |
| -------- | --------- |
| `provisa`, `provisa-client`, `provisa-notebook`, `provisa-sdk`, `provisa-pyspark` sur PyPI | Attestation PEP 740 signée par Sigstore pour chaque fichier (`attestations: true`), vérifiable sur pypi.org |
| `provisa-pg-ext`, `provisa-duckdb-ext` sur PyPI | Attestation PEP 740 signée par Sigstore pour chaque fichier |
| `.jar` du pilote JDBC | Attestation de provenance de build Sigstore (`actions/attest-build-provenance`) |
| Installeurs `.dmg` macOS | Signature de code Developer ID et notarisation Apple |
| Installeurs `.exe` Windows | Non signés |
| `.AppImage` Linux | Non signé |

Installez le serveur avec `pip install provisa` ; sous Linux, ajoutez `--extra-index-url https://download.pytorch.org/whl/cpu` pour obtenir torch réservé au CPU. Chaque roue est aussi jointe à la version GitHub pour les installeurs. Le build Windows signe avec Authenticode lorsqu'un certificat de signature de code est configuré (`WINDOWS_CERT_PFX_BASE64`, `WINDOWS_CERT_PFX_PASSWORD`, `WINDOWS_CERT_TIMESTAMP_URL`, lus par `packaging/windows/build-sfx.ps1`) ; aucun n'est configuré, il est donc livré non signé.

Dépendances et barrières CVE :

- Les dépendances Python sont verrouillées avec des hachages dans `uv.lock` ; la CI les installe avec `uv sync --frozen`.
- Le workflow `CVE Audit` (`.github/workflows/cve-audit.yml`) exécute `pip-audit` sur l'ensemble verrouillé à chaque push sur `main`, à chaque pull request et chaque semaine.
- À la release, les builds de `provisa` et de `provisa-client` produisent chacun un SBOM CycloneDX et exécutent `pip-audit` sur ce qui est livré. Le pilote JDBC est analysé avec `grype --fail-on medium`. Un résultat fait échouer le job, et la release ne publie rien : les envois vers PyPI et la release GitHub attendent tous deux ces jobs. Les SBOM et les rapports CVE sont joints à chaque release.
- Les installeurs de bureau construisent le wheel `provisa` depuis les sources sur le runner de release et résolvent ses dépendances avec `pip` au moment du build, et non depuis `uv.lock` ; la barrière CVE de la release analyse l'ensemble verrouillé, pas les dépendances embarquées dans les installeurs.
- `packaging/pypi/requirements-embedded.lock` est une résolution de `provisa[embedded]` épinglée par hachage pour les miroirs en réseau isolé (voir `packaging/pypi/MIRROR-CHECKLIST.md`). Elle est régénérée à la main, pas à chaque release.

## Secrets de dépôt requis {: #required-repository-secrets }

Configurez les éléments suivants sous **Settings → Secrets → Actions** :

| Secret | Requis pour | Description |
| -------- | ------------- | ------------- |
| `APPLE_CERT_P12_BASE64` | Builds signés | Fichier de certificat `.p12` encodé en Base64 (voir ci-dessous) |
| `APPLE_CERT_P12_PASSWORD` | Builds signés | Mot de passe défini lors de l'exportation du `.p12` depuis Keychain Access |
| `APPLE_DEVELOPER_ID` | Builds signés | Nom complet du certificat : `Developer ID Application: Your Name (TEAMID)` |
| `APPLE_NOTARYTOOL_APPLE_ID` | Builds notarisés | Adresse e-mail de l'Apple ID |
| `APPLE_NOTARYTOOL_PASSWORD` | Builds notarisés | Mot de passe spécifique à l'application depuis appleid.apple.com (pas votre mot de passe de connexion) |
| `APPLE_NOTARYTOOL_TEAM_ID` | Builds notarisés | ID d'équipe Apple à 10 caractères |

Les builds sans ces secrets réussissent mais produisent un DMG non signé/non notarisé (les utilisateurs verront un avertissement Gatekeeper).

## Exporter le certificat .p12 {: #exporting-the-p12-certificate }

1. Ouvrez **Keychain Access** → trousseau de connexion → **My Certificates**
2. Recherchez **Developer ID Application: Your Name (TEAMID)** et développez-le pour confirmer que la clé privée est imbriquée en dessous
3. Sélectionnez à la fois le certificat et sa clé privée → clic droit → **Export 2 Items** → enregistrez sous `.p12` → définissez un mot de passe fort
4. Encodez en Base64 et copiez dans le presse-papiers :

   ```bash
   base64 -i YourCert.p12 | pbcopy
   ```

5. Collez-le comme valeur de `APPLE_CERT_P12_BASE64` ; définissez `APPLE_CERT_P12_PASSWORD` avec le mot de passe de l'étape 3

## Trouver le nom de votre certificat {: #finding-your-certificate-name }

```bash
security find-identity -v -p codesigning | grep "Developer ID Application"
```

Copiez la chaîne complète entre guillemets. Cette chaîne est la valeur de `APPLE_DEVELOPER_ID`.

## Supprimer une étiquette incorrecte {: #deleting-a-bad-tag }

```bash
git tag -d v1.2.3-alpha.1
git push origin :refs/tags/v1.2.3-alpha.1
```

Supprimez ensuite le GitHub Release correspondant dans l'interface avant de réétiqueter.
