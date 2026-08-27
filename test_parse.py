"""Tests fuer den Parser der Trefferliste.

Die echte Seite ist aus dieser Umgebung nicht erreichbar (die Netzpolitik
sperrt zvgscout.com). Diese Tests laufen deshalb gegen nachgebaute
Fixtures, die BEIDE Bauformen abbilden, die Next.js ausliefert:
__NEXT_DATA__ und die self.__next_f.push(...)-Bruchstuecke des App-Routers.

Liegt eine echt heruntergeladene Seite unter fixtures/echt_<land>.html,
wird sie zusaetzlich geprueft - dann faellt der uebersprungene Test weg.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

import parse

FIXTUREN = Path(__file__).with_name("fixtures")

#: Vier Objekte, wie sie die Trefferliste fuehrt - mit angeklebtem Preis.
BEISPIEL_OBJEKTE = [
    {"aktenzeichen": "0003 K 0025-202417.000 €", "ort": "Plauen",
     "objektart": "Eigentumswohnung", "termin": "2026-09-22",
     "url": "/sachsen/0003K0025-2024-plauen", "gericht": "AG Zwickau"},
    {"aktenzeichen": "0024 K 0291-202444.000 €", "ort": "Chemnitz",
     "objektart": "Eigentumswohnung", "termin": "2026-10-08",
     "url": "/sachsen/0024K0291-2024-chemnitz", "gericht": "AG Chemnitz"},
    {"aktenzeichen": "0010 K 0019-20221.300.000 €", "ort": "Leipzig",
     "objektart": "Mehrfamilienhaus", "termin": "2026-10-15",
     "url": "/sachsen/0010K0019-2022-leipzig", "gericht": "AG Leipzig"},
    {"aktenzeichen": "0007 K 0004-2025", "ort": "Görlitz",
     "objektart": "Sonstiges", "termin": "2026-11-02",
     "url": "/sachsen/0007K0004-2025-goerlitz", "gericht": "AG Görlitz",
     "hinweis": "Der Termin wurde aufgehoben."},
]


def html_mit_next_data() -> str:
    nutzlast = {"props": {"pageProps": {"objekte": BEISPIEL_OBJEKTE}}}
    return (
        "<!doctype html><html><body><main>Trefferliste</main>"
        '<script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(nutzlast, ensure_ascii=False)
        + "</script></body></html>"
    )


def html_mit_flight() -> str:
    """App-Router: die Nutzlast steckt in einem JSON-Zeichenketten-Bruchstueck."""
    inneres = json.dumps({"objekte": BEISPIEL_OBJEKTE}, ensure_ascii=False)
    bruchstueck = json.dumps("2:" + inneres + "\n")
    return (
        "<!doctype html><html><body>"
        f"<script>self.__next_f.push([1,{bruchstueck}])</script>"
        "</body></html>"
    )


def html_ohne_json() -> str:
    """Rueckfallebene: nur Markup, Preis klebt im Linktext."""
    zeilen = "".join(
        f'<li><a href="{o["url"]}">{o["aktenzeichen"]}</a></li>' for o in BEISPIEL_OBJEKTE
    )
    return f"<!doctype html><html><body><ul>{zeilen}</ul></body></html>"


class TestTrefferliste(unittest.TestCase):
    def test_next_data(self) -> None:
        objekte = parse.parse_liste(html_mit_next_data(), "sachsen")
        self.assertEqual(len(objekte), 4)
        self.assertEqual(objekte[0]["quelle"], "json")

    def test_flight_bruchstuecke(self) -> None:
        objekte = parse.parse_liste(html_mit_flight(), "sachsen")
        self.assertEqual(len(objekte), 4)

    def test_html_rueckfallebene(self) -> None:
        objekte = parse.parse_liste(html_ohne_json(), "sachsen")
        self.assertEqual(len(objekte), 4)
        self.assertEqual(objekte[0]["quelle"], "html")

    def test_preise_werden_richtig_abgetrennt(self) -> None:
        objekte = {o["aktenzeichen"]: o for o in parse.parse_liste(html_mit_next_data(), "sachsen")}
        self.assertEqual(objekte["0003 K 0025-2024"]["verkehrswert"], 17000.0)
        self.assertEqual(objekte["0024 K 0291-2024"]["verkehrswert"], 44000.0)
        self.assertEqual(objekte["0010 K 0019-2022"]["verkehrswert"], 1300000.0)

    def test_ohne_preis_bleibt_der_verkehrswert_offen(self) -> None:
        """Grundsatz 2: kein Preis im Text -> None, keine Null, keine Schaetzung."""
        objekte = {o["aktenzeichen"]: o for o in parse.parse_liste(html_mit_next_data(), "sachsen")}
        self.assertIsNone(objekte["0007 K 0004-2025"]["verkehrswert"])

    def test_land_wird_durchgereicht(self) -> None:
        for objekt in parse.parse_liste(html_mit_next_data(), "thueringen"):
            self.assertEqual(objekt["land"], "thueringen")

    def test_leere_seite_ergibt_leere_liste(self) -> None:
        self.assertEqual(parse.parse_liste("", "sachsen"), [])

    def test_betrag_ohne_tausenderpunkt(self) -> None:
        """Belegt: "0003 K 0025-2024 8500 EUR" wurde zu Aktenzeichen
        "0003 K 0025-2024 8" und Verkehrswert 500,00 EUR - eine falsche Zahl
        UND ein falscher Primaerschluessel. 500 liegt in den Grenzen."""
        for text, az, preis in (
            ("0003 K 0025-2024 8500 €", "0003 K 0025-2024", 8500.0),
            ("0003 K 0025-2024 17000 €", "0003 K 0025-2024", 17000.0),
            ("12 K 5/24 950000 €", "12 K 5/24", 950000.0),
            ("0003 K 0025-20248500 €", "0003 K 0025-2024", 8500.0),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse.zerlege_preis(text), (az, preis))

    def test_falle_2_bleibt_unberuehrt(self) -> None:
        """Die von Hand nachgerechneten Faelle duerfen nicht kippen."""
        for text, az, preis in (
            ("0003 K 0025-202417.000 €", "0003 K 0025-2024", 17000.0),
            ("0010 K 0019-20221.300.000 €", "0010 K 0019-2022", 1300000.0),
            ("24 K 291/2444.000 €", "24 K 291/24", 44000.0),
            ("0003 K 0025-2024", "0003 K 0025-2024", None),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse.zerlege_preis(text), (az, preis))

    def test_betragsmuster_lesen_beide_schreibweisen(self) -> None:
        for muster, text, soll in (
            (parse.BOG_MUSTER, "Instandsetzungskosten: 22000 EUR", 22000.0),
            (parse.BOG_MUSTER, "Instandsetzungskosten: 22.000,00 EUR", 22000.0),
            (parse.JAHRESMIETE_MUSTER, "Jahreskaltmiete 5400 EUR", 5400.0),
            (parse.HAUSGELD_MUSTER, "Hausgeld 145,50 EUR", 145.5),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse.erster_treffer(muster, text)[0], soll)

    def test_die_verkehrswertgrenzen_kommen_von_aussen(self) -> None:
        """Grundsatz 3: der massgebliche Wert steht in config.toml. Der
        Parser befolgt, was ihm uebergeben wird."""
        knoten = {"aktenzeichen": "3 K 25/24", "verkehrswert_zahl": 300,
                  "ort": "Plauen"}
        self.assertIsNone(parse._aus_eintrag(knoten, "sachsen")["verkehrswert"])
        self.assertEqual(
            parse._aus_eintrag(knoten, "sachsen", (100.0, 5_000_000.0))["verkehrswert"],
            300.0)
        self.assertEqual(parse.parse_liste("<html><body>nichts</body></html>", "sachsen"), [])

    def test_json_schlaegt_html(self) -> None:
        """Liegt beides vor, gewinnt JSON - es ist stabiler als Markup."""
        gemischt = html_mit_next_data().replace("</body>", html_ohne_json() + "</body>")
        objekte = parse.parse_liste(gemischt, "sachsen")
        self.assertTrue(all(o["quelle"] == "json" for o in objekte))


class TestEchteSeite(unittest.TestCase):
    """Laeuft nur, wenn eine echt heruntergeladene Seite vorliegt.

        curl -A "zvgsweep/0.1 (kontakt@example.org)" \\
          https://zvgscout.com/zwangsversteigerungen/b_land_14/sachsen \\
          > fixtures/echt_sachsen.html
    """

    def test_echte_sachsen_seite(self) -> None:
        datei = FIXTUREN / "echt_sachsen.html"
        if not datei.exists():
            self.skipTest(
                "fixtures/echt_sachsen.html fehlt. Seite herunterladen, dann laeuft "
                "dieser Test und prueft die Objektzahl gegen die Angabe der Seite."
            )
        objekte = parse.parse_liste(datei.read_text(encoding="utf-8"), "sachsen")
        # Die Seite fuehrt 28 bis 30 Objekte je Seite.
        self.assertGreaterEqual(len(objekte), 20, "Zu wenige Objekte - Parser prüfen.")
        mit_az = [o for o in objekte if o["aktenzeichen"]]
        self.assertEqual(len(mit_az), len(objekte), "Objekte ohne Aktenzeichen gefunden.")


class TestTextwerkzeuge(unittest.TestCase):
    def test_deutsche_betraege(self) -> None:
        for text, erwartet in (("17.000 €", 17000.0), ("1.300.000", 1300000.0),
                               ("4,54", 4.54), ("2.544 €", 2544.0),
                               ("69,32", 69.32), ("", None), ("keine Zahl", None)):
            with self.subTest(text=text):
                self.assertEqual(parse.zu_zahl(text), erwartet)

    def test_normierung_fuer_den_zitatabgleich(self) -> None:
        self.assertEqual(parse.normiere("Ver­kehrs­wert   17.000 €"), "verkehrswert 17.000 €")


if __name__ == "__main__":
    unittest.main()
