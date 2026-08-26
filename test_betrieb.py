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


class TestFehlendeEinstellungInDerOberflaeche(unittest.TestCase):
    """Ein fehlender Schwellenwert darf keine Seite mit einem Traceback
    erschlagen. Belegter Fall: der Dossier-Aufruf lief in einen
    KonfigFehler, weil [dossier] in der ausgelieferten Erstfassung noch
    nicht vorkam."""

    ERSTFASSUNG = "46cca02:config.toml"

    def setUp(self) -> None:
        import shutil
        import db
        import web

        ergebnis = subprocess.run(["git", "show", self.ERSTFASSUNG],
                                  capture_output=True, text=True)
        if ergebnis.returncode != 0:
            self.skipTest("Die Erstfassung ist in dieser Arbeitskopie nicht greifbar.")

        self.verzeichnis = tempfile.TemporaryDirectory()
        self.ordner = Path(self.verzeichnis.name)
        self.konfig_pfad = self.ordner / "config.toml"
        self.konfig_pfad.write_text(ergebnis.stdout, encoding="utf-8")

        self.k = konfig.lade(self.konfig_pfad)
        self.ablage = db.Ablage(self.ordner / "t.sqlite3")
        regelstand_id, _ = self.ablage.regelstand_sichern(self.k.regelstand())
        objekt_id, _ = self.ablage.objekt_sichern(
            {"aktenzeichen": "1 K 1/25", "land": "sachsen", "ort": "Plauen",
             "verkehrswert": 17000.0, "flaeche": 69.32, "wohnungseigentum": True},
            {"verkehrswert": Herkunft.TREFFERLISTE.value})
        self.objekt_id = objekt_id
        self.ablage.bewertung_sichern(
            objekt_id,
            regeln.bewerte(Objekt(aktenzeichen="1 K 1/25", land="sachsen", ort="Plauen",
                                  verkehrswert=17000.0, flaeche=69.32,
                                  wohnungseigentum=True), self.k),
            regelstand_id)

        self.server = web.starte(self.k, self.ablage, port=0)
        self.basis = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.ablage.schliessen()
        self.verzeichnis.cleanup()

    def _holen(self, pfad: str) -> tuple[int, str]:
        import urllib.error
        import urllib.request
        try:
            with urllib.request.urlopen(f"{self.basis}/{pfad}", timeout=15) as antwort:
                return antwort.status, antwort.read().decode("utf-8")
        except urllib.error.HTTPError as fehler:
            return fehler.code, fehler.read().decode("utf-8")

    def test_kein_roher_traceback(self) -> None:
        code, text = self._holen(f"dossier/{self.objekt_id}")
        self.assertEqual(code, 500)
        self.assertNotIn("Traceback (most recent call last)", text)

    def test_seite_nennt_den_fehlenden_schluessel(self) -> None:
        _, text = self._holen(f"dossier/{self.objekt_id}")
        self.assertIn("dossier.gebotsanteile", text)

    def test_seite_zaehlt_alle_fehlenden_auf(self) -> None:
        _, text = self._holen(f"dossier/{self.objekt_id}")
        for name in ("kasse.hoechstgebot_deckel_vw", "dossier.mietansaetze",
                     "aufgaben.nur_fuer_status"):
            with self.subTest(name=name):
                self.assertIn(name, text)

    def test_seite_bietet_den_nachtrag_an(self) -> None:
        _, text = self._holen(f"dossier/{self.objekt_id}")
        self.assertIn("konfig/ergaenzen", text)

    def test_knopf_repariert_und_die_seite_baut_sich_auf(self) -> None:
        import urllib.request
        antwort = urllib.request.urlopen(urllib.request.Request(
            f"{self.basis}/konfig/ergaenzen", data=b"", method="POST"), timeout=15)
        self.assertEqual(antwort.status, 200)

        self.assertEqual(konfig.fehlende_schluessel(self.konfig_pfad), [])
        code, text = self._holen(f"dossier/{self.objekt_id}")
        self.assertEqual(code, 200)
        self.assertIn("Gebotsstaffel", text)

    def test_von_aussen_berichtigte_datei_wird_neu_eingelesen(self) -> None:
        """Die Datei kann auch mit dem File-Editor berichtigt worden sein.
        Dann gaelte im laufenden Dienst sonst weiter die alte Fassung."""
        konfig.ergaenze_fehlende(self.konfig_pfad)     # von aussen berichtigt
        self.assertEqual(self._holen(f"dossier/{self.objekt_id}")[0], 500,
                         "Der laufende Dienst hält noch die alte Fassung.")

        import urllib.request
        urllib.request.urlopen(urllib.request.Request(
            f"{self.basis}/konfig/ergaenzen", data=b"", method="POST"), timeout=15)
        self.assertEqual(self._holen(f"dossier/{self.objekt_id}")[0], 200)

    def test_geaenderte_konfiguration_erzeugt_einen_regelstand(self) -> None:
        """Paragraph 12: eine geaenderte Pruefsumme ist ein neuer Regelstand."""
        vorher = self.ablage.wert("SELECT count(*) FROM regelstand")
        import urllib.request
        urllib.request.urlopen(urllib.request.Request(
            f"{self.basis}/konfig/ergaenzen", data=b"", method="POST"), timeout=15)
        self.assertEqual(self.ablage.wert("SELECT count(*) FROM regelstand"), vorher + 1)


class TestQuellfelder(unittest.TestCase):
    """Die Schluesselnamen der Trefferliste, aus dem Diagnosebericht.

    Belegt: verkehrswert_zahl steht bei allen 808 Objekten, verkehrswert
    nur bei 150. Wer nur den zweiten kennt, verliert vier Fuenftel der
    Verkehrswerte - genau das war der Zustand.
    """

    #: Ein Datensatz der reichen Bauform, woertlich aus dem Bericht.
    REICH = {
        "aktenzeichen": "0006 K 0006-2024",
        "versteigerungstermin": "$D2026-11-06T08:30:00.000Z",
        "adresse": "Meiereistr. 9, 06847 Dessau-Roßlau",
        "abgesagt": False,
        "verkehrswert": "35.600 €",
        "key": "0006K0006-2024-dessau-roßlau",
        "id": "be382a27-59e3-427b-9ce2-06dcb364343f",
        "aufgehoben": False,
        "verkehrswert_zahl": 35600,
        "is_new": False,
        "amtsgericht": "Dessau-Roßlau",
        "besichtigung_moeglich": False,
        "bundeslandkey": "sachsen-anhalt",
        "objekt_art": "Einfamilienhaus",
        "database_insert_date": "$D2026-08-16T05:15:00.000Z",
    }

    #: Die schlanke Bauform - vier Fuenftel der Objekte sehen so aus.
    SCHLANK = {
        "verkehrswert_zahl": 573000,
        "versteigerungstermin": "$D2026-09-01T07:00:00.000Z",
        "database_insert_date": "$D2026-06-18T15:33:00.000Z",
        "key": "12 K 19-23-halberstadt",
        "abgesagt": False,
        "id": "8afcd88d-ce9d-4d19-8d61-e6c92d25c7b6",
        "adresse": "Bruchweg 25, 38822 Emersleben",
        "aktenzeichen": "12 K 19-23",
        "is_new": True,
        "aufgehoben": False,
        "bundeslandkey": "sachsen-anhalt",
        "besichtigung_moeglich": False,
    }

    def test_verkehrswert_aus_der_zahl(self) -> None:
        """Die schlanke Bauform fuehrt NUR verkehrswert_zahl."""
        eintrag = parse._aus_eintrag(self.SCHLANK, "sachsen-anhalt")
        self.assertEqual(eintrag["verkehrswert"], 573000.0)

    def test_zahl_schlaegt_text(self) -> None:
        """Steht beides da, gewinnt die Zahl - sie braucht keine Deutung."""
        eintrag = parse._aus_eintrag(self.REICH, "sachsen-anhalt")
        self.assertEqual(eintrag["verkehrswert"], 35600.0)

    def test_verkehrswert_null_ist_keine_angabe(self) -> None:
        """Es kamen Objekte mit Verkehrswert 0 an - daraus wurde ein
        Hoechstgebot von 0 EUR statt eines offenen Feldes."""
        eintrag = parse._aus_eintrag({**self.SCHLANK, "verkehrswert_zahl": 0},
                                     "sachsen-anhalt")
        self.assertIsNone(eintrag["verkehrswert"])

    def test_unsinnig_hoher_wert_wird_verworfen(self) -> None:
        eintrag = parse._aus_eintrag({**self.SCHLANK, "verkehrswert_zahl": 99_000_000},
                                     "sachsen-anhalt")
        self.assertIsNone(eintrag["verkehrswert"])

    def test_objektart_mit_unterstrich(self) -> None:
        self.assertEqual(parse._aus_eintrag(self.REICH, "sachsen-anhalt")["objektart"],
                         "Einfamilienhaus")

    def test_fehlende_objektart_bleibt_none(self) -> None:
        self.assertIsNone(parse._aus_eintrag(self.SCHLANK, "sachsen-anhalt")["objektart"])

    def test_ort_und_plz_aus_der_adresse(self) -> None:
        for knoten, ort, plz in ((self.REICH, "Dessau-Roßlau", "06847"),
                                 (self.SCHLANK, "Emersleben", "38822")):
            with self.subTest(ort=ort):
                eintrag = parse._aus_eintrag(knoten, "sachsen-anhalt")
                self.assertEqual(eintrag["ort"], ort)
                self.assertEqual(eintrag["plz"], plz)

    def test_gerichtsort_wird_nicht_fuer_den_objektort_gehalten(self) -> None:
        """Das Amtsgericht sitzt oft woanders als das Objekt."""
        knoten = {**self.REICH, "adresse": "Bruchweg 25, 38822 Emersleben",
                  "amtsgericht": "Halberstadt"}
        eintrag = parse._aus_eintrag(knoten, "sachsen-anhalt")
        self.assertEqual(eintrag["ort"], "Emersleben")
        self.assertEqual(eintrag["gericht"], "Halberstadt")

    def test_aufgehoben_als_wahrheitswert(self) -> None:
        """Falle 4: die Quelle fuehrt zwei Wahrheitswerte statt Text."""
        self.assertIs(parse._aus_eintrag(self.REICH, "sachsen-anhalt")["aufgehoben"], False)
        self.assertIs(parse._aus_eintrag({**self.REICH, "aufgehoben": True},
                                         "sachsen-anhalt")["aufgehoben"], True)
        self.assertIs(parse._aus_eintrag({**self.REICH, "abgesagt": True},
                                         "sachsen-anhalt")["aufgehoben"], True)

    def test_ohne_angabe_bleibt_aufgehoben_offen(self) -> None:
        """Schweigen ist kein Nein - vor jeder Fahrt wird gegengeprueft."""
        knoten = {k: v for k, v in self.REICH.items()
                  if k not in ("aufgehoben", "abgesagt")}
        self.assertIsNone(parse._aus_eintrag(knoten, "sachsen-anhalt")["aufgehoben"])

    def test_adresse_der_detailseite(self) -> None:
        eintrag = parse._aus_eintrag(self.REICH, "sachsen-anhalt")
        self.assertTrue(eintrag["url"].startswith("/sachsen-anhalt/"))

    def test_kennung_mit_leerzeichen_wird_maskiert(self) -> None:
        eintrag = parse._aus_eintrag(self.SCHLANK, "sachsen-anhalt")
        self.assertNotIn(" ", eintrag["url"])
        self.assertIn("%20", eintrag["url"])

    def test_termin_wird_deutbar(self) -> None:
        eintrag = parse._aus_eintrag(self.REICH, "sachsen-anhalt")
        self.assertEqual(aufgaben.als_datum(eintrag["termin"]), date(2026, 11, 6))

    def test_beide_bauformen_ergeben_ein_vollstaendiges_objekt(self) -> None:
        """Der Durchstich: aus dem Rohdatensatz bis zur Bewertung."""
        datei = Path(__file__).with_name("gemeinden.csv")
        if not datei.exists():
            self.skipTest("gemeinden.csv fehlt")
        verzeichnis = gemeinden.lade(datei)
        k = konfig.lade("config.toml")

        for name, knoten in (("reich", self.REICH), ("schlank", self.SCHLANK)):
            with self.subTest(bauform=name):
                eintrag = parse._aus_eintrag(knoten, "sachsen-anhalt")
                gemeinde = verzeichnis.finde(eintrag["ort"], "sachsen-anhalt")
                objekt = Objekt(
                    aktenzeichen=eintrag["aktenzeichen"], land="sachsen-anhalt",
                    ort=eintrag["ort"], plz=eintrag["plz"],
                    objektart=eintrag["objektart"],
                    verkehrswert=eintrag["verkehrswert"],
                    aufgehoben=eintrag["aufgehoben"],
                    einwohner=gemeinde.einwohner if gemeinde else None,
                    quellen={"verkehrswert": Herkunft.TREFFERLISTE},
                )
                bewertung = regeln.bewerte(objekt, k)
                self.assertIsNotNone(eintrag["verkehrswert"])
                self.assertIsNotNone(bewertung.hoechstgebot)
                self.assertIsNotNone(bewertung.gik, "Ohne Verkehrswert keine GIK")


class TestObjektartFalle3(unittest.TestCase):
    """Eine FEHLENDE Objektart ist etwas anderes als eine wertlose."""

    def setUp(self) -> None:
        self.k = konfig.lade("config.toml")

    def _bewerte(self, art):
        return regeln.bewerte(
            Objekt(aktenzeichen="X 1/25", land="sachsen", objektart=art,
                   verkehrswert=20000.0), self.k)

    def test_fehlende_art_warnt_nicht(self) -> None:
        for art in (None, "", "   "):
            with self.subTest(art=art):
                bewertung = self._bewerte(art)
                self.assertFalse([w for w in bewertung.warnungen if "wertlos" in w])
                self.assertIn("Objektart", bewertung.fehlende_tatsachen)

    def test_sonstiges_warnt(self) -> None:
        bewertung = self._bewerte("Sonstiges")
        self.assertTrue([w for w in bewertung.warnungen if "wertlos" in w])
        self.assertTrue([w for w in bewertung.warnungen if "Greiz" in w])

    def test_sonstiges_als_teil_einer_aufzaehlung(self) -> None:
        bewertung = self._bewerte("land- und forstwirtschaftlich genutztes Grundstück, Sonstiges")
        self.assertTrue([w for w in bewertung.warnungen if "wertlos" in w])

    def test_brauchbare_art_warnt_nicht(self) -> None:
        bewertung = self._bewerte("Einfamilienhaus")
        self.assertFalse([w for w in bewertung.warnungen if "wertlos" in w])
        self.assertNotIn("Objektart", bewertung.fehlende_tatsachen)
