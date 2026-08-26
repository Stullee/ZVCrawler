"""Phase 2: Der Gutachtenleser gegen die vier echten Exposes.

Paragraph 14: Die vier Exposes werden korrekt gelesen, EINSCHLIESSLICH der Faelle,
in denen None das richtige Ergebnis ist.

Diese Tests laufen ohne Modellaufruf - allein mit den Suchmustern aus
parse.py. Fehlen die PDFs, werden sie uebersprungen.
"""

from __future__ import annotations

import shutil
import unittest
from pathlib import Path

import gutachten
import konfig

EXPOSES = Path(__file__).with_name("exposes")


def lade() -> konfig.Konfig:
    return konfig.lade("config.toml")


class _Grundlage(unittest.TestCase):
    datei = ""

    @classmethod
    def setUpClass(cls) -> None:
        if not cls.datei:
            return
        pfad = EXPOSES / cls.datei
        if not pfad.exists():
            raise unittest.SkipTest(f"{pfad} fehlt")
        if shutil.which("pdftotext") is None:
            raise unittest.SkipTest("pdftotext ist nicht installiert (poppler-utils)")
        cls.k = lade()
        cls.ergebnis = gutachten.lies(pfad, cls.k, modell=None, nur_muster=True)

    def wert(self, feld: str):
        return self.ergebnis.wert(feld)

    def pruefe(self, feld: str, erwartet) -> None:
        self.assertEqual(self.wert(feld), erwartet, f"Feld {feld}")

    def hat_zitat(self, feld: str) -> None:
        """Ein Feld ohne Zitat wird verworfen - hier also: Zitat muss da sein."""
        eintrag = self.ergebnis.felder.get(feld)
        self.assertIsNotNone(eintrag, f"{feld} fehlt")
        self.assertTrue(eintrag.zitat.strip(), f"{feld} ohne Zitat")
        self.assertTrue(eintrag.zitat_geprueft, f"{feld}: Zitat nicht gegen den Text geprueft")


class TestPlauen(_Grundlage):
    """3 K 25/24 - boG 22.000, Vervielfaeltiger 4,54, Flaeche 69,32,
    Innenbesichtigung ja, Denkmalschutz nein."""

    datei = "plauen_3-K-25-24.pdf"

    def test_bog_instandsetzung(self) -> None:
        self.pruefe("bog_instandsetzung", 22000.0)
        self.hat_zitat("bog_instandsetzung")

    def test_vervielfaeltiger(self) -> None:
        self.pruefe("vervielfaeltiger", 4.54)
        self.hat_zitat("vervielfaeltiger")

    def test_wohnflaeche(self) -> None:
        """Die Falle: 'Groesse der Einheit: . Nr. 6' darf NICHT als 6 m2 gelesen werden."""
        self.pruefe("flaeche", 69.32)

    def test_innenbesichtigung_ja(self) -> None:
        self.pruefe("innenbesichtigung", True)

    def test_denkmalschutz_nein(self) -> None:
        """Der KI-Block der Trefferliste meldet hier faelschlich 'Denkmalschutz: Ja'.
        Das Gutachten sagt ausdruecklich nein - und das Gutachten gilt."""
        self.pruefe("denkmal", False)

    def test_keine_jahresmiete(self) -> None:
        """Entscheidend: die Tabellenzeile 'Rohertragsvervielfaeltiger
        (Verkehrswert / Jahreskaltmiete) 4,54' ist KEINE Miete. Wer sie so
        liest, rechnet um das Dreissigfache falsch."""
        self.assertIsNone(self.wert("ist_miete_jahr"))

    def test_zustandstext_woertlich(self) -> None:
        gesamt = " ".join(self.ergebnis.zustandstexte.values())
        self.assertIn("nicht wirtschaftlich vermietbar", gesamt)
        self.assertIn("Hausschwamm", gesamt)


class TestChemnitz(_Grundlage):
    """24 K 291/24 - Ist-Miete 2.544 EUR/a im Klartext, KEIN Vervielfaeltiger,
    MEA 58/1.000, Denkmalschutz ja, Flaeche 44,25."""

    datei = "chemnitz_24-K-291-24.pdf"

    def test_jahresmiete_im_klartext(self) -> None:
        self.pruefe("ist_miete_jahr", 2544.0)
        self.hat_zitat("ist_miete_jahr")

    def test_kein_vervielfaeltiger(self) -> None:
        """Chemnitz ist die Falle: hier steht die Jahresmiete direkt."""
        self.assertIsNone(self.wert("vervielfaeltiger"))

    def test_miteigentumsanteil(self) -> None:
        self.assertEqual(self.wert("mea"), "58 / 1.000")

    def test_denkmalschutz_ja(self) -> None:
        self.pruefe("denkmal", True)

    def test_wohnflaeche(self) -> None:
        self.pruefe("flaeche", 44.25)

    def test_baujahr_und_sanierung(self) -> None:
        self.pruefe("baujahr", 1912)
        self.pruefe("sanierungsjahr", 1998)


class TestAltenburg(_Grundlage):
    """K 2/25 - Baujahr 1908, kein Hausgeld, keine Ist-Miete,
    'Sanierungen seit 1995 keine', Ausstattung 'mittelmaessig',
    Besonderheiten 'keine'."""

    datei = "altenburg_K-2-25.pdf"

    def test_kein_hausgeld(self) -> None:
        self.assertIsNone(self.wert("hausgeld_monat"))

    def test_keine_ist_miete(self) -> None:
        self.assertIsNone(self.wert("ist_miete_jahr"))

    def test_kein_bog(self) -> None:
        self.assertIsNone(self.wert("bog_instandsetzung"))

    def test_wohnflaeche(self) -> None:
        self.pruefe("flaeche", 55.70)

    def test_baujahr(self) -> None:
        self.pruefe("baujahr", 1908)

    def test_vermietet(self) -> None:
        self.pruefe("vermietet", True)
        self.pruefe("leerstand", False)

    def test_zustandstext(self) -> None:
        gesamt = " ".join(self.ergebnis.zustandstexte.values())
        self.assertIn("mittelmäßig", gesamt)
        self.assertIn("seit 1995 keine", gesamt)


class TestGreiz(_Grundlage):
    """K 34/25 - reines Bild-PDF. Keine Wohnflaeche, kein boG:
    muss sauber None liefern statt zu erfinden."""

    datei = "greiz_K-34-25.pdf"

    def test_keine_textebene(self) -> None:
        self.assertFalse(self.ergebnis.hat_textebene)
        self.assertTrue(any("keine Textebene" in h for h in self.ergebnis.hinweise))

    def test_keine_wohnflaeche(self) -> None:
        self.assertIsNone(self.wert("flaeche"))

    def test_kein_bog(self) -> None:
        self.assertIsNone(self.wert("bog_instandsetzung"))

    def test_nichts_wird_erfunden(self) -> None:
        """Ohne Textebene und ohne Modell darf kein einziges Feld entstehen."""
        self.assertEqual(self.ergebnis.felder, {})


class TestGrenzen(unittest.TestCase):
    """Ein Wert ausserhalb der Plausibilitaetsgrenzen wird VERWORFEN,
    nicht zurechtgebogen. Ein falscher Wert ist schlimmer als gar keiner."""

    def setUp(self) -> None:
        self.k = lade()

    def test_grenzen_stehen_in_der_konfiguration(self) -> None:
        self.assertEqual(self.k("gutachten.grenzen.flaeche"), [8.0, 400.0])
        self.assertEqual(self.k("gutachten.grenzen.vervielfaeltiger"), [1.0, 40.0])

    def test_wert_ausserhalb_wird_verworfen(self) -> None:
        self.assertIsNone(gutachten._pruefe_grenzen("flaeche", 4.0, self.k))
        self.assertIsNone(gutachten._pruefe_grenzen("ist_miete_jahr", 4.54, self.k))
        self.assertEqual(gutachten._pruefe_grenzen("flaeche", 69.32, self.k), 69.32)

    def test_wahrheitswerte_bleiben_unangetastet(self) -> None:
        self.assertIs(gutachten._pruefe_grenzen("denkmal", True, self.k), True)


class TestZitatpruefung(unittest.TestCase):
    """Ein Feld ohne im Text auffindbares Zitat wird verworfen."""

    def setUp(self) -> None:
        self.text = "Der Verkehrswert betraegt 17.000,00 EUR laut Gutachten vom 23.05.2024."

    def test_woertliches_zitat_wird_gefunden(self) -> None:
        self.assertTrue(gutachten._zitat_gefunden("Verkehrswert betraegt 17.000,00 EUR",
                                                  self.text, 0.90))

    def test_abweichender_leerraum_stoert_nicht(self) -> None:
        self.assertTrue(gutachten._zitat_gefunden("Verkehrswert   betraegt\n17.000,00  EUR",
                                                  self.text, 0.90))

    def test_erfundenes_zitat_wird_nicht_gefunden(self) -> None:
        self.assertFalse(gutachten._zitat_gefunden(
            "Das Hausgeld betraegt 180 EUR monatlich", self.text, 0.90))

    def test_leeres_zitat_zaehlt_nicht(self) -> None:
        self.assertFalse(gutachten._zitat_gefunden("", self.text, 0.90))


if __name__ == "__main__":
    unittest.main()
