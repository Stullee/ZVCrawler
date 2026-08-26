"""Datenbankhygiene und Fristenpflege.

Diese Tests entstanden aus einem Betriebsbericht: 791 Objekte hatten 5588
Terminzeilen und 5594 Bewertungen an einem einzigen Tag, 988 Aufgaben
standen offen, 103 davon mit einer Frist in der Vergangenheit, und ein
Verkehrswert von 0 aus einer frueheren Fassung erzeugte ein Hoechstgebot
von 0 Euro.

Alle vier Befunde haben dieselbe Ursache: geschrieben wurde immer, geprueft
und aufgeraeumt nie.
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

import aufgaben
import db
import konfig


def _ablage(pfad: Path, grenzen: dict[str, tuple[float, float]] | None = None) -> db.Ablage:
    return db.Ablage(pfad, grenzen=grenzen)


class TestTerminliste(unittest.TestCase):
    """In SQLite gelten zwei NULL als verschieden. Eine UNIQUE-Bedingung
    ueber eine NULL-Spalte greift deshalb nie - genau das liess die
    Terminliste bei jedem Lauf um die volle Zahl der Objekte wachsen."""

    def setUp(self) -> None:
        self.ordner = tempfile.TemporaryDirectory()
        self.pfad = Path(self.ordner.name) / "zvg.sqlite3"
        self.addCleanup(self.ordner.cleanup)
        self.ablage = _ablage(self.pfad)
        self.objekt_id, _ = self.ablage.objekt_sichern(
            {"aktenzeichen": "3 K 25/24", "land": "sachsen", "ort": "Plauen"},
            {"ort": "trefferliste"},
        )

    def test_derselbe_termin_bleibt_eine_zeile(self) -> None:
        for _ in range(5):
            self.ablage.termin_sichern(self.objekt_id, "2026-10-15", "AG Plauen")
        self.assertEqual(
            self.ablage.wert("SELECT count(*) FROM termin"), 1,
            "Jeder Lauf legte bisher dieselbe Terminzeile erneut an.")

    def test_zweiter_termin_bleibt_eine_eigene_zeile(self) -> None:
        self.ablage.termin_sichern(self.objekt_id, "2026-10-15", "AG Plauen")
        self.ablage.termin_sichern(self.objekt_id, "2026-12-01", "AG Plauen")
        self.assertEqual(self.ablage.wert("SELECT count(*) FROM termin"), 2)

    def test_gericht_wird_nachgetragen_ohne_zu_verdoppeln(self) -> None:
        self.ablage.termin_sichern(self.objekt_id, "2026-10-15", None)
        self.ablage.termin_sichern(self.objekt_id, "2026-10-15", "AG Plauen")
        self.assertEqual(self.ablage.wert("SELECT count(*) FROM termin"), 1)
        self.assertEqual(self.ablage.wert("SELECT gericht FROM termin"), "AG Plauen")

    def test_alte_doppel_werden_beim_start_entfernt(self) -> None:
        """Eine Datenbank aus der alten Fassung wird beim Oeffnen bereinigt."""
        self.ablage.schliessen()
        roh = sqlite3.connect(self.pfad)
        # Die alte Tabellenfassung nachstellen: uhrzeit ohne Vorgabewert.
        # Genau daran scheiterte die Eindeutigkeit - in SQLite gelten zwei
        # NULL als verschieden.
        roh.execute("DROP INDEX IF EXISTS ux_termin")
        roh.execute("DROP TABLE termin")
        roh.execute(
            "CREATE TABLE termin (id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " objekt_id INTEGER NOT NULL, datum TEXT, uhrzeit TEXT, gericht TEXT,"
            " saal TEXT, art TEXT, bestaetigt_am TEXT,"
            " UNIQUE (objekt_id, datum, uhrzeit))")
        for _ in range(20):
            roh.execute(
                "INSERT OR IGNORE INTO termin (objekt_id, datum, gericht) VALUES (?,?,?)",
                (self.objekt_id, "2026-10-15", "AG Plauen"))
        roh.commit()
        self.assertEqual(roh.execute("SELECT count(*) FROM termin").fetchone()[0], 20,
                         "INSERT OR IGNORE greift ueber eine NULL-Spalte nicht.")
        roh.close()

        wieder = _ablage(self.pfad)
        self.addCleanup(wieder.schliessen)
        self.assertEqual(wieder.wert("SELECT count(*) FROM termin"), 1)
        self.assertTrue(any("Doppel" in was for was in wieder.aufgeraeumt))
        # Und danach kommen die Doppel nicht wieder.
        wieder.termin_sichern(self.objekt_id, "2026-10-15", "AG Plauen")
        self.assertEqual(wieder.wert("SELECT count(*) FROM termin"), 1)


class TestBewertungswachstum(unittest.TestCase):
    """Je Objekt und Tag eine Bewertung. Der Verlauf ueber Tage bleibt,
    die blosse Wiederholung desselben Laufs nicht."""

    def setUp(self) -> None:
        self.ordner = tempfile.TemporaryDirectory()
        self.addCleanup(self.ordner.cleanup)
        self.ablage = _ablage(Path(self.ordner.name) / "zvg.sqlite3")
        self.addCleanup(self.ablage.schliessen)
        self.objekt_id, _ = self.ablage.objekt_sichern(
            {"aktenzeichen": "3 K 25/24", "land": "sachsen"}, {})
        self.k = konfig.lade("config.toml")
        self.regelstand_id, _ = self.ablage.regelstand_sichern(self.k.regelstand())

    def _bewerte(self, hoechstgebot: float) -> None:
        import regeln
        bewertung = regeln.Bewertung(
            status=regeln.Status.UNVOLLSTAENDIG, hoechstgebot=hoechstgebot,
            hoechstgebot_roh=hoechstgebot, bindende_grenze="kasse", gik=None,
            rendite=None, b=0.24, b_gerechnet=None, sanierungspuffer=3000.0,
            sanierungspuffer_quelle="Pauschale", mindestgebot_5_10=None,
            grenze_7_10=None, sicherheitsleistung=None, jahreskaltmiete=None,
            bodenmiete=None, vw_obergrenze=None,
        )
        self.ablage.bewertung_sichern(self.objekt_id, bewertung, self.regelstand_id)

    def test_zehn_laeufe_am_selben_tag_ergeben_eine_zeile(self) -> None:
        for i in range(10):
            self._bewerte(20000.0 + i)
        self.assertEqual(
            self.ablage.wert("SELECT count(*) FROM bewertung"), 1,
            "Jeder Lauf legte bisher eine weitere Bewertung an.")

    def test_die_zeile_traegt_das_juengste_ergebnis(self) -> None:
        self._bewerte(20000.0)
        self._bewerte(26160.0)
        self.assertEqual(
            self.ablage.wert("SELECT hoechstgebot FROM bewertung"), 26160.0)

    def test_ein_frueherer_tag_bleibt_stehen(self) -> None:
        self._bewerte(20000.0)
        gestern = (date.today() - timedelta(days=1)).isoformat()
        with self.ablage.schreiben() as verbindung:
            verbindung.execute("UPDATE bewertung SET datum = ?", (gestern,))
        self._bewerte(26160.0)
        self.assertEqual(self.ablage.wert("SELECT count(*) FROM bewertung"), 2)


class TestUnhaltbareWerte(unittest.TestCase):
    """Ein Wert ausserhalb der Plausibilitaetsgrenzen ist keine Angabe,
    sondern eine Luecke. Grundsatz 4 sorgt dafuer, dass ein einmal
    geschriebener Wert nie wieder ueberschrieben wird - also muss er
    ausdruecklich geleert werden."""

    def setUp(self) -> None:
        self.ordner = tempfile.TemporaryDirectory()
        self.addCleanup(self.ordner.cleanup)
        self.pfad = Path(self.ordner.name) / "zvg.sqlite3"
        self.grenzen = db.spaltengrenzen(konfig.lade("config.toml"))

    def test_verkehrswert_null_wird_geleert(self) -> None:
        ablage = _ablage(self.pfad)
        objekt_id, _ = ablage.objekt_sichern(
            {"aktenzeichen": "3 K 25/24", "land": "sachsen", "verkehrswert": 0.0},
            {"verkehrswert": "trefferliste"},
        )
        ablage.schliessen()

        wieder = _ablage(self.pfad, grenzen=self.grenzen)
        self.addCleanup(wieder.schliessen)
        zeile = wieder.eine("SELECT verkehrswert, quelle_je_feld FROM objekt WHERE id = ?",
                            objekt_id)
        self.assertIsNone(zeile["verkehrswert"])
        # Die Herkunft muss mit: sonst blockiert ein Eintrag ohne Wert
        # spaeter den echten Wert.
        self.assertNotIn("verkehrswert", json.loads(zeile["quelle_je_feld"]))
        self.assertTrue(any("verkehrswert" in was for was in wieder.aufgeraeumt))

    def test_gueltiger_wert_bleibt_unberuehrt(self) -> None:
        ablage = _ablage(self.pfad)
        objekt_id, _ = ablage.objekt_sichern(
            {"aktenzeichen": "3 K 25/24", "land": "sachsen", "verkehrswert": 17000.0},
            {"verkehrswert": "trefferliste"},
        )
        ablage.schliessen()
        wieder = _ablage(self.pfad, grenzen=self.grenzen)
        self.addCleanup(wieder.schliessen)
        self.assertEqual(
            wieder.wert("SELECT verkehrswert FROM objekt WHERE id = ?", objekt_id), 17000.0)

    def test_handeintrag_bleibt_stehen(self) -> None:
        """Die Grenzen fangen ein zu weites Suchmuster ab. Gegen einen
        Menschen, der die Akte in der Hand hatte, haben sie nichts zu sagen."""
        ablage = _ablage(self.pfad)
        objekt_id, _ = ablage.objekt_sichern(
            {"aktenzeichen": "3 K 25/24", "land": "sachsen"}, {})
        # 15 EUR Hausgeld liegt unter der unteren Grenze von 20 - von Hand
        # eingetragen ist es trotzdem eine Tatsache.
        ablage.objekt_merkmal(objekt_id, "hausgeld", 15.0, herkunft="handeintrag")
        ablage.schliessen()

        wieder = _ablage(self.pfad, grenzen=self.grenzen)
        self.addCleanup(wieder.schliessen)
        self.assertEqual(
            wieder.wert("SELECT hausgeld FROM objekt WHERE id = ?", objekt_id), 15.0)

    def test_ohne_uebergebene_grenzen_wird_nichts_geleert(self) -> None:
        """Grundsatz 3: die Ablage erfindet keine Schwellenwerte."""
        ablage = _ablage(self.pfad)
        objekt_id, _ = ablage.objekt_sichern(
            {"aktenzeichen": "3 K 25/24", "land": "sachsen", "verkehrswert": 0.0}, {})
        ablage.schliessen()
        wieder = _ablage(self.pfad)
        self.addCleanup(wieder.schliessen)
        self.assertEqual(
            wieder.wert("SELECT verkehrswert FROM objekt WHERE id = ?", objekt_id), 0.0)


class TestFristenverfall(unittest.TestCase):
    """Eine Frist, die vor dem heutigen Tag lag, war nie erfuellbar.
    Solche Aufgaben duerfen gar nicht erst entstehen."""

    def setUp(self) -> None:
        self.ordner = tempfile.TemporaryDirectory()
        self.addCleanup(self.ordner.cleanup)
        self.ablage = _ablage(Path(self.ordner.name) / "zvg.sqlite3")
        self.addCleanup(self.ablage.schliessen)
        self.k = konfig.lade("config.toml")
        self.heute = date(2026, 8, 26)

    def _objekt_mit_termin(self, termin: date) -> int:
        objekt_id, _ = self.ablage.objekt_sichern(
            {"aktenzeichen": f"K {termin.isoformat()}", "land": "sachsen",
             "ort": "Plauen"}, {})
        self.ablage.termin_sichern(objekt_id, termin.isoformat(), "AG Plauen")
        regelstand_id, _ = self.ablage.regelstand_sichern(self.k.regelstand())
        with self.ablage.schreiben() as verbindung:
            verbindung.execute(
                "INSERT INTO bewertung (objekt_id, datum, regelstand_id, status)"
                " VALUES (?,?,?,?)",
                (objekt_id, self.heute.isoformat(), regelstand_id, "unvollstaendig"))
        return objekt_id

    def test_vergangener_termin_erzeugt_keine_aufgabe(self) -> None:
        liste = aufgaben.erzeuge(
            self.k, objekt={"aktenzeichen": "3 K 25/24", "ort": "Plauen"},
            status="unvollstaendig", termin="2026-08-12", heute=self.heute)
        self.assertEqual(liste, [])

    def test_termin_am_heutigen_tag_zaehlt_noch(self) -> None:
        liste = aufgaben.erzeuge(
            self.k, objekt={"aktenzeichen": "3 K 25/24", "ort": "Plauen"},
            status="unvollstaendig", termin=self.heute.isoformat(), heute=self.heute)
        self.assertTrue(liste)

    def test_offene_aufgabe_verfaellt_mit_dem_termin(self) -> None:
        objekt_id = self._objekt_mit_termin(self.heute + timedelta(days=5))
        aufgaben.aktualisiere(self.k, self.ablage, heute=self.heute)
        offen = self.ablage.wert("SELECT count(*) FROM aufgabe WHERE status = 'offen'")
        self.assertGreater(offen, 0)

        # Der Termin ist vorbei.
        spaeter = self.heute + timedelta(days=6)
        aufgaben.aktualisiere(self.k, self.ablage, heute=spaeter)
        self.assertEqual(
            self.ablage.wert("SELECT count(*) FROM aufgabe WHERE status = 'offen'"), 0)
        self.assertEqual(
            self.ablage.wert("SELECT count(*) FROM aufgabe WHERE status = 'verfallen'"),
            offen)

    def test_neuer_termin_laesst_die_aufgabe_wieder_aufleben(self) -> None:
        objekt_id = self._objekt_mit_termin(self.heute + timedelta(days=5))
        aufgaben.aktualisiere(self.k, self.ablage, heute=self.heute)
        spaeter = self.heute + timedelta(days=6)
        aufgaben.aktualisiere(self.k, self.ablage, heute=spaeter)
        self.assertEqual(
            self.ablage.wert("SELECT count(*) FROM aufgabe WHERE status = 'offen'"), 0)

        # Zweiter Termin angesetzt.
        neuer = spaeter + timedelta(days=20)
        self.ablage.termin_sichern(objekt_id, neuer.isoformat(), "AG Plauen")
        aufgaben.aktualisiere(self.k, self.ablage, heute=spaeter)
        self.assertGreater(
            self.ablage.wert("SELECT count(*) FROM aufgabe WHERE status = 'offen'"), 0)

    def test_aufgehobener_termin_laesst_die_aufgabe_verfallen(self) -> None:
        objekt_id = self._objekt_mit_termin(self.heute + timedelta(days=5))
        aufgaben.aktualisiere(self.k, self.ablage, heute=self.heute)
        with self.ablage.schreiben() as verbindung:
            verbindung.execute("UPDATE objekt SET aufgehoben = 1 WHERE id = ?", (objekt_id,))
        aufgaben.aktualisiere(self.k, self.ablage, heute=self.heute)
        self.assertEqual(
            self.ablage.wert("SELECT count(*) FROM aufgabe WHERE status = 'offen'"), 0)

    def test_der_naechste_termin_bestimmt_die_frist(self) -> None:
        """Fuehrt ein Objekt zwei Termine, haengen die Fristen am kommenden."""
        objekt_id = self._objekt_mit_termin(self.heute + timedelta(days=10))
        self.ablage.termin_sichern(
            objekt_id, (self.heute + timedelta(days=90)).isoformat(), "AG Plauen")
        aufgaben.aktualisiere(self.k, self.ablage, heute=self.heute)
        zeile = self.ablage.eine(
            "SELECT faellig FROM aufgabe WHERE titel LIKE 'Akteneinsicht%'")
        self.assertIsNotNone(zeile)
        # Termin + 10 Tage, Frist 14 Tage davor -> vor dem heutigen Tag,
        # aber am NAECHSTEN Termin gerechnet, nicht am uebernaechsten.
        erwartet = (self.heute + timedelta(days=10) - timedelta(days=14)).isoformat()
        self.assertEqual(zeile["faellig"], erwartet)


class TestRegelstandsvergleich(unittest.TestCase):
    """Drei Regelstaende mit derselben Begruendung sagen nichts darueber,
    welche Schwelle sich verschoben hat. Das rechnet die Anwendung aus."""

    def setUp(self) -> None:
        self.ordner = tempfile.TemporaryDirectory()
        self.addCleanup(self.ordner.cleanup)
        self.ablage = _ablage(Path(self.ordner.name) / "zvg.sqlite3")
        self.addCleanup(self.ablage.schliessen)

    def _stand(self, hash_: str, werte: dict) -> None:
        self.ablage.regelstand_sichern(konfig.Regelstand(
            datei_hash=hash_, datum=date.today().isoformat(), aenderung="",
            begruendung="Erstfassung nach Projektauftrag", werte=werte))

    def test_die_geaenderte_schwelle_steht_da(self) -> None:
        self._stand("aaa", {"kasse.eigenkapital": 40000, "regeln.b1.modus": "warnung"})
        self._stand("bbb", {"kasse.eigenkapital": 45000, "regeln.b1.modus": "warnung"})
        zeile = self.ablage.eine("SELECT aenderung FROM regelstand ORDER BY id DESC LIMIT 1")
        self.assertIn("kasse.eigenkapital", zeile["aenderung"])
        self.assertIn("40000", zeile["aenderung"])
        self.assertIn("45000", zeile["aenderung"])
        self.assertNotIn("regeln.b1.modus", zeile["aenderung"])

    def test_ein_neuer_schluessel_wird_genannt(self) -> None:
        self._stand("aaa", {"kasse.eigenkapital": 40000})
        self._stand("bbb", {"kasse.eigenkapital": 40000, "sweep.detail.aktiv": True})
        zeile = self.ablage.eine("SELECT aenderung FROM regelstand ORDER BY id DESC LIMIT 1")
        self.assertIn("sweep.detail.aktiv", zeile["aenderung"])

    def test_erster_stand_sagt_das_auch(self) -> None:
        self._stand("aaa", {"kasse.eigenkapital": 40000})
        zeile = self.ablage.eine("SELECT aenderung FROM regelstand")
        self.assertIn("Erster", zeile["aenderung"])


class TestWohnungseigentumEinheitlich(unittest.TestCase):
    """Rangliste und Dossier muessen dieselbe Herleitung benutzen - sonst
    steht im Dossier ein anderes Hoechstgebot als in der Liste. Beim
    Hausgeldvorrecht sind das bis zu fuenf Prozent des Verkehrswerts."""

    def test_aus_der_objektart_erschlossen(self) -> None:
        from regeln import wohnungseigentum_aus
        self.assertTrue(wohnungseigentum_aus(None, "Eigentumswohnung"))
        self.assertFalse(wohnungseigentum_aus(None, "Einfamilienhaus"))
        self.assertIsNone(wohnungseigentum_aus(None, "Sonstiges"))
        self.assertIsNone(wohnungseigentum_aus(None, None))

    def test_das_feld_schlaegt_die_objektart(self) -> None:
        from regeln import wohnungseigentum_aus
        self.assertFalse(wohnungseigentum_aus(0, "Eigentumswohnung"))
        self.assertTrue(wohnungseigentum_aus(1, "Einfamilienhaus"))

    def test_wohnhaus_ist_kein_wohnungseigentum(self) -> None:
        """'Wohnhaus' enthaelt 'wohnung' nicht, aber 'Mehrfamilienwohnhaus'
        koennte beides treffen - der Ausschluss muss zuerst greifen."""
        from regeln import wohnungseigentum_aus
        self.assertFalse(wohnungseigentum_aus(None, "Mehrfamilienhaus"))
        self.assertFalse(wohnungseigentum_aus(None, "Reihenhaus"))

    def test_dossier_rechnet_wie_die_rangliste(self) -> None:
        import dossier
        import regeln

        class _Zeile(dict):
            def keys(self):        # sqlite3.Row-artig
                return super().keys()

        k = konfig.lade("config.toml")
        zeile = _Zeile({"wohnungseigentum": None, "objektart": "Eigentumswohnung",
                        "verkehrswert": 35600.0})
        objekt = regeln.Objekt(aktenzeichen="x", land="sachsen",
                               objektart="Eigentumswohnung", verkehrswert=35600.0)
        self.assertEqual(
            dossier._hausgeldvorrecht(k, zeile),
            regeln.hausgeldvorrecht(k, 35600.0, objekt.ist_wohnungseigentum),
        )


class TestUnmoeglichesGebot(unittest.TestCase):
    """Ein Hoechstgebot von 0 EUR ist kein Gebot, sondern die Aussage
    'mit dieser Kasse geht hier nichts'. Es gehoert als leeres Feld
    dargestellt, nicht als Zahl."""

    def setUp(self) -> None:
        self.k = konfig.lade("config.toml")

    def _bewerte(self, verkehrswert: float):
        import regeln
        return regeln.bewerte(regeln.Objekt(
            aktenzeichen="x", land="sachsen", ort="Plauen", einwohner=60000,
            objektart="Eigentumswohnung", verkehrswert=verkehrswert), self.k)

    def test_hoher_verkehrswert_ergibt_kein_gebot(self) -> None:
        # 5 Prozent Hausgeldvorrecht von 4,6 Mio uebersteigen die Kasse
        # um ein Vielfaches.
        bewertung = self._bewerte(4_614_540.0)
        self.assertIsNone(bewertung.hoechstgebot)
        self.assertIsNone(bewertung.hoechstgebot_roh)
        self.assertTrue(any("kein Gebot moeglich" in w for w in bewertung.warnungen))

    def test_normaler_verkehrswert_ergibt_ein_gebot(self) -> None:
        bewertung = self._bewerte(35_600.0)
        self.assertIsNotNone(bewertung.hoechstgebot)
        self.assertGreater(bewertung.hoechstgebot, 0)

    def test_die_oberflaeche_unterscheidet_offen_von_kein_gebot(self) -> None:
        import web
        self.assertIn("kein Gebot", web.stempel(None, True, verkehrswert=4_614_540.0))
        self.assertIn("offen", web.stempel(None, True, verkehrswert=None))
        self.assertIn("Kein Gebot möglich",
                      web.gebotsleiste(2_307_270.0, None, 4_614_540.0))


class TestDokumentart(unittest.TestCase):
    """Die frei angehaengten Dateien sind fast immer die Terminsbestimmung
    des Gerichts. Das muss dastehen, sonst liest sich die duenne Ausbeute
    wie ein Versagen des Gutachtenlesers."""

    def test_terminsbestimmung(self) -> None:
        import gutachten
        text = ("Amtsgericht Plauen\nTerminsbestimmung\n"
                "Im Wege der Zwangsvollstreckung soll am 15.10.2026 versteigert werden")
        self.assertEqual(gutachten.dokumentart(text), "terminsbestimmung")

    def test_verkehrswertgutachten(self) -> None:
        import gutachten
        text = ("Verkehrswertgutachten\nueber die Eigentumswohnung\n"
                "Wertermittlungsstichtag: 01.03.2025\n" + "Text " * 40)
        self.assertEqual(gutachten.dokumentart(text), "verkehrswertgutachten")

    def test_ohne_kennzeichen_bleibt_es_unbekannt(self) -> None:
        import gutachten
        self.assertEqual(gutachten.dokumentart("Irgendein Schriftstueck " * 10),
                         "unbekannt")

    def test_leerer_text(self) -> None:
        import gutachten
        self.assertEqual(gutachten.dokumentart(""), "unbekannt")

    def test_die_vier_belegten_dateien(self) -> None:
        """Gegen die fuenf Dateien, die tatsaechlich vorliegen. Zwei sind
        Vollgutachten, zwei kurze Exposes, eines ein reines Bild."""
        import gutachten
        import konfig as konfig_modul
        from pathlib import Path as _Pfad

        k = konfig_modul.lade("config.toml")
        ordner = _Pfad(__file__).with_name("exposes")
        if not ordner.exists():
            self.skipTest("Beispieldateien nicht vorhanden")
        erwartet = {
            "hameln_vollgutachten.pdf": "verkehrswertgutachten",
            "plauen_3-K-25-24.pdf": "verkehrswertgutachten",
            "altenburg_K-2-25.pdf": "expose",
            "chemnitz_24-K-291-24.pdf": "expose",
            "greiz_K-34-25.pdf": "unbekannt",      # reines Bild, keine Textebene
        }
        for name, art in erwartet.items():
            datei = ordner / name
            if not datei.exists():
                continue
            with self.subTest(datei=name):
                text, _ = gutachten.pdf_text(datei, k)
                self.assertEqual(gutachten.dokumentart(text), art)

    def test_herkunft_folgt_der_dokumentart(self) -> None:
        """Nur das Verkehrswertgutachten traegt die Herkunft 'gutachten'.
        Ein Expose ist nicht schwaecher belegt als ein Expose - aber auch
        nicht staerker."""
        import anreicherung
        from regeln import Herkunft
        self.assertEqual(anreicherung.HERKUNFT_JE_ART["verkehrswertgutachten"],
                         Herkunft.GUTACHTEN)
        self.assertEqual(anreicherung.HERKUNFT_JE_ART["terminsbestimmung"],
                         Herkunft.EXPOSE)
        self.assertEqual(anreicherung.HERKUNFT_JE_ART["unbekannt"], Herkunft.EXPOSE)


if __name__ == "__main__":
    unittest.main()
