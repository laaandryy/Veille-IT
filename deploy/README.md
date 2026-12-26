# Déployer la veille technologique (Docker + tunnel Cloudflare)

Ce guide permet à quiconque de déployer sa propre instance de la veille sur un serveur Linux :
les données sont collectées **toutes les 10 minutes** et le site est publié en HTTPS sur le domaine
de votre choix par un **tunnel Cloudflare**. Le tunnel est une connexion sortante : aucun port
n'est ouvert sur votre box ou votre routeur, votre IP publique n'apparaît nulle part, et le site
reste public, sans authentification. Une page ouverte dans un navigateur se recharge d'elle-même à
chaque nouvelle collecte.

Dans ce guide, remplacez :

| Exemple                  | Par                                                                 |
|--------------------------|---------------------------------------------------------------------|
| `veille.example.com`     | l'adresse où publier le site (un sous-domaine de votre domaine)      |
| `example.com`            | votre domaine, géré par Cloudflare                                   |
| `VOTRE-COMPTE/Veille-IT` | votre copie (fork) du dépôt sur GitHub                              |

```
 Internet ──HTTPS──▶ Cloudflare ◀──tunnel sortant── veille-tunnel ──▶ veille-web (nginx)
                                                                          ▲
                                     veille-generateur (toutes les 10 min) ┘ volume « site »
```

| Conteneur           | Rôle                                                                                      |
|---------------------|-------------------------------------------------------------------------------------------|
| `veille-generateur` | Télécharge la dernière version du dépôt, lance `scripts/veille.py` à :00, :10, :20…       |
| `veille-web`        | nginx, sert le site (et sur le réseau local : `http://<ip-du-serveur>:8080`).              |
| `veille-tunnel`     | `cloudflared`, relie `veille.example.com` à `veille-web` sans port ouvert.                |

Les données (site généré, historique « déjà vu ») vivent dans le volume Docker `site` : rien n'est
commité. Une modification de `technologies.csv` ou de `scripts/sources.json` poussée sur votre
dépôt est prise en compte à la collecte suivante, sans reconstruire l'image.

**Il vous faut :**

- un serveur Linux allumé en permanence (VM, conteneur LXC, VPS, Raspberry Pi…) avec un accès
  Internet sortant en HTTPS ; 1 Go de RAM et 2 Go de disque suffisent ;
- un compte GitHub (pour votre fork et un jeton d'API en lecture) ;
- un compte Cloudflare (offre gratuite) et un domaine dont vous pouvez changer les serveurs de noms.

---

## Étape 1. Créer votre copie du dépôt

La liste des technologies suivies (`technologies.csv`) et les sources (`scripts/sources.json`)
sont propres à chaque instance : travaillez sur votre propre copie.

1. Sur GitHub, ouvrez le dépôt d'origine et cliquez sur **Fork**.
2. Dans votre fork, adaptez `technologies.csv` (voir le [README principal](../README.md#ajouter-une-technologie)).

Le dépôt peut rester public : il ne contient aucun secret.

## Étape 2. Installer Docker sur le serveur

Sur une Debian ou une Ubuntu, en root :

```bash
apt update && apt install -y curl git ca-certificates nano
curl -fsSL https://get.docker.com | sh
```

Pour une autre distribution, suivez <https://docs.docker.com/engine/install/>. Docker Compose v2
(`docker compose`) est requis.

> Conteneur LXC Proxmox : activez les options `nesting=1,keyctl=1` du conteneur pour que Docker y
> fonctionne (voir l'annexe [Créer un conteneur LXC sur Proxmox](#créer-un-conteneur-lxc-sur-proxmox)).

## Étape 3. Récupérer la veille et préparer les clés d'API

```bash
git clone https://github.com/VOTRE-COMPTE/Veille-IT.git /opt/veille
cd /opt/veille/deploy
cp .env.example .env
nano .env
```

Renseignez dans `.env` :

- **`VEILLE_REPO`** : `VOTRE-COMPTE/Veille-IT`. Le générateur télécharge ce dépôt avant chaque
  collecte : c'est ainsi que vos modifications de `technologies.csv` sont prises en compte.
- **`GITHUB_TOKEN`** (indispensable à 10 min) : sans jeton, l'API GitHub limite à 60 requêtes par
  heure, et une collecte en consomme une quarantaine. Créez-le sur
  <https://github.com/settings/personal-access-tokens/new> : type *Fine-grained*, accès
  « Public repositories (read-only) », aucune permission à cocher. Si votre fork est privé,
  donnez-lui plutôt l'accès en lecture au contenu de ce dépôt.
- **`NVD_API_KEY`** (conseillée) : gratuite sur <https://nvd.nist.gov/developers/request-an-api-key>.
  Sans clé, la collecte des CVE prend ≈ 3 min par passage ; avec, ≈ 30 s.

Les autres variables ont une valeur par défaut adaptée :

| Variable                  | Rôle                                                                 |
|---------------------------|----------------------------------------------------------------------|
| `VEILLE_INTERVAL_MINUTES` | Intervalle entre deux collectes, aligné sur l'horloge (défaut : 10). |
| `VEILLE_PORT`             | Port local du site (défaut : 8080).                                  |
| `VEILLE_AUTO_UPDATE`      | `1` : télécharge la dernière version du dépôt avant chaque collecte. |
| `VEILLE_BRANCH`           | Branche du dépôt suivie (défaut : `main`).                           |
| `VEILLE_DOMAIN`           | Domaine servi en HTTPS par Caddy, alternative au tunnel (annexe).    |
| `CLOUDFLARE_TUNNEL_TOKEN` | Jeton du tunnel (étape 5). Sans jeton, `veille-tunnel` redémarre en boucle, le site reste accessible en local. |

Laissez `CLOUDFLARE_TUNNEL_TOKEN` vide pour l'instant (étape 5), puis protégez le fichier :
`chmod 600 .env`.

## Étape 4. Confier le domaine à Cloudflare (une seule fois)

Si votre domaine est déjà géré par Cloudflare, passez à l'étape 5.

1. Créez un compte sur <https://dash.cloudflare.com>, puis *Add a domain* → `example.com` →
   offre **Free**.
2. Cloudflare importe les enregistrements DNS existants. Vérifiez-les, surtout les **MX** si vous
   recevez des e-mails sur ce domaine : un enregistrement oublié ici cessera de fonctionner.
3. Chez votre registraire, remplacez les serveurs de noms du domaine par les deux que Cloudflare
   indique. La bascule prend de quelques minutes à quelques heures ; Cloudflare envoie un e-mail
   quand le domaine est actif.

## Étape 5. Créer le tunnel Cloudflare

1. *Zero Trust → Networks → Tunnels → Create a tunnel* → type **Cloudflared** → nom au choix
   (par exemple `veille`).
2. À l'étape d'installation, Cloudflare affiche une commande du type
   `sudo cloudflared service install eyJhIjoi…`. **N'exécutez pas cette commande** : copiez
   seulement le jeton (la longue chaîne qui commence par `eyJ`).
3. Collez-le dans `.env` :

   ```bash
   CLOUDFLARE_TUNNEL_TOKEN=eyJhIjoi…
   ```

   Le tunnel fait partie des services lancés par défaut : aucune option à ajouter à
   `docker compose`.

4. Ajoutez la route publique du tunnel (*Routes → Add route → Published application*, ou
   *Public Hostname* selon la version de l'interface) :

   | Champ      | Valeur          |
   |------------|-----------------|
   | Subdomain  | `veille`        |
   | Domain     | `example.com`   |
   | Type       | **HTTP**        |
   | URL        | `web:80`        |

   `web` est le nom du conteneur nginx dans le réseau Docker : c'est `veille-tunnel` qui le
   contacte, pas Cloudflare. Le type doit être **HTTP** : nginx ne parle pas HTTPS, c'est
   Cloudflare qui fournit le HTTPS aux visiteurs. L'enregistrement DNS est créé automatiquement ;
   s'il en existait déjà un pour ce sous-domaine, supprimez-le d'abord dans *DNS → Records*.

Aucune règle *Access* n'est nécessaire : sans elle, le site est public.

## Étape 6. Démarrer

```bash
cd /opt/veille/deploy
docker compose up -d --build
docker compose ps
docker compose logs -f cloudflared
docker compose logs -f veille
```

`docker compose ps` doit lister 3 conteneurs (générateur, web, tunnel). Dans les journaux de
`cloudflared`, attendez « Registered tunnel connection », puis quittez avec Ctrl+C. Les journaux de
`veille` montrent la première collecte (2 à 5 min).

Au tout premier démarrage, la dernière version publiée dans le dépôt est servie le temps que la
première collecte se termine.

## Étape 7. Vérifier

1. *Zero Trust → Networks → Tunnels* : le tunnel est **Healthy**.
2. `https://veille.example.com` affiche « Mis à jour le … » avec une heure de moins de 10 minutes.
3. En local, `http://<ip-du-serveur>:8080` affiche le même site.

---

## Exploitation

Toutes les commandes se lancent dans `/opt/veille/deploy`.

| Action                                 | Commande                                                         |
|----------------------------------------|------------------------------------------------------------------|
| État des conteneurs                    | `docker compose ps`                                              |
| Journal de la collecte                 | `docker compose logs -f veille`                                  |
| Journal du tunnel                      | `docker compose logs -f cloudflared`                             |
| Forcer une collecte immédiate          | `docker compose restart veille`                                  |
| Mettre à jour l'installation           | `git -C /opt/veille pull && docker compose up -d --build`        |
| Changer le jeton du tunnel             | modifier `CLOUDFLARE_TUNNEL_TOKEN` dans `.env`, puis `docker compose up -d` |
| Changer l'intervalle                   | `VEILLE_INTERVAL_MINUTES` dans `.env`, puis `docker compose up -d` |
| Arrêter (les données restent)          | `docker compose down`                                            |
| Tout effacer, historique compris       | `docker compose down -v`                                         |

Une collecte ne chevauche jamais la suivante : si elle dépasse l'intervalle moins une minute, elle
est interrompue et la version précédente du site reste en ligne (les fichiers sont remplacés de
façon atomique, jamais à moitié écrits).

Pour récupérer les évolutions du dépôt d'origine dans votre fork : bouton **Sync fork** sur
GitHub, puis la commande « Mettre à jour l'installation » ci-dessus.

### Dépannage

| Symptôme                                         | Piste                                                                                          |
|--------------------------------------------------|------------------------------------------------------------------------------------------------|
| `veille-tunnel` redémarre en boucle              | Jeton absent ou incomplet dans `.env` : `docker compose logs cloudflared`, puis `docker compose up -d` après correction. |
| Tunnel *Healthy* mais erreur 502 sur le site     | Route du tunnel : type **HTTP** et URL `web:80` (pas `https://`, pas `localhost`).              |
| Erreur 1033 / DNS introuvable                    | Le domaine n'est pas encore actif sur Cloudflare, ou un ancien enregistrement DNS existe encore. |
| Le site ne se met pas à jour                     | `docker compose logs veille` ; sans `GITHUB_TOKEN`, la limite de l'API GitHub est vite atteinte. |
| Vos modifications de `technologies.csv` sont ignorées | `VEILLE_REPO` doit désigner votre fork, puis `docker compose up -d`.                       |
| Docker refuse de démarrer dans un LXC            | Options `nesting=1,keyctl=1` du conteneur, puis redémarrer le LXC.                              |

---

## Annexes

### Créer un conteneur LXC sur Proxmox

Dans le shell du nœud Proxmox (*Datacenter → nœud → Shell*), en root. Adaptez l'identifiant
(`120`), le stockage (`local-lvm`) et le réseau :

```bash
pveam update
TPL=$(pveam available --section system | awk '/debian-13-standard/ {print $2}' | sort -V | tail -1)
pveam download local "$TPL"

pct create 120 "local:vztmpl/$TPL" \
  --hostname veille --unprivileged 1 --features nesting=1,keyctl=1 \
  --cores 1 --memory 1024 --swap 512 --rootfs local-lvm:8 \
  --net0 name=eth0,bridge=vmbr0,ip=dhcp \
  --onboot 1 --start 1
pct enter 120
```

Reprenez ensuite à l'étape 2.

### Sans Docker (script d'installation locale)

`install-local.sh` installe tout directement sur une Debian 12/13 ou une Ubuntu : le dépôt dans
`/opt/veille-it`, un minuteur systemd qui collecte toutes les 10 minutes (à :07, :17, :27…), nginx
sur le port 8080 et, en option, le tunnel Cloudflare. Étapes 4 et 5 identiques, avec l'URL
`localhost:8080` dans la route du tunnel.

```bash
apt update && apt install -y curl
curl -fsSL https://raw.githubusercontent.com/VOTRE-COMPTE/Veille-IT/main/deploy/install-local.sh -o install-local.sh
VEILLE_REPO_URL=https://github.com/VOTRE-COMPTE/Veille-IT.git sh install-local.sh --tunnel="eyJ…"
nano /etc/veille-it.env
systemctl start veille-it
```

Renseignez `GITHUB_TOKEN` (et `NVD_API_KEY`) dans `/etc/veille-it.env`, puis lancez une collecte
immédiate avec `systemctl start veille-it`.

| Action                       | Commande                                          |
|------------------------------|---------------------------------------------------|
| Prochaines collectes         | `systemctl list-timers veille-it.timer`           |
| Journaux                     | `journalctl -u veille-it -f` / `journalctl -u veille-it-tunnel -f` |
| Collecte immédiate           | `systemctl start veille-it`                       |
| Mettre à jour                | `VEILLE_REPO_URL=… sh install-local.sh` (garde le tunnel) |
| Retirer le tunnel            | `sh install-local.sh --sans-tunnel`               |
| Désinstaller                 | `sh install-local.sh --desinstaller`              |

### Sans Cloudflare : ports ouverts et HTTPS par Caddy

Le service `caddy` (profil `https`) obtient seul un certificat Let's Encrypt pour `VEILLE_DOMAIN`.
Il faut alors exposer le serveur :

1. Sur votre box ou votre routeur, redirigez les ports **TCP 80 et 443** vers l'IP du serveur.
2. Chez votre fournisseur DNS, créez un enregistrement **A** `veille.example.com` vers votre IP
   publique (DNS dynamique si elle change).
3. Renseignez `VEILLE_DOMAIN=veille.example.com` dans `.env`, démarrez sans le tunnel, avec Caddy :
   `docker compose up -d veille web caddy`, puis `docker compose logs -f caddy` jusqu'à
   « certificate obtained successfully ».

### Publication sur GitHub Pages

Le workflow `.github/workflows/veille.yml` de votre fork peut aussi publier la veille sur GitHub
Pages, sans serveur (collecte toutes les 30 minutes, moins régulière) : activez *Settings → Pages*
(source : branche `main`, dossier racine) et ajoutez éventuellement le secret `NVD_API_KEY`. Il peut
rester actif en parallèle de l'autohébergement, comme copie de secours ; sinon, désactivez-le
depuis l'onglet *Actions*.
