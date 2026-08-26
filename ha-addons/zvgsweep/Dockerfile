FROM python:3.12-slim-bookworm

# poppler-utils liefert pdftotext. Ohne es laeuft der Gutachtenleser
# (Phase 2) ins Leere - und der ist der eigentliche Wert der Anwendung.
# git wird zusaetzlich fuer die selbsttaetigen Commits in /config/zvg
# gebraucht (Paragraph 12 des Projektauftrags).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
         poppler-utils \
         git \
         tzdata \
         ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Holt die Anwendung aus der Git-Historie dieses Repositorys. Der Grund:
# der Build-Kontext eines Add-ons ist NUR sein eigener Ordner - ein
# Dockerfile kann nicht aus dem uebrigen Repository kopieren.
#
# Auf einen Commit festgenagelt, nicht auf einen Zweignamen: Docker legt
# seinen Zwischenspeicher am Wortlaut des Dockerfiles an, nicht an dem, was
# am Zweig gerade haengt. Stuende hier "main", koennte "Rebuild" stillschweigend
# eine alte Schicht wiederverwenden. Das Nachziehen dieser Kennung ist es,
# was einen frischen Abruf erzwingt.
#
# WICHTIG: Nach dem Veroeffentlichen neuer Commits ZVG_COMMIT auf die neue
# Kennung setzen und in Home Assistant "Neu erstellen" druecken, nicht nur
# "Neu starten".
ARG ZVG_COMMIT=0afa29cddc858da269819c34169a7147eb097db3
ARG ZVG_REPO=https://github.com/Stullee/ZVCrawler.git
ENV ZVG_COMMIT=${ZVG_COMMIT}

RUN git clone --filter=blob:none "${ZVG_REPO}" /quelle \
    && git -C /quelle checkout --detach "${ZVG_COMMIT}" \
    && mkdir -p /app \
    && cp /quelle/*.py /quelle/config.toml /quelle/gemeinden.csv /app/ \
    && cp -r /quelle/dokumente /app/dokumente \
    && pip install --no-cache-dir -r /quelle/requirements.txt \
    && rm -rf /quelle

WORKDIR /app
COPY _addon_optionen.py /app/_addon_optionen.py
COPY addon_start.py /app/addon_start.py

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Europe/Berlin

LABEL io.hass.type="addon" io.hass.name="ZVG-Assistent"

CMD ["python3", "addon_start.py"]
