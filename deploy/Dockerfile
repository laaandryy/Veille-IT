# Générateur de la veille IT : relance scripts/veille.py toutes les 30 minutes.
# Le script n'utilise que la bibliothèque standard Python ; git sert à récupérer
# la dernière version du dépôt (technologies.csv, sources.json, script) à chaque passage.
FROM python:3.12-alpine

RUN apk add --no-cache git tzdata

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    VEILLE_OUT_DIR=/srv/veille \
    TZ=Europe/Paris

COPY entrypoint.sh /usr/local/bin/veille-loop
RUN chmod +x /usr/local/bin/veille-loop

VOLUME ["/repo", "/srv/veille"]
ENTRYPOINT ["/usr/local/bin/veille-loop"]
