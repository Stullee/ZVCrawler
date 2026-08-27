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

    def test_ferner_termin_erzeugt_noch_keinen_anruf(self) -> None:
        """Ohne diese Grenze entstand fuer jedes Objekt mit Termin sofort
        ein Anruf - 791 Aufgaben, ab dem Folgetag alle ueberfaellig."""
        liste = aufgaben.erzeuge(
            self.k, objekt={"aktenzeichen": "3 K 25/24", "ort": "Plauen"},
            status="unvollstaendig",
            termin=(self.heute + timedelta(days=90)).isoformat(), heute=self.heute)
        self.assertEqual(liste, [])

    def test_naher_termin_erzeugt_den_anruf(self) -> None:
        liste = aufgaben.erzeuge(
            self.k, objekt={"aktenzeichen": "3 K 25/24", "ort": "Plauen"},
            status="unvollstaendig",
            termin=(self.heute + timedelta(days=40)).isoformat(), heute=self.heute)
        titel = [a["titel"] for a in liste]
        self.assertIn("Amtsgericht anrufen: 3 K 25/24", titel)
        # Die Frist haengt am Termin, nicht am Tag des Anlegens - sonst
        # waere die Aufgabe am naechsten Tag schon ueberfaellig.
        anruf = next(a for a in liste if a["titel"].startswith("Amtsgericht"))
        self.assertGreaterEqual(anruf["faellig"], self.heute.isoformat())

    def test_abgelehntes_objekt_laesst_die_aufgabe_verfallen(self) -> None:
        """Kippt der Status, ist der Anlass weg. 926 offene Aufgaben fuer
        189 Objekte, die ueberhaupt noch im Rennen sind, sind keine Liste."""
        objekt_id = self._objekt_mit_termin(self.heute + timedelta(days=5))
        aufgaben.aktualisiere(self.k, self.ablage, heute=self.heute)
        self.assertGreater(
            self.ablage.wert("SELECT count(*) FROM aufgabe WHERE status = 'offen'"), 0)

        with self.ablage.schreiben() as verbindung:
            verbindung.execute(
                "UPDATE bewertung SET status = 'abgelehnt' WHERE objekt_id = ?",
                (objekt_id,))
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


class TestQuellwerte(unittest.TestCase):
    """Was die Trefferliste liefert und was davon ankommt."""

    def test_platzhalter_gilt_nicht_als_wert(self) -> None:
        """Next.js schreibt fehlende Felder als "$undefined". Galt das als
        vorhandener Wert, wurde das danebenstehende Textfeld nie geprueft -
        48 saechsische Objekte standen deshalb ohne Verkehrswert da."""
        import parse
        knoten = {"aktenzeichen": "1 K 1-25", "verkehrswert_zahl": "$undefined",
                  "verkehrswert": "35.600 €", "adresse": "Weg 1, 06847 Dessau"}
        self.assertEqual(parse._aus_eintrag(knoten, "sachsen")["verkehrswert"], 35600.0)

    def test_unbrauchbare_zahl_laesst_den_text_zum_zug_kommen(self) -> None:
        import parse
        knoten = {"aktenzeichen": "1 K 2-25", "verkehrswert_zahl": 1,
                  "verkehrswert": "128.000 €", "adresse": "Weg 1, 06847 Dessau"}
        self.assertEqual(parse._aus_eintrag(knoten, "sachsen")["verkehrswert"], 128000.0)

    def test_ohne_zweiten_wert_bleibt_es_leer(self) -> None:
        """Geraten wird nicht - und der Rohwert wird gemeldet."""
        import parse
        knoten = {"aktenzeichen": "1 K 3-25", "verkehrswert_zahl": "$undefined",
                  "adresse": "04880 Trossin"}
        eintrag = parse._aus_eintrag(knoten, "sachsen")
        self.assertIsNone(eintrag["verkehrswert"])
        self.assertIn("$undefined", eintrag["roh_ungenutzt"]["verkehrswert"])

    def test_anschrift_ohne_strasse(self) -> None:
        """Belegte Anschriften der Quelle ohne Strasse. Ohne diesen Zweig
        blieb der ganze Text als Strasse stehen und der Ort fehlte - damit
        auch die Einwohnerzahl und B.6."""
        import parse
        for text, ort, plz in (("04889 Belgern-Schildau", "Belgern-Schildau", "04889"),
                               ("04880 Trossin", "Trossin", "04880"),
                               ("., 02999 Lohsa, Driewitz, Litschen", "Lohsa", "02999")):
            with self.subTest(text=text):
                zerlegt = parse.zerlege_anschrift(text)
                self.assertEqual(zerlegt["ort"], ort)
                self.assertEqual(zerlegt["plz"], plz)
                self.assertIsNone(zerlegt["strasse"])

    def test_anschrift_mit_strasse_bleibt_unveraendert(self) -> None:
        import parse
        zerlegt = parse.zerlege_anschrift("Meiereistr. 9, 06847 Dessau-Roßlau")
        self.assertEqual(zerlegt["strasse"], "Meiereistr. 9")
        self.assertEqual(zerlegt["ort"], "Dessau-Roßlau")


class TestZitatauswertung(unittest.TestCase):
    """Der Abschnitt 'Quellen Beschreibung' der Detailseite ist laut
    Kanalwissen ein woertliches Gutachtenzitat. Er stand bisher nur da."""

    def setUp(self) -> None:
        self.k = konfig.lade("config.toml")

    def test_zahlen_aus_dem_zitat(self) -> None:
        import gutachten
        zitat = ("Es handelt sich um eine Eigentumswohnung im Erdgeschoss. Die "
                 "Wohnfläche beträgt ca. 58,40 m². Das Gebäude wurde 1912 errichtet. "
                 "Die Wohnung ist vermietet; die Jahreskaltmiete beträgt 2.544,00 EUR. "
                 "Das Hausgeld beläuft sich auf 145,00 EUR monatlich.")
        gelesen = gutachten.lies_text(zitat, self.k)
        self.assertEqual(gelesen.wert("flaeche"), 58.40)
        self.assertEqual(gelesen.wert("ist_miete_jahr"), 2544.0)
        self.assertEqual(gelesen.wert("hausgeld_monat"), 145.0)
        self.assertEqual(gelesen.wert("baujahr"), 1912)
        # Jeder Wert traegt seine Fundstelle, sonst waere er nicht durchgekommen.
        for name in ("flaeche", "ist_miete_jahr", "hausgeld_monat"):
            self.assertIn(gelesen.zitat(name), zitat)

    def test_leeres_zitat_liefert_nichts(self) -> None:
        import gutachten
        self.assertEqual(gutachten.lies_text("", self.k).felder, {})

    def test_baujahr_braucht_ein_bauwort(self) -> None:
        """Eine Jahreszahl allein sagt nichts darueber, wann gebaut wurde.
        In Hameln stand "Ausstattungszustand von 1962" - das echte Baujahr
        war zufaellig auch 1962, aber der Weg dorthin waere falsch gewesen."""
        import parse
        for text, erwartet in (
            ("Das Gebäude wurde 1912 errichtet.", 1912),
            ("errichtet im Jahre 1912", 1912),
            ("Bj. 1908", 1908),
            ("erbaut um 1900", 1900),
            ("Ausstattungszustand von 1962", None),
            ("Das Haus stammt aus dem Jahr 1900.", None),
            ("Die Fenster wurden 1998 erneuert.", None),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse.baujahr(text)[0], erwartet)

    def test_die_grenzen_gelten_auch_hier(self) -> None:
        """Der Rohertragsvervielfaeltiger ist keine Miete - der Fehler um
        das Dreissigfache darf auch aus dem Zitat nicht kommen."""
        import gutachten
        zitat = "Rohertragsvervielfältiger (Verkehrswert / Jahreskaltmiete) 4,54 €"
        gelesen = gutachten.lies_text(zitat, self.k)
        self.assertIsNone(gelesen.wert("ist_miete_jahr"))


class TestReferenzebenen(unittest.TestCase):
    """Ohne belegte Marktuntergrenze blieb B.9a bei allen 791 Objekten
    offen. Niemand traegt 800 Ortsmietspiegel von Hand ein - fuenf
    Landeswerte schon."""

    def setUp(self) -> None:
        self.ordner = tempfile.TemporaryDirectory()
        self.addCleanup(self.ordner.cleanup)
        self.ablage = _ablage(Path(self.ordner.name) / "zvg.sqlite3")
        self.addCleanup(self.ablage.schliessen)

    def test_ohne_eintrag_bleibt_es_leer(self) -> None:
        self.assertEqual(
            self.ablage.marktuntergrenze("Plauen", land="sachsen"), (None, False, ""))

    def test_landeswert_greift_fuer_jeden_ort_des_landes(self) -> None:
        self.ablage.referenz_miete_sichern(
            ort="land:sachsen", unterer_rand=4.50, ist_belegt=True, ebene="land")
        wert, belegt, ebene = self.ablage.marktuntergrenze("Plauen", land="sachsen")
        self.assertEqual((wert, belegt, ebene), (4.50, True, "land"))

    def test_landeswert_gilt_nicht_fuer_ein_anderes_land(self) -> None:
        """Ein Wert von einem anderen Land waere geraten (Grundsatz 2)."""
        self.ablage.referenz_miete_sichern(
            ort="land:sachsen", unterer_rand=4.50, ist_belegt=True, ebene="land")
        self.assertEqual(
            self.ablage.marktuntergrenze("Greiz", land="thueringen"), (None, False, ""))

    def test_ortswert_schlaegt_den_landeswert(self) -> None:
        self.ablage.referenz_miete_sichern(
            ort="land:sachsen", unterer_rand=4.50, ist_belegt=True, ebene="land")
        self.ablage.referenz_miete_sichern(
            ort="Plauen", unterer_rand=5.20, ist_belegt=True)
        self.assertEqual(
            self.ablage.marktuntergrenze("Plauen", land="sachsen"), (5.20, True, "ort"))

    def test_der_befund_nennt_die_ebene(self) -> None:
        """Ein grober Wert darf sich nicht wie ein ortsscharfer lesen."""
        import regeln
        k = konfig.lade("config.toml")
        objekt = regeln.Objekt(aktenzeichen="x", land="sachsen", ort="Plauen",
                               objektart="Eigentumswohnung", verkehrswert=17000.0,
                               flaeche=69.32, einwohner=60000)
        bewertung = regeln.bewerte(objekt, k, marktuntergrenze=4.50,
                                   marktuntergrenze_belegt=True,
                                   marktuntergrenze_ebene="land")
        b9 = [b for b in bewertung.kaskade if b.regel == "B9"]
        self.assertTrue(any("NICHT ortsscharf" in b.begruendung for b in b9))

    def test_ortsscharfer_befund_traegt_keinen_zusatz(self) -> None:
        import regeln
        k = konfig.lade("config.toml")
        objekt = regeln.Objekt(aktenzeichen="x", land="sachsen", ort="Plauen",
                               objektart="Eigentumswohnung", verkehrswert=17000.0,
                               flaeche=69.32, einwohner=60000)
        bewertung = regeln.bewerte(objekt, k, marktuntergrenze=4.50,
                                   marktuntergrenze_belegt=True,
                                   marktuntergrenze_ebene="ort")
        b9 = [b for b in bewertung.kaskade if b.regel == "B9"]
        self.assertFalse(any("ortsscharf" in b.begruendung for b in b9))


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


class TestNebenlaeufigkeit(unittest.TestCase):
    """Eine geteilte sqlite3-Verbindung war der schwerste Befund der
    Codepruefung. Die Transaktion gehoert der VERBINDUNG, nicht dem Thread;
    check_same_thread=False schaltet nur Pythons Warnung ab.

    Gemessen vor der Reparatur, drei produktnahe Durchgaenge:
      IntegrityError: FOREIGN KEY constraint failed   nach 8 von 400
      OperationalError: cannot commit                 nach 16 von 400
      vier schreibende Threads: 893 von 1200 Zeilen verloren
    """

    def setUp(self) -> None:
        self.ordner = tempfile.TemporaryDirectory()
        self.addCleanup(self.ordner.cleanup)
        self.k = konfig.lade("config.toml")
        self.ablage = _ablage(Path(self.ordner.name) / "zvg.sqlite3")
        self.addCleanup(self.ablage.schliessen)
        self.regelstand_id, _ = self.ablage.regelstand_sichern(self.k.regelstand())

    def test_jeder_thread_hat_seine_eigene_verbindung(self) -> None:
        import threading as _t

        gesehen: list[int] = []
        gesehen.append(id(self.ablage.verbindung))

        def im_faden() -> None:
            gesehen.append(id(self.ablage.verbindung))

        faden = _t.Thread(target=im_faden)
        faden.start()
        faden.join()
        self.assertEqual(len(set(gesehen)), 2, "Beide Threads teilen sich eine Verbindung.")

    def test_zwei_schreiber_verlieren_nichts(self) -> None:
        import threading as _t
        import regeln

        fehler: list[str] = []

        def objekte() -> None:
            try:
                for i in range(60):
                    objekt_id, _ = self.ablage.objekt_sichern(
                        {"aktenzeichen": f"N {i}/26", "land": "sachsen",
                         "ort": "Plauen", "verkehrswert": 20000.0 + i},
                        {"verkehrswert": "trefferliste"})
                    objekt = regeln.Objekt(
                        aktenzeichen=f"N {i}/26", land="sachsen", ort="Plauen",
                        verkehrswert=20000.0 + i, einwohner=60000)
                    self.ablage.bewertung_sichern(
                        objekt_id, regeln.bewerte(objekt, self.k), self.regelstand_id)
                    self.ablage.termin_sichern(objekt_id, "2026-10-15", "AG Plauen")
            except Exception as f:               # noqa: BLE001
                fehler.append(f"objekte: {type(f).__name__}: {f}")

        def entscheidungen() -> None:
            try:
                for i in range(60):
                    self.ablage.entscheidung_sichern(
                        thema=f"Notiz {i}", entscheidung="angesehen", begruendung="")
            except Exception as f:               # noqa: BLE001
                fehler.append(f"entscheidungen: {type(f).__name__}: {f}")

        faeden = [_t.Thread(target=objekte), _t.Thread(target=entscheidungen)]
        for faden in faeden:
            faden.start()
        for faden in faeden:
            faden.join()

        self.assertEqual(fehler, [])
        self.assertEqual(self.ablage.wert("SELECT count(*) FROM objekt"), 60)
        self.assertEqual(self.ablage.wert("SELECT count(*) FROM bewertung"), 60)
        self.assertEqual(self.ablage.wert("SELECT count(*) FROM termin"), 60)
        self.assertEqual(self.ablage.wert("SELECT count(*) FROM entscheidung"), 60)

    def test_fremdschluessel_gelten_je_verbindung(self) -> None:
        """PRAGMA foreign_keys wirkt auf die Verbindung, nicht auf die Datei -
        eine neue Thread-Verbindung muss es selbst setzen."""
        import threading as _t

        ergebnis: list[int] = []

        def im_faden() -> None:
            ergebnis.append(
                self.ablage.verbindung.execute("PRAGMA foreign_keys").fetchone()[0])

        faden = _t.Thread(target=im_faden)
        faden.start()
        faden.join()
        self.assertEqual(ergebnis, [1])


class TestLaufsperre(unittest.TestCase):
    """Vorher lebte die Sperre im Webdienst, und der Zeitplan kannte sie
    nicht - zwei Laeufe gleichzeitig waren jederzeit moeglich."""

    def test_nur_einer_kommt_durch(self) -> None:
        import threading as _t
        import zvgsweep

        durch, abgewiesen = [], []

        def versuch(nummer: int) -> None:
            try:
                with zvgsweep.laufsperre():
                    durch.append(nummer)
                    _t.Event().wait(0.2)
            except zvgsweep.LaeuftBereits:
                abgewiesen.append(nummer)

        faeden = [_t.Thread(target=versuch, args=(i,)) for i in range(4)]
        for faden in faeden:
            faden.start()
        for faden in faeden:
            faden.join()

        self.assertEqual(len(durch), 1)
        self.assertEqual(len(abgewiesen), 3)
        self.assertFalse(zvgsweep.laeuft_gerade(), "Die Sperre wurde nicht freigegeben.")

    def test_nach_einer_ausnahme_ist_sie_wieder_frei(self) -> None:
        import zvgsweep

        with self.assertRaises(ValueError):
            with zvgsweep.laufsperre():
                raise ValueError("mittendrin")
        self.assertFalse(zvgsweep.laeuft_gerade())


class TestAbgebrocheneLaeufe(unittest.TestCase):
    """Ein hart gestorbener Prozess (SIGKILL, Speichermangel,
    Containerneustart) hinterliess eine Lauf-Zeile auf 'laeuft'. Die
    Oberflaeche zeigte sie dauerhaft als laufend, und der Fehlersensor
    blieb aus - ein still gescheiterter Lauf."""

    def setUp(self) -> None:
        self.ordner = tempfile.TemporaryDirectory()
        self.addCleanup(self.ordner.cleanup)
        self.pfad = Path(self.ordner.name) / "zvg.sqlite3"

    def test_beim_start_geschlossen_und_gemeldet(self) -> None:
        ablage = _ablage(self.pfad)
        for _ in range(3):
            ablage.lauf_beginnen()
        ablage.schliessen()

        wieder = _ablage(self.pfad)
        self.addCleanup(wieder.schliessen)
        self.assertEqual(
            wieder.wert("SELECT count(*) FROM lauf WHERE status = 'laeuft'"), 0)
        self.assertEqual(
            wieder.wert("SELECT count(*) FROM lauf WHERE status = 'abgebrochen'"), 3)
        self.assertTrue(any(was.startswith("lauf:") for was in wieder.aufgeraeumt),
                        f"Nicht gemeldet: {wieder.aufgeraeumt}")

    def test_ein_fertiger_lauf_bleibt_fertig(self) -> None:
        ablage = _ablage(self.pfad)
        lauf_id = ablage.lauf_beginnen()
        ablage.lauf_beenden(lauf_id, status="fertig", gesichtet=800)
        ablage.schliessen()

        wieder = _ablage(self.pfad)
        self.addCleanup(wieder.schliessen)
        self.assertEqual(wieder.wert("SELECT status FROM lauf"), "fertig")

    def test_eine_vorhandene_meldung_bleibt_stehen(self) -> None:
        ablage = _ablage(self.pfad)
        lauf_id = ablage.lauf_beginnen()
        with ablage.schreiben() as verbindung:
            verbindung.execute("UPDATE lauf SET meldung = ? WHERE id = ?",
                               ("robots.txt untersagt den Zugriff", lauf_id))
        ablage.schliessen()

        wieder = _ablage(self.pfad)
        self.addCleanup(wieder.schliessen)
        self.assertIn("robots.txt", wieder.wert("SELECT meldung FROM lauf"))
