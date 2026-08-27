# ZVG-Assistent

Sichtet täglich Zwangsversteigerungstermine in Sachsen, Sachsen-Anhalt,
Thüringen, Brandenburg und Mecklenburg-Vorpommern, liest Exposé-PDFs aus
und rechnet gegen ein festes Regelwerk.

> **Diese Anwendung entscheidet nichts.** Hausgeld, Abteilung II und die
> WEG-Protokolle stehen ausschließlich im Verkehrswertgutachten, das meist
> nur vor Ort beim Amtsgericht einzusehen ist. Das bleibt Handarbeit.
>
> **Kein Gebot ohne Akteneinsicht.**

## Bevor du anfängst

1. **Kontaktadresse eintragen.** Ohne sie startet zwar die Oberfläche, es
   wird aber nichts abgerufen. Ein Abruf ohne Kontaktadresse im User-Agent
   wäre unanständig — und `robots.txt` wird ohnehin vor jedem Lauf geprüft
   und respektiert.
2. **Add-on starten.** Beim ersten Start entstehen
   `/config/zvg/config.toml` und `/config/zvg/gemeinden.csv` als Vorlagen.
3. **Panel öffnen.** In der Seitenleiste erscheint **ZVG**.

`/config/zvg/gemeinden.csv` enthält bereits die amtlichen Einwohnerzahlen
des Statistischen Bundesamtes (GV100AD, Gebietsstand 31.08.2026) für alle
2.376 Gemeinden der fünf Suchbundesländer. Bei neuem Gebietsstand die
GV100AD-Datei herunterladen und `python3 gemeinden_import.py <datei>`
laufen lassen; die erzeugte Datei nach `/config/zvg/` legen.

## Optionen

| Option | Bedeutung |
|---|---|
| `laufzeit` | Uhrzeit des täglichen Laufs, `HH:MM`. Der Lauf lässt sich jederzeit von Hand auslösen. |
| `laender` | Welche Bundesländer gesichtet werden. |
| `kontakt` | E-Mail-Adresse für den User-Agent. **Pflicht**, sonst wird nicht abgerufen. |
| `llm_aktiv` | Schaltet die Auswertung von Gutachten-PDFs durch das Sprachmodell ein. Siehe *Datenschutz*. |
| `anthropic_api_key` | Schlüssel für die Anthropic-API. Nur nötig, wenn `llm_aktiv` an ist. |
| `protokollstufe` | `debug` schaltet ausführliche Protokolle ein. |

**Die Schwellenwerte stehen bewusst nicht hier**, sondern in
`/config/zvg/config.toml` — Kassengrenze, Nebenkostensätze, Sanierungspuffer,
Renditeziel und die Regeln B.1 bis B.10. Der Grund: nur eine Änderung an
dieser Datei erzeugt einen neuen **Regelstand** mit Datum und Prüfsumme, und
nur so ist später beantwortbar, welche Fassung galt, als ein Objekt abgelehnt
wurde. Eine Regeländerung ist eine Konfigurationsänderung.

## Datenschutz

Ist `llm_aktiv` **aus** (Voreinstellung), verlässt **nichts** das Haus außer
den Abrufen der öffentlichen Trefferlisten und der frei angehängten PDFs.

Ist `llm_aktiv` **an**, werden Gutachtentexte und — bei Bild-PDFs ohne
Textebene — die PDFs selbst an die Anthropic-API übertragen, damit die Felder
ausgelesen werden können, die die Suchmuster nicht finden. Alles Übrige bleibt
lokal. Der Schlüssel wird nur in der Umgebung gehalten, nie in `config.toml`
geschrieben.

## Sensoren

Das Add-on setzt diese Entitäten über den Supervisor-Proxy:

| Entität | Zustand |
|---|---|
| `sensor.zvg_kandidaten` | Anzahl Treffer, Attribut `objekte` mit höchstens zehn Einträgen |
| `sensor.zvg_offen` | Anzahl Objekte in der Handprüfung |
| `sensor.zvg_naechster_termin` | Zeitstempel, `device_class: timestamp` |
| `sensor.zvg_letzter_lauf` | Zeitstempel mit Kennzahlen des Laufs |
| `binary_sensor.zvg_neuer_treffer` | `on`, wenn ein neuer Treffer dazugekommen ist |
| `binary_sensor.zvg_lauf_fehlerhaft` | `on`, wenn ein Lauf abgebrochen ist |

**Der letzte ist nicht optional.** Ein Suchlauf, der still scheitert, ist
schlimmer als keiner — er erzeugt den Eindruck, es gäbe nichts.

### Recorder entlasten

Die Attribute landen in der Recorder-Datenbank. Empfohlen:

```yaml
recorder:
  exclude:
    entities:
      - sensor.zvg_kandidaten
      - sensor.zvg_offen
```

### Karte fürs normale Dashboard

Ohne HACS, mit einer Markdown-Karte:

```yaml
type: markdown
content: >-
  {{ states('sensor.zvg_kandidaten') }} Treffer,
  {{ states('sensor.zvg_offen') }} in der Handprüfung.
  Letzter Lauf: {{ states('sensor.zvg_letzter_lauf') }}.


  **Kein Gebot ohne Akteneinsicht.**
```

Eine fertig gerenderte Fassung liefert das Add-on unter `/karte.md`.

## Lauf von Hand auslösen

- **Knopf** in der Oberfläche, oben auf der Ranking-Seite.
- **Webhook** für Automationen: `POST` auf `/webhook/lauf`.

## Wenn etwas nicht stimmt

Unter **Läufe → Diagnosebericht** erzeugt das Add-on einen Bericht, den du
weitergeben kannst. Er prüft, was läuft und was fehlt, und sammelt die
Warnungen und Fehler seit dem Start.

Der Bericht enthält **keine** Zugangsschlüssel und keine Tokens — nur den
Vermerk, ob sie gesetzt sind. Die Kontaktadresse erscheint verkürzt.
Aktenzeichen und Orte sind öffentliche Gerichtsdaten; die Objektstichprobe
zeigt sie trotzdem nur, wenn du sie ausdrücklich anforderst.

### Beim ersten Start nach diesem Update

Frühere Fassungen legten bei **jedem** Lauf eine neue Terminzeile und eine
neue Bewertung je Objekt an — in SQLite gelten zwei `NULL` als verschieden,
deshalb griff die Eindeutigkeitsbedingung über die Uhrzeitspalte nie. Aus
791 Objekten wurden so an einem Tag 5.588 Termine und 5.594 Bewertungen.

Beim ersten Start räumt das Add-on das **einmalig** auf: doppelte Zeilen
werden entfernt (die jüngste bleibt), Werte außerhalb der Grenzen aus
`[gutachten.grenzen]` auf leer gesetzt, und Aufgaben zu vergangenen oder
aufgehobenen Terminen auf *verfallen*. Wie viele Zeilen das betraf, steht in
der Selbstprüfung des Diagnoseberichts unter **Beim Start aufgeräumt** — eine
stille Bereinigung wäre eine Änderung ohne Beleg.

Was du selbst eingetragen hast, bleibt unangetastet. Verfallene Aufgaben
werden nicht gelöscht, sondern nur beiseitegestellt; wird ein neuer Termin
angesetzt, leben sie wieder auf.

Daneben liegt **Mitgelieferte Vorlagen einspielen**. Dateien unter
`/config/zvg/` werden von einem Update absichtlich nie überschrieben — sonst
gingen deine Änderungen verloren. Wer früh installiert hat, behält deshalb
eine veraltete `gemeinden.csv`, ohne es zu merken. Der Diagnosebericht sagt,
ob es sich lohnt; die bisherige Fassung wird beim Einspielen daneben
gesichert.

## Zweite Quelle einschalten (zvg-portal.de)

Das amtliche Justizportal führt den Termin mit **Uhrzeit**, den festgesetzten
Verkehrswert, die Grundbuchangaben und die Objektbeschreibung des Gerichts.
Es ist im Auslieferungszustand **abgeschaltet** — § 13 verlangt, dass
`robots.txt` vor dem ersten Abruf geprüft wird.

So prüfst du das. Im Add-on unter **Terminal** oder über SSH:

```bash
docker exec addon_zvgsweep python3 /app/erkunde_portal.py --land sachsen-anhalt
```

Der Bericht landet unter `/share/zvg/erkundung-portal-sachsen-anhalt.md`.
Schick ihn mir — daraus geht hervor, ob der Zugriff erlaubt ist und ob der
Parser die Seite trifft.

- Steht dort **„robots.txt UNTERSAGT den Zugriff"**: dann bleibt es aus. Nicht
  einschalten, nicht umgehen. Es wird dann auch kein weiterer Abruf gemacht.
- Steht dort **„Der Zugriff ist erlaubt"**: dann in
  `/config/zvg/config.toml` unter `[sweep.quellen.zvgportal]` `aktiv = true`
  setzen und das Add-on neu starten.

Angaben von dort tragen die Herkunft `amtlich` und schlagen die der ersten
Quelle. Auf der Objektseite steht bei jedem Feld, woher es kommt.

## Wo was liegt

| Pfad | Inhalt |
|---|---|
| `/config/zvg/config.toml` | Regelwerk und Schwellenwerte. Wird von einem Update **nie** überschrieben. |
| `/config/zvg/gemeinden.csv` | Amtliche Einwohnerzahlen für Regel B.6. |
| `/config/zvg/dokumente/` | Stammdokumente als Markdown. |
| `/config/zvg/.git` | Selbsttätige Commits nach jedem Lauf und jeder Regeländerung. |
| `/data/zvg.sqlite3` | Objekte, Bewertungen, Aufgaben, Läufe. |
| `/share/zvg/` | Berichte und Dossiers. |
| `/share/zvg/gutachten/` | Heruntergeladene PDFs, nach Aktenzeichen benannt. |
| `/share/zvg/erkundung-portal-*.md` | Bericht des Erkundungswerkzeugs für die zweite Quelle. |

## Ohne Home Assistant

Die Anwendung ist ein gewöhnlicher Docker-Dienst; das Add-on ist nur die
Verpackung. Ohne Supervisor:

```bash
docker run -d --name zvgsweep -p 8099:8099 \
  -v "$PWD/zvg-konfig:/config/zvg" \
  -v "$PWD/zvg-daten:/data" \
  -v "$PWD/zvg-berichte:/share/zvg" \
  -e ZVG_KONTAKT="deine@adresse.example" \
  ghcr.io/stullee/zvgsweep:latest
```

## Nach einem Update

Der Dockerfile des Add-ons ist auf einen **Commit** festgenagelt, nicht auf
einen Zweignamen — sonst könnte „Neu starten" stillschweigend eine alte
Docker-Schicht wiederverwenden. Nach neuen Commits:

1. `ZVG_COMMIT` im Dockerfile auf die neue Kennung setzen,
2. `version` in `config.yaml` erhöhen,
3. in Home Assistant **„Neu erstellen"** drücken, nicht nur „Neu starten".
