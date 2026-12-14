# Veille IT autohébergée : Docker + tunnel Cloudflare

Installation recommandée : la veille tourne dans Docker sur ton serveur (conteneur LXC Proxmox),
collecte les données **toutes les 10 minutes** et est publiée sur `https://it.ldoriot.fr` par un
**tunnel Cloudflare**. Le tunnel est une connexion sortante : aucun port n'est ouvert sur la
Livebox, ton IP publique n'apparaît nulle part, et le site reste public, sans authentification.

```
 Internet ──HTTPS──▶ Cloudflare ◀──tunnel sortant── veille-tunnel ──▶ veille-web (nginx)
                                                                          ▲
                                         veille-generateur (toutes les 10 min) ┘ volume « site »
```

| Conteneur           | Rôle                                                                                     |
|---------------------|------------------------------------------------------------------------------------------|
| `veille-generateur` | Télécharge la dernière version du dépôt, lance `scripts/veille.py` à :00, :10, :20…       |
| `veille-web`        | nginx, sert le site (et sur le réseau local : `http://<ip-du-serveur>:8080`).             |
| `veille-tunnel`     | `cloudflared`, relie `it.ldoriot.fr` à `veille-web` sans port ouvert.                    |

La page ouverte dans un navigateur se recharge d'elle-même dès qu'une nouvelle collecte est publiée.

Les données (site généré, historique « déjà vu ») vivent dans le volume Docker `site` : rien n'est
commité. Une modification de `technologies.csv` ou `sources.json` poussée sur GitHub est prise en
compte au passage suivant, sans reconstruire l'image.

**Il te faut :** un compte GitHub (jeton en lecture), un compte Cloudflare gratuit et l'accès au
registraire de `ldoriot.fr` (pour changer ses serveurs de noms).

---

## Étape 1. Créer le conteneur LXC sur Proxmox

Dans le shell du nœud Proxmox (*Datacenter → nœud → Shell*), en root. Adapte l'ID (`120`), le
stockage (`local-lvm`) et le réseau. Avec le tunnel, une IP fixe n'est pas obligatoire, mais elle
est pratique pour consulter le site en local.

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
aussi l'affaire (mêmes étapes à partir de l'étape 2).

## Étape 2. Installer Docker et récupérer la veille

Dans le conteneur :

```bash
apt update && apt install -y curl git ca-certificates nano
curl -fsSL https://get.docker.com | sh

git clone https://github.com/laaandryy/Veille-IT.git /opt/veille
cd /opt/veille/deploy
cp .env.example .env
```

## Étape 3. Préparer les clés d'API

Ouvre `nano .env` et renseigne :

- **`GITHUB_TOKEN`** (indispensable à 10 min) : sans jeton, l'API GitHub limite à 60 requêtes par
  heure, et un passage en consomme une quarantaine. Crée-le sur
  <https://github.com/settings/personal-access-tokens/new> : type *Fine-grained*, accès
  « Public repositories (read-only) », aucune permission à cocher.
- **`NVD_API_KEY`** (conseillée) : gratuite sur <https://nvd.nist.gov/developers/request-an-api-key>.
  Sans clé, la collecte des CVE prend ≈ 3 min par passage ; avec, ≈ 30 s.

Laisse `CLOUDFLARE_TUNNEL_TOKEN` vide pour l'instant (étape 5).

## Étape 4. Mettre ldoriot.fr sur Cloudflare (une seule fois)

1. Crée un compte sur <https://dash.cloudflare.com>, puis *Add a domain* → `ldoriot.fr` →
   offre **Free**.
2. Cloudflare importe les enregistrements DNS existants. Vérifie-les, surtout les **MX** si tu
   reçois des e-mails sur ce domaine : un enregistrement oublié ici cessera de fonctionner.
3. Chez ton registraire, remplace les serveurs de noms de `ldoriot.fr` par les deux que Cloudflare
   indique. La bascule prend de quelques minutes à quelques heures ; Cloudflare envoie un e-mail
   quand le domaine est actif.

## Étape 5. Créer le tunnel Cloudflare

1. *Zero Trust → Networks → Tunnels → Create a tunnel* → type **Cloudflared** → nom `veille`.
2. À l'étape d'installation, Cloudflare affiche une commande du type
   `sudo cloudflared service install eyJhIjoi…`. **N'exécute pas cette commande** : copie
   seulement le jeton (la longue chaîne qui commence par `eyJ`).
3. Colle-le dans `.env` :

   ```bash
   CLOUDFLARE_TUNNEL_TOKEN=eyJhIjoi…
   ```

   Le tunnel fait partie des services lancés par défaut : aucune option à ajouter à
   `docker compose`.

4. Onglet suivant de l'assistant, **Public hostname** :

   | Champ      | Valeur          |
   |------------|-----------------|
   | Subdomain  | `it`            |
   | Domain     | `ldoriot.fr`    |
   | Type       | `HTTP`          |
   | URL        | `web:80`        |

   `web` est le nom du conteneur nginx dans le réseau Docker : c'est `veille-tunnel` qui le
   contacte, pas Cloudflare. L'enregistrement DNS `it` est créé automatiquement ; s'il en existait
   déjà un (CNAME vers GitHub Pages), supprime-le d'abord dans *DNS → Records*.

Aucune règle *Access* n'est nécessaire : sans elle, le site est public.

## Étape 6. Démarrer

```bash
cd /opt/veille/deploy
docker compose up -d --build
docker compose ps                      # 3 conteneurs « running » : generateur, web, tunnel
docker compose logs -f cloudflared     # attendre « Registered tunnel connection », Ctrl+C
docker compose logs -f veille          # premier passage (2 à 5 min), Ctrl+C
```

Au tout premier démarrage, la dernière version publiée sur GitHub est servie le temps que le
premier passage se termine.

## Étape 7. Vérifier et finaliser

1. *Zero Trust → Networks → Tunnels* : le tunnel `veille` est **Healthy**.
2. `https://it.ldoriot.fr` affiche « Mis à jour le … » avec une heure de moins de 10 minutes.
3. Dans *Settings → Pages* du dépôt GitHub, vide le champ *Custom domain* (et supprime le fichier
   `CNAME` du dépôt) pour que GitHub cesse de réclamer le domaine. Le site reste disponible en
   secours sur `https://laaandryy.github.io/Veille-IT/`.

---

## Exploitation

Toutes les commandes se lancent dans `/opt/veille/deploy` et incluent le tunnel.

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

Un passage ne chevauche jamais le suivant : s'il dépasse l'intervalle moins une minute, il est
interrompu et la version précédente du site reste en ligne (les fichiers sont remplacés de façon
atomique, jamais à moitié écrits).

### Dépannage

| Symptôme                                         | Piste                                                                                          |
|--------------------------------------------------|------------------------------------------------------------------------------------------------|
| `veille-tunnel` redémarre en boucle              | Jeton absent ou incomplet dans `.env` : `docker compose logs cloudflared`, puis `docker compose up -d` après correction. |
| Tunnel *Healthy* mais erreur 502 sur le site     | URL du *Public hostname* : `web:80` en HTTP (pas `localhost`, pas HTTPS).                       |
| Erreur 1033 / DNS introuvable                    | Le domaine n'est pas encore actif sur Cloudflare, ou l'ancien enregistrement `it` existe encore. |
| Le site ne se met pas à jour                     | `docker compose logs veille` ; sans `GITHUB_TOKEN`, la limite de l'API GitHub est vite atteinte. |
| Docker refuse de démarrer dans le LXC            | Options `nesting=1,keyctl=1` du conteneur (étape 1), puis redémarrer le LXC.                    |

---

## Autres façons d'installer

### Sans Docker (script d'installation locale)

`install-local.sh` installe tout directement dans le LXC (Debian 12/13 ou Ubuntu) : le dépôt dans
`/opt/veille-it`, un minuteur systemd qui collecte toutes les 10 minutes (à :07, :17, :27…), nginx sur
le port 8080 et, en option, le tunnel Cloudflare. Étapes 4 et 5 identiques, avec l'URL
`localhost:8080` dans le *Public hostname*.

```bash
apt update && apt install -y curl
curl -fsSL https://raw.githubusercontent.com/laaandryy/Veille-IT/main/deploy/install-local.sh -o install-local.sh
sh install-local.sh --tunnel="eyJ…"   # guillemets obligatoires si tu colles la commande entière
nano /etc/veille-it.env               # GITHUB_TOKEN (et NVD_API_KEY)
systemctl start veille-it             # collecte immédiate avec les clés
```

| Action                       | Commande                                          |
|------------------------------|---------------------------------------------------|
| Prochaines collectes         | `systemctl list-timers veille-it.timer`           |
| Journaux                     | `journalctl -u veille-it -f` / `journalctl -u veille-it-tunnel -f` |
| Collecte immédiate           | `systemctl start veille-it`                       |
| Mettre à jour                | `sh install-local.sh` (garde le tunnel)           |
| Retirer le tunnel            | `sh install-local.sh --sans-tunnel`               |
| Désinstaller                 | `sh install-local.sh --desinstaller`              |

### Sans Cloudflare : ports ouverts et HTTPS par Caddy

Si tu préfères ne pas passer par Cloudflare, le service `caddy` (profil `https`) lance Caddy, qui obtient seul un
certificat Let's Encrypt. Il faut alors exposer le serveur :

1. Sur la box (ou pfSense), rediriger les ports **TCP 80 et 443** vers l'IP du LXC.
2. Chez le registraire, remplacer l'enregistrement `it` par un enregistrement **A** vers ton IP
   publique (DNS dynamique si elle change).
3. Démarre sans le tunnel, avec Caddy : `docker compose up -d veille web caddy`, puis
   `docker compose logs -f caddy` jusqu'à « certificate obtained successfully ».

## Et GitHub Actions ?

Le workflow du dépôt peut rester actif : il garde une copie à jour sur GitHub Pages (secours si le
serveur est éteint) et dans le dépôt, qui sert d'amorce au premier démarrage. Tu peux aussi le
désactiver depuis l'onglet *Actions* si tu n'en veux plus.
