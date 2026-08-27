"""Zweite Quelle: das amtliche Justizportal.

Die Seite ist aus der Entwicklungsumgebung nicht erreichbar. Diese Tests
laufen deshalb gegen nachgebaute Seiten in der Bauform, die das Portal
benutzt - eine Tabelle, Felder ueber Beschriftungen. Was der Parser auf
der echten Seite tut, sagt erst erkunde_portal.py.

Getestet wird vor allem, was NICHT passieren darf: kein Abruf ohne
Freischaltung, kein Abruf gegen robots.txt, kein geratener Wert.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import db
import konfig
import zvgportal

LISTE = """<html><body><table>
<tr><th>Verfahren</th><th>Objekt</th></tr>
<tr>
  <td><a href="index.php?button=showZvg&amp;zvg_id=1234567&amp;land_abk=st">Details</a></td>
  <td>Aktenzeichen: 6 K 6/24<br>Amtsgericht: Dessau-Ro&szlig;lau<br>
      Objektart: Einfamilienhaus<br>
      Lage: Meiereistr. 9, 06847 Dessau-Ro&szlig;lau<br>
      Verkehrswert: 35.600,00 EUR<br>
      Versteigerungstermin: 06.11.2026, 08:30 Uhr</td>
</tr>
<tr>
  <td><a href="index.php?button=showZvg&amp;zvg_id=7654321&amp;land_abk=st">Details</a></td>
  <td>Aktenzeichen: 9 K 2/24<br>Amtsgericht: Zerbst<br>
      Lage: 39264 G&ouml;dnitz<br>
      Verkehrswert: 46.000,00 EUR<br>
      Termin: 01.10.2026, 07:00 Uhr<br>Der Termin ist aufgehoben.</td>
</tr>
<tr><td>Eine Zeile ohne Aktenzeichen</td><td>Verkehrswert: 12.000,00 EUR</td></tr>
</table></body></html>"""

DETAIL = """<html><body>
<h1>Zwangsversteigerung</h1>
<p>Aktenzeichen: 6 K 6/24<br>Amtsgericht: Dessau-Ro&szlig;lau</p>
<p>Lage: Meiereistr. 9, 06847 Dessau-Ro&szlig;lau</p>
<p>Verkehrswert: 35.600,00 EUR</p>
<p>Versteigerungstermin: 06.11.2026, 08:30 Uhr</p>
<p>Beschreibung: Freistehendes Einfamilienhaus, Baujahr 1962, Wohnfl&auml;che
   ca. 72,60 m&sup2;, teilunterkellert, Sanierungsstau im Dachbereich.</p>
<p><a href="/anhang/gutachten_6K6-24.pdf">Verkehrswertgutachten</a></p>
</body></html>"""


class TestTrefferliste(unittest.TestCase):

    def setUp(self) -> None:
        self.eintraege = zvgportal.parse_liste(LISTE, "sachsen-anhalt")

    def test_beide_verfahren_erkannt(self) -> None:
        self.assertEqual(len(self.eintraege), 2)

    def test_zeile_ohne_aktenzeichen_faellt_weg(self) -> None:
        """Ohne Aktenzeichen gibt es keinen Schluessel, unter dem sich das
        Verfahren wiederfinden liesse."""
        self.assertNotIn(None, [e["aktenzeichen"] for e in self.eintraege])

    def test_felder_des_ersten_verfahrens(self) -> None:
        e = self.eintraege[0]
        self.assertEqual(e["aktenzeichen"], "6 K 6/24")
        self.assertEqual(e["gericht"], "Dessau-Roßlau")
        self.assertEqual(e["objektart"], "Einfamilienhaus")
        self.assertEqual(e["verkehrswert"], 35600.0)
        self.assertEqual(e["ort"], "Dessau-Roßlau")
        self.assertEqual(e["plz"], "06847")
        self.assertEqual(e["strasse"], "Meiereistr. 9")
        self.assertEqual(e["kennung"], "1234567")

    def test_das_portal_liefert_die_uhrzeit(self) -> None:
        """Die erste Quelle fuehrt nur ein Datum. Die Uhrzeit steht in der
        amtlichen Terminsbestimmung - und ohne sie faehrt niemand hin."""
        self.assertEqual(self.eintraege[0]["termin"], "2026-11-06")
        self.assertEqual(self.eintraege[0]["uhrzeit"], "08:30")

    def test_anschrift_ohne_strasse(self) -> None:
        e = self.eintraege[1]
        self.assertEqual(e["ort"], "Gödnitz")
        self.assertIsNone(e["strasse"])

    def test_aufgehobener_termin(self) -> None:
        """Falle 4: das Portal schreibt es in Klartext."""
        self.assertTrue(self.eintraege[1]["aufgehoben"])
        self.assertIsNone(self.eintraege[0]["aufgehoben"])

    def test_leere_seite(self) -> None:
        self.assertEqual(zvgportal.parse_liste("", "sachsen"), [])
        self.assertEqual(zvgportal.parse_liste("<html></html>", "sachsen"), [])

    def test_unbekanntes_land(self) -> None:
        self.assertIsNone(zvgportal.listen_url("https://x", "bayern", "l?{land}"))

    def test_die_grenzen_gelten_auch_hier(self) -> None:
        """Ein Verkehrswert ausserhalb der Grenzen ist keine Angabe."""
        html = LISTE.replace("35.600,00 EUR", "1,00 EUR")
        eintraege = zvgportal.parse_liste(html, "sachsen-anhalt", (500.0, 5_000_000.0))
        self.assertIsNone(eintraege[0]["verkehrswert"])


class TestDetailseite(unittest.TestCase):

    def setUp(self) -> None:
        self.detail = zvgportal.parse_detail(
            DETAIL, basis_url="https://www.zvg-portal.de/index.php")

    def test_dateiverweis(self) -> None:
        self.assertIn("https://www.zvg-portal.de/anhang/gutachten_6K6-24.pdf",
                      self.detail["pdf_links"])

    def test_beschreibung_des_gerichts(self) -> None:
        """Amtlicher Text, kein KI-Erzeugnis - er darf ausgewertet werden."""
        self.assertIn("Wohnfläche", self.detail["beschreibung"])
        self.assertIn("1962", self.detail["beschreibung"])

    def test_die_suchmuster_finden_darin_zahlen(self) -> None:
        import gutachten
        k = konfig.lade("config.toml")
        gelesen = gutachten.lies_text(self.detail["beschreibung"], k)
        self.assertEqual(gelesen.wert("flaeche"), 72.60)
        self.assertEqual(gelesen.wert("baujahr"), 1962)

    def test_termin_mit_uhrzeit(self) -> None:
        self.assertEqual(self.detail["termin"], "2026-11-06")
        self.assertEqual(self.detail["uhrzeit"], "08:30")


class TestKeinAbrufOhneFreischaltung(unittest.TestCase):
    """Paragraph 13. Das Wichtigste an dieser Anbindung ist, was sie NICHT
    tut, solange sie nicht ausdruecklich eingeschaltet wurde."""

    def setUp(self) -> None:
        self.ordner = tempfile.TemporaryDirectory()
        self.addCleanup(self.ordner.cleanup)
        konfig.vorlagen_anlegen(Path(self.ordner.name))
        self.k = konfig.lade(Path(self.ordner.name) / "config.toml")
        self.ablage = db.Ablage(Path(self.ordner.name) / "z.sqlite3")
        self.addCleanup(self.ablage.schliessen)

    def test_im_auslieferungszustand_abgeschaltet(self) -> None:
        self.assertFalse(self.k("sweep.quellen.zvgportal.aktiv"))

    def test_abgeschaltet_wird_nichts_abgerufen(self) -> None:
        from zvgsweep import Sweep

        class _Verboten:
            def hole(self, url):                       # noqa: ANN001
                raise AssertionError(f"Es wurde abgerufen: {url}")
            def robots_erlaubt(self, url):             # noqa: ANN001
                raise AssertionError("robots.txt wurde geholt")

        sweep = Sweep(self.k, self.ablage)
        sweep.abrufer = _Verboten()
        self.assertEqual(sweep.sichte_portal("sachsen"), [])

    def test_eingeschaltet_wird_der_abrufer_benutzt(self) -> None:
        """Und damit robots.txt und der Abstand von 1,5 Sekunden."""
        from zvgsweep import Sweep

        gerufen: list[str] = []

        class _Abrufer:
            def hole(self, url):                       # noqa: ANN001
                gerufen.append(url)
                return LISTE

        self.k.daten["sweep"]["quellen"]["zvgportal"]["aktiv"] = True
        sweep = Sweep(self.k, self.ablage)
        sweep.abrufer = _Abrufer()
        eintraege = sweep.sichte_portal("sachsen-anhalt")
        self.assertEqual(len(eintraege), 2)
        self.assertEqual(len(gerufen), 1)
        self.assertIn("land_abk=st", gerufen[0])

    def test_robotsverbot_bricht_den_lauf_ab(self) -> None:
        """Untersagt robots.txt den Zugriff, endet der Lauf - er faengt den
        Fehler nicht ab und macht auch nicht mit der anderen Quelle weiter."""
        from zvgsweep import RobotsVerbot, Sweep

        class _Abrufer:
            def hole(self, url):                       # noqa: ANN001
                raise RobotsVerbot("robots.txt untersagt den Zugriff")

        self.k.daten["sweep"]["quellen"]["zvgportal"]["aktiv"] = True
        sweep = Sweep(self.k, self.ablage)
        sweep.abrufer = _Abrufer()
        with self.assertRaises(RobotsVerbot):
            sweep.sichte_portal("sachsen")


class TestParagraph13(unittest.TestCase):
    """Ein Abruf alle 1,5 Sekunden, echter User-Agent mit Kontaktadresse,
    robots.txt vor dem ersten Lauf pruefen und respektieren.

    Alle drei Luecken sind gegen einen echten lokalen Server gemessen
    worden: der Auslieferungszustand rief mit kontakt@example.org ab,
    Weiterleitungen umgingen robots.txt UND die Pause, und Crawl-delay
    wurde gar nicht gelesen.
    """

    def setUp(self) -> None:
        self.ordner = tempfile.TemporaryDirectory()
        self.addCleanup(self.ordner.cleanup)
        konfig.vorlagen_anlegen(Path(self.ordner.name))
        self.k = konfig.lade(Path(self.ordner.name) / "config.toml")

    def test_beispieladresse_taugt_nicht(self) -> None:
        from zvgsweep import kontakt_taugt
        for schlecht in ("", "   ", "kontakt@example.org", "deine@adresse.example",
                         "irgendwas@example.com", "keine-adresse", "a@b"):
            with self.subTest(kontakt=schlecht):
                self.assertFalse(kontakt_taugt(schlecht))

    def test_echte_adresse_taugt(self) -> None:
        from zvgsweep import kontakt_taugt
        for gut in ("felix@echte-adresse.de", "Kontakt@Firma.example.de ",
                    "vorname.nachname@gmail.com"):
            with self.subTest(kontakt=gut):
                self.assertTrue(kontakt_taugt(gut))

    def test_ohne_adresse_kein_einziger_abruf(self) -> None:
        """Die Sperre sitzt im Abrufer, damit sie JEDEN Weg ins Netz
        erfasst - auch die Anreicherung und die Erkundung."""
        from zvgsweep import Abrufer, KontaktFehlt

        abrufer = Abrufer(self.k)
        self.assertEqual(abrufer.kontakt, "kontakt@example.org")
        for name, ruf in (
            ("hole", lambda: abrufer.hole("http://127.0.0.1:1/x")),
            ("hole_binaer", lambda: abrufer.hole_binaer("http://127.0.0.1:1/x", 100)),
            ("robots_erlaubt", lambda: abrufer.robots_erlaubt("http://127.0.0.1:1/x")),
        ):
            with self.subTest(weg=name):
                with self.assertRaises(KontaktFehlt):
                    ruf()

    def test_der_lauf_bricht_ab_bevor_er_etwas_anlegt(self) -> None:
        from zvgsweep import KontaktFehlt, Sweep

        ablage = db.Ablage(Path(self.ordner.name) / "z.sqlite3")
        self.addCleanup(ablage.schliessen)
        with self.assertRaises(KontaktFehlt):
            Sweep(self.k, ablage).lauf(["sachsen"])
        self.assertEqual(ablage.wert("SELECT count(*) FROM lauf"), 0,
                         "Ein Lauf ohne einen einzigen Abruf gehoert nicht in die Ablage.")

    def test_der_umleitungswaechter_haengt_am_abrufer(self) -> None:
        """Ohne ihn folgt urlopen der Weiterleitung von selbst, und das Ziel
        kommt weder durch robots.txt noch durch die Pause."""
        from zvgsweep import Abrufer, _Umleitungswaechter

        abrufer = Abrufer(self.k)
        waechter = [h for h in abrufer._oeffner.handlers
                    if isinstance(h, _Umleitungswaechter)]
        self.assertEqual(len(waechter), 1)
        self.assertIs(waechter[0].abrufer, abrufer)


class TestZusammenfuehrung(unittest.TestCase):
    """Beide Quellen schreiben auf dasselbe Objekt. Die amtliche Angabe
    schlaegt die des Portalbetreibers (Grundsatz 4)."""

    def setUp(self) -> None:
        self.ordner = tempfile.TemporaryDirectory()
        self.addCleanup(self.ordner.cleanup)
        konfig.vorlagen_anlegen(Path(self.ordner.name))
        self.k = konfig.lade(Path(self.ordner.name) / "config.toml")
        self.k.daten["sweep"]["quellen"]["zvgportal"]["aktiv"] = True
        self.ablage = db.Ablage(Path(self.ordner.name) / "z.sqlite3")
        self.addCleanup(self.ablage.schliessen)

    def _sweep(self):
        from zvgsweep import Sweep

        class _Abrufer:
            def hole(self, url):                       # noqa: ANN001
                return LISTE

        sweep = Sweep(self.k, self.ablage)
        sweep.abrufer = _Abrufer()
        return sweep

    def test_amtlicher_wert_schlaegt_die_trefferliste(self) -> None:
        from regeln import Herkunft
        from zvgsweep import Ergebnis

        objekt_id, _ = self.ablage.objekt_sichern(
            {"aktenzeichen": "6 K 6/24", "land": "sachsen-anhalt",
             "verkehrswert": 99999.0},
            {"verkehrswert": Herkunft.TREFFERLISTE.value},
        )
        sweep = self._sweep()
        ergebnis = Ergebnis()
        for eintrag in sweep.sichte_portal("sachsen-anhalt"):
            sweep._aus_dem_portal(eintrag, 1, ergebnis)

        self.assertEqual(
            self.ablage.wert("SELECT verkehrswert FROM objekt WHERE id = ?", objekt_id),
            35600.0)
        self.assertEqual(ergebnis.aus_portal, 2)

    def test_die_uhrzeit_landet_am_termin(self) -> None:
        from zvgsweep import Ergebnis

        sweep = self._sweep()
        ergebnis = Ergebnis()
        for eintrag in sweep.sichte_portal("sachsen-anhalt"):
            sweep._aus_dem_portal(eintrag, 1, ergebnis)
        zeile = self.ablage.eine(
            "SELECT datum, uhrzeit, art FROM termin ORDER BY datum LIMIT 1")
        self.assertEqual(zeile["datum"], "2026-10-01")
        self.assertEqual(zeile["uhrzeit"], "07:00")
        self.assertEqual(zeile["art"], "Justizportal")

    def test_zweiter_lauf_verdoppelt_nichts(self) -> None:
        from zvgsweep import Ergebnis

        sweep = self._sweep()
        for _ in range(3):
            ergebnis = Ergebnis()
            for eintrag in sweep.sichte_portal("sachsen-anhalt"):
                sweep._aus_dem_portal(eintrag, 1, ergebnis)
        self.assertEqual(self.ablage.wert("SELECT count(*) FROM objekt"), 2)
        self.assertEqual(self.ablage.wert("SELECT count(*) FROM termin"), 2)


class TestPortaldetailseite(unittest.TestCase):
    """Die Objektbeschreibung des Gerichts ist amtlicher Text - aus ihr
    kommen Flaeche und Baujahr, ohne dass ein PDF geholt werden muss."""

    def setUp(self) -> None:
        self.ordner = tempfile.TemporaryDirectory()
        self.addCleanup(self.ordner.cleanup)
        konfig.vorlagen_anlegen(Path(self.ordner.name))
        self.k = konfig.lade(Path(self.ordner.name) / "config.toml")
        self.k.daten["sweep"]["quellen"]["zvgportal"]["aktiv"] = True
        self.ablage = db.Ablage(Path(self.ordner.name) / "z.sqlite3")
        self.addCleanup(self.ablage.schliessen)

        self.objekt_id, _ = self.ablage.objekt_sichern(
            {"aktenzeichen": "6 K 6/24", "land": "sachsen-anhalt",
             "portal_url": "https://www.zvg-portal.de/index.php?zvg_id=1"}, {})
        with self.ablage.schreiben() as verbindung:
            verbindung.execute(
                "INSERT INTO bewertung (objekt_id, datum, status)"
                " VALUES (?, date('now'), 'unvollstaendig')", (self.objekt_id,))

    def _anreichern(self):
        from anreicherung import Anreicherung, Ergebnis

        class _Abrufer:
            def hole(self, url):                       # noqa: ANN001
                return DETAIL

        ergebnis = Ergebnis()
        Anreicherung(self.k, self.ablage, _Abrufer()).portalseiten(ergebnis)
        return ergebnis

    def test_beschreibung_und_datei_kommen_an(self) -> None:
        ergebnis = self._anreichern()
        self.assertEqual(ergebnis.portalseiten, 1)
        zeile = self.ablage.eine(
            "SELECT zustandstext, pdf_links, flaeche, baujahr FROM objekt WHERE id = ?",
            self.objekt_id)
        self.assertIn("Wohnfläche", zeile["zustandstext"])
        self.assertIn("gutachten_6K6-24.pdf", zeile["pdf_links"])
        self.assertEqual(zeile["flaeche"], 72.60)
        self.assertEqual(zeile["baujahr"], 1962)

    def test_die_herkunft_ist_amtlich(self) -> None:
        """Es ist die Bekanntmachung des Gerichts, nicht die Aufbereitung
        eines Portalbetreibers."""
        import json as _json
        self._anreichern()
        quellen = _json.loads(self.ablage.wert(
            "SELECT quelle_je_feld FROM objekt WHERE id = ?", self.objekt_id))
        self.assertEqual(quellen["flaeche"], "amtlich")
        self.assertEqual(quellen["zustandstext"], "amtlich")

    def test_jedes_feld_traegt_sein_zitat(self) -> None:
        """Geprueft wird gegen den Text, aus dem der Wert stammt - nicht
        gegen das rohe Markup."""
        self._anreichern()
        beschreibung = zvgportal.parse_detail(DETAIL)["beschreibung"]
        felder = self.ablage.alle(
            "SELECT feld, zitat, zitat_geprueft FROM gutachten_feld WHERE objekt_id = ?",
            self.objekt_id)
        self.assertTrue(felder, "Kein Feld aus der Beschreibung uebernommen.")
        for zeile in felder:
            with self.subTest(feld=zeile["feld"]):
                self.assertTrue(zeile["zitat"].strip())
                self.assertTrue(zeile["zitat_geprueft"])
                self.assertIn(zeile["zitat"], beschreibung)

    def test_zweiter_lauf_holt_die_seite_nicht_erneut(self) -> None:
        self._anreichern()
        self.assertEqual(self._anreichern().portalseiten, 0)

    def test_abgeschaltet_passiert_nichts(self) -> None:
        self.k.daten["sweep"]["quellen"]["zvgportal"]["aktiv"] = False
        self.assertEqual(self._anreichern().portalseiten, 0)


if __name__ == "__main__":
    unittest.main()
