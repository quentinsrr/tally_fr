# Tally — interroger ses bases de données en français

Tally répond à une question posée en français (« Chiffre d'affaires par région en mars ? ») en écrivant une requête SQL,
en la contrôlant, en l'exécutant en **lecture seule** et en rédigeant une réponse dont chaque chiffre est vérifié
contre le résultat. Il tourne avec un **modèle local** (Ollama sur un poste, vLLM sur un serveur NVIDIA ; par défaut `qwen2.5-coder:14b`) : ni les questions ni
les données ne quittent le serveur.

Bases prises en charge : **Oracle** (cible principale) et **PostgreSQL**. Interface web en français.

Version adaptée de [gelevanog/text-to-sql-agent](https://github.com/gelevanog/text-to-sql-agent) (licence MIT).

## Ce que fait Tally

- **Une chaîne contrôlée à chaque question** : recherche des tables utiles, écriture du SQL, validation statique
  (sqlglot), estimation du coût, exécution en lecture seule, corrections automatiques bornées, graphique, réponse.
  Chaque étape s'affiche en direct dans le navigateur.
- **Sécurité par plusieurs couches** :
  - Une seule instruction SELECT est permise. Toute écriture, tout DDL et les fonctions dangereuses sont refusés
    sans nouvel essai.
  - Le validateur bloque les tables système, les schémas non déclarés et les colonnes de données personnelles.
  - L'exécution passe par un compte en lecture seule, dans une transaction READ ONLY toujours annulée, avec une
    durée maximale et un nombre de lignes plafonné.
- **Couche sémantique** (YAML, modifiable dans l'interface) :
  - Elle porte les descriptions, les synonymes français, les règles métier et les indicateurs.
  - Elle déclare les vues sémantiques, qui appliquent une fois pour toutes les filtres métier, et les jointures.
  - Elle décrit les termes ambigus (Tally demande alors une précision) et les notes pour l'IA.
- **Réponses vérifiées** :
  - Chaque nombre de la réponse doit figurer dans le résultat.
  - Les affirmations du type « le plus élevé » sont comparées au maximum réel.
  - Sinon, la réponse est réécrite ou remplacée par un modèle de réponse fiable.
- **Exemples validés** : les questions de test d'une base (écran « Évaluation ») servent d'exemples au modèle ; les plus proches de la question sont ajoutées au prompt.
- **Confidentialité réglable** : par base, l'admin choisit si Tally peut vérifier le SQL sur la base, l'exécuter,
  montrer les données et les envoyer au modèle. L'utilisateur peut aussi cocher « SQL seulement » pour une question :
  la requête est écrite et contrôlée, sans être exécutée.
- **Conversation** : les questions de suite (« seulement pour mars », « et par mois ? ») reprennent la requête
  précédente.

## Administration dans l'interface

Tout se règle dans l'application, sans toucher aux fichiers du serveur, par un compte administrateur :

| Écran | Rôle |
|---|---|
| Bases de données | ajouter, modifier, tester des connexions Oracle ou PostgreSQL (alerte si le compte peut écrire), plusieurs schémas par base ; cases « ce que Tally peut faire des données » (vérifier par EXPLAIN, exécuter, montrer les données, les envoyer au modèle) : tout décoché = générateur de SQL pur |
| Tables | exposer ou masquer des tables, marquer les colonnes de données personnelles, décrire tables et colonnes, ajouter des notes pour l'IA (bouton « Décrire et annoter ») |
| Règles et vocabulaire | règles métier, synonymes, indicateurs, vues sémantiques (avec leurs notes) et jointures, avec des boutons Ajouter / Supprimer, sans écrire de YAML |
| Couche sémantique | éditeur YAML avec vérification contre la base, import/export, versions et restauration |
| Évaluation | questions de test par base, lancement en arrière-plan, score et détail question par question |
| Utilisateurs | comptes administrateur / utilisateur, accès par base, mots de passe provisoires |
| Réglages | modèle, file d'attente du modèle (questions simultanées par carte graphique), limites des requêtes, durée de session, sauvegardes |

Chacun ne voit que ses conversations ; le journal d'audit (question, SQL, résultat obtenu, durée, jamais les données)
est visible des administrateurs.

## Démarrer

**Sur un serveur** (Ubuntu/Debian, avec ou sans cartes NVIDIA) : `./installer.sh prerequis`, puis
`./installer.sh serveur --systemd --https NOM`, avec `--vllm` sur des cartes NVIDIA récentes. Le script fait tout
(HTTPS et sauvegarde de chaque nuit compris) et liste ce qui reste à faire ; `./installer.sh mettre-a-jour` pour les
versions suivantes. Voir [docs/deploiement.md](docs/deploiement.md).

**Sur un poste, à la main :**

Prérequis : Python 3.12, Node.js 20+, [Ollama](https://ollama.com) avec le modèle, et pour chaque base un compte en
lecture seule (voir [docs/oracle.md](docs/oracle.md)).

```bash
ollama pull qwen2.5-coder:14b
cp .env.example .env          # réglages du serveur (droits 600, jamais commité)
cd web && npm ci && cd ..
./tally.sh demarrer           # API sur 127.0.0.1:8000, interface sur http://127.0.0.1:3000
```

Au premier démarrage, le compte `admin` / `admin` est créé ; son mot de passe est à changer à la première connexion.
Les bases se déclarent ensuite dans l'écran « Bases de données ».

Commandes utiles :

```bash
./tally.sh etat | arreter | redemarrer | journaux
./tally.sh question "Combien de commandes payées en Europe ?"
./tally.sh sauvegarder | restaurer instance/backups/…
./tally.sh admin                # remet admin / admin (à changer à la connexion suivante)
./tally.sh mot-de-passe NOM     # nouveau mot de passe provisoire pour un compte
```

Installation sur un serveur partagé (HTTPS avec Caddy, systemd, sauvegardes) : [docs/deploiement.md](docs/deploiement.md).

## Documentation

- [docs/guide-utilisateur.md](docs/guide-utilisateur.md) : poser ses questions, converser, ce que Tally refuse, que faire en cas d'erreur.
- [docs/deploiement.md](docs/deploiement.md) : installer et maintenir Tally sur un serveur.
- [docs/oracle.md](docs/oracle.md) : comptes Oracle en lecture seule et droits à accorder.
- [docs/couche-semantique.md](docs/couche-semantique.md) : écrire la couche sémantique d'une base.
- [docs/benchmark.md](docs/benchmark.md) : mesurer la qualité des réponses en ligne de commande.

## Qualité mesurée

Le banc Oracle d'exemple ([examples/banc-oracle](examples/banc-oracle)) compte 21 questions en français :
- 18 questions attendent une réponse (comptages, chiffre d'affaires, séries mensuelles, top N, jointures externes,
  question de suite) ;
- 3 demandes doivent être refusées (suppression, modification, adresses e-mail).

Avec `qwen2.5-coder:14b` en local, Tally est passé de **16/21 à 21/21** après avoir travaillé les consignes, les règles
et les notes de la couche sémantique. Le score se rejoue depuis l'écran « Évaluation ».

## Développement

```bash
python -m pytest -q                       # tests (PostgreSQL : TEST_DATABASE_URL ; Oracle : TEST_ORACLE_ADMIN_URL)
ruff check src tests && ruff format --check src tests && mypy
cd web && npx tsc --noEmit && npx eslint .
cd web && TEST_DATABASE_URL=… npm run e2e  # navigateur (Playwright) : questions en cours, rechargement, changement de base
sphinx-build -b html docs docs/_build/html  # documentation du code (docstrings Google, napoleon) : docs/_build/html/index.html ; en ligne : https://quentinsrr.github.io/tally_fr/
```

Code : `src/tally/` (agent, validateur, couche sémantique, API FastAPI, gestion des bases dans `workspace/`),
interface Next.js dans `web/`.

## Licence

[MIT](LICENSE). Projet d'origine © 2026 Ivan Savchenko.
