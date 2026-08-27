"""Tests fuer den Diagnosebericht.

Der wichtigste Teil ist die Verdeckung: der Bericht ist zum WEITERGEBEN
gedacht. Kommt darin ein Zugangsschluessel vor, ist er verbrannt.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import unittest
from pathlib import Path

import db
import diagnose
import konfig


def lade() -> konfig.Konfig:
    return konfig.lade("config.toml")


class TestVerdeckung(unittest.TestCase):
    """Was nach einem Schluessel aussieht, wird ersetzt."""

    def test_anthropic_schluessel(self) -> None:
        text = diagnose.verdecke("Fehler mit sk-ant-api03-AbCdEf123456789012345")
        self.assertNotIn("sk-ant", text)
        self.assertIn("«verdeckt»", text)

    def test_bearer_token(self) -> None:
        text = diagnose.verdecke("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abcdefgh")
        self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", text)

    def test_lange_hexkette(self) -> None:
        text = diagnose.verdecke("token " + "a1b2c3d4" * 6)
        self.assertNotIn("a1b2c3d4a1b2c3d4", text)

    def test_schluessel_wert_paare(self) -> None:
        for roh in ("api_key=geheim123", "TOKEN: abcdef", "password = hunter2"):
            with self.subTest(roh=roh):
                self.assertIn("«verdeckt»", diagnose.verdecke(roh))

    def test_harmloser_text_bleibt(self) -> None:
        text = "Verkehrswert 17.000 EUR, Aktenzeichen 3 K 25/24"
        self.assertEqual(diagnose.verdecke(text), text)

    def test_leerer_text(self) -> None:
        self.assertEqual(diagnose.verdecke(""), "")


class TestProtokollring(unittest.TestCase):
    def setUp(self) -> None:
        self.ring = diagnose.Protokollring(groesse=5)
        self.protokoll = logging.getLogger("zvg.probe.ring")
        self.protokoll.addHandler(self.ring)
        self.protokoll.setLevel(logging.DEBUG)

    def tearDown(self) -> None:
        self.protokoll.removeHandler(self.ring)

    def test_warnungen_und_fehler_werden_behalten(self) -> None:
        self.protokoll.warning("etwas stimmt nicht")
        self.protokoll.error("etwas ist kaputt")
        self.assertEqual(len(self.ring.eintraege), 2)
        self.assertEqual(self.ring.eintraege[-1]["stufe"], "ERROR")

    def test_info_wird_nicht_behalten(self) -> None:
        """Der Ring ist fuer Warnungen und Fehler, nicht fuer den Betrieb."""
        self.protokoll.info("alles gut")
        self.assertEqual(len(self.ring.eintraege), 0)

    def test_ring_laeuft_ueber(self) -> None:
        for nummer in range(12):
            self.protokoll.warning("Meldung %d", nummer)
        self.assertEqual(len(self.ring.eintraege), 5)
        self.assertIn("11", self.ring.eintraege[-1]["text"])

    def test_ausnahmen_werden_mitgeschrieben(self) -> None:
        try:
            raise ValueError("etwas ging schief")
        except ValueError:
            self.protokoll.exception("beim Lauf")
        self.assertIn("spur", self.ring.eintraege[-1])
        self.assertIn("etwas ging schief", self.ring.eintraege[-1]["spur"])

    def test_auch_im_protokoll_wird_verdeckt(self) -> None:
        self.protokoll.error("Aufruf mit sk-ant-api03-GeheimGeheim12345678")
        self.assertNotIn("sk-ant", self.ring.eintraege[-1]["text"])

    def test_einhaengen_ist_nur_einmal(self) -> None:
        wurzel = logging.getLogger()
        vorher = list(wurzel.handlers)
        try:
            diagnose.ring_einhaengen()
            diagnose.ring_einhaengen()
            self.assertEqual(wurzel.handlers.count(diagnose.RING), 1)
        finally:
            wurzel.handlers = vorher


class TestBericht(unittest.TestCase):
    def setUp(self) -> None:
        self.k = lade()
        self.verzeichnis = tempfile.TemporaryDirectory()
        self.ablage = db.Ablage(Path(self.verzeichnis.name) / "t.sqlite3")
        self.ablage.regelstand_sichern(self.k.regelstand())

    def tearDown(self) -> None:
        self.ablage.schliessen()
        self.verzeichnis.cleanup()

    def test_bericht_entsteht_auch_bei_leerer_ablage(self) -> None:
        text = diagnose.erzeuge(self.k, self.ablage)
        self.assertIn("# Diagnosebericht ZVG-Assistent", text)
        self.assertIn("## Selbstprüfung", text)

    def test_alle_abschnitte_vorhanden(self) -> None:
        text = diagnose.erzeuge(self.k, self.ablage)
        for abschnitt in ("Selbstprüfung", "Bestand", "Status der Objekte",
                          "Ablehnungen nach Regel", "Was am häufigsten fehlt",
                          "Aufgabenlage", "Referenzwerte", "Regelstände",
                          "Letzte Läufe", "Warnungen und Fehler seit dem Start"):
            with self.subTest(abschnitt=abschnitt):
                self.assertIn(f"## {abschnitt}", text)

    def test_der_schluessel_steht_nie_im_bericht(self) -> None:
        """Der Bericht ist zum Weitergeben. Ein Schluessel darin ist verbrannt."""
        geheim = "sk-ant-api03-DiesIstEinGeheimerSchluessel1234567890"
        alt = os.environ.get("ANTHROPIC_API_KEY")
        os.environ["ANTHROPIC_API_KEY"] = geheim
        try:
            text = diagnose.erzeuge(self.k, self.ablage, voll=True)
        finally:
            if alt is None:
                os.environ.pop("ANTHROPIC_API_KEY", None)
            else:
                os.environ["ANTHROPIC_API_KEY"] = alt

        self.assertNotIn(geheim, text)
        self.assertNotIn("sk-ant", text)
        # Dass er gesetzt IST, darf drinstehen - das ist die Information.
        self.assertIn("ANTHROPIC_API_KEY", text)

    def test_supervisor_token_steht_nie_im_bericht(self) -> None:
        geheim = "a1b2c3d4e5f6" * 8
        alt = os.environ.get("SUPERVISOR_TOKEN")
        os.environ["SUPERVISOR_TOKEN"] = geheim
        try:
            text = diagnose.erzeuge(self.k, self.ablage)
        finally:
            if alt is None:
                os.environ.pop("SUPERVISOR_TOKEN", None)
            else:
                os.environ["SUPERVISOR_TOKEN"] = alt
        self.assertNotIn(geheim, text)

    def test_kontaktadresse_wird_nur_angedeutet(self) -> None:
        import os as os_modul
        alt = os_modul.environ.get("ZVG_KONTAKT")
        os_modul.environ["ZVG_KONTAKT"] = "maxmustermann@example.org"
        try:
            k = lade()
            text = diagnose.erzeuge(k, self.ablage)
        finally:
            if alt is None:
                os_modul.environ.pop("ZVG_KONTAKT", None)
            else:
                os_modul.environ["ZVG_KONTAKT"] = alt
        self.assertNotIn("maxmustermann", text)
        self.assertIn("ma…@example.org", text)

    def test_beispieladresse_ist_ein_fehler(self) -> None:
        """Ohne echte Kontaktadresse wird nicht abgerufen - das muss auffallen."""
        text = diagnose.erzeuge(self.k, self.ablage)
        self.assertIn("Kontaktadresse", text)

    def test_stichprobe_nur_auf_wunsch(self) -> None:
        knapp = diagnose.erzeuge(self.k, self.ablage, voll=False)
        voll = diagnose.erzeuge(self.k, self.ablage, voll=True)
        self.assertNotIn("## Objektstichprobe", knapp)
        self.assertIn("## Objektstichprobe", voll)

    def test_protokoll_landet_im_bericht(self) -> None:
        ring = diagnose.Protokollring()
        protokoll = logging.getLogger("zvg.probe.bericht")
        protokoll.addHandler(ring)
        try:
            protokoll.error("Der Lauf ist an Seite 3 abgebrochen")
        finally:
            protokoll.removeHandler(ring)
        text = diagnose.erzeuge(self.k, self.ablage, ring=ring)
        self.assertIn("an Seite 3 abgebrochen", text)

    def test_fehler_stehen_ganz_oben(self) -> None:
        text = diagnose.erzeuge(self.k, self.ablage)
        kopf = text.split("## Selbstprüfung")[0]
        self.assertTrue("Fehler" in kopf or "Hinweis" in kopf)

    def test_kaputte_konfiguration_bricht_den_bericht_nicht(self) -> None:
        """Gerade wenn etwas kaputt ist, muss der Bericht entstehen."""
        self.ablage.verbindung.execute("DROP TABLE aufgabe")
        self.ablage.verbindung.commit()
        text = diagnose.erzeuge(self.k, self.ablage)
        self.assertIn("# Diagnosebericht", text)


class TestFerndiagnose(unittest.TestCase):
    """Abschnitte, die sagen, WARUM ein Feld leer bleibt.

    Anlass: ein Bericht aus dem Betrieb zeigte 791 Objekte, bei denen Ort,
    Objektart und Wohnflaeche saemtlich fehlten. Aus der Ferne liess sich
    nicht sagen, ob die Quelle sie nicht liefert oder der Parser ihren
    Namen nicht kennt.
    """

    def setUp(self) -> None:
        self.k = lade()
        self.verzeichnis = tempfile.TemporaryDirectory()
        self.ablage = db.Ablage(Path(self.verzeichnis.name) / "t.sqlite3")
        self.ablage.objekt_sichern(
            {"aktenzeichen": "1 K 1/25", "land": "sachsen", "ort": "Plauen",
             "verkehrswert": 17000.0},
            {"verkehrswert": "trefferliste"})
        self.ablage.objekt_sichern(
            {"aktenzeichen": "2 K 2/25", "land": "thueringen", "verkehrswert": 25000.0},
            {"verkehrswert": "trefferliste"})

    def tearDown(self) -> None:
        self.ablage.schliessen()
        self.verzeichnis.cleanup()

    def test_feldabdeckung_nennt_fehlende_felder(self) -> None:
        text = diagnose._feldabdeckung(self.ablage)
        self.assertIn("Von **2** Objekten", text)
        self.assertIn("← fehlt ganz", text)
        zeile = next(z for z in text.splitlines() if z.startswith("| flaeche "))
        self.assertIn("← fehlt ganz", zeile)

    def test_feldabdeckung_zaehlt_teilweise_belegte_richtig(self) -> None:
        zeile = next(z for z in diagnose._feldabdeckung(self.ablage).splitlines()
                     if z.startswith("| ort "))
        self.assertIn("| 1 |", zeile)
        self.assertIn("50%", zeile)

    def test_laenderverteilung(self) -> None:
        text = diagnose._laender(self.ablage)
        self.assertIn("sachsen", text)
        self.assertIn("thueringen", text)

    def test_quellfelder_ohne_lauf(self) -> None:
        self.assertIn("Noch kein Lauf", diagnose._quellfelder(self.ablage))

    def test_quellfelder_nennen_was_nie_ankam(self) -> None:
        lauf_id = self.ablage.lauf_beginnen()
        self.ablage.lauf_beenden(lauf_id, status="fertig", roh_felder=json.dumps({
            "schluessel": {"caseNumber": 30, "marketValue": 30, "municipality": 30},
            "belegt": {"aktenzeichen": 30, "verkehrswert": 30},
            "gesichtet": 30,
        }))
        text = diagnose._quellfelder(self.ablage)
        self.assertIn("`municipality`", text, "Der Schlüssel der Quelle muss dastehen.")
        self.assertIn("führt die Quelle keinen gelesenen Schlüssel", text)
        # municipality fuehrt die Quelle, gelesen wird es nicht - genau das
        # muss der Bericht sagen, sonst sucht man den Fehler bei der Quelle.
        self.assertIn("`municipality`", text)
        self.assertIn("die niemand liest", text)
        zeile = next(z for z in text.splitlines() if z.startswith("| ort "))
        self.assertIn("keinen gelesenen Schlüssel", zeile)

    def test_quellfeld_mit_unbrauchbarem_rohwert(self) -> None:
        """Der Schluessel war da, der Wert kam nicht durch - das ist etwas
        anderes als eine Quelle, die nichts liefert. Der Rohwert muss dastehen."""
        lauf_id = self.ablage.lauf_beginnen()
        self.ablage.lauf_beenden(lauf_id, status="fertig", roh_felder=json.dumps({
            "schluessel": {"aktenzeichen": 30, "verkehrswert_zahl": 30},
            "belegt": {"aktenzeichen": 30},
            "ungenutzt": {"verkehrswert": 30},
            "beispiele": {"verkehrswert": ["verkehrswert_zahl=0"]},
            "verworfen": {"ohne Aktenzeichen": 17},
            "gesichtet": 30,
        }))
        text = diagnose._quellfelder(self.ablage)
        zeile = next(z for z in text.splitlines() if z.startswith("| verkehrswert "))
        self.assertIn("30× nicht verwertbar", zeile)
        self.assertIn("verkehrswert_zahl=0", zeile)
        self.assertIn("17", text)
        self.assertIn("ohne Aktenzeichen", text)

    def test_quellfelder_bei_html_rueckfallebene(self) -> None:
        lauf_id = self.ablage.lauf_beginnen()
        self.ablage.lauf_beenden(lauf_id, status="fertig", roh_felder=json.dumps(
            {"schluessel": {}, "belegt": {"aktenzeichen": 5}, "gesichtet": 5}))
        self.assertIn("HTML-Rückfallebene", diagnose._quellfelder(self.ablage))

    def test_abschnitte_stehen_im_bericht(self) -> None:
        text = diagnose.erzeuge(self.k, self.ablage)
        for abschnitt in ("Verteilung je Bundesland", "Feldabdeckung",
                          "Streuung der Rechenwerte", "Was die Quelle liefert"):
            with self.subTest(abschnitt=abschnitt):
                self.assertIn(f"## {abschnitt}", text)


class TestStreuung(unittest.TestCase):
    """Streuen die gerechneten Werte, oder steht ueberall dasselbe?

    Anlass: im ersten Betriebsbericht stand fuer alle 791 Objekte dasselbe
    Hoechstgebot. Der Bericht sagte nicht, dass das auffaellig ist.
    """

    def setUp(self) -> None:
        import regeln
        from regeln import Herkunft, Objekt
        self.k = lade()
        self.verzeichnis = tempfile.TemporaryDirectory()
        self.ablage = db.Ablage(Path(self.verzeichnis.name) / "t.sqlite3")
        self.regelstand_id, _ = self.ablage.regelstand_sichern(self.k.regelstand())
        self._regeln, self._Objekt, self._Herkunft = regeln, Objekt, Herkunft

    def tearDown(self) -> None:
        self.ablage.schliessen()
        self.verzeichnis.cleanup()

    def _anlegen(self, nummer: int, **zusatz) -> None:
        felder = {"aktenzeichen": f"{nummer} K 1/25", "land": "sachsen-anhalt",
                  "verkehrswert": zusatz.get("verkehrswert")}
        objekt_id, _ = self.ablage.objekt_sichern(felder, {"verkehrswert": "trefferliste"})
        objekt = self._Objekt(aktenzeichen=felder["aktenzeichen"], land="sachsen-anhalt",
                              **zusatz)
        if zusatz.get("ist_miete_jahr"):
            objekt.quellen = {"ist_miete": self._Herkunft.GUTACHTEN}
        self.ablage.bewertung_sichern(
            objekt_id, self._regeln.bewerte(objekt, self.k), self.regelstand_id)

    def test_hungernde_bewertung_wird_benannt(self) -> None:
        """Nur Verkehrswert - alles Abgeleitete faellt zusammen."""
        for nummer, vw in enumerate((20000.0, 36000.0, 43000.0)):
            self._anlegen(nummer, verkehrswert=vw)
        text = diagnose._streuung(self.ablage)
        self.assertIn("nirgends gerechnet", text)
        self.assertIn("Rendite", text)
        self.assertIn("Geschätzt wird nichts", text)

    def test_konstante_groesse_wird_benannt(self) -> None:
        for nummer, vw in enumerate((20000.0, 36000.0, 43000.0)):
            self._anlegen(nummer, verkehrswert=vw)
        zeile = next(z for z in diagnose._streuung(self.ablage).splitlines()
                     if z.startswith("| Sanierungspuffer "))
        self.assertIn("überall derselbe Wert", zeile)

    def test_streuende_groesse_wird_nicht_bemaengelt(self) -> None:
        for nummer, vw in enumerate((20000.0, 36000.0, 43000.0)):
            self._anlegen(nummer, verkehrswert=vw)
        zeile = next(z for z in diagnose._streuung(self.ablage).splitlines()
                     if z.startswith("| Gesamtinvestition "))
        self.assertNotIn("←", zeile)

    def test_mit_vollstaendigen_daten_streut_alles(self) -> None:
        for nummer, (vw, flaeche, miete, hausgeld) in enumerate((
            (20000.0, 48.0, 3100.0, 95.0),
            (43000.0, 72.5, 4900.0, 140.0),
            (35600.0, 61.0, 4200.0, 180.0),
        )):
            self._anlegen(nummer, verkehrswert=vw, flaeche=flaeche,
                          ist_miete_jahr=miete, hausgeld_monat=hausgeld,
                          objektart="Eigentumswohnung", einwohner=226186)
        text = diagnose._streuung(self.ablage)
        self.assertNotIn("nirgends gerechnet", text)
        for groesse in ("Rendite", "Bodenmiete", "Jahreskaltmiete", "b gerechnet"):
            zeile = next(z for z in text.splitlines() if z.startswith(f"| {groesse} "))
            with self.subTest(groesse=groesse):
                self.assertNotIn("←", zeile, f"{groesse} sollte streuen")

    def test_ohne_bewertungen(self) -> None:
        self.assertIn("Keine Bewertungen", diagnose._streuung(self.ablage))


class TestVorlageErneuern(unittest.TestCase):
    """Die Vorlage wird nie ueberschrieben - ausser der Nutzer will es."""

    def setUp(self) -> None:
        self.verzeichnis = tempfile.TemporaryDirectory()
        self.ordner = Path(self.verzeichnis.name)

    def tearDown(self) -> None:
        self.verzeichnis.cleanup()

    def test_einspielen_sichert_die_alte_fassung(self) -> None:
        alt = self.ordner / "gemeinden.csv"
        alt.write_text("ort;einwohner\nAltbestand;1\n", encoding="utf-8")

        ziel, sicherung = konfig.vorlage_erneuern(self.ordner, "gemeinden.csv")
        self.assertEqual(ziel, alt)
        self.assertTrue(sicherung.exists(), "Die bisherige Fassung fehlt.")
        self.assertIn("Altbestand", sicherung.read_text(encoding="utf-8"))
        self.assertIn("Destatis", ziel.read_text(encoding="utf-8"))

    def test_ohne_vorhandene_datei_geht_es_auch(self) -> None:
        ziel, _ = konfig.vorlage_erneuern(self.ordner, "gemeinden.csv")
        self.assertTrue(ziel.exists())

    def test_unbekannte_vorlage_wird_abgewiesen(self) -> None:
        with self.assertRaises(konfig.KonfigFehler):
            konfig.vorlage_erneuern(self.ordner, "gibtsnicht.csv")

    def test_zweimal_einspielen_ueberschreibt_die_sicherung_nicht(self) -> None:
        (self.ordner / "gemeinden.csv").write_text("erste\n", encoding="utf-8")
        _, erste = konfig.vorlage_erneuern(self.ordner, "gemeinden.csv")
        _, zweite = konfig.vorlage_erneuern(self.ordner, "gemeinden.csv")
        self.assertNotEqual(erste, zweite)
        self.assertIn("erste", erste.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()


class TestVerdeckungAmAusgang(unittest.TestCase):
    """Der Bericht verspricht: "Anderes, das wie ein Schluessel aussieht,
    ist verdeckt." Diese Zusage hielt nicht - der Regelstandsvergleich gab
    beide Fassungen eines Schluessels aus config.toml im Klartext aus, die
    Selbstpruefungstabelle ebenso. Der Filter sitzt jetzt am Ausgang, nicht
    bei den einzelnen Abschnitten."""

    def setUp(self) -> None:
        self.ordner = tempfile.TemporaryDirectory()
        self.addCleanup(self.ordner.cleanup)
        konfig.vorlagen_anlegen(Path(self.ordner.name))
        self.pfad = Path(self.ordner.name) / "config.toml"
        self.k = konfig.lade(self.pfad)
        self.ablage = db.Ablage(Path(self.ordner.name) / "z.sqlite3")
        self.addCleanup(self.ablage.schliessen)

    def test_schluessel_im_regelstandsvergleich(self) -> None:
        """Genau der Weg, der leckte: ein Schluessel steht in config.toml
        und wird geaendert, der Vergleich zeigt beide Fassungen."""
        self.pfad.write_text(
            self.pfad.read_text(encoding="utf-8")
            + '\n[llm_geheim]\napi_key = "sk-ant-api03-KANARIE-AAAABBBBCCCC"\n',
            encoding="utf-8")
        self.ablage.regelstand_sichern(konfig.lade(self.pfad).regelstand())
        self.pfad.write_text(
            self.pfad.read_text(encoding="utf-8").replace("AAAABBBBCCCC", "EEEEFFFF1111"),
            encoding="utf-8")
        self.ablage.regelstand_sichern(konfig.lade(self.pfad).regelstand())

        bericht = diagnose.erzeuge(self.k, self.ablage, voll=True)
        self.assertNotIn("KANARIE", bericht)
        self.assertNotIn("AAAABBBBCCCC", bericht)
        self.assertNotIn("EEEEFFFF1111", bericht)
        self.assertIn("«verdeckt»", bericht)

    def test_auszeichnung_aus_einem_portaltext(self) -> None:
        """Der Bericht ist Markdown, und viele Betrachter lassen rohes HTML
        durch. Ein Portaltext darf dort nichts ausfuehren."""
        lauf_id = self.ablage.lauf_beginnen()
        self.ablage.lauf_beenden(
            lauf_id, status="fehler",
            meldung='<img src=x onerror=alert(1)> <script>alert(2)</script>')
        bericht = diagnose.erzeuge(self.k, self.ablage)
        self.assertNotIn("<img", bericht)
        self.assertNotIn("<script", bericht)
        self.assertIn("&lt;img", bericht)

    def test_die_verdeckung_greift_auch_in_der_selbstpruefung(self) -> None:
        bericht = diagnose.verdecke(
            "| OK | Etwas | token=sk-ant-api03-GEHEIMESMATERIAL1234 |")
        self.assertNotIn("GEHEIMESMATERIAL", bericht)

    def test_harmlose_zahlen_bleiben_stehen(self) -> None:
        """Der Filter darf den Bericht nicht unbrauchbar machen."""
        bericht = diagnose.erzeuge(self.k, self.ablage, voll=True)
        self.assertIn("Diagnosebericht", bericht)
        self.assertIn("Selbstprüfung", bericht)
        # Die Pruefsumme der Konfiguration ist kein Geheimnis und muss
        # lesbar bleiben - ohne sie ist kein Bericht zuzuordnen.
        self.assertIn(self.k.datei_hash[:16], bericht)


class TestAufbewahrungImBericht(unittest.TestCase):
    """Eine abgeschaltete Aufbewahrung muss im Bericht stehen, nicht schweigen."""

    def setUp(self) -> None:
        self.ordner = tempfile.TemporaryDirectory()
        self.ablage = db.Ablage(Path(self.ordner.name) / "t.sqlite3")

    def tearDown(self) -> None:
        self.ablage.schliessen()
        self.ordner.cleanup()

    def _bericht(self, tage: int) -> str:
        k = konfig.lade("config.toml")
        k.daten["ablage"]["bewertungen_tage"] = tage
        bericht = diagnose.Bericht()
        diagnose._pruefe_ablage(bericht, k, self.ablage)
        return "\n".join(
            f"{b.name}|{b.stand}|{b.text}|{b.rat}" for b in bericht.befunde)

    def test_abgeschaltet_wird_als_warnung_genannt(self) -> None:
        text = self._bericht(0)
        self.assertIn("Aufbewahrung der Bewertungen|warnung|abgeschaltet", text)
        self.assertIn("292.000", text)

    def test_eingeschaltet_nennt_die_frist(self) -> None:
        self.assertIn("Aufbewahrung der Bewertungen|gut|30 Tage", self._bericht(30))
