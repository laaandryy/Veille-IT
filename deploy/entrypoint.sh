#!/bin/sh
# Boucle de la veille autohébergée :
#   1. clone (au premier lancement) puis met à jour le dépôt dans /repo ;
#   2. lance scripts/veille.py, qui écrit index.html et data/veille.json dans $VEILLE_OUT_DIR ;
#   3. attend le prochain créneau (:00 / :30 avec l'intervalle par défaut) et recommence.
set -u

REPO_URL="${VEILLE_REPO_URL:-https://github.com/laaandryy/Veille-IT.git}"
BRANCH="${VEILLE_BRANCH:-main}"
INTERVAL_MIN="${VEILLE_INTERVAL_MINUTES:-30}"
GIT_PULL="${VEILLE_GIT_PULL:-1}"
OUT="${VEILLE_OUT_DIR:-/srv/veille}"
SRC=/repo
PERIOD=$((INTERVAL_MIN * 60))

log() { echo "[veille $(date '+%Y-%m-%d %H:%M:%S')] $*"; }

sync_repo() {
    if [ ! -d "$SRC/.git" ]; then
        log "Clonage de $REPO_URL ($BRANCH)"
        git clone --quiet --depth 1 --branch "$BRANCH" "$REPO_URL" "$SRC"
    elif [ "$GIT_PULL" = "1" ]; then
        git -C "$SRC" fetch --quiet --depth 1 origin "$BRANCH" \
            && git -C "$SRC" reset --quiet --hard FETCH_HEAD \
            && log "Dépôt à jour ($(git -C "$SRC" log -1 --format=%h))"
    fi
}

# Premier démarrage : on reprend le dernier site publié et son historique
# (« déjà vu », CVE de repli) pour que la page ne soit jamais vide.
seed_output() {
    mkdir -p "$OUT/data"
    if [ ! -f "$OUT/data/veille.json" ] && [ -f "$SRC/data/veille.json" ]; then
        log "Initialisation du site depuis la dernière version du dépôt"
        cp "$SRC/data/veille.json" "$OUT/data/veille.json"
        [ -f "$SRC/index.html" ] && cp "$SRC/index.html" "$OUT/index.html"
    fi
}

log "Démarrage : passage toutes les $INTERVAL_MIN min, sortie dans $OUT"
while true; do
    sync_repo || log "Dépôt injoignable : on garde la copie locale."
    if [ -f "$SRC/scripts/veille.py" ]; then
        seed_output
        start=$(date +%s)
        # Un passage ne doit jamais chevaucher le suivant.
        timeout $((PERIOD - 60)) python3 "$SRC/scripts/veille.py"
        rc=$?
        log "Passage terminé (code $rc) en $(( $(date +%s) - start )) s"
    else
        log "scripts/veille.py introuvable dans $SRC"
    fi
    now=$(date +%s)
    wait=$((PERIOD - now % PERIOD))
    [ "$wait" -lt 60 ] && wait=$((wait + PERIOD))
    log "Prochain passage dans $((wait / 60)) min"
    sleep "$wait"
done
