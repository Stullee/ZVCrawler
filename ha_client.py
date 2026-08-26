"""Alle Home-Assistant-Aufrufe - und zwar nur hier.

Grundsatz 5: Die Anwendung darf nicht von Home Assistant abhaengen. Sie ist
ein gewoehnlicher Docker-Dienst mit eigener Oberflaeche; das Add-on ist nur
die Verpackung. Faellt HA weg, laeuft alles weiter - dieses Modul meldet
dann nur, dass es nichts melden konnte.

Zwei harte Grenzen von HA:
  - state darf hoechstens 255 Zeichen lang sein. Niemals die Objektliste
    dort hineinschreiben.
  - Attribute landen in der Recorder-Datenbank. Grosse Listen blaehen sie
    auf, also hoechstens zehn Objekte (max_objekte_je_attribut).
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from konfig import Konfig

log = logging.getLogger("zvg.ha")


@dataclass
class Meldung:
    """Ergebnis eines HA-Aufrufs. Ein Fehlschlag ist kein Absturz."""

    geglueckt: bool
    text: str = ""


class HomeAssistant:
    """Zugriff auf die Core-API ueber den Supervisor-Proxy.

    Im Add-on liegt der Token in SUPERVISOR_TOKEN und die Basis unter
    http://supervisor/core/api - ein eigener Long-Lived Token ist dann
    nicht noetig. Ausserhalb koennen ZVG_HA_URL und ZVG_HA_TOKEN gesetzt
    werden.
    """

    def __init__(self, k: Konfig) -> None:
        self.k = k
        self.basis = os.environ.get("ZVG_HA_URL") or str(k("homeassistant.basis_url"))
        self.token = os.environ.get("SUPERVISOR_TOKEN") or os.environ.get("ZVG_HA_TOKEN") or ""
        self.max_state = int(k("homeassistant.max_state_zeichen", 255))
        self.max_objekte = int(k("homeassistant.max_objekte_je_attribut", 10))

    @property
    def verfuegbar(self) -> bool:
        return bool(self.k("homeassistant.aktiv", False)) and bool(self.token)

    def grund(self) -> str | None:
        if not self.k("homeassistant.aktiv", False):
            return "In config.toml ist [homeassistant] aktiv = false gesetzt."
        if not self.token:
            return "Weder SUPERVISOR_TOKEN noch ZVG_HA_TOKEN ist gesetzt."
        return None

    # -- Grundlegender Aufruf ------------------------------------------------

    def _ruf(self, pfad: str, nutzlast: dict[str, Any] | None = None) -> Meldung:
        if not self.verfuegbar:
            return Meldung(False, self.grund() or "Home Assistant nicht erreichbar.")
        ziel = f"{self.basis.rstrip('/')}/{pfad.lstrip('/')}"
        daten = json.dumps(nutzlast, ensure_ascii=False).encode("utf-8") if nutzlast else None
        anfrage = urllib.request.Request(
            ziel,
            data=daten,
            method="POST" if daten else "GET",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(anfrage, timeout=20) as antwort:
                return Meldung(True, antwort.read().decode("utf-8", "replace")[:500])
        except urllib.error.HTTPError as fehler:
            text = fehler.read().decode("utf-8", "replace")[:300]
            log.warning("HA %s -> %s %s", pfad, fehler.code, text)
            return Meldung(False, f"HTTP {fehler.code}: {text}")
        except (urllib.error.URLError, OSError, TimeoutError) as fehler:
            log.warning("HA %s nicht erreichbar: %s", pfad, fehler)
            return Meldung(False, str(fehler))

    def setze_zustand(
        self, entitaet: str, zustand: Any, attribute: dict[str, Any] | None = None
    ) -> Meldung:
        """Schreibt einen Sensorzustand.

        Der Zustand wird auf max_state Zeichen gekuerzt - HA lehnt laengere
        Werte ab, und ein abgelehnter Sensor ist ein stiller Sensor.
        """
        text = "" if zustand is None else str(zustand)
        if len(text) > self.max_state:
            log.error(
                "Zustand fuer %s ist %d Zeichen lang (Grenze %d) und wird gekuerzt. "
                "Lange Inhalte gehoeren in die Attribute.",
                entitaet, len(text), self.max_state,
            )
            text = text[: self.max_state]
        return self._ruf(
            f"states/{entitaet}",
            {"state": text, "attributes": attribute or {}},
        )

    # -- Die Sensoren aus Paragraph 8 ----------------------------------------

    def _kurzliste(self, objekte: list[dict[str, Any]], knapp: bool = False) -> list[dict[str, Any]]:
        """Hoechstens max_objekte Eintraege, und die auch nur gekuerzt.

        Attribute landen im Recorder. Wer hier die volle Liste hineinschreibt,
        blaeht die Datenbank auf.
        """
        felder = ("az", "ort", "vw") if knapp else (
            "az", "ort", "vw", "hoechstgebot", "bindende_grenze", "termin", "url"
        )
        return [
            {feld: objekt.get(feld) for feld in felder if objekt.get(feld) is not None}
            for objekt in objekte[: self.max_objekte]
        ]

    def sensor_kandidaten(self, anzahl: int, objekte: list[dict[str, Any]]) -> Meldung:
        return self.setze_zustand(
            "sensor.zvg_kandidaten", anzahl,
            {
                "friendly_name": "ZVG Kandidaten",
                "icon": "mdi:gavel",
                "objekte": self._kurzliste(objekte),
                "hinweis": "Kein Gebot ohne Akteneinsicht.",
            },
        )

    def sensor_offen(self, anzahl: int, objekte: list[dict[str, Any]]) -> Meldung:
        return self.setze_zustand(
            "sensor.zvg_offen", anzahl,
            {
                "friendly_name": "ZVG Handpruefung",
                "icon": "mdi:file-question-outline",
                "objekte": self._kurzliste(objekte, knapp=True),
            },
        )

    def sensor_naechster_termin(self, zeitstempel: str | None, objekt: dict[str, Any] | None) -> Meldung:
        return self.setze_zustand(
            "sensor.zvg_naechster_termin", zeitstempel or "unknown",
            {
                "friendly_name": "ZVG naechster Termin",
                "device_class": "timestamp",
                "icon": "mdi:calendar-clock",
                "objekt": objekt or {},
            },
        )

    def sensor_letzter_lauf(self, zeitstempel: str, kennzahlen: dict[str, Any]) -> Meldung:
        return self.setze_zustand(
            "sensor.zvg_letzter_lauf", zeitstempel,
            {
                "friendly_name": "ZVG letzter Lauf",
                "device_class": "timestamp",
                "icon": "mdi:clock-check-outline",
                **kennzahlen,
            },
        )

    def binaersensor_neuer_treffer(self, an: bool, objekte: list[dict[str, Any]]) -> Meldung:
        return self.setze_zustand(
            "binary_sensor.zvg_neuer_treffer", "on" if an else "off",
            {
                "friendly_name": "ZVG neuer Treffer",
                "icon": "mdi:new-box",
                "objekte": self._kurzliste(objekte),
            },
        )

    def binaersensor_lauf_fehlerhaft(self, an: bool, meldung: str = "") -> Meldung:
        """Der letzte Sensor ist nicht optional.

        Ein Suchlauf, der still scheitert, ist schlimmer als keiner - er
        erzeugt den Eindruck, es gaebe nichts.
        """
        return self.setze_zustand(
            "binary_sensor.zvg_lauf_fehlerhaft", "on" if an else "off",
            {
                "friendly_name": "ZVG Lauf fehlerhaft",
                "device_class": "problem",
                "icon": "mdi:alert-circle-outline",
                "meldung": meldung[:1000],
            },
        )

    # -- Benachrichtigungen --------------------------------------------------

    def benachrichtige(self, titel: str, text: str) -> Meldung:
        """Nur bei neuen Treffern und bei fehlgeschlagenen Laeufen.

        Eine Meldung, die jeden Morgen 'nichts gefunden' sagt, wird nach
        einer Woche weggewischt - und dann auch die eine, die zaehlt.
        """
        dienst = str(self.k("homeassistant.benachrichtigung_dienst"))
        return self._ruf(f"services/{dienst}", {"title": titel, "message": text})
