"""Abnahmetests fuer Ablage, Aufgaben, Dossier und die HA-Anbindung.

Prueft die Punkte aus Paragraph 14 des Projektauftrags, die sich ohne Netz und ohne
Home Assistant pruefen lassen - die HA-Anbindung gegen einen nachgebauten
Kern, der die Aufrufe mitschreibt.
"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import aufgaben
import db
import dossier
import ha_client
import konfig
import regeln
from regeln import Herkunft, Objekt


def lade() -> konfig.Konfig:
    return konfig.lade("config.toml")


# ---------------------------------------------------------------------------
#  Nachgebauter Home-Assistant-Kern
# ---------------------------------------------------------------------------


class _KernGriff(BaseHTTPRequestHandler):
    aufrufe: list[dict] = []

    def do_POST(self) -> None:      # noqa: N802
        laenge = int(self.headers.get("Content-Length") or 0)
        rohdaten = self.rfile.read(laenge) if laenge else b"{}"
        self.__class__.aufrufe.append({
            "pfad": self.path,
            "nutzlast": json.loads(rohdaten or b"{}"),
            "berechtigung": self.headers.get("Authorization"),
        })
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args: object) -> None:
        pass


class NachgebauterKern:
    """Ein Server, der sich wie die Core-API verhaelt und mitschreibt."""

    def __enter__(self) -> "NachgebauterKern":
        _KernGriff.aufrufe = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _KernGriff)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        return self

    def __exit__(self, *_: object) -> None:
        self.server.shutdown()
        self.server.server_close()

    @property
    def aufrufe(self) -> list[dict]:
        return _KernGriff.aufrufe

    def zustand(self, entitaet: str) -> dict | None:
        for aufruf in reversed(self.aufrufe):
            if aufruf["pfad"].endswith(f"/states/{entitaet}"):
                return aufruf["nutzlast"]
        return None


class TestHomeAssistant(unittest.TestCase):
    def setUp(self) -> None:
        self.k = lade()

    def test_ohne_token_ist_nichts_verfuegbar(self) -> None:
        """Grundsatz 5: ohne HA laeuft alles weiter, es wird nur nichts gemeldet."""
        import os
        alt = {n: os.environ.pop(n, None) for n in ("SUPERVISOR_TOKEN", "ZVG_HA_TOKEN")}
        try:
            ha = ha_client.HomeAssistant(self.k)
            self.assertFalse(ha.verfuegbar)
            self.assertIsNotNone(ha.grund())
            # Ein Aufruf darf NICHT werfen, nur melden.
            self.assertFalse(ha.sensor_kandidaten(3, []).geglueckt)
        finally:
            for name, wert in alt.items():
                if wert is not None:
                    os.environ[name] = wert

    def test_fehlersensor_geht_bei_abbruch_an(self) -> None:
        """Paragraph 14: ein absichtlich herbeigefuehrter Fehler setzt
        binary_sensor.zvg_lauf_fehlerhaft auf 'on'.

        Ein Suchlauf, der still scheitert, ist schlimmer als keiner."""
        with NachgebauterKern() as kern:
            import os
            os.environ["ZVG_HA_URL"] = kern.url
            os.environ["ZVG_HA_TOKEN"] = "probe"
            try:
                ha = ha_client.HomeAssistant(self.k)
                self.assertTrue(ha.verfuegbar)
                ha.binaersensor_lauf_fehlerhaft(True, "Absichtlicher Abbruch zur Probe")
            finally:
                os.environ.pop("ZVG_HA_URL", None)
                os.environ.pop("ZVG_HA_TOKEN", None)

            zustand = kern.zustand("binary_sensor.zvg_lauf_fehlerhaft")
            self.assertIsNotNone(zustand)
            self.assertEqual(zustand["state"], "on")
            self.assertEqual(zustand["attributes"]["device_class"], "problem")
            self.assertIn("Absichtlicher Abbruch", zustand["attributes"]["meldung"])

    def test_zustand_wird_auf_255_zeichen_begrenzt(self) -> None:
        """Harte HA-Grenze: laengere Zustaende lehnt der Kern ab."""
        with NachgebauterKern() as kern:
            import os
            os.environ["ZVG_HA_URL"] = kern.url
            os.environ["ZVG_HA_TOKEN"] = "probe"
            try:
                ha = ha_client.HomeAssistant(self.k)
                ha.setze_zustand("sensor.zvg_probe", "x" * 900)
            finally:
                os.environ.pop("ZVG_HA_URL", None)
                os.environ.pop("ZVG_HA_TOKEN", None)
            zustand = kern.zustand("sensor.zvg_probe")
            self.assertLessEqual(len(zustand["state"]), 255)

    def test_hoechstens_zehn_objekte_je_attribut(self) -> None:
        """Attribute landen im Recorder. Grosse Listen blaehen ihn auf."""
        ha = ha_client.HomeAssistant(self.k)
        objekte = [{"az": f"A {i}", "ort": "X", "vw": 1000.0} for i in range(80)]
        self.assertEqual(len(ha._kurzliste(objekte)), 10)


# ---------------------------------------------------------------------------
#  Ablage und Regelstaende
# ---------------------------------------------------------------------------


class TestAblage(unittest.TestCase):
    def setUp(self) -> None:
        self.k = lade()
        self.verzeichnis = tempfile.TemporaryDirectory()
        self.ablage = db.Ablage(Path(self.verzeichnis.name) / "t.sqlite3")

    def tearDown(self) -> None:
        self.ablage.schliessen()
        self.verzeichnis.cleanup()

    def test_gleiche_konfiguration_ergibt_denselben_regelstand(self) -> None:
        erste, neu1 = self.ablage.regelstand_sichern(self.k.regelstand())
        zweite, neu2 = self.ablage.regelstand_sichern(self.k.regelstand())
        self.assertEqual(erste, zweite)
        self.assertTrue(neu1)
        self.assertFalse(neu2)

    def test_geaenderte_konfiguration_legt_neuen_regelstand_an(self) -> None:
        """Paragraph 12: Aendert sich config.toml, entsteht ein neuer Regelstand -
        und die Anwendung zeigt, welche frueheren Ablehnungen kippen wuerden."""
        alt_id, _ = self.ablage.regelstand_sichern(self.k.regelstand())

        objekt_id, _ = self.ablage.objekt_sichern(
            {"aktenzeichen": "X 9/25", "land": "sachsen", "ort": "Probe",
             "verkehrswert": 90000.0},
            {"verkehrswert": Herkunft.TREFFERLISTE.value},
        )
        bewertung = regeln.bewerte(
            Objekt(aktenzeichen="X 9/25", land="sachsen", ort="Probe", verkehrswert=90000.0),
            self.k,
        )
        self.ablage.bewertung_sichern(objekt_id, bewertung, alt_id)
        self.assertTrue(self.ablage.alle("SELECT 1 FROM ablehnung"))

        # Konfiguration aendern -> andere Pruefsumme -> neuer Regelstand.
        geaendert = Path(self.verzeichnis.name) / "config.toml"
        text = Path("config.toml").read_text(encoding="utf-8")
        geaendert.write_text(
            text.replace("mindestreserve   =  9000.0", "mindestreserve   =  5000.0"),
            encoding="utf-8",
        )
        k2 = konfig.lade(geaendert)
        self.assertNotEqual(k2.datei_hash, self.k.datei_hash)
        self.assertEqual(k2.kassengrenze, 35000.0)

        neu_id, ist_neu = self.ablage.regelstand_sichern(k2.regelstand())
        self.assertTrue(ist_neu)
        self.assertNotEqual(neu_id, alt_id)

        kippend = self.ablage.kippende_ablehnungen(neu_id)
        self.assertTrue(kippend, "Alte Ablehnungen muessen zur Neupruefung erscheinen.")
        self.assertEqual(kippend[0]["aktenzeichen"], "X 9/25")

    def test_belegter_wert_wird_nicht_ueberschrieben(self) -> None:
        """Grundsatz 4: Jede belegte Zahl schlaegt jede geschaetzte."""
        objekt_id, _ = self.ablage.objekt_sichern(
            {"aktenzeichen": "X 10/25", "land": "sachsen", "ist_miete": 2544.0},
            {"ist_miete": Herkunft.GUTACHTEN.value},
        )
        self.ablage.objekt_sichern(
            {"aktenzeichen": "X 10/25", "land": "sachsen", "ist_miete": 3000.0},
            {"ist_miete": Herkunft.GESCHAETZT.value},
        )
        zeile = self.ablage.eine("SELECT ist_miete FROM objekt WHERE id = ?", objekt_id)
        self.assertEqual(zeile["ist_miete"], 2544.0)

    def test_referenzwert_ohne_eintrag_bleibt_none(self) -> None:
        """Es wird nichts von einem aehnlichen Ort uebernommen."""
        self.assertEqual(self.ablage.marktuntergrenze("Nirgendwo"), (None, False, ""))

    def test_ungepruefter_referenzwert_ist_als_solcher_erkennbar(self) -> None:
        with self.ablage.schreiben() as verbindung:
            verbindung.execute(
                "INSERT INTO referenz_miete (ort, objektklasse, unterer_rand, quelle, ist_belegt)"
                " VALUES ('Testort', '', 4.5, 'Annahme', 0)"
            )
        wert, belegt, _ebene = self.ablage.marktuntergrenze("Testort")
        self.assertEqual(wert, 4.5)
        self.assertFalse(belegt)


# ---------------------------------------------------------------------------
#  Aufgaben und Fristen
# ---------------------------------------------------------------------------


class TestAufgaben(unittest.TestCase):
    def setUp(self) -> None:
        self.k = lade()
        self.heute = date(2026, 9, 1)
        self.objekt = {"aktenzeichen": "3 K 25/24", "ort": "Plauen", "gericht": "AG Zwickau"}

    def _titel(self, liste: list[dict]) -> list[str]:
        return [a["titel"] for a in liste]

    def test_sicherheitsleistung_zehn_tage_vor_dem_termin(self) -> None:
        """Paragraph 14: die Sicherheitsleistungsfrist erscheint zehn Tage vor dem Termin."""
        termin = self.heute + timedelta(days=20)
        liste = aufgaben.erzeuge(self.k, objekt=self.objekt, status="treffer",
                                 termin=termin.isoformat(), heute=self.heute)
        treffer = [a for a in liste if "Sicherheitsleistung" in a["titel"]]
        self.assertEqual(len(treffer), 1)
        self.assertEqual(treffer[0]["faellig"], (termin - timedelta(days=10)).isoformat())

    def test_akteneinsicht_vierzehn_tage_vor_dem_termin(self) -> None:
        termin = self.heute + timedelta(days=25)
        liste = aufgaben.erzeuge(self.k, objekt=self.objekt, status="unvollstaendig",
                                 termin=termin.isoformat(), heute=self.heute)
        treffer = [a for a in liste if "Akteneinsicht" in a["titel"]]
        self.assertEqual(treffer[0]["faellig"], (termin - timedelta(days=14)).isoformat())

    def test_keine_akteneinsicht_wenn_das_gutachten_gelesen_ist(self) -> None:
        liste = aufgaben.erzeuge(
            self.k, objekt=self.objekt, status="treffer",
            termin=(self.heute + timedelta(days=25)).isoformat(),
            gutachten_gelesen=True, heute=self.heute,
        )
        self.assertNotIn("Akteneinsicht: 3 K 25/24", self._titel(liste))

    def test_bestaetigung_erst_kurz_vor_dem_termin(self) -> None:
        """Falle 4: aufgehobene Termine. Auf einer Seite waren es sechs."""
        weit = aufgaben.erzeuge(self.k, objekt=self.objekt, status="treffer",
                                termin=(self.heute + timedelta(days=20)).isoformat(),
                                heute=self.heute)
        nah = aufgaben.erzeuge(self.k, objekt=self.objekt, status="treffer",
                               termin=(self.heute + timedelta(days=5)).isoformat(),
                               heute=self.heute)
        self.assertFalse([a for a in weit if "bestaetigen" in a["titel"]])
        self.assertTrue([a for a in nah if "bestaetigen" in a["titel"]])

    def test_weg_protokolle_zwei_tage_nach_der_akteneinsicht(self) -> None:
        erledigt = date(2026, 9, 3)
        liste = aufgaben.erzeuge(
            self.k, objekt=self.objekt, status="treffer",
            termin=(self.heute + timedelta(days=25)).isoformat(),
            akteneinsicht_erledigt_am=erledigt.isoformat(), heute=self.heute,
        )
        treffer = [a for a in liste if "WEG-Protokolle" in a["titel"]]
        self.assertEqual(treffer[0]["faellig"], (erledigt + timedelta(days=2)).isoformat())

    def test_ohne_termin_keine_terminaufgaben(self) -> None:
        self.assertEqual(
            aufgaben.erzeuge(self.k, objekt=self.objekt, status="treffer",
                             termin=None, heute=self.heute), []
        )

    def test_datumsformen(self) -> None:
        for text in ("2026-09-20", "20.09.2026", "2026-09-20T10:00:00"):
            with self.subTest(text=text):
                self.assertEqual(aufgaben.als_datum(text), date(2026, 9, 20))
        self.assertIsNone(aufgaben.als_datum("kein Datum"))


# ---------------------------------------------------------------------------
#  Dossier
# ---------------------------------------------------------------------------


class TestDossier(unittest.TestCase):
    def setUp(self) -> None:
        self.k = lade()
        self.verzeichnis = tempfile.TemporaryDirectory()
        self.ablage = db.Ablage(Path(self.verzeichnis.name) / "t.sqlite3")
        self.regelstand_id, _ = self.ablage.regelstand_sichern(self.k.regelstand())

    def tearDown(self) -> None:
        self.ablage.schliessen()
        self.verzeichnis.cleanup()

    def _anlegen(self, **zusatz) -> int:
        felder = {"aktenzeichen": "3 K 25/24", "land": "sachsen", "ort": "Plauen",
                  "verkehrswert": 17000.0, "flaeche": 69.32, "wohnungseigentum": True,
                  "gericht": "AG Zwickau"}
        felder.update(zusatz)
        quellen = {f: Herkunft.GUTACHTEN.value for f in felder if f not in ("aktenzeichen", "land")}
        objekt_id, _ = self.ablage.objekt_sichern(felder, quellen)
        objekt = Objekt(
            aktenzeichen="3 K 25/24", land="sachsen", ort="Plauen",
            verkehrswert=felder["verkehrswert"], flaeche=felder["flaeche"],
            wohnungseigentum=True, ist_miete_jahr=felder.get("ist_miete"),
            hausgeld_monat=felder.get("hausgeld"),
            quellen={f: Herkunft(v) for f, v in quellen.items()},
        )
        bewertung = regeln.bewerte(objekt, self.k)
        self.ablage.bewertung_sichern(objekt_id, bewertung, self.regelstand_id)
        return objekt_id

    def test_hoechstgebotsfeld_bleibt_leer_ohne_hausgeld(self) -> None:
        """Paragraph 10, nicht verhandelbar: Das Feld bleibt leer, solange Hausgeld
        und Ist-Miete nicht belegt sind."""
        text = dossier.erzeuge(self.k, self.ablage, self._anlegen())
        self.assertIn("Dieses Feld bleibt bewusst leer", text)
        self.assertIn("von Hand eintragen", text)
        self.assertIn("| **Höchstgebot**     |                                        |", text)

    def test_hoechstgebot_steht_wenn_beides_belegt_ist(self) -> None:
        text = dossier.erzeuge(
            self.k, self.ablage, self._anlegen(ist_miete=6000.0, hausgeld=120.0)
        )
        self.assertNotIn("Dieses Feld bleibt bewusst leer", text)
        self.assertIn("| **Höchstgebot** | **", text)

    def test_alle_abschnitte_vorhanden(self) -> None:
        text = dossier.erzeuge(self.k, self.ablage, self._anlegen())
        for abschnitt in (
            "## 0 · Entscheidungsblatt", "## 1 · Verfahren und Termin", "## 2 · Objekt",
            "## 3 · Belegstatus", "## 4 · Rechenkern", "## 5 · Höchstgebot",
            "## 6 · K.-o.-Prüfung", "## 7 · Rechtsrahmen", "## 8 · Vor dem Termin",
            "## 9 · Im Termin", "## 10 · Nach dem Zuschlag", "## 11 · Risiken",
            "## 12 · Abbruchkriterien", "## Quellen", "## Haftungsausschluss",
        ):
            with self.subTest(abschnitt=abschnitt):
                self.assertIn(abschnitt, text)

    def test_jede_zahl_in_abschnitt_zwei_traegt_ihre_quelle(self) -> None:
        text = dossier.erzeuge(self.k, self.ablage, self._anlegen())
        abschnitt = text.split("## 2 · Objekt")[1].split("## 3 ·")[0]
        zeilen = [z for z in abschnitt.splitlines() if z.startswith("| ") and "---" not in z]
        self.assertGreater(len(zeilen), 10)
        for zeile in zeilen[1:]:
            with self.subTest(zeile=zeile):
                self.assertEqual(zeile.count("|"), 4, "Feld, Wert und Quelle erwartet")

    def test_merksatz_steht_im_dossier(self) -> None:
        text = dossier.erzeuge(self.k, self.ablage, self._anlegen())
        self.assertIn("Kein Gebot ohne Akteneinsicht", text)

    def test_kontext_ausgabe(self) -> None:
        text = dossier.kontext(self.k, self.ablage, self._anlegen())
        self.assertIn("Objektdaten mit Quellen", text)
        self.assertIn("Regelkaskade", text)
        self.assertIn("Offene Punkte", text)
        self.assertIn(self.k.datei_hash, text)


if __name__ == "__main__":
    unittest.main()
