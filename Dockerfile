# ---------------------------------------------------------------------------
#  Eigenstaendiges Abbild.
#
#  Grundsatz 5: Die Anwendung darf nicht von Home Assistant abhaengen.
#  `docker run` muss ohne Supervisor funktionieren.
#
#      docker build -t zvgsweep .
#      docker run -d --name zvgsweep -p 8099:8099 \
#          -v "$PWD/zvg-konfig:/config/zvg" \
#          -v "$PWD/zvg-daten:/data" \
#          -v "$PWD/zvg-berichte:/share/zvg" \
#          -e ZVG_KONTAKT="deine@adresse.example" \
#          zvgsweep
# ---------------------------------------------------------------------------
FROM python:3.12-slim-bookworm

# poppler-utils liefert pdftotext - ohne es laeuft der Gutachtenleser leer.
# git wird fuer die selbsttaetigen Commits in /config/zvg gebraucht.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      poppler-utils \
      git \
      tzdata \
      ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt /app/
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY *.py config.toml gemeinden.csv /app/
COPY dokumente/ /app/dokumente/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    ZVG_KONFIG_DIR=/config/zvg \
    ZVG_DATENBANK=/data/zvg.sqlite3 \
    TZ=Europe/Berlin

VOLUME ["/config/zvg", "/data", "/share/zvg"]
EXPOSE 8099

HEALTHCHECK --interval=60s --timeout=10s --start-period=15s --retries=3 \
  CMD python3 -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8099/gesundheit', timeout=5).status==200 else 1)"

CMD ["python3", "dienst.py"]
