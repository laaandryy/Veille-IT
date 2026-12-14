#!/bin/sh
# Installation locale de la veille IT, sans Docker (Debian / Ubuntu, conteneur LXC Proxmox…).
#
# Installe :
#   - le dépôt dans /opt/veille-it (mis à jour avant chaque collecte) ;
#   - un minuteur systemd qui lance une collecte toutes les 30 minutes (:07 et :37) ;
#   - nginx, qui sert le site sur le port 8080 (désactivable avec --sans-web) ;
#   - en option, un tunnel Cloudflare (cloudflared) qui publie le site sans ouvrir aucun
#     port sur la box : connexion sortante uniquement, IP publique jamais exposée.
#
# Usage (en root) :
#   sh install-local.sh                       # installation ou mise à jour
#   sh install-local.sh --tunnel=<jeton>      # + tunnel Cloudflare (jeton du tableau de bord)
#   sh install-local.sh --sans-tunnel         # retire le tunnel Cloudflare
#   sh install-local.sh --sans-web            # sans nginx (tu sers /var/www/veille-it toi-même)
#   sh install-local.sh --desinstaller        # retire services, minuteur, tunnel et site nginx
#
# Variables facultatives : VEILLE_PORT (8080), VEILLE_INTERVAL_MINUTES (30),
# VEILLE_REPO_URL, VEILLE_BRANCH (main), CLOUDFLARE_TUNNEL_TOKEN (équivaut à --tunnel=).
set -eu

REPO_URL="${VEILLE_REPO_URL:-https://github.com/laaandryy/Veille-IT.git}"
BRANCH="${VEILLE_BRANCH:-main}"
PORT="${VEILLE_PORT:-8080}"
INTERVAL="${VEILLE_INTERVAL_MINUTES:-30}"
APP=/opt/veille-it
OUT=/var/www/veille-it
ENV_FILE=/etc/veille-it.env
USER_NAME=veille
UNIT_DIR=/etc/systemd/system
TUNNEL_ENV=/etc/veille-it-tunnel.env
TUNNEL_TOKEN="${CLOUDFLARE_TUNNEL_TOKEN:-}"
TUNNEL_OFF=0
WEB=1

remove_tunnel() {
    systemctl disable --now veille-it-tunnel.service 2>/dev/null || true
    rm -f "$UNIT_DIR/veille-it-tunnel.service" "$TUNNEL_ENV"
}

for arg in "$@"; do
    case "$arg" in
        --sans-web) WEB=0 ;;
        --tunnel=*) TUNNEL_TOKEN="${arg#--tunnel=}" ;;
        --tunnel) echo "Donne le jeton ainsi : --tunnel=<jeton>" >&2; exit 2 ;;
        --sans-tunnel) TUNNEL_OFF=1 ;;
        --desinstaller)
            systemctl disable --now veille-it.timer 2>/dev/null || true
            remove_tunnel
            rm -f "$UNIT_DIR/veille-it.service" "$UNIT_DIR/veille-it.timer" \
                  /etc/nginx/sites-enabled/veille-it /etc/nginx/sites-available/veille-it
            systemctl daemon-reload
            systemctl reload nginx 2>/dev/null || true
            echo "Désinstallé. Restent : $APP, $OUT, $ENV_FILE et le paquet cloudflared (à supprimer à la main si besoin)."
            exit 0 ;;
        *) echo "Option inconnue : $arg" >&2; exit 2 ;;
    esac
done

[ "$(id -u)" -eq 0 ] || { echo "À lancer en root (sudo sh $0)." >&2; exit 1; }
case "$INTERVAL" in ''|*[!0-9]*) echo "VEILLE_INTERVAL_MINUTES doit être un nombre." >&2; exit 2 ;; esac
[ "$INTERVAL" -ge 5 ] && [ "$INTERVAL" -le 60 ] && [ $((60 % INTERVAL)) -eq 0 ] \
    || { echo "VEILLE_INTERVAL_MINUTES doit diviser 60 (5, 10, 15, 20, 30 ou 60)." >&2; exit 2; }

# Le jeton se copie depuis la commande proposée par Cloudflare : on accepte aussi la
# commande entière (« sudo cloudflared service install eyJ… ») et on n'en garde que le jeton.
TUNNEL_TOKEN=$(printf '%s' "$TUNNEL_TOKEN" | awk '{print $NF}')
case "$TUNNEL_TOKEN" in
    ''|eyJ*) ;;
    *) echo "Jeton de tunnel inattendu (il commence par « eyJ »)." >&2; exit 2 ;;
esac
# Réinstallation sans jeton : un tunnel déjà configuré est conservé.
[ -z "$TUNNEL_TOKEN" ] && [ "$TUNNEL_OFF" = 0 ] && [ -f "$TUNNEL_ENV" ] && TUNNEL_KEEP=1 || TUNNEL_KEEP=0

echo "==> Paquets"
PKGS="python3 git ca-certificates"
[ "$WEB" = 1 ] && PKGS="$PKGS nginx"
[ -n "$TUNNEL_TOKEN" ] && PKGS="$PKGS curl"
if [ "${VEILLE_SKIP_APT:-0}" != 1 ]; then
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends $PKGS >/dev/null
    if [ -n "$TUNNEL_TOKEN" ] && ! command -v cloudflared >/dev/null 2>&1; then
        echo "==> cloudflared (dépôt officiel Cloudflare)"
        mkdir -p --mode=0755 /usr/share/keyrings
        curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg -o /usr/share/keyrings/cloudflare-main.gpg
        echo "deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main" \
            > /etc/apt/sources.list.d/cloudflared.list
        apt-get update -qq
        DEBIAN_FRONTEND=noninteractive apt-get install -y -qq cloudflared >/dev/null
    fi
fi
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
    || { echo "Python 3.10 ou plus récent est nécessaire." >&2; exit 1; }

echo "==> Utilisateur et dossiers"
id "$USER_NAME" >/dev/null 2>&1 || useradd --system --home-dir "$APP" --shell /usr/sbin/nologin "$USER_NAME"
mkdir -p "$OUT/data"

echo "==> Dépôt ($REPO_URL, branche $BRANCH)"
if [ -d "$APP/.git" ]; then
    # Le dépôt appartient à l'utilisateur du service : git refuserait sinon de le modifier en root.
    git -c safe.directory="$APP" -C "$APP" fetch --quiet --depth 1 origin "$BRANCH"
    git -c safe.directory="$APP" -C "$APP" reset --quiet --hard FETCH_HEAD
else
    rm -rf "$APP"
    git clone --quiet --depth 1 --branch "$BRANCH" "$REPO_URL" "$APP"
fi
# Première installation : on reprend le dernier site publié pour que la page ne soit jamais vide.
if [ ! -f "$OUT/data/veille.json" ] && [ -f "$APP/data/veille.json" ]; then
    cp "$APP/data/veille.json" "$OUT/data/veille.json"
    cp "$APP/index.html" "$OUT/index.html"
fi
chown -R "$USER_NAME:$USER_NAME" "$APP" "$OUT"

echo "==> Clés d'API ($ENV_FILE)"
if [ ! -f "$ENV_FILE" ]; then
    cat > "$ENV_FILE" <<'ENVEOF'
# Jeton GitHub (fortement conseillé) : sans lui, l'API GitHub limite à 60 requêtes/heure,
# ce qui ne suffit pas pour une collecte toutes les 30 min. Fine-grained token,
# « Public repositories (read-only) », aucune permission à cocher.
GITHUB_TOKEN=
# Clé NVD (facultative, gratuite) : collecte des CVE en ≈ 30 s au lieu de ≈ 3 min.
NVD_API_KEY=
ENVEOF
    echo "    $ENV_FILE créé : renseigne GITHUB_TOKEN (et NVD_API_KEY) dedans."
fi
chmod 600 "$ENV_FILE"

echo "==> Service et minuteur systemd (collecte toutes les $INTERVAL min)"
# Minutes de déclenchement décalées de 7 min (ex. :07 et :37 pour 30 min).
MINUTES=$(i=7; s=""; while [ $i -lt $((60 + 7)) ]; do s="$s${s:+,}$(printf %02d $((i % 60)))"; i=$((i + INTERVAL)); done; echo "$s")
cat > "$UNIT_DIR/veille-it.service" <<UNITEOF
[Unit]
Description=Veille IT : collecte des données et génération du site
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
User=$USER_NAME
Group=$USER_NAME
EnvironmentFile=-$ENV_FILE
Environment=VEILLE_OUT_DIR=$OUT PYTHONDONTWRITEBYTECODE=1
WorkingDirectory=$APP
# Récupère la dernière version (technologies.csv, sources.json, script) ; si GitHub est
# injoignable, la collecte se fait quand même avec la copie locale.
ExecStartPre=-/usr/bin/git -C $APP fetch --quiet --depth 1 origin $BRANCH
ExecStartPre=-/usr/bin/git -C $APP reset --quiet --hard FETCH_HEAD
ExecStart=/usr/bin/python3 $APP/scripts/veille.py
# Un passage ne doit jamais chevaucher le suivant.
TimeoutStartSec=$((INTERVAL - 1))min
Nice=10
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths=$APP $OUT
UNITEOF

cat > "$UNIT_DIR/veille-it.timer" <<UNITEOF
[Unit]
Description=Veille IT : collecte toutes les $INTERVAL minutes

[Timer]
OnCalendar=*-*-* *:$MINUTES:00
# Rattrape un passage manqué (machine éteinte) et collecte peu après le démarrage.
Persistent=true
OnBootSec=2min
AccuracySec=30s

[Install]
WantedBy=timers.target
UNITEOF

if [ "$WEB" = 1 ]; then
    echo "==> nginx (port $PORT)"
    cat > /etc/nginx/sites-available/veille-it <<NGXEOF
server {
    listen $PORT;
    listen [::]:$PORT;
    server_name _;
    root $OUT;
    index index.html;

    gzip on;
    gzip_types text/html application/json;

    # La page change toutes les $INTERVAL min : le navigateur revalide à chaque visite.
    location / {
        add_header Cache-Control "no-cache";
        try_files \$uri \$uri/ =404;
    }
    location ~ \.tmp\$ { return 404; }
}
NGXEOF
    ln -sf /etc/nginx/sites-available/veille-it /etc/nginx/sites-enabled/veille-it
    nginx -t -q
    systemctl enable --quiet nginx
    systemctl reload nginx 2>/dev/null || systemctl restart nginx
fi

if [ -n "$TUNNEL_TOKEN" ]; then
    echo "==> Tunnel Cloudflare"
    umask 077
    printf 'TUNNEL_TOKEN=%s\n' "$TUNNEL_TOKEN" > "$TUNNEL_ENV"
    umask 022
    chmod 600 "$TUNNEL_ENV"
    cat > "$UNIT_DIR/veille-it-tunnel.service" <<UNITEOF
[Unit]
Description=Veille IT : tunnel Cloudflare (publication sans port ouvert)
Wants=network-online.target
After=network-online.target

[Service]
# Le jeton est lu dans l'environnement : il n'apparaît pas dans la liste des processus.
EnvironmentFile=$TUNNEL_ENV
ExecStart=$(command -v cloudflared || echo /usr/bin/cloudflared) --no-autoupdate tunnel run
Restart=always
RestartSec=10
DynamicUser=yes
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
UNITEOF
elif [ "$TUNNEL_OFF" = 1 ]; then
    echo "==> Retrait du tunnel Cloudflare"
    remove_tunnel
fi

systemctl daemon-reload
systemctl enable --now --quiet veille-it.timer
if [ -n "$TUNNEL_TOKEN" ]; then
    systemctl enable --quiet veille-it-tunnel.service
    systemctl restart veille-it-tunnel.service
elif [ "$TUNNEL_KEEP" = 1 ]; then
    systemctl restart veille-it-tunnel.service
fi
echo "==> Première collecte lancée en arrière-plan"
systemctl start --no-block veille-it.service

cat <<DONE

Installation terminée.
  Prochaines collectes : systemctl list-timers veille-it.timer
  Journal              : journalctl -u veille-it -f
  Collecte immédiate   : systemctl start veille-it
  Clés d'API           : $ENV_FILE (puis systemctl start veille-it)
DONE
[ "$WEB" = 1 ] && echo "  Site (réseau local)  : http://$(hostname -I 2>/dev/null | awk '{print $1}'):$PORT"
if [ -n "$TUNNEL_TOKEN" ] || [ "$TUNNEL_KEEP" = 1 ]; then
    echo "  Tunnel Cloudflare    : journalctl -u veille-it-tunnel -f"
    echo "    Dans le tableau de bord, le « Public hostname » doit pointer vers http://localhost:$PORT"
fi
exit 0
