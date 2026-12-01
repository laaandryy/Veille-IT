# Veille IT autohébergée (actualisation toutes les 30 min)

GitHub Actions ne convient pas à une actualisation toutes les 30 minutes : les tâches planifiées y
sont souvent retardées, et chaque passage ajouterait un commit sur `main` (48 par jour). Ici, deux
conteneurs tournent sur ta machine :

| Conteneur           | Rôle                                                                                                   |
|---------------------|--------------------------------------------------------------------------------------------------------|
| `veille-generateur` | Télécharge la dernière version du dépôt, lance `scripts/veille.py`, recommence à :00 et :30.           |
| `veille-web`        | nginx, sert `index.html` et `data/veille.json` sur le port 8080.                                       |

Les données (site généré, historique « déjà vu ») vivent dans le volume Docker `site` : rien n'est
commité. Une modification de `technologies.csv` ou `sources.json` poussée sur GitHub est prise en
compte au passage suivant, sans reconstruire l'image.

## Prérequis

- Une machine allumée en permanence avec Docker et le plugin Compose (VM ou LXC Proxmox, VPS,
  Raspberry Pi…). 512 Mo de RAM et 1 Go de disque suffisent.
- Un accès sortant HTTPS vers Internet (GitHub, Google News, NVD, flux RSS…).

## Installation

```bash
git clone https://github.com/laaandryy/Veille-IT.git
cd Veille-IT/deploy
cp .env.example .env
nano .env                      # renseigner GITHUB_TOKEN (et si possible NVD_API_KEY)
docker compose up -d --build
docker compose logs -f veille  # suivre le premier passage (2 à 5 min)
```

Le site est ensuite disponible sur `http://<ip-de-la-machine>:8080`. Au tout premier démarrage, la
dernière version publiée par GitHub Actions est servie le temps que le premier passage se termine.

### Jeton GitHub (indispensable à 30 min)

Sans jeton, l'API GitHub limite à 60 requêtes par heure, et un passage en consomme une
quarantaine (releases + infos de chaque dépôt suivi). Crée un jeton sur
<https://github.com/settings/personal-access-tokens/new> : type *Fine-grained*, accès
« Public repositories (read-only) », aucune permission à cocher. Colle-le dans `GITHUB_TOKEN`.

### Clé NVD (conseillée)

Gratuite sur <https://nvd.nist.gov/developers/request-an-api-key>. Sans clé, la collecte des CVE
prend ≈ 3 min par passage (limite de débit de la NVD) ; avec, ≈ 30 s.

## Exploitation

| Action                                   | Commande                                                     |
|------------------------------------------|--------------------------------------------------------------|
| Voir les journaux                        | `docker compose logs -f veille`                              |
| Forcer un passage immédiat               | `docker compose restart veille`                              |
| Mettre à jour les fichiers de déploiement| `git pull && docker compose up -d --build`                   |
| Changer l'intervalle                     | `VEILLE_INTERVAL_MINUTES` dans `.env`, puis `docker compose up -d` |
| Arrêter                                  | `docker compose down` (les données restent dans le volume)   |
| Tout effacer, historique compris         | `docker compose down -v`                                     |

Un passage ne chevauche jamais le suivant : s'il dépasse l'intervalle moins une minute, il est
interrompu et la version précédente du site reste en ligne (les fichiers sont remplacés de façon
atomique, jamais à moitié écrits).

## Exposer le site sur le domaine it.ldoriot.fr

Le domaine pointe aujourd'hui sur GitHub Pages. Pour servir la version autohébergée :

1. **Reverse proxy avec HTTPS** : si tu as déjà Nginx Proxy Manager, Traefik ou Caddy, ajoute un
   hôte `it.ldoriot.fr` → `http://<ip-de-la-machine>:8080`. Avec Caddy, le bloc suffit :

   ```
   it.ldoriot.fr {
       reverse_proxy 127.0.0.1:8080
   }
   ```

2. **DNS** : remplace l'enregistrement CNAME `it.ldoriot.fr → laaandryy.github.io` par un
   enregistrement A vers l'IP publique de la machine (et redirige les ports 80/443 sur la box ou
   le pfSense vers le reverse proxy). Sans IP publique fixe ni ouverture de port, un
   [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/)
   vers `http://veille-web:80` fait la même chose.
3. Une fois le DNS basculé, retire le domaine personnalisé dans *Settings → Pages* du dépôt pour
   éviter les avertissements de GitHub.

Pour un usage purement local (LAN ou via WireGuard/Tailscale), l'étape 1 suffit, voire aucune.

## Et GitHub Actions ?

Le workflow quotidien peut rester actif : il garde une copie à jour sur GitHub Pages (secours si
la machine est éteinte) et dans le dépôt, qui sert d'amorce au premier démarrage. Tu peux aussi
le désactiver depuis l'onglet *Actions* si tu n'en veux plus.
