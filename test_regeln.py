"""Testfaelle, die gruen bleiben muessen.

Die erwarteten Werte stammen aus dem Projektauftrag, Paragraph 5. Sie sind von Hand
nachgerechnet und belegt und werden NICHT geaendert. Weicht der Code ab,
ist der Code falsch.

Nur Standardbibliothek - die Anwendung soll in fuenf Jahren noch starten.
    python3 -m unittest -v
"""

from __future__ import annotations

import unittest

import konfig
import parse
import regeln
from regeln import Ergebnis, Herkunft, Objekt, Status


def lade() -> konfig.Konfig:
    return konfig.lade("config.toml")


class TestGrundgroessen(unittest.TestCase):
    def setUp(self) -> None:
        self.k = lade()

    def test_kassengrenze(self) -> None:
        """40.000 EUR Eigenkapital - 9.000 EUR Mindestreserve = 31.000 EUR."""
        self.assertEqual(self.k.kassengrenze, 31000.0)

    def test_nebenkosten_thueringen(self) -> None:
        """TH/ST: 7,0 % ueber 20.000, 7,5 % von 10-20.000, 7,9 % darunter."""
        self.assertEqual(self.k.nebenkostensatz("thueringen", 25000)[0], 0.070)
        self.assertEqual(self.k.nebenkostensatz("thueringen", 15000)[0], 0.075)
        self.assertEqual(self.k.nebenkostensatz("thueringen", 6500)[0], 0.079)

    def test_nebenkosten_sachsen_plus_halber_punkt(self) -> None:
        """Sachsen jeweils +0,5 PP (Grunderwerbsteuer 5,5 %)."""
        self.assertEqual(self.k.nebenkostensatz("sachsen", 25000)[0], 0.075)
        self.assertEqual(self.k.nebenkostensatz("sachsen", 15000)[0], 0.080)
        self.assertEqual(self.k.nebenkostensatz("sachsen", 8500)[0], 0.084)

    def test_nebenkosten_bb_mv_sind_nicht_belegt(self) -> None:
        """Brandenburg und MV sind fortgeschrieben, nicht belegt - das muss sichtbar sein."""
        self.assertFalse(self.k.nebenkostensatz("brandenburg", 25000)[1])
        self.assertFalse(self.k.nebenkostensatz("mecklenburg-vorpommern", 25000)[1])
        self.assertTrue(self.k.nebenkostensatz("sachsen", 25000)[1])

    def test_hausgeldvorrecht_nur_bei_wohnungseigentum(self) -> None:
        """Paragraph 10 I Nr. 2 ZVG: 5 % des Verkehrswerts, nur bei Wohnungseigentum."""
        self.assertEqual(regeln.hausgeldvorrecht(self.k, 25000, True), 1250.0)
        self.assertEqual(regeln.hausgeldvorrecht(self.k, 13000, False), 0.0)


class TestSanierungspuffer(unittest.TestCase):
    def setUp(self) -> None:
        self.k = lade()

    def test_pauschale(self) -> None:
        self.assertEqual(regeln.sanierungspuffer(self.k)[0], 3000.0)

    def test_belegter_stau(self) -> None:
        self.assertEqual(regeln.sanierungspuffer(self.k, stau_belegt=True)[0], 6000.0)

    def test_denkmal(self) -> None:
        """Chemnitz: 3.000 x 1,25 Denkmal = 3.750 EUR."""
        self.assertEqual(regeln.sanierungspuffer(self.k, denkmal=True)[0], 3750.0)

    def test_ohne_innenbesichtigung_und_denkmal_multiplizieren_sich(self) -> None:
        """3.000 x 1,25 x 2,0 = 7.500 EUR."""
        puffer, _ = regeln.sanierungspuffer(self.k, denkmal=True, innenbesichtigung=False)
        self.assertEqual(puffer, 7500.0)

    def test_bog_ersetzt_die_pauschale(self) -> None:
        """B.10: Wo der Gutachter boG ausweist, ist DAS der Puffer."""
        puffer, quelle = regeln.sanierungspuffer(
            self.k, bog_instandsetzung=22000.0, denkmal=True, innenbesichtigung=False
        )
        self.assertEqual(puffer, 22000.0)
        self.assertIn("B.10", quelle)

    def test_fehlende_angaben_ziehen_den_puffer_nicht_hoch(self) -> None:
        """Grundsatz 2: unbekannt ist nicht 'nein'. None darf nichts ausloesen."""
        self.assertEqual(
            regeln.sanierungspuffer(self.k, denkmal=None, innenbesichtigung=None)[0], 3000.0
        )


class TestVerkehrswertObergrenzen(unittest.TestCase):
    """Paragraph 5, Fall 'VW-Obergrenzen': B.9b = (31.000 - San) / 0,5875."""

    def setUp(self) -> None:
        self.k = lade()

    def test_obergrenzen(self) -> None:
        for sanierung, erwartet in ((3000, 47660), (6000, 42553), (7500, 40000), (22000, 15319)):
            with self.subTest(sanierung=sanierung):
                self.assertEqual(round(regeln.vw_obergrenze(self.k, sanierung)), erwartet)


class TestAltenburg(unittest.TestCase):
    """VW 25.000, 55,70 m2, San 6.000, b 0,27, Miete 5,00, TH, WEG
    -> Hoechstgebot 22.190 EUR, bindend Kasse, Bodenmiete 2,97."""

    def setUp(self) -> None:
        self.k = lade()
        self.vw, self.flaeche, self.san, self.b = 25000.0, 55.70, 6000.0, 0.27
        self.miete_jahr = 5.00 * self.flaeche * 12   # 3.342 EUR/a

    def test_hoechstgebot_22190(self) -> None:
        """Auf den Gebotsschritt von 10 EUR abgerundet."""
        roh = regeln.hoechstgebot_kasse(
            self.k, land="thueringen", verkehrswert=self.vw,
            puffer=self.san, wohnungseigentum=True,
        )
        self.assertEqual(regeln.abrunden(roh, self.k("kasse.gebotsschritt")), 22190.0)

    def test_hoechstgebot_roh_22196(self) -> None:
        """Ungestuft, auf volle Euro - die Zahl vor der Gebotsstufung."""
        roh = regeln.hoechstgebot_kasse(
            self.k, land="thueringen", verkehrswert=self.vw,
            puffer=self.san, wohnungseigentum=True,
        )
        self.assertEqual(regeln.abrunden(roh, 0), 22196.0)

    def test_bindend_ist_die_kasse(self) -> None:
        kasse = regeln.hoechstgebot_kasse(
            self.k, land="thueringen", verkehrswert=self.vw,
            puffer=self.san, wohnungseigentum=True,
        )
        rendite_grenze = regeln.hoechstgebot_rendite(
            self.k, land="thueringen", verkehrswert=self.vw, puffer=self.san,
            wohnungseigentum=True, jahreskaltmiete=self.miete_jahr, b=self.b,
        )
        self.assertLess(kasse, rendite_grenze)

    def test_bodenmiete_2_97(self) -> None:
        wert = regeln.bodenmiete(
            self.k, verkehrswert=self.vw, flaeche=self.flaeche, sanierung=self.san, b=self.b
        )
        self.assertEqual(round(wert, 2), 2.97)


class TestChemnitz(unittest.TestCase):
    """VW 44.000, 44,25 m2, San 3.750, b 0,24, SN
    -> Bodenmiete 5,13 > Ist-Miete 4,79 -> nicht bietbar."""

    def setUp(self) -> None:
        self.k = lade()

    def test_bodenmiete_5_13(self) -> None:
        wert = regeln.bodenmiete(
            self.k, verkehrswert=44000.0, flaeche=44.25, sanierung=3750.0, b=0.24
        )
        self.assertEqual(round(wert, 2), 5.13)

    def test_ist_miete_4_79_und_damit_nicht_bietbar(self) -> None:
        """2.544 EUR/a auf 44,25 m2 sind 4,79 EUR/m2 - unter der Bodenmiete."""
        ist_miete_qm = 2544.0 / 12 / 44.25
        self.assertEqual(round(ist_miete_qm, 2), 4.79)
        boden = regeln.bodenmiete(
            self.k, verkehrswert=44000.0, flaeche=44.25, sanierung=3750.0, b=0.24
        )
        self.assertGreater(boden, ist_miete_qm)

    def test_b9a_reisst_in_der_kaskade(self) -> None:
        objekt = Objekt(
            aktenzeichen="24 K 291/24", land="sachsen", ort="Chemnitz",
            verkehrswert=44000.0, flaeche=44.25, wohnungseigentum=True, denkmal=True,
            ist_miete_jahr=2544.0, quellen={"ist_miete_jahr": Herkunft.GUTACHTEN},
        )
        bewertung = regeln.bewerte(objekt, self.k, marktuntergrenze=4.79, marktuntergrenze_belegt=True)
        b9a = [f for f in bewertung.kaskade if f.regel == "B9" and "B.9a" in f.begruendung][0]
        self.assertIs(b9a.ergebnis, Ergebnis.VERLETZT)
        self.assertIs(bewertung.status, Status.ABGELEHNT)


class TestPlauen(unittest.TestCase):
    """VW 17.000, 69,32 m2, boG 22.000, SN, WEG
    -> GIK bei 8.500 EUR = 32.064 EUR, Luecke 1.064 EUR, max. Gebot 7.518 EUR."""

    def setUp(self) -> None:
        self.k = lade()
        self.vw, self.bog = 17000.0, 22000.0
        self.boden = self.vw * 0.5   # 8.500 EUR, Paragraph 85a ZVG

    def test_gik_am_boden_32064(self) -> None:
        gik, satz, _ = regeln.gesamtinvestition(
            self.k, gebot=self.boden, land="sachsen", verkehrswert=self.vw,
            puffer=self.bog, wohnungseigentum=True,
        )
        self.assertEqual(satz, 0.084)          # Sachsen, unter 10.000 EUR
        self.assertEqual(round(gik), 32064)

    def test_luecke_1064(self) -> None:
        gik, _, _ = regeln.gesamtinvestition(
            self.k, gebot=self.boden, land="sachsen", verkehrswert=self.vw,
            puffer=self.bog, wohnungseigentum=True,
        )
        self.assertEqual(round(gik - self.k.kassengrenze), 1064)

    def test_hoechstgebot_roh_7518(self) -> None:
        roh = regeln.hoechstgebot_kasse(
            self.k, land="sachsen", verkehrswert=self.vw, puffer=self.bog, wohnungseigentum=True
        )
        self.assertEqual(regeln.abrunden(roh, 0), 7518.0)

    def test_hoechstgebot_unter_dem_gesetzlichen_boden(self) -> None:
        """Im ersten Termin gibt es kein zulaessiges Gebot."""
        roh = regeln.hoechstgebot_kasse(
            self.k, land="sachsen", verkehrswert=self.vw, puffer=self.bog, wohnungseigentum=True
        )
        self.assertLess(roh, self.boden)

    def test_b2_reisst(self) -> None:
        objekt = Objekt(
            aktenzeichen="3 K 25/24", land="sachsen", ort="Plauen",
            verkehrswert=self.vw, flaeche=69.32, wohnungseigentum=True,
            bog_instandsetzung=self.bog, denkmal=False, innenbesichtigung=True,
        )
        bewertung = regeln.bewerte(objekt, self.k)
        b2 = [f for f in bewertung.kaskade if f.regel == "B2"][0]
        self.assertIs(b2.ergebnis, Ergebnis.VERLETZT)
        self.assertIs(bewertung.status, Status.ABGELEHNT)


class TestGoerlitz(unittest.TestCase):
    """VW 52.000, 66,03 m2, San 6.000 -> B.9a haelt (4,42 < 4,93), B.9b reisst.
    Der Fall, der B.9 zweigeteilt hat."""

    def setUp(self) -> None:
        self.k = lade()

    def test_b9a_haelt_4_42(self) -> None:
        wert = regeln.bodenmiete(
            self.k, verkehrswert=52000.0, flaeche=66.03, sanierung=6000.0, b=0.27
        )
        self.assertEqual(round(wert, 2), 4.42)
        self.assertLess(wert, 4.93)

    def test_b9b_reisst(self) -> None:
        self.assertEqual(round(regeln.vw_obergrenze(self.k, 6000.0)), 42553)
        self.assertGreater(52000.0, regeln.vw_obergrenze(self.k, 6000.0))


class TestGreiz(unittest.TestCase):
    """VW 13.000, kein Wohnungseigentum -> Hausgeldvorrecht 0 EUR,
    Rest fuer Sanierung bei 6.500 EUR Gebot = 23.986 EUR."""

    def setUp(self) -> None:
        self.k = lade()

    def test_kein_hausgeldvorrecht(self) -> None:
        self.assertEqual(regeln.hausgeldvorrecht(self.k, 13000.0, False), 0.0)

    def test_rest_fuer_sanierung_23986(self) -> None:
        gebot = 6500.0
        satz, _ = self.k.nebenkostensatz("thueringen", gebot)
        self.assertEqual(satz, 0.079)
        rest = self.k.kassengrenze - gebot * (1 + satz) - regeln.hausgeldvorrecht(self.k, 13000.0, False)
        self.assertEqual(int(rest), 23986)

    def test_objektart_wohnhaus_ist_kein_wohnungseigentum(self) -> None:
        objekt = Objekt(aktenzeichen="K 34/25", land="thueringen",
                        objektart="Einfamilienhaus / Reihenmittelhaus")
        self.assertIs(objekt.ist_wohnungseigentum, False)


class TestOschersleben(unittest.TestCase):
    """Text 'nicht in sich abgeschlossen' -> B.8 abgelehnt."""

    def setUp(self) -> None:
        self.k = lade()

    def test_muster_greift(self) -> None:
        self.assertTrue(regeln.text_nicht_abgeschlossen(
            self.k, "Die Wohnung ist nicht in sich abgeschlossen."))

    def test_b8_lehnt_ab(self) -> None:
        objekt = Objekt(
            aktenzeichen="5 K 7/25", land="sachsen-anhalt", ort="Oschersleben",
            verkehrswert=20000.0, flaeche=50.0, wohnungseigentum=True,
            zustandstext="Die Einheit ist nicht in sich abgeschlossen.",
        )
        bewertung = regeln.bewerte(objekt, self.k)
        b8 = [f for f in bewertung.kaskade if f.regel == "B8"][0]
        self.assertIs(b8.ergebnis, Ergebnis.VERLETZT)
        self.assertIs(bewertung.status, Status.ABGELEHNT)

    def test_unauffaelliger_text_reisst_b8_nicht(self) -> None:
        self.assertFalse(regeln.text_nicht_abgeschlossen(
            self.k, "Die Wohnung ist in sich abgeschlossen."))


class TestGrundsatzEins(unittest.TestCase):
    """Fehlende Angaben fuehren NIE zur Ablehnung.
    Wer Luecken als Nein liest, filtert den Kanal statt den Markt."""

    def setUp(self) -> None:
        self.k = lade()

    def test_leeres_objekt_ist_unvollstaendig_nicht_abgelehnt(self) -> None:
        bewertung = regeln.bewerte(Objekt(aktenzeichen="X 1/25", land="sachsen"), self.k)
        self.assertIs(bewertung.status, Status.UNVOLLSTAENDIG)

    def test_fehlender_verkehrswert_ist_offen(self) -> None:
        bewertung = regeln.bewerte(Objekt(aktenzeichen="X 2/25", land="sachsen"), self.k)
        b2 = [f for f in bewertung.kaskade if f.regel == "B2"][0]
        self.assertIs(b2.ergebnis, Ergebnis.OFFEN)

    def test_fehlende_einwohnerzahl_lehnt_nicht_ab(self) -> None:
        bewertung = regeln.bewerte(
            Objekt(aktenzeichen="X 3/25", land="sachsen", ort="Kleinstadt"), self.k)
        b6 = [f for f in bewertung.kaskade if f.regel == "B6"][0]
        self.assertIs(b6.ergebnis, Ergebnis.OFFEN)
        self.assertFalse(b6.lehnt_ab)

    def test_bodenmiete_ohne_referenzwert_wird_nicht_geschaetzt(self) -> None:
        """B.9a bleibt offen, statt eine Marktuntergrenze zu erfinden."""
        bewertung = regeln.bewerte(
            Objekt(aktenzeichen="X 4/25", land="sachsen", verkehrswert=30000.0, flaeche=50.0),
            self.k, marktuntergrenze=None)
        b9a = [f for f in bewertung.kaskade if f.regel == "B9" and "B.9a" in f.begruendung][0]
        self.assertIs(b9a.ergebnis, Ergebnis.OFFEN)
        self.assertIn("NICHT geschaetzt", b9a.begruendung)


class TestB1IstWarnflagge(unittest.TestCase):
    """B.1 ist eine offene Entscheidung des Nutzers.
    Bis er entschieden hat: Warnflagge, kein Ausschluss."""

    def setUp(self) -> None:
        self.k = lade()

    def test_modus_ist_warnung(self) -> None:
        self.assertEqual(self.k.regel("b1")["modus"], "warnung")

    def test_verletztes_b1_lehnt_nicht_ab(self) -> None:
        objekt = Objekt(
            aktenzeichen="X 5/25", land="sachsen", verkehrswert=30000.0, flaeche=50.0,
            wohnungseigentum=True, ist_miete_jahr=3000.0, hausgeld_monat=250.0,
            quellen={"ist_miete_jahr": Herkunft.GUTACHTEN},
        )
        bewertung = regeln.bewerte(objekt, self.k)
        b1 = [f for f in bewertung.kaskade if f.regel == "B1"][0]
        self.assertIs(b1.ergebnis, Ergebnis.WARNUNG)   # nicht VERLETZT
        self.assertFalse(b1.lehnt_ab)

    def test_gerechnete_quote_steht_daneben(self) -> None:
        angesetzt, gerechnet, _weg = regeln.bewirtschaftungsquote(
            self.k, hausgeld_monat=250.0, jahreskaltmiete=3000.0)
        self.assertIsNotNone(gerechnet)
        erwartet = (250.0 * 12 * 0.35 + 300.0 + 0.02 * 3000.0) / 3000.0
        self.assertAlmostEqual(gerechnet, erwartet, places=10)
        self.assertAlmostEqual(angesetzt, erwartet, places=10)

    def test_unplausible_quote_wird_nicht_gerechnet(self) -> None:
        """Hausgeld 400 EUR gegen Jahresmiete 2.000 EUR ergibt 1,01. Damit
        wird (1 - b) negativ, die Rendite negativ und die Bodenmiete
        unberechenbar. Die Pauschale bleibt Rechengrundlage."""
        angesetzt, gerechnet, weg = regeln.bewirtschaftungsquote(
            self.k, hausgeld_monat=400.0, jahreskaltmiete=2000.0)
        self.assertGreater(gerechnet, 1.0)
        self.assertAlmostEqual(angesetzt, float(self.k("bewirtschaftung.pauschale")))
        self.assertIn("ausserhalb", weg)

    def test_die_verworfene_quote_steht_trotzdem_da(self) -> None:
        """Sie ist eine belegte Tatsache ueber das Objekt - das Hausgeld
        uebersteigt die Kaltmiete. Nur Rechengrundlage ist sie nicht."""
        objekt = Objekt(aktenzeichen="Q 1/26", land="sachsen", verkehrswert=30000.0,
                        flaeche=50.0, wohnungseigentum=True, ist_miete_jahr=2000.0,
                        hausgeld_monat=400.0,
                        quellen={"ist_miete_jahr": Herkunft.GUTACHTEN,
                                 "hausgeld": Herkunft.GUTACHTEN})
        bewertung = regeln.bewerte(objekt, self.k)
        self.assertGreater(bewertung.b_gerechnet, 1.0)
        self.assertAlmostEqual(bewertung.b, float(self.k("bewirtschaftung.pauschale")))
        self.assertTrue(any("ausserhalb" in w for w in bewertung.warnungen))
        # Und die Folgerechnungen bleiben brauchbar.
        self.assertGreater(bewertung.rendite, 0.0)


class TestMieteHerleitung(unittest.TestCase):
    """Chemnitz ist die Falle: dort steht die Jahresmiete direkt, kein
    Vervielfaeltiger. Wer beides verwechselt, rechnet um den Faktor drei falsch."""

    def setUp(self) -> None:
        self.k = lade()

    def test_klartext_schlaegt_vervielfaeltiger(self) -> None:
        objekt = Objekt(aktenzeichen="24 K 291/24", land="sachsen",
                        verkehrswert=44000.0, ist_miete_jahr=2544.0, vervielfaeltiger=4.54)
        miete, weg = regeln.jahreskaltmiete(self.k, objekt)
        self.assertEqual(miete, 2544.0)
        self.assertIn("Klartext", weg)

    def test_vervielfaeltiger_wenn_kein_klartext(self) -> None:
        objekt = Objekt(aktenzeichen="3 K 25/24", land="sachsen",
                        verkehrswert=17000.0, vervielfaeltiger=4.54)
        miete, weg = regeln.jahreskaltmiete(self.k, objekt)
        self.assertAlmostEqual(miete, 17000.0 / 4.54, places=6)
        self.assertIn("Vervielfaeltiger", weg)

    def test_ohne_beides_bleibt_none(self) -> None:
        objekt = Objekt(aktenzeichen="K 2/25", land="thueringen", verkehrswert=25000.0)
        self.assertIsNone(regeln.jahreskaltmiete(self.k, objekt)[0])

    def test_leerstand_halbiert_den_ansatz(self) -> None:
        """B.7: Leerstand -> Mietansatz halbieren."""
        objekt = Objekt(aktenzeichen="X 6/25", land="sachsen",
                        ist_miete_jahr=4000.0, leerstand=True)
        self.assertEqual(regeln.jahreskaltmiete(self.k, objekt)[0], 2000.0)


class TestHerkunft(unittest.TestCase):
    """Grundsatz 4: Jede belegte Zahl schlaegt jede geschaetzte."""

    def test_gutachten_schlaegt_trefferliste(self) -> None:
        a = regeln.Wert(17000.0, Herkunft.TREFFERLISTE)
        b = regeln.Wert(17500.0, Herkunft.GUTACHTEN)
        self.assertIs(regeln.besser(a, b), b)

    def test_belegt_schlaegt_geschaetzt(self) -> None:
        a = regeln.Wert(3000.0, Herkunft.GESCHAETZT)
        b = regeln.Wert(2544.0, Herkunft.EXPOSE)
        self.assertIs(regeln.besser(a, b), b)

    def test_ein_wert_schlaegt_kein_wert(self) -> None:
        leer = regeln.Wert(None, Herkunft.GUTACHTEN)
        voll = regeln.Wert(1.0, Herkunft.GESCHAETZT)
        self.assertIs(regeln.besser(leer, voll), voll)

    def test_vorlage_gilt_als_ungeprueft(self) -> None:
        self.assertFalse(Herkunft.VORLAGE.ist_belegt)
        self.assertFalse(Herkunft.GESCHAETZT.ist_belegt)
        self.assertTrue(Herkunft.GUTACHTEN.ist_belegt)


class TestPreisTrennung(unittest.TestCase):
    """Falle 2: Aktenzeichen und Preis kleben im Linktext zusammen.

    Das Aktenzeichen endet auf eine Jahreszahl, und der Rest muss ein
    VOLLSTAENDIG gueltiger Preis sein - nur eine Trennstelle erfuellt beides.
    """

    def test_belegte_faelle_aus_dem_auftrag(self) -> None:
        faelle = [
            ("0003 K 0025-202417.000 €", "0003 K 0025-2024", 17000.0),
            ("0010 K 0019-20221.300.000 €", "0010 K 0019-2022", 1300000.0),
        ]
        for text, az, preis in faelle:
            with self.subTest(text=text):
                self.assertEqual(parse.zerlege_preis(text), (az, preis))

    def test_zweistellige_jahreszahl(self) -> None:
        """Die Exposes fuehren 'K 34/25' und '24 K 291/24'."""
        for text, az, preis in (
            ("24 K 291/2444.000 €", "24 K 291/24", 44000.0),
            ("K 34/2513.000 €", "K 34/25", 13000.0),
            ("K 2/2525.000 €", "K 2/25", 25000.0),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse.zerlege_preis(text), (az, preis))

    def test_getrennt_geschriebener_preis(self) -> None:
        self.assertEqual(
            parse.zerlege_preis("0003 K 0025-2024 17.000 €"), ("0003 K 0025-2024", 17000.0)
        )

    def test_ohne_waehrungszeichen_kein_preis(self) -> None:
        """Ohne EUR-Zeichen gibt es nichts abzutrennen - und nichts zu raten."""
        self.assertEqual(parse.zerlege_preis("0003 K 0025-2024"), ("0003 K 0025-2024", None))

    def test_mehrdeutigkeit_wird_durch_das_jahr_aufgeloest(self) -> None:
        """Bei '5 K 12/201950.000 €' ist die vierstellige Lesart die richtige,
        bei '5 K 12/2019.000 €' die zweistellige - weil nur dann der Rest
        ein vollstaendig gueltiger Preis ist."""
        self.assertEqual(parse.zerlege_preis("5 K 12/201950.000 €"), ("5 K 12/2019", 50000.0))
        self.assertEqual(parse.zerlege_preis("5 K 12/2019.000 €"), ("5 K 12/20", 19000.0))


class TestRenditeUndAmpel(unittest.TestCase):
    def setUp(self) -> None:
        self.k = lade()

    def test_renditeklassen(self) -> None:
        self.assertEqual(regeln.renditeklasse(self.k, 0.075), "pruefen")
        self.assertEqual(regeln.renditeklasse(self.k, 0.060), "beobachten")
        self.assertEqual(regeln.renditeklasse(self.k, 0.050), "ablehnen")

    def test_ohne_miete_keine_klasse(self) -> None:
        """Keine Miete, keine Rendite, keine Einordnung. Nicht geschaetzt."""
        self.assertIsNone(regeln.renditeklasse(self.k, None))
        self.assertIsNone(regeln.rendite(self.k, jahreskaltmiete=None, gik=30000.0, b=0.24))


class TestHoechstgebotStempel(unittest.TestCase):
    """Der Hoechstgebot-Stempel bleibt gestrichelt, solange Hausgeld und
    Ist-Miete nicht belegt sind. Das Dossierfeld bleibt dann leer."""

    def setUp(self) -> None:
        self.k = lade()

    def test_ohne_hausgeld_traegt_die_zahl_nicht(self) -> None:
        objekt = Objekt(aktenzeichen="X 7/25", land="sachsen", verkehrswert=30000.0,
                        flaeche=50.0, wohnungseigentum=True, ist_miete_jahr=3000.0,
                        quellen={"ist_miete_jahr": Herkunft.GUTACHTEN})
        self.assertTrue(regeln.bewerte(objekt, self.k).hoechstgebot_traegt_nicht)

    def test_mit_beidem_traegt_sie(self) -> None:
        objekt = Objekt(aktenzeichen="X 8/25", land="sachsen", verkehrswert=30000.0,
                        flaeche=50.0, wohnungseigentum=True, ist_miete_jahr=3000.0,
                        hausgeld_monat=100.0,
                        quellen={"ist_miete_jahr": Herkunft.GUTACHTEN,
                                 "hausgeld": Herkunft.GUTACHTEN})
        self.assertFalse(regeln.bewerte(objekt, self.k).hoechstgebot_traegt_nicht)

    def test_hausgeld_ohne_herkunft_traegt_nicht(self) -> None:
        """Beide Felder werden gleich streng geprueft. Vorher stand beim
        Hausgeld nur die Anwesenheit - eine Zahl ohne festgehaltene Herkunft
        machte den Stempel tragfaehig und fuellte das Feld, das Paragraph 10
        ausdruecklich leer laesst."""
        objekt = Objekt(aktenzeichen="X 9/25", land="sachsen", verkehrswert=30000.0,
                        flaeche=50.0, wohnungseigentum=True, ist_miete_jahr=3000.0,
                        hausgeld_monat=100.0,
                        quellen={"ist_miete_jahr": Herkunft.GUTACHTEN})
        self.assertTrue(regeln.bewerte(objekt, self.k).hoechstgebot_traegt_nicht)

    def test_geschaetztes_hausgeld_traegt_nicht(self) -> None:
        objekt = Objekt(aktenzeichen="X 10/25", land="sachsen", verkehrswert=30000.0,
                        flaeche=50.0, wohnungseigentum=True, ist_miete_jahr=3000.0,
                        hausgeld_monat=100.0,
                        quellen={"ist_miete_jahr": Herkunft.GUTACHTEN,
                                 "hausgeld": Herkunft.GESCHAETZT})
        self.assertTrue(regeln.bewerte(objekt, self.k).hoechstgebot_traegt_nicht)


class TestGesetzlicheGrenzen(unittest.TestCase):
    """B.11: das Hoechstgebot gegen 5/10 und 7/10.

    Belegt: Verkehrswert 20.000 EUR, Hoechstgebot 8.810 EUR bei einem
    5/10-Boden von 10.000 EUR - Status 'unvollstaendig', keine einzige
    Warnung. Wer damit zum Termin faehrt, bekommt nach Paragraph 85a ZVG
    im ersten Termin keinen Zuschlag.
    """

    def setUp(self) -> None:
        self.k = lade()

    def _b11(self, bewertung):
        treffer = [f for f in bewertung.kaskade if f.regel == "B11"]
        self.assertEqual(len(treffer), 1, "B.11 fehlt in der Kaskade")
        return treffer[0]

    def test_unter_dem_boden_wird_gewarnt(self) -> None:
        objekt = Objekt(aktenzeichen="G 1/26", land="thueringen", ort="Greiz",
                        einwohner=20000, objektart="Eigentumswohnung",
                        verkehrswert=20000.0, flaeche=60.0, ist_miete_jahr=1400.0,
                        hausgeld_monat=30.0,
                        quellen={f: Herkunft.GUTACHTEN for f in
                                 ("verkehrswert", "flaeche", "ist_miete", "hausgeld")})
        bewertung = regeln.bewerte(objekt, self.k, marktuntergrenze=2.60,
                                   marktuntergrenze_belegt=True)
        self.assertLess(bewertung.hoechstgebot, bewertung.mindestgebot_5_10)
        befund = self._b11(bewertung)
        self.assertIs(befund.ergebnis, Ergebnis.WARNUNG)
        self.assertIn("85a", befund.begruendung)
        self.assertIn("zweite Termin", befund.begruendung)
        self.assertTrue(bewertung.warnungen, "Die Warnflagge muss oben ankommen")

    def test_zwischen_5_10_und_7_10_nennt_paragraph_74a(self) -> None:
        objekt = Objekt(aktenzeichen="G 2/26", land="thueringen", ort="Greiz",
                        einwohner=20000, objektart="Eigentumswohnung",
                        verkehrswert=35600.0,
                        quellen={"verkehrswert": Herkunft.GUTACHTEN})
        befund = self._b11(regeln.bewerte(objekt, self.k))
        self.assertIs(befund.ergebnis, Ergebnis.ERFUELLT)
        self.assertIn("74a", befund.begruendung)

    def test_ohne_verkehrswert_nicht_anwendbar(self) -> None:
        objekt = Objekt(aktenzeichen="G 3/26", land="thueringen", ort="Greiz",
                        einwohner=20000, objektart="Eigentumswohnung")
        befund = self._b11(regeln.bewerte(objekt, self.k))
        self.assertIs(befund.ergebnis, Ergebnis.NICHT_ANWENDBAR)

    def test_b11_lehnt_nie_ab(self) -> None:
        """Ein Gebot unter 5/10 heisst nicht 'schlechtes Objekt', sondern
        'nicht im ersten Termin'."""
        objekt = Objekt(aktenzeichen="G 4/26", land="thueringen", ort="Greiz",
                        einwohner=20000, objektart="Eigentumswohnung",
                        verkehrswert=20000.0, flaeche=60.0, ist_miete_jahr=1400.0,
                        hausgeld_monat=30.0,
                        quellen={f: Herkunft.GUTACHTEN for f in
                                 ("verkehrswert", "flaeche", "ist_miete", "hausgeld")})
        bewertung = regeln.bewerte(objekt, self.k, marktuntergrenze=2.60,
                                   marktuntergrenze_belegt=True)
        self.assertFalse(self._b11(bewertung).lehnt_ab)


class TestZahlschreibweise(unittest.TestCase):
    """Der Tausendertrenner darf nicht die Kommas IM SATZ treffen."""

    def test_deutsche_schreibweise(self) -> None:
        self.assertEqual(regeln.zahl_de(8810.0), "8.810")
        self.assertEqual(regeln.zahl_de(1300000.0), "1.300.000")
        self.assertEqual(regeln.zahl_de(145.5, 2), "145,50")
        self.assertEqual(regeln.zahl_de(None), "?")

    def test_satzkomma_bleibt_ein_komma(self) -> None:
        k = lade()
        objekt = Objekt(aktenzeichen="Z 1/26", land="sachsen", ort="Kleinstadt",
                        einwohner=8000, objektart="Eigentumswohnung",
                        verkehrswert=35600.0,
                        quellen={"verkehrswert": Herkunft.GUTACHTEN})
        bewertung = regeln.bewerte(objekt, k)
        b6 = [f for f in bewertung.kaskade if f.regel == "B6"][0]
        self.assertIn("Einwohner, unter", b6.begruendung)
        self.assertNotIn("Einwohner. unter", b6.begruendung)


class TestLueckeIstKeinNein(unittest.TestCase):
    """Grundsatz 1: fehlende Angaben fuehren NIE zur Ablehnung.

    Belegt: ein vollstaendig gepflegtes Objekt ohne Miete stand auf
    'abgelehnt' - ohne verletzte Regel und ohne offene Tatsache. Die
    Renditeklasse war None und fiel in denselben Zweig wie eine zu
    niedrige Rendite.
    """

    def setUp(self) -> None:
        import copy
        k = lade()
        daten = copy.deepcopy(k.daten)
        # B.1 und B.3 abgeschaltet - sonst verdeckt deren OFFEN den Fall.
        daten["regeln"]["b1"]["aktiv"] = False
        daten["regeln"]["b3"]["aktiv"] = False
        self.k = konfig.Konfig(daten, k.pfad)

    def _objekt(self, **zusatz):
        felder = dict(aktenzeichen="L 1/26", land="sachsen", ort="Plauen",
                      einwohner=60000, objektart="Eigentumswohnung",
                      verkehrswert=17000.0, flaeche=60.0, energieklasse="C",
                      denkmal=False, innenbesichtigung=True, leerstand=False,
                      abgeschlossen=True, weg_protokolle_eingesehen=True,
                      ruecklage_eingesehen=True,
                      quellen={"verkehrswert": Herkunft.GUTACHTEN})
        felder.update(zusatz)
        return Objekt(**felder)

    def test_ohne_miete_unvollstaendig_statt_abgelehnt(self) -> None:
        bewertung = regeln.bewerte(self._objekt(), self.k,
                                   marktuntergrenze=2.0, marktuntergrenze_belegt=True)
        self.assertIsNone(bewertung.renditeklasse)
        self.assertEqual(bewertung.status, regeln.Status.UNVOLLSTAENDIG)
        self.assertEqual([f.regel for f in bewertung.kaskade if f.lehnt_ab], [])

    def test_und_sagt_was_fehlt(self) -> None:
        """Eine Ablehnung ohne Begruendung ist das eigentliche Aergernis."""
        bewertung = regeln.bewerte(self._objekt(), self.k,
                                   marktuntergrenze=2.0, marktuntergrenze_belegt=True)
        self.assertTrue(bewertung.fehlende_tatsachen)
        self.assertTrue(any("Miete" in t for t in bewertung.fehlende_tatsachen))

    def test_zu_niedrige_rendite_wird_weiter_abgelehnt(self) -> None:
        """Eine gerechnete Rendite unter der Untergrenze ist ein echtes Nein."""
        objekt = self._objekt(
            ist_miete_jahr=300.0, hausgeld_monat=10.0,
            quellen={"verkehrswert": Herkunft.GUTACHTEN,
                     "ist_miete": Herkunft.GUTACHTEN, "hausgeld": Herkunft.GUTACHTEN})
        bewertung = regeln.bewerte(objekt, self.k,
                                   marktuntergrenze=2.0, marktuntergrenze_belegt=True)
        self.assertEqual(bewertung.renditeklasse, "ablehnen")
        self.assertEqual(bewertung.status, regeln.Status.ABGELEHNT)


if __name__ == "__main__":
    unittest.main()
