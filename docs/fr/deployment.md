# Déploiement {: #deployment }

## Choisir un chemin de déploiement {: #choosing-a-deployment-path }

Provisa prend en charge sept chemins de déploiement. Choisissez selon votre public et votre contexte opérationnel :

| Chemin | Artefact / script | Convient le mieux à |
| ------ | ------------------- | ---------- |
| **Développement** | `start-ui.sh` | Développement depuis les sources, évaluation avec le jeu de démonstration complet |
| **Installeur macOS** | `Provisa-<version>-macOS.dmg` | Postes de développement, évaluation |
| **Installeur Windows** | `Provisa-<version>-windows-x64.exe` | Postes de développement, évaluation |
| **AppImage Linux** | `Provisa.AppImage` | Serveurs sur site, VM cloud, environnements coupés du réseau |
| **Hôte Linux avec Trino** | [`scripts/install-host.sh`](install-host.md) | Une VM ou un serveur physique que vous exploitez déjà, avec Trino comme moteur |
| **VM cloud (AWS)** | `terraform/deploy.sh` | Déploiement cloud multinœud avec répartiteurs de charge |
| **Kubernetes** | `helm/provisa/` | Équipes exploitant déjà K8s |

### VM ou Kubernetes {: #vm-vs-kubernetes }

Les deux conviennent à la production. Le chemin VM/AppImage est plus simple : aucun cluster à provisionner, aucune politique CNI ou RBAC à configurer, et l'AppImage est entièrement autonome. Il s'insère naturellement dans l'outillage de gestion de serveurs existant (Ansible, Puppet, agents Datadog, forwarders Splunk, etc.).

Choisissez Kubernetes seulement si votre équipe exploite déjà un cluster K8s et veut que Provisa s'inscrive dans ce mode d'exploitation (déploiements progressifs, HPA, observabilité unifiée). Les deux offrent les mêmes capacités ; Kubernetes ajoute une charge d'exploitation.

### Obtention des images et analyse de sécurité {: #image-acquisition-and-security-scanning }

Chaque chemin de production a besoin des artefacts Provisa avant que le moindre déploiement puisse s'exécuter. « Air-gapped » décrit ce qui se passe à l'installation sur la machine cible ; vous récupérez donc les artefacts d'abord.

**Installateurs macOS et Windows :** Téléchargez-les depuis la [page des versions GitHub](https://github.com/provisa/provisa/releases). Ils sont entièrement autonomes et n'ont plus besoin d'internet après le téléchargement. Ils sont destinés au développement et à l'évaluation ; aucun contrôle par scan d'images n'est donc attendu.

**Chemin AppImage :** Téléchargez-le depuis la [page des versions GitHub](https://github.com/provisa/provisa/releases) et copiez-le sur la machine cible. L'AppImage embarque chaque image de composant sous forme de tarball dans un système de fichiers squashfs, que la plupart des scanners de registre ne peuvent pas inspecter sur place. Demandez à votre équipe de compte Provisa les empreintes des images de composants pour les vérifier vous-même avec votre scanner.

**Chemin Terraform :** Téléversez l'AppImage dans S3 avant de lancer `terraform/deploy.sh`. Les nœuds EC2 le téléchargent au démarrage via leur rôle IAM ; ils ont donc besoin d'un accès sortant à S3, direct ou via un point de terminaison de passerelle VPC. Appliquez la même politique de scan que pour le chemin AppImage.

**Extensions DuckDB et bundles de connecteurs.** Chaque installeur fonctionne de la même façon : il reste léger, et une seule commande d'étape, `python -m provisa.runtime_deps.stage_assets [home]`, place les extensions DuckDB et les bundles de connecteurs (file, SharePoint, Salesforce, ServiceNow, Jira, CloudOps, Splunk, GovData) dans des répertoires locaux à l'extérieur de l'application installée. Elle s'exécute une fois, à l'installation ou au premier lancement, sur les installations macOS, Windows, Linux et `pip` ; l'image de conteneur est construite avec ces assets à l'intérieur. DuckDB et les connecteurs ne téléchargent jamais rien à l'exécution : une extension ou un bundle manquant échoue en nommant l'élément et cette commande.

Les assets proviennent de dépôts de paquets qu'un proxy Artifactory d'entreprise propose en général. Les extensions DuckDB sont les parties de version de `provisa-duckdb-ext` sur PyPI, récupérées avec `pip download` depuis l'index pour lequel pip est configuré (`pip.conf`, `PIP_INDEX_URL`). Les bundles de connecteurs sont des artefacts Maven (`io.simpleishard:pgwire-<connector>-<platform>` et les fichiers `pgwire-shared-<platform>` qu'ils ont en commun) récupérés depuis `PROVISA_MAVEN_REPOSITORY`, sinon le miroir de `central` dans `~/.m2/settings.xml`, sinon Maven Central.

`python -m provisa.federation.duckdb_extensions` et `python -m provisa.runtime_deps.pgwire_bundles` vérifient une installation et nomment tout ce qui manque. Une extension déclarée par un [connecteur personnalisé](sources.md#custom-connectors) n'est pas déployée ; placez-la vous-même dans `PROVISA_DUCKDB_EXT_DIR`. Une source MotherDuck a besoin que son service soit joignable : l'extension demande à `api.motherduck.com` sa construction au chargement.

**Sites coupés du réseau.** Remplissez les répertoires une fois, sur une machine du même système d'exploitation et de la même architecture qui atteint les dépôts de paquets, avec la même version de Provisa :

```bash
python -m provisa.runtime_deps.stage_assets ./provisa-assets
```

Copiez les deux répertoires qu'elle remplit (`duckdb-ext` et `runtime-deps`) vers ceux qui leur correspondent sur la cible (`~/.provisa/` pour une installation native, `PROVISA_DUCKDB_EXT_DIR` et `PROVISA_RUNTIME_DEPS_CACHE` ailleurs), en gardant leur organisation. Un répertoire déjà rempli est utilisé sans rien récupérer.

**Chemin Helm / Kubernetes :** Poussez les images individuelles vers un registre que le cluster peut joindre. Ce chemin est le plus compatible avec le scan par registre (Prisma Cloud, Aqua, Trivy, AWS Inspector), car les images sont des objets que les scanners comprennent déjà. Pour un cluster isolé, répliquez les images dans un registre interne et remplacez les références dans `values.yaml`.

### Bibliothèque d'embeddings dans chaque installation {: #embedding-library-in-every-install }

Chaque installation livre la bibliothèque sur laquelle tourne le modèle d'embeddings par défaut : sentence-transformers sur un PyTorch réservé au CPU. Cela couvre les installeurs macOS et Windows, l'AppImage Linux, l'image de conteneur et `pip install 'provisa[embedded]'`. Les embeddings des termes du glossaire, la recherche dans le catalogue et la bibliothèque de référence n'exigent rien de plus.

Prévoyez environ 700 Mo de disque supplémentaires, surtout pour PyTorch. Aucune installation ne contient de build CUDA. Les installeurs Linux et l'image de conteneur prennent PyTorch sur l'index CPU de PyTorch (`https://download.pytorch.org/whl/cpu`), et une installation pip depuis PyPI sous Linux a aussi besoin de cet index (voir [Référence CLI](cli.md)) :

```bash
pip install 'provisa[embedded]' \
  --extra-index-url https://download.pytorch.org/whl/cpu
```

Les poids du modèle (environ 180 Mo) ne sont pas inclus. Provisa les télécharge depuis le hub Hugging Face à la première utilisation du modèle. Sur un réseau isolé, définissez `embedding.hub_endpoint` sur un miroir interne ; voir [Runtime Settings](admin.md#runtime-settings).

---

## Développement (depuis les sources) {: #development-from-source }

### Recommandé : `start-ui.sh` {: #recommended-start-uish }

C'est la façon la plus simple d'exécuter Provisa depuis les sources. Une seule commande démarre toute l'infrastructure, l'API du backend et le serveur de développement de l'interface. Ctrl+C arrête tout proprement.

**Prérequis :** Docker Desktop, Node.js, environnement virtuel Python dans `.venv/`

```bash
./start-ui.sh
```

Ce qu'il fait :

- Démarre `docker-compose.core.yml` + `docker-compose.dev.yml` (tous les services de base et de démonstration) et attend leur bonne santé
- Amorce Kafka avec des données de démonstration
- Synchronise les dépendances Python depuis `.venv/`
- Démarre l'API du backend sur le port 8001 (journaux dans `.logs/server.log`)
- Démarre le serveur de développement Vite de l'interface sur le port 3000
- Affiche les URL et attend ; Ctrl+C arrête tout et démonte compose

```yaml
Backend: http://localhost:8001
UI:      http://localhost:3000
```

**Options :**

`--reset-volumes` — exécute `docker compose down -v` avant de démarrer, détruisant tous les volumes Docker (données PostgreSQL, objets MinIO, état Redis, etc.). À utiliser lorsque vous voulez repartir de zéro : après un changement de schéma en cours de développement, ou lorsque Docker a planté en laissant des volumes corrompus. **Toutes les données seront perdues.**

`--observability` — ajoute l'instrumentation complète de traçage et de métriques. Télécharge l'agent Java OpenTelemetry et applique un correctif au `jvm.config` de Trino pour le charger, instrumente le backend Provisa avec l'export OTLP, et démarre le collecteur OTel, Prometheus, Tempo et Grafana (`http://localhost:3100`). Le correctif de `jvm.config` est automatiquement annulé à Ctrl+C.

### Extensions DuckDB sur une copie des sources {: #duckdb-extensions-on-a-source-checkout }

Provisa ne télécharge jamais une extension DuckDB pendant son exécution. Il ne charge que ce qui est déjà déployé, et une extension manquante échoue en nommant l'extension et cette étape. Sur une copie des sources, exécutez ceci une fois sur une machine connectée (et de nouveau après un changement de version de DuckDB) :

```bash
python scripts/stage_duckdb_extensions.py
```

Elle installe chaque extension depuis les dépôts propres à DuckDB dans son répertoire par utilisateur, ou dans `PROVISA_DUCKDB_EXT_DIR` quand il est défini, puis charge chacune pour la confirmer. Une installation utilise à la place `python -m provisa.runtime_deps.stage_assets`.

### Étapes manuelles (backend seul, sans interface) {: #manual-steps-backend-only-no-ui }

Si vous n'avez besoin que de l'API :

1. Installez [Docker Desktop](https://docs.docker.com/get-docker/)
2. Démarrez les services de base :

   ```bash
   docker compose -f docker-compose.core.yml up -d
   ```

3. Démarrez l'API :

   ```bash
   uvicorn main:app --reload --port 8001
   ```

4. Vérifiez : `curl http://localhost:8001/health`

### Pile complète (Provisa en conteneur) {: #full-stack-provisa-in-container }

Pour exécuter l'API en conteneur plutôt que sur l'hôte :

```bash
docker compose -f docker-compose.core.yml -f docker-compose.app.yml up -d
```

### Services

**Base (`docker-compose.core.yml`) — toujours requis :**

| Service | Port | Rôle |
| --------- | ------ | --------- |
| PostgreSQL | 5432 | Métadonnées de configuration + catalogue Iceberg |
| PgBouncer | 6432 | Mutualisation des connexions |
| Moteur de fédération | 8080 | Fédération de requêtes |
| Redis | 6379 | Cache des résultats de requêtes |
| MinIO | 9000/9001 | Stockage objet compatible S3 |

**Démonstration (`docker-compose.dev.yml`) — facultatif, inclus par `start-ui.sh` :**

| Service | Port | Rôle |
| --------- | ------ | --------- |
| MongoDB | 27017 | Source NoSQL de démonstration |
| Kafka | 9092 | Source de flux de démonstration |
| Schema Registry | 8081 | Gestion des schémas Avro/Protobuf de démonstration |
| Debezium | — | Connecteur CDC de démonstration |
| Elasticsearch | 9200 | Source de recherche de démonstration |
| Neo4j | 7474/7687 | Source graphe de démonstration |
| Fuseki | 3030 | Triplestore SPARQL de démonstration |
| Collecteur OpenTelemetry | — | Collecte des traces (avec `--observability`) |
| Prometheus | 9090 | Métriques (avec `--observability`) |
| Tempo | — | Stockage des traces (avec `--observability`) |
| Grafana | 3100 | Tableaux de bord (avec `--observability`) |

Les magasins, le moteur de fédération et ces services de télémétrie publient sur `PROVISA_STORE_BIND_IP` (`127.0.0.1` sauf indication contraire), avec des mots de passe générés pour le déploiement. Voir [Durcissement du déploiement](security.md#deployment-hardening).

### Backend de télémétrie (`otlp2sql`) {: #telemetry-backend-otlp2sql }

La pile `--observability` ci-dessus (collecteur → Tempo/Prometheus/Grafana) est un
chemin de télémétrie. L'autre est `otlp2sql` (`provisa.observability.otlp2sql`) : un
récepteur OTLP/HTTP qui écrit traces, métriques et journaux dans une base SQL
choisie par une URL SQLAlchemy, en extrayant les attributs de span `provisa.*` à
l'ingestion, si bien qu'aucune tâche de compactage séparée ne s'exécute. Les écritures
sont groupées (`OTLP2SQL_BATCH_MAX_ROWS`, 1000 par défaut ; `OTLP2SQL_BATCH_MAX_SECS`, 2 s par défaut).

La télémétrie dispose de son propre magasin, distinct de la base du plan de contrôle. Sélectionnez
le backend avec `PROVISA_OPS_DB_URL` :

| `PROVISA_OPS_DB_URL` | Backend | Remarques |
| --- | --- | --- |
| *(non défini)* | DuckDB dédié sous `~/.provisa/telemetry/` | par défaut ; sans serveur, sans Docker |
| `clickhouse+native://user@host/otel` | ClickHouse | ingestion à haut débit avec fusions d'arrière-plan automatiques |
| `postgresql+psycopg2://user@host/otel` | PostgreSQL | volume modéré |
| `trino://user@host:8080/otel` | Trino / Iceberg | fonctionne techniquement, **non recommandé** — voir ci-dessous |

**Avec `trino://` :** le dialecte Trino de SQLAlchemy produit du DDL Trino et des `INSERT` valides ; il peut donc servir de backend `otlp2sql`, mais nous ne le recommandons que pour de faibles débits d'ingestion. Chaque vidage de lot devient un `INSERT` Trino distribué plus un instantané Iceberg ; une télémétrie à haut débit produit donc beaucoup de petits fichiers et d'instantanés, et demande quand même un `ALTER TABLE ... EXECUTE optimize` / `expire_snapshots` périodique, que `otlp2sql` n'exécute pas. Il place aussi le moteur de requêtes sur le chemin critique de l'ingestion.

Pour une télémétrie à fort volume vers Trino/Iceberg, utilisez plutôt `otlp2parquet` : il
écrit du parquet sur du stockage objet sans passer par Trino, et un compactage Trino
planifié replie les fichiers bruts dans les tables Iceberg vivantes. Pour un moteur
unique qui gère à la fois l'ingestion à haut débit et le compactage, préférez ClickHouse.

Pointez les exportateurs OTLP de l'application et de Trino (`OTEL_EXPORTER_OTLP_ENDPOINT`) vers
l'endpoint `otlp2sql`, et enregistrez le domaine ops contre le même
`PROVISA_OPS_DB_URL` pour qu'il lise ce que le récepteur a écrit.

Pour envoyer aussi la télémétrie à Datadog, Honeycomb, Grafana Cloud ou un autre fournisseur sans perdre les tables de traces, voir [Envoyer la télémétrie à votre propre fournisseur](configuration.md#sending-telemetry-to-your-own-provider).

---

## Installeur macOS {: #macos-installer }

Pour les postes de développement et l'évaluation. Entièrement isolé ; aucun accès internet n'est nécessaire après le téléchargement.

L'installateur de base est une **installation native** : le moteur de fédération DuckDB, un magasin du modèle PostgreSQL embarqué (pgserver) et un cache en mémoire (fakeredis), sans Docker, VM, Trino, Redis ni MinIO. Le moteur de fédération se choisit dans l'assistant : DuckDB (natif, par défaut), Trino sur Docker ou un moteur externe. L'observabilité est une auto-télémétrie toujours active, visible dans Admin ; la pile Docker collector, Prometheus et Grafana est une démonstration facultative distincte, qui ne l'active ni ne la désactive. Le pack de données de démo est facultatif et désactivé par défaut. Trino, la pile d'observabilité Docker et la démo sont des extensions lourdes. Elles sont d'abord cherchées en local (le répertoire à côté de l'installateur, les volumes montés, `~/Downloads`), puis seulement récupérées depuis la version GitHub, pour que les entreprises puissent préparer les tarballs à l'avance pour des installations isolées.

### Étapes {: #steps }

1. Téléchargez `Provisa-<version>-macOS.dmg` depuis la [page des versions GitHub](https://github.com/provisa/provisa/releases)
2. Ouvrez le DMG et faites glisser **Provisa.app** dans `/Applications`
3. Double-cliquez sur **Provisa.app**. La configuration de premier lancement s'exécute une fois ; l'assistant propose les choix de moteur, d'observabilité et de démonstration ci-dessus
4. Ouvrez le Terminal :

   ```bash
   provisa start    # start all services
   provisa status   # confirm all services are running
   provisa open     # open the UI in the browser
   ```

### Persistance des données {: #data-persistence }

Toutes les données sont stockées dans `~/.provisa/`. Pour tout supprimer : `provisa uninstall`.

---

## Installeur Windows {: #windows-installer }

Pour les postes de développement et l'évaluation. Entièrement isolé ; aucun accès internet n'est nécessaire après le téléchargement.

Comme sur macOS, l'installeur Windows de base constitue un **niveau natif** : un runtime Python autonome + le wheel provisa + DuckDB/pg_duckdb + un magasin du modèle PostgreSQL embarqué (pgserver), sans livrer ni Docker, ni VM, ni images de conteneurs. Le moteur de fédération (Trino), la pile d'observabilité et le pack de données de démonstration s'ajoutent ensuite via des installeurs en couches distincts, dans cet ordre : l'installeur Container (`Provisa-Container-<version>.exe`, qui ajoute WSL2 + containerd + Trino), puis l'installeur Obs (qui exige le niveau conteneur), puis l'installeur Demo (qui exige Core + Obs). Les indications de premier lancement expliquent comment initialiser le moteur de fédération en exécutant l'installeur Container.

### Étapes {: #steps_1 }

1. Téléchargez `Provisa-<version>-windows-x64.exe` depuis la [page des versions GitHub](https://github.com/provisa/provisa/releases)
2. Exécutez l'installeur. Aucun droit d'administration n'est requis ; installe dans `%LOCALAPPDATA%\Programs\Provisa\`
3. Ouvrez **Provisa First Launch** depuis le menu Démarrer. La configuration native s'exécute une fois et affiche les indications d'étapes suivantes pour les compléments en couches
4. Ouvrez un nouveau terminal :

   ```text
   provisa status
   provisa open
   ```

### Persistance des données {: #data-persistence_1 }

Toutes les données sont stockées dans `%USERPROFILE%\.provisa\`.

---

## AppImage Linux — VM mononœud ou multinœud {: #linux-appimage-single-or-multi-node-vm }

### De quoi il s'agit {: #what-it-is }

`Provisa.AppImage` est un exécutable autonome unique qui embarque :

- Un démon Docker sans privilèges (`dockerd-rootless.sh` + `rootlesskit`), qui se passe de Docker système et de droits root
- Toutes les archives tar d'images de conteneurs (PostgreSQL, PgBouncer, MinIO, Redis, moteur de fédération, API Provisa)
- L'enveloppe de la CLI Provisa et le script de configuration de premier lancement

L'image Provisa est construite au moment de l'empaquetage, et le code source Python n'y est jamais inclus.

### Quand l'utiliser {: #when-to-use }

- Serveur physique ou VM sur site (un nœud ou plusieurs)
- VM cloud sans cluster K8s
- Environnements coupés du réseau
- Lorsque vous voulez une exploitation plus simple que Kubernetes

---

### Étapes — un seul nœud {: #steps-single-node }

1. Téléchargez `Provisa.AppImage` depuis la [page des versions GitHub](https://github.com/provisa/provisa/releases) et transférez-la sur la machine cible
2. Rendez-la exécutable :

   ```bash
   chmod +x Provisa.AppImage
   ```

3. Lancez la configuration de premier lancement :

   ```bash
   ./Provisa.AppImage
   ```

4. L'assistant de configuration demande :
   - **Rôle** → sélectionnez `primary`
   - **Budget de RAM** → quantité de RAM à allouer (0 = tout le disponible) ; détermine le nombre de workers Trino
   - **Nom d'hôte** → l'adresse annoncée de ce nœud
   - **Port de l'API** → `8000` par défaut
5. La configuration charge toutes les images de conteneurs (~2–5 minutes), écrit la configuration et démarre les services
6. Vérifiez :

   ```bash
   provisa status
   curl -k https://localhost:8000/health   # -k: the node generates a self-signed certificate unless PROVISA_TLS_CERT/KEY supply one
   ```

---

### Étapes — multinœud (nœud primaire) {: #steps-multi-node-primary }

Exécutez ces étapes sur le nœud primaire d'abord. Les nœuds secondaires doivent être configurés une fois le primaire en fonctionnement.

1. Téléchargez et transférez `Provisa.AppImage` sur la machine primaire
2. Ouvrez les ports de pare-feu requis aux seuls secondaires (ils s'y connecteront en entrée) :

   | Port | Service |
   | ------ | --------- |
   | 5432 | PostgreSQL |
   | 6379 | Redis |
   | 9000 | MinIO |
   | 8080 | Coordinateur du moteur de fédération |
   | 8000 | API Provisa |

3. Rendez-la exécutable et lancez-la avec les magasins publiés sur l'adresse privée du nœud, là où les secondaires les joignent. Un nœud sans secondaires les publie sur `127.0.0.1` uniquement :

   ```bash
   chmod +x Provisa.AppImage
   PROVISA_STORE_BIND_IP=<this node's private IP> ./Provisa.AppImage
   ```

4. L'assistant de configuration demande :
   - **Rôle** → sélectionnez `primary`
   - **Budget de RAM**, **nom d'hôte**, **port de l'API** → répondez comme pour un nœud unique
5. Une fois la configuration terminée, notez l'**IP privée** de cette machine. Les secondaires en ont besoin, ainsi que des identifiants des magasins que le primaire a générés : `~/.provisa/store-credentials.env` (`PROVISA_PG_PASSWORD`, `PROVISA_SOURCE_PG_PASSWORD`, `PROVISA_REDIS_PASSWORD`, `PROVISA_MINIO_ROOT_PASSWORD`, `PROVISA_GRAFANA_ADMIN_PASSWORD`, `PROVISA_TRINO_SHARED_SECRET`). Copiez ce fichier vers chaque secondaire par un canal sécurisé
6. L'assistant affiche un bloc upstream nginx ; conservez-le pour la configuration de votre répartiteur de charge
7. Vérifiez :

   ```bash
   provisa status
   curl -k https://localhost:8000/health   # -k: the node generates a self-signed certificate unless PROVISA_TLS_CERT/KEY supply one
   ```

---

### Étapes — multinœud (chaque nœud secondaire) {: #steps-multi-node-each-secondary }

Répétez ces étapes sur chaque nœud supplémentaire une fois le primaire en fonctionnement et joignable.

1. Téléchargez et transférez `Provisa.AppImage` sur la machine secondaire
2. Vérifiez que le secondaire peut joindre le primaire :

   ```bash
   curl -k https://<primary-ip>:8000/health
   ```

3. Rendez-la exécutable et lancez-la avec les identifiants des magasins du primaire dans son environnement (le fichier copié depuis le primaire). Un secondaire qui n'en reçoit aucun ne démarre pas :

   ```bash
   chmod +x Provisa.AppImage
   set -a; . ./store-credentials.env; set +a
   ./Provisa.AppImage
   ```

4. L'assistant de configuration demande :
   - **Rôle** → sélectionnez `secondary`
   - **IP du primaire** → saisissez l'IP du nœud primaire (la connectivité est vérifiée en direct)
   - **Budget de RAM**, **nom d'hôte**, **port de l'API** → répondez comme ci-dessus
5. La configuration charge un jeu d'images réduit (ni PostgreSQL, ni PgBouncer, ni MinIO, ni Redis, qui ne tournent que sur le primaire), démarre l'API Provisa et un worker du moteur de fédération
6. Vérifiez :

   ```bash
   provisa status
   curl -k https://localhost:8000/health
   ```

7. Ajoutez ce nœud à l'upstream de votre répartiteur de charge

---

### Topologie primaire / secondaire {: #primary-secondary-topology }

Le **nœud primaire** exécute tous les services singletons :

| Service | Pourquoi singleton |
| --------- | --------------- |
| PostgreSQL | Schéma partagé, configuration applicative, modèle sémantique |
| Redis | Cache partagé des résultats de requêtes et état des abonnements |
| MinIO | Magasin d'objets partagé pour les résultats redirigés et les instantanés de vues matérialisées |
| Coordinateur du moteur de fédération | Tous les workers (primaire + secondaires) s'y enregistrent |

Les **nœuds secondaires** n'exécutent que :

- L'API Provisa — sans état ; lit toute sa configuration dans le PostgreSQL du primaire au démarrage
- Un worker du moteur de fédération — s'enregistre lui-même auprès du coordinateur sur le primaire

Tout l'état applicatif transite par le PostgreSQL du primaire. Aucune synchronisation manuelle requise.

---

### Premier lancement non interactif (automatisé) {: #non-interactive-automated-first-launch }

Pour Terraform, cloud-init ou Ansible, passez des options au lieu de répondre aux invites :

```bash
# Primary
./Provisa.AppImage --non-interactive --role primary --ram-gb 32

# Secondary
./Provisa.AppImage --non-interactive --role secondary --primary-ip 10.0.0.10 --ram-gb 32
```

Le mode non interactif installe une unité systemd (`/etc/systemd/system/provisa.service`) pour le démarrage à l'amorçage.

| Option | Description |
| ------ | ------------- |
| `--non-interactive` | Passer toutes les invites ; installer l'unité systemd |
| `--role primary\|secondary` | Rôle du nœud |
| `--primary-ip <ip>` | IP du nœud primaire (requise pour un secondaire) |
| `--ram-gb <n>` | RAM à allouer (0 = tout le disponible) |

---

## Déploiement sur VM cloud — Terraform (AWS) {: #cloud-vm-deployment-terraform-aws }

Une seule commande interactive provisionne un cluster Provisa multi-nœuds complet sur AWS : VPC, groupes de sécurité, instances EC2, ALB et NLB.

### Fichiers {: #files }

| Fichier | Rôle |
| ------ | --------- |
| `terraform/deploy.sh` | Enveloppe interactive — recueille les paramètres, valide les identifiants, écrit `terraform.tfvars`, exécute apply |
| `terraform/aws/variables.tf` | Toutes les définitions de variables avec leurs valeurs par défaut |
| `terraform/aws/main.tf` | VPC, sous-réseaux, groupes de sécurité, IAM, EC2, ALB, NLB |
| `terraform/aws/outputs.tf` | URL des endpoints et IP des nœuds |

### Étapes {: #steps_2 }

1. Téléchargez `Provisa.AppImage` depuis la [page des versions GitHub](https://github.com/provisa/provisa/releases)

2. Téléversez-la vers un bucket S3 de votre compte AWS :

   ```bash
   aws s3 cp Provisa.AppImage s3://<your-bucket>/releases/Provisa.AppImage
   ```

3. Assurez-vous que des identifiants AWS sont disponibles dans votre shell (au choix) :
   - Variables d'environnement : `AWS_ACCESS_KEY_ID` + `AWS_SECRET_ACCESS_KEY`
   - Profil nommé : `export AWS_PROFILE=my-profile`
   - Session SSO active : `aws sso login`

4. (Facultatif) Si vous voulez un accès SSH aux nœuds, créez une paire de clés EC2 dans votre région cible et notez le nom de la paire

5. Exécutez l'enveloppe de déploiement :

   ```bash
   bash terraform/deploy.sh
   ```

6. Répondez aux questions de l'assistant (voir le tableau de référence ci-dessous). Le script vérifie que l'AppImage existe bien sur S3 avant de poursuivre et s'interrompt sinon

7. Relisez le récapitulatif de déploiement et confirmez

8. Terraform provisionne toute l'infrastructure (~5–10 minutes). Après apply, le script affiche :

   ```text
   api_endpoint      = "https://<alb-dns>:8000"
   protocol_endpoints = { flight = "<alb-dns>:8815", ... }
   primary_ip        = "10.0.x.x"
   secondary_ips     = ["10.0.x.x", ...]
   ```

9. (Facultatif) Faites pointer des enregistrements DNS vers les noms DNS de l'ALB et du NLB

10. Vérifiez :

    ```bash
    curl http://<api_endpoint>/health
    ```

### Questions de l'assistant {: #wizard-questions }

| Question | Valeur par défaut | Remarques |
| ---------- | --------- | ------- |
| Fournisseur cloud | — | AWS uniquement |
| Identifiants AWS | — | Cherche d'abord une session active |
| Région | `us-east-1` | |
| Nombre de nœuds | `2` | 1 = primaire seul, sans répartiteur ; 2+ = primaire + secondaires + ALB/NLB |
| Type d'instance | `m7i.2xlarge` | Voir le guide de dimensionnement ci-dessous |
| Taille du volume racine | `100 GB` | Par nœud |
| Budget de RAM | `0` (toute la RAM) | Détermine le nombre de workers Trino par nœud |
| Bucket S3 | — | Vérifié en direct avant de poursuivre |
| Clé S3 | `releases/Provisa.AppImage` | |
| Accès SSH | Non | Exige un nom de paire de clés existante + un CIDR d'administration |
| CIDR du VPC | `10.0.0.0/16` | |

### Guide de dimensionnement des instances {: #instance-sizing-guide }

| Type | vCPU | RAM | Workers Trino / nœud | Cas d'usage |
| ------ | ------ | ----- | -------------------- | ---------- |
| `m7i.xlarge` | 4 | 16 Go | 0 | Développement / petits jeux de données |
| `m7i.2xlarge` | 8 | 32 Go | 1 | Petite production |
| `m7i.4xlarge` | 16 | 64 Go | 2 | Production moyenne |
| `m7i.8xlarge` | 32 | 128 Go | 4 | Grande production |

Tous les nœuds fournissent des workers à un unique coordinateur sur le primaire. Un cluster de 3 nœuds `m7i.4xlarge` donne 6 workers Trino au total.

### Ce qui est provisionné {: #what-gets-provisioned }

- Un VPC avec deux sous-réseaux publics répartis sur deux zones de disponibilité
- Des groupes de sécurité : groupe des répartiteurs (entrée publique sur 8000/8815), groupe des nœuds (répartiteur → nœuds, intra-cluster, SSH facultatif)
- Un rôle IAM + profil d'instance avec S3 GetObject sur le bucket de l'AppImage
- L'instance EC2 primaire — exécute le premier lancement en mode `--non-interactive --role primary`
- Les instances EC2 secondaires (node_count − 1) — exécutent le premier lancement en mode `--non-interactive --role secondary --primary-ip <primary private IP>` ; dépendent de l'achèvement du primaire
- Un ALB sur le port 8000 — API HTTP, vérifications de santé sur `/health`
- Un NLB sur le port 8815 — Arrow Flight / gRPC
- Les deux répartiteurs sont rattachés à tous les nœuds

### Liste de vérification des prérequis {: #prerequisites-checklist }

- [ ] Permissions IAM : EC2 complet, ELB complet, VPC complet, création de rôle IAM, S3 GetObject sur le bucket de l'AppImage
- [ ] `Provisa.AppImage` téléversée sur S3
- [ ] Les nœuds EC2 disposent d'un accès sortant à S3 (Internet direct ou endpoint de passerelle VPC S3)
- [ ] Une paire de clés EC2 existe dans la région cible (si SSH est nécessaire)
- [ ] Terraform ≥ 1.5 installé localement
- [ ] Enregistrements DNS prévus pour l'ALB / le NLB (facultatif mais recommandé)
- [ ] Certificat ACM prêt si HTTPS est requis (non inclus dans le Terraform de base)

### Secrets

Les mots de passe des magasins fournis (les deux comptes de PostgreSQL, Redis, MinIO, l'administrateur de Grafana) et le secret partagé du cluster Trino sont générés par Terraform (`random_password`) et donnés à chaque nœud, qui les conserve dans son fichier d'environnement systemd, en mode 600. Ils sont conservés dans l'état Terraform : protégez l'état comme vous protégeriez les mots de passe. Sans Terraform, le lanceur de chaque nœud les génère dans `~/.provisa/store-credentials.env`. PostgreSQL a un compte pour le plan de contrôle et un pour les sources. Le plan de contrôle se connecte en tant que `provisa` avec `PROVISA_PG_PASSWORD`. La source PostgreSQL livrée (`pet-store-pg`) se connecte en tant que `provisa_source` avec `PROVISA_SOURCE_PG_PASSWORD`, que chaque démarrage applique à ce compte : une valeur modifiée prend donc effet au démarrage suivant. L'AppImage génère les autres identifiants lors du premier lancement et les écrit dans `~/.provisa/config.yaml` sur chaque nœud. En production, récupérez le jeton d'administration depuis le nœud primaire après le déploiement :

```bash
ssh ubuntu@<primary-public-ip> cat ~/.provisa/config.yaml | grep admin_token
```

---

## Kubernetes / Helm

### Quand l'utiliser {: #when-to-use_1 }

Votre équipe exploite déjà un cluster Kubernetes et souhaite que Provisa participe à ce modèle opérationnel. Si vous évaluez Provisa ou déployez sur site sans cluster existant, le chemin AppImage est plus simple.

Remarque : l'AppImage Provisa ne peut pas tourner dans un pod Kubernetes. Il lui faut FUSE et un démon Docker sans root, et les profils de sécurité de pod standard n'autorisent ni l'un ni l'autre.

### Étapes {: #steps_3 }

1. Vérifiez l'accès au cluster :

   ```bash
   kubectl cluster-info
   ```

2. Récupérez et mettez en miroir les images sur votre registre interne (requis pour les environnements coupés du réseau ou soumis à analyse ; à passer si vous tirez directement des registres publics) :

   | Image | Sert à |
   | ------- | ---------- |
   | `provisa/provisa:<version>` | L'API Provisa |
   | `trinodb/trino:480` | Coordinateur et workers du moteur de fédération |
   | `pgvector/pgvector:pg16-trixie` | PostgreSQL dans le cluster (si `postgresql.enabled`) |
   | `edoburu/pgbouncer:latest` | PgBouncer dans le cluster (si `pgbouncer.enabled`) |
   | `redis:7.2` | Redis dans le cluster (si `redis.enabled` et pas de `redis.host`) |
   | `minio/minio:latest` | MinIO dans le cluster (si `minio.enabled`) |

   Pour les environnements à registre analysé :
   - Poussez chaque image vers votre registre de préproduction
   - Exécutez votre analyseur (Prisma Cloud, Aqua, Trivy, AWS Inspector) et obtenez l'approbation
   - Promouvez vers votre registre interne de production

3. Décidez avant d'installer :
   - **PostgreSQL** — dans le cluster (`postgresql.enabled: true`) ou managé à l'extérieur (`postgresql.host`) ? L'externe est recommandé en production
   - **Redis** — dans le cluster ou externe (`redis.host`) ?
   - **Identifiants des magasins** — créez le Secret que désigne `credentials.existingSecret`, avec les clés `pg-password`, `source-pg-password` (le mot de passe de `provisa_source`, le compte avec lequel se connectent les sources PostgreSQL du chart), `redis-password`, `minio-access-key`, `minio-secret-key`, `grafana-admin-password` et `trino-shared-secret`. Le chart ne définit aucun mot de passe propre et ne se rend pas sans lui
   - **TLS** — activé par défaut (`tls.enabled: true`) : créez le Secret `kubernetes.io/tls` que désigne `tls.secretName`, ou définissez `tls.enabled: false`
   - **MinIO / S3** — MinIO dans le cluster ou S3 natif ? Sur AWS, utilisez S3 avec un rôle IAM
   - **Secrets** — passez-les via `--set` pour l'évaluation ; utilisez External Secrets ou Vault Agent en production
   - **Cache du coordinateur Trino** — un volume de 1Gi réclamé par défaut et monté sur `/data/trino/cache` (`trino.coordinator.cache.persistence` : `enabled`, `size`, `storageClass`). Les résultats de describe d'une source Salesforce y sont conservés, afin qu'un coordinateur redémarré ne dépense pas à nouveau le quota d'API de l'organisation à la décrire. Ne le désactivez que si aucune source n'en a besoin

4. Donnez au déploiement sa clé maîtresse. La clé chiffre le coffre de secrets ; chaque pod d'API doit
   détenir la même, et elle doit survivre à tout pod. Le chart ne se rend pas sans elle.

   ```bash
   kubectl create namespace provisa
   kubectl create secret generic provisa-master-key --namespace provisa \
     --from-literal=master-key="$(openssl rand -base64 32)"
   ```

   Conservez une copie de la clé hors du cluster. Un coffre écrit avec une clé perdue ensuite
   ne peut pas être ouvert. L'alternative à un Secret est un volume de données persistant
   (`encryption.dataVolume.enabled=true`), où le produit conserve la clé qu'il génère ; voir
   `encryption` dans `values.yaml`.

5. Installez le chart :

   ```bash
   helm install provisa helm/provisa/ \
     --set encryption.existingSecret=provisa-master-key \
     --set auth.provider=oidc \
     --set auth.oidc.issuerUrl=https://login.example.com/realms/main \
     --set auth.oidc.clientId=provisa \
     --set config.pgPassword=<password> \
     --set config.adminToken=<token> \
     --set s3.endpoint=https://s3.amazonaws.com \
     --set s3.bucket=my-provisa-results \
     --namespace provisa --create-namespace
   ```

   Le chart ne se rend pas tant que `auth.provider` n'est pas choisi : `oidc` (un émetteur OpenID Connect
   d'entreprise), `saml` (`auth.saml.idpMetadataUrl` et `auth.saml.publicUrl`), `ldap` (`auth.ldap.*`),
   `local` (le compte de secours seul, `auth.breakGlass.*`) ou `none` (sans authentification,
   développement uniquement). Chaque identifiant provient d'un Secret Kubernetes ; `ldap`, `saml` et `local`
   ont aussi besoin de `auth.sessionSecret.existingSecret`, la clé qui signe les sessions du navigateur. Voir `auth`
   dans `values.yaml`.

   Le coordinateur Trino exécute les instructions de chaque organisation dans son propre groupe de ressources,
   `global.tenant-<org>`, à partir du fichier de groupes de ressources fourni par le chart. Les instructions de Provisa atteignent
   Trino par le proxy Arrow Flight en portant leur organisation ; elles s'exécutent donc aussi dans ce groupe. Une
   instruction envoyée au proxy sans ce contexte (un client autre que Provisa) s'exécute dans
   `global.flight`.

   Si vous utilisez un registre interne, ajoutez les surcharges d'images :

   ```bash
   --set image.repository=harbor.internal.example.com/provisa/provisa \
   --set image.tag=1.2.3 \
   --set trino.image.repository=harbor.internal.example.com/trinodb/trino \
   --set trino.image.tag=480
   ```

6. Vérifiez que les pods tournent :

   ```bash
   kubectl get pods -n provisa
   ```

7. Contrôlez l'API :

   ```bash
   kubectl port-forward svc/provisa-provisa 8000:8000 -n provisa
   curl -k https://localhost:8000/health   # -k: the certificate is not issued for localhost
   ```

   Avec `tls.enabled: false`, utilisez `http://` et omettez `-k`.

8. (Facultatif) Activez l'ingress pour un accès externe : définissez `ingress.enabled: true` et configurez votre contrôleur d'ingress

### Liste de vérification des prérequis {: #prerequisites-checklist_1 }

- [ ] Kubernetes 1.26+, Helm 3.12+
- [ ] Classe de stockage prenant en charge les PVC `ReadWriteOnce` (pour les services à état dans le cluster, et pour le dossier des lacunes du journal d'audit avec un seul réplica d'API)
- [ ] Avec plus d'un réplica d'API (`replicaCount` supérieur à 1, la valeur par défaut, ou `hpa.enabled`) : une classe de stockage prenant en charge les PVC `ReadWriteMany` et les verrous de fichiers entre nœuds, comme NFSv4, pour le dossier des lacunes du journal d'audit. Nommez-la dans `provisa.auditGaps.volume.storageClass`, ou définissez `provisa.auditGaps.volume.enabled=false` pour fonctionner sans ce dossier
- [ ] Images disponibles pour le cluster (registre public ou interne)
- [ ] Endpoint PostgreSQL + identifiants (si externe)
- [ ] Endpoint Redis + identifiants (si externe)
- [ ] Bucket S3 + identifiants ou rôle IAM
- [ ] Jeton d'administration choisi
- [ ] Contrôleur d'ingress configuré (si un accès externe est nécessaire)

### Valeurs principales {: #key-values }

| Valeur | Valeur par défaut | Description |
| ------- | --------- | ------------- |
| `replicaCount` | `2` | Réplicas de l'API Provisa (sans état) |
| `config.pgHost` | `postgres` | Hôte PostgreSQL |
| `config.pgPassword` | | Mot de passe PostgreSQL |
| `config.adminToken` | | Jeton bearer de l'API d'administration |
| `redis.enabled` | `true` | Déployer un StatefulSet Redis dans le cluster |
| `redis.host` | `""` | À définir pour utiliser un Redis externe |
| `redis.port` | `6379` | |
| `redis.resources.limits.memory` | `512Mi` | Limite de mémoire du Redis dans le cluster |
| `redis.maxmemoryPercent` | `75` | `maxmemory` de Redis, en pourcentage de cette limite (de 1 à 99) |
| `credentials.existingSecret` | | Secret contenant les mots de passe des magasins (obligatoire) |
| `tls.enabled` | `true` | Servir chaque point de terminaison en TLS depuis `tls.secretName` |
| `redis.tls` | `false` | |
| `trino.enabled` | `true` | Déployer le moteur de fédération |
| `trino.workers` | `2` | Réplicas de workers du moteur de fédération |
| `trino.internalTls` | `false` | Chiffrer le trafic coordinateur-workers avec un certificat généré par le chart ; ralentit les requêtes à fort shuffle de 10 % à plus de 100 % |
| `postgresql.enabled` | `true` | Déployer PostgreSQL dans le cluster |
| `postgresql.host` | `""` | À définir pour utiliser un PostgreSQL externe |
| `minio.enabled` | `true` | Déployer MinIO dans le cluster |
| `s3.endpoint` | | URL de l'endpoint compatible S3 |
| `s3.bucket` | `provisa-results` | Bucket pour la redirection des grands résultats |
| `ingress.enabled` | `false` | Activer l'ingress |

### Mémoire de Redis {: #redis-memory }

Le Redis dans le cluster a une limite de mémoire de 512 MiB et un `maxmemory` de 384 MiB. Les réponses GraphQL passent par Redis à mesure qu'elles sont envoyées. Provisa met en cache jusqu'à 90 % de `maxmemory` et laisse le reste aux limites de débit et aux permis de lecture en direct. Une réponse qui ne tient pas est tout de même envoyée en entier, mais elle n'est pas mise en cache. Pour mettre en cache des réponses plus grandes, augmentez `redis.resources.limits.memory`, et `redis.storage` avec elle, car Redis y écrit aussi ses données dans un fichier en ajout seul. `maxmemory` suit la limite. Ou bien pointez `redis.host` vers un Redis externe dimensionné pour elles, comme décrit dans [Dimensionner Redis pour les grandes réponses GraphQL](configuration.md#size-redis-for-large-graphql-answers).

### Mise à l'échelle {: #scaling }

```bash
kubectl scale deployment/provisa-provisa --replicas=5 --namespace provisa
```

Les workers du moteur de fédération évoluent indépendamment, et plus de workers signifie plus de débit et plus de requêtes simultanées.

### Mettre à jour la configuration {: #updating-config }

```bash
kubectl create configmap provisa-config \
  --from-file=provisa.yaml=./config.yaml \
  --namespace provisa --dry-run=client -o yaml | kubectl apply -f -
kubectl rollout restart deployment/provisa-provisa --namespace provisa
```

---

## Modes de processus et mise à l'échelle {: #process-modes-and-scaling }

Un seul processus Provisa s'exécute par défaut en mode `every`, servant les requêtes et effectuant le travail d'arrière-plan ensemble. Pour augmenter le débit de requêtes, exécutez des processus supplémentaires en mode `query` derrière un répartiteur de charge, et exécutez un ou plusieurs processus en mode `coordinator` pour le travail d'arrière-plan.

Voir [Comment passer à l'échelle](how-to-scale.md) pour la topologie complète, les commandes de lancement, la configuration Helm et l'affectation des régions.

---

## Haute disponibilité et reprise {: #high-availability-recovery }

Provisa applique un modèle de reprise à deux niveaux à tous les modes de déploiement :

- **Niveau 1 — erreurs transitoires.** Les opérations de lecture sont réessayées pendant jusqu'à 30 secondes sur erreur transitoire, avec un repli exponentiel à gigue complète. Réglez le budget avec `PROVISA_RETRY_BUDGET_SECS`. Les opérations d'écriture ne sont jamais réessayées en interne, et les erreurs de mémoire ne sont jamais réessayables.
- **Niveau 2 — défaillance d'un composant.** Un surveillant de moteur interne détecte et redémarre les composants logiciels défaillants en 2 à 3 minutes.

Les pannes de machine et de cluster restent de la responsabilité de l'exploitant. Pour tolérer la perte d'un nœud, provisionnez des nœuds redondants et un répartiteur de charge (les chemins Terraform et Helm ci-dessus).

### Table de télémétrie dont les métadonnées manquent {: #telemetry-table-whose-metadata-is-missing }

Sur le moteur Trino, les tables de télémétrie (`otel.signals.traces`, `metrics`, `logs`) sont des tables Iceberg. L'enregistrement de chacune est une ligne dans la base de données du plan de contrôle, et ses métadonnées et données sont des fichiers dans le bucket de télémétrie. Lorsque le bucket est servi sans ces fichiers alors que la base de données conserve les enregistrements, toute instruction sur la table échoue avec `ICEBERG_MISSING_METADATA`. Cela arrive lorsque le disque du bucket n'était pas encore monté au démarrage du stockage d'objets, ou lorsque le bucket a été vidé ou remplacé.

Provisa ne change rien dans ce cas. Chaque exécution de compactage journalise une `ERROR` nommant la table et l'emplacement des métadonnées que Trino n'a pas pu lire (`otel.signals.traces is registered but its metadata cannot be read …`), ignore ce signal et conserve ses fichiers bruts dans le bucket pour une exécution ultérieure. Les autres signaux sont compactés comme d'habitude. Le démarrage laisse la table hors de ses vérifications de schéma de la même façon.

Récupérez-la à la main, dans cet ordre :

1. **Déterminez si les métadonnées existent encore.** L'`ERROR` nomme l'emplacement. Sur un coordinateur Terraform (GCP), vérifiez que le disque du stockage d'objets est monté (`findmnt /var/lib/provisa-object-store`) et que le conteneur MinIO a démarré après le montage. Un MinIO démarré en premier sert le répertoire vide sous le point de montage ; redémarrez-le une fois le disque monté, et la table se relit avec son historique intact.
2. **Si le fichier de métadonnées existe mais que l'enregistrement pointe ailleurs**, réenregistrez la table à son emplacement :

   ```sql
   CALL otel.system.register_table(schema_name => 'signals', table_name => 'traces', table_location => 's3://<bucket>/warehouse/signals/<table directory>')
   ```

   Désenregistrez d'abord la ligne obsolète si le nom est pris (`CALL otel.system.unregister_table(schema_name => 'signals', table_name => 'traces')`).
3. **Si les fichiers du bucket ont réellement disparu**, désenregistrez la table. La prochaine exécution de compactage la recrée, vide. Les signaux qu'elle contenait ne peuvent plus être lus.

N'exécutez pas `remove_orphan_files` sur une table en cours de récupération. Il supprime les fichiers que les métadonnées actuelles ne référencent pas, et ceux-ci peuvent être l'historique que vous restaurez.

## Dépendances du moteur de fédération {: #federation-engine-dependencies }

Les moteurs de fédération d'entrepôt ont besoin de paquets Python et de composants système. Les paquets Python sont déclarés dans `pyproject.toml` et arrivent avec le `pip install provisa` ou `pip install -e .` standard ; aucun moteur d'entrepôt ne demande donc d'extra optionnel.

Les éléments système (le pilote ODBC, les CLI cloud, les clés de compte de service) s'installent séparément.

### Paquets Python (déjà dans les dépendances de base) {: #python-packages-already-in-core-dependencies }

| Paquet | Moteur | Rôle |
| ------- | ------ | ------- |
| `databricks-sql-connector` | Databricks | Connexion à l'entrepôt SQL ; Arrow Cloud Fetch |
| `snowflake-connector-python[pandas]` | Snowflake | Connexion + `fetch_arrow_table` natif Arrow |
| `google-cloud-bigquery` | BigQuery | Exécution des requêtes |
| `google-cloud-bigquery-storage` | BigQuery | Storage Read API pour des lectures natives Arrow |
| `google-cloud-storage` | BigQuery | Préparation GCS pour les liens de tables externes |
| `pyodbc` | Fabric, Synapse | Connexion ODBC aux endpoints T-SQL |
| `azure-identity` | Fabric, Synapse | Jeton Azure AD via `DefaultAzureCredential` |
| `clickhouse-connect` | ClickHouse | Lectures colonnaires HTTP |
| `protobuf>=6.33.5,<7` | BigQuery, gRPC | Épinglage de compatibilité — `google-cloud-*` et OTel partagent un runtime protobuf ; `<7` les maintient alignés |
| `grpcio-status<1.82` | gRPC | S'aligne sur l'épinglage `protobuf<7` |

### Exigences au niveau du système {: #system-level-requirements }

Ce ne sont pas des paquets Python. Installez-les sur l'hôte ou le conteneur qui exécute Provisa.

**Microsoft Fabric et Azure Synapse (ODBC)**

`pyodbc` se connecte via le Microsoft ODBC Driver for SQL Server (`msodbcsql18`). Installez le pilote sur l'hôte lui-même ; pip ne peut pas l'installer.

macOS :

```bash
brew install microsoft/mssql-release/msodbcsql18
```

Linux (Ubuntu/Debian) :

```bash
curl https://packages.microsoft.com/keys/microsoft.asc | apt-key add -
curl https://packages.microsoft.com/config/ubuntu/22.04/prod.list > /etc/apt/sources.list.d/mssql-release.list
apt-get update && ACCEPT_EULA=Y apt-get install -y msodbcsql18
```

Provisa détecte le pilote automatiquement. Pour surcharger le nom du pilote (installations non standards), définissez :

```bash
export PROVISA_MSSQL_ODBC_DRIVER="ODBC Driver 17 for SQL Server"
```

**Authentification Azure AD (Fabric et Synapse)**

Les deux moteurs s'authentifient via `azure.identity.DefaultAzureCredential`. `DefaultAzureCredential` examine les sources d'identifiants dans l'ordre : variables d'environnement, identité de charge de travail, identité managée, VS Code, `az login`, et d'autres.

Pour le développement local, `az login` est le chemin le plus simple :

```bash
az login
```

En production, utilisez une identité managée (sur des VM Azure ou AKS), qui ne demande aucune gestion d'identifiants. Pour l'authentification par principal de service, définissez :

```bash
export AZURE_TENANT_ID=<tenant>
export AZURE_CLIENT_ID=<app-id>
export AZURE_CLIENT_SECRET=<secret>
```

**BigQuery (compte de service)**

`google-cloud-bigquery` utilise les Application Default Credentials. Pour le développement local, pointez vers un fichier de clé de compte de service :

```bash
export GOOGLE_APPLICATION_CREDENTIALS=/path/to/sa-key.json
```

En production sur GCP (Cloud Run, GKE avec Workload Identity, Compute Engine), la bibliothèque récupère d'elle-même le compte de service attaché, sans variable d'environnement.

Le compte de service a besoin de :

- `roles/bigquery.dataViewer` — lire les données
- `roles/bigquery.jobUser` — exécuter des requêtes
- `roles/bigquery.dataEditor` — créer des tables externes (pour ATTACH)
- `roles/storage.objectViewer` — lire les objets GCS pour les tables externes

**Databricks (certificat d'autorité en environnement à proxy de développement)**

Si Provisa s'exécute derrière un proxy interceptant le TLS (Charles, mitmproxy, proxys d'entreprise), le connecteur SQL Databricks peut rejeter le certificat du proxy. Fournissez un ensemble d'autorités personnalisé :

```bash
export REQUESTS_CA_BUNDLE=/path/to/your/proxy-ca.pem
```

Le connecteur Databricks en hérite via `requests` ; il n'a donc besoin d'aucune variable d'environnement propre à Databricks.

### Liste de vérification par moteur {: #per-engine-checklist }

**Databricks**

- [ ] `databricks-sql-connector` installé (par défaut)
- [ ] URL de moteur avec `http_path` : `databricks://token:TOKEN@workspace.azuredatabricks.net?http_path=/sql/1.0/warehouses/xxx`
- [ ] Jeton d'accès personnel ou jeton de principal de service
- [ ] `REQUESTS_CA_BUNDLE` défini si derrière un proxy interceptant le TLS

**Snowflake**

- [ ] `snowflake-connector-python[pandas]` installé (par défaut)
- [ ] URL de moteur : `snowflake://user:pass@account.snowflakecomputing.com/database`
- [ ] `account` dans `PROVISA_ENGINE_URL` ou `federation_hints`

**BigQuery**

- [ ] `google-cloud-bigquery`, `google-cloud-bigquery-storage`, `google-cloud-storage` installés (par défaut)
- [ ] `GOOGLE_APPLICATION_CREDENTIALS` défini (développement) ou identité de charge de travail configurée (production)
- [ ] `GOOGLE_CLOUD_PROJECT` défini si le projet ne peut pas être déduit du compte de service
- [ ] Le compte de service détient les rôles BigQuery Data Viewer + Job User

**Microsoft Fabric**

- [ ] `pyodbc` + `azure-identity` installés (par défaut)
- [ ] Pilote système `msodbcsql18` installé
- [ ] `FABRIC_SQL_SERVER` et `FABRIC_DATABASE` définis
- [ ] Authentification Azure AD : `az login` (développement) ou identité managée / principal de service (production)
- [ ] `FABRIC_WORKSPACE_ID` défini en cas d'utilisation de liens vers un stockage objet externe

**Azure Synapse**

- [ ] Mêmes exigences Python et système que Fabric
- [ ] `SYNAPSE_SQL_SERVER` et `SYNAPSE_DATABASE` définis
- [ ] Même configuration d'authentification Azure AD que Fabric

**ClickHouse**

- [ ] `clickhouse-connect` installé (par défaut)
- [ ] URL de moteur : `clickhouse+http://user:pass@host:8123/database`
- [ ] `secure: "true"` dans `federation_hints` pour le TLS (port 8443)

---

## Variables d'environnement {: #environment-variables }

| Variable | Valeur par défaut | Rôle |
| ---------- | --------- | --------- |
| `PG_PASSWORD` | | Mot de passe PostgreSQL |
| `PROVISA_CONFIG` | `config/provisa.yaml` | Chemin du fichier de configuration |
| `PROVISA_REDIRECT_ENABLED` | `false` | Activer la redirection des grands résultats vers S3 |
| `PROVISA_REDIRECT_THRESHOLD` | `100000` | Seuil de nombre de lignes déclenchant la redirection |
| `PROVISA_REDIRECT_BUCKET` | `provisa-results` | Bucket S3 |
| `PROVISA_REDIRECT_ENDPOINT` | | URL de l'endpoint compatible S3 |
| `PROVISA_REDIRECT_TTL` | `3600` | TTL des URL présignées (secondes) |
| `REDIS_HOST` | `localhost` | Hôte Redis |
| `REDIS_PORT` | `6379` | Port Redis |
| `REDIS_PASSWORD` | | Mot de passe Redis |
| `REDIS_TLS` | `false` | Activer le TLS pour Redis |
| `PROVISA_REDIS_HEADROOM_PERCENT` | `10` | Part du `maxmemory` de Redis, en pourcentage, que les écritures du cache laissent libre |
| `PROVISA_REDIS_MEMORY_MB` | `1024` | Limite de mémoire, en MiB, du Redis que démarre `docker-compose.core.yml` ; son `maxmemory` en vaut 75 % |
| `TRINO_HOST` | `localhost` | Hôte du coordinateur du moteur de fédération Trino |
| `TRINO_PORT` | `8080` | Port HTTP du coordinateur du moteur de fédération Trino |
| `PROVISA_ENGINE` | `duckdb` | Clé du moteur de fédération actif ; prime sur la configuration persistée |
| `PROVISA_ENGINE_URL` | | URL de connexion pour les moteurs pilotés par URL (Databricks, Snowflake, ClickHouse, BigQuery, Fabric, Synapse, SQLAlchemy) |
| `PROVISA_MATERIALIZE_URL` | | Surcharge de l'URL du magasin de matérialisation ; par défaut, le magasin propre au moteur ; sur `pg`, doit nommer la base de données du moteur |
| `PROVISA_MSSQL_ODBC_DRIVER` | `ODBC Driver 18 for SQL Server` | Nom du pilote ODBC pour Fabric / Synapse |
| `GOOGLE_APPLICATION_CREDENTIALS` | | Chemin du JSON de clé de compte de service GCP (BigQuery) |
| `GOOGLE_CLOUD_PROJECT` | | Identifiant de projet GCP (BigQuery ; déduit du compte de service s'il n'est pas défini) |
| `FABRIC_SQL_SERVER` | | Nom d'hôte de l'endpoint SQL analytics Microsoft Fabric |
| `FABRIC_DATABASE` | | Nom de la base Fabric |
| `FABRIC_WORKSPACE_ID` | | GUID de l'espace de travail Fabric (requis pour les raccourcis vers un stockage objet externe) |
| `SYNAPSE_SQL_SERVER` | | Nom d'hôte du pool SQL dédié ou serverless Azure Synapse |
| `SYNAPSE_DATABASE` | | Nom de la base Synapse |
| `AZURE_TENANT_ID` | | Locataire Azure AD (authentification par principal de service pour Fabric/Synapse) |
| `AZURE_CLIENT_ID` | | Identifiant client de l'application Azure AD |
| `AZURE_CLIENT_SECRET` | | Secret client de l'application Azure AD |
| `REQUESTS_CA_BUNDLE` | | Chemin d'un ensemble d'autorités personnalisé (connecteur Databricks, proxy TLS de développement) |
| `HF_ENDPOINT` | `https://huggingface.co` | Hub Hugging Face depuis lequel un modèle d'embedding local est téléchargé ; définit `embedding.hub_endpoint` quand aucune valeur n'est stockée |

---

## Commandes de la CLI {: #cli-commands }

L'installateur macOS, l'AppImage Linux et `install.sh` installent une commande `provisa` qui gère les services. La commande de l'installateur Windows propose `start`, `stop`, `restart`, `status` et `open`.

```bash
provisa start              # Start all services
provisa stop               # Stop all services
provisa restart            # Restart
provisa status             # Show service health
provisa open               # Open the UI in the browser
provisa logs               # Tail service logs
provisa export             # Print current config as YAML to stdout
provisa export FILE        # Write current config as YAML to FILE
provisa import FILE        # Replace running config with YAML from FILE
```

Une installation pip a à la place la [commande embarquée](cli.md), qui s'exécute au premier plan avec `provisa run`. Pour la redémarrer, appuyez sur Ctrl+C et relancez-la.

### Flux de promotion de la configuration (dev → test → prod) {: #config-promotion-workflow-dev-test-prod }

Tout réglage propre à un environnement (chaînes de connexion, secrets, ports) va dans des variables d'environnement ou un gestionnaire de secrets, hors de la configuration exportée. Le YAML exporté capture votre modèle sémantique : sources, domaines, rôles et vues.

```bash
# On dev — export after making changes in the UI
provisa export > config.yaml
git add config.yaml && git commit -m "chore: update semantic model"
git push

# On test/prod — pull and import
git pull
provisa import config.yaml
```

Voir aussi : [Environnements](environments.md) explique comment gérer des copies nommées et isolées par schéma de votre modèle gouverné. [Comment passer à l'échelle](how-to-scale.md) couvre les modes de processus, les nœuds de requêtes et les coordinateurs.
