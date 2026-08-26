"""Was der Betrieb gezeigt hat.

Diese Tests stammen aus zwei Diagnoseberichten eines laufenden Add-ons.
Jeder von ihnen bewacht einen Fehler, der dort aufgefallen ist - nicht
einen ausgedachten Fall.
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path

import aufgaben
import gemeinden
import konfig
import parse
import regeln
from regeln import Herkunft, Objekt

#: Anschriften, wie die Trefferliste sie liefert - woertlich aus dem Bericht.
ANSCHRIFTEN = (
    ("Schulplatz  10, 06369 Köthen (Anhalt), OT Löbnitz",
     "Schulplatz 10", "06369", "Köthen (Anhalt)"),
    ("Köthener Straße 12, 06369 Stadt Südliches Anhalt, OT Reinsdorf",
     "Köthener Straße 12", "06369", "Stadt Südliches Anhalt"),
    ("Meiereistr. 9, 06847 Dessau-Roßlau", "Meiereistr. 9", "06847", "Dessau-Roßlau"),
    ("In den Liegen unten in den Birken, 06536 Südharz, Questenberg",
     "In den Liegen unten in den Birken", "06536", "Südharz"),
    ("Barbarossastraße, 06526 Sangerhausen", "Barbarossastraße", "06526", "Sangerhausen"),
    ("Dr.-Külz-Straße 166, 06528 Edersleben", "Dr.-Külz-Straße 166", "06528", "Edersleben"),
    ("Schmiedgasse  158, 06528 Brücken-Hackpfüffel, Brücken",
     "Schmiedgasse 158", "06528", "Brücken-Hackpfüffel"),
)


class TestAnschrift(unittest.TestCase):
    """Ort und Postleitzahl stehen nicht in eigenen Feldern, sondern in der
    Anschrift. Ohne diese Zerlegung blieb B.6 bei allen 791 Objekten offen."""

    def test_zerlegung(self) -> None:
        for text, strasse, plz, ort in ANSCHRIFTEN:
            with self.subTest(text=text):
                ergebnis = parse.zerlege_anschrift(text)
                self.assertEqual(ergebnis["strasse"], strasse)
                self.assertEqual(ergebnis["plz"], plz)
                self.assertEqual(ergebnis["ort"], ort)

    def test_ortsteil_wird_nicht_fuer_den_ort_gehalten(self) -> None:
        """'OT Löbnitz' ist ein Ortsteil, nicht die Gemeinde."""
        ergebnis = parse.zerlege_anschrift(ANSCHRIFTEN[0][0])
        self.assertEqual(ergebnis["ort"], "Köthen (Anhalt)")
        self.assertIn("Löbnitz", ergebnis["ortsteil"] or "")

    def test_ohne_muster_bleibt_der_text_die_strasse(self) -> None:
        ergebnis = parse.zerlege_anschrift("Nur eine Strasse ohne alles")
        self.assertEqual(ergebnis["strasse"], "Nur eine Strasse ohne alles")
        self.assertIsNone(ergebnis["ort"])
        self.assertIsNone(ergebnis["plz"])

    def test_leere_anschrift(self) -> None:
        for wert in (None, "", "   "):
            with self.subTest(wert=wert):
                self.assertIsNone(parse.zerlege_anschrift(wert)["ort"])

    def test_orte_sind_im_register_auffindbar(self) -> None:
        datei = Path(__file__).with_name("gemeinden.csv")
        if not datei.exists():
            self.skipTest("gemeinden.csv fehlt")
        verzeichnis = gemeinden.lade(datei)
        for text, _, _, _ in ANSCHRIFTEN:
            ort = parse.zerlege_anschrift(text)["ort"]
            with self.subTest(ort=ort):
                self.assertIsNotNone(verzeichnis.finde(ort, "sachsen-anhalt"),
                                     f"{ort!r} nicht im Register gefunden")

    def test_vorangestelltes_stadt_findet_trotzdem(self) -> None:
        """Die Liste schreibt 'Stadt Südliches Anhalt', das Register
        'Südliches Anhalt, Stadt'."""
        self.assertTrue(set(gemeinden.schluessel_varianten("Stadt Südliches Anhalt"))
                        & set(gemeinden.schluessel_varianten("Südliches Anhalt, Stadt")))

    def test_stadt_wehlen_bleibt_auffindbar(self) -> None:
        """Genau eine Gemeinde heisst wirklich 'Stadt Wehlen'. Das
        Abstreifen erzeugt eine ZUSAETZLICHE Variante, ersetzt nicht."""
        varianten = gemeinden.schluessel_varianten("Stadt Wehlen, Stadt")
        self.assertIn("stadt wehlen", varianten)
        self.assertIn("wehlen", varianten)


class TestDatumsmarke(unittest.TestCase):
    """Die Liste liefert '$D2026-10-15T08:00:00.000Z'. Ohne das Abstreifen
    war kein Termin deutbar und es entstand keine einzige Aufgabe."""

    def test_marke_wird_abgestreift(self) -> None:
        self.assertEqual(aufgaben.als_datum("$D2026-10-15T08:00:00.000Z"),
                         date(2026, 10, 15))

    def test_millisekunden_und_z(self) -> None:
        for text in ("2026-09-03T08:00:00.000Z", "2026-09-03T08:00:00Z",
                     "2026-09-03T08:00:00+00:00"):
            with self.subTest(text=text):
                self.assertEqual(aufgaben.als_datum(text), date(2026, 9, 3))

    def test_bisherige_formen_gehen_weiter(self) -> None:
        for text in ("2026-09-20", "20.09.2026", "2026-09-20T10:00:00"):
            with self.subTest(text=text):
                self.assertEqual(aufgaben.als_datum(text), date(2026, 9, 20))

    def test_unlesbares_bleibt_none(self) -> None:
        for text in ("kein Datum", "$D", "", "demnächst"):
            with self.subTest(text=text):
                self.assertIsNone(aufgaben.als_datum(text))


class TestNachgetrageneEinstellungen(unittest.TestCase):
    """config.toml wird bei einem Update absichtlich nie ueberschrieben.

    Im Betrieb lief deshalb monatelang die Erstfassung: der Deckel auf das
    Hoechstgebot war abgeschaltet und die Dossier-Erzeugung brach ab.
    """

    ERSTFASSUNG = "46cca02:config.toml"

    def setUp(self) -> None:
        ergebnis = subprocess.run(["git", "show", self.ERSTFASSUNG],
                                  capture_output=True, text=True)
        if ergebnis.returncode != 0:
            self.skipTest("Die Erstfassung ist in dieser Arbeitskopie nicht greifbar.")
        self.verzeichnis = tempfile.TemporaryDirectory()
        self.pfad = Path(self.verzeichnis.name) / "config.toml"
        self.pfad.write_text(ergebnis.stdout, encoding="utf-8")

    def tearDown(self) -> None:
        self.verzeichnis.cleanup()

    def test_fehlende_werden_erkannt(self) -> None:
        namen = [name for name, _ in konfig.fehlende_schluessel(self.pfad)]
        self.assertIn("kasse.hoechstgebot_deckel_vw", namen)
        self.assertIn("dossier.gebotsanteile", namen)

    def test_nachtragen_macht_die_fassung_vollstaendig(self) -> None:
        nachgetragen, sicherung = konfig.ergaenze_fehlende(self.pfad)
        self.assertTrue(nachgetragen)
        self.assertTrue(sicherung.exists())
        self.assertEqual(konfig.fehlende_schluessel(self.pfad), [])

        k = konfig.lade(self.pfad)
        self.assertEqual(k("kasse.hoechstgebot_deckel_vw"), 1.0)
        self.assertTrue(k("dossier.gebotsanteile"))

    def test_eigene_aenderungen_bleiben_stehen(self) -> None:
        """Das ist der Grund, warum nicht einfach ueberschrieben wird."""
        self.pfad.write_text(
            self.pfad.read_text(encoding="utf-8")
            .replace("mindestreserve   =  9000.0", "mindestreserve   =  7500.0"),
            encoding="utf-8")
        konfig.ergaenze_fehlende(self.pfad)
        k = konfig.lade(self.pfad)
        self.assertEqual(k("kasse.mindestreserve"), 7500.0)
        self.assertEqual(k.kassengrenze, 32500.0)

    def test_kommentare_bleiben_erhalten(self) -> None:
        vorher = self.pfad.read_text(encoding="utf-8").count("#")
        konfig.ergaenze_fehlende(self.pfad)
        self.assertGreaterEqual(self.pfad.read_text(encoding="utf-8").count("#"), vorher)

    def test_zweiter_durchgang_aendert_nichts(self) -> None:
        konfig.ergaenze_fehlende(self.pfad)
        inhalt = self.pfad.read_text(encoding="utf-8")
        nachgetragen, sicherung = konfig.ergaenze_fehlende(self.pfad)
        self.assertEqual(nachgetragen, [])
        self.assertIsNone(sicherung)
        self.assertEqual(self.pfad.read_text(encoding="utf-8"), inhalt)

    def test_vollstaendige_fassung_meldet_nichts(self) -> None:
        self.assertEqual(konfig.fehlende_schluessel("config.toml"), [])


class TestDurchstich(unittest.TestCase):
    """Ein echtes Objekt aus dem Bericht, den ganzen Weg."""

    def setUp(self) -> None:
        self.k = konfig.lade("config.toml")
        datei = Path(__file__).with_name("gemeinden.csv")
        if not datei.exists():
            self.skipTest("gemeinden.csv fehlt")
        self.verzeichnis = gemeinden.lade(datei)

    def _bewerte(self, anschrift: str, verkehrswert: float, objektart: str):
        anteile = parse.zerlege_anschrift(anschrift)
        gemeinde = self.verzeichnis.finde(anteile["ort"], "sachsen-anhalt")
        objekt = Objekt(
            aktenzeichen="0000 K 0000-2025", land="sachsen-anhalt",
            ort=anteile["ort"], plz=anteile["plz"], strasse=anteile["strasse"],
            objektart=objektart, verkehrswert=verkehrswert,
            einwohner=gemeinde.einwohner if gemeinde else None,
            quellen={"verkehrswert": Herkunft.TREFFERLISTE,
                     "einwohner": Herkunft.AMTLICH},
        )
        return regeln.bewerte(objekt, self.k)

    def test_kleine_gemeinde_wird_jetzt_abgelehnt(self) -> None:
        """Edersleben hat 916 Einwohner. Vorher blieb B.6 offen, weil der
        Ort gar nicht ankam."""
        bewertung = self._bewerte("Dr.-Külz-Straße 166, 06528 Edersleben",
                                  36000.0, "Einfamilienhaus")
        b6 = [f for f in bewertung.kaskade if f.regel == "B6"][0]
        self.assertIs(b6.ergebnis, regeln.Ergebnis.VERLETZT)
        self.assertIs(bewertung.status, regeln.Status.ABGELEHNT)

    def test_grosse_gemeinde_haelt(self) -> None:
        bewertung = self._bewerte("Meiereistr. 9, 06847 Dessau-Roßlau",
                                  35600.0, "Einfamilienhaus")
        b6 = [f for f in bewertung.kaskade if f.regel == "B6"][0]
        self.assertIs(b6.ergebnis, regeln.Ergebnis.ERFUELLT)

    def test_hoechstgebot_haengt_am_objekt(self) -> None:
        """Vorher stand fuer alle 791 Objekte dasselbe Hoechstgebot."""
        klein = self._bewerte("Barbarossastraße, 06526 Sangerhausen", 2700.0, "Garage")
        gross = self._bewerte("Meiereistr. 9, 06847 Dessau-Roßlau", 35600.0,
                              "Einfamilienhaus")
        self.assertEqual(klein.hoechstgebot, 2700.0)
        self.assertEqual(klein.bindende_grenze, "verkehrswert")
        self.assertNotEqual(klein.hoechstgebot, gross.hoechstgebot)

    def test_einfamilienhaus_ist_kein_wohnungseigentum(self) -> None:
        """Damit faellt kein Hausgeldvorrecht an - und genau das machte die
        Kassenrechnung vorher objektunabhaengig."""
        bewertung = self._bewerte("Meiereistr. 9, 06847 Dessau-Roßlau", 35600.0,
                                  "Einfamilienhaus")
        b8 = [f for f in bewertung.kaskade if f.regel == "B8"][0]
        self.assertIs(b8.ergebnis, regeln.Ergebnis.NICHT_ANWENDBAR)


if __name__ == "__main__":
    unittest.main()
