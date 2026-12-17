# Installer Tally sur un serveur partagé

Pour : la personne qui installe et maintient le serveur. Une fois en place, tout le reste (bases, tables, couche
sémantique, comptes, réglages) se fait dans l'interface, par un administrateur.

```
navigateur ──HTTPS──▶ Caddy (443) ──▶ interface  127.0.0.1:3000   (next start)
                                  └─▶ API        127.0.0.1:8000   (/api/*, /health)
```

L'API et l'interface n'écoutent que sur 127.0.0.1 : seul Caddy est joignable depuis le réseau, en HTTPS.

## Installation en une commande

`installer.sh` fait les sections 1 à 6 et la 9, comme dans MedFlow. Chaque étape vérifie d'abord si elle est déjà
faite : le relancer est sans risque, et il ne remplace jamais un `.env` existant. Journal : `installation.log`.

```bash
git clone https://github.com/quentinsrr/tally_fr.git /srv/tally && cd /srv/tally   # compte « tally »
./installer.sh prerequis                 # une fois, sudo : git, curl, make, Ollama (version figée) ; pilote NVIDIA contrôlé
./installer.sh serveur --vllm --systemd --https tally.exemple.fr
                                         # cartes NVIDIA récentes : vLLM ; sans --vllm : Ollama
# remplir dans .env la première base à interroger, puis :
sudo systemctl restart tally
./installer.sh verifier                  # contrôle seul, à tout moment
./installer.sh mettre-a-jour             # plus tard : nouvelle version du code
```

Réseau interne sans DNS public : ajouter le certificat de l'établissement,
`--https tally.interne --certificat /etc/ssl/tally.crt /etc/ssl/tally.key`.

`serveur` :

1. crée l'environnement Python 3.12 (`.venv`, dépendances et empreintes de `uv.lock`) et installe l'interface ;
   uv et Node.js sont téléchargés dans `.outils/` s'ils manquent (versions figées, empreintes vérifiées) ;
2. détecte les cartes NVIDIA (`nvidia-smi` : nombre, mémoire, capacité) et choisit le fournisseur du modèle :
   - `--vllm` : vLLM, une copie du modèle par carte. Le modèle est Qwen2.5-Coder 14B, en version complète sur des
     cartes de 40 Go ou plus, en AWQ (4 bits) en dessous. Il faut la capacité 7.5 ou plus (Turing, Ampere, Ada,
     Hopper) ; une V100 (7.0) garde Ollama ;
   - sinon Ollama, avec les réglages de `deploy/ollama-tally.conf` sur cartes NVIDIA. Le script propose `--vllm`
     quand les cartes le permettent ;
3. crée `.env` depuis `.env.example`, s'il n'existe pas : mode production, fournisseur, modèle, clé de vLLM ;
4. installe le modèle :
   - vLLM : environnement séparé dans `/opt/tally-vllm`, version figée dans `deploy/vllm/requirements.txt` ; réglages
     calculés pour la machine dans `/etc/tally/vllm.env` (droits 600, la clé y est) ; service `tally-vllm` ;
     attente du téléchargement et du chargement du modèle ;
   - Ollama : téléchargement du modèle ;

   puis un appel d'essai (`tally llm-check`) ;
5. avec `--systemd`, installe et démarre le service `tally` (`deploy/tally.service`, adapté au compte et au dossier),
   et la sauvegarde de chaque nuit (`deploy/tally-sauvegarde.timer`, section 6) ;
6. avec `--https NOM`, installe Caddy (paquet du système) et lui donne `deploy/Caddyfile` pour ce nom, contrôlé par
   `caddy validate` ; un Caddyfile déjà là, d'un autre usage, est gardé dans `/etc/caddy/Caddyfile.avant-tally`. Il
   met `TALLY_COOKIE_SECURE=true` dans `.env` (la seule ligne d'un `.env` existant qu'il change), puis vérifie que
   `https://NOM` répond.

Le bilan liste ce qui reste à faire, par exemple la base à interroger dans `.env`.

**Mise à jour** : `./installer.sh mettre-a-jour` fait `git pull` (il refuse si des fichiers suivis ont été modifiés
sur le serveur), puis relance `serveur` avec le script à jour : dépendances, interface recompilée, services
redémarrés. `.env`, `instance/` et les modèles déjà téléchargés ne sont pas touchés.

## 1. Prérequis

- Linux, un compte système dédié (par exemple `tally`), sans droits d'administration.
- Python : un environnement dédié (Python 3.12, dépendances de `uv.lock`). Si l'interpréteur n'est pas
  `~/micromamba/envs/text2sql/bin/python`, indiquer son chemin dans `TALLY_PYTHON`.
- Node.js 20 ou plus, puis `cd web && npm ci`.
- Ollama et le modèle (`ollama pull qwen2.5-coder:14b`), ou un autre fournisseur de modèle (voir `.env.example`).
- [Caddy](https://caddyserver.com/docs/install) pour le HTTPS.
- Pour chaque base à interroger, un compte en **lecture seule** (voir docs/oracle.md pour Oracle).

## 2. Le profil `.env`

Copier `.env.example` en `.env` (droits 600, jamais commité). Il ne contient que ce qui concerne le serveur :

```ini
TALLY_MODE=production
TALLY_COOKIE_SECURE=true                      # cookie de session envoyé en HTTPS seulement
TALLY_CORS_ORIGINS=https://tally.exemple.fr
TALLY_LLM_PROVIDER=ollama
TALLY_LLM_MODEL=qwen2.5-coder:14b
# TALLY_SECRET_KEY=...                        # sinon instance/secret.key est créée au premier démarrage
```

Les bases de données ne se déclarent pas ici mais dans l'interface (écran « Bases de données »). Si le `.env`
décrit une base (`TALLY_DB_DIALECT`, `TALLY_READER_DATABASE_URL`…), elle est importée comme première connexion
au premier démarrage.

## 3. Premier démarrage

```bash
./tally.sh demarrer     # compile l'interface la première fois (une minute), sauvegarde, lance l'API et l'interface
./tally.sh etat
```

En mode production, l'interface est recompilée automatiquement quand son code change.

**Comptes** (comme dans MedFlow) :

- Au premier démarrage, Tally crée le compte **`admin`, mot de passe `admin`**. À la première connexion, il faut en
  choisir un autre avant de pouvoir faire quoi que ce soit : se connecter tout de suite après l'installation.
- Les administrateurs créent les comptes dans l'écran **Utilisateurs**. Tally génère un **mot de passe provisoire**,
  affiché une seule fois, à transmettre par un canal sûr. La personne choisit le sien à sa première connexion.
  « Réinitialiser le mot de passe » donne un nouveau mot de passe provisoire.
- Mots de passe : 12 caractères au moins, sans l'identifiant, au moins 5 caractères différents. Ils sont hachés
  (scrypt) et ne sont jamais journalisés.
- Après 5 échecs, l'identifiant est bloqué 15 minutes depuis l'adresse des essais (des essais faux depuis un autre poste
  ne bloquent pas le titulaire).
- Admin bloqué ou oublié, sur le serveur : `./tally.sh admin` remet `admin` / `admin` (à changer à la connexion
  suivante) ; `./tally.sh mot-de-passe NOM` affiche un nouveau mot de passe provisoire.

## 4. HTTPS avec Caddy

`./installer.sh serveur --https NOM` fait cette section. À la main : `deploy/Caddyfile` est prêt, remplacer
`tally.example.org` par le nom du serveur, puis :

```bash
sudo cp deploy/Caddyfile /etc/caddy/Caddyfile && sudo systemctl reload caddy
```

- **Nom public** (DNS qui pointe sur le serveur, ports 80 et 443 ouverts) : Caddy obtient et renouvelle seul le
  certificat.
- **Réseau interne** sans DNS public : mettre le certificat de l'établissement avec
  `tls /chemin/tally.crt /chemin/tally.key` (voir le commentaire dans le fichier).

Le Caddyfile ajoute les en-têtes de sécurité (HSTS, X-Frame-Options, nosniff). Il ne met pas en tampon le flux des
réponses (`flush_interval -1`), sinon les étapes de la réponse n'apparaîtraient qu'à la fin.

Contrôle : `https://tally.exemple.fr` affiche l'écran de connexion. Après connexion, l'écran **Réglages**, section
« Sécurité du serveur », doit indiquer l'accès en HTTPS et le cookie réservé au HTTPS.

> Avec `TALLY_COOKIE_SECURE=true`, on ne peut plus se connecter en HTTP (le navigateur refuse le cookie) : c'est voulu.
> Pour un essai en local sans HTTPS, ne pas mettre `TALLY_MODE` ni `TALLY_COOKIE_SECURE`.

## 5. Démarrage automatique (systemd)

`./installer.sh serveur --systemd` l'installe depuis `deploy/tally.service`. À la main,
`/etc/systemd/system/tally.service` :

```ini
[Unit]
Description=Tally
After=network-online.target ollama.service
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
User=tally
WorkingDirectory=/srv/tally
ExecStart=/srv/tally/tally.sh demarrer
ExecStop=/srv/tally/tally.sh arreter
TimeoutStartSec=600

[Install]
WantedBy=multi-user.target
```

Puis `sudo systemctl enable --now tally`. Les journaux restent dans `.cache/run/` (`./tally.sh journaux`).

## Annuaire de l'établissement (LDAP / Active Directory)

Facultatif : les personnes se connectent avec leur identifiant et leur mot de passe habituels. Dans `.env` :

```bash
TALLY_LDAP_URL=ldaps://annuaire.exemple.fr
TALLY_LDAP_BIND_DN=CN=svc-tally,OU=Services,DC=exemple,DC=fr     # compte de service, lecture seule
TALLY_LDAP_BIND_PASSWORD=…
TALLY_LDAP_BASE_DN=OU=Personnes,DC=exemple,DC=fr
TALLY_LDAP_USER_GROUP=CN=Tally-Utilisateurs,OU=Groupes,DC=exemple,DC=fr   # facultatif : qui peut se connecter
TALLY_LDAP_ADMIN_GROUP=CN=Tally-Admins,OU=Groupes,DC=exemple,DC=fr        # facultatif : qui administre
```

- Tally cherche la personne avec le compte de service (filtre `TALLY_LDAP_USER_FILTER`, par défaut
  `sAMAccountName` pour Active Directory ou `uid` pour OpenLDAP), puis vérifie le mot de passe en se connectant à
  l'annuaire en son nom. Le mot de passe n'est jamais gardé par Tally.
- Le compte Tally est créé à la première connexion, avec le nom affiché de l'annuaire. **Il n'a accès à aucune
  base** : l'administrateur les donne dans l'écran Utilisateurs (badge « annuaire »). Désactiver le compte dans Tally
  suffit à bloquer la personne, même si l'annuaire l'accepte.
- Avec `TALLY_LDAP_ADMIN_GROUP`, le rôle suit l'appartenance au groupe à chaque connexion ; sans, il se règle dans
  Tally. Les groupes imbriqués ne sont pas suivis : nommer le groupe dont les personnes sont membres directs.
- Le compte local `admin` reste utilisable, y compris quand l'annuaire ne répond pas : c'est le compte de secours.
  Les autres comptes locaux aussi.
- Utiliser `ldaps://` (chiffré). Le compte de service n'a besoin que de lire les personnes et les groupes.

Essai : se connecter avec un compte de l'annuaire, puis vérifier dans Utilisateurs que le compte est apparu. Un
annuaire injoignable affiche « l'annuaire de l'établissement ne répond pas » (détail dans `./tally.sh journaux`).

## Suivi

L'écran **Suivi** (administrateurs) montre, pour toutes les bases, sur 7 à 90 jours : le nombre de questions et
d'utilisateurs, la part répondue, les erreurs et les refus, le temps de réponse (médiane et 95 % des questions),
les 👍 / 👎, puis le détail par base et les réponses les plus lentes. Il lit le journal d'audit, jamais les données
des résultats. Pour un modèle servi sur ce serveur, il montre aussi la file d'attente depuis le dernier démarrage :
une attente qui s'allonge aux heures chargées veut dire que le modèle est saturé (une carte de plus, ou vLLM).

## 6. Sauvegardes

Tout ce qui a été saisi dans l'application est dans `instance/tally.db` : connexions, couches sémantiques et leurs
versions, comptes, droits, historique, réglages.

- **Automatique** : une copie à chaque démarrage. **À la demande** : `./tally.sh sauvegarder` ou le bouton de l'écran
  Réglages. Les copies sont cohérentes même pendant que le serveur tourne. Les 30 dernières sont gardées dans
  `instance/backups/`.
- **Chaque nuit** : installée par `./installer.sh serveur --systemd` (`tally-sauvegarde.timer`, vers 2 h, rattrapée au
  démarrage si le serveur était éteint). Prochaine : `systemctl list-timers tally-sauvegarde`. Sans systemd, crontab
  du compte `tally` : `0 2 * * * cd /srv/tally && ./tally.sh sauvegarder >/dev/null`
- **Copier ailleurs** : `instance/backups/` est sur le même disque. Le recopier vers une autre machine, avec l'outil de
  sauvegarde de l'établissement.
- **La clé** (`instance/secret.key` ou `TALLY_SECRET_KEY`) n'est **pas** dans les sauvegardes : la garder à part, dans
  le coffre à mots de passe. Sans elle, les mots de passe des bases sont illisibles et sont à ressaisir. Le reste de la
  sauvegarde reste utilisable.

Restaurer :

```bash
./tally.sh arreter
./tally.sh restaurer instance/backups/tally-AAAAMMJJ-HHMMSS-….db   # la base actuelle est d'abord sauvegardée
./tally.sh demarrer
```

## 7. Mettre à jour

```bash
./tally.sh sauvegarder
git pull
# dépendances Python si uv.lock a changé, puis : cd web && npm ci
./tally.sh redemarrer          # l'interface est recompilée si son code a changé
```

La base de l'application se met à jour seule au démarrage (colonnes et tables ajoutées).

## 8. Carte graphique

Le modèle tourne dans Ollama : c'est le **service Ollama** qui choisit la carte, Tally ne fait que régler combien de
couches du modèle y vont. Contrôle : `ollama ps` (colonne PROCESSOR) ou l'écran **Réglages** de Tally, qui affiche pour
chaque modèle chargé la part tenue par la carte graphique (« 100 % carte graphique », ou une part sur le processeur).

- **Carte NVIDIA** : rien à faire, Ollama l'utilise par CUDA. Plusieurs cartes : choisir avec `CUDA_VISIBLE_DEVICES`
  dans le service, ou une instance d'Ollama par carte, chacune sur son port (`CUDA_VISIBLE_DEVICES=0
  OLLAMA_HOST=127.0.0.1:11434`, `CUDA_VISIBLE_DEVICES=1 OLLAMA_HOST=127.0.0.1:11435`), listées dans
  `TALLY_OLLAMA_HOSTS` (voir « File d'attente » ci-dessous).
- **Puce graphique intégrée** (Intel Iris Xe, AMD Radeon intégrée) : par Vulkan, écartée par défaut. Avec le pilote
  Vulkan de Mesa (`mesa-vulkan-drivers`) :

  ```bash
  sudo mkdir -p /etc/systemd/system/ollama.service.d
  printf '[Service]\nEnvironment="OLLAMA_VULKAN=1"\nEnvironment="OLLAMA_IGPU_ENABLE=1"\n' \
    | sudo tee /etc/systemd/system/ollama.service.d/vulkan.conf
  sudo systemctl daemon-reload && sudo systemctl restart ollama
  ```

  **Charabia ou réponse vide** (« empty answer from Ollama ») sur certaines questions : le calcul Vulkan de la puce
  Intel déraille sur des prompts longs lus par lots de 512 jetons (vu sur la base démo, schéma complet d'environ 3 000
  jetons ; Ollama a même planté une fois). Cause : le pilote `i915` coupe tout calcul plus long que
  `preempt_timeout_ms` (journal du noyau : « GPU HANG … preemption time out »), et un lot de jetons trop gros le
  dépasse. Baisser « Taille des lots de lecture » dans Réglages (`TALLY_OLLAMA_NUM_BATCH`) : 256 suffit sur la base
  démo, 64 sur des prompts de 5 000 jetons. Ou allonger ce délai (à refaire à chaque démarrage) :

  ```bash
  cat /sys/class/drm/card*/engine/rcs0/preempt_timeout_ms          # 640 par défaut
  echo 30000 | sudo tee /sys/class/drm/card*/engine/rcs0/preempt_timeout_ms
  ```

  `tally llm-check` (et `./tally.sh verifier`) envoie un prompt long de ce type et signale une réponse incohérente.

  Mesuré sur un portable Intel i7-1185G7 (Iris Xe, 32 Go), `qwen2.5-coder:14b` : lecture du prompt 12,8 → 42 jetons/s,
  écriture inchangée (~4 jetons/s, limitée par la mémoire partagée). Les prompts de Tally étant longs, une question passe
  d'environ 3 minutes à environ 1 minute.
- **Réglage dans Tally** : « Couches sur la carte graphique » dans Réglages (`TALLY_OLLAMA_NUM_GPU`) : -1 = toutes celles
  qui tiennent (défaut), 0 = processeur seul, N = N couches, par exemple pour laisser de la mémoire graphique à un autre
  programme. Une part sur le processeur dans Réglages signale un modèle ou un contexte trop gros pour la carte : baisser
  le contexte ou prendre un modèle plus petit.

### File d'attente du modèle

Tous les appels au modèle du serveur passent par une seule file d'attente : questions de tous les utilisateurs et de
toutes les bases, évaluations, titres des conversations. Le module est `tally.llm.gpu_queue`, repris de MedFlow. La
file ne laisse passer que `TALLY_GPU_SLOTS` appels à la fois **par instance d'Ollama** (1 par défaut), dans l'ordre
d'arrivée. Plusieurs questions simultanées ne saturent donc jamais la mémoire de la carte. Pendant l'attente,
l'utilisateur voit sa place dans la frise (« En attente du modèle : 1 question avant la vôtre »).

| Variable | Défaut | Rôle |
|---|---|---|
| `TALLY_OLLAMA_HOSTS` | vide (= `TALLY_OLLAMA_BASE_URL`) | instances d'Ollama, une par carte, séparées par des virgules |
| `TALLY_GPU_SLOTS` | 1 | appels simultanés par instance ; 0 = sans limite (vLLM) |
| `TALLY_GPU_MAX_WAITING` | 50 | au-delà, une nouvelle question est refusée avec un message clair |
| `TALLY_GPU_MAX_WAIT_SECONDS` | 900 | au-delà, la question abandonne |

- **Plusieurs cartes** : une instance d'Ollama par carte (voir ci-dessus), puis
  `TALLY_OLLAMA_HOSTS=http://127.0.0.1:11434,http://127.0.0.1:11435`. Un appel prend la première instance libre de la
  liste. Les appels d'une même question restent ainsi sur la même carte tant qu'elle est libre, ce qui permet à Ollama
  de réutiliser le début du prompt déjà lu. Un appel qui ne peut pas partir ne bloque pas un appel suivant qui
  pourrait partir sur une autre carte.
- **Deux questions par carte** : `OLLAMA_NUM_PARALLEL=2` dans le service Ollama, **et** `TALLY_GPU_SLOTS=2`. Sinon,
  la file sérialise les appels avant même qu'ils n'atteignent Ollama. Vérifier avec `ollama ps` que tout tient en
  mémoire graphique : le contexte est alloué pour chaque séquence.
- **vLLM** (serveur NVIDIA, beaucoup d'utilisateurs) : voir § 9.
- **Suivi** : l'écran Réglages montre la file (en attente, occupation de chaque instance, attente et durée médianes)
  et compte les refus, les attentes dépassées et les erreurs « mémoire GPU ». Le nombre de créneaux et la taille de
  la file s'y règlent aussi, sans redémarrer.

### Questions en cours et navigation

Une question continue sur le serveur quoi que fasse la page : changer d'écran, de conversation ou de base, ou
recharger la page, ne l'arrête pas. Le serveur garde en mémoire les questions en cours de chaque utilisateur
(`/api/runs`) ; une page rechargée les retrouve et reprend leur affichage. Le navigateur envoie au plus 3 questions à
la fois, les suivantes attendent leur tour, notées dans le navigateur. Dans une même conversation, une question de
suite attend la réponse de la précédente. Changer de base ne recharge pas la page. Chaque question est aussi notée
dans la base de l'application (table `pending_questions`) jusqu'à sa fin : un serveur arrêté en pleine question la
repose au démarrage suivant, pour le même utilisateur (s'il a toujours accès à la base), et la page qui s'y rattache
reçoit la réponse.

## 9. vLLM (serveur NVIDIA, plusieurs utilisateurs)

Ollama traite les questions une par une sur chaque carte. vLLM, lui, en traite des dizaines ensemble sur la même carte
(*continuous batching*), et répartit les requêtes entre plusieurs cartes derrière **une seule adresse**. C'est le bon
choix dès que plusieurs personnes interrogent Tally en même temps. Il faut une carte NVIDIA : vLLM ne tourne pas
utilement sur une puce graphique intégrée, où Ollama reste la solution.

**Installation** : `./installer.sh serveur --vllm --systemd` (voir le début de ce guide) installe vLLM comme un
service systemd (`deploy/vllm/`), sans Docker, comme dans MedFlow. Ses réglages sont dans `/etc/tally/vllm.env` ;
après un changement, `sudo systemctl restart tally-vllm`. La clé est lue dans l'environnement (`VLLM_API_KEY`) : elle
n'apparaît pas dans la liste des processus.

**Variante Docker** (avec le NVIDIA Container Toolkit), ici sur 2 cartes :

```bash
docker run -d --name vllm --restart unless-stopped --gpus all --ipc=host \
  -p 127.0.0.1:8001:8000 -v /srv/vllm/cache:/root/.cache/huggingface \
  vllm/vllm-openai:v0.35.0 \
  --model Qwen/Qwen2.5-Coder-14B-Instruct-AWQ \
  --data-parallel-size 2 --max-model-len 16384 \
  --enable-prefix-caching --api-key "$(cat /srv/vllm/key)"
```

- `--data-parallel-size N` : une copie du modèle par carte, vLLM répartit les requêtes. Pour un modèle trop gros pour
  une carte, `--tensor-parallel-size 2` le coupe sur deux cartes (les deux options se combinent).
- `--max-model-len 16384` : la taille de contexte, l'équivalent de `TALLY_OLLAMA_NUM_CTX`.
- `--enable-prefix-caching` : le début des prompts de Tally (consignes, schéma) est lu une fois puis réutilisé.
- L'adresse reste locale (`127.0.0.1:8001`, le port 8000 est celui de Tally). Si vLLM tourne sur une autre machine, la
  clé `--api-key` est obligatoire et le flux doit rester sur le réseau interne.
- Modèle : la version AWQ (4 bits) du 14b tient sur une carte de 16 Go ; sur 40 Go ou plus, la version complète
  `Qwen/Qwen2.5-Coder-14B-Instruct` est un peu plus précise. Relancer l'évaluation après tout changement.

**Profil `.env` de Tally** :

```ini
TALLY_LLM_PROVIDER=vllm
TALLY_VLLM_BASE_URL=http://127.0.0.1:8001/v1
TALLY_VLLM_API_KEY=...            # la clé donnée à vLLM
TALLY_LLM_MODEL=Qwen/Qwen2.5-Coder-14B-Instruct-AWQ
TALLY_GPU_SLOTS=0                 # vLLM gère la charge ; ou un plafond, ex. 32
```

Les appels passent toujours par la file d'attente du § 8 : ils y sont mesurés, et `TALLY_GPU_SLOTS` peut plafonner le
nombre de questions envoyées à la fois (par exemple 32) pour qu'un afflux reste en file côté Tally, avec la position
affichée, plutôt que de ralentir tout le monde. Comme avec Ollama, rien ne sort du serveur : vLLM est traité comme un
modèle local (pas de compteur d'appels ni de cache de réponses). L'écran Réglages liste les modèles servis par vLLM.

**Contrôle** : `curl -H "Authorization: Bearer $(cat /srv/vllm/key)" http://127.0.0.1:8001/v1/models`, puis
`./tally.sh question "Combien de clients ?"`.

## Liste de contrôle

- [ ] `.env` en 600, avec `TALLY_MODE=production` et `TALLY_COOKIE_SECURE=true`
- [ ] `instance/` en 700, `instance/tally.db` et `secret.key` en 600 (Tally les crée ainsi)
- [ ] clé copiée dans le coffre à mots de passe
- [ ] Caddy en HTTPS ; les ports 3000 et 8000 ne sont pas joignables depuis le réseau
- [ ] comptes de base de données en lecture seule (le test de connexion signale les droits d'écriture)
- [ ] sauvegarde quotidienne recopiée ailleurs ; restauration essayée une fois
- [ ] mot de passe d'`admin` changé dès l'installation ; un administrateur de secours (deux comptes admin)
