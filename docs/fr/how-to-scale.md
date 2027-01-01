# Comment passer Provisa à l'échelle {: #how-to-scale-provisa }

La configuration de Provisa est une déclaration unique du patrimoine de données de l'entreprise, et toutes les instances de Provisa se coordonnent à partir d'elle. Chaque processus lit le même modèle depuis le même plan de contrôle.

Pour modifier le modèle en production, [déployez la modification et redémarrez](environments.md#changing-a-production-model) chaque nœud, coordinateurs compris. Une modification faite pendant que les nœuds tournent [atteint chacun d'eux dans l'intervalle de propagation](environments.md#changing-the-model-of-a-running-server).

---

## Modes de processus {: #process-modes }

Chaque processus Provisa démarre dans l'un de trois modes, choisi au lancement et fixe pour toute la durée de vie du processus.

### `every` (par défaut) {: #every-the-default }

Un processus en mode `every` sert les requêtes de données, effectue le travail d'arrière-plan et sert l'interface d'administration. Un déploiement à un seul nœud exécute un processus `every`.

```bash
provisa run
# same as:
provisa run --mode every
```

### `query` {: #query }

Un processus `query` sert les requêtes de données et l'interface d'administration. Il n'effectue pas de travail d'arrière-plan.

```bash
provisa run --mode query
```

### `coordinator` {: #coordinator }

Un processus `coordinator` effectue le travail d'arrière-plan et sert l'interface d'administration. Les requêtes de données qui arrivent sur `/data` ou par Arrow Flight sont refusées avec HTTP 503 avant d'atteindre une route ; le refus nomme le transport et indique à l'appelant d'utiliser un nœud `query` ou `every`.

```bash
provisa run --mode coordinator
```

---

## Topologie à l'échelle {: #scaled-topology }

Commencez avec un processus `every`. Quand la charge de requêtes augmente, séparez les rôles.

```
  clients ───► load balancer ─────► query node
                               ├──► query node
                               └──► query node (or direct)

  background work ────────────────► coordinator node
```

**Nœud coordinateur.** Le coordinateur fait tourner l'interface d'administration, le planificateur et tout le travail d'arrière-plan. Agrandissez-le d'abord verticalement. Avec plus de CPU et de mémoire, il peut porter davantage de tâches d'arrière-plan simultanées avant que l'ajout d'un second nœud ne se justifie.

Le travail d'arrière-plan est réclamé tâche par tâche. Les constructions de répliques utilisent des verrous consultatifs de session sur le plan de contrôle, limités à une construction par réplique et par région, avec des limites d'emplacements par moteur et par hôte. Les actualisations de vues prennent un bail par vue au moyen d'un UPDATE conditionnel atomique. Comme aucun des deux mécanismes n'a besoin d'un leader global, des nœuds coordinateurs supplémentaires réclament des tâches différentes en parallèle sans configuration supplémentaire. Quand la charge d'arrière-plan dépasse un coordinateur, ajoutez-en d'autres.

**Nœuds de requêtes.** Les nœuds de requêtes sont limités par le CPU. Chaque nœud applique la gouvernance à une requête et la route, la compile et encode les lignes de résultat par lots à mesure que le moteur les diffuse. Pour les grands jeux de résultats, l'encodage déplace le coût vers le réseau. La mémoire par requête reste bornée parce que les résultats sont toujours diffusés en flux. Faites évoluer les nœuds de requêtes par leur nombre.

**Redis.** Tous les nœuds d'une région partagent un même Redis. Chaque liste GraphQL envoyée par HTTP y passe en allant vers le client, et les réponses mises en cache y restent jusqu'à la fin de leur TTL. Dimensionnez sa mémoire pour les plus grandes réponses que vous voulez mettre en cache et pour celles envoyées en même temps. Agrandissez-le verticalement, en passant à un nœud plus grand. Le calcul se trouve dans [Dimensionner Redis pour les grandes réponses GraphQL](configuration.md#size-redis-for-large-graphql-answers).

---

## Un processus worker occupé {: #a-busy-worker-process }

Un nœud peut exécuter plusieurs processus workers sur les mêmes ports. Un superviseur demande à chacun, environ deux fois par seconde, s'il répond. Il arrête et remplace un worker qui ne répond pas à temps, et toutes les connexions que ce worker tenait sont perdues.

Les lancements de Provisa attendent 120 secondes : le conteneur de `docker-compose.app.yml`, et `start-ui-install.sh` avec `PROVISA_WORKERS` défini. La valeur par défaut d'uvicorn, 5 secondes, est trop courte, car un worker ne peut pas répondre tant qu'une seule longue étape occupe l'interpréteur Python. Avec une projection de graphe de 3 000 000 de relations en mémoire, un passage du ramasse-miettes a pris 5,2 secondes.

Si vous lancez vous-même uvicorn avec `--workers`, donnez-lui la même limite :

```bash
uvicorn main:app --workers 8 --timeout-worker-healthcheck 120
```

Un worker bloqué est toujours remplacé, au bout de 120 secondes. D'ici là, ses clients attendent et le superviseur ne vérifie aucun autre worker.

---

## Connexions à une source {: #connections-to-a-source }

Chaque processus worker garde son propre pool de connexions pour chaque source. Un pool ouvre au plus `pool_max` connexions, 10 par défaut. Quand toutes sont occupées, la requête suivante attend qu'une se libère.

Une source peut donc recevoir jusqu'à processus workers × `pool_max` connexions, comptées sur tous les nœuds qui servent des requêtes de données. PostgreSQL en accepte 100 par défaut et en réserve 3 aux superutilisateurs. Avec la taille de pool par défaut, neuf processus workers (90 connexions) tiennent sous cette limite et dix non.

Ce compte vaut pour une seule source. Deux sources sur le même serveur de base de données ont chacune leurs propres pools, et les connexions du moteur de fédération lui-même ainsi que celles de tout autre client du serveur comptent dans la même limite.

Avec plus de workers que cela, faites l'une de ces choses :

- **Baissez `pool_max` sur la source.** Divisez les connexions que vous pouvez donner à Provisa par le nombre de processus workers. Avec 16 workers et 80 connexions disponibles, réglez `pool_max: 5`. Davantage de workers avec des pools plus petits peuvent occuper la base de données autant que moins de workers avec des pools plus grands.
- **Augmentez `max_connections` sur le serveur PostgreSQL.** Il faut redémarrer le serveur, et chaque connexion y consomme de la mémoire.
- **Placez PgBouncer devant la source.** Réglez `use_pgbouncer: true` et `pgbouncer_port`. Les pools de Provisa se connectent alors à PgBouncer, qui partage entre eux un plus petit nombre de connexions au serveur.

```yaml
sources:
  - id: sales-pg
    type: postgresql
    host: postgres
    port: 5432
    pool_max: 5   # 16 workers x 5 = 80 connections
```

La taille que vous réglez sur une source reste telle que vous l'avez réglée.

---

## Adressage des clients {: #client-addressing }

La configuration la plus simple place les nœuds de requêtes derrière un équilibreur de charge, à une seule adresse. Tous les clients l'utilisent.

Un nœud ou un pool doté de sa propre adresse fonctionne à côté du pool partagé. Donnez-lui un nom DNS et dirigez-y directement certains clients. Plusieurs pools, chacun avec sa propre adresse, sont aussi possibles. Ajouter des pools apporte plus de capacité et plus de souplesse d'adressage. La séparation des charges de travail relève des régions, décrites ci-après.

Le coordinateur répond en HTTP à sa propre adresse. Dirigez-y le trafic de l'interface d'administration pour le tenir à l'écart du pool de requêtes.

---

## Séparation des charges de travail : les régions {: #workload-separation-regions }

Une région est une instance de Provisa avec un moteur dédié et sa propre adresse, qui partage le même modèle et le même plan de contrôle que toutes les autres régions.

Déclarez une région `provisioning` pour isoler les constructions de répliques et les actualisations de vues. Donnez-lui un grand moteur et sa propre adresse. Le travail de provisionnement s'exécute comme travail d'arrière-plan des coordinateurs dans cette région ; les autres nœuds de cette région réclament constructions et actualisations de façon indépendante.

```yaml
platform:
  regions:
    - id: main
      address: provisa.example.com
    - id: provisioning
      address: provisioning.provisa.example.com
```

```bash
# main region: query nodes for user-facing requests
provisa run --mode query --region main

# provisioning region: coordinator nodes for replica builds and view refreshes
provisa run --mode coordinator --region provisioning
```

La configuration de l'organisation choisit ses régions et affecte à chacune une configuration de magasins : moteur, stockage des répliques, cache, magasin d'état et registre des requêtes. Une table peut être épinglée à une région ; une table qui ne l'est à aucune peut être répliquée dans toutes les régions.

Côté utilisateur, `provisioning.provisa.example.com` n'est qu'une adresse. Le déploiement lui donne le nom qui convient au vocabulaire de l'équipe ; ce pourrait être `refresh.internal` ou `etl.provisa.example.com`.

Pour l'isolation à l'intérieur du moteur quand ce moteur est Trino, les groupes de ressources de Trino par organisation s'appliquent. Voir [Déploiement](deployment.md#kubernetes-helm) pour la configuration.

---

## Récapitulatif du dimensionnement {: #sizing-summary }

| Type de nœud | Évolue par | Se dimensionne selon |
|---|---|---|
| Nœud de requêtes | Nombre | CPU (réseau pour les grands résultats) |
| Moteur de fédération | — | Mémoire |
| Base de données source | `pool_max` par source | Processus workers × `pool_max`, sous la limite de connexions du serveur |
| Redis | Un nœud plus grand | Mémoire (réponses GraphQL en cache plus celles en cours d'envoi) |
| Nœud coordinateur | Nombre (tâches réclamées une par une) | Volume de tâches d'arrière-plan |
