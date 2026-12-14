# Veille IT autohébergée (actualisation toutes les 30 min)

GitHub Actions ne convient pas à une actualisation toutes les 30 minutes : les tâches planifiées y
sont souvent retardées, et chaque passage ajouterait un commit sur `main` (48 par jour). Ici, deux
conteneurs tournent sur ta machine :

| Conteneur           | Rôle                                                                                                   |
|---------------------|--------------------------------------------------------------------------------------------------------|
| `veille-generateur` | Télécharge la dernière version du dépôt, lance `scripts/veille.py`, recommence à :00 et :30.           |
| `veille-web`        | nginx, sert `index.html` et `data/veille.json` sur le port 8080.                                       |
| `veille-caddy`      | (profil `https`) HTTPS automatique pour `it.ldoriot.fr`, ports 80/443.                                 |
| `veille-tunnel`     | (profil `tunnel`) tunnel Cloudflare : publication sans aucun port ouvert sur la box.                   |

Cible : un conteneur LXC Debian sur Proxmox, servi en HTTPS sur `it.ldoriot.fr`.

Les données (site généré, historique « déjà vu ») vivent dans le volume Docker `site` : rien n'est
commité. Une modification de `technologies.csv` ou `sources.json` poussée sur GitHub est prise en
compte au passage suivant, sans reconstruire l'image.

## 1. Créer le conteneur LXC sur Proxmox

Dans le shell du nœud Proxmox (*Datacenter → nœud → Shell*), en root. Adapte l'ID (`120`), le
stockage (`local-lvm`) et l'adresse IP : une **IP fixe** est nécessaire pour la redirection de ports.

```bash
pveam update
TPL=$(pveam available --section system | awk '/debian-13-standard/ {print $2}' | sort -V | tail -1)
pveam download local "$TPL"

pct create 120 "local:vztmpl/$TPL" \
  --hostname veille --unprivileged 1 --features nesting=1,keyctl=1 \
  --cores 1 --memory 1024 --swap 512 --rootfs local-lvm:8 \
  --net0 name=eth0,bridge=vmbr0,ip=192.168.1.50/24,gw=192.168.1.1 \
  --nameserver 1.1.1.1 --onboot 1 --start 1
pct enter 120
```

`nesting=1,keyctl=1` permet à Docker de tourner dans un LXC non privilégié. Une VM Debian fait
aussi l'affaire si tu préfères (mêmes étapes à partir de la section 2).

## 2. Installer Docker et la veille (dans le conteneur)

```bash
apt update && apt install -y curl git ca-certificates
curl -fsSL https://get.docker.com | sh

git clone https://github.com/laaandryy/Veille-IT.git /opt/veille
cd /opt/veille/deploy
cp .env.example .env
nano .env                      # renseigner GITHUB_TOKEN (et si possible NVD_API_KEY)
docker compose up -d --build
docker compose logs -f veille  # suivre le premier passage (2 à 5 min), Ctrl+C pour quitter
```

Vérifie le site depuis ton réseau local : `http://192.168.1.50:8080`. Au tout premier démarrage,
la dernière version publiée par GitHub Actions est servie le temps que le premier passage se termine.

### Jeton GitHub (indispensable à 30 min)

Sans jeton, l'API GitHub limite à 60 requêtes par heure, et un passage en consomme une
quarantaine (releases + infos de chaque dépôt suivi). Crée un jeton sur
<https://github.com/settings/personal-access-tokens/new> : type *Fine-grained*, accès
« Public repositories (read-only) », aucune permission à cocher. Colle-le dans `GITHUB_TOKEN`.

### Clé NVD (conseillée)

Gratuite sur <https://nvd.nist.gov/developers/request-an-api-key>. Sans clé, la collecte des CVE
prend ≈ 3 min par passage (limite de débit de la NVD) ; avec, ≈ 30 s.

## 2 bis. Variante sans Docker (script d'installation locale)

Si tu préfères ne pas installer Docker, `install-local.sh` installe tout directement dans le
conteneur LXC (Debian 12/13 ou Ubuntu) : le dépôt dans `/opt/veille-it`, un **minuteur systemd qui
lance une collecte toutes les 30 minutes** (à :07 et :37, rattrapage au démarrage si la machine
était éteinte) et nginx sur le port 8080.

```bash
apt update && apt install -y curl
curl -fsSL https://raw.githubusercontent.com/laaandryy/Veille-IT/main/deploy/install-local.sh -o install-local.sh
sh install-local.sh
nano /etc/veille-it.env          # renseigner GITHUB_TOKEN (et si possible NVD_API_KEY)
systemctl start veille-it        # collecte immédiate avec les clés
```

| Action                       | Commande                                          |
|------------------------------|---------------------------------------------------|
| Prochaines collectes         | `systemctl list-timers veille-it.timer`           |
| Journal                      | `journalctl -u veille-it -f`                      |
| Collecte immédiate           | `systemctl start veille-it`                       |
| Changer l'intervalle         | `VEILLE_INTERVAL_MINUTES=15 sh install-local.sh`  |
| Mettre à jour l'installation | `sh install-local.sh` (relançable sans risque)    |
| Ajouter le tunnel Cloudflare | `sh install-local.sh --tunnel="eyJ…"` (section 3 bis) |
| Désinstaller                 | `sh install-local.sh --desinstaller`              |

Le site généré est dans `/var/www/veille-it`. Pour le domaine, la section 3 s'applique telle quelle
en pointant le reverse proxy vers le port 8080 (Caddy installé à part, ou `--sans-web` si tu sers
déjà ce dossier avec ton propre serveur web).

## 3. Basculer it.ldoriot.fr sur le serveur (HTTPS)

Deux façons : ouvrir les ports 80/443 de la box (ci-dessous), ou **sans rien ouvrir** avec un
tunnel Cloudflare (section 3 bis, conseillé avec une Livebox).

Le domaine pointe aujourd'hui sur GitHub Pages ; le service `caddy` (profil `https`) obtient et
renouvelle seul le certificat Let's Encrypt. L'ordre compte : la bascule DNS avant Caddy, sinon le
certificat ne peut pas être délivré.

1. **Ports** : sur pfSense (*Firewall → NAT → Port Forward*) ou sur la box, redirige les ports
   **TCP 80 et 443** (et UDP 443 pour HTTP/3, facultatif) de l'IP publique vers `192.168.1.50`.
   Si un autre reverse proxy occupe déjà 80/443 (Nginx Proxy Manager, Traefik…), saute les
   étapes 1 et 3 et ajoute plutôt un hôte `it.ldoriot.fr → http://192.168.1.50:8080` dans ce proxy.
2. **DNS** : chez ton registraire, remplace l'enregistrement actuel de `it` (CNAME vers `laaandryy.github.io` ou A vers les IP
   `185.199.x.x` de GitHub) par
   un enregistrement **A** `it → <ton IP publique>` (TTL court, 300 s). Vérifie avec
   `dig +short it.ldoriot.fr` qu'il renvoie bien ton IP (quelques minutes).
   IP publique qui change ? Mets en place un DNS dynamique chez le registraire (ou le client DDNS
   de pfSense, *Services → Dynamic DNS*).
3. **HTTPS** : dans le conteneur,

   ```bash
   cd /opt/veille/deploy
   docker compose --profile https up -d
   docker compose logs -f caddy   # attendre « certificate obtained successfully »
   ```

4. **Vérifier** : `https://it.ldoriot.fr` affiche « Mis à jour le … » avec une heure de moins de
   30 min.
5. **GitHub Pages** : dans *Settings → Pages* du dépôt, vide le champ *Custom domain* (et
   supprime le fichier `CNAME` du dépôt) pour que GitHub cesse de réclamer le domaine. Le site
   reste disponible en secours sur `https://laaandryy.github.io/Veille-IT/`.

## 3 bis. Publier via un tunnel Cloudflare (aucun port ouvert sur la Livebox)

Alternative à la section 3 : `cloudflared` ouvre une connexion **sortante** vers Cloudflare, qui
sert `it.ldoriot.fr` en HTTPS. Aucun port n'est redirigé sur la box et ton IP publique n'apparaît
nulle part. Sans règle Cloudflare Access, le site reste public, sans authentification.

1. **Domaine sur Cloudflare** (une fois) : crée un compte sur <https://dash.cloudflare.com>,
   *Add a domain* → `ldoriot.fr` → offre *Free*. Cloudflare importe les enregistrements existants :
   vérifie-les (surtout les **MX** si tu reçois des e-mails sur ce domaine), puis remplace chez ton
   registraire les serveurs de noms par les deux que Cloudflare indique. Compte quelques heures.
2. **Créer le tunnel** : *Zero Trust → Networks → Tunnels → Create a tunnel* → type
   *Cloudflared* → nom `veille`. À l'étape d'installation, copie la commande affichée
   (`sudo cloudflared service install eyJ…`) : seul le jeton `eyJ…` sert.
3. **Public hostname** (onglet suivant du même assistant) : sous-domaine `it`, domaine
   `ldoriot.fr`, service **HTTP** et URL :
   - installation sans Docker (`install-local.sh`) : `localhost:8080` ;
   - installation Docker : `web:80`.

   L'enregistrement DNS `it` est créé automatiquement. S'il en existait déjà un (CNAME vers
   GitHub Pages), supprime-le d'abord dans *DNS → Records*.
4. **Lancer le tunnel** sur le serveur :

   ```bash
   # sans Docker : guillemets obligatoires si tu colles la commande entière
   sh install-local.sh --tunnel="eyJ…"
   journalctl -u veille-it-tunnel -f          # attendre « Registered tunnel connection »

   # avec Docker : CLOUDFLARE_TUNNEL_TOKEN=eyJ… dans .env, puis
   docker compose --profile tunnel up -d
   docker compose logs -f cloudflared
   ```

5. **Vérifier** : *Zero Trust → Tunnels* affiche le tunnel *Healthy* et `https://it.ldoriot.fr`
   répond. Pense à retirer le domaine personnalisé dans *Settings → Pages* du dépôt (voir
   section 3, étape 5).

Le jeton est conservé dans `/etc/veille-it-tunnel.env` (lisible par root seulement) ; une
réinstallation sans `--tunnel` garde le tunnel, `--sans-tunnel` le retire. Pour changer de jeton
(tunnel recréé ou jeton régénéré), relance `install-local.sh --tunnel="eyJ…"`.

Avec le tunnel, Caddy (profil `https`) et les redirections de ports sont inutiles. Tu peux aussi
limiter nginx au réseau local en le laissant tel quel : le port 8080 n'est pas exposé sur Internet
tant que la box ne le redirige pas.

## 4. Exploitation

| Action                                   | Commande                                                     |
|------------------------------------------|--------------------------------------------------------------|
| Voir les journaux                        | `docker compose logs -f veille`                              |
| Forcer un passage immédiat               | `docker compose restart veille`                              |
| Mettre à jour les fichiers de déploiement| `cd /opt/veille && git pull && cd deploy && docker compose --profile https up -d --build` |
| Changer l'intervalle                     | `VEILLE_INTERVAL_MINUTES` dans `.env`, puis `docker compose up -d` |
| Arrêter                                  | `docker compose --profile https down` (les données restent)  |
| Tout effacer, historique compris         | `docker compose down -v`                                     |

Un passage ne chevauche jamais le suivant : s'il dépasse l'intervalle moins une minute, il est
interrompu et la version précédente du site reste en ligne (les fichiers sont remplacés de façon
atomique, jamais à moitié écrits).

## Et GitHub Actions ?

Le workflow quotidien peut rester actif : il garde une copie à jour sur GitHub Pages (secours si
la machine est éteinte) et dans le dépôt, qui sert d'amorce au premier démarrage. Tu peux aussi
le désactiver depuis l'onglet *Actions* si tu n'en veux plus.
