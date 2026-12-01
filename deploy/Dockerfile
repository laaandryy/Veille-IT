# Générateur de la veille IT : relance scripts/veille.py toutes les 30 minutes.
# Tout repose sur la bibliothèque standard Python : aucun paquet à installer.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    VEILLE_OUT_DIR=/srv/veille \
    TZ=Europe/Paris

COPY entrypoint.sh /usr/local/bin/veille-loop
COPY sync_repo.py /usr/local/bin/veille-sync
RUN chmod +x /usr/local/bin/veille-loop /usr/local/bin/veille-sync

VOLUME ["/repo", "/srv/veille"]
ENTRYPOINT ["/usr/local/bin/veille-loop"]
