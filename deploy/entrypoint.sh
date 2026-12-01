#!/bin/sh
# Boucle de la veille autohébergée :
#   1. télécharge la dernière version du dépôt dans /repo/src ;
#   2. lance scripts/veille.py, qui écrit index.html et data/veille.json dans $VEILLE_OUT_DIR ;
#   3. attend le prochain créneau (:00 / :30 avec l'intervalle par défaut) et recommence.
set -u

INTERVAL_MIN="${VEILLE_INTERVAL_MINUTES:-30}"
AUTO_UPDATE="${VEILLE_AUTO_UPDATE:-1}"
OUT="${VEILLE_OUT_DIR:-/srv/veille}"
SRC=/repo/src
PERIOD=$((INTERVAL_MIN * 60))

log() { echo "[veille $(date '+%Y-%m-%d %H:%M:%S')] $*"; }

sync_repo() {
    [ "$AUTO_UPDATE" = "1" ] || [ ! -d "$SRC" ] || return 0
    python3 /usr/local/bin/veille-sync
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
