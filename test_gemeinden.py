"""Tests fuer das Gemeindeverzeichnis (Regel B.6).

Die Einwohnerzahlen stammen aus dem amtlichen Gemeindeverzeichnis des
Statistischen Bundesamtes (GV100AD). Sie sind belegt - und die Anwendung
muss das auch so ausweisen.
"""

from __future__ import annotations

import unittest
from pathlib import Path

import gemeinden
import gemeinden_import
import konfig
import regeln
from regeln import Herkunft, Objekt

CSV = Path(__file__).with_name("gemeinden.csv")


class TestSchluessel(unittest.TestCase):
    """Die Trefferlisten schreiben Orte anders als das amtliche Verzeichnis."""

    def _trifft(self, amtlich: str, anfrage: str) -> bool:
        return bool(set(gemeinden.schluessel_varianten(amtlich))
                    & set(gemeinden.schluessel_varianten(anfrage)))

    def test_amtliche_zusaetze_werden_abgestreift(self) -> None:
        for amtlich, anfrage in (
            ("Chemnitz, Stadt", "Chemnitz"),
            ("Plauen, Stadt, Hochschulstadt", "Plauen"),
            ("Altenburg, Stadt", "Altenburg"),
        ):
            with self.subTest(amtlich=amtlich):
                self.assertTrue(self._trifft(amtlich, anfrage))

    def test_umlaut_und_umschrift_treffen_sich(self) -> None:
        for amtlich, anfrage in (
            ("Görlitz, Stadt", "Goerlitz"),
            ("Görlitz, Stadt", "Görlitz"),
            ("Köthen (Anhalt), Stadt", "Koethen"),
            ("Weißwasser/O.L., Stadt", "Weisswasser"),
        ):
            with self.subTest(amtlich=amtlich):
                self.assertTrue(self._trifft(amtlich, anfrage))

    def test_klammerzusatz_ist_entbehrlich(self) -> None:
        self.assertTrue(self._trifft("Halle (Saale), Stadt", "Halle"))
        self.assertTrue(self._trifft("Waren (Müritz), Stadt", "Waren"))

    def test_vorangestellter_beiname_ist_entbehrlich(self) -> None:
        self.assertTrue(self._trifft("Lutherstadt Wittenberg, Stadt", "Wittenberg"))

    def test_echte_doppelvokale_bleiben_unangetastet(self) -> None:
        """Eine Faltung 'ue -> u' machte aus Plauen ein 'Plaun'.
        Deshalb wird nicht gefaltet, sondern es werden beide Formen erzeugt."""
        self.assertIn("plauen", gemeinden.schluessel_varianten("Plauen, Stadt"))
        self.assertIn("neuenhagen bei berlin",
                      gemeinden.schluessel_varianten("Neuenhagen bei Berlin"))
        self.assertNotIn("plaun", gemeinden.schluessel_varianten("Plauen, Stadt"))


class TestVerzeichnis(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not CSV.exists():
            raise unittest.SkipTest("gemeinden.csv fehlt")
        cls.verzeichnis = gemeinden.lade(CSV)

    def test_die_fuenf_laender_sind_vertreten(self) -> None:
        laender = {g.land for g in self.verzeichnis.eintraege}
        self.assertEqual(laender, {"brandenburg", "mecklenburg-vorpommern", "sachsen",
                                   "sachsen-anhalt", "thueringen"})

    def test_orte_der_vier_exposes(self) -> None:
        """Alle vier Testexemplare muessen auffindbar sein."""
        for ort, land, mindestens in (("Plauen", "sachsen", 60000),
                                      ("Chemnitz", "sachsen", 240000),
                                      ("Altenburg", "thueringen", 30000),
                                      ("Greiz", "thueringen", 19000)):
            with self.subTest(ort=ort):
                gemeinde = self.verzeichnis.finde(ort, land)
                self.assertIsNotNone(gemeinde, f"{ort} nicht gefunden")
                self.assertGreaterEqual(gemeinde.einwohner, mindestens)
                self.assertTrue(gemeinde.ist_belegt)

    def test_werte_stimmen_mit_dem_register(self) -> None:
        """Stichproben gegen den Gebietsstand 31.08.2026."""
        for ort, land, einwohner in (("Chemnitz", "sachsen", 247252),
                                     ("Plauen", "sachsen", 64893),
                                     ("Greiz", "thueringen", 19136),
                                     ("Altenburg", "thueringen", 30867)):
            with self.subTest(ort=ort):
                self.assertEqual(self.verzeichnis.finde(ort, land).einwohner, einwohner)

    def test_mehrdeutiger_name_wird_nicht_geraten(self) -> None:
        """Grundsatz 2: 'Neustadt' gibt es mehrfach - dann lieber None."""
        self.assertTrue(self.verzeichnis.ist_mehrdeutig("Neustadt"))
        self.assertIsNone(self.verzeichnis.finde("Neustadt"))

    def test_unbekannter_ort_bleibt_none(self) -> None:
        self.assertIsNone(self.verzeichnis.finde("Gibtsnichtstadt", "sachsen"))

    def test_fehlende_datei_ist_kein_absturz(self) -> None:
        leer = gemeinden.lade(Path("/gibt/es/nicht/gemeinden.csv"))
        self.assertEqual(len(leer), 0)
        self.assertIsNone(leer.finde("Chemnitz"))


class TestRegelB6(unittest.TestCase):
    """Die Zahl muss auch in der Kaskade ankommen - und als belegt gelten."""

    @classmethod
    def setUpClass(cls) -> None:
        if not CSV.exists():
            raise unittest.SkipTest("gemeinden.csv fehlt")
        cls.k = konfig.lade("config.toml")
        cls.verzeichnis = gemeinden.lade(CSV)

    def _befund(self, ort: str, land: str):
        gemeinde = self.verzeichnis.finde(ort, land)
        objekt = Objekt(
            aktenzeichen="X 1/25", land=land, ort=ort,
            einwohner=gemeinde.einwohner if gemeinde else None,
            quellen={"einwohner": Herkunft.AMTLICH} if gemeinde else {},
        )
        bewertung = regeln.bewerte(objekt, self.k)
        return [f for f in bewertung.kaskade if f.regel == "B6"][0]

    def test_grosse_stadt_erfuellt_b6(self) -> None:
        self.assertIs(self._befund("Chemnitz", "sachsen").ergebnis, regeln.Ergebnis.ERFUELLT)

    def test_greiz_liegt_knapp_darueber(self) -> None:
        """19.136 Einwohner - ueber der Schwelle von 15.000."""
        self.assertIs(self._befund("Greiz", "thueringen").ergebnis, regeln.Ergebnis.ERFUELLT)

    def test_kleine_gemeinde_reisst_b6(self) -> None:
        klein = next(g for g in self.verzeichnis.eintraege
                     if g.einwohner is not None and g.einwohner < 1000)
        befund = self._befund(klein.ort, klein.land)
        self.assertIn(befund.ergebnis, (regeln.Ergebnis.VERLETZT, regeln.Ergebnis.OFFEN))

    def test_unbekannter_ort_laesst_b6_offen_statt_abzulehnen(self) -> None:
        """Grundsatz 1: Eine Luecke ist kein Nein."""
        befund = self._befund("Gibtsnichtstadt", "sachsen")
        self.assertIs(befund.ergebnis, regeln.Ergebnis.OFFEN)
        self.assertFalse(befund.lehnt_ab)

    def test_amtliche_herkunft_gilt_als_belegt(self) -> None:
        self.assertTrue(Herkunft.AMTLICH.ist_belegt)
        self.assertGreater(Herkunft.AMTLICH.rang, Herkunft.VORLAGE.rang)
        self.assertGreater(Herkunft.AMTLICH.rang, Herkunft.GESCHAETZT.rang)


class TestImporteur(unittest.TestCase):
    """Die Spaltengrenzen des GV100AD-Satzformats."""

    #: Ein nachgebauter Satz, gegen die echte Datei geprueft.
    SATZ = ("6020260831145110000000Chemnitz, Stadt"
            + " " * 85
            + "61    000000221030000024725200000121655    09111*****  3214122007301161")

    def test_felder_werden_richtig_geschnitten(self) -> None:
        f = gemeinden_import.feld
        self.assertEqual(f(self.SATZ, "satzart"), "60")
        self.assertEqual(f(self.SATZ, "gebietsstand"), "20260831")
        self.assertEqual(f(self.SATZ, "land"), "14")
        self.assertEqual(f(self.SATZ, "name"), "Chemnitz, Stadt")
        self.assertEqual(gemeinden_import.ganzzahl(f(self.SATZ, "einwohner")), 247252)
        self.assertEqual(gemeinden_import.ganzzahl(f(self.SATZ, "flaeche_ha")), 22103)
        self.assertEqual(f(self.SATZ, "plz"), "09111")

    def test_leeres_feld_wird_none_und_nicht_null(self) -> None:
        """Eine fehlende Einwohnerzahl ist nicht 'null Einwohner'."""
        self.assertIsNone(gemeinden_import.ganzzahl("           "))
        self.assertIsNone(gemeinden_import.ganzzahl("00000000000"))
        self.assertEqual(gemeinden_import.ganzzahl("00000247252"), 247252)

    def test_nur_die_fuenf_suchlaender(self) -> None:
        self.assertEqual(set(gemeinden_import.LAENDER.values()),
                         {"brandenburg", "mecklenburg-vorpommern", "sachsen",
                          "sachsen-anhalt", "thueringen"})


if __name__ == "__main__":
    unittest.main()
