# Installer Tally sur un serveur partagé

Pour : la personne qui installe et maintient le serveur. Une fois en place, tout le reste (bases, tables, couche
sémantique, comptes, réglages) se fait dans l'interface, par un administrateur.

```
navigateur ──HTTPS──▶ Caddy (443) ──▶ interface  127.0.0.1:3000   (next start)
                                  └─▶ API        127.0.0.1:8000   (/api/*, /health)
```

L'API et l'interface n'écoutent que sur 127.0.0.1 : seul Caddy est joignable depuis le réseau, en HTTPS.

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

```dotenv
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

`deploy/Caddyfile` est prêt : remplacer `tally.example.org` par le nom du serveur, puis :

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

## 6. Sauvegardes

Tout ce qui a été saisi dans l'application est dans `instance/tally.db` : connexions, couches sémantiques et leurs
versions, comptes, droits, historique, réglages.

- **Automatique** : une copie à chaque démarrage. **À la demande** : `./tally.sh sauvegarder` ou le bouton de l'écran
  Réglages. Les copies sont cohérentes même pendant que le serveur tourne. Les 30 dernières sont gardées dans
  `instance/backups/`.
- **Tous les jours** (crontab du compte `tally`) :
  `0 2 * * * cd /srv/tally && ./tally.sh sauvegarder >/dev/null`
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

## Liste de contrôle

- [ ] `.env` en 600, avec `TALLY_MODE=production` et `TALLY_COOKIE_SECURE=true`
- [ ] `instance/` en 700, `instance/tally.db` et `secret.key` en 600 (Tally les crée ainsi)
- [ ] clé copiée dans le coffre à mots de passe
- [ ] Caddy en HTTPS ; les ports 3000 et 8000 ne sont pas joignables depuis le réseau
- [ ] comptes de base de données en lecture seule (le test de connexion signale les droits d'écriture)
- [ ] sauvegarde quotidienne recopiée ailleurs ; restauration essayée une fois
- [ ] mot de passe d'`admin` changé dès l'installation ; un administrateur de secours (deux comptes admin)
