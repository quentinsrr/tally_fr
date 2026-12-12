#!/usr/bin/env bash
# installer.sh — Installe Tally sur un serveur, avec ou sans cartes NVIDIA.
#
#   ./installer.sh prerequis   serveur neuf Ubuntu/Debian (sudo) : git, curl, make, Ollama ; à lancer une fois
#   ./installer.sh serveur     environnement Python, interface web, .env, modèle (vLLM ou Ollama selon les cartes),
#                              service systemd ; prêt à servir
#   ./installer.sh verifier    contrôle seul : ne modifie rien
#   ./installer.sh mettre-a-jour   git pull, puis « serveur » (dépendances, interface, services redémarrés) ;
#                              .env et les données ne sont pas touchés
#
# Options :
#   --vllm           (serveur) installe vLLM et son service (cartes NVIDIA de capacité 7.5 ou plus, sudo)
#   --ollama         (serveur) modèle servi par Ollama, même avec des cartes NVIDIA
#   --modele NOM     modèle (défaut : Qwen2.5-Coder 14B, version adaptée à la mémoire des cartes)
#   --systemd        (serveur) installe et démarre le service tally et la sauvegarde de chaque nuit (sudo)
#   --https NOM      (serveur) Caddy en HTTPS devant Tally pour le nom NOM (sudo) : certificat obtenu seul si le nom
#                    est public (DNS, ports 80 et 443 ouverts)
#   --certificat CRT CLE   (avec --https) certificat de l'établissement, pour un réseau interne
#   --sans-modeles   ne télécharge aucun modèle
#   -h, --help       cette aide
#
# Chaque étape vérifie d'abord si elle est déjà faite : relancer le script est sans risque (il ne remplace jamais un
# .env existant). Journal : installation.log. Guide complet : docs/deploiement.md.

set -euo pipefail

RACINE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$RACINE"
JOURNAL="$RACINE/installation.log"
OUTILS="$RACINE/.outils"
VERSION_PY="3.12"
VERSION_UV="0.13.14"
VERSION_NODE="24.24.0"
VERSION_OLLAMA="0.40.21"
VLLM_ENV="/opt/tally-vllm"
PORT_VLLM=8001

MODE="" MODELE="" VLLM=0 OLLAMA_FORCE=0 SYSTEMD=0 SANS_MODELES=0 NOM_HTTPS="" CERTIFICAT="" CLE_CERTIFICAT=""
ALERTES=()
ARGUMENTS=("$@")

# ---------------------------------------------------------------- affichage
if [ -t 1 ]; then V=$'\e[32m' O=$'\e[33m' R=$'\e[31m' G=$'\e[1m' N=$'\e[0m'; else V="" O="" R="" G="" N=""; fi
etape()  { printf '\n%s== %s%s\n' "$G" "$*" "$N"; }
ok()     { printf '  %s✔%s %s\n' "$V" "$N" "$*"; }
info()   { printf '  · %s\n' "$*"; }
alerte() { printf '  %s!%s %s\n' "$O" "$N" "$*"; ALERTES+=("$*"); }
echec()  { printf '\n  %s✖ %s%s\n' "$R" "$*" "$N" >&2; printf '  Détails : %s\n' "$JOURNAL" >&2; exit 1; }
existe() { command -v "$1" >/dev/null 2>&1; }
aide()   { sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'; exit 0; }
# Valeur d'un réglage du .env (jamais affichée quand c'est un secret).
reglage() { grep -E "^$1=" .env 2>/dev/null | tail -1 | cut -d= -f2- || true; }
SUDO=""; [ "$(id -u)" = 0 ] || SUDO="sudo"

# ---------------------------------------------------------------- arguments
while [ $# -gt 0 ]; do
    case "$1" in
        prerequis|serveur|verifier|mettre-a-jour) MODE="$1" ;;
        --vllm) VLLM=1 ;;
        --ollama) OLLAMA_FORCE=1 ;;
        --modele) MODELE="${2:?--modele demande un nom}"; shift ;;
        --systemd) SYSTEMD=1 ;;
        --sans-modeles) SANS_MODELES=1 ;;
        --https) NOM_HTTPS="${2:?--https demande le nom du serveur}"; shift ;;
        --certificat) CERTIFICAT="${2:?--certificat CRT CLE}"; CLE_CERTIFICAT="${3:?--certificat CRT CLE}"; shift 2 ;;
        -h|--help) aide ;;
        *) echo "Option inconnue : $1 (voir --help)" >&2; exit 2 ;;
    esac
    shift
done
[ -n "$MODE" ] || { echo "Préciser « prerequis », « serveur », « verifier » ou « mettre-a-jour » (voir --help)." >&2; exit 2; }
[ -n "$CERTIFICAT" ] && [ -z "$NOM_HTTPS" ] && { echo "--certificat va avec --https NOM." >&2; exit 2; }
[ "$VLLM" = 1 ] && [ "$OLLAMA_FORCE" = 1 ] && { echo "--vllm et --ollama s'excluent." >&2; exit 2; }
printf '\n--- %s : installer.sh %s\n' "$(date '+%F %T')" "$MODE" >>"$JOURNAL"

# ---------------------------------------------------------------- mise à jour : le code, puis comme « serveur »
if [ "$MODE" = mettre-a-jour ]; then
    etape "0. Code"
    [ -z "$(git status --porcelain --untracked-files=no)" ] \
        || echec "Fichiers suivis modifiés sur ce serveur (git status) : les mettre de côté (git stash) avant la mise à jour"
    avant="$(git rev-parse --short HEAD)"
    git pull --ff-only >>"$JOURNAL" 2>&1 || echec "git pull a échoué (réseau, ou historique divergent : voir le journal)"
    apres="$(git rev-parse --short HEAD)"
    [ "$avant" = "$apres" ] && ok "Code déjà à jour ($apres)" || ok "Code mis à jour : $avant → $apres"
    # La suite relit le script tel qu'il vient d'être mis à jour.
    options=(serveur)
    for a in "${ARGUMENTS[@]}"; do [ "$a" = mettre-a-jour ] || options+=("$a"); done
    [ -f /etc/systemd/system/tally.service ] && [ "$SYSTEMD" = 0 ] && options+=(--systemd)
    exec "$0" "${options[@]}"
fi

# ---------------------------------------------------------------- 0. prérequis (sudo)
installer_prerequis() {
    [ -r /etc/os-release ] && . /etc/os-release
    case "${ID:-}${ID_LIKE:-}" in
        *debian*|*ubuntu*) ;;
        *) echec "Prérequis automatiques pour Ubuntu/Debian seulement (système : ${PRETTY_NAME:-inconnu}). Installer à la main : git, curl, make, Ollama." ;;
    esac
    existe sudo || [ "$(id -u)" = 0 ] || echec "sudo est nécessaire pour installer les prérequis."
    etape "0. Prérequis du serveur (${PRETTY_NAME:-Linux})"
    $SUDO apt-get update -qq >>"$JOURNAL" 2>&1 || echec "apt-get update a échoué (réseau, proxy ?)"
    DEBIAN_FRONTEND=noninteractive $SUDO apt-get install -y -qq git curl make ca-certificates zstd xz-utils >>"$JOURNAL" 2>&1 \
        || echec "apt-get install a échoué"
    ok "git, curl, make"
    if existe nvidia-smi && nvidia-smi >/dev/null 2>&1; then
        ok "Pilote NVIDIA : $(nvidia-smi --query-gpu=driver_version --format=csv,noheader | head -1), $(nvidia-smi -L | wc -l) carte(s)"
    elif lspci 2>/dev/null | grep -qi nvidia; then
        alerte "Cartes NVIDIA présentes mais pilote absent ou inactif : l'installer (sudo ubuntu-drivers install), redémarrer, puis relancer"
    else
        info "Pas de carte NVIDIA : le modèle tournera avec Ollama (processeur ou puce graphique intégrée)"
    fi
    if existe ollama; then
        ok "Ollama déjà présent ($(ollama --version 2>/dev/null | tail -1))"
    else
        local script; script="$(mktemp)"
        info "Ollama $VERSION_OLLAMA (installeur officiel d'ollama.com, version figée)…"
        curl -fsSL --retry 3 -o "$script" https://ollama.com/install.sh >>"$JOURNAL" 2>&1 \
            && OLLAMA_VERSION="$VERSION_OLLAMA" $SUDO -E sh "$script" >>"$JOURNAL" 2>&1 \
            && ok "Ollama $VERSION_OLLAMA installé (service ollama, 127.0.0.1:11434)" \
            || alerte "Installation d'Ollama échouée : voir $JOURNAL, ou https://ollama.com/download"
        rm -f "$script"
    fi
    etape "Bilan"
    if [ ${#ALERTES[@]} -eq 0 ]; then ok "Prérequis prêts. Ensuite : ./installer.sh serveur --systemd (avec --vllm sur cartes NVIDIA)"
    else for a in "${ALERTES[@]}"; do printf '   - %s\n' "$a"; done; fi
    exit 0
}
[ "$MODE" = prerequis ] && installer_prerequis

# ---------------------------------------------------------------- outils téléchargés (versions figées, vérifiées)
# uv (Astral) et Node.js, dans .outils/ : rien n'est installé ailleurs (ni PATH, ni système).
telecharger_verifie() {  # url de l'archive, url des empreintes, nom attendu dans le fichier d'empreintes, dossier
    local url="$1" sommes="$2" nom="$3" dossier="$4"
    mkdir -p "$dossier"
    ( cd "$dossier" \
      && curl -fsSL --retry 3 -o "$nom" "$url" \
      && curl -fsSL --retry 3 -o sommes.txt "$sommes" \
      && grep -E " \*?$nom\$" sommes.txt | sed 's/\*//' | sha256sum -c - \
      && tar xf "$nom" --strip-components=1 \
      && rm -f "$nom" sommes.txt ) >>"$JOURNAL" 2>&1 || { rm -rf "$dossier"; return 1; }
}

UV=""
trouver_uv() {
    if existe uv; then UV="$(command -v uv)"; return; fi
    UV="$OUTILS/uv/uv"
    [ -x "$UV" ] && return
    [ "$MODE" = verifier ] && { UV=""; return; }
    local arch; case "$(uname -m)" in x86_64) arch=x86_64 ;; aarch64|arm64) arch=aarch64 ;; *) echec "architecture non prise en charge : $(uname -m)" ;; esac
    local base="https://github.com/astral-sh/uv/releases/download/$VERSION_UV/uv-$arch-unknown-linux-gnu.tar.gz"
    info "uv $VERSION_UV (gestionnaire Python d'Astral) dans .outils/…"
    telecharger_verifie "$base" "$base.sha256" "uv-$arch-unknown-linux-gnu.tar.gz" "$OUTILS/uv" \
        || echec "Téléchargement de uv impossible (réseau, proxy ?)"
}

NODE_BIN=""
trouver_node() {
    if existe node && [ "$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)" -ge 20 ]; then
        NODE_BIN="$(dirname "$(command -v node)")"; return
    fi
    NODE_BIN="$OUTILS/node/bin"
    [ -x "$NODE_BIN/node" ] && return
    [ "$MODE" = verifier ] && { NODE_BIN=""; return; }
    local arch; case "$(uname -m)" in x86_64) arch=x64 ;; aarch64|arm64) arch=arm64 ;; *) echec "architecture non prise en charge : $(uname -m)" ;; esac
    local nom="node-v$VERSION_NODE-linux-$arch.tar.xz" base="https://nodejs.org/dist/v$VERSION_NODE"
    info "Node.js $VERSION_NODE (nodejs.org) dans .outils/…"
    telecharger_verifie "$base/$nom" "$base/SHASUMS256.txt" "$nom" "$OUTILS/node" \
        || echec "Téléchargement de Node.js impossible (réseau, proxy ?)"
}

# ---------------------------------------------------------------- 1. Python et interface
installer_python() {
    trouver_uv
    if [ "$MODE" = verifier ]; then
        [ -x .venv/bin/tally ] && ok "Environnement Python : .venv" || alerte "Environnement Python absent : ./installer.sh serveur"
        return
    fi
    # Versions et empreintes de uv.lock (un paquet altéré est refusé), sans les outils de développement.
    "$UV" sync --frozen --no-dev --python "$VERSION_PY" >>"$JOURNAL" 2>&1 \
        || echec "uv sync a échoué (réseau, proxy ? UV_INDEX_URL pour un miroir interne)"
    ok "Environnement Python $VERSION_PY : .venv (dépendances de uv.lock, empreintes vérifiées)"
}

installer_interface() {
    trouver_node
    if [ "$MODE" = verifier ]; then
        [ -n "$NODE_BIN" ] && ok "Node.js $("$NODE_BIN/node" -v)" || alerte "Node.js absent : ./installer.sh serveur"
        [ -d web/node_modules ] && ok "Dépendances de l'interface présentes" || alerte "Dépendances de l'interface absentes : ./installer.sh serveur"
        return
    fi
    (cd web && PATH="$NODE_BIN:$PATH" npm ci --no-audit --no-fund >>"$JOURNAL" 2>&1) \
        || echec "npm ci a échoué (réseau, proxy ? npm config set registry pour un miroir interne)"
    ok "Interface : Node.js $("$NODE_BIN/node" -v), dépendances de package-lock.json (compilée au démarrage)"
}

# ---------------------------------------------------------------- 2. Cartes graphiques
CARTES=0 MEMOIRE_MIN=0 CAPACITE_MIN=""
detecter_cartes() {
    if ! existe nvidia-smi || ! nvidia-smi >/dev/null 2>&1; then
        info "Aucune carte NVIDIA utilisable : le modèle tournera avec Ollama"; return
    fi
    local lignes; lignes="$(nvidia-smi --query-gpu=name,memory.total,compute_cap --format=csv,noheader,nounits)"
    CARTES="$(wc -l <<<"$lignes")"
    MEMOIRE_MIN="$(cut -d, -f2 <<<"$lignes" | tr -d ' ' | sort -n | head -1)"
    CAPACITE_MIN="$(cut -d, -f3 <<<"$lignes" | tr -d ' ' | sort -V | head -1)"
    while IFS=, read -r nom memoire capacite; do
        ok "Carte NVIDIA : ${nom# } ($((memoire / 1024)) Go, capacité ${capacite# })"
    done <<<"$lignes"
}

# vLLM 0.35 et la quantification AWQ demandent la capacité 7.5 (Turing) ou plus.
vllm_possible() { [ "$CARTES" -gt 0 ] && [ "$(printf '%s\n7.5\n' "$CAPACITE_MIN" | sort -V | head -1)" = 7.5 ]; }

choisir_fournisseur() {
    if [ "$OLLAMA_FORCE" = 1 ]; then FOURNISSEUR=ollama
    elif [ "$VLLM" = 1 ]; then
        vllm_possible || echec "--vllm : il faut des cartes NVIDIA de capacité 7.5 ou plus (ici : ${CAPACITE_MIN:-aucune}). Garder Ollama : ./installer.sh serveur --ollama"
        FOURNISSEUR=vllm
    elif [ -f .env ] && [ -n "$(reglage TALLY_LLM_PROVIDER)" ]; then FOURNISSEUR="$(reglage TALLY_LLM_PROVIDER)"
    else FOURNISSEUR=ollama; fi
    if [ "$FOURNISSEUR" = ollama ] && [ "$OLLAMA_FORCE" = 0 ] && vllm_possible; then
        alerte "Cartes compatibles vLLM : ./installer.sh serveur --vllm --systemd pour servir plusieurs utilisateurs à la fois (docs/deploiement.md § 9)"
    fi
    # Le modèle déjà choisi dans le .env reste, s'il est pour le même fournisseur.
    [ -z "$MODELE" ] && [ "$(reglage TALLY_LLM_PROVIDER)" = "$FOURNISSEUR" ] && MODELE="$(reglage TALLY_LLM_MODEL)"
    if [ -z "$MODELE" ]; then
        if [ "$FOURNISSEUR" = vllm ]; then
            # Version complète sur 40 Go et plus, AWQ (4 bits) en dessous ; le 14b est celui que mesure l'évaluation.
            if [ "$MEMOIRE_MIN" -ge 40000 ]; then MODELE="Qwen/Qwen2.5-Coder-14B-Instruct"
            else MODELE="Qwen/Qwen2.5-Coder-14B-Instruct-AWQ"; fi
            [ "$MEMOIRE_MIN" -lt 15000 ] && alerte "Cartes de moins de 16 Go : le 14B AWQ y tient juste ; en cas d'erreur de mémoire, baisser VLLM_CONTEXTE dans /etc/tally/vllm.env"
        else
            MODELE="qwen2.5-coder:14b"
        fi
    fi
    ok "Modèle : $MODELE, servi par $FOURNISSEUR"
}

# ---------------------------------------------------------------- 3. .env
preparer_env() {
    if [ -f .env ]; then
        ok ".env présent (non modifié)"
    elif [ "$MODE" = verifier ]; then
        alerte ".env absent : ./installer.sh serveur le crée depuis .env.example"; return
    else
        cp .env.example .env
        sed -i -E 's/^# TALLY_MODE=production/TALLY_MODE=production/' .env
        sed -i -E "s|^TALLY_LLM_PROVIDER=.*|TALLY_LLM_PROVIDER=$FOURNISSEUR|; s|^TALLY_LLM_MODEL=.*|TALLY_LLM_MODEL=$MODELE|" .env
        if [ "$FOURNISSEUR" = vllm ]; then
            sed -i -E "s|^# TALLY_VLLM_BASE_URL=.*|TALLY_VLLM_BASE_URL=http://127.0.0.1:$PORT_VLLM/v1|; s|^# TALLY_VLLM_API_KEY=.*|TALLY_VLLM_API_KEY=$(cle_vllm)|; s|^TALLY_GPU_SLOTS=.*|TALLY_GPU_SLOTS=0|" .env
        elif [ "$CARTES" -gt 0 ]; then
            sed -i -E 's|^TALLY_GPU_SLOTS=.*|TALLY_GPU_SLOTS=2|' .env   # OLLAMA_NUM_PARALLEL de deploy/ollama-tally.conf
        fi
        ok ".env créé (mode production, modèle $MODELE par $FOURNISSEUR)"
        alerte "À remplir dans .env avant le premier démarrage : la première base à interroger (TALLY_DB_DIALECT, TALLY_READER_DATABASE_URL, TALLY_DATA_SCHEMA ; Oracle : docs/oracle.md) ; les suivantes s'ajoutent dans l'écran « Bases de données »"
    fi
    chmod 600 .env 2>/dev/null || true
    [ "$(reglage TALLY_MODE)" = production ] && ok "Mode production (interface compilée)" \
        || alerte "TALLY_MODE=production absent du .env : interface en mode développement, plus lente"
    [ "$(reglage TALLY_COOKIE_SECURE)" = true ] && ok "Cookie de session réservé à HTTPS" \
        || [ -n "$NOM_HTTPS" ] || alerte "Mettre TALLY_COOKIE_SECURE=true dès que le serveur est servi en HTTPS (deploy/Caddyfile, docs/deploiement.md § 4)"
}

# Clé de l'API de vLLM : celle du service s'il est installé, sinon une nouvelle.
CLE_VLLM=""
cle_vllm() {
    if [ -z "$CLE_VLLM" ]; then
        CLE_VLLM="$(grep -E '^VLLM_API_KEY=' deploy/vllm/tally-vllm.local.env 2>/dev/null | cut -d= -f2- || true)"
        [ -n "$CLE_VLLM" ] || CLE_VLLM="$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
    fi
    printf '%s' "$CLE_VLLM"
}

# ---------------------------------------------------------------- 4. Modèle
preparer_vllm() {
    local env_local="deploy/vllm/tally-vllm.local.env" unite="deploy/vllm/tally-vllm.local.service"
    if [ "$MODE" != verifier ]; then
        local cle; cle="$(reglage TALLY_VLLM_API_KEY)"; [ -n "$cle" ] || cle="$(cle_vllm)"
        ( umask 077
          sed -e "s|^VLLM_MODELE=.*|VLLM_MODELE=$MODELE|" -e "s|^VLLM_NOM=.*|VLLM_NOM=$MODELE|" \
              -e "s|^VLLM_PORT=.*|VLLM_PORT=$PORT_VLLM|" -e "s|^VLLM_API_KEY=.*|VLLM_API_KEY=$cle|" \
              -e "s|^VLLM_CARTES=.*|VLLM_CARTES=$CARTES|" deploy/vllm/tally-vllm.env.example >"$env_local" )
        sed -e "s|^User=.*|User=$(id -un)|" -e "s|/opt/tally-vllm|$VLLM_ENV|" deploy/vllm/tally-vllm.service >"$unite"
        ok "Réglages de vLLM pour cette machine : $CARTES carte(s), $MODELE ($env_local, $unite)"
        if [ ! -x "$VLLM_ENV/bin/vllm" ]; then
            info "Environnement de vLLM dans $VLLM_ENV (plusieurs Go, quelques minutes)…"
            $SUDO install -d -o "$(id -un)" "$VLLM_ENV" && "$UV" venv --python "$VERSION_PY" "$VLLM_ENV" >>"$JOURNAL" 2>&1 \
                && "$UV" pip install --python "$VLLM_ENV/bin/python" -r deploy/vllm/requirements.txt >>"$JOURNAL" 2>&1 \
                || echec "Installation de vLLM échouée (voir le journal)"
        fi
        ok "vLLM $("$VLLM_ENV/bin/python" -c 'import vllm; print(vllm.__version__)' 2>/dev/null) dans $VLLM_ENV"
        $SUDO install -d -o "$(id -un)" -m 700 /var/lib/tally-vllm \
            && $SUDO install -D -m 600 -o "$(id -un)" "$env_local" /etc/tally/vllm.env \
            && $SUDO install -m 644 "$unite" /etc/systemd/system/tally-vllm.service \
            && $SUDO systemctl daemon-reload && $SUDO systemctl enable tally-vllm >>"$JOURNAL" 2>&1 \
            && $SUDO systemctl restart tally-vllm \
            || echec "Installation du service tally-vllm échouée"
        ok "Service tally-vllm installé et démarré"
        if [ -n "$(reglage TALLY_VLLM_API_KEY)" ] && [ "$(reglage TALLY_VLLM_API_KEY)" != "$cle" ]; then
            alerte "TALLY_VLLM_API_KEY du .env diffère de la clé de vLLM : mettre celle de /etc/tally/vllm.env"
        fi
    fi
    # Attente : le premier lancement télécharge le modèle puis le charge sur les cartes.
    local cle_env; cle_env="$(reglage TALLY_VLLM_API_KEY)"
    local essais=1; [ "$MODE" = verifier ] || { essais=120; info "Attente de vLLM (premier lancement : téléchargement du modèle, jusqu'à 20 min ; journalctl -u tally-vllm -f)…"; }
    for _ in $(seq "$essais"); do
        curl -sf -H "Authorization: Bearer $cle_env" "http://127.0.0.1:$PORT_VLLM/v1/models" >/dev/null 2>&1 && break
        [ "$essais" = 1 ] || sleep 10
    done
    if curl -sf -H "Authorization: Bearer $cle_env" "http://127.0.0.1:$PORT_VLLM/v1/models" 2>/dev/null | grep -qF "\"$MODELE\""; then
        ok "vLLM répond et sert $MODELE"
    else
        alerte "vLLM ne répond pas (encore) avec $MODELE : journalctl -u tally-vllm -f, puis ./installer.sh verifier"
    fi
}

preparer_ollama() {
    local url; url="$(reglage TALLY_OLLAMA_BASE_URL)"; url="${url:-http://127.0.0.1:11434}"
    if [ "$CARTES" -gt 0 ] && [ ! -f /etc/systemd/system/ollama.service.d/tally.conf ]; then
        if [ "$MODE" = verifier ]; then
            alerte "Réglages Ollama pour cartes NVIDIA non installés : ./installer.sh serveur"
        elif $SUDO install -D -m 644 deploy/ollama-tally.conf /etc/systemd/system/ollama.service.d/tally.conf \
             && $SUDO systemctl daemon-reload && $SUDO systemctl restart ollama; then
            ok "Réglages Ollama pour cartes NVIDIA installés (deploy/ollama-tally.conf)"; sleep 3
        else
            alerte "Réglages Ollama non installés : sudo install -D -m 644 deploy/ollama-tally.conf /etc/systemd/system/ollama.service.d/tally.conf"
        fi
    fi
    if ! curl -sf --max-time 5 "$url/api/tags" >/dev/null 2>&1; then
        existe ollama && alerte "Ollama installé mais arrêté : sudo systemctl start ollama" \
                      || alerte "Ollama absent : ./installer.sh prerequis"
        return
    fi
    ok "Ollama répond ($url)"
    if curl -sf "$url/api/tags" | grep -qF "\"$MODELE\""; then
        ok "Modèle $MODELE présent"
    elif [ "$SANS_MODELES" = 1 ] || [ "$MODE" = verifier ]; then
        alerte "Modèle $MODELE absent : ollama pull $MODELE"
    else
        info "Téléchargement de $MODELE (plusieurs Go)…"
        OLLAMA_HOST="$url" ollama pull "$MODELE" >>"$JOURNAL" 2>&1 && ok "Modèle $MODELE téléchargé" \
            || alerte "Échec de « ollama pull $MODELE » (voir le journal)"
    fi
}

# ---------------------------------------------------------------- 5. Service de Tally
preparer_service() {
    local unite="deploy/tally.local.service" sauvegarde="deploy/tally-sauvegarde.local.service"
    sed -e "s|^User=.*|User=$(id -un)|" -e "s|/srv/tally|$RACINE|g" deploy/tally.service >"$unite"
    sed -e "s|^User=.*|User=$(id -un)|" -e "s|/srv/tally|$RACINE|g" deploy/tally-sauvegarde.service >"$sauvegarde"
    if [ "$MODE" = verifier ]; then
        systemctl is-active --quiet tally 2>/dev/null && ok "Service tally actif" || alerte "Service tally inactif : ./installer.sh serveur --systemd"
        systemctl is-active --quiet tally-sauvegarde.timer 2>/dev/null && ok "Sauvegarde chaque nuit (systemctl list-timers tally-sauvegarde)" \
            || alerte "Pas de sauvegarde automatique : ./installer.sh serveur --systemd"
        return
    fi
    ok "Service adapté à cette machine : $unite"
    if [ "$SYSTEMD" = 1 ]; then
        $SUDO install -m 644 "$unite" /etc/systemd/system/tally.service \
            && $SUDO systemctl daemon-reload && $SUDO systemctl enable tally >>"$JOURNAL" 2>&1 \
            && { $SUDO systemctl stop tally >>"$JOURNAL" 2>&1 || true; } \
            && $SUDO systemctl start tally \
            || echec "Démarrage du service tally échoué (./tally.sh journaux)"
        ok "Service tally installé et démarré"
        $SUDO install -m 644 "$sauvegarde" /etc/systemd/system/tally-sauvegarde.service \
            && $SUDO install -m 644 deploy/tally-sauvegarde.timer /etc/systemd/system/tally-sauvegarde.timer \
            && $SUDO systemctl daemon-reload && $SUDO systemctl enable --now tally-sauvegarde.timer >>"$JOURNAL" 2>&1 \
            && ok "Sauvegarde chaque nuit vers 2 h, 30 gardées dans instance/backups (à recopier ailleurs : docs/deploiement.md § 6)" \
            || alerte "Sauvegarde automatique non installée (voir $JOURNAL)"
    elif ! systemctl is-active --quiet tally 2>/dev/null; then
        alerte "Tally pas encore en service : relancer avec --systemd (sudo), ou ./tally.sh demarrer"
    fi
}

# ---------------------------------------------------------------- 6. HTTPS (Caddy)
preparer_https() {
    if [ "$MODE" = verifier ] || [ -z "$NOM_HTTPS" ]; then
        if systemctl is-active --quiet caddy 2>/dev/null && grep -q 'reverse_proxy @api 127.0.0.1:8000' /etc/caddy/Caddyfile 2>/dev/null; then
            ok "Caddy actif devant Tally : https://$(awk '/^[^#[:space:]].*\{$/ {print $1; exit}' /etc/caddy/Caddyfile)"
        else
            alerte "Pas de HTTPS : Tally n'est joignable que depuis ce serveur. ./installer.sh serveur --https NOM (docs/deploiement.md § 4)"
        fi
        return
    fi
    case "$NOM_HTTPS" in *[!A-Za-z0-9.-]*|"") echec "--https : nom de serveur invalide ($NOM_HTTPS)" ;; esac
    if [ -n "$CERTIFICAT" ]; then
        [ -r "$CERTIFICAT" ] || echec "--certificat : certificat illisible ($CERTIFICAT)"
        $SUDO test -r "$CLE_CERTIFICAT" || echec "--certificat : clé introuvable ($CLE_CERTIFICAT)"
    fi
    if ! existe caddy; then
        info "Installation de Caddy (paquet du système)…"
        DEBIAN_FRONTEND=noninteractive $SUDO apt-get install -y -qq caddy >>"$JOURNAL" 2>&1 \
            || echec "Installation de Caddy échouée (apt-get install caddy ; sinon https://caddyserver.com/docs/install)"
    fi
    ok "Caddy $(caddy version 2>/dev/null | awk '{print $1}')"
    local fichier="deploy/Caddyfile.local"
    sed "s|^tally.example.org {|$NOM_HTTPS {|" deploy/Caddyfile >"$fichier"
    if [ -n "$CERTIFICAT" ]; then
        sed -i "s|^$NOM_HTTPS {|$NOM_HTTPS {\n\ttls $CERTIFICAT $CLE_CERTIFICAT|" "$fichier"
        $SUDO chgrp caddy "$CLE_CERTIFICAT" 2>/dev/null && $SUDO chmod 640 "$CLE_CERTIFICAT" 2>/dev/null || true
    fi
    caddy validate --adapter caddyfile --config "$fichier" >>"$JOURNAL" 2>&1 || echec "Caddyfile refusé par caddy validate (voir $JOURNAL)"
    if [ -f /etc/caddy/Caddyfile ] && ! cmp -s "$fichier" /etc/caddy/Caddyfile && ! grep -q 'reverse_proxy @api 127.0.0.1:8000' /etc/caddy/Caddyfile; then
        $SUDO cp /etc/caddy/Caddyfile "/etc/caddy/Caddyfile.avant-tally" && info "Ancien Caddyfile gardé : /etc/caddy/Caddyfile.avant-tally"
    fi
    $SUDO install -m 644 "$fichier" /etc/caddy/Caddyfile \
        && $SUDO systemctl enable caddy >>"$JOURNAL" 2>&1 \
        && { $SUDO systemctl reload caddy >>"$JOURNAL" 2>&1 || $SUDO systemctl restart caddy >>"$JOURNAL" 2>&1; } \
        || echec "Caddy n'a pas pris la configuration (journalctl -u caddy)"
    ok "Caddy sert https://$NOM_HTTPS$([ -n "$CERTIFICAT" ] && echo " avec le certificat de l'établissement")"
    if [ "$(reglage TALLY_COOKIE_SECURE)" != true ]; then
        # Seule ligne du .env que le script change : le cookie de session ne part plus qu'en HTTPS.
        if grep -qE '^TALLY_COOKIE_SECURE=' .env; then sed -i -E 's/^TALLY_COOKIE_SECURE=.*/TALLY_COOKIE_SECURE=true/' .env
        else echo "TALLY_COOKIE_SECURE=true" >>.env; fi
        ok "TALLY_COOKIE_SECURE=true dans .env : se connecter par https://$NOM_HTTPS (plus par http://127.0.0.1:3000)"
        if systemctl is-active --quiet tally 2>/dev/null; then
            $SUDO systemctl restart tally >>"$JOURNAL" 2>&1 || alerte "Redémarrer Tally : sudo systemctl restart tally"
        else alerte "Redémarrer Tally pour le cookie HTTPS : ./tally.sh redemarrer"; fi
    fi
    if [ "$(curl -s -o /dev/null --max-time 20 -w '%{http_code}' "https://$NOM_HTTPS/" 2>>"$JOURNAL")" = 200 ]; then ok "https://$NOM_HTTPS répond"
    else alerte "https://$NOM_HTTPS ne répond pas encore : DNS vers ce serveur, ports 80 et 443 ouverts, certificat (journalctl -u caddy)"; fi
}

controler() {
    [ -x .venv/bin/tally ] || return 0
    if TALLY_ENV_FILE="$RACINE/.env" .venv/bin/tally llm-check >>"$JOURNAL" 2>&1; then
        ok "Appel d'essai du modèle réussi (tally llm-check)"
    else
        alerte "L'appel d'essai du modèle échoue : .venv/bin/tally llm-check (détail dans le journal)"
    fi
}

# ---------------------------------------------------------------- déroulé
etape "1. Environnement Python et interface web"
installer_python
installer_interface

etape "2. Cartes graphiques"
detecter_cartes
FOURNISSEUR=ollama
choisir_fournisseur

etape "3. Configuration (.env)"
[ "$FOURNISSEUR" = vllm ] && trouver_uv
preparer_env

etape "4. Modèle ($FOURNISSEUR)"
case "$FOURNISSEUR" in
    vllm) preparer_vllm ;;
    ollama) preparer_ollama ;;
    *) info "Fournisseur $FOURNISSEUR : rien à installer sur ce serveur" ;;
esac
controler

etape "5. Service"
preparer_service

etape "6. HTTPS"
preparer_https

etape "Bilan"
if [ ${#ALERTES[@]} -eq 0 ]; then ok "Tout est prêt."
else
    printf '  %s%d point(s) à traiter :%s\n' "$O" "${#ALERTES[@]}" "$N"
    for a in "${ALERTES[@]}"; do printf '   - %s\n' "$a"; done
fi
echo
echo "  Interface : ${NOM_HTTPS:+https://$NOM_HTTPS, }http://127.0.0.1:3000 sur ce serveur ; premier compte : admin / admin, à changer"
echo "  Mise à jour : ./installer.sh mettre-a-jour"
echo "  Contrôle à tout moment : ./installer.sh verifier"
