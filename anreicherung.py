"""Anreicherung ueber Detailseiten und Expose-PDFs.

Die Trefferliste fuehrt weder Wohnflaeche noch Miete noch Hausgeld - das
laesst sich am Feldbestand der Quelle ablesen. Der Weg dahin geht ueber die
Detailseite zu den angehaengten PDFs, und von dort durch den Gutachtenleser.

FALLE 1 ist hier die tragende Vorschrift. Der KI-Analyse-Block der
Detailseite ist teilweise Attrappe: Goerlitz meldet "Vermietet: Nein",
waehrend das Gutachtenzitat auf derselben Seite "vermietet" sagt; Plauen
meldet "Denkmalschutz: Ja", das Gutachten sagt ausdruecklich nein; Koethen
meldet "Vermietet: Nein" gegen "teilweise vermietet". Dazu auf jeder Seite
"Buroflaeche 85 m2" und "Anzahl der Schlafzimmer: 85".

Deshalb werden von der Detailseite AUSSCHLIESSLICH uebernommen:
  - die Dateiverweise (Abschnitt "Dateien")
  - das woertliche Gutachtenzitat (Abschnitt "Quellen Beschreibung")
  - Gerichtsangaben

Jede Zahl kommt aus dem PDF, nicht von der Seite.
"""

from __future__ import annotations

import hashlib
import logging
import re
import urllib.error
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import gutachten as gutachten_modul
import parse
from db import Ablage, jetzt
from konfig import Konfig
from regeln import Herkunft

log = logging.getLogger("zvg.anreicherung")

#: Feld aus dem Gutachtenleser -> Spalte in der Tabelle objekt.
#: Was hier nicht steht, wird nicht uebernommen.
FELDABBILDUNG: dict[str, str] = {
    "flaeche": "flaeche",
    "ist_miete_jahr": "ist_miete",
    "hausgeld_monat": "hausgeld",
    "bog_instandsetzung": "bog_instandsetzung",
    "vervielfaeltiger": "vervielfaeltiger",
    "mea": "mea",
    "baujahr": "baujahr",
    "sanierungsjahr": "sanierungsjahr",
    "denkmal": "denkmal",
    "innenbesichtigung": "innenbesichtigung",
    "vermietet": "vermietet",
    "leerstand": "leerstand",
    "energieklasse": "energieklasse",
    "abgeschlossen": "abgeschlossen",
    "instandhaltungsstau": "instandhaltungsstau",
}


#: Dokumentart -> Herkunft, die ein daraus gelesenes Feld traegt.
#: Nur das Verkehrswertgutachten selbst traegt die Herkunft 'gutachten'.
#: Eine Terminsbestimmung ist eine Bekanntmachung des Gerichts - was daraus
#: kommt, ist nicht schwaecher belegt als ein Expose, aber auch nicht
#: staerker. Ein PDF ohne Textebene traegt gar kein Kennzeichen; seine
#: Felder stammen vom Modell und lassen sich gegen keinen Text pruefen.
HERKUNFT_JE_ART: dict[str, Herkunft] = {
    "verkehrswertgutachten": Herkunft.GUTACHTEN,
    "terminsbestimmung": Herkunft.EXPOSE,
    "expose": Herkunft.EXPOSE,
    "unbekannt": Herkunft.EXPOSE,
}


@dataclass
class Ergebnis:
    detailseiten: int = 0
    pdf_geholt: int = 0
    pdf_gelesen: int = 0
    felder_uebernommen: int = 0
    felder_verworfen: int = 0
    #: Dokumentart -> Anzahl. Sagt, WAS da gelesen wurde.
    arten: dict[str, int] = field(default_factory=dict)
    fehler: list[str] = field(default_factory=list)
    roh_schluessel: dict[str, int] = field(default_factory=dict)


class Anreicherung:
    """Holt Detailseiten und Gutachten fuer die Objekte, die noch im Rennen sind."""

    def __init__(self, k: Konfig, ablage: Ablage, abrufer: Any,
                 modell: Any = None) -> None:
        self.k = k
        self.ablage = ablage
        self.abrufer = abrufer
        self.modell = modell

    # -- Auswahl ------------------------------------------------------------

    def kandidaten(self, spalte: str, max_anzahl: int, erneut_nach_tagen: int,
                   nur_mit_pdf: bool = False) -> list[Any]:
        """Objekte, die noch im Rennen sind und lange nicht angesehen wurden.

        Ein abgelehntes Objekt rechtfertigt keinen weiteren Abruf - bei rund
        800 Terminen taeglich waere das sonst reine Netzlast.
        """
        erlaubt = [str(s) for s in self.k("sweep.detail.nur_fuer_status")]
        platzhalter = ",".join("?" * len(erlaubt))
        grenze = (date.today() - timedelta(days=int(erneut_nach_tagen))).isoformat()
        bedingung_pdf = " AND o.pdf_links IS NOT NULL AND o.pdf_links <> '[]'" if nur_mit_pdf else ""

        return self.ablage.alle(
            "SELECT o.* FROM objekt o"
            "  JOIN bewertung b ON b.id ="
            "    (SELECT max(id) FROM bewertung WHERE objekt_id = o.id)"
            f" WHERE b.status IN ({platzhalter})"
            "   AND (o.aufgehoben IS NULL OR o.aufgehoben = 0)"
            f"   AND (o.{spalte} IS NULL OR o.{spalte} < ?)"
            f"       {bedingung_pdf}"
            " ORDER BY o.verkehrswert IS NULL, o.verkehrswert"
            f" LIMIT {int(max_anzahl)}",
            *erlaubt, grenze,
        )

    # -- Detailseiten --------------------------------------------------------

    def detailseiten(self, ergebnis: Ergebnis) -> None:
        """Holt Detailseiten und zieht daraus NUR Dateien und Zitat."""
        if not self.k("sweep.detail.aktiv", False):
            return

        zeilen = self.kandidaten(
            "detail_geholt_am",
            int(self.k("sweep.detail.max_je_lauf", 40)),
            int(self.k("sweep.detail.erneut_nach_tagen", 30)),
        )
        for zeile in zeilen:
            url = zeile["url"]
            if not url:
                continue
            try:
                html = self.abrufer.hole(str(url))
            except (urllib.error.HTTPError, urllib.error.URLError, OSError,
                    TimeoutError) as fehler:
                log.warning("Detailseite %s nicht abrufbar: %s", url, fehler)
                ergebnis.fehler.append(f"{zeile['aktenzeichen']}: {fehler}")
                self._vermerken(int(zeile["id"]), "detail_geholt_am")
                continue

            ausgelesen = parse.parse_detail(html, zeile["land"])
            for name in ausgelesen.get("roh_schluessel") or []:
                ergebnis.roh_schluessel[name] = ergebnis.roh_schluessel.get(name, 0) + 1

            verweise = [urljoin(str(url), v) for v in ausgelesen["pdf_links"]]
            zitat = self._zitat(ausgelesen)

            felder: dict[str, Any] = {"aktenzeichen": zeile["aktenzeichen"],
                                      "land": zeile["land"]}
            quellen: dict[str, str] = {}
            if verweise:
                felder["pdf_links"] = verweise
                quellen["pdf_links"] = Herkunft.TREFFERLISTE.value
            if zitat:
                felder["gutachtenzitat"] = zitat
                quellen["gutachtenzitat"] = Herkunft.EXPOSE.value

            if len(felder) > 2:
                self.ablage.objekt_sichern(felder, quellen)
            self._vermerken(int(zeile["id"]), "detail_geholt_am")
            ergebnis.detailseiten += 1

    def _zitat(self, ausgelesen: dict[str, Any]) -> str | None:
        """Das woertliche Gutachtenzitat - der einzige Text, der zaehlt.

        'Quellen Beschreibung' ist laut Kanalwissen ein woertliches
        Gutachtenzitat und damit auswertbar. Alles andere auf der Seite
        traegt das KI-Label und wird nicht angefasst.
        """
        auswertbar = [str(a) for a in self.k("kanal.auswertbare_abschnitte")]
        abschnitte = ausgelesen.get("abschnitte") or {}
        for name in ("Quellen Beschreibung",):
            if name not in auswertbar:
                continue
            inhalt = abschnitte.get(name)
            if inhalt and len(inhalt.strip()) > 40:
                return inhalt.strip()[:4000]
        return None

    # -- Gutachten -----------------------------------------------------------

    def gutachten(self, ergebnis: Ergebnis) -> None:
        """Laedt die PDFs und laesst den Gutachtenleser darueber."""
        if not self.k("gutachten.abruf.aktiv", False):
            return

        ordner = Path(str(self.k("gutachten.abruf.ablage", "/share/zvg/gutachten")))
        ordner.mkdir(parents=True, exist_ok=True)

        zeilen = self.kandidaten(
            "gutachten_geholt_am",
            int(self.k("gutachten.abruf.max_je_lauf", 15)),
            int(self.k("gutachten.abruf.erneut_nach_tagen", 90)),
            nur_mit_pdf=True,
        )
        for zeile in zeilen:
            import json
            verweise = json.loads(zeile["pdf_links"] or "[]")
            objekt_id = int(zeile["id"])
            gelesen = False

            for url in verweise[:3]:            # hoechstens drei Dateien je Objekt
                pfad = self._pdf_holen(url, ordner, zeile["aktenzeichen"], ergebnis,
                                       objekt_id=objekt_id)
                if pfad is None:
                    continue
                gelesen |= self._auswerten(objekt_id, pfad, ergebnis)

            self._vermerken(objekt_id, "gutachten_geholt_am")
            if gelesen:
                ergebnis.pdf_gelesen += 1

    def _pdf_holen(self, url: str, ordner: Path, aktenzeichen: str,
                   ergebnis: Ergebnis, objekt_id: int | None = None) -> Path | None:
        # Die Adresse geht als Kurzpruefsumme in den Dateinamen ein. Zwei
        # Dateien eines Objekts koennen denselben Basisnamen tragen
        # ("expose.pdf"); ohne die Pruefsumme haette die zweite die erste
        # ueberschrieben - oder waere als schon vorhanden uebersprungen und
        # die erste ein zweites Mal ausgewertet worden.
        kurz = hashlib.sha256(url.encode("utf-8")).hexdigest()[:8]
        name = re.sub(r"[^A-Za-z0-9._-]+", "-",
                      f"{aktenzeichen}-{kurz}-{Path(url).name}")[:120]
        if not name.lower().endswith(".pdf"):
            name += ".pdf"
        ziel = ordner / name
        if ziel.exists() and ziel.stat().st_size > 0:
            return ziel

        try:
            rohdaten = self.abrufer.hole_binaer(
                url, int(self.k("gutachten.abruf.max_bytes", 40_000_000)))
        except (urllib.error.HTTPError, urllib.error.URLError, OSError,
                TimeoutError, ValueError) as fehler:
            log.warning("PDF %s nicht abrufbar: %s", url, fehler)
            ergebnis.fehler.append(f"{aktenzeichen}: {fehler}")
            return None

        if not rohdaten.startswith(b"%PDF"):
            log.warning("%s ist kein PDF (Anfang: %r)", url, rohdaten[:20])
            return None

        ziel.write_bytes(rohdaten)
        ergebnis.pdf_geholt += 1
        # Die Art steht erst fest, wenn der Text gelesen ist - bis dahin
        # "ungeprueft". Alles pauschal "gutachten" zu nennen, waere eine
        # Behauptung ueber einen Inhalt, den niemand angesehen hat.
        self.ablage.dokument_sichern(
            pfad=str(ziel), art="ungeprueft", quelle=url, objekt_id=objekt_id,
            sha256=hashlib.sha256(rohdaten).hexdigest(),
        )
        return ziel

    def _auswerten(self, objekt_id: int, pfad: Path, ergebnis: Ergebnis) -> bool:
        """Laesst den Gutachtenleser ueber eine Datei und uebernimmt die Felder."""
        try:
            ausgewertet = gutachten_modul.lies(pfad, self.k, modell=self.modell)
        except Exception as fehler:             # noqa: BLE001 - ein PDF darf nichts abbrechen
            log.warning("Gutachten %s nicht lesbar: %s", pfad.name, fehler)
            ergebnis.fehler.append(f"{pfad.name}: {fehler}")
            return False

        ergebnis.felder_verworfen += len(ausgewertet.verworfen)
        ergebnis.arten[ausgewertet.art] = ergebnis.arten.get(ausgewertet.art, 0) + 1
        dokument_id = self.ablage.dokument_sichern(
            pfad=str(pfad), art=ausgewertet.art, objekt_id=objekt_id,
            textebene=ausgewertet.hat_textebene, seiten=ausgewertet.seiten,
        )
        if not ausgewertet.hat_textebene:
            log.info("%s hat keine Textebene - ohne Sprachmodell ist daraus "
                     "nichts zu lesen", pfad.name)
        if ausgewertet.art == "terminsbestimmung":
            log.info("%s ist die Terminsbestimmung, kein Gutachten - "
                     "Hausgeld und Miete stehen dort nicht", pfad.name)

        felder: dict[str, Any] = {}
        quellen: dict[str, str] = {}
        zeile = self.ablage.eine("SELECT aktenzeichen, land FROM objekt WHERE id = ?",
                                 objekt_id)
        if zeile is None:
            return False

        herkunft = HERKUNFT_JE_ART.get(ausgewertet.art, Herkunft.EXPOSE)
        for quelle_feld, spalte in FELDABBILDUNG.items():
            eintrag = ausgewertet.felder.get(quelle_feld)
            if eintrag is None or not eintrag.traegt:
                continue
            felder[spalte] = eintrag.wert
            quellen[spalte] = herkunft.value
            self._feld_vermerken(objekt_id, eintrag, dokument_id)
            ergebnis.felder_uebernommen += 1

        zustand = " | ".join(
            f"{name}: {inhalt}" for name, inhalt in list(ausgewertet.zustandstexte.items())[:4]
        )
        if zustand:
            felder["zustandstext"] = zustand[:4000]
            quellen["zustandstext"] = herkunft.value

        if not felder:
            return False

        felder["aktenzeichen"] = zeile["aktenzeichen"]
        felder["land"] = zeile["land"]
        self.ablage.objekt_sichern(felder, quellen)
        return True

    def _feld_vermerken(self, objekt_id: int, eintrag: Any,
                        dokument_id: int | None = None) -> None:
        """Haelt Wert, Zitat und Weg je Feld fest - ein Feld ohne Zitat
        haette den Gutachtenleser gar nicht erst verlassen.

        Die Datei gehoert dazu: ein Zitat ohne die Datei, aus der es stammt,
        laesst sich nicht nachschlagen.
        """
        with self.ablage.schreiben() as verbindung:
            verbindung.execute(
                "INSERT OR REPLACE INTO gutachten_feld (objekt_id, dokument_id, feld,"
                " wert, zitat, seite, weg, zitat_geprueft, erfasst_am)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (objekt_id, dokument_id, eintrag.feld, str(eintrag.wert), eintrag.zitat,
                 eintrag.seite, eintrag.weg, 1 if eintrag.zitat_geprueft else 0, jetzt()),
            )

    def _vermerken(self, objekt_id: int, spalte: str) -> None:
        with self.ablage.schreiben() as verbindung:
            verbindung.execute(
                f"UPDATE objekt SET {spalte} = ? WHERE id = ?", (jetzt(), objekt_id))

    # -- Ganzer Durchgang ----------------------------------------------------

    def lauf(self) -> Ergebnis:
        ergebnis = Ergebnis()
        self.detailseiten(ergebnis)
        self.gutachten(ergebnis)
        if ergebnis.detailseiten or ergebnis.pdf_geholt:
            arten = ", ".join(f"{anzahl}x {art}" for art, anzahl
                              in sorted(ergebnis.arten.items())) or "keine"
            log.info(
                "Anreicherung: %d Detailseiten, %d PDF geholt, %d gelesen (%s), "
                "%d Felder uebernommen, %d verworfen",
                ergebnis.detailseiten, ergebnis.pdf_geholt, ergebnis.pdf_gelesen,
                arten, ergebnis.felder_uebernommen, ergebnis.felder_verworfen,
            )
        return ergebnis
