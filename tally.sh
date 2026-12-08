#!/usr/bin/env bash
# Tally : lancer, arrêter et interroger l'agent en une commande.
#
#   ./tally.sh demarrer            serveur (API) + interface web, puis ouvrir http://127.0.0.1:3000
#   ./tally.sh arreter             tout arrêter
#   ./tally.sh etat                ce qui tourne, avec quel profil
#   ./tally.sh question "…"        poser une question dans le terminal (sans l'interface)
#   ./tally.sh verifier            modèle Ollama + couche sémantique contrôlés contre la base
#   ./tally.sh journaux            suivre les journaux du serveur et de l'interface
#   ./tally.sh admin               créer un administrateur (le premier est demandé au premier démarrage)
#   ./tally.sh utilisateurs        comptes, rôles et bases ouvertes à chacun
#   ./tally.sh mot-de-passe NOM    réinitialiser un mot de passe
#
# Profil de réglages : TALLY_PROFIL=fichier ./tally.sh demarrer (par défaut .env s'il existe, sinon .env.banc).
# Les profils (.env, .env.*) contiennent des mots de passe : jamais commités, modèle dans .env.example.
set -euo pipefail

RACINE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${TALLY_PYTHON:-$HOME/micromamba/envs/text2sql/bin/python}"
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

demarrer() {
  prerequis
  mkdir -p "$RUN"
  # Première fois : la base du profil devient la première connexion, gérée ensuite dans l'application.
  if [[ -z "$(cd "$RACINE" && "$TALLY" connections list --ids 2>/dev/null)" ]]; then
    info "première connexion : import de la base du profil…"
    (cd "$RACINE" && "$TALLY" connections import --id principale --name "Base principale") \
      || echec "import impossible : vérifier le profil ${PROFIL#"$RACINE"/}"
  fi
  if [[ -z "$(cd "$RACINE" && "$TALLY" users list 2>/dev/null | grep -E '^[a-z0-9._-]+ +admin ')" ]]; then
    [[ -t 0 ]] || echec "aucun administrateur : lancer ./tally.sh admin pour créer le premier compte"
    info "aucun compte : création du premier administrateur"
    (cd "$RACINE" && "$TALLY" users create-admin) || echec "administrateur non créé"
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
    NEXT_PUBLIC_API_URL="http://127.0.0.1:$PORT_API" setsid bash -c 'cd "$1" && exec npx --no-install next dev \
      --hostname 127.0.0.1 --port "$2"' _ "$RACINE/web" "$PORT_WEB" >"$RUN/web.log" 2>&1 < /dev/null &
    echo $! >"$RUN/web.pid"
    for _ in $(seq 60); do curl -sf -o /dev/null "http://127.0.0.1:$PORT_WEB" && break; sleep 1
      en_marche web || { tail -20 "$RUN/web.log" >&2; echec "l'interface s'est arrêtée (journal ci-dessus)"; }; done
    curl -sf -o /dev/null "http://127.0.0.1:$PORT_WEB" || echec "l'interface ne répond pas (voir $RUN/web.log)"
    ok "interface : http://127.0.0.1:$PORT_WEB"
  fi
  echo
  echo "Prêt. Ouvrir http://127.0.0.1:$PORT_WEB  (arrêt : ./tally.sh arreter)"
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
  echo "Profil : ${PROFIL#"$RACINE"/}"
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
  admin)          cd "$RACINE"; exec "$TALLY" users create-admin ;;
  utilisateurs)   cd "$RACINE"; exec "$TALLY" users list ;;
  mot-de-passe)   shift; cd "$RACINE"; exec "$TALLY" users set-password "${1:?usage : ./tally.sh mot-de-passe NOM}" ;;
  verifier)       prerequis; cd "$RACINE"; "$TALLY" llm-check && "$TALLY" validate-layer ;;
  journaux|logs)  exec tail -n 30 -F "$RUN/api.log" "$RUN/web.log" ;;
  *)              sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//' ;;
esac
