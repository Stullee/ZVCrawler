"""Anreicherung: Detailseite und Gutachten.

Die Trefferliste fuehrt weder Wohnflaeche noch Miete noch Hausgeld - das
ist am Feldbestand der Quelle ablesbar. Diese Tests pruefen den Weg dahin:
Detailseite -> Dateiverweise -> PDF -> Gutachtenleser -> Objektfeld.

FALLE 1 ist die tragende Vorschrift: von der Detailseite kommen nur
Dateien und das woertliche Zitat, jede Zahl aus dem PDF.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

import anreicherung
import db
import konfig
import regeln
from regeln import Herkunft, Objekt

EXPOSES = Path(__file__).with_name("exposes")


class _NachgebauterAbrufer:
    """Liefert vorgegebene Seiten und Dateien - ohne Netz."""

    def __init__(self, seiten: dict[str, str], dateien: dict[str, bytes]) -> None:
        self.seiten = seiten
        self.dateien = dateien
        self.abgerufen: list[str] = []

    def hole(self, url: str) -> str:
        self.abgerufen.append(url)
        if url not in self.seiten:
            raise OSError(f"nicht gefunden: {url}")
        return self.seiten[url]

    def hole_binaer(self, url: str, max_bytes: int = 40_000_000) -> bytes:
        self.abgerufen.append(url)
        if url not in self.dateien:
            raise OSError(f"nicht gefunden: {url}")
        rohdaten = self.dateien[url]
        if len(rohdaten) > max_bytes:
            raise ValueError("zu gross")
        return rohdaten


def detailseite(pdf_url: str, zitat: str) -> str:
    """Eine Detailseite mit einem KI-Block, der NICHT gelesen werden darf."""
    nutzlast = {
        "props": {"pageProps": {"objekt": {
            "aktenzeichen": "3 K 25/24",
            "dateien": [{"name": "Gutachten", "url": pdf_url}],
            # Der KI-Analyse-Block. Drei belegte Falschangaben plus die
            # Attrappen, die auf jeder Seite stehen.
            "ki_analyse": {
                "vermietet": False,
                "denkmalschutz": True,
                "buroflaeche": 85,
                "anzahl_der_schlafzimmer": 85,
                "wohnflaeche": 85,
            },
        }}}
    }
    return (
        "<!doctype html><html><body>"
        "<h2>Quellen Beschreibung</h2><p>" + zitat + "</p>"
        "<h2>Dateien</h2>"
        f'<a href="{pdf_url}">Verkehrswertgutachten</a>'
        '<script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(nutzlast, ensure_ascii=False) + "</script></body></html>"
    )


class _Grundlage(unittest.TestCase):
    PDF = "plauen_3-K-25-24.pdf"

    def setUp(self) -> None:
        if not (EXPOSES / self.PDF).exists():
            self.skipTest(f"{self.PDF} fehlt")
        if shutil.which("pdftotext") is None:
            self.skipTest("pdftotext ist nicht installiert")

        self.k = konfig.lade("config.toml")
        self.verzeichnis = tempfile.TemporaryDirectory()
        self.ordner = Path(self.verzeichnis.name)
        self.ablage = db.Ablage(self.ordner / "t.sqlite3")
        self.regelstand_id, _ = self.ablage.regelstand_sichern(self.k.regelstand())

        self.pdf_url = "https://beispiel.invalid/gutachten/3-K-25-24.pdf"
        self.detail_url = "https://beispiel.invalid/sachsen/3K25-2024-plauen"
        self.zitat = ("Die Einheit ist nicht vermietet und im vorgefundenen Zustand "
                      "auch nicht wirtschaftlich vermietbar. Das Haus steht nicht "
                      "unter Denkmalschutz.")

        self.abrufer = _NachgebauterAbrufer(
            {self.detail_url: detailseite(self.pdf_url, self.zitat)},
            {self.pdf_url: (EXPOSES / self.PDF).read_bytes()},
        )
        self.objekt_id = self._objekt_anlegen()

    def tearDown(self) -> None:
        self.ablage.schliessen()
        self.verzeichnis.cleanup()

    def _objekt_anlegen(self) -> int:
        felder = {"aktenzeichen": "3 K 25/24", "land": "sachsen", "ort": "Plauen",
                  "verkehrswert": 17000.0, "url": self.detail_url,
                  "einwohner": 64893}
        objekt_id, _ = self.ablage.objekt_sichern(
            felder, {"verkehrswert": Herkunft.TREFFERLISTE.value,
                     "einwohner": Herkunft.AMTLICH.value})
        self.ablage.bewertung_sichern(
            objekt_id,
            regeln.bewerte(Objekt(aktenzeichen="3 K 25/24", land="sachsen", ort="Plauen",
                                  verkehrswert=17000.0, einwohner=64893), self.k),
            self.regelstand_id)
        return objekt_id

    def _anreichern(self) -> anreicherung.Ergebnis:
        werkzeug = anreicherung.Anreicherung(self.k, self.ablage, self.abrufer, None)
        # Die PDFs in den Wegwerfordner, nicht nach /share.
        self.k.daten.setdefault("gutachten", {}).setdefault("abruf", {})
        self.k.daten["gutachten"]["abruf"]["ablage"] = str(self.ordner / "pdf")
        return werkzeug.lauf()


class TestDetailseite(_Grundlage):
    def test_dateiverweis_wird_uebernommen(self) -> None:
        self._anreichern()
        zeile = self.ablage.eine("SELECT pdf_links FROM objekt WHERE id = ?", self.objekt_id)
        self.assertIn(self.pdf_url, json.loads(zeile["pdf_links"]))

    def test_woertliches_zitat_wird_uebernommen(self) -> None:
        self._anreichern()
        zeile = self.ablage.eine("SELECT gutachtenzitat FROM objekt WHERE id = ?",
                                 self.objekt_id)
        self.assertIn("nicht wirtschaftlich vermietbar", zeile["gutachtenzitat"])

    def test_ki_block_wird_nicht_gelesen(self) -> None:
        """Falle 1. Der Block meldet 'Denkmalschutz: Ja' und 'Wohnfläche 85' -
        beides falsch. Das Gutachten sagt nein und 69,32 m2."""
        self._anreichern()
        zeile = self.ablage.eine(
            "SELECT flaeche, denkmal, vermietet FROM objekt WHERE id = ?", self.objekt_id)
        self.assertNotEqual(zeile["flaeche"], 85.0, "Die Attrappe 85 m² kam durch.")
        self.assertEqual(zeile["flaeche"], 69.32)
        self.assertFalse(zeile["denkmal"], "Der KI-Block behauptet Denkmalschutz.")

    def test_detailseite_wird_vermerkt(self) -> None:
        self._anreichern()
        zeile = self.ablage.eine("SELECT detail_geholt_am FROM objekt WHERE id = ?",
                                 self.objekt_id)
        self.assertIsNotNone(zeile["detail_geholt_am"])

    def test_zweiter_lauf_ruft_nicht_erneut_ab(self) -> None:
        """Eine Detailseite aendert sich selten - und 800 Termine taeglich
        rechtfertigen keine unnoetige Netzlast."""
        self._anreichern()
        vorher = len(self.abrufer.abgerufen)
        self._anreichern()
        self.assertEqual(len(self.abrufer.abgerufen), vorher)


class TestGutachtenkette(_Grundlage):
    def test_felder_kommen_aus_dem_pdf(self) -> None:
        ergebnis = self._anreichern()
        self.assertGreater(ergebnis.felder_uebernommen, 0)
        zeile = self.ablage.eine(
            "SELECT flaeche, bog_instandsetzung, vervielfaeltiger, innenbesichtigung"
            "  FROM objekt WHERE id = ?", self.objekt_id)
        self.assertEqual(zeile["flaeche"], 69.32)
        self.assertEqual(zeile["bog_instandsetzung"], 22000.0)
        self.assertEqual(zeile["vervielfaeltiger"], 4.54)
        self.assertTrue(zeile["innenbesichtigung"])

    def test_keine_erfundene_miete(self) -> None:
        """Plauen fuehrt keinen Klartext-Mietbetrag. Die Vervielfaeltiger-
        zeile ist KEINE Miete."""
        self._anreichern()
        zeile = self.ablage.eine("SELECT ist_miete FROM objekt WHERE id = ?", self.objekt_id)
        self.assertIsNone(zeile["ist_miete"])

    def test_jedes_feld_traegt_sein_zitat(self) -> None:
        self._anreichern()
        zeilen = self.ablage.alle(
            "SELECT feld, wert, zitat, zitat_geprueft FROM gutachten_feld"
            " WHERE objekt_id = ?", self.objekt_id)
        self.assertGreater(len(zeilen), 3)
        for zeile in zeilen:
            with self.subTest(feld=zeile["feld"]):
                self.assertTrue(zeile["zitat"].strip(), "Feld ohne Zitat abgelegt")
                self.assertTrue(zeile["zitat_geprueft"])

    def test_herkunft_ist_das_gutachten(self) -> None:
        self._anreichern()
        quellen = json.loads(self.ablage.eine(
            "SELECT quelle_je_feld FROM objekt WHERE id = ?", self.objekt_id)["quelle_je_feld"])
        self.assertEqual(quellen["flaeche"], "gutachten")
        self.assertEqual(quellen["verkehrswert"], "trefferliste")

    def test_pdf_wird_abgelegt_und_vermerkt(self) -> None:
        self._anreichern()
        zeile = self.ablage.eine("SELECT * FROM dokument")
        self.assertIsNotNone(zeile)
        self.assertTrue(Path(zeile["pfad"]).exists())
        self.assertEqual(len(zeile["sha256"]), 64)
        # Die Datei haengt am Objekt - sonst laesst sich spaeter nicht sagen,
        # zu welchem Verfahren sie gehoert.
        self.assertEqual(zeile["objekt_id"], self.objekt_id)
        # Und sie traegt ihre erkannte Art, nicht pauschal "gutachten".
        self.assertIn(zeile["art"], ("verkehrswertgutachten", "terminsbestimmung",
                                     "expose", "unbekannt"))

    def test_zwei_dateien_mit_gleichem_namen(self) -> None:
        """Zwei Dateien eines Objekts koennen denselben Basisnamen tragen.
        Ohne Unterscheidung waere die zweite als schon vorhanden
        uebersprungen und die erste ein zweites Mal ausgewertet worden."""
        from anreicherung import Anreicherung, Ergebnis
        # self.ordner ist bereits ein Path - .name waere nur der Basisname
        # und der Test schriebe in einen relativen Ordner im Arbeitsbaum.
        ziel = self.ordner / "gutachten"
        ziel.mkdir(parents=True, exist_ok=True)
        anreicherung_ = Anreicherung(self.k, self.ablage, self.abrufer)
        ergebnis = Ergebnis()
        pfade = set()
        for url in ("https://beispiel.invalid/a/expose.pdf",
                    "https://beispiel.invalid/b/expose.pdf"):
            self.abrufer.dateien[url] = b"%PDF-1.4 " + url.encode()
            pfad = anreicherung_._pdf_holen(url, ziel, "3 K 25/24", ergebnis)
            self.assertIsNotNone(pfad, url)
            pfade.add(pfad)
        self.assertEqual(len(pfade), 2, "Beide Dateien muessen eigene Namen haben.")

    def test_zweiter_lauf_laedt_das_pdf_nicht_erneut(self) -> None:
        self._anreichern()
        vorher = len(self.abrufer.abgerufen)
        self._anreichern()
        self.assertEqual(len(self.abrufer.abgerufen), vorher)

    def test_bewertung_aendert_sich_durch_das_gutachten(self) -> None:
        """Der boG von 22.000 EUR ersetzt den Sanierungspuffer (B.10) -
        und macht aus dem Objekt einen Fall, der die Kasse reisst."""
        vorher = self.ablage.eine(
            "SELECT sanierungspuffer, status FROM bewertung WHERE objekt_id = ?"
            " ORDER BY id DESC LIMIT 1", self.objekt_id)
        self.assertEqual(vorher["sanierungspuffer"], 3000.0)

        self._anreichern()
        import web
        web.neu_bewerten(self.k, self.ablage, self.objekt_id)

        nachher = self.ablage.eine(
            "SELECT sanierungspuffer, sanierungspuffer_quelle, status FROM bewertung"
            " WHERE objekt_id = ? ORDER BY id DESC LIMIT 1", self.objekt_id)
        self.assertEqual(nachher["sanierungspuffer"], 22000.0)
        self.assertIn("B.10", nachher["sanierungspuffer_quelle"])
        self.assertEqual(nachher["status"], "abgelehnt")


class TestAuswahl(_Grundlage):
    def test_abgelehnte_objekte_werden_nicht_abgerufen(self) -> None:
        """Ein abgelehntes Objekt rechtfertigt keinen weiteren Abruf."""
        self.ablage.bewertung_sichern(
            self.objekt_id,
            regeln.bewerte(Objekt(aktenzeichen="3 K 25/24", land="sachsen",
                                  verkehrswert=900000.0), self.k),   # reisst B.9b
            self.regelstand_id)
        ergebnis = self._anreichern()
        self.assertEqual(ergebnis.detailseiten, 0)
        self.assertEqual(self.abrufer.abgerufen, [])

    def test_aufgehobener_termin_wird_nicht_abgerufen(self) -> None:
        self.ablage.objekt_merkmal_erlaubt = True
        with self.ablage.schreiben() as verbindung:
            verbindung.execute("UPDATE objekt SET aufgehoben = 1 WHERE id = ?",
                               (self.objekt_id,))
        ergebnis = self._anreichern()
        self.assertEqual(ergebnis.detailseiten, 0)

    def test_unerreichbare_seite_bricht_nichts_ab(self) -> None:
        self.abrufer.seiten = {}
        ergebnis = self._anreichern()
        self.assertEqual(ergebnis.detailseiten, 0)
        self.assertTrue(ergebnis.fehler)
        # Trotzdem vermerkt, damit nicht bei jedem Lauf erneut probiert wird.
        zeile = self.ablage.eine("SELECT detail_geholt_am FROM objekt WHERE id = ?",
                                 self.objekt_id)
        self.assertIsNotNone(zeile["detail_geholt_am"])

    def test_zu_grosse_datei_wird_abgewiesen(self) -> None:
        self.k.daten["gutachten"]["abruf"]["max_bytes"] = 1000
        ergebnis = self._anreichern()
        self.assertEqual(ergebnis.pdf_geholt, 0)


if __name__ == "__main__":
    unittest.main()
