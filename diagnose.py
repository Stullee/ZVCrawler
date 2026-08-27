#!/usr/bin/env python3
"""Diagnosebericht.

Erzeugt einen Bericht, den man weitergeben kann - an den Entwickler, in
ein Gespraech mit einem Sprachmodell, oder ins eigene Gedaechtnis. Er
schuettet nicht nur Zahlen aus, sondern PRUEFT: was laeuft, was fehlt,
was ist zuletzt schiefgegangen.

    python3 diagnose.py                     # knapper Bericht auf die Konsole
    python3 diagnose.py --voll              # mit Objektstichprobe
    python3 diagnose.py --datei bericht.md  # in eine Datei

In der Oberflaeche liegt derselbe Bericht unter /diagnose.

WAS NIE HINEINKOMMT: der Anthropic-Schluessel, der Supervisor-Token, und
alles andere, was wie ein Zugangsschluessel aussieht. Es wird nur vermerkt,
OB etwas gesetzt ist. Vor dem Weitergeben trotzdem selbst darueberschauen -
Aktenzeichen und Orte sind oeffentliche Gerichtsdaten, aber es bleibt deine
Entscheidung, sie weiterzugeben.
"""

from __future__ import annotations

import argparse
import collections
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import textwrap
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger("zvg.diagnose")

#: Umgebungsvariablen, deren INHALT nie in den Bericht darf.
GEHEIM = (
    "ANTHROPIC_API_KEY", "SUPERVISOR_TOKEN", "ZVG_HA_TOKEN", "HASSIO_TOKEN",
    "GITHUB_TOKEN", "GH_TOKEN", "AWS_SECRET_ACCESS_KEY", "OPENAI_API_KEY",
)

#: Muster, die im Freitext verdeckt werden - falls doch einmal etwas
#: durchrutscht, das wie ein Schluessel aussieht.
VERDECKEN = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{16,}", re.IGNORECASE),
    re.compile(r"\b[A-Fa-f0-9]{40,}\b"),          # lange Hexketten (Token)
    re.compile(r"(?i)(token|key|secret|passwor[dt])\s*[=:]\s*\S+"),
)


#: Sieht aus wie ein Auszeichnungselement. Der Bericht ist Markdown, und
#: viele Betrachter lassen rohes HTML durch - eine Lauf-Meldung mit
#: <img src=x onerror=...> aus einem Portaltext wuerde dort ausgefuehrt.
MARKUP = re.compile(r"<\s*(/?[a-zA-Z!][^>\n]{0,200})>")


def verdecke(text: str) -> str:
    """Ersetzt alles, was wie ein Zugangsschluessel aussieht, und
    entschaerft Auszeichnung, die aus einem Portaltext stammen koennte."""
    if not text:
        return ""
    for muster in VERDECKEN:
        text = muster.sub("«verdeckt»", text)
    return MARKUP.sub(r"&lt;\1&gt;", text)


# ---------------------------------------------------------------------------
#  Protokollring - die letzten Warnungen und Fehler
# ---------------------------------------------------------------------------


class Protokollring(logging.Handler):
    """Behaelt die letzten Warnungen und Fehler im Speicher.

    Ohne das steht im Diagnosebericht nur, DASS etwas schieflief, nicht was.
    Der Ring haelt nur wenige hundert Eintraege - er ist kein Ersatz fuer
    das Containerprotokoll.
    """

    def __init__(self, groesse: int = 200) -> None:
        super().__init__(level=logging.WARNING)
        self.eintraege: collections.deque[dict[str, str]] = collections.deque(maxlen=groesse)

    def emit(self, satz: logging.LogRecord) -> None:
        try:
            text = satz.getMessage()
        except Exception:                       # noqa: BLE001
            text = str(satz.msg)
        eintrag = {
            "zeit": datetime.fromtimestamp(satz.created).isoformat(timespec="seconds"),
            "stufe": satz.levelname,
            "quelle": satz.name,
            "text": verdecke(text)[:400],
        }
        if satz.exc_info:
            spur = logging.Formatter().formatException(satz.exc_info)
            eintrag["spur"] = verdecke(spur.strip().splitlines()[-1])[:300]
        self.eintraege.append(eintrag)


#: Der eine Ring dieses Prozesses.
RING = Protokollring()


def ring_einhaengen() -> Protokollring:
    """Haengt den Ring in die Wurzel des Protokolls, hoechstens einmal."""
    wurzel = logging.getLogger()
    if RING not in wurzel.handlers:
        wurzel.addHandler(RING)
    return RING


# ---------------------------------------------------------------------------
#  Selbstpruefung
# ---------------------------------------------------------------------------


@dataclass
class Befund:
    """Ergebnis einer einzelnen Pruefung."""

    name: str
    stand: str                 # "gut" | "warnung" | "fehler" | "aus"
    text: str
    rat: str = ""

    @property
    def zeichen(self) -> str:
        return {"gut": "OK", "warnung": "!", "fehler": "X", "aus": "-"}.get(self.stand, "?")


@dataclass
class Bericht:
    befunde: list[Befund] = field(default_factory=list)
    abschnitte: list[tuple[str, str]] = field(default_factory=list)

    def pruefe(self, name: str, stand: str, text: str, rat: str = "") -> None:
        self.befunde.append(Befund(name, stand, text, rat))

    def abschnitt(self, titel: str, inhalt: str) -> None:
        self.abschnitte.append((titel, inhalt))

    @property
    def fehler(self) -> list[Befund]:
        return [b for b in self.befunde if b.stand == "fehler"]

    @property
    def warnungen(self) -> list[Befund]:
        return [b for b in self.befunde if b.stand == "warnung"]


def _pruefe_umgebung(bericht: Bericht, k: Any) -> None:
    """Was der Dienst zum Laufen braucht: Werkzeuge und Schluessel."""
    pdftotext = shutil.which(str(k("gutachten.pdftotext", "pdftotext")))
    if pdftotext:
        try:
            fassung = subprocess.run([pdftotext, "-v"], capture_output=True, text=True,
                                     timeout=10).stderr.splitlines()[0]
        except Exception:                       # noqa: BLE001
            fassung = "Fassung nicht ermittelbar"
        bericht.pruefe("pdftotext", "gut", f"{pdftotext} ({fassung})")
    else:
        bericht.pruefe(
            "pdftotext", "fehler", "nicht gefunden",
            "Ohne pdftotext laeuft der Gutachtenleser leer - und der ist der "
            "eigentliche Wert. Im Dockerfile steht poppler-utils; ausserhalb "
            "des Containers nachinstallieren.",
        )

    if shutil.which("git"):
        bericht.pruefe("git", "gut", "vorhanden")
    else:
        bericht.pruefe("git", "warnung", "nicht gefunden",
                       "Ohne git gibt es keine selbsttaetigen Commits in /config/zvg. "
                       "Die Anwendung laeuft trotzdem.")

    try:
        import anthropic                        # noqa: F401
        bericht.pruefe("Paket anthropic", "gut", "vorhanden")
    except ImportError:
        bericht.pruefe("Paket anthropic", "warnung", "nicht installiert",
                       "Der Gutachtenleser arbeitet dann nur mit den Suchmustern.")


def _pruefe_konfiguration(bericht: Bericht, k: Any) -> None:
    bericht.pruefe("Konfiguration", "gut",
                   f"{k.pfad} (Pruefsumme {k.datei_hash[:16]})")

    if k.ueberschrieben:
        bericht.pruefe(
            "Umgebungsueberschreibungen", "gut",
            ", ".join(k.ueberschrieben),
            "Diese Werte kommen aus den Add-on-Optionen, nicht aus config.toml. "
            "Sie erzeugen KEINEN neuen Regelstand.",
        )

    try:
        import konfig as konfig_modul
        fehlend = konfig_modul.fehlende_schluessel(k.pfad)
    except Exception:                           # noqa: BLE001
        fehlend = []
    if fehlend:
        bericht.pruefe(
            "Vollstaendigkeit der Konfiguration", "fehler",
            f"{len(fehlend)} Einstellung(en) fehlen: "
            + ", ".join(name for name, _ in fehlend[:8]),
            "config.toml wird bei einem Update absichtlich nie ueberschrieben - "
            "deshalb fehlen ihr Einstellungen, die spaeter dazugekommen sind. "
            "Die zugehoerigen Fassungen bleiben dann stillschweigend wirkungslos. "
            "Ein Neustart des Add-ons traegt sie nach, ohne vorhandene Werte "
            "anzutasten.",
        )
    else:
        bericht.pruefe("Vollstaendigkeit der Konfiguration", "gut",
                       "alle Einstellungen der Auslieferung vorhanden")

    kontakt = str(k("sweep.kontakt", "")).strip()
    if not kontakt or kontakt == "kontakt@example.org":
        bericht.pruefe(
            "Kontaktadresse", "fehler",
            "nicht gesetzt" if not kontakt else "noch die Beispieladresse",
            "Ohne echte Kontaktadresse im User-Agent wird nicht abgerufen. "
            "Einzutragen in den Add-on-Optionen unter 'kontakt'.",
        )
    else:
        name, _, rest = kontakt.partition("@")
        bericht.pruefe("Kontaktadresse", "gut", f"{name[:2]}…@{rest}")

    nicht_belegt = []
    for land in ("sachsen", "sachsen-anhalt", "thueringen", "brandenburg",
                 "mecklenburg-vorpommern"):
        try:
            if not k.nebenkostensatz(land, 25000)[1]:
                nicht_belegt.append(land)
        except Exception:                       # noqa: BLE001
            nicht_belegt.append(f"{land} (kein Satz hinterlegt)")
    if nicht_belegt:
        bericht.pruefe(
            "Nebenkostensaetze", "warnung",
            f"nicht belegt fuer {', '.join(nicht_belegt)}",
            "Aus der Grunderwerbsteuer fortgeschrieben. Vor einem Gebot beim "
            "Amtsgericht gegenpruefen und in config.toml berichtigen.",
        )
    else:
        bericht.pruefe("Nebenkostensaetze", "gut", "alle belegt")

    b1 = k.regel("b1")
    if b1.get("modus") == "warnung":
        bericht.pruefe("Regel B.1", "warnung", "laeuft als Warnflagge, nicht als Ausschluss",
                       "Das ist der vorgesehene Zustand, solange die Entscheidung zum "
                       "Hausgeld offen ist. Umstellen in config.toml unter [regeln.b1].")
    else:
        bericht.pruefe("Regel B.1", "gut", f"modus = {b1.get('modus')}")


def _pruefe_ablage(bericht: Bericht, k: Any, ablage: Any) -> None:
    pfad = Path(ablage.pfad)
    try:
        groesse = pfad.stat().st_size
        bericht.pruefe("Datenbank", "gut", f"{pfad} ({groesse / 1024:.0f} kB)")
    except OSError as fehler:
        bericht.pruefe("Datenbank", "fehler", f"{pfad}: {fehler}")
        return

    try:
        with ablage.schreiben() as verbindung:
            verbindung.execute("CREATE TABLE IF NOT EXISTS _schreibprobe (x INTEGER)")
            verbindung.execute("DROP TABLE _schreibprobe")
        bericht.pruefe("Datenbank beschreibbar", "gut", "ja")
    except Exception as fehler:                 # noqa: BLE001
        bericht.pruefe("Datenbank beschreibbar", "fehler", str(fehler)[:200],
                       "Ohne Schreibrecht kann kein Lauf etwas ablegen.")

    # Was beim Start aufgeraeumt wurde. Eine stille Bereinigung waere eine
    # Aenderung ohne Beleg - und die Zahlen erklaeren, warum der Bestand
    # zwischen zwei Berichten schrumpft.
    aufgeraeumt = getattr(ablage, "aufgeraeumt", {}) or {}
    if aufgeraeumt:
        bericht.pruefe(
            "Beim Start aufgeraeumt", "warnung",
            "; ".join(f"{was}: {wie_viele}" for was, wie_viele in sorted(aufgeraeumt.items())),
            "Einmalig. Doppelte Zeilen aus frueheren Faessungen und Werte "
            "ausserhalb der Plausibilitaetsgrenzen. Betroffene Objekte werden "
            "beim naechsten Lauf neu gerechnet.",
        )

    # Die Bewertungstabelle waechst allein durch Wiederholung: je Objekt
    # eine Zeile pro Tag. Gemessen an 292.000 echten Zeilen waren das
    # 1.161 MB Datei und 7,8 s fuer die vier Zaehler der Startseite.
    tage = int(k("ablage.bewertungen_tage", 0))
    zeilen = ablage.wert("SELECT count(*) FROM bewertung") or 0
    objekte = ablage.wert("SELECT count(DISTINCT objekt_id) FROM bewertung") or 0
    je_objekt = zeilen / objekte if objekte else 0.0
    if tage <= 0:
        bericht.pruefe(
            "Aufbewahrung der Bewertungen", "warnung",
            f"abgeschaltet, {zeilen} Zeilen ({je_objekt:.0f} je Objekt)",
            "ablage.bewertungen_tage = 0 duennt nie aus. Bei 800 Terminen "
            "kommen je Jahr rund 292.000 Zeilen und ueber 1 GB zusammen.",
        )
    else:
        bericht.pruefe(
            "Aufbewahrung der Bewertungen", "gut",
            f"{tage} Tage, {zeilen} Zeilen ({je_objekt:.0f} je Objekt)",
        )

    for name, pfadwert in (("Konfigurationsordner", k("ablage.konfig_dir", None)),
                           ("Berichte", k("ablage.berichte", None))):
        if not pfadwert:
            continue
        ordner = Path(str(pfadwert))
        if not ordner.exists():
            bericht.pruefe(name, "warnung", f"{ordner} fehlt",
                           "Wird beim naechsten Start angelegt.")
        elif os.access(ordner, os.W_OK):
            bericht.pruefe(name, "gut", str(ordner))
        else:
            bericht.pruefe(name, "fehler", f"{ordner} ist nicht beschreibbar")


def _pruefe_anbindungen(bericht: Bericht, k: Any) -> None:
    from ha_client import HomeAssistant
    from llm import Modell

    ha = HomeAssistant(k)
    if ha.verfuegbar:
        bericht.pruefe("Home Assistant", "gut", f"Token gesetzt, Basis {ha.basis}")
    else:
        bericht.pruefe("Home Assistant", "aus", ha.grund() or "nicht angebunden",
                       "Die Anwendung laeuft ohne HA weiter - es werden nur keine "
                       "Sensoren gesetzt.")

    modell = Modell(k)
    if modell.verfuegbar:
        bericht.pruefe("Sprachmodell", "gut",
                       f"{modell.modell} (Ersatz {modell.modell_ersatz})")
    else:
        stand = "aus" if not modell.eingeschaltet else "warnung"
        bericht.pruefe("Sprachmodell", stand, modell.grund_der_nichtverfuegbarkeit() or "",
                       "Ohne Modell arbeitet der Gutachtenleser nur mit den Suchmustern "
                       "und das Dossier bleibt bei den belegten Tatsachen.")

    gesetzt = [name for name in GEHEIM if os.environ.get(name)]
    bericht.pruefe("Zugangsschluessel", "gut",
                   f"gesetzt: {', '.join(gesetzt) if gesetzt else 'keine'}",
                   "Es wird nur vermerkt, OB sie gesetzt sind - nie ihr Inhalt.")


def _pruefe_anreicherung(bericht: Bericht, k: Any) -> None:
    if not k("sweep.detail.aktiv", False):
        bericht.pruefe(
            "Anreicherung", "aus", "[sweep.detail] aktiv = false",
            "Ohne Detailseiten gibt es keine Dateiverweise, ohne die kein "
            "Gutachten - und damit weder Flaeche noch Miete noch Hausgeld.",
        )
        return
    bericht.pruefe(
        "Anreicherung", "gut",
        f"hoechstens {k('sweep.detail.max_je_lauf', 40)} Detailseiten und "
        f"{k('gutachten.abruf.max_je_lauf', 15)} Gutachten je Lauf",
    )


def _pruefe_portal(bericht: Bericht, k: Any, ablage: Any) -> None:
    """Zweite Quelle: das amtliche Justizportal.

    Paragraph 13: robots.txt vor dem ersten Lauf pruefen. Die Anbindung
    bleibt abgeschaltet, bis erkunde_portal.py das bestaetigt hat - dieser
    Abschnitt sagt, wo das steht.
    """
    if not k("sweep.quellen.zvgportal.aktiv", False):
        bericht.pruefe(
            "Justizportal", "aus",
            "abgeschaltet ([sweep.quellen.zvgportal] aktiv = false)",
            "Die amtliche Quelle. Vor dem Einschalten robots.txt pruefen: "
            "`python3 erkunde_portal.py --land sachsen-anhalt`. Untersagt sie "
            "den Zugriff, bleibt es aus - das ist keine Einstellungsfrage.",
        )
        return

    mit_portal = ablage.wert(
        "SELECT count(*) FROM objekt WHERE portal_url IS NOT NULL"
        "   AND portal_url <> ''") or 0
    geholt = ablage.wert(
        "SELECT count(*) FROM objekt WHERE portal_geholt_am IS NOT NULL") or 0
    amtlich = ablage.wert(
        "SELECT count(*) FROM objekt WHERE quelle_je_feld LIKE '%\"amtlich\"%'") or 0
    bericht.pruefe(
        "Justizportal", "gut",
        f"eingeschaltet, {mit_portal} Objekt(e) mit Portalseite, "
        f"{geholt} davon geholt, {amtlich} mit amtlich belegtem Feld",
    )


def _pruefe_gemeinden(bericht: Bericht, k: Any) -> None:
    """Prueft das benutzte Verzeichnis - und ob die mitgelieferte Fassung besser ist.

    Die Vorlage in /config/zvg wird bei einem Update ABSICHTLICH nie
    ueberschrieben, damit Nutzeraenderungen erhalten bleiben. Das heisst
    aber auch: wer frueh installiert hat, behaelt die ungepruefte Vorlage
    fuer immer, ohne es zu merken. Genau das faellt hier auf.
    """
    import gemeinden as gemeinden_modul

    benutzt = Path(str(k("ablage.konfig_dir", "."))) / "gemeinden.csv"
    mitgeliefert = Path(__file__).with_name("gemeinden.csv")
    if not benutzt.exists():
        benutzt = mitgeliefert
    if not benutzt.exists():
        bericht.pruefe("Gemeindeverzeichnis", "fehler", "gemeinden.csv nicht gefunden",
                       "B.6 bleibt damit ueberall offen - jedes Objekt geht in die "
                       "Handpruefung.")
        return

    def beschreibe(pfad: Path) -> tuple[int, int, set[str]]:
        verzeichnis = gemeinden_modul.lade(pfad)
        belegte = sum(1 for g in verzeichnis.eintraege if g.ist_belegt)
        staende = {g.stand for g in verzeichnis.eintraege if g.stand}
        return len(verzeichnis), belegte, staende

    anzahl, belegte, staende = beschreibe(benutzt)
    stand = ", ".join(sorted(staende)) or "ohne Stand"

    if belegte == anzahl and anzahl > 100:
        bericht.pruefe("Gemeindeverzeichnis", "gut",
                       f"{benutzt}: {anzahl} Gemeinden, alle belegt, Stand {stand}")
        return

    rat = ("Ungepruefte Werte gelten als nicht belegt. Amtliches Verzeichnis "
           "mit `python3 gemeinden_import.py <GV100AD-Datei>` erzeugen.")

    # Ist die mitgelieferte Fassung besser als die benutzte?
    if mitgeliefert.exists() and mitgeliefert.resolve() != benutzt.resolve():
        m_anzahl, m_belegte, m_staende = beschreibe(mitgeliefert)
        if m_belegte > belegte:
            rat = (
                f"Die MITGELIEFERTE Fassung ist besser: {m_anzahl} Gemeinden, "
                f"{m_belegte} belegt, Stand {', '.join(sorted(m_staende)) or '?'}. "
                f"Deine Fassung unter {benutzt} wird bei einem Update absichtlich "
                "nicht ueberschrieben. Einspielen mit dem Knopf unter 'Läufe' "
                f"oder von Hand: cp {mitgeliefert} {benutzt}"
            )

    bericht.pruefe("Gemeindeverzeichnis", "warnung",
                   f"{benutzt}: {anzahl} Gemeinden, davon {belegte} belegt", rat)


# ---------------------------------------------------------------------------
#  Zahlenteil
# ---------------------------------------------------------------------------


def _zahlen(ablage: Any) -> str:
    zeilen = ["| Tabelle | Zeilen |", "|---|---:|"]
    for tabelle in ("objekt", "bewertung", "ablehnung", "aufgabe", "termin",
                    "referenz_miete", "referenz_hausgeld", "dokument",
                    "entscheidung", "regelstand", "lauf", "gutachten_feld"):
        try:
            anzahl = ablage.wert(f"SELECT count(*) FROM {tabelle}")
        except Exception:                       # noqa: BLE001
            anzahl = "—"
        zeilen.append(f"| {tabelle} | {anzahl} |")
    return "\n".join(zeilen)


def _portallage(k: Any, ablage: Any) -> str:
    """Was die amtliche Quelle beigetragen hat."""
    if not k("sweep.quellen.zvgportal.aktiv", False):
        return ("_Abgeschaltet._ Die amtliche Quelle ist der Weg zu Termin mit "
                "Uhrzeit, Grundbuchangaben und der Objektbeschreibung des "
                "Gerichts. Vor dem Einschalten robots.txt pruefen:\n\n"
                "```\npython3 erkunde_portal.py --land sachsen-anhalt\n```\n\n"
                "Untersagt robots.txt den Zugriff, bleibt die Anbindung aus "
                "(Paragraph 13). Den Bericht des Werkzeugs bitte mitschicken.")

    zeile = ablage.eine(
        "SELECT roh_felder, beginn FROM lauf WHERE roh_felder LIKE '%portal%'"
        " ORDER BY id DESC LIMIT 1")
    zahlen = {}
    if zeile is not None:
        try:
            zahlen = (json.loads(zeile["roh_felder"] or "{}") or {}).get("portal") or {}
        except json.JSONDecodeError:
            zahlen = {}

    mit_portal = ablage.wert(
        "SELECT count(*) FROM objekt WHERE portal_url IS NOT NULL"
        "   AND portal_url <> ''") or 0
    geholt = ablage.wert(
        "SELECT count(*) FROM objekt WHERE portal_geholt_am IS NOT NULL") or 0
    mit_uhrzeit = ablage.wert(
        "SELECT count(*) FROM termin WHERE uhrzeit IS NOT NULL AND uhrzeit <> ''") or 0

    teile = [
        f"- Im letzten Lauf gesichtet: **{zahlen.get('verfahren', 0)}** Verfahren, "
        f"davon neu: {zahlen.get('neu', 0)}",
        f"- Objekte mit Portalseite: **{mit_portal}**, davon Detailseite geholt: {geholt}",
        f"- Termine mit Uhrzeit: **{mit_uhrzeit}** — die fuehrt nur die amtliche Quelle",
    ]
    if mit_portal and not geholt:
        teile.append("- **Noch keine Detailseite geholt.** Dort steht die "
                     "Objektbeschreibung des Gerichts und dort haengen die Gutachten.")
    return "\n".join(teile)


def _status(ablage: Any) -> str:
    zeilen = ablage.alle(
        "SELECT b.status, count(*) AS anzahl FROM bewertung b"
        " WHERE b.id = (SELECT max(id) FROM bewertung WHERE objekt_id = b.objekt_id)"
        " GROUP BY b.status ORDER BY anzahl DESC"
    )
    if not zeilen:
        return "_Noch keine Bewertungen._"
    teile = ["| Status | Objekte |", "|---|---:|"]
    teile += [f"| {z['status']} | {z['anzahl']} |" for z in zeilen]
    return "\n".join(teile)


def _ablehnungsgruende(ablage: Any) -> str:
    zeilen = ablage.alle(
        "SELECT regel, count(*) AS anzahl FROM ablehnung"
        " GROUP BY regel ORDER BY anzahl DESC LIMIT 15"
    )
    if not zeilen:
        return "_Keine Ablehnungen._"
    teile = ["| Regel | Ablehnungen |", "|---|---:|"]
    teile += [f"| {z['regel']} | {z['anzahl']} |" for z in zeilen]
    return "\n".join(teile)


def _offene_tatsachen(ablage: Any) -> str:
    """Was am haeufigsten fehlt - das sagt, wo die Anwendung blind ist."""
    zaehler: collections.Counter[str] = collections.Counter()
    for zeile in ablage.alle(
        "SELECT b.fehlend FROM bewertung b"
        " WHERE b.id = (SELECT max(id) FROM bewertung WHERE objekt_id = b.objekt_id)"
    ):
        try:
            for eintrag in json.loads(zeile["fehlend"] or "[]"):
                zaehler[str(eintrag)] += 1
        except json.JSONDecodeError:
            continue
    if not zaehler:
        return "_Nichts offen._"
    teile = ["| Offene Tatsache | Objekte |", "|---|---:|"]
    teile += [f"| {name} | {anzahl} |" for name, anzahl in zaehler.most_common(15)]
    return "\n".join(teile)


def _feldabdeckung(ablage: Any) -> str:
    """Wie viele Objekte haben welches Feld?

    Das ist der schnellste Weg zu der Frage, warum eine Regel bei allen
    Objekten offen bleibt: fehlt das Feld ueberall, liegt es am Parser oder
    an der Quelle - nicht am Regelwerk.
    """
    gesamt = ablage.wert("SELECT count(*) FROM objekt") or 0
    if not gesamt:
        return "_Keine Objekte._"

    felder = ("aktenzeichen", "ort", "plz", "strasse", "objektart", "gericht", "url",
              "verkehrswert", "flaeche", "wohnungseigentum", "mea", "baujahr",
              "sanierungsjahr", "denkmal", "innenbesichtigung", "vermietet",
              "energieklasse", "ist_miete", "hausgeld", "bog_instandsetzung",
              "vervielfaeltiger", "abt_ii", "einwohner", "aufgehoben", "pdf_links")
    ausdruck = ", ".join(
        f"sum(CASE WHEN {feld} IS NULL OR {feld} = '' OR {feld} = '[]' THEN 0 ELSE 1 END)"
        f" AS \"{feld}\"" for feld in felder
    )
    zeile = ablage.eine(f"SELECT {ausdruck} FROM objekt")

    teile = [f"Von **{gesamt}** Objekten haben:", "",
             "| Feld | belegt | Anteil | |", "|---|---:|---:|---|"]
    for feld in felder:
        anzahl = zeile[feld] or 0
        anteil = anzahl / gesamt
        balken = "█" * round(anteil * 12) + "·" * (12 - round(anteil * 12))
        merker = " **← fehlt ganz**" if anzahl == 0 else ""
        teile.append(f"| {feld} | {anzahl} | {anteil:.0%} | `{balken}`{merker} |")

    # Wohnungseigentum steht selten als eigenes Feld da, laesst sich aber aus
    # der Objektart erschliessen - und genau so rechnet die Anwendung. Ohne
    # diese Zeile sieht die Abdeckung schlechter aus, als die Rechnung ist.
    teile.append(_abgeleitetes_wohnungseigentum(ablage, gesamt))
    return "\n".join(teile)


def _abgeleitetes_wohnungseigentum(ablage: Any, gesamt: int) -> str:
    from regeln import wohnungseigentum_aus

    bekannt = sum(
        1 for z in ablage.alle("SELECT wohnungseigentum, objektart FROM objekt")
        if wohnungseigentum_aus(z["wohnungseigentum"], z["objektart"]) is not None
    )
    anteil = bekannt / gesamt if gesamt else 0.0
    balken = "█" * round(anteil * 12) + "·" * (12 - round(anteil * 12))
    return (f"| wohnungseigentum *(aus der Objektart erschlossen)* | {bekannt} | "
            f"{anteil:.0%} | `{balken}` |")


def _streuung(ablage: Any) -> str:
    """Streuen die gerechneten Werte ueberhaupt?

    Anlass: im ersten Betriebsbericht stand fuer alle 791 Objekte dasselbe
    Hoechstgebot. Die Bewertung lief korrekt - ihr fehlten nur die
    Eingaben, und ohne sie faellt jede abgeleitete Groesse auf denselben
    Wert zusammen. Ein Rechenwert ohne Streuung ist entweder eine
    Konstante oder ein Hinweis auf fehlende Daten. Beides gehoert gesagt.
    """
    gesamt = ablage.wert(
        "SELECT count(*) FROM bewertung b"
        " WHERE b.id = (SELECT max(id) FROM bewertung WHERE objekt_id = b.objekt_id)"
    ) or 0
    if not gesamt:
        return "_Keine Bewertungen._"

    groessen = (
        ("hoechstgebot", "Höchstgebot", 0),
        ("gik", "Gesamtinvestition", 0),
        ("rendite", "Rendite", 4),
        ("b", "Bewirtschaftungsquote", 3),
        ("b_gerechnet", "b gerechnet", 3),
        ("sanierungspuffer", "Sanierungspuffer", 0),
        ("jahreskaltmiete", "Jahreskaltmiete", 0),
        ("bodenmiete", "Bodenmiete", 2),
        ("mindestgebot_5_10", "Mindestgebot 5/10", 0),
    )
    teile = [f"Über **{gesamt}** Objekte, jeweils die jüngste Bewertung:", "",
             "| Größe | mit Wert | verschieden | kleinster | größter | |",
             "|---|---:|---:|---:|---:|---|"]

    for spalte, name, stellen in groessen:
        zeile = ablage.eine(
            f"SELECT count({spalte}) AS mit_wert, count(DISTINCT {spalte}) AS verschieden,"
            f"       min({spalte}) AS klein, max({spalte}) AS gross"
            "  FROM bewertung b"
            " WHERE b.id = (SELECT max(id) FROM bewertung WHERE objekt_id = b.objekt_id)"
        )
        mit_wert = zeile["mit_wert"] or 0
        verschieden = zeile["verschieden"] or 0

        if mit_wert == 0:
            merker = " **← nirgends gerechnet**"
            klein = gross = "—"
        elif verschieden == 1:
            merker = " **← überall derselbe Wert**"
            klein = gross = f"{zeile['klein']:.{stellen}f}"
        else:
            merker = ""
            klein = f"{zeile['klein']:.{stellen}f}"
            gross = f"{zeile['gross']:.{stellen}f}"
        teile.append(f"| {name} | {mit_wert} | {verschieden} | {klein} | {gross} |{merker}|")

    # Ein fehlendes Hoechstgebot hat zwei ganz verschiedene Gruende, und die
    # Zeile oben zeigt nur die Summe.
    kein_gebot = ablage.wert(
        "SELECT count(*) FROM bewertung b JOIN objekt o ON o.id = b.objekt_id"
        " WHERE b.id = (SELECT max(id) FROM bewertung WHERE objekt_id = b.objekt_id)"
        "   AND b.hoechstgebot IS NULL AND o.verkehrswert IS NOT NULL") or 0
    if kein_gebot:
        teile += ["", f"Bei **{kein_gebot}** Objekt(en) ist gerechnet worden und das "
                      "Ergebnis lautet: **kein Gebot möglich** — Sanierungspuffer und "
                      "Hausgeldvorrecht übersteigen zusammen schon die Kassengrenze. "
                      "Das ist etwas anderes als ein fehlender Verkehrswert."]

    stumpf = [name for spalte, name, _ in groessen
              if (ablage.wert(
                  f"SELECT count({spalte}) FROM bewertung b"
                  " WHERE b.id = (SELECT max(id) FROM bewertung WHERE objekt_id = b.objekt_id)"
              ) or 0) == 0]
    if stumpf:
        teile += ["", f"**{len(stumpf)} Größe(n) werden nirgends gerechnet:** "
                      f"{', '.join(stumpf)}.", "",
                  "Das ist kein Fehler der Rechnung, sondern fehlende Eingaben — siehe",
                  "*Feldabdeckung*. Ohne Ist-Miete gibt es keine Rendite, ohne Wohnfläche",
                  "keine Bodenmiete, ohne Hausgeld nur die pauschale",
                  "Bewirtschaftungsquote. Geschätzt wird nichts."]
    return "\n".join(teile)


#: Wie die erkannten Dokumentarten im Bericht heissen.
ARTNAMEN: dict[str, str] = {
    "verkehrswertgutachten": "Verkehrswertgutachten",
    "terminsbestimmung": "Terminsbestimmung des Gerichts",
    "expose": "Exposé",
    "unbekannt": "ohne erkennbares Kennzeichen",
    "ungeprueft": "noch nicht gelesen",
    "dossier": "Dossier (selbst erzeugt)",
}


def _stumme_gutachten(ablage: Any, anzahl: int = 5) -> list[str]:
    """Verkehrswertgutachten, aus denen keine einzige Zahl kam.

    Aus den zwei vorliegenden Vollgutachten holt der Leser 5 und 10 Felder,
    darunter beide Male die Instandsetzungskosten. Kommt aus einem als
    Gutachten erkannten PDF gar nichts, greift entweder ein Muster nicht
    oder es ist nur das Deckblatt. Seitenzahl und Textmenge sagen, welches
    von beidem - und ohne diese Zeile faellt der Fall gar nicht auf.
    """
    zeilen = ablage.alle(
        "SELECT d.pfad, d.seiten, d.textebene, o.aktenzeichen"
        "  FROM dokument d LEFT JOIN objekt o ON o.id = d.objekt_id"
        " WHERE d.art = 'verkehrswertgutachten'"
        "   AND NOT EXISTS (SELECT 1 FROM gutachten_feld g"
        "                    WHERE g.dokument_id = d.id)"
        f" ORDER BY d.id DESC LIMIT {int(anzahl)}"
    )
    if not zeilen:
        return []
    teile = ["", f"**{len(zeilen)} als Verkehrswertgutachten erkannte Datei(en) "
                 "lieferten keine einzige Zahl:**", ""]
    for z in zeilen:
        name = str(z["pfad"] or "").rsplit("/", 1)[-1]
        textebene = "ohne Textebene" if z["textebene"] == 0 else "mit Textebene"
        teile.append(f"- `{z['aktenzeichen'] or '?'}` · {name} — "
                     f"{z['seiten'] or '?'} Seiten, {textebene}")
    teile += ["", "Aus den beiden vorliegenden Vollgutachten holt der Leser 5 und 10 "
                  "Felder. Kommt aus einer solchen Datei gar nichts, lohnt ein Blick "
                  "hinein: liegt sie unter `/share/zvg/gutachten/`."]
    return teile


def _verworfene_felder(ablage: Any) -> list[str]:
    """Felder, die der Leser gefunden und wieder verworfen hat.

    Ein verworfenes Feld ist etwas ganz anderes als ein nicht gefundenes:
    der Wert stand da, aber sein Zitat war im Text nicht auffindbar oder er
    lag ausserhalb der Plausibilitaetsgrenzen. Wird das nicht getrennt
    gezaehlt, sieht ein zu enges Muster aus wie eine leere Quelle.
    """
    zeile = ablage.eine(
        "SELECT roh_felder FROM lauf WHERE roh_felder LIKE '%anreicherung%'"
        " ORDER BY id DESC LIMIT 1")
    if zeile is None:
        return []
    try:
        daten = (json.loads(zeile["roh_felder"] or "{}") or {}).get("anreicherung") or {}
    except json.JSONDecodeError:
        return []
    verworfen = int(daten.get("felder_verworfen") or 0)
    if not verworfen:
        return []
    return ["", f"Im letzten Lauf wurden **{verworfen} Feld(er) wieder verworfen** — "
                "der Wert stand da, aber sein wörtliches Zitat war im Text nicht "
                "auffindbar oder der Wert lag außerhalb der Plausibilitätsgrenzen "
                "aus `[gutachten.grenzen]`. Ein falscher Wert ist schlimmer als "
                "gar keiner (Grundsatz 2)."]


def _felder_je_herkunft(ablage: Any) -> list[str]:
    """Woher die gelesenen Felder kommen: aus einer Datei oder aus dem Zitat.

    Das Zitat der Detailseite kostet keinen PDF-Abruf. Traegt es viel, ist
    das der billigste Weg zu Flaeche, Miete und Hausgeld; traegt es nichts,
    fuehrt nur die Akteneinsicht weiter.
    """
    aus_datei = ablage.wert(
        "SELECT count(*) FROM gutachten_feld WHERE dokument_id IS NOT NULL") or 0
    aus_zitat = ablage.wert(
        "SELECT count(*) FROM gutachten_feld WHERE dokument_id IS NULL") or 0
    if not (aus_datei or aus_zitat):
        return []
    return [f"  - davon aus einer Datei: {aus_datei}, aus dem Zitat der "
            f"Detailseite: {aus_zitat}"]


def _dokumentarten(ablage: Any) -> list[str]:
    """Was in den abgelegten Dateien ueberhaupt drinsteht.

    Das ist die Antwort auf 'warum liefert die Anreicherung so wenig'. Die
    frei angehaengten Dateien sind fast immer die Terminsbestimmung, nicht
    das Verkehrswertgutachten - Hausgeld und Ist-Miete stehen dort einfach
    nicht. Ohne diese Aufteilung sieht es nach einem Fehler des Lesers aus.
    """
    zeilen = ablage.alle(
        "SELECT art, count(*) AS anzahl FROM dokument GROUP BY art ORDER BY anzahl DESC")
    if not zeilen:
        return []
    teile = ["", "**Was in den Dateien steht:**", "", "| Art | Dateien |", "|---|---:|"]
    teile += [f"| {ARTNAMEN.get(str(z['art']), str(z['art']))} | {z['anzahl']} |"
              for z in zeilen]
    ohne_text = ablage.wert(
        "SELECT count(*) FROM dokument WHERE textebene = 0") or 0
    if ohne_text:
        teile += ["", f"**{ohne_text} Datei(en) haben keine Textebene** — reine Bilder. "
                      "Die Suchmuster können darauf nicht greifen. Ohne eingeschaltetes "
                      "Sprachmodell (`[llm] aktiv`) ist daraus nichts zu lesen; mit ihm "
                      "wird das PDF an die Anthropic-API übertragen."]

    gutachten = sum(int(z["anzahl"]) for z in zeilen
                    if str(z["art"]) == "verkehrswertgutachten")
    if not gutachten:
        teile += ["", "**Kein einziges Verkehrswertgutachten dabei.** Das ist kein Fehler "
                      "der Anwendung, sondern die Lage: das Gutachten liegt beim "
                      "Amtsgericht aus. Hausgeld, Abteilung II und die WEG-Protokolle "
                      "kommen deshalb weiter nur über die Akteneinsicht."]
    return teile


def _fundstellen(ablage: Any, anzahl: int = 6) -> list[str]:
    """Die Zitate hinter den gelesenen Feldern - zum Gegenlesen.

    Eine Zahl ohne ihre Fundstelle laesst sich nicht pruefen. Gerade bei
    Flaeche und Miete ist die Verwechslungsgefahr gross (Wohnflaeche gegen
    Grundstuecksflaeche, Jahresmiete gegen Vervielfaeltiger).
    """
    zeilen = ablage.alle(
        "SELECT g.feld, g.wert, g.zitat, o.aktenzeichen"
        "  FROM gutachten_feld g LEFT JOIN objekt o ON o.id = g.objekt_id"
        " WHERE g.feld IN ('flaeche','ist_miete_jahr','hausgeld_monat',"
        "                  'bog_instandsetzung','vervielfaeltiger')"
        f" ORDER BY g.id DESC LIMIT {int(anzahl)}"
    )
    if not zeilen:
        return []
    teile = ["", "**Fundstellen der gelesenen Zahlen** (zum Gegenlesen):", ""]
    for z in zeilen:
        zitat = " ".join(str(z["zitat"] or "").split())[:160].replace("|", "\\|")
        teile.append(f"- `{z['aktenzeichen'] or '?'}` · **{z['feld']} = {z['wert']}** "
                     f"— „{zitat}“")
    return teile


def _anreicherung(ablage: Any) -> str:
    """Wie weit die Anreicherung ueber Detailseiten und Gutachten gediehen ist.

    Die Trefferliste fuehrt weder Flaeche noch Miete noch Hausgeld - die
    kommen nur von hier. Bleibt dieser Abschnitt leer, ist das der Grund,
    warum Rendite und Bodenmiete nirgends gerechnet werden.
    """
    gesamt = ablage.wert("SELECT count(*) FROM objekt") or 0
    if not gesamt:
        return "_Keine Objekte._"

    detail = ablage.wert(
        "SELECT count(*) FROM objekt WHERE detail_geholt_am IS NOT NULL") or 0
    gutachten = ablage.wert(
        "SELECT count(*) FROM objekt WHERE gutachten_geholt_am IS NOT NULL") or 0
    mit_pdf = ablage.wert(
        "SELECT count(*) FROM objekt WHERE pdf_links IS NOT NULL"
        "   AND pdf_links <> '[]' AND pdf_links <> ''") or 0
    dateien = ablage.wert("SELECT count(*) FROM dokument") or 0
    felder = ablage.wert("SELECT count(*) FROM gutachten_feld") or 0

    teile = [
        f"- Detailseite geholt: **{detail}** von {gesamt}",
        f"- mit Dateiverweis: **{mit_pdf}**",
        f"- Datei ausgewertet bei: **{gutachten}** Objekt(en), {dateien} Datei(en) abgelegt",
        f"- Felder aus Dokumenten und Zitaten: **{felder}**",
    ]
    teile += _felder_je_herkunft(ablage)
    teile += _dokumentarten(ablage)
    teile += _stumme_gutachten(ablage)
    teile += _verworfene_felder(ablage)

    if felder:
        zeilen = ablage.alle(
            "SELECT feld, count(*) AS anzahl,"
            "       sum(CASE WHEN zitat_geprueft THEN 1 ELSE 0 END) AS geprueft,"
            "       sum(CASE WHEN weg = 'modell' THEN 1 ELSE 0 END) AS vom_modell"
            "  FROM gutachten_feld GROUP BY feld ORDER BY anzahl DESC LIMIT 25"
        )
        teile += ["", "| Feld | gefunden | Zitat geprüft | vom Modell |",
                  "|---|---:|---:|---:|"]
        teile += [f"| {z['feld']} | {z['anzahl']} | {z['geprueft']} | {z['vom_modell']} |"
                  for z in zeilen]
        teile += _fundstellen(ablage)
    elif detail == 0:
        teile += ["", "**Es wurde noch keine Detailseite geholt.** Ohne sie gibt es keine "
                      "Dateiverweise, ohne die kein Gutachten und ohne das keine Fläche, "
                      "keine Miete und kein Hausgeld. Einzuschalten in config.toml unter "
                      "`[sweep.detail] aktiv`."]
    elif mit_pdf == 0:
        teile += ["", "**Keine der geholten Detailseiten führte einen Dateiverweis.** "
                      "Entweder hängt an diesen Objekten kein Gutachten, oder die Seite "
                      "führt die Dateien anders, als der Parser sie sucht."]
    return "\n".join(teile)


def _laender(ablage: Any) -> str:
    zeilen = ablage.alle(
        "SELECT land, count(*) AS anzahl, max(gesehen_am) AS zuletzt,"
        "       sum(CASE WHEN verkehrswert IS NULL THEN 1 ELSE 0 END) AS ohne_vw,"
        "       sum(CASE WHEN ort IS NULL THEN 1 ELSE 0 END) AS ohne_ort"
        "  FROM objekt GROUP BY land ORDER BY anzahl DESC"
    )
    if not zeilen:
        return "_Keine Objekte._"
    teile = ["| Land | Objekte | ohne Verkehrswert | ohne Ort | zuletzt gesehen |",
             "|---|---:|---:|---:|---|"]
    for z in zeilen:
        teile.append(f"| {z['land']} | {z['anzahl']} | {z['ohne_vw']} | {z['ohne_ort']} | "
                     f"{str(z['zuletzt'] or '')[:16]} |")
    return "\n".join(teile)


def _ungelesene_schluessel(schluessel: dict[str, int]) -> list[str]:
    """Schluessel der Quelle, fuer die der Parser keinen Aliasnamen kennt.

    Das ist die einzige Stelle, an der sich aus der Ferne sagen laesst, ob ein
    leeres Feld an der Quelle liegt oder an FELD_ALIASE in parse.py. Steht ein
    brauchbarer Name in dieser Liste, ist es ein Fehler des Parsers.
    """
    if not schluessel:
        return []
    import parse

    bekannt = {name.lower() for namen in parse.FELD_ALIASE.values() for name in namen}
    # Schluessel, die ausdruecklich nicht gelesen werden sollen (Paragraph 13:
    # keine Premium-Inhalte) oder die nichts ueber das Objekt sagen.
    ohne_belang = {"is_new", "database_insert_date", "id", "premium_content_preis",
                   "image_download_urls", "video_link", "koordinaten"}
    offen = sorted(
        (name, anzahl) for name, anzahl in schluessel.items()
        if name.lower() not in bekannt and name.lower() not in ohne_belang
    )
    if not offen:
        return []
    teile = ["", "**Schlüssel, die die Quelle führt und die niemand liest:**", "",
             "| Schlüssel | Vorkommen |", "|---|---:|"]
    teile += [f"| `{name}` | {anzahl} |" for name, anzahl in offen]
    teile += ["", "Steht hier ein Name, der zu einem der obigen Felder gehört, fehlt "
                  "er in `FELD_ALIASE` in `parse.py` — das ist ein Fehler des Parsers, "
                  "nicht der Quelle."]
    return teile


def _quellfelder(ablage: Any) -> str:
    """Welche Schluessel die Trefferliste fuehrt - und welche davon ankamen.

    Bleibt ein Feld bei allen Objekten leer, sagt das hier, woran es liegt:
    Steht der Schluessel in der Liste, kennt der Parser nur seinen Namen
    nicht (FELD_ALIASE in parse.py ergaenzen). Steht er nicht darin, liefert
    die Quelle ihn schlicht nicht.
    """
    zeile = ablage.eine(
        "SELECT roh_felder, beginn FROM lauf"
        " WHERE roh_felder IS NOT NULL AND roh_felder <> '' AND roh_felder <> '{}'"
        " ORDER BY id DESC LIMIT 1"
    )
    if zeile is None:
        return ("_Noch kein Lauf hat Quellfelder mitgeschrieben._ Diese Angabe "
                "entsteht ab dem nächsten Lauf.")
    try:
        daten = json.loads(zeile["roh_felder"] or "{}")
    except json.JSONDecodeError:
        return "_Die mitgeschriebenen Quellfelder sind unlesbar._"

    schluessel = daten.get("schluessel") or {}
    belegt = daten.get("belegt") or {}
    gesichtet = daten.get("gesichtet") or 0

    teile = [f"Aus dem Lauf vom {str(zeile['beginn'])[:19]}, {gesichtet} Objekte.", ""]

    if schluessel:
        teile += ["**Schlüssel, die die Quelle führt** (wie oft gesehen):", "",
                  "| Schlüssel | Vorkommen |", "|---|---:|"]
        teile += [f"| `{name}` | {anzahl} |" for name, anzahl in
                  sorted(schluessel.items(), key=lambda paar: -paar[1])]
    else:
        teile.append("_Die Quelle lieferte kein JSON – der Parser lief auf der "
                     "HTML-Rückfallebene._")

    ungenutzt = daten.get("ungenutzt") or {}
    beispiele = daten.get("beispiele") or {}
    verworfen = daten.get("verworfen") or {}

    # Welche Felder die Trefferliste ueberhaupt fuehren KANN. Was hier nicht
    # steht, kommt erst von der Detailseite oder aus dem Gutachten - "kam nie
    # an" waere dort eine falsche Anklage.
    aus_der_liste = ("aktenzeichen", "ort", "plz", "strasse", "objektart",
                     "verkehrswert", "termin", "gericht", "url")
    spaeter = {"flaeche": "erst aus dem Gutachten",
               "pdf_links": "erst von der Detailseite"}

    teile += ["", "**Davon beim Objekt angekommen:**", "",
              "| Feld | belegt | Befund |", "|---|---:|---|"]
    for feld in aus_der_liste:
        anzahl = belegt.get(feld, 0)
        offen = ungenutzt.get(feld, 0)
        # Drei verschiedene Befunde, die sich nicht verwechseln duerfen:
        #   angekommen | Schluessel da, Wert unbrauchbar | gar kein Schluessel
        teilbefunde: list[str] = []
        if offen:
            muster = "; ".join(f"`{b}`" for b in (beispiele.get(feld) or [])[:3])
            teilbefunde.append(
                f"**{offen}× nicht verwertbar**" + (f" — {muster}" if muster else ""))
        ohne_schluessel = max(0, int(gesichtet) - anzahl - offen)
        if ohne_schluessel:
            teilbefunde.append(f"{ohne_schluessel}× führt die Quelle keinen "
                               f"gelesenen Schlüssel")
        teile.append(f"| {feld} | {anzahl} | {' · '.join(teilbefunde)} |")

    for feld, woher in spaeter.items():
        anzahl = belegt.get(feld, 0)
        teile.append(f"| {feld} | {anzahl} | die Trefferliste führt das nicht — {woher} |")

    teile += _ungelesene_schluessel(schluessel)

    if verworfen:
        gesamt_verworfen = sum(int(v) for v in verworfen.values())
        teile += ["", f"**{gesamt_verworfen} Eintrag/Einträge wurden kein eigenes "
                      f"Objekt:**", ""]
        teile += [f"- {grund}: {anzahl}" for grund, anzahl in sorted(verworfen.items())]
        teile += ["", "Das erklärt den Abstand zwischen *gesichtet* und der Zahl der "
                      "Objekte. Mehrere Lose unter einem Aktenzeichen sind zulässig — "
                      "die Anwendung führt sie derzeit als **ein** Objekt."]
    return "\n".join(teile)


def _laeufe(ablage: Any, anzahl: int = 10) -> str:
    zeilen = ablage.alle(f"SELECT * FROM lauf ORDER BY id DESC LIMIT {int(anzahl)}")
    if not zeilen:
        return "_Noch kein Lauf._"
    teile = ["| Beginn | Status | Gesichtet | Neu | Treffer | Dauer | Meldung |",
             "|---|---|---:|---:|---:|---:|---|"]
    for z in zeilen:
        meldung = verdecke(str(z["meldung"] or ""))[:160].replace("|", "\\|")
        dauer = f"{z['dauer']:.1f} s" if z["dauer"] else "—"
        teile.append(
            f"| {str(z['beginn'])[:19]} | {z['status']} | {z['gesichtet']} | "
            f"{z['neu']} | {z['treffer']} | {dauer} | {meldung} |"
        )
    return "\n".join(teile)


def _aufgabenlage(ablage: Any) -> str:
    heute = date.today().isoformat()
    offen = ablage.wert("SELECT count(*) FROM aufgabe WHERE status = 'offen'") or 0
    ueberfaellig = ablage.wert(
        "SELECT count(*) FROM aufgabe WHERE status = 'offen' AND faellig < ?", heute) or 0
    erledigt = ablage.wert("SELECT count(*) FROM aufgabe WHERE status = 'erledigt'") or 0
    verfallen = ablage.wert("SELECT count(*) FROM aufgabe WHERE status = 'verfallen'") or 0
    # Die naechste Frist, die noch vor einem liegt. Die aelteste offene waere
    # bei ueberfaelligen Aufgaben ein Datum aus der Vergangenheit - das als
    # "naechste Frist" auszugeben, ist irrefuehrend.
    naechste = ablage.eine(
        "SELECT faellig, titel FROM aufgabe WHERE status = 'offen'"
        "   AND faellig IS NOT NULL AND faellig >= ? ORDER BY faellig LIMIT 1", heute)
    aeltste = ablage.eine(
        "SELECT faellig, titel FROM aufgabe WHERE status = 'offen'"
        "   AND faellig IS NOT NULL AND faellig < ? ORDER BY faellig LIMIT 1", heute)
    zeilen = [f"- offen: **{offen}**, davon ueberfaellig: **{ueberfaellig}**",
              f"- erledigt: {erledigt}, verfallen: {verfallen}"]
    if naechste:
        zeilen.append(f"- naechste Frist: {naechste['faellig']} — {naechste['titel']}")
    else:
        zeilen.append("- naechste Frist: keine, die noch vor einem liegt")
    if aeltste:
        zeilen.append(f"- aelteste ueberfaellige: {aeltste['faellig']} — {aeltste['titel']}")
    if verfallen:
        zeilen.append("- *Verfallen* heisst: der Termin ist vorbei oder wurde aufgehoben. "
                      "Die Aufgabe bleibt nachlesbar und lebt wieder auf, wenn ein neuer "
                      "Termin angesetzt wird.")
    return "\n".join(zeilen)


def _referenzlage(ablage: Any) -> str:
    zeilen = []
    for tabelle, name in (("referenz_miete", "Mieten"), ("referenz_hausgeld", "Hausgeld")):
        gesamt = ablage.wert(f"SELECT count(*) FROM {tabelle}") or 0
        belegt = ablage.wert(f"SELECT count(*) FROM {tabelle} WHERE ist_belegt = 1") or 0
        zeilen.append(f"- {name}: {gesamt} Eintraege, davon {belegt} belegt")

    landeswerte = ablage.wert(
        "SELECT count(*) FROM referenz_miete WHERE ebene = 'land'") or 0
    if landeswerte:
        zeilen.append(f"- davon {landeswerte} Landeswert(e). Ein Landeswert gilt fuer "
                      "jeden Ort des Landes ohne eigenen Eintrag und wird im Befund "
                      "als *Landeswert, NICHT ortsscharf* gekennzeichnet.")
    if all("0 Eintraege" in z for z in zeilen[:2]):
        zeilen.append("- **Ohne belegte Marktuntergrenze bleibt B.9a ueberall offen.** "
                      "Es wird nichts geschaetzt.")
        zeilen.append("- Fuenf Zeilen genuegen, damit B.9a ueberhaupt rechnet: unter "
                      "*Referenzwerte* gibt es ein Formular fuer den unteren Rand je "
                      "Bundesland. Ein ortsscharfer Wert schlaegt ihn jederzeit.")
    return "\n".join(zeilen)


def _regelstaende(ablage: Any) -> str:
    zeilen = ablage.alle("SELECT * FROM regelstand ORDER BY id DESC LIMIT 5")
    if not zeilen:
        return "_Kein Regelstand erfasst._"
    teile = ["| Nr. | Datum | Pruefsumme | Begründung | Was sich geändert hat |",
             "|---:|---|---|---|---|"]
    for z in zeilen:
        # Die Begruendung traegt der Nutzer ein, die Aenderung rechnet die
        # Anwendung aus. Drei Staende mit derselben Begruendung sagen sonst
        # nichts darueber, welche Schwelle verschoben wurde.
        geaendert = str(z["aenderung"] or "—").replace("|", "\\|")[:200]
        teile.append(f"| {z['id']} | {z['datum']} | `{z['datei_hash'][:16]}` | "
                     f"{(z['begruendung'] or '—')[:60]} | {geaendert} |")
    aktuell = zeilen[0]["id"]
    kippend = ablage.kippende_ablehnungen(aktuell)
    if kippend:
        teile.append("")
        teile.append(f"**{len(kippend)} Ablehnung(en) stammen aus einem anderen "
                     "Regelstand und sind neu zu pruefen.**")
    return "\n".join(teile)


def _protokoll(ring: Protokollring, anzahl: int = 25) -> str:
    eintraege = list(ring.eintraege)[-anzahl:]
    if not eintraege:
        return "_Keine Warnungen oder Fehler seit dem Start._"
    teile = []
    for eintrag in reversed(eintraege):
        teile.append(f"- `{eintrag['zeit']}` **{eintrag['stufe']}** "
                     f"{eintrag['quelle']}: {eintrag['text']}")
        if eintrag.get("spur"):
            teile.append(f"  - {eintrag['spur']}")
    return "\n".join(teile)


def _stichprobe(ablage: Any, anzahl: int = 8) -> str:
    """Eine Handvoll Objekte mit ihrem Rechenstand."""
    zeilen = ablage.alle(
        "SELECT o.aktenzeichen, o.land, o.ort, o.objektart, o.verkehrswert, o.flaeche,"
        "       o.ist_miete, o.hausgeld, o.einwohner, o.quelle_je_feld,"
        "       b.status, b.hoechstgebot, b.bindende_grenze, b.rendite, b.b,"
        "       b.bodenmiete, b.traegt_nicht, b.fehlend, o.zustandstext"
        "  FROM objekt o JOIN bewertung b ON b.objekt_id = o.id"
        " WHERE b.id = (SELECT max(id) FROM bewertung WHERE objekt_id = o.id)"
        " ORDER BY CASE b.status WHEN 'treffer' THEN 0 WHEN 'beobachten' THEN 1"
        "          WHEN 'unvollstaendig' THEN 2 ELSE 3 END, b.hoechstgebot DESC"
        f" LIMIT {int(anzahl)}"
    )
    if not zeilen:
        return "_Keine Objekte._"

    teile = []
    for z in zeilen:
        quellen = json.loads(z["quelle_je_feld"] or "{}")
        fehlend = json.loads(z["fehlend"] or "[]")
        teile.append(textwrap.dedent(f"""\
            #### {z['aktenzeichen']} · {z['ort'] or '?'} ({z['land']})

            - Status **{z['status']}**, Hoechstgebot {z['hoechstgebot']}
              (bindend: {z['bindende_grenze']}, traegt: {'nein' if z['traegt_nicht'] else 'ja'})
            - Verkehrswert {z['verkehrswert']}, Flaeche {z['flaeche']},
              Ist-Miete {z['ist_miete']}, Hausgeld {z['hausgeld']},
              Einwohner {z['einwohner']}
            - Rendite {z['rendite']}, b {z['b']}, Bodenmiete {z['bodenmiete']}
            - Herkunft: {', '.join(f'{f}={h}' for f, h in sorted(quellen.items())) or '—'}
            - Offen: {', '.join(fehlend) if fehlend else '—'}
            - Rohtext der Trefferliste: `{verdecke(str(z['zustandstext'] or '—'))[:400]}`"""))
    return "\n\n".join(teile)


def _fassung() -> str:
    """Welcher Stand laeuft hier?"""
    teile = [f"Python {platform.python_version()} auf {platform.system()} "
             f"{platform.machine()}"]
    commit = os.environ.get("ZVG_COMMIT")
    if commit:
        teile.append(f"Add-on-Commit `{commit[:12]}`")
    else:
        try:
            ergebnis = subprocess.run(
                ["git", "-C", str(Path(__file__).parent), "log", "-1",
                 "--pretty=format:%h %aI %s"],
                capture_output=True, text=True, timeout=10)
            if ergebnis.returncode == 0 and ergebnis.stdout.strip():
                teile.append(f"Quellstand `{ergebnis.stdout.strip()[:90]}`")
        except Exception:                       # noqa: BLE001
            pass
    return " · ".join(teile)


# ---------------------------------------------------------------------------
#  Der Bericht
# ---------------------------------------------------------------------------


def _versuche(titel: str, bauen: Any, bericht: Bericht) -> str:
    """Baut einen Abschnitt. Scheitert er, sagt der Bericht das - und laeuft weiter."""
    try:
        return bauen()
    except Exception as fehler:                 # noqa: BLE001
        meldung = f"{type(fehler).__name__}: {fehler}"
        log.warning("Diagnoseabschnitt %r gescheitert: %s", titel, meldung)
        bericht.pruefe(f"Abschnitt {titel}", "fehler", verdecke(meldung)[:200],
                       "Dieser Teil des Berichts fehlt. Der Rest ist brauchbar.")
        return f"_Dieser Abschnitt liess sich nicht bauen: {verdecke(meldung)[:200]}_"


def erzeuge(k: Any, ablage: Any, *, voll: bool = False,
            ring: Protokollring | None = None) -> str:
    """Baut den vollstaendigen Diagnosebericht als Markdown."""
    ring = ring or RING
    bericht = Bericht()

    _pruefe_umgebung(bericht, k)
    _pruefe_konfiguration(bericht, k)
    _pruefe_ablage(bericht, k, ablage)
    _pruefe_anbindungen(bericht, k)
    _pruefe_portal(bericht, k, ablage)
    _pruefe_gemeinden(bericht, k)
    _pruefe_anreicherung(bericht, k)

    teile: list[str] = []
    t = teile.append

    t("# Diagnosebericht ZVG-Assistent")
    t("")
    t(f"Erzeugt am {datetime.now().isoformat(timespec='seconds')}  ")
    t(_fassung())
    t("")

    # --- Kurzfassung zuerst -------------------------------------------------
    if bericht.fehler:
        t(f"## ⚠ {len(bericht.fehler)} Fehler")
        t("")
        for befund in bericht.fehler:
            t(f"- **{befund.name}**: {befund.text}")
            if befund.rat:
                t(f"  - {befund.rat}")
        t("")
    elif bericht.warnungen:
        t(f"## {len(bericht.warnungen)} Hinweis(e), keine Fehler")
        t("")
    else:
        t("## Keine Fehler, keine Hinweise")
        t("")

    # --- Selbstpruefung -----------------------------------------------------
    t("## Selbstprüfung")
    t("")
    t("| | Prüfung | Ergebnis |")
    t("|---|---|---|")
    for befund in bericht.befunde:
        text = befund.text.replace("|", "\\|")
        t(f"| {befund.zeichen} | {befund.name} | {text} |")
    t("")
    raete = [b for b in bericht.befunde if b.rat and b.stand in ("warnung", "fehler")]
    if raete:
        t("**Dazu:**")
        t("")
        for befund in raete:
            t(f"- *{befund.name}*: {befund.rat}")
        t("")

    # --- Zahlen -------------------------------------------------------------
    #
    # Jeder Abschnitt scheitert fuer sich. Ein Diagnosebericht, der an einer
    # kaputten Tabelle abstuerzt, ist nutzlos - gerade dann braucht man ihn.
    for titel, bauen in (
        ("Bestand", lambda: _zahlen(ablage)),
        ("Verteilung je Bundesland", lambda: _laender(ablage)),
        ("Feldabdeckung", lambda: _feldabdeckung(ablage)),
        ("Streuung der Rechenwerte", lambda: _streuung(ablage)),
        ("Anreicherung", lambda: _anreicherung(ablage)),
        ("Was die Quelle liefert", lambda: _quellfelder(ablage)),
        ("Zweite Quelle: Justizportal", lambda: _portallage(k, ablage)),
        ("Status der Objekte", lambda: _status(ablage)),
        ("Ablehnungen nach Regel", lambda: _ablehnungsgruende(ablage)),
        ("Was am häufigsten fehlt", lambda: _offene_tatsachen(ablage)),
        ("Aufgabenlage", lambda: _aufgabenlage(ablage)),
        ("Referenzwerte", lambda: _referenzlage(ablage)),
        ("Regelstände", lambda: _regelstaende(ablage)),
        ("Letzte Läufe", lambda: _laeufe(ablage)),
        ("Warnungen und Fehler seit dem Start", lambda: _protokoll(ring)),
    ):
        t(f"## {titel}")
        t("")
        t(_versuche(titel, bauen, bericht))
        t("")

    if voll:
        t("## Objektstichprobe")
        t("")
        t("Aktenzeichen und Orte sind öffentliche Gerichtsdaten. Trotzdem: vor dem")
        t("Weitergeben selbst darüberschauen.")
        t("")
        t(_versuche("Objektstichprobe", lambda: _stichprobe(ablage), bericht))
        t("")

    t("---")
    t("")
    t("Dieser Bericht enthält **keine** Zugangsschlüssel und keine Tokens — nur den")
    t("Vermerk, ob sie gesetzt sind. Anderes, das wie ein Schlüssel aussieht, ist")
    t("verdeckt. Erzeugt mit `python3 diagnose.py`"
      + (" --voll" if voll else "") + ".")

    # Der Filter sitzt HIER, am Ausgang, und nicht bei den einzelnen
    # Abschnitten. Vorher musste jeder Aufrufer daran denken, und zwei
    # dachten nicht daran: der Regelstandsvergleich gab beide Fassungen
    # eines Schluessels aus config.toml im Klartext aus, die
    # Selbstpruefungstabelle ebenso. Der Bericht verspricht im selben Atemzug
    # das Gegenteil - eine Zusage, die nur haelt, wenn sie an einer Stelle
    # eingeloest wird.
    return verdecke("\n".join(teile))


def main(argumente: list[str] | None = None) -> int:
    zerleger = argparse.ArgumentParser(
        description="Erzeugt einen Diagnosebericht.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    zerleger.add_argument("--konfig", default=None)
    zerleger.add_argument("--datenbank", default=None)
    zerleger.add_argument("--voll", action="store_true",
                          help="mit Objektstichprobe")
    zerleger.add_argument("--datei", default=None, help="in eine Datei schreiben")
    werte = zerleger.parse_args(argumente)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    ring_einhaengen()

    import konfig as konfig_modul
    from db import Ablage, spaltengrenzen

    try:
        k = konfig_modul.lade(werte.konfig)
    except Exception as fehler:                 # noqa: BLE001
        print(f"Die Konfiguration liess sich nicht laden: {fehler}", file=sys.stderr)
        return 2

    ablage = Ablage(werte.datenbank or str(k("ablage.datenbank")),
                    grenzen=spaltengrenzen(k))
    try:
        text = erzeuge(k, ablage, voll=werte.voll)
    finally:
        ablage.schliessen()

    if werte.datei:
        Path(werte.datei).write_text(text, encoding="utf-8")
        print(f"Bericht geschrieben: {werte.datei}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
