"""Gemeindeverzeichnis fuer Regel B.6.

Zwei Aufgaben:

  1. Die amtliche Datei des Statistischen Bundesamtes (GV100AD) in eine
     schlanke CSV umsetzen - siehe gemeinden_import.py.
  2. Diese CSV nachschlagen, obwohl die Trefferlisten die Orte anders
     schreiben als das amtliche Verzeichnis:

       amtlich: "Chemnitz, Stadt"          Trefferliste: "Chemnitz"
       amtlich: "Halle (Saale), Stadt"     Trefferliste: "Halle"
       amtlich: "Goerlitz, Stadt"          Trefferliste: "Görlitz"

Bei MEHRDEUTIGKEIT wird nicht geraten. "Neustadt" gibt es in mehreren
Bundeslaendern; ein solcher Nachschlag liefert None, B.6 bleibt offen und
das Objekt geht in die Handpruefung (Grundsatz 1 und 2).
"""

from __future__ import annotations

import csv
import logging
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("zvg.gemeinden")

#: Zusaetze, die das amtliche Verzeichnis hinter ein Komma setzt.
#: "Plauen, Stadt, Hochschulstadt" -> "Plauen"
ZUSATZ_NACH_KOMMA = re.compile(r",\s*(?:Stadt|Landeshauptstadt|Kreisstadt|Hochschulstadt"
                               r"|Universitaetsstadt|Universitätsstadt|Hansestadt|Bergstadt"
                               r"|Lutherstadt|Barlachstadt|Dokumentationsstadt|Kurort"
                               r"|Seebad|Ostseebad|Heilbad|Luftkurort|Erholungsort"
                               r"|Wissenschaftsstadt|Residenzstadt|Sitz [^,]*|GKZ)\b.*$",
                               re.IGNORECASE)

#: Vorangestellte Beinamen, unter denen der Ort auch ohne sie gesucht wird.
#: "Stadt " steht hier, weil die Trefferlisten "Stadt Südliches Anhalt"
#: schreiben, das Register aber "Südliches Anhalt, Stadt". Es wird eine
#: ZUSAETZLICHE Variante erzeugt, nicht ersetzt - sonst waere "Stadt Wehlen"
#: in Sachsen nicht mehr auffindbar.
VORSATZ = re.compile(r"^(?:Lutherstadt|Hansestadt|Bergstadt|Barlachstadt|Universitaetsstadt"
                     r"|Universitätsstadt|Wissenschaftsstadt|Heilbad|Seebad|Ostseebad"
                     r"|Kurort|Stadt|Gemeinde|Flecken)\s+", re.IGNORECASE)


@dataclass(frozen=True)
class Gemeinde:
    ort: str
    einwohner: int | None
    land: str
    ags: str = ""
    plz: str = ""
    quelle: str = ""
    stand: str = ""

    @property
    def ist_belegt(self) -> bool:
        """Ein Wert aus dem amtlichen Verzeichnis ist belegt, eine Vorlage nicht."""
        return bool(self.quelle) and "ungeprueft" not in self.quelle.lower()


#: Umlaut -> (Grundvokal, Umschrift). Es wird NICHT gefaltet, sondern BEIDE
#: Schreibweisen erzeugt: "Görlitz" ergibt "gorlitz" und "goerlitz", damit es
#: die Trefferliste in jeder Schreibweise findet.
#:
#: Eine Faltung "ue -> u" waere falsch: sie macht aus "Plauen" ein "Plaun"
#: und aus "Neuenhagen" ein "Nunhagen".
UMLAUTE = (("ä", "a", "ae"), ("ö", "o", "oe"), ("ü", "u", "ue"),
           ("Ä", "a", "ae"), ("Ö", "o", "oe"), ("Ü", "u", "ue"))


def _saeubern(text: str) -> str:
    """Kleinschreibung, Zeichensatz vereinheitlichen, Leerraum normieren."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(z for z in text if not unicodedata.combining(z))
    text = re.sub(r"[^a-z0-9() ]+", " ", text.lower())
    return " ".join(text.split())


def _rumpf(name: str) -> str:
    """Der Ortsname ohne die amtlichen Zusaetze hinter dem Komma."""
    return ZUSATZ_NACH_KOMMA.sub("", str(name or "")).split(",")[0]


def _ersetze_umlaute(text: str, umschrift: bool) -> str:
    """Umlaute durch Grundvokal (umschrift=False) oder Digraph (True)."""
    text = unicodedata.normalize("NFC", text).replace("ß", "ss")
    for zeichen, grundvokal, digraph in UMLAUTE:
        text = text.replace(zeichen, digraph if umschrift else grundvokal)
    return text


def schluessel(name: str | None) -> str:
    """Nachschlageschluessel eines Ortsnamens - Grundvokalform."""
    if not name:
        return ""
    return _saeubern(_ersetze_umlaute(_rumpf(name), umschrift=False))


def schluessel_varianten(name: str | None) -> list[str]:
    """Alle Schreibweisen, unter denen ein Ort gefunden werden soll.

    Aus "Weißwasser/O.L., Stadt" werden unter anderem
    'weisswasser o l' und 'weisswasser', aus "Görlitz" sowohl 'gorlitz'
    als auch 'goerlitz'.
    """
    if not name:
        return []

    varianten: list[str] = []

    def merke(wert: str) -> None:
        if wert and wert not in varianten:
            varianten.append(wert)

    # Der Ortsname, gegebenenfalls ohne vorangestellten Beinamen
    # ("Lutherstadt Wittenberg" -> auch "Wittenberg").
    rumpfe = [_rumpf(name)]
    ohne_vorsatz = VORSATZ.sub("", rumpfe[0])
    if ohne_vorsatz != rumpfe[0]:
        rumpfe.append(ohne_vorsatz)

    for rumpf in rumpfe:
        for umschrift in (False, True):
            grund = _saeubern(_ersetze_umlaute(rumpf, umschrift))
            merke(grund)
            # "waren (muritz)" -> auch "waren"
            merke(re.sub(r"\s*\([^)]*\)", "", grund).strip())
            # "weisswasser o l" -> auch "weisswasser"
            merke(_saeubern(_ersetze_umlaute(rumpf.split("/")[0], umschrift)))

    return varianten


class Verzeichnis:
    """Nachschlagewerk mit Mehrdeutigkeitserkennung."""

    def __init__(self) -> None:
        self.eintraege: list[Gemeinde] = []
        self._nach_schluessel: dict[str, list[Gemeinde]] = {}

    def __len__(self) -> int:
        return len(self.eintraege)

    def hinzu(self, gemeinde: Gemeinde) -> None:
        self.eintraege.append(gemeinde)
        for variante in schluessel_varianten(gemeinde.ort):
            self._nach_schluessel.setdefault(variante, []).append(gemeinde)

    def finde(self, ort: str | None, land: str | None = None) -> Gemeinde | None:
        """Sucht einen Ort. Mehrdeutig oder unbekannt -> None.

        Ist das Bundesland bekannt, wird damit entschieden - so bleibt
        'Neustadt' innerhalb eines Landes oft doch eindeutig.
        """
        if not ort:
            return None
        for variante in schluessel_varianten(ort):
            treffer = self._nach_schluessel.get(variante)
            if not treffer:
                continue
            if land:
                im_land = [g for g in treffer if g.land == land]
                if len(im_land) == 1:
                    return im_land[0]
                if len(im_land) > 1:
                    log.debug("Ort %r ist in %s mehrdeutig (%d Treffer) - "
                              "B.6 bleibt offen", ort, land, len(im_land))
                    return None
            if len(treffer) == 1:
                return treffer[0]
            log.debug("Ort %r ist mehrdeutig (%d Treffer) - B.6 bleibt offen",
                      ort, len(treffer))
            return None
        return None

    def ist_mehrdeutig(self, ort: str | None, land: str | None = None) -> bool:
        """Gibt es den Namen mehrfach? Fuer die Anzeige in der Oberflaeche."""
        if not ort:
            return False
        for variante in schluessel_varianten(ort):
            treffer = self._nach_schluessel.get(variante, [])
            if land:
                treffer = [g for g in treffer if g.land == land] or treffer
            if len(treffer) > 1:
                return True
        return False


def lade(pfad: str | Path) -> Verzeichnis:
    """Liest gemeinden.csv. Fehlt die Datei, bleibt das Verzeichnis leer -
    dann ist B.6 ueberall offen, was kein Fehler ist."""
    verzeichnis = Verzeichnis()
    datei = Path(pfad)
    if not datei.exists():
        log.warning("gemeinden.csv nicht gefunden (%s) - B.6 bleibt ueberall offen", datei)
        return verzeichnis

    with open(datei, newline="", encoding="utf-8-sig") as quelle:
        zeilen = [z for z in quelle if not z.lstrip().startswith("#") and z.strip()]
    if not zeilen:
        return verzeichnis

    trenner = ";" if zeilen[0].count(";") >= zeilen[0].count(",") else ","
    for zeile in csv.DictReader(zeilen, delimiter=trenner):
        ort = (zeile.get("ort") or "").strip()
        if not ort:
            continue
        roh = (zeile.get("einwohner") or "").strip().replace(".", "").replace(" ", "")
        try:
            einwohner = int(roh) if roh else None
        except ValueError:
            einwohner = None
        verzeichnis.hinzu(Gemeinde(
            ort=ort,
            einwohner=einwohner,
            land=(zeile.get("land") or "").strip(),
            ags=(zeile.get("ags") or "").strip(),
            plz=(zeile.get("plz") or "").strip(),
            quelle=(zeile.get("quelle") or "").strip(),
            stand=(zeile.get("stand") or "").strip(),
        ))
    return verzeichnis
