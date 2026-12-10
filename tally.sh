#!/usr/bin/env bash
# Tally : lancer, arrêter et interroger l'agent en une commande.
#
#   ./tally.sh demarrer            serveur (API) + interface web, puis ouvrir http://127.0.0.1:3000
#   ./tally.sh arreter             tout arrêter
#   ./tally.sh etat                ce qui tourne, avec quel profil
#   ./tally.sh question "…"        poser une question dans le terminal (sans l'interface)
#   ./tally.sh verifier            modèle Ollama + couche sémantique contrôlés contre la base
#   ./tally.sh journaux            suivre les journaux du serveur et de l'interface
#   ./tally.sh admin               admin bloqué ? remet admin / admin (à changer à la connexion suivante)
#   ./tally.sh utilisateurs        comptes, rôles et bases ouvertes à chacun
#   ./tally.sh mot-de-passe NOM    nouveau mot de passe provisoire (affiché une fois, à changer à la connexion)
#   ./tally.sh sauvegarder         copier la base de l'application dans instance/backups (aussi fait à chaque démarrage)
#   ./tally.sh restaurer FICHIER   remettre une sauvegarde en place (application arrêtée)
#
# Profil de réglages : TALLY_PROFIL=fichier ./tally.sh demarrer (par défaut .env s'il existe, sinon .env.banc).
# Les profils (.env, .env.*) contiennent des mots de passe : jamais commités, modèle dans .env.example.
# Serveur partagé : TALLY_MODE=production dans le profil (interface compilée, derrière HTTPS) : docs/deploiement.md.
set -euo pipefail

RACINE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Python : TALLY_PYTHON, sinon l'environnement micromamba du poste de développement, sinon celui d'installer.sh (.venv).
if [[ -n "${TALLY_PYTHON:-}" ]]; then PY="$TALLY_PYTHON"
elif [[ -x "$HOME/micromamba/envs/text2sql/bin/python" ]]; then PY="$HOME/micromamba/envs/text2sql/bin/python"
else PY="$RACINE/.venv/bin/python"; fi
# Node.js téléchargé par installer.sh quand la machine n'en a pas.
[[ -x "$RACINE/.outils/node/bin/node" ]] && export PATH="$RACINE/.outils/node/bin:$PATH"
TALLY="$(dirname "$PY")/tally"
RUN="$RACINE/.cache/run"
PORT_API="${TALLY_PORT_API:-8000}"
PORT_WEB="${TALLY_PORT_WEB:-3000}"
CONTENEUR_ORACLE="${TALLY_CONTENEUR_ORACLE:-medflow-oracle-banc}"

if [[ -n "${TALLY_PROFIL:-}" ]]; then PROFIL="$TALLY_PROFIL"
elif [[ -f "$RACINE/.env" ]]; then PROFIL="$RACINE/.env"
else PROFIL="$RACINE/.env.banc"; fi
[[ "$PROFIL" = /* ]] || PROFIL="$RACINE/$PROFIL"
export TALLY_ENV_FILE="$PROFIL"

ok()    { printf '  \033[32m✓\033[0m %s\n' "$*"; }
info()  { printf '  · %s\n' "$*"; }
echec() { printf '  \033[31m✗\033[0m %s\n' "$*" >&2; exit 1; }

# Valeur d'un réglage du profil (sans jamais l'afficher s'il s'agit d'un secret).
reglage() { grep -E "^$1=" "$PROFIL" 2>/dev/null | tail -1 | cut -d= -f2- || true; }

en_marche() { [[ -f "$RUN/$1.pid" ]] && kill -0 "$(cat "$RUN/$1.pid")" 2>/dev/null; }
# Le serveur répond (n'importe quel code HTTP : /health demande d'être connecté).
repond() { [[ "$(curl -s -o /dev/null -w '%{http_code}' "$1")" != 000 ]]; }
port_pris() { ss -ltn "sport = :$1" 2>/dev/null | grep -q LISTEN; }

prerequis() {
  echo "Vérifications"
  [[ -x "$PY" ]] || echec "environnement Python introuvable ($PY) : le créer (Python 3.12, dépendances de uv.lock) ou indiquer TALLY_PYTHON"
  [[ -f "$PROFIL" ]] || echec "profil introuvable : $PROFIL (copier .env.example en .env et le remplir)"
  ok "profil : ${PROFIL#"$RACINE"/}"

  local fournisseur modele url
  fournisseur="$(reglage TALLY_LLM_PROVIDER)"
  if [[ "${fournisseur:-ollama}" == ollama ]]; then
    url="$(reglage TALLY_OLLAMA_BASE_URL)"; url="${url:-http://127.0.0.1:11434}"
    modele="$(reglage TALLY_LLM_MODEL)"; modele="${modele:-qwen2.5-coder:14b}"
    curl -sf "$url/api/tags" >/dev/null || echec "Ollama ne répond pas sur $url (lancer : ollama serve)"
    curl -sf "$url/api/tags" | grep -q "\"$modele\"" || echec "modèle absent d'Ollama : $modele (ollama pull $modele)"
    ok "Ollama : $modele"
  elif [[ "$fournisseur" == vllm ]]; then
    url="$(reglage TALLY_VLLM_BASE_URL)"; url="${url:-http://127.0.0.1:8001/v1}"
    for _ in $(seq 60); do   # vLLM démarré en même temps que le serveur : il charge le modèle
      curl -sf -H "Authorization: Bearer $(reglage TALLY_VLLM_API_KEY)" "$url/models" >/dev/null && break; sleep 5
    done
    curl -sf -H "Authorization: Bearer $(reglage TALLY_VLLM_API_KEY)" "$url/models" >/dev/null \
      || echec "vLLM ne répond pas sur $url (journalctl -u tally-vllm -f)"
    ok "vLLM : $url"
  fi

  if [[ "$(reglage TALLY_DB_DIALECT)" == oracle ]]; then
    local cible hote port
    cible="$(reglage TALLY_READER_DATABASE_URL | sed -E 's#^[a-z]+://[^@]*@##')"   # hôte:port/service, sans identifiants
    hote="${cible%%:*}"; port="$(echo "$cible" | sed -E 's#^[^:]+:([0-9]+).*#\1#')"
    if ! (exec 3<>"/dev/tcp/$hote/$port") 2>/dev/null; then
      if [[ "$hote" =~ ^(127\.0\.0\.1|localhost)$ ]] && docker inspect "$CONTENEUR_ORACLE" >/dev/null 2>&1; then
        info "démarrage du conteneur $CONTENEUR_ORACLE…"
        docker start "$CONTENEUR_ORACLE" >/dev/null
        for _ in $(seq 60); do (exec 3<>"/dev/tcp/$hote/$port") 2>/dev/null && break; sleep 2; done
      fi
      (exec 3<>"/dev/tcp/$hote/$port") 2>/dev/null || echec "base Oracle injoignable : $hote:$port"
    fi
    ok "Oracle : $cible"
  fi

  if [[ ! -e "$RACINE/web/node_modules/@next/swc-linux-x64-gnu" ]]; then
    info "installation des dépendances de l'interface (npm ci)…"
    (cd "$RACINE/web" && npm ci --no-audit --no-fund >/dev/null)
  fi
  ok "interface : dépendances présentes"
}

mode() { local m="${TALLY_MODE:-$(reglage TALLY_MODE)}"; echo "${m:-developpement}"; }

# Production : l'interface est compilée (next build) avec l'adresse de l'API intégrée ; on recompile si le code ou
# cette adresse ont changé. Derrière le proxy HTTPS, l'API est sur la même origine : adresse vide (= chemins relatifs).
compiler_web() {
  local api="$1" build="$RACINE/web/.next/BUILD_ID" stamp="$RUN/web-build-api"
  if [[ -f "$build" && "$(cat "$stamp" 2>/dev/null)" == "$api" ]] \
     && [[ -z "$(find "$RACINE/web/src" "$RACINE/web/package.json" "$RACINE/web/next.config.ts" -newer "$build" -print -quit)" ]]; then
    ok "interface déjà compilée"; return
  fi
  info "compilation de l'interface (next build, une minute environ)…"
  (cd "$RACINE/web" && NEXT_PUBLIC_API_URL="$api" npx --no-install next build >"$RUN/web-build.log" 2>&1) \
    || { tail -20 "$RUN/web-build.log" >&2; echec "compilation de l'interface impossible (journal ci-dessus)"; }
  echo "$api" >"$stamp"
  ok "interface compilée"
}

# Compte admin encore au mot de passe initial : le dire (comme MedFlow, admin / admin à changer).
premiere_connexion() {
  if (cd "$RACINE" && "$TALLY" users list 2>/dev/null) | grep -qE '^admin +admin .*provisional'; then
    echo "Première connexion : identifiant admin, mot de passe admin (à changer aussitôt)."
  fi
}

demarrer() {
  prerequis
  mkdir -p "$RUN"
  local prod=false api_web="http://127.0.0.1:$PORT_API"
  if [[ "$(mode)" == production ]]; then
    prod=true; api_web=""
    [[ "$(reglage TALLY_COOKIE_SECURE)" == true ]] \
      || info "attention : TALLY_COOKIE_SECURE=true manque au profil (cookie de session envoyé aussi en HTTP)"
    compiler_web "$api_web"
  fi
  if [[ -f "$RACINE/instance/tally.db" ]]; then
    (cd "$RACINE" && "$TALLY" backup create --quiet >/dev/null) && ok "sauvegarde de la base de l'application" \
      || info "sauvegarde impossible (voir ./tally.sh sauvegarder)"
  fi
  # Première fois : la base du profil devient la première connexion, gérée ensuite dans l'application.
  if [[ -z "$(cd "$RACINE" && "$TALLY" connections list --ids 2>/dev/null)" ]]; then
    info "première connexion : import de la base du profil…"
    (cd "$RACINE" && "$TALLY" connections import --id principale --name "Base principale") \
      || echec "import impossible : vérifier le profil ${PROFIL#"$RACINE"/}"
  fi
  echo "Démarrage"
  if en_marche api; then ok "serveur déjà lancé"
  else
    port_pris "$PORT_API" && echec "le port $PORT_API est déjà pris (./tally.sh arreter, ou TALLY_PORT_API=…)"
    setsid "$TALLY" serve --host 127.0.0.1 --port "$PORT_API" >"$RUN/api.log" 2>&1 < /dev/null &
    echo $! >"$RUN/api.pid"
    for _ in $(seq 60); do repond "http://127.0.0.1:$PORT_API/health" && break; sleep 1
      en_marche api || { tail -20 "$RUN/api.log" >&2; echec "le serveur s'est arrêté (journal ci-dessus)"; }; done
    repond "http://127.0.0.1:$PORT_API/health" || echec "le serveur ne répond pas (voir $RUN/api.log)"
    ok "serveur : http://127.0.0.1:$PORT_API"
  fi
  if en_marche web; then ok "interface déjà lancée"
  else
    port_pris "$PORT_WEB" && echec "le port $PORT_WEB est déjà pris (./tally.sh arreter, ou TALLY_PORT_WEB=…)"
    # setsid : le serveur web et ses processus enfants forment un groupe qu'arreter supprime d'un coup.
    local commande=dev; $prod && commande=start
    NEXT_PUBLIC_API_URL="$api_web" setsid bash -c 'cd "$1" && exec npx --no-install next "$3" \
      --hostname 127.0.0.1 --port "$2"' _ "$RACINE/web" "$PORT_WEB" "$commande" >"$RUN/web.log" 2>&1 < /dev/null &
    echo $! >"$RUN/web.pid"
    for _ in $(seq 60); do curl -sf -o /dev/null "http://127.0.0.1:$PORT_WEB" && break; sleep 1
      en_marche web || { tail -20 "$RUN/web.log" >&2; echec "l'interface s'est arrêtée (journal ci-dessus)"; }; done
    curl -sf -o /dev/null "http://127.0.0.1:$PORT_WEB" || echec "l'interface ne répond pas (voir $RUN/web.log)"
    ok "interface : http://127.0.0.1:$PORT_WEB"
  fi
  echo
  if $prod; then
    echo "Prêt (production). Accès par l'adresse HTTPS du proxy (docs/deploiement.md) ; arrêt : ./tally.sh arreter"
    premiere_connexion
    return
  fi
  echo "Prêt. Ouvrir http://127.0.0.1:$PORT_WEB  (arrêt : ./tally.sh arreter)"
  premiere_connexion
  echo "Avec le modèle local, compter 1 à 3 minutes par question."
}

arreter() {
  local nom port
  for nom in web api; do
    if en_marche "$nom"; then kill -- "-$(cat "$RUN/$nom.pid")" 2>/dev/null || kill "$(cat "$RUN/$nom.pid")"; ok "$nom arrêté"
    else info "$nom ne tournait pas"; fi
    rm -f "$RUN/$nom.pid"
  done
  for port in "$PORT_WEB" "$PORT_API"; do
    for _ in $(seq 20); do port_pris "$port" || break; sleep 0.5; done
    port_pris "$port" && info "le port $port est encore pris par un autre programme : $(ss -ltnpH "sport = :$port" | grep -o 'users:.*')"
  done
  return 0
}

etat() {
  echo "Profil : ${PROFIL#"$RACINE"/} (mode $(mode))"
  if en_marche api && repond "http://127.0.0.1:$PORT_API/health"; then ok "serveur : http://127.0.0.1:$PORT_API"
  else info "serveur arrêté"; fi
  if en_marche web; then ok "interface : http://127.0.0.1:$PORT_WEB"; else info "interface arrêtée"; fi
  (cd "$RACINE" && "$TALLY" connections list 2>/dev/null | sed 's/^/  · base : /')
}

case "${1:-aide}" in
  demarrer|start) demarrer ;;
  arreter|stop)   arreter ;;
  redemarrer)     arreter; demarrer ;;
  etat|status)    etat ;;
  question|ask)   shift; [[ $# -gt 0 ]] || echec 'usage : ./tally.sh question "Chiffre d'\''affaires par mois en 2026"'
                  prerequis >/dev/null; cd "$RACINE"; exec "$TALLY" ask "$*" ;;
  admin)          cd "$RACINE"; exec "$TALLY" users reset-admin ;;
  utilisateurs)   cd "$RACINE"; exec "$TALLY" users list ;;
  mot-de-passe)   shift; cd "$RACINE"; exec "$TALLY" users reset-password "${1:?usage : ./tally.sh mot-de-passe NOM}" ;;
  sauvegarder)    cd "$RACINE"; exec "$TALLY" backup create ;;
  restaurer)      shift; [[ $# -gt 0 ]] || { "$TALLY" backup list; echec "usage : ./tally.sh restaurer instance/backups/tally-….db"; }
                  en_marche api && echec "arrêter d'abord l'application : ./tally.sh arreter"
                  cd "$RACINE"; exec "$TALLY" backup restore "$1" ;;
  verifier)       prerequis; cd "$RACINE"; "$TALLY" llm-check && "$TALLY" validate-layer ;;
  journaux|logs)  exec tail -n 30 -F "$RUN/api.log" "$RUN/web.log" ;;
  *)              sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//' ;;
esac
