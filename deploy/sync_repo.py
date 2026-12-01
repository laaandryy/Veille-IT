#!/usr/bin/env python3
"""Télécharge la dernière version du dépôt (archive GitHub) dans /repo/src.

Sans git ni paquet système : uniquement la bibliothèque standard Python.
Avec GITHUB_TOKEN, l'API GitHub sert aussi les dépôts privés.
Code de sortie 0 si /repo/src est à jour, 1 si le téléchargement a échoué
(l'ancienne copie est alors conservée).
"""
import io
import os
import shutil
import sys
import tarfile
import urllib.request
from pathlib import Path

REPO = os.environ.get("VEILLE_REPO", "laaandryy/Veille-IT")
BRANCH = os.environ.get("VEILLE_BRANCH", "main")
BASE = Path(os.environ.get("VEILLE_REPO_DIR", "/repo"))
DEST, NEW, OLD = BASE / "src", BASE / ".src.new", BASE / ".src.old"


def main() -> int:
    url = f"https://api.github.com/repos/{REPO}/tarball/{BRANCH}"
    headers = {"User-Agent": "veille-bot/1.0", "Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
            data = r.read()
    except Exception as e:  # noqa: BLE001
        print(f"Téléchargement de {REPO}@{BRANCH} impossible : {e}", file=sys.stderr)
        return 1
    shutil.rmtree(NEW, ignore_errors=True)
    NEW.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        tar.extractall(NEW, filter="data")
    (top,) = list(NEW.iterdir())  # l'archive contient un seul dossier « owner-repo-sha »
    shutil.rmtree(OLD, ignore_errors=True)
    if DEST.exists():
        DEST.rename(OLD)
    top.rename(DEST)
    shutil.rmtree(NEW, ignore_errors=True)
    shutil.rmtree(OLD, ignore_errors=True)
    print(f"Dépôt {REPO}@{BRANCH} à jour ({top.name.rsplit('-', 1)[-1]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
