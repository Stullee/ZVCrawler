"""Der Suchlauf.

Sichtet taeglich die Trefferlisten der fuenf Bundeslaender, wendet das
Regelwerk an, legt Objekte, Bewertungen und Aufgaben ab und meldet den
Stand an Home Assistant.

Anstand und Recht (Paragraph 13):
  - Ein Abruf alle 1,5 Sekunden (sweep.abstand_sekunden).
  - Echter User-Agent mit Kontaktadresse aus den Optionen.
  - robots.txt wird VOR dem ersten Lauf geprueft und respektiert.
    Untersagt sie den Zugriff, bricht der Lauf ab und sagt es.
  - Nur oeffentlich zugaengliche Trefferlisten und die frei angehaengten
    PDFs. Keine Premium-Inhalte.
  - Alle Ergebnisse bleiben lokal.

Aufruf ohne Home Assistant:
    python3 zvgsweep.py --einmal
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
import threading
import time
import urllib.error
import urllib.request
import urllib.robotparser
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urljoin, urlparse

import aufgaben as aufgaben_modul
import gemeinden
import konfig
import parse
import regeln
from db import Ablage, jetzt, spaltengrenzen
from git_ablage import GitAblage
from ha_client import HomeAssistant
from konfig import Konfig
from regeln import Herkunft, Objekt, Status

log = logging.getLogger("zvg.sweep")


class RobotsVerbot(Exception):
    """robots.txt untersagt den Zugriff. Es wird nicht weitergebaut."""


class KontaktFehlt(Exception):
    """Ohne echte Kontaktadresse wird nicht abgerufen (Paragraph 13)."""


class LaeuftBereits(Exception):
    """Es laeuft schon ein Suchlauf."""


#: EINE Sperre fuer alle Ausloeser: Zeitplan, Knopf in der Oberflaeche,
#: Webhook und --sofort. Vorher lebte sie im Webdienst, und der Zeitplan
#: kannte sie nicht - zwei Laeufe gleichzeitig waren jederzeit moeglich.
_LAUFSPERRE = threading.Lock()


@contextmanager
def laufsperre() -> Iterator[None]:
    """Haelt die Lauf-Sperre oder wirft LaeuftBereits.

    Ein zweiter Lauf waehrend des ersten bringt nichts: er sichtet dieselbe
    Liste, verdoppelt die Netzlast und schreibt gegen denselben Bestand.
    """
    if not _LAUFSPERRE.acquire(blocking=False):
        raise LaeuftBereits("Es laeuft bereits ein Suchlauf.")
    try:
        yield
    finally:
        _LAUFSPERRE.release()


def laeuft_gerade() -> bool:
    return _LAUFSPERRE.locked()


#: Adressen, die keine sind. Die erste steht so in der Auslieferung.
BEISPIELADRESSEN: tuple[str, ...] = (
    "kontakt@example.org", "deine@adresse.example", "mail@example.com",
)


def kontakt_taugt(kontakt: str) -> bool:
    """Ist das eine echte Kontaktadresse?

    Paragraph 13 verlangt einen User-Agent mit Kontaktadresse. Eine
    Beispieladresse erfuellt das nicht - wer sie stehen laesst, ruft anonym
    ab und nimmt dem Seitenbetreiber die Moeglichkeit, sich zu melden.
    """
    sauber = (kontakt or "").strip().lower()
    if not sauber or sauber in BEISPIELADRESSEN:
        return False
    if "@" not in sauber or "." not in sauber.split("@")[-1]:
        return False
    # example.org, example.com, example.net sind zu Beispielzwecken reserviert.
    return not sauber.split("@")[-1].startswith("example.")


@dataclass
class Ergebnis:
    gesichtet: int = 0
    neu: int = 0
    treffer: int = 0
    beobachten: int = 0
    abgelehnt: int = 0
    handpruefung: int = 0
    neue_treffer: list[dict[str, Any]] = field(default_factory=list)
    fehler: list[str] = field(default_factory=list)
    dauer: float = 0.0
    # Diagnose: welche Schluessel die Quelle fuehrt und wie oft sie belegt
    # waren. Ohne das laesst sich aus der Ferne nicht sagen, warum ein Feld
    # leer bleibt.
    roh_schluessel: Counter = field(default_factory=Counter)
    felder_belegt: Counter = field(default_factory=Counter)
    #: Feld -> wie oft es ausblieb, obwohl die Quelle einen Schluessel dafuer fuehrt.
    roh_ungenutzt: Counter = field(default_factory=Counter)
    #: Feld -> Beispiele fuer den Rohwert, der nicht durchkam.
    roh_beispiele: dict[str, list[str]] = field(default_factory=dict)
    #: Warum ein Eintrag der Trefferliste gar kein Objekt wurde.
    verworfen: Counter = field(default_factory=Counter)
    #: Objekte, die in diesem Lauf schon einmal geschrieben wurden.
    geschrieben: set = field(default_factory=set)
    #: Verfahren aus dem amtlichen Justizportal.
    aus_portal: int = 0
    neu_aus_portal: int = 0
    detailseiten: int = 0
    pdf_gelesen: int = 0
    felder_aus_gutachten: int = 0
    #: Felder aus dem woertlichen Zitat der Detailseite - ohne PDF-Abruf.
    felder_aus_zitat: int = 0
    #: Felder, die der Leser gefunden, aber wieder verworfen hat - meist,
    #: weil das Zitat im Text nicht auffindbar war. Das ist ein ganz anderer
    #: Befund als "nichts gefunden" und gehoert in den Bericht.
    felder_verworfen: int = 0
    #: Dokumentart -> Anzahl in diesem Lauf.
    dokumentarten: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
#  Abruf
# ---------------------------------------------------------------------------


class _Umleitungswaechter(urllib.request.HTTPRedirectHandler):
    """Prueft jeden Sprung einer Weiterleitung einzeln.

    urlopen folgt einer Weiterleitung von selbst. Ohne diesen Waechter kam
    das ZIEL nie durch robots.txt und nie durch die Pause: gemessen wurde
    ein Disallow-Pfad ausgeliefert, und beide Abrufe trafen im selben
    Augenblick ein. Bei einem Wirtssprung waere die robots.txt des
    Zielwirts ueberhaupt nie gelesen worden.
    """

    def __init__(self, abrufer: "Abrufer") -> None:
        super().__init__()
        self.abrufer = abrufer

    def redirect_request(self, anfrage, antwort, code, meldung, kopf, ziel):  # noqa: ANN001
        neue = super().redirect_request(anfrage, antwort, code, meldung, kopf, ziel)
        if neue is None:
            return None
        if not self.abrufer.robots_erlaubt(ziel):
            raise RobotsVerbot(
                f"Die Weiterleitung nach {ziel} ist durch robots.txt von "
                f"{urlparse(ziel).netloc} untersagt."
            )
        self.abrufer._warten()
        return neue


class Abrufer:
    """HTTP-Abruf mit Abstand, Kennung und robots.txt-Pruefung."""

    def __init__(self, k: Konfig) -> None:
        self.k = k
        self.abstand = float(k("sweep.abstand_sekunden"))
        self.zeitgrenze = float(k("sweep.zeitueberschreitung", 30))
        self.kontakt = str(k("sweep.kontakt", "")).strip()
        self.user_agent = str(k("sweep.user_agent")).replace("{kontakt}", self.kontakt)
        self.zuletzt = 0.0
        self._robots: dict[str, urllib.robotparser.RobotFileParser] = {}
        # Ein eigener Oeffner, damit jede Weiterleitung durch die Pruefung geht.
        self._oeffner = urllib.request.build_opener(_Umleitungswaechter(self))

    def _kontakt_pruefen(self) -> None:
        """Vor JEDEM Abruf. Die Pruefung sitzt hier und nicht im Lauf, damit
        sie auch die Anreicherung und die Erkundung erfasst - es gibt keinen
        zweiten Weg ins Netz."""
        if not kontakt_taugt(self.kontakt):
            raise KontaktFehlt(
                f"Die Kontaktadresse ist {self.kontakt or 'leer'} und damit keine "
                "echte Adresse. Paragraph 13 des Projektauftrags verlangt einen "
                "User-Agent mit Kontaktadresse; ohne sie wird nichts abgerufen. "
                "Einzutragen in den Add-on-Optionen unter 'kontakt' oder in "
                "config.toml unter [sweep] kontakt."
            )

    def _warten(self) -> None:
        vergangen = time.monotonic() - self.zuletzt
        if vergangen < self.abstand:
            time.sleep(self.abstand - vergangen)
        self.zuletzt = time.monotonic()

    def robots_erlaubt(self, url: str) -> bool:
        """Prueft robots.txt. Nicht erreichbar -> als erlaubt gewertet.

        Eine fehlende robots.txt ist keine Untersagung; eine erreichbare,
        die 'Disallow' sagt, sehr wohl.
        """
        if not self.k("sweep.robots_pruefen", True):
            return True
        self._kontakt_pruefen()
        teile = urlparse(url)
        wurzel = f"{teile.scheme}://{teile.netloc}"
        leser = self._robots.get(wurzel)
        if leser is None:
            leser = urllib.robotparser.RobotFileParser()
            leser.set_url(urljoin(wurzel, "/robots.txt"))
            try:
                self._warten()
                anfrage = urllib.request.Request(
                    urljoin(wurzel, "/robots.txt"), headers={"User-Agent": self.user_agent}
                )
                # Absichtlich urlopen und NICHT der eigene Oeffner: der
                # Umleitungswaechter fragt robots_erlaubt, und das sind wir
                # gerade selbst - das gaebe eine Endlosschleife.
                with urllib.request.urlopen(anfrage, timeout=self.zeitgrenze) as antwort:
                    leser.parse(antwort.read().decode("utf-8", "replace").splitlines())
            except urllib.error.HTTPError as fehler:
                if fehler.code in (401, 403):
                    log.warning("robots.txt von %s ist gesperrt (%s) - Zugriff gilt als "
                                "untersagt", wurzel, fehler.code)
                    leser.disallow_all = True
                else:
                    leser.allow_all = True      # 404: keine robots.txt, kein Verbot
            except (urllib.error.URLError, OSError, TimeoutError) as fehler:
                log.warning("robots.txt von %s nicht abrufbar (%s) - es wird "
                            "vorsichtshalber weitergemacht", wurzel, fehler)
                leser.allow_all = True
            self._robots[wurzel] = leser
            # robots.txt darf mehr Abstand verlangen, als wir ansetzen.
            # "robots.txt respektieren" schliesst Crawl-delay ein.
            try:
                verlangt = leser.crawl_delay(self.user_agent)
            except Exception:                    # noqa: BLE001
                verlangt = None
            if verlangt and float(verlangt) > self.abstand:
                log.info("%s verlangt %.1f s Abstand statt %.1f s - wird eingehalten",
                         wurzel, float(verlangt), self.abstand)
                self.abstand = float(verlangt)
        return leser.can_fetch(self.user_agent, url)

    def hole_binaer(self, url: str, max_bytes: int = 40_000_000) -> bytes:
        """Laedt eine Datei. Dieselben Regeln wie beim Seitenabruf:
        robots.txt wird geachtet und der Abstand eingehalten.

        Die Groessengrenze verhindert, dass ein versehentlich verlinkter
        Datenberg den Speicher fuellt.
        """
        self._kontakt_pruefen()
        if not self.robots_erlaubt(url):
            raise RobotsVerbot(
                f"robots.txt von {urlparse(url).netloc} untersagt den Abruf von {url}."
            )
        self._warten()
        anfrage = urllib.request.Request(url, headers={
            "User-Agent": self.user_agent,
            "Accept": "application/pdf,*/*",
        })
        with self._oeffner.open(anfrage, timeout=self.zeitgrenze) as antwort:
            rohdaten = antwort.read(max_bytes + 1)
        if len(rohdaten) > max_bytes:
            raise ValueError(
                f"Datei ist groesser als {max_bytes} Bytes und wurde nicht geladen."
            )
        return rohdaten

    def hole(self, url: str) -> str:
        """Ruft eine Seite ab. Verstoss gegen robots.txt -> RobotsVerbot."""
        self._kontakt_pruefen()
        if not self.robots_erlaubt(url):
            raise RobotsVerbot(
                f"robots.txt von {urlparse(url).netloc} untersagt den Abruf von {url}. "
                "Der Lauf wird abgebrochen."
            )
        self._warten()
        anfrage = urllib.request.Request(url, headers={
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "de-DE,de;q=0.9",
        })
        with self._oeffner.open(anfrage, timeout=self.zeitgrenze) as antwort:
            rohdaten = antwort.read()
        return rohdaten.decode("utf-8", "replace")


# ---------------------------------------------------------------------------
#  Gemeinden
# ---------------------------------------------------------------------------


def lade_gemeinden(pfad: str | Path) -> gemeinden.Verzeichnis:
    """Laedt das Gemeindeverzeichnis. Duenne Huelle um gemeinden.lade."""
    return gemeinden.lade(pfad)


# ---------------------------------------------------------------------------
#  Der Lauf
# ---------------------------------------------------------------------------


class Sweep:
    def __init__(self, k: Konfig, ablage: Ablage) -> None:
        self.k = k
        self.ablage = ablage
        self.abrufer = Abrufer(k)
        self.ha = HomeAssistant(k)
        self.git = GitAblage(k)
        konfig_dir = Path(str(k("ablage.konfig_dir")))
        gemeindedatei = konfig_dir / "gemeinden.csv"
        if not gemeindedatei.exists():
            gemeindedatei = Path(__file__).with_name("gemeinden.csv")
        self.gemeinden = lade_gemeinden(gemeindedatei)

    # -- Adressen ------------------------------------------------------------

    def listen_url(self, land: str, seite: int = 1) -> str:
        basis = str(self.k("sweep.quellen.basis")).rstrip("/")
        code = self.k(f"sweep.quellen.landcode.{land}")
        pfad = f"{basis}/zwangsversteigerungen/{code}/{land}"
        return pfad if seite <= 1 else f"{pfad}?page={seite}"

    # -- Ein Land ------------------------------------------------------------

    def sichte_land(self, land: str) -> list[dict[str, Any]]:
        """Blaettert ein Bundesland durch, bis nichts Neues mehr kommt."""
        gefunden: list[dict[str, Any]] = []
        gesehen: set[str] = set()
        max_seiten = int(self.k("sweep.max_seiten", 40))

        for seite in range(1, max_seiten + 1):
            url = self.listen_url(land, seite)
            try:
                html = self.abrufer.hole(url)
            except RobotsVerbot:
                raise
            except (urllib.error.HTTPError, urllib.error.URLError, OSError, TimeoutError) as fehler:
                log.warning("%s Seite %d nicht abrufbar: %s", land, seite, fehler)
                break

            eintraege = parse.parse_liste(html, land, self._vw_grenzen())
            if not eintraege:
                break

            neu_auf_seite = 0
            for eintrag in eintraege:
                kennung = f"{eintrag.get('aktenzeichen')}|{eintrag.get('ort')}"
                if kennung in gesehen:
                    continue
                gesehen.add(kennung)
                gefunden.append(eintrag)
                neu_auf_seite += 1

            log.info("%s Seite %d: %d Objekte (%d neu)", land, seite, len(eintraege), neu_auf_seite)
            if neu_auf_seite == 0:
                break

        return gefunden

    def _vw_grenzen(self) -> tuple[float, float] | None:
        """Plausibilitaetsgrenzen fuer den Verkehrswert aus config.toml.

        Grundsatz 3: kein Schwellenwert im Code. Fehlt der Eintrag, faellt
        der Parser auf seinen eigenen Rueckfall zurueck.
        """
        werte = self.k("gutachten.grenzen.verkehrswert", None)
        if werte and len(werte) == 2:
            return float(werte[0]), float(werte[1])
        return None

    # -- Zweite Quelle: das amtliche Justizportal ----------------------------

    def sichte_portal(self, land: str) -> list[dict[str, Any]]:
        """Verfahren aus dem Justizportal - die amtliche Bekanntmachung.

        Abgeschaltet, solange [sweep.quellen.zvgportal] aktiv = false steht.
        robots.txt wird ueber denselben Abrufer geprueft wie ueberall sonst;
        untersagt sie den Zugriff, fliegt RobotsVerbot und der Lauf endet
        (Paragraph 13).
        """
        if not self.k("sweep.quellen.zvgportal.aktiv", False):
            return []

        import zvgportal

        url = zvgportal.listen_url(
            str(self.k("sweep.quellen.zvgportal.basis")), land,
            str(self.k("sweep.quellen.zvgportal.liste")),
        )
        if url is None:
            return []
        try:
            html = self.abrufer.hole(url)
        except RobotsVerbot:
            raise
        except (urllib.error.HTTPError, urllib.error.URLError, OSError,
                TimeoutError) as fehler:
            log.warning("Justizportal %s nicht abrufbar: %s", land, fehler)
            return []

        eintraege = zvgportal.parse_liste(html, land, self._vw_grenzen())
        for eintrag in eintraege:
            if eintrag.get("url"):
                eintrag["url"] = urljoin(url, str(eintrag["url"]))
        log.info("Justizportal %s: %d Verfahren", land, len(eintraege))
        return eintraege

    def _aus_dem_portal(self, eintrag: dict[str, Any], regelstand_id: int,
                        ergebnis: Ergebnis) -> None:
        """Uebernimmt ein Portalverfahren.

        Die Herkunft ist AMTLICH: das ist die Bekanntmachung des Gerichts
        selbst, nicht die Aufbereitung eines Portalbetreibers. Sie schlaegt
        damit die Trefferliste (Grundsatz 4) - und genau das ist gewollt,
        wenn beide Quellen verschiedene Termine oder Verkehrswerte nennen.
        """
        az = str(eintrag.get("aktenzeichen") or "").strip()
        if not az:
            ergebnis.verworfen["Portal: ohne Aktenzeichen"] += 1
            return

        felder: dict[str, Any] = {"aktenzeichen": az, "land": eintrag["land"]}
        quellen: dict[str, str] = {}
        for feld in ("ort", "plz", "strasse", "objektart", "gericht",
                     "verkehrswert", "aufgehoben"):
            wert = eintrag.get(feld)
            if wert is not None and wert != "":
                felder[feld] = wert
                quellen[feld] = Herkunft.AMTLICH.value

        if eintrag.get("url"):
            felder["portal_url"] = eintrag["url"]
            quellen["portal_url"] = Herkunft.AMTLICH.value

        gemeinde = self.gemeinden.finde(eintrag.get("ort"), eintrag.get("land"))
        if gemeinde is not None and gemeinde.einwohner is not None:
            felder["einwohner"] = gemeinde.einwohner
            quellen["einwohner"] = (Herkunft.AMTLICH.value if gemeinde.ist_belegt
                                    else Herkunft.VORLAGE.value)

        objekt_id, war_neu = self.ablage.objekt_sichern(felder, quellen)
        if war_neu:
            ergebnis.neu_aus_portal += 1

        # Der Portaltermin traegt eine Uhrzeit - die erste Quelle nicht.
        if eintrag.get("termin"):
            self.ablage.termin_sichern(
                objekt_id, str(eintrag["termin"]), eintrag.get("gericht"),
                uhrzeit=str(eintrag.get("uhrzeit") or ""), art="Justizportal",
            )
        ergebnis.aus_portal += 1

    def _volle_adresse(self, pfad: str | None) -> str | None:
        """Macht aus einem Pfad eine vollstaendige Adresse.

        Die Quelle fuehrt keine fertige Adresse, sondern Landkennung und
        Objektkennung - daraus baut parse den Pfad, und hier kommt der
        Rechnername davor.
        """
        if not pfad:
            return None
        if str(pfad).startswith(("http://", "https://")):
            return str(pfad)
        basis = str(self.k("sweep.quellen.basis")).rstrip("/")
        return f"{basis}/{str(pfad).lstrip('/')}"

    # -- Umformung -----------------------------------------------------------

    def zu_objekt(self, eintrag: dict[str, Any]) -> tuple[Objekt, dict[str, str]]:
        """Baut aus einem Trefferlisteneintrag ein Objekt.

        Falle 1: Aus der Detailseite werden NUR die auswertbaren Abschnitte
        uebernommen; der KI-Analyse-Block ist teilweise Attrappe.
        Falle 3: 'Sonstiges' als Objektart ist wertlos.
        Falle 4: aufgehobene Termine werden markiert.
        """
        # Falle 4: aufgehobene Termine. Fuehrt die Quelle einen Wahrheitswert,
        # gilt der; sonst bleibt die Textsuche als Rueckfallebene.
        aufgehoben = eintrag.get("aufgehoben")
        if aufgehoben is None:
            roh = " ".join(str(eintrag.get(f) or "") for f in ("titel", "roh", "objektart"))
            muster = [str(m).lower() for m in self.k("kanal.muster_aufgehoben")]
            aufgehoben = True if any(m in roh.lower() for m in muster) else None

        ort = eintrag.get("ort")
        # Mehrdeutige Ortsnamen ("Neustadt") liefern None - dann bleibt B.6
        # offen und das Objekt geht in die Handpruefung. Geraten wird nicht.
        gemeinde = self.gemeinden.finde(ort, eintrag.get("land"))
        einwohner = gemeinde.einwohner if gemeinde else None

        objekt = Objekt(
            aktenzeichen=eintrag.get("aktenzeichen") or "",
            land=eintrag.get("land") or "",
            ort=ort,
            plz=eintrag.get("plz"),
            strasse=eintrag.get("strasse"),
            objektart=eintrag.get("objektart"),
            gericht=eintrag.get("gericht"),
            url=self._volle_adresse(eintrag.get("url")),
            termin=eintrag.get("termin"),
            verkehrswert=eintrag.get("verkehrswert"),
            flaeche=eintrag.get("flaeche"),
            aufgehoben=aufgehoben,
            einwohner=einwohner,
            zustandstext=eintrag.get("roh"),
        )

        quellen: dict[str, str] = {}
        for feld in ("ort", "plz", "strasse", "objektart", "gericht", "url", "termin",
                     "verkehrswert", "flaeche"):
            if getattr(objekt, feld, None) is not None:
                quellen[feld] = Herkunft.TREFFERLISTE.value
        if einwohner is not None and gemeinde is not None:
            quellen["einwohner"] = (
                Herkunft.AMTLICH.value if gemeinde.ist_belegt else Herkunft.VORLAGE.value
            )
        objekt.quellen = {feld: Herkunft(wert) for feld, wert in quellen.items()}
        return objekt, quellen

    # -- Ganzer Lauf ---------------------------------------------------------

    def lauf(self, laender: list[str] | None = None) -> Ergebnis:
        """Ein vollstaendiger Suchlauf. Nimmt die Sperre selbst - damit gilt
        sie fuer jeden Ausloeser und nicht nur fuer den Knopf."""
        with laufsperre():
            return self._lauf(laender)

    def _lauf(self, laender: list[str] | None = None) -> Ergebnis:
        beginn = time.monotonic()
        ergebnis = Ergebnis()
        laender = laender or [str(x) for x in self.k("sweep.laender")]

        # Paragraph 13 zuerst. Der Abrufer wuerde ohnehin abbrechen, aber ohne
        # diese Pruefung entstuende vorher eine Lauf-Zeile, die nie einen
        # Abruf gemacht hat - und die Meldung stuende erst am Ende.
        # Gefragt wird die KONFIGURATION, nicht der Abrufer. Die eigentliche
        # Sperre sitzt ohnehin im Abrufer und erfasst dort jeden Weg ins Netz.
        kontakt = str(self.k("sweep.kontakt", ""))
        if not kontakt_taugt(kontakt):
            raise KontaktFehlt(
                f"Die Kontaktadresse ist {kontakt or 'leer'} und damit keine echte "
                "Adresse. Es wird nichts abgerufen (Paragraph 13). Einzutragen in "
                "den Add-on-Optionen unter 'kontakt'."
            )

        stand = self.k.regelstand()
        regelstand_id, regelstand_neu = self.ablage.regelstand_sichern(stand)
        if regelstand_neu:
            kippend = self.ablage.kippende_ablehnungen(regelstand_id)
            if kippend:
                log.warning(
                    "Neuer Regelstand %s: %d frueher abgelehnte Objekte sind neu zu pruefen.",
                    stand.datei_hash[:12], len(kippend),
                )

        lauf_id = self.ablage.lauf_beginnen(regelstand_id)
        self.git.anlegen()

        try:
            for land in laender:
                try:
                    eintraege = self.sichte_land(land)
                except RobotsVerbot as verbot:
                    ergebnis.fehler.append(str(verbot))
                    raise
                # Das Justizportal zuerst: seine Angaben sind amtlich und
                # sollen die der Trefferliste schlagen, nicht umgekehrt.
                for eintrag in self.sichte_portal(land):
                    self._aus_dem_portal(eintrag, regelstand_id, ergebnis)

                for eintrag in eintraege:
                    ergebnis.gesichtet += 1
                    ergebnis.roh_schluessel.update(eintrag.get("roh_schluessel") or [])
                    ergebnis.felder_belegt.update(
                        feld for feld in ("aktenzeichen", "ort", "plz", "strasse",
                                          "objektart", "verkehrswert", "flaeche",
                                          "termin", "gericht", "url", "pdf_links")
                        if eintrag.get(feld) not in (None, "", [])
                    )
                    for feld, roh in (eintrag.get("roh_ungenutzt") or {}).items():
                        ergebnis.roh_ungenutzt[feld] += 1
                        beispiele = ergebnis.roh_beispiele.setdefault(feld, [])
                        if roh not in beispiele and len(beispiele) < 3:
                            beispiele.append(roh)
                    self._verarbeite(eintrag, regelstand_id, ergebnis)

            # Anreicherung: Detailseiten und Gutachten fuer das, was noch im
            # Rennen ist. Die Trefferliste fuehrt weder Flaeche noch Miete
            # noch Hausgeld - der Weg dahin geht ueber die angehaengten PDFs.
            self._anreichern(regelstand_id, ergebnis)

            # Fristen fortschreiben: eine Akteneinsicht entsteht, sobald der
            # Termin naeher als 30 Tage ist - das haengt am Kalender, nicht
            # daran, ob das Objekt heute neu gesichtet wurde.
            neue_aufgaben = aufgaben_modul.aktualisiere(self.k, self.ablage)
            if neue_aufgaben:
                log.info("%d neue Aufgabe(n) aus den Terminen abgeleitet", neue_aufgaben)

            # Die Bewertungstabelle waechst allein durch Wiederholung: je
            # Objekt eine Zeile pro Tag. Ausgeduennt wird erst NACH dem
            # Rechnen, damit der Lauf selbst auf allem arbeitet, was da ist.
            verworfen = self.ablage.bewertungen_ausduennen(
                int(self.k("ablage.bewertungen_tage", 0)))

            ergebnis.dauer = time.monotonic() - beginn
            self.ablage.lauf_beenden(
                lauf_id, status="fertig", gesichtet=ergebnis.gesichtet, neu=ergebnis.neu,
                abgelehnt=ergebnis.abgelehnt, handpruefung=ergebnis.handpruefung,
                treffer=ergebnis.treffer, dauer=ergebnis.dauer,
                meldung="; ".join(ergebnis.fehler)[:2000],
                roh_felder=json.dumps({
                    "schluessel": dict(ergebnis.roh_schluessel.most_common(60)),
                    "belegt": dict(ergebnis.felder_belegt),
                    "ungenutzt": dict(ergebnis.roh_ungenutzt),
                    "beispiele": ergebnis.roh_beispiele,
                    "verworfen": dict(ergebnis.verworfen),
                    "gesichtet": ergebnis.gesichtet,
                    "bewertungen_verworfen": verworfen,
                    "portal": {"verfahren": ergebnis.aus_portal,
                               "neu": ergebnis.neu_aus_portal},
                    "anreicherung": {
                        "detailseiten": ergebnis.detailseiten,
                        "pdf_gelesen": ergebnis.pdf_gelesen,
                        "felder": ergebnis.felder_aus_gutachten,
                        "felder_aus_zitat": ergebnis.felder_aus_zitat,
                        "felder_verworfen": ergebnis.felder_verworfen,
                        "arten": ergebnis.dokumentarten,
                    },
                }, ensure_ascii=False),
            )
            self.melde(ergebnis, fehlerhaft=False)
            self.git.sichern(
                f"Lauf {date.today().isoformat()}: {ergebnis.gesichtet} gesichtet, "
                f"{ergebnis.neu} neu, {ergebnis.treffer} Treffer"
            )
        except Exception as fehler:      # noqa: BLE001 - jeder Abbruch muss gemeldet werden
            ergebnis.dauer = time.monotonic() - beginn
            meldung = f"{type(fehler).__name__}: {fehler}"
            ergebnis.fehler.append(meldung)
            log.exception("Lauf abgebrochen")
            self.ablage.lauf_beenden(
                lauf_id, status="fehler", gesichtet=ergebnis.gesichtet,
                dauer=ergebnis.dauer, meldung=meldung[:2000],
            )
            # Der letzte Sensor ist nicht optional: ein Suchlauf, der still
            # scheitert, ist schlimmer als keiner.
            self.melde(ergebnis, fehlerhaft=True, meldung=meldung)
            raise

        return ergebnis

    def _verarbeite(self, eintrag: dict[str, Any], regelstand_id: int, ergebnis: Ergebnis) -> None:
        objekt, quellen = self.zu_objekt(eintrag)
        if not objekt.aktenzeichen:
            # Ohne Aktenzeichen gibt es keinen Schluessel, unter dem das Objekt
            # wiederzufinden waere. Der Eintrag faellt weg - aber nicht still:
            # die Zahl gehoert in den Bericht, sonst erklaert niemand die
            # Luecke zwischen 'gesichtet' und der Zahl der Objekte.
            ergebnis.verworfen["ohne Aktenzeichen"] += 1
            return

        felder = {
            "aktenzeichen": objekt.aktenzeichen, "land": objekt.land, "ort": objekt.ort,
            "plz": objekt.plz, "strasse": objekt.strasse, "objektart": objekt.objektart,
            "gericht": objekt.gericht, "url": objekt.url, "verkehrswert": objekt.verkehrswert,
            "flaeche": objekt.flaeche, "aufgehoben": objekt.aufgehoben,
            "einwohner": objekt.einwohner, "zustandstext": objekt.zustandstext,
            "pdf_links": eintrag.get("pdf_links") or [],
            "besichtigung_quelle": eintrag.get("besichtigung_quelle"),
        }
        if eintrag.get("besichtigung_quelle") is not None:
            quellen["besichtigung_quelle"] = Herkunft.TREFFERLISTE.value
        objekt_id, war_neu = self.ablage.objekt_sichern(felder, quellen)
        if war_neu:
            ergebnis.neu += 1
        if objekt_id in ergebnis.geschrieben:
            # Zwei Eintraege derselben Liste unter EINEM Aktenzeichen. Das
            # kommt vor (mehrere Lose in einem Verfahren) und erklaert die
            # Luecke zwischen 'gesichtet' und der Zahl der Objekte. Der
            # zweite Eintrag ueberschreibt hier den ersten - das muss
            # dastehen, sonst verschwindet ein Objekt unbemerkt.
            ergebnis.verworfen["Aktenzeichen im selben Land doppelt"] += 1
        ergebnis.geschrieben.add(objekt_id)

        untergrenze, belegt, ebene = self.ablage.marktuntergrenze(
            objekt.ort, land=objekt.land)
        bewertung = regeln.bewerte(
            objekt, self.k, marktuntergrenze=untergrenze,
            marktuntergrenze_belegt=belegt, marktuntergrenze_ebene=ebene,
        )
        self.ablage.bewertung_sichern(objekt_id, bewertung, regelstand_id)

        if bewertung.status is Status.TREFFER:
            ergebnis.treffer += 1
            if war_neu:
                ergebnis.neue_treffer.append({
                    "az": objekt.aktenzeichen, "ort": objekt.ort,
                    "vw": objekt.verkehrswert, "hoechstgebot": bewertung.hoechstgebot,
                    "bindende_grenze": bewertung.bindende_grenze,
                    "termin": objekt.termin, "url": objekt.url,
                })
        elif bewertung.status is Status.BEOBACHTEN:
            ergebnis.beobachten += 1
        elif bewertung.status is Status.UNVOLLSTAENDIG:
            ergebnis.handpruefung += 1
        else:
            ergebnis.abgelehnt += 1

        # Nur ein DEUTBARES Datum kommt in die Terminliste. Sonst entstuenden
        # bei jedem Lauf neue Zeilen (der Rohtext schwankt), und aus einem
        # undeutbaren Termin liesse sich ohnehin keine Frist ableiten.
        termintag = aufgaben_modul.als_datum(eintrag.get("termin"))
        if termintag is not None:
            self.ablage.termin_sichern(objekt_id, termintag.isoformat(), objekt.gericht)
        elif eintrag.get("termin"):
            log.warning(
                "Termin von %s ist nicht als Datum deutbar: %r - keine Frist ableitbar",
                objekt.aktenzeichen, str(eintrag.get("termin"))[:60],
            )
            neue = aufgaben_modul.erzeuge(
                self.k,
                objekt={"aktenzeichen": objekt.aktenzeichen, "ort": objekt.ort,
                        "gericht": objekt.gericht},
                status=bewertung.status.value,
                termin=eintrag.get("termin"),
            )
            aufgaben_modul.sichern(self.ablage, objekt_id, neue)

    def _anreichern(self, regelstand_id: int, ergebnis: Ergebnis) -> None:
        """Detailseiten und Gutachten holen, danach neu bewerten.

        Was hier dazukommt, aendert die Rechnung - eine gefundene Ist-Miete
        macht aus einer offenen Rendite eine gerechnete. Deshalb werden die
        angereicherten Objekte anschliessend neu durchgerechnet.
        """
        from anreicherung import Anreicherung

        try:
            from llm import Modell
            modell = Modell(self.k)
        except Exception:                       # noqa: BLE001
            modell = None

        try:
            angereichert = Anreicherung(self.k, self.ablage, self.abrufer, modell).lauf()
        except RobotsVerbot:
            raise
        except Exception as fehler:             # noqa: BLE001 - darf den Lauf nicht kippen
            log.exception("Anreicherung fehlgeschlagen")
            ergebnis.fehler.append(f"Anreicherung: {fehler}")
            return

        ergebnis.fehler.extend(angereichert.fehler[:20])
        ergebnis.detailseiten = angereichert.detailseiten
        ergebnis.pdf_gelesen = angereichert.pdf_gelesen
        ergebnis.felder_aus_gutachten = angereichert.felder_uebernommen
        ergebnis.felder_aus_zitat = angereichert.felder_aus_zitat
        ergebnis.felder_verworfen = angereichert.felder_verworfen
        ergebnis.dokumentarten = dict(angereichert.arten)

        if not (angereichert.felder_uebernommen or angereichert.felder_aus_zitat):
            return

        # Neu bewerten, was durch das Gutachten dazugelernt hat.
        import web
        zeilen = self.ablage.alle(
            "SELECT DISTINCT objekt_id FROM gutachten_feld WHERE erfasst_am >= ?",
            (datetime.now().replace(hour=0, minute=0, second=0)).isoformat(timespec="seconds"),
        )
        for zeile in zeilen:
            try:
                web.neu_bewerten(self.k, self.ablage, int(zeile["objekt_id"]))
            except Exception:                   # noqa: BLE001
                log.exception("Neubewertung von Objekt %s fehlgeschlagen", zeile["objekt_id"])

    # -- Meldung an Home Assistant -------------------------------------------

    def melde(self, ergebnis: Ergebnis, *, fehlerhaft: bool, meldung: str = "") -> None:
        """Setzt die Sensoren. Fehlt Home Assistant, passiert schlicht nichts."""
        if not self.ha.verfuegbar:
            log.info("Home Assistant nicht angebunden (%s) - keine Sensoren gesetzt", self.ha.grund())
            return

        self.ha.binaersensor_lauf_fehlerhaft(fehlerhaft, meldung)
        if fehlerhaft:
            if self.k("homeassistant.benachrichtigen_bei_fehler", True):
                self.ha.benachrichtige(
                    "ZVG-Lauf fehlgeschlagen",
                    f"Der Suchlauf wurde abgebrochen: {meldung[:500]}\n\n"
                    "Bis zur Klaerung sind die angezeigten Zahlen veraltet.",
                )
            return

        treffer = self.ablage.alle(
            "SELECT o.aktenzeichen AS az, o.ort, o.verkehrswert AS vw, o.url,"
            "       b.hoechstgebot, b.bindende_grenze, t.datum AS termin"
            "  FROM bewertung b JOIN objekt o ON o.id = b.objekt_id"
            "  LEFT JOIN termin t ON t.objekt_id = o.id"
            " WHERE b.status = 'treffer' AND b.id IN"
            "       (SELECT max(id) FROM bewertung GROUP BY objekt_id)"
            " ORDER BY b.hoechstgebot DESC LIMIT 50"
        )
        offen = self.ablage.alle(
            "SELECT o.aktenzeichen AS az, o.ort, o.verkehrswert AS vw"
            "  FROM bewertung b JOIN objekt o ON o.id = b.objekt_id"
            " WHERE b.status = 'unvollstaendig' AND b.id IN"
            "       (SELECT max(id) FROM bewertung GROUP BY objekt_id) LIMIT 50"
        )
        naechster = self.ablage.eine(
            "SELECT t.datum, t.uhrzeit, o.aktenzeichen, o.ort FROM termin t"
            "  JOIN objekt o ON o.id = t.objekt_id"
            " WHERE t.datum >= ? ORDER BY t.datum LIMIT 1", date.today().isoformat()
        )

        self.ha.sensor_kandidaten(len(treffer), [dict(z) for z in treffer])
        self.ha.sensor_offen(len(offen), [dict(z) for z in offen])
        self.ha.sensor_naechster_termin(
            _als_zeitstempel(naechster["datum"], naechster["uhrzeit"]) if naechster else None,
            {"aktenzeichen": naechster["aktenzeichen"], "ort": naechster["ort"]} if naechster else None,
        )
        self.ha.sensor_letzter_lauf(jetzt(), {
            "gesichtet": ergebnis.gesichtet, "neu": ergebnis.neu,
            "abgelehnt": ergebnis.abgelehnt, "handpruefung": ergebnis.handpruefung,
            "treffer": ergebnis.treffer, "dauer_sekunden": round(ergebnis.dauer, 1),
        })
        self.ha.binaersensor_neuer_treffer(bool(ergebnis.neue_treffer), ergebnis.neue_treffer)

        if ergebnis.neue_treffer and self.k("homeassistant.benachrichtigen_bei_treffer", True):
            zeilen = "\n".join(
                f"- {t['az']} in {t.get('ort') or '?'}: Verkehrswert "
                f"{t.get('vw') or '?'} EUR, Hoechstgebot {t.get('hoechstgebot') or '?'} EUR"
                for t in ergebnis.neue_treffer[:5]
            )
            self.ha.benachrichtige(
                f"{len(ergebnis.neue_treffer)} neuer ZVG-Treffer",
                f"{zeilen}\n\nKein Gebot ohne Akteneinsicht.",
            )


def _als_zeitstempel(datum: str | None, uhrzeit: str | None) -> str | None:
    if not datum:
        return None
    try:
        tag = datetime.fromisoformat(str(datum)).date()
    except ValueError:
        return None
    zeit = str(uhrzeit or "00:00")[:5]
    try:
        stunde, minute = (int(x) for x in zeit.split(":"))
    except ValueError:
        stunde, minute = 0, 0
    return datetime(tag.year, tag.month, tag.day, stunde, minute).astimezone().isoformat()


# ---------------------------------------------------------------------------
#  Aufruf von der Kommandozeile
# ---------------------------------------------------------------------------


def main(argumente: list[str] | None = None) -> int:
    zerleger = argparse.ArgumentParser(description="ZVG-Suchlauf")
    zerleger.add_argument("--einmal", action="store_true", help="einen Lauf ausfuehren und beenden")
    zerleger.add_argument("--konfig", default=None, help="Pfad zu config.toml")
    zerleger.add_argument("--datenbank", default=None, help="Pfad zur SQLite-Datei")
    zerleger.add_argument("--land", action="append", help="nur dieses Land (mehrfach moeglich)")
    zerleger.add_argument("--ausfuehrlich", action="store_true")
    werte = zerleger.parse_args(argumente)

    logging.basicConfig(
        level=logging.DEBUG if werte.ausfuehrlich else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    import diagnose
    diagnose.ring_einhaengen()

    k = konfig.lade(werte.konfig)
    ablage = Ablage(werte.datenbank or str(k("ablage.datenbank")),
                    grenzen=spaltengrenzen(k))
    sweep = Sweep(k, ablage)
    try:
        ergebnis = sweep.lauf(werte.land)
    except RobotsVerbot as verbot:
        print(f"\nABBRUCH: {verbot}\n", file=sys.stderr)
        print("robots.txt ist zu respektieren. Es wird nicht weitergebaut.", file=sys.stderr)
        return 2
    except Exception as fehler:   # noqa: BLE001
        print(f"\nLauf fehlgeschlagen: {fehler}", file=sys.stderr)
        return 1
    finally:
        ablage.schliessen()

    print(
        f"Gesichtet {ergebnis.gesichtet}, neu {ergebnis.neu}, Treffer {ergebnis.treffer}, "
        f"beobachten {ergebnis.beobachten}, Handpruefung {ergebnis.handpruefung}, "
        f"abgelehnt {ergebnis.abgelehnt} in {ergebnis.dauer:.1f} s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
