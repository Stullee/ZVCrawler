"""Zweite Quelle: das amtliche Justizportal zvg-portal.de.

Warum ueberhaupt eine zweite Quelle: die Trefferliste des ersten Kanals
fuehrt weder Wohnflaeche noch Miete noch Hausgeld, und die frei
angehaengten Dateien sind fast nie das Verkehrswertgutachten. Das
Justizportal ist die AMTLICHE Veroeffentlichung der Terminsbestimmung -
dort steht, was das Gericht selbst bekannt macht: Aktenzeichen, Gericht,
Termin, Verkehrswert, Grundbuchangaben und die Objektbeschreibung. Bei
vielen Gerichten haengt dort auch das Gutachten.

PARAGRAPH 13 GILT HIER GENAUSO UND STRENGER:

  * robots.txt wird VOR dem ersten Abruf geprueft. Untersagt sie den
    Zugriff, bricht der Lauf ab und sagt es. Das erledigt der Abrufer aus
    zvgsweep.py, der auch hier benutzt wird - es gibt keinen zweiten Weg
    ins Netz.
  * Ein Abruf alle 1,5 Sekunden, echter User-Agent mit Kontaktadresse.
  * Nur die oeffentlich zugaengliche Suche und die frei angehaengten
    Dateien. Keine Anmeldung, keine Premium-Inhalte.
  * Alles bleibt lokal.

DIESE ANBINDUNG IST IM AUSLIEFERUNGSZUSTAND ABGESCHALTET.
In config.toml unter [sweep.quellen.zvgportal] steht aktiv = false. Sie
wird erst eingeschaltet, wenn erkunde_portal.py bestaetigt hat, dass
robots.txt den Zugriff erlaubt UND der Parser auf der echten Seite trifft.

Der Parser arbeitet ABSICHTLICH nicht ueber feste Spaltenpositionen,
sondern ueber Beschriftungen im Text ("Aktenzeichen:", "Verkehrswert:").
Eine Tabellenspalte verschiebt sich beim naechsten Umbau der Seite; eine
Beschriftung nicht. Was sich nicht sicher zuordnen laesst, bleibt None -
geraten wird auch hier nicht (Grundsatz 2).
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urljoin

import parse

log = logging.getLogger("zvg.portal")

#: Laendername der Anwendung -> Kuerzel des Portals.
#: Das Portal fuehrt die Laender unter den amtlichen Kfz-Kuerzeln.
LANDKUERZEL: dict[str, str] = {
    "sachsen": "sn",
    "sachsen-anhalt": "st",
    "thueringen": "th",
    "brandenburg": "bb",
    "mecklenburg-vorpommern": "mv",
}


def listen_url(basis: str, land: str, muster: str) -> str | None:
    """Adresse der Trefferliste eines Bundeslandes.

    Das Muster steht in config.toml - aendert das Portal seine Adressen,
    ist das eine Konfigurationsaenderung, kein Codeeingriff.
    """
    kuerzel = LANDKUERZEL.get(land)
    if not kuerzel:
        return None
    return urljoin(basis.rstrip("/") + "/", muster.lstrip("/")).replace(
        "{land}", kuerzel)


def detail_url(basis: str, land: str, kennung: str, muster: str) -> str | None:
    kuerzel = LANDKUERZEL.get(land)
    if not kuerzel or not kennung:
        return None
    return urljoin(basis.rstrip("/") + "/", muster.lstrip("/")).replace(
        "{land}", kuerzel).replace("{id}", str(kennung))


# ===========================================================================
#  Trefferliste
# ===========================================================================

#: Ein Verweis auf eine Detailseite. Daraus kommt die Objektkennung.
MUSTER_DETAILVERWEIS = re.compile(
    r"""href\s*=\s*["']([^"']*?(?:zvg_id|zvgid|id)=(?P<id>\d+)[^"']*)["']""",
    re.IGNORECASE,
)

#: Zeilenweise Zerlegung. Das Portal liefert eine Tabelle; jede Zeile ist
#: ein Verfahren. Ohne die Zerlegung liefen die Muster ueber die ganze
#: Seite und mischten die Verfahren durcheinander.
MUSTER_ZEILE = re.compile(r"<tr\b.*?</tr>", re.IGNORECASE | re.DOTALL)

#: Beschriftete Felder im Text einer Zeile oder Detailseite.
BESCHRIFTUNGEN: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("aktenzeichen", re.compile(
        r"Aktenzeichen\s*:?\s*(?P<wert>[0-9A-Za-z]{1,4}\s*[A-Z]{1,3}\s*[0-9]{1,4}\s*/\s*[0-9]{2,4})",
        re.IGNORECASE)),
    ("gericht", re.compile(
        r"(?:Amtsgericht|Gericht)\s*:?\s*(?P<wert>[A-ZÄÖÜ][\w.\-äöüß ]{2,40})")),
    ("objektart", re.compile(
        r"(?:Objekt(?:art)?|Grundst(?:ü|ue)cksart|Art\s+des\s+Objekt(?:e)?s)\s*:?\s*"
        r"(?P<wert>[^\n<]{3,80})", re.IGNORECASE)),
    ("adresse", re.compile(
        r"(?:Lage|Anschrift|Adresse|Belegenheit)\s*:?\s*(?P<wert>[^\n<]{5,120})",
        re.IGNORECASE)),
)

#: "Verkehrswert: 35.600,00 EUR" - der Betrag ist Pflicht mit Waehrung.
MUSTER_VERKEHRSWERT = re.compile(
    r"(?:Verkehrswert|Wert\s+laut\s+Gutachten|festgesetzter\s+Verkehrswert)"
    r"[^\n\d]{0,40}(?P<betrag>" + parse.PREIS_TEIL + r")\s*(?:€|EUR|Euro)",
    re.IGNORECASE,
)

#: "Termin: 15.10.2026, 08:30 Uhr" - Datum und, wenn vorhanden, Uhrzeit.
MUSTER_TERMIN = re.compile(
    r"(?:Versteigerungstermin|Termin(?:sbestimmung)?|Terminstag)"
    r"[^\n\d]{0,30}(?P<tag>\d{1,2})\.(?P<monat>\d{1,2})\.(?P<jahr>\d{4})"
    r"(?:[^\n\d]{0,10}(?P<stunde>\d{1,2})[:.](?P<minute>\d{2}))?",
    re.IGNORECASE,
)

#: Falle 4: aufgehobene Termine. Das Portal schreibt es in Klartext.
MUSTER_AUFGEHOBEN = re.compile(
    r"(?:aufgehoben|abgesetzt|einstweilen\s+eingestellt|Termin\s+entf(?:ä|ae)llt)",
    re.IGNORECASE,
)


def _feld(text: str, name: str) -> str | None:
    for feldname, muster in BESCHRIFTUNGEN:
        if feldname != name:
            continue
        treffer = muster.search(text)
        if treffer:
            return " ".join(treffer.group("wert").split()).strip(" .,;:-") or None
    return None


def _verkehrswert(text: str, grenzen: tuple[float, float] | None) -> float | None:
    unten, oben = grenzen or parse.VERKEHRSWERT_GRENZEN
    for treffer in MUSTER_VERKEHRSWERT.finditer(text):
        wert = parse.zu_zahl(treffer.group("betrag"))
        if wert is not None and unten <= wert <= oben:
            return wert
    return None


def _termin(text: str) -> tuple[str | None, str]:
    """Termin als ISO-Datum und Uhrzeit. Nicht deutbar -> (None, "")."""
    treffer = MUSTER_TERMIN.search(text)
    if not treffer:
        return None, ""
    try:
        tag, monat, jahr = (int(treffer.group(n)) for n in ("tag", "monat", "jahr"))
        datum = f"{jahr:04d}-{monat:02d}-{tag:02d}"
    except (TypeError, ValueError):
        return None, ""
    uhrzeit = ""
    if treffer.group("stunde") and treffer.group("minute"):
        uhrzeit = f"{int(treffer.group('stunde')):02d}:{int(treffer.group('minute')):02d}"
    return datum, uhrzeit


def parse_liste(html: str, land: str,
                grenzen: tuple[float, float] | None = None) -> list[dict[str, Any]]:
    """Verfahren einer Trefferliste des Justizportals.

    Eine Zeile ohne Aktenzeichen wird uebergangen: ohne Aktenzeichen gibt es
    keinen Schluessel, unter dem sich das Verfahren wiederfinden liesse.
    """
    if not html:
        return []

    gefunden: list[dict[str, Any]] = []
    gesehen: set[str] = set()

    for roh in MUSTER_ZEILE.findall(html):
        text = parse.html_zu_text(roh)
        if not text:
            continue
        az = _feld(text, "aktenzeichen")
        if not az:
            continue
        az = " ".join(az.split())
        if az in gesehen:
            continue
        gesehen.add(az)

        verweis = MUSTER_DETAILVERWEIS.search(roh)
        datum, uhrzeit = _termin(text)
        anschrift = parse.zerlege_anschrift(_feld(text, "adresse"))

        gefunden.append({
            "aktenzeichen": az,
            "land": land,
            "gericht": _feld(text, "gericht"),
            "objektart": _feld(text, "objektart"),
            "verkehrswert": _verkehrswert(text, grenzen),
            "termin": datum,
            "uhrzeit": uhrzeit,
            "ort": anschrift["ort"],
            "plz": anschrift["plz"],
            "strasse": anschrift["strasse"],
            "aufgehoben": True if MUSTER_AUFGEHOBEN.search(text) else None,
            "kennung": verweis.group("id") if verweis else None,
            "url": verweis.group(1) if verweis else None,
            "quelle": "zvgportal",
            "roh": text[:2000],
        })

    if not gefunden:
        log.info("Justizportal %s: keine Zeile mit Aktenzeichen erkannt "
                 "(%d Zeichen HTML)", land, len(html))
    return gefunden


# ===========================================================================
#  Detailseite
# ===========================================================================

#: Dateien, die das Portal frei anhaengt.
MUSTER_ANHANG = re.compile(
    r"""href\s*=\s*["']([^"']+?\.pdf(?:\?[^"']*)?)["']""", re.IGNORECASE)
MUSTER_ANHANG_SKRIPT = re.compile(
    r"""href\s*=\s*["']([^"']*?(?:showAnhang|anhang|datei)[^"']*)["']""",
    re.IGNORECASE)


def parse_detail(html: str, basis_url: str = "",
                 grenzen: tuple[float, float] | None = None) -> dict[str, Any]:
    """Felder und Dateiverweise einer Portal-Detailseite.

    Die Objektbeschreibung des Gerichts ist AMTLICHER Text, kein
    KI-Erzeugnis - anders als bei der ersten Quelle darf sie deshalb
    ausgewertet werden. Die Suchmuster des Gutachtenlesers laufen spaeter
    darueber.
    """
    text = parse.html_zu_text(html)
    datum, uhrzeit = _termin(text)

    verweise: list[str] = []
    for muster in (MUSTER_ANHANG, MUSTER_ANHANG_SKRIPT):
        for treffer in muster.findall(html):
            voll = urljoin(basis_url, treffer) if basis_url else treffer
            if voll not in verweise:
                verweise.append(voll)

    anschrift = parse.zerlege_anschrift(_feld(text, "adresse"))
    return {
        "aktenzeichen": _feld(text, "aktenzeichen"),
        "gericht": _feld(text, "gericht"),
        "objektart": _feld(text, "objektart"),
        "verkehrswert": _verkehrswert(text, grenzen),
        "termin": datum,
        "uhrzeit": uhrzeit,
        "ort": anschrift["ort"],
        "plz": anschrift["plz"],
        "strasse": anschrift["strasse"],
        "aufgehoben": True if MUSTER_AUFGEHOBEN.search(text) else None,
        "pdf_links": verweise,
        "beschreibung": _beschreibung(text),
        "text": text,
    }


#: Ueberschriften, unter denen das Gericht das Objekt beschreibt.
MUSTER_BESCHREIBUNG = re.compile(
    r"(?:Beschreibung|Objektbeschreibung|Grundst(?:ü|ue)cksbeschreibung|"
    r"Bemerkungen?|Zubeh(?:ö|oe)r)\s*:?\s*(?P<text>.{40,4000}?)"
    r"(?=\n\s*(?:Verkehrswert|Termin|Aktenzeichen|Grundbuch|Gericht)|\Z)",
    re.IGNORECASE | re.DOTALL,
)


def _beschreibung(text: str) -> str | None:
    treffer = MUSTER_BESCHREIBUNG.search(text)
    if not treffer:
        return None
    return " ".join(treffer.group("text").split())[:4000] or None
